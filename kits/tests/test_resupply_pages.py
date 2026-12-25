"""Counts and request actions agree with current site evidence and permissions."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from core.models import AccessRecord
from kits import assembly, services, stock
from kits.models import KitMinimum, Lot, ResupplyRequest, Shipment
from kits.tests.test_assembly import ready_kit
from kits.tests.test_inventory import staff
from kits.tests.test_resupply import request_kits
from kits.tests.test_shipments import receive, send, shipment_team
from specimens.services import dispatch
from studies.models import StudyCloseout, Visit
from studies.tests.factories import amend_result_formats, make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return shipment_team()


def url(team, name):
    return reverse(name, args=[team.link.pk, team.batch.definition_id])


@pytest.mark.requirement("KIT-035")
@pytest.mark.parametrize(
    "reprint",
    [
        pytest.param(False, id="first-issue"),
        pytest.param(True, id="reprint", marks=pytest.mark.requirement("KIT-059")),
    ],
)
def test_counts_by_kit_and_site_through_dispatch_and_discard(team, client, reprint):
    def counts():
        row = stock.rows(team.portal, portal=True).get()
        return row.usable, row.expiring, row.used, row.discarded, row.coming, row.shortage

    shipment = send(team)
    assert counts() == (0, 0, 0, 0, 1, True)
    receive(team, shipment)
    assert counts() == (3, 3, 0, 0, 1, False)
    a, b, c = team.kits
    original = [a.pk, b.pk, c.pk]
    if reprint:
        assert assembly.issue_labels(team.receiver, team.batch) == original
    first, second = a.containers.select_related("line")
    dispatch(
        actor=team.portal,
        visit_id=team.visit.pk,
        reference="V1",
        dispatched_at=timezone.now(),
        barcodes={first.line.container_id: first.code, second.line.container_id: second.code},
    )
    assert counts() == (2, 2, 1, 0, 0, False)
    client.force_login(team.portal)
    endpoint = url(team, "portal-kit-discard")
    data = {"kind": "other", "reason": "Split seal", "code": "UNKNOWN"}
    assert b"Check the kit code" in client.post(endpoint, data).content
    assert client.post(endpoint, {**data, "code": b.code}).status_code == 302
    assert counts() == (1, 1, 1, 1, 0, False)
    if reprint:
        assert assembly.issue_labels(team.receiver, team.batch, reason="Sheet damaged") == [c.pk]
        history = assembly.history(team.batch)
        assert history.get(action="kit.labels").after["kits"] == original
        assert history.get(action="kit.reprint").after["kits"] == [c.pk]
    else:
        assert assembly.issue_labels(team.receiver, team.batch) == [c.pk]
    assert b"Discarded" in client.get(reverse("portal-kit-shipment", args=[shipment.pk])).content
    services.change_state(
        actor=team.supervisor, lot_id=team.lot.pk, state=Lot.State.WITHDRAWN, reason="Check lot"
    )
    assert counts() == (0, 0, 1, 1, 0, False)


def test_visit_and_expiry_boundaries(team, monkeypatch):
    today = timezone.localdate()

    def visit(days):
        return make_visit(
            site=team.link.site, study=team.link.study, scheduled_on=today + timedelta(days=days)
        )

    for days in (-1, 29, 30):
        visit(days)
    for status in [Visit.Status.CANCELLED, Visit.Status.MISSED]:
        Visit.objects.filter(pk=visit(2).pk).update(status=status)
    make_visit(study=team.link.study)
    receive(team, send(team))

    def read():
        return stock.rows(team.receiver).get(pk=team.link.pk)

    assert read().coming == 2
    assert read().expiring == 3
    monkeypatch.setattr(timezone, "localdate", lambda: today + timedelta(days=30))
    assert read().coming == 1 and read().usable == read().expiring == 0


@pytest.mark.requirement("KIT-010")
def test_staff_and_portal_scope_filters_and_minimum(client, team):
    list_url = reverse("kit-resupply")
    detail = url(team, "kit-stock")
    minimum = url(team, "kit-minimum")
    portal = url(team, "portal-kit-stock")
    client.force_login(staff("analyst"))
    assert client.get(list_url).status_code == 403
    client.force_login(team.receiver)
    assert client.get(minimum).status_code == 403
    assert client.get(portal).status_code == 403
    receive(team, send(team))
    manager = staff("study_manager")
    client.force_login(manager)
    assert client.get(detail).status_code == 404
    team.link.study.members.create(user=manager)

    def rows(**params):
        return list(client.get(list_url, params).context["page_obj"])

    assert not rows(stock="short")
    data = {"quantity": 4, "reason": "More visits"}
    assert client.post(minimum, data).status_code == 302
    assert b"minimum changed" in client.post(minimum, dict(data, quantity=6)).content
    assert KitMinimum.objects.get().quantity == 4
    assert rows(stock="short", q=team.link.code) == [team.link]
    assert not rows(stock="bad") and not rows(q="none")
    order = request_kits(team)
    assert rows(stock="open")[0].open_requests == 1
    assert client.post(detail, {"order": order.pk}).status_code == 403
    assert client.get(reverse("kit-decline", args=[order.pk])).status_code == 403
    for company in [team.portal.client, Client.objects.create(name="Elsewhere")]:
        other = User.objects.create_user(
            f"site{company.pk}", client=company, email=f"site{company.pk}@example.invalid"
        )
        PortalAccess.objects.create(user=other, client=company, whole_organization=True)
        client.force_login(other)
        assert client.get(list_url).status_code == 403
        assert client.post(portal, {"order": order.pk}).status_code == 404
        page = client.get(portal)
        if company == team.portal.client:
            assert (
                page.context["row"].open_requests == 0 and order.note.encode() not in page.content
            )
        else:
            assert page.status_code == 404
            assert client.get(url(team, "portal-kit-request")).status_code == 404
            assert client.get(url(team, "portal-kit-discard")).status_code == 404
    client.force_login(team.portal)
    assert client.post(portal, {"order": order.pk}).status_code == 302
    assert b"Cancelled" in client.get(portal).content
    team.grant.sites.clear()
    assert client.get(portal).status_code == 404
    assert client.post(url(team, "portal-kit-request"), data).status_code == 404


@pytest.mark.requirement("KIT-016")
def test_request_to_shipment_and_stale_address(client, team):
    client.force_login(team.portal)
    portal = url(team, "portal-kit-stock")
    create = url(team, "portal-kit-request")
    data = {"quantity": 2, "needed_by": timezone.localdate(), "note": "Second delivery"}
    assert b"Second delivery" in client.post(create, {**data, "quantity": 0}).content
    assert client.post(create, data).url == portal
    order = ResupplyRequest.objects.get()
    client.force_login(team.receiver)
    detail = url(team, "kit-stock")
    assert b"Accept request" in client.get(detail).content
    assert AccessRecord.objects.filter(
        object_type="studies.studysite", object_id=str(team.link.pk)
    ).exists()
    assert client.post(detail, {"order": "9" * 5000}).status_code == 404
    assert client.post(detail, {"order": order.pk}).url == detail
    fulfil = reverse("kit-fulfil", args=[order.pk])
    form = client.get(fulfil).context["form"]
    lookup = reverse("lookup", args=["ready-kits"])
    params = {"study": team.link.study_id, "definition": team.batch.definition_id}
    assert len(client.get(lookup, params).json()["results"]) == 3
    assert not client.get(lookup, dict(params, definition="bad")).json()["results"]
    data = {
        "kits": [k.pk for k in team.kits[:2]],
        "dispatched_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "reference": "BOX-RESUPPLY",
        "original_state": form["original_state"].value(),
    }
    ClientSite.objects.filter(pk=team.link.site_id).update(city="West")
    assert b"This record changed" in client.post(fulfil, data).content
    assert not Shipment.objects.exists()
    assert order.events.last().state == "accepted"
    data["original_state"] = client.get(fulfil).context["form"]["original_state"].value()
    result = client.post(fulfil, data)
    shipment = Shipment.objects.get()
    assert shipment.destination == "5 Example Avenue, West"
    assert result.url == reverse("kit-shipment", args=[shipment.pk])
    client.force_login(team.portal)
    assert reverse("portal-kit-shipment", args=[shipment.pk]).encode() in client.get(portal).content
    assert stock.rows(team.receiver).get().open_requests == 0


@pytest.mark.requirement("KIT-013")
def test_decline_reason_and_locked_study(client, team):
    order = request_kits(team)
    client.force_login(team.supervisor)
    decline = reverse("kit-decline", args=[order.pk])
    assert client.post(decline, {"reason": ""}).context["form"].errors
    assert client.post(decline, {"reason": "Await next delivery"}).status_code == 302
    StudyCloseout.objects.create(
        study=team.link.study,
        actor=team.supervisor,
        revision=1,
        locked=True,
        checklist={},
        reason="Closed",
    )
    client.force_login(team.portal)
    page = client.get(url(team, "portal-kit-stock"))
    assert (
        b"Await next delivery" in page.content
        and url(team, "portal-kit-request").encode() not in page.content
    )
    result = client.post(url(team, "portal-kit-request"), {"quantity": 2, "note": "Preserve this"})
    assert b"Preserve this" in result.content
    assert ResupplyRequest.objects.count() == 1


def test_grid_query_budget(client, team, django_assert_max_num_queries):
    amend_result_formats(team.supervisor, team.link.study)
    visit = make_visit(study=team.link.study, site=team.link.site)
    latest = ready_kit(team.supervisor, visit, team.lot.material)
    for i in range(12):
        site = ClientSite.objects.create(name=f"Site {i}", client=team.portal.client)
        team.link.study.study_sites.create(code=f"D{i}", site=site)
    client.force_login(team.receiver)
    with django_assert_max_num_queries(40):
        page = client.get(reverse("kit-resupply"))
        first = list(page.context["page_obj"])
        assert len(first) == 25
    second = list(client.get(reverse("kit-resupply"), {"page": 2}).context["page_obj"])
    assert [(r.pk, r.definition_id) for r in first + second] == [
        (pk, version)
        for pk in team.link.study.study_sites.order_by("pk").values_list("pk", flat=True)
        for version in (team.batch.definition_id, latest.pk)
    ]
