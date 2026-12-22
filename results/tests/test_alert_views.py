"""Notification worklist, authorized choices and immutable correction history."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientContact, ClientSite
from core.models import AccessKind
from results.alert_forms import NotificationForm
from results.services import submit_result
from results.tests.factories import release_result, worker
from results.tests.test_masking import independent_transaction, lock, masking_decisions, reads
from studies.ranges import record_alert_limit


@pytest.fixture
def alert(team):
    record_alert_limit(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        unit="AU",
        effective_on=timezone.localdate(team.specimen.received_at),
        source="laboratory",
        lower=None,
        upper=Decimal("2.00"),
        expected_version=0,
        reason="Example threshold",
    )
    return submit_result(
        actor=team.analyst,
        specimen_id=team.specimen.pk,
        expected_revision=0,
        value="7.03100",
        qc="pass",
    )


def telephone(alert, **fields):
    return dict(
        expected_version=0,
        notified="yes",
        channel="telephone",
        notified_at=timezone.localtime(alert.entered_at).strftime("%Y-%m-%dT%H:%M"),
        read_back="yes",
        note="Example follow-up",
        **fields,
    )


@pytest.mark.requirement("ALT-005")
def test_record_correct_filter_and_read_history(team, alert, client):
    queue = reverse("alert-list")
    detail = reverse("alert-detail", args=[alert.pk])
    record = reverse("alert-record", args=[alert.pk])
    client.force_login(team.reviewer)
    assert queue.encode() in client.get(reverse("result-list")).content
    response = client.get(queue, {"study": team.study.pk, "q": "ex-1"})
    assert detail.encode() in response.content and b"7.03100" not in response.content
    assert reads(response).filter(object_type="results.result", object_id=alert.pk).exists()
    assert b"7.03100 AU" in client.get(detail).content
    action = client.get(record)
    assert b'name="notified_at"' in action.content
    assert b'name="correction_reason"' not in action.content
    data = telephone(alert, contact_role="Site coordinator")
    invalid = client.post(record, {**data, "read_back": ""})
    assert "read_back" in invalid.context["form"].errors
    assert b"Example follow-up" in invalid.content
    assert client.post(record, data).url == detail
    assert not client.get(queue).context["page_obj"]
    assert detail.encode() in client.get(queue, {"status": "yes"}).content
    stale = client.post(record, data)
    assert stale.context["stale"] and b"Example follow-up" in stale.content
    assert alert.alert_notifications.count() == 1
    client.force_login(team.supervisor)
    correction = client.get(record).context["form"]
    assert correction["contact_role"].value() == "Site coordinator"
    update = dict(expected_version=1, notified="no", reason="Repeat pending")
    assert "correction_reason" in client.post(record, update).context["form"].errors
    update["correction_reason"] = "Corrected call log"
    assert client.post(record, update).url == detail
    history = client.get(detail)
    for phrase in (b"Site coordinator", b"Telephone", b"Corrected call log", b"Repeat pending"):
        assert phrase in history.content
    assert reads(history).filter(kind=AccessKind.HISTORY, object_id=alert.pk).exists()
    assert not client.get(queue, {"status": "yes"}).context["page_obj"]
    for status in ("no", "any"):
        assert detail.encode() in client.get(queue, {"status": status}).content
    assert not client.get(queue, {"status": "unknown"}).context["page_obj"]
    lock(team)
    assert record.encode() not in client.get(detail).content
    assert client.get(record).url == detail
    assert b"Corrected call log" in client.post(record, update).content
    assert alert.alert_notifications.count() == 2


def test_contact_search_pages_and_validation_follow_the_alert_site(team, alert, client):
    site = team.visit.participant.site
    other = ClientSite.objects.create(client=site.client, name="Second")
    local = site.client.contacts.create(name="Example coordinator", phone="111")
    local.sites.add(site)
    outside = site.client.contacts.create(name="Example second", phone="222")
    outside.sites.add(other)
    site.client.contacts.create(name="Example inactive", phone="333", is_active=False)
    Client.objects.create(name="Elsewhere").contacts.create(name="Example external", phone="444")
    ClientContact.objects.bulk_create(
        [
            ClientContact(client=site.client, name=f"Whole organization {n}", phone="555")
            for n in range(20)
        ]
    )
    client.force_login(team.reviewer)
    lookup = reverse("lookup", args=["alert-contacts"])
    first = client.get(lookup, {"result": alert.pk}).json()
    assert first["more"] and len(first["results"]) == 20
    assert len(client.get(lookup, {"result": alert.pk, "page": 2}).json()["results"]) == 1
    assert client.get(lookup, {"q": "example", "result": alert.pk}).json()["results"] == [
        {"value": f"{local.pk}:1", "text": local.name}
    ]
    record = reverse("alert-record", args=[alert.pk])
    invalid = client.post(record, telephone(alert, contact=f"{outside.pk}:1"))
    assert "contact" in invalid.context["form"].errors
    assert outside.name.encode() not in invalid.content
    ClientContact.objects.filter(pk=local.pk).update(revision=2)
    stale = client.post(record, telephone(alert, contact=f"{local.pk}:1"))
    assert "contact" in stale.context["form"].errors and not alert.alert_notifications.exists()
    assert f'value="{local.pk}:2"'.encode() not in stale.content
    assert client.post(record, telephone(alert, contact=f"{local.pk}:2")).status_code == 302
    assert alert.alert_notifications.get().contact_name == local.name
    assert f'value="{local.pk}:2" selected'.encode() in client.get(record).content
    ClientContact.objects.filter(pk=local.pk).update(name="Changed contact", revision=3)
    assert f'value="{local.pk}:3"'.encode() not in client.get(record).content
    assert local.name.encode() in client.get(reverse("alert-detail", args=[alert.pk])).content


@pytest.mark.requirement("ALT-001", "ALT-002")
def test_role_scope_and_masking_exclude_queue_rows_forms_and_contacts(team, alert, client):
    site = team.visit.participant.site
    site.client.contacts.create(name="Organization coordinator", phone="111")
    portal = User.objects.create_user("site", "site@example.invalid", client=site.client)
    lookup = reverse("lookup", args=["alert-contacts"], query={"result": alert.pk})
    queue = reverse("alert-list")
    detail = reverse("alert-detail", args=[alert.pk])
    record = reverse("alert-record", args=[alert.pk])
    for actor in (team.analyst, portal):
        client.force_login(actor)
        for url in (queue, detail, record, lookup):
            assert client.get(url).status_code == 403
    client.force_login(worker("reviewer", "elsewhere"))
    assert not client.get(queue).context["page_obj"]
    assert client.get(detail).status_code == 404
    assert not client.get(lookup).json()["results"]
    client.force_login(team.reviewer)
    decide = masking_decisions(team)
    decide()
    assert not client.get(queue, {"status": "any"}).context["page_obj"]
    assert not client.get(lookup).json()["results"]
    assert client.get(detail).status_code == 404
    assert client.post(record, telephone(alert, contact_role="Coordinator")).status_code == 404
    decide("grant", team.reviewer)
    assert detail.encode() in client.get(queue).content
    assert client.get(lookup).json()["results"]


def test_queue_query_budget_covers_multiple_revisions(team, client, django_assert_max_num_queries):
    # One open notification per submitted revision, regardless of release or later amendments.
    record_alert_limit(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        unit="AU",
        effective_on=timezone.localdate(team.specimen.received_at),
        source="laboratory",
        lower=None,
        upper=Decimal("1"),
        expected_version=0,
        reason="Example threshold",
    )
    for n in range(26):
        release_result(
            team.specimen,
            team.analyst,
            team.reviewer,
            value=str(n + 2),
            reason="Update" if n else "",
        )
    client.force_login(team.reviewer)
    with django_assert_max_num_queries(40):
        queue = client.get(reverse("alert-list"))
    assert queue.context["page_obj"].paginator.count == 26
    assert reads(queue).filter(object_type="results.result").count() == 25


@pytest.mark.requirement("ALT-002")
@pytest.mark.django_db(transaction=True)
def test_invalid_post_rechecks_mask_before_displaying_unsaved_input(
    team, alert, client, monkeypatch
):
    decide = masking_decisions(team)
    decide()
    decide("grant", team.reviewer)
    client.force_login(team.reviewer)
    original = NotificationForm.clean

    def revoke_while_validating(form):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(independent_transaction, lambda: decide("revoke", team.reviewer)).result(
                timeout=15
            )
        return original(form)

    monkeypatch.setattr(NotificationForm, "clean", revoke_while_validating)
    record = reverse("alert-record", args=[alert.pk])
    response = client.post(record, {"note": "Unsaved text", "expected_version": 0})
    assert response.status_code == 404
    assert b"Unsaved text" not in response.content and b"7.03100" not in response.content
    assert not reads(response).exists() and not alert.alert_notifications.exists()
