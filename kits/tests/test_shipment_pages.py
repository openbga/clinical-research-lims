"""The staff queue and site portal read only the caller's shipments."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from core.models import AccessRecord
from kits.models import Shipment, ShipmentReceipt
from kits.tests.test_inventory import staff
from kits.tests.test_shipments import receive, send, shipment_team
from studies.models import StudyCloseout

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return shipment_team()


def rows(response):
    return [row.pk for row in response.context["page_obj"]]


def test_send_form_and_site_snapshot(client, team):
    client.force_login(team.receiver)
    url = reverse("kit-send", query={"site": team.link.pk})
    page = client.get(url)
    assert team.link.site.address_line1.encode() in page.content
    form = page.context["form"]
    data = {
        "original_state": form["original_state"].value(),
        "dispatched_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "reference": "REF-09",
        "kits": [kit.pk for kit in team.kits[:2]],
    }
    ClientSite.objects.filter(pk=team.link.site_id).update(city="New City")
    stale = client.post(url, data)
    assert b"This record changed" in stale.content and b"REF-09" in stale.content
    assert not Shipment.objects.exists()
    data["original_state"] = client.get(url).context["form"]["original_state"].value()
    assert client.post(url, data).status_code == 302
    shipment = Shipment.objects.get()
    assert shipment.items.count() == 2 and "New City" in shipment.destination
    assert b"unavailable" in client.post(url, data).content
    assert Shipment.objects.count() == 1
    batch = client.get(reverse("kit-batch", args=[team.batch.pk]))
    assert "Checked · kits dispatched".encode() in batch.content
    assert batch.content.count(b">Sent<") == 2 and b">In stock<" in batch.content


def test_lookups_scope_and_paging(client, team):
    kit_url = reverse("lookup", args=["ready-kits"])
    site_url = reverse("lookup", args=["kit-destinations"])
    filters = reverse("lookup", args=["kit-sites"])
    for user in [team.portal, staff("analyst")]:
        client.force_login(user)
        for url in (kit_url, site_url, filters):
            assert client.get(url).status_code == 403
    client.force_login(team.supervisor)
    study = team.link.study
    assert not client.get(kit_url, {"study": study.pk + 1}).json()["results"]
    params = {"study": study.pk, "q": team.kits[0].code}
    assert client.get(kit_url, params).json()["results"][0]["value"] == str(team.kits[0].pk)
    send(team)
    assert not client.get(kit_url, params).json()["results"]
    for i in range(21):
        site = ClientSite.objects.create(client=team.portal.client, name=f"Depot {i}")
        study.study_sites.create(site=site, code=f"D{i}")
    assert client.get(site_url, {"q": "Depot"}).json()["more"]
    assert len(client.get(site_url, {"q": "Depot", "page": 2}).json()["results"]) == 1
    study.study_sites.update(is_active=False)
    assert not client.get(site_url).json()["results"]
    assert client.get(filters).json()["results"]  # Historical destinations remain filterable.
    study.members.filter(user=team.supervisor).update(is_active=False)
    assert not client.get(filters).json()["results"]


@pytest.mark.requirement("KIT-027")
def test_overdue_threshold_filters_and_receipt(client, team, settings, monkeypatch):
    shipment = send(team)
    client.force_login(team.receiver)
    url = reverse("kit-shipments")
    assert rows(
        client.get(url, {"study": team.link.study_id, "site": team.link.site_id, "status": "sent"})
    ) == [shipment.pk]
    for filters in ({"study": -1}, {"site": -1}, {"status": "other"}, {"q": "other"}):
        assert not rows(client.get(url, filters))
    settings.KIT_CONFIRMATION_DAYS = 3
    now = shipment.dispatched_at + timedelta(days=3)
    monkeypatch.setattr("kits.shipment_views.now", lambda: now)
    assert not rows(client.get(url, {"status": "overdue"}))
    now += timedelta(seconds=1)
    overdue = client.get(url, {"status": "overdue"})
    assert overdue.context["overdue"] == 1 and rows(overdue) == [shipment.pk]
    receive(team, shipment)
    assert not rows(client.get(url, {"status": "overdue"}))
    assert rows(client.get(url, {"status": "confirmed"})) == [shipment.pk]


@pytest.mark.requirement("KIT-006", "KIT-026")
def test_scope_on_lists_records_and_actions(client, team):
    shipment = send(team)
    first, *rest = shipment.items.all()
    receipt_url = reverse("portal-kit-confirm", args=[shipment.pk])
    portal_url = reverse("portal-kit-shipment", args=[shipment.pk])
    detail = reverse("kit-shipment", args=[shipment.pk])
    resolve = reverse("kit-resolve", args=[first.pk])
    other = Client.objects.create(name="Other")
    outsider = User.objects.create_user("other", client=other)
    PortalAccess.objects.create(user=outsider, client=other, whole_organization=True)
    for user in [outsider, team.portal]:
        client.force_login(user)
        assert client.get(detail).status_code == 403
        assert client.get(reverse("kit-shipments")).status_code == 403
        if user == team.portal:
            assert rows(client.get(reverse("portal-kits"))) == [shipment.pk]
            team.grant.sites.clear()
        assert not rows(client.get(reverse("portal-kits")))
        assert client.get(portal_url).status_code == 404
        assert client.post(receipt_url, {}).status_code == 404
    assert not ShipmentReceipt.objects.exists()
    team.grant.sites.add(team.link.site)
    client.force_login(team.portal)
    data = {
        "received_on": timezone.localdate(),
        f"state_{first.pk}": "missing",
        **{f"state_{i.pk}": "received" for i in rest},
    }
    assert b"Explain what was missing" in client.post(receipt_url, data).content
    data[f"note_{first.pk}"] = "Not in box"
    assert client.post(receipt_url, data).status_code == 302
    assert (
        client.post(receipt_url, data).status_code == 302 and ShipmentReceipt.objects.count() == 1
    )
    assert client.post(resolve, {"reason": "Invalid"}).status_code == 403
    client.force_login(team.receiver)
    assert rows(client.get(reverse("kit-shipments"), {"status": "open"})) == [shipment.pk]
    assert client.post(resolve, {"reason": "Internal reference 24"}).status_code == 302
    assert not rows(client.get(reverse("kit-shipments"), {"status": "open"}))
    assert rows(client.get(reverse("kit-shipments"), {"status": "problems"})) == [shipment.pk]
    assert b"Internal reference 24" in client.get(detail).content
    assert client.get(portal_url).status_code == 403
    team.link.study.members.filter(user=team.receiver).update(is_active=False)
    assert client.get(detail).status_code == 404 and client.get(resolve).status_code == 404
    assert not rows(client.get(reverse("kit-shipments")))
    client.force_login(team.portal)
    page = client.get(portal_url)
    assert b"Not in box" in page.content and b"Internal reference 24" not in page.content
    assert b"client_services" not in page.content
    assert AccessRecord.objects.filter(
        account=team.portal, object_type="kits.shipment", object_id=str(shipment.pk)
    ).exists()


def test_queue_query_budget(client, team, django_assert_max_num_queries):
    Shipment.objects.bulk_create(
        [
            Shipment(
                study_site=team.link,
                reference=f"REF-{i}",
                dispatched_at=timezone.now(),
                destination="Depot",
                sender=team.receiver,
            )
            for i in range(30)
        ]
    )
    for user, route in [(team.portal, "portal-kits"), (team.supervisor, "kit-shipments")]:
        client.force_login(user)
        with django_assert_max_num_queries(40):
            assert len(rows(client.get(reverse(route)))) == 25


@pytest.mark.parametrize("change", ["lock", "suspended", "address"])
def test_destination_changes_preserve_dispatch_text_without_sending(client, team, change):
    client.force_login(team.receiver)
    url = reverse("kit-send", query={"site": team.link.pk})
    form = client.get(url).context["form"]
    if change == "lock":
        StudyCloseout.objects.create(
            study=team.link.study,
            actor=team.supervisor,
            revision=1,
            locked=True,
            checklist={},
            reason="Done",
        )
    elif change == "suspended":
        team.link.study.study_sites.update(is_active=False)
    else:
        ClientSite.objects.filter(pk=team.link.site_id).update(city="", address_line1="")
    response = client.post(
        url,
        {
            "original_state": form["original_state"].value(),
            "dispatched_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "reference": "COURIER-17",
            "kits": [team.kits[0].pk],
        },
    )
    assert response.status_code == 200
    assert b"COURIER-17" in response.content
    if change == "lock":
        assert b"Study locked" in response.content
    assert not Shipment.objects.exists()
