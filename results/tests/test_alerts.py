"""One notification decision per alert revision until explicitly corrected."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from clients.models import ClientContact, ClientSite
from core.models import AuditEvent
from results import alerts, services
from results.models import Result
from results.tests.factories import make_grouped_team, release_result, worker
from results.tests.test_masking import lock, masking_decisions
from results.tests.test_request_imports import CODED, NUMERIC, TEXT, confirm, preview
from studies.closeout import checklist
from studies.ranges import record_alert_limit


def limits(team, *, lower="1.00", upper="3.40", replaces=None):
    return record_alert_limit(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        unit="AU",
        lower=Decimal(lower),
        upper=Decimal(upper),
        effective_on=timezone.localdate(team.specimen.received_at),
        source="laboratory",
        expected_version=replaces.version if replaces else 0,
        replaces_id=replaces.pk if replaces else None,
        reason="Example alert limits",
    )


@pytest.fixture
def alert(team):
    limits(team)
    return services.submit_result(
        actor=team.analyst,
        specimen_id=team.specimen.pk,
        value="3.400000000001",
        expected_revision=0,
        qc="pass",
    )


def notify(team, result, **kwargs):
    args = dict(
        actor=team.reviewer,
        result_id=result.pk,
        expected_version=0,
        notified=True,
        channel="telephone",
        contact_role="Coordinator",
        notified_at=timezone.now(),
        read_back=True,
    )
    return alerts.record_notification(**(args | kwargs))


def test_entry_binds_exact_limits_and_corrections_are_prospective(team):
    args = dict(actor=team.analyst, request_id=team.specimen.test_requests.get().pk)
    token = services.confirmation_token(**args, intent="entry")
    original = limits(team)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(**args, value="3", qc="pass", expected_revision=0, token=token)
    first = release_result(team.specimen, team.analyst, team.reviewer)
    assert first.alert_limit == original and not first.is_alert
    limits(team, upper="3.399999999999", replaces=original)
    second = release_result(team.specimen, team.analyst, team.reviewer, reason="Apply new limits")
    first.refresh_from_db()
    assert not first.is_alert and first.alert_limit == original
    assert list(alerts.alerts_for(team.reviewer)) == [second]


@pytest.mark.parametrize("instrument", [True, False])
@pytest.mark.django_db
def test_import_checks_alert_versions_and_only_numeric_measurements(instrument):
    team = make_grouped_team()
    _, token = preview(team, NUMERIC, TEXT, CODED, instrument=instrument)
    limits(team)
    with pytest.raises(ValidationError):
        confirm(team, token, instrument)
    assert not Result.objects.exists()
    _, token = preview(team, NUMERIC, TEXT, CODED, instrument=instrument)
    confirm(team, token, instrument)
    [result] = alerts.alerts_for(team.supervisor)
    assert result.request_id == team.numeric.pk and result.value == "-0.00200"
    assert Result.objects.filter(is_alert=False, alert_limit=None).count() == 2


def test_pending_alert_blocks_closeout_even_when_masked(team, alert, client):
    client.force_login(team.supervisor)
    url = reverse("study-closeout", args=[team.study.pk])
    response = client.get(url)
    link = reverse("alert-list", query={"study": team.study.pk})
    assert link in response.content.decode()
    assert response.context["sheet"].counts["alerts"] == 1
    change = masking_decisions(team)
    change()
    assert not alerts.alerts_for(team.supervisor).exists()
    response = client.get(url)
    assert link not in response.content.decode()
    sheet = response.context["sheet"]
    assert not sheet.ready and "restricted" not in sheet.counts and not sheet.counts["alerts"]
    with pytest.raises(PermissionDenied):
        notify(team, alert, actor=team.supervisor)
    change("grant", team.reviewer)
    notify(team, alert)
    counts = checklist(actor=team.supervisor, study_id=team.study.pk).counts
    assert not counts["alerts"] and not counts.get("restricted")


@pytest.mark.requirement("ALT-003")
def test_correction_leaves_another_alert_revision_pending(team):
    def pending():
        return set(alerts.alerts_for(team.reviewer).filter(notified=False))

    limits(team)
    first = release_result(team.specimen, team.analyst, team.reviewer, value="4.00")
    second = release_result(
        team.specimen, team.analyst, team.reviewer, value="4.10", reason="Corrected reading"
    )
    assert pending() == {first, second}
    alerts.record_notification(
        actor=team.reviewer,
        result_id=first.pk,
        expected_version=0,
        notified=False,
        reason="Checking source",
    )
    assert pending() == {second}
    notify(team, first, expected_version=1, correction_reason="Call confirmed")
    assert pending() == {second}
    notify(team, second)
    assert not pending()


@pytest.mark.requirement("ALT-004")
def test_not_notified_requires_a_reason(team, alert):
    with pytest.raises(ValidationError, match="Explain why"):
        alerts.record_notification(
            actor=team.reviewer, result_id=alert.pk, expected_version=0, notified=False, reason=" "
        )
    assert not alert.alert_notifications.exists()


@pytest.mark.requirement("ALT-001", "ALT-005")
def test_scope_version_and_append_only_history(team, alert):
    for actor in [team.analyst, team.manager, worker("reviewer", "unassigned")]:
        with pytest.raises(PermissionDenied):
            notify(team, alert, actor=actor)
    first = alerts.record_notification(
        actor=team.reviewer,
        result_id=alert.pk,
        expected_version=0,
        notified=False,
        reason="Checking source",
    )
    assert not alerts.alerts_for(team.supervisor).filter(notified=False).exists()
    with pytest.raises(ValidationError, match="changed"):
        notify(team, alert)
    with pytest.raises(ValidationError, match="correction"):
        notify(team, alert, expected_version=1)
    second = notify(team, alert, expected_version=1, correction_reason="Call confirmed")
    assert list(alert.alert_notifications.all()) == [second, first]
    event = AuditEvent.objects.get(action="result.notification_corrected")
    assert event.actor == team.reviewer and event.after == {"version": 2}
    assert not event.reason
    with pytest.raises(DatabaseError), transaction.atomic():
        alert.alert_notifications.update(note="rewrite")
    lock(team)
    with pytest.raises(ValidationError, match="locked"):
        notify(team, alert, expected_version=2, correction_reason="New check")


@pytest.mark.requirement("ALT-006")
def test_contact_scope_snapshot_and_audit_rollback(team, alert, monkeypatch):
    site = team.visit.participant.site
    contact = ClientContact.objects.create(client=site.client, name="Example contact", phone="000")
    other = ClientSite.objects.create(client=site.client, name="Other site")
    contact.sites.add(other)
    args = dict(contact_role="", contact_id=contact.pk, contact_revision=contact.revision)
    with pytest.raises(ValidationError, match="active contact"):
        notify(team, alert, **args)
    contact.sites.add(site)
    with pytest.raises(ValidationError, match="active contact"):
        notify(team, alert, **(args | {"contact_revision": 0}))
    with monkeypatch.context() as patch:

        def fail(**kwargs):
            raise RuntimeError("Audit unavailable")

        patch.setattr(alerts, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            notify(team, alert, **args)
    assert not alert.alert_notifications.exists()
    decision = notify(team, alert, **args)
    assert decision.contact_name == contact.name and decision.site == site


@pytest.mark.parametrize(
    "change",
    [
        {"read_back": None},
        {"channel": "email"},
        {"contact_role": " "},
        {"notified": False},
        {"notified_at": None},
        {"notified_at": timezone.now() + timedelta(days=1)},
    ],
)
def test_incomplete_or_conflicting_evidence(team, alert, change):
    with pytest.raises(ValidationError):
        notify(team, alert, **change)
    assert not alert.alert_notifications.exists()
