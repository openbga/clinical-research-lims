"""The visit calendar is assessed once, using the laboratory date at dispatch."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from results.selectors import result_worklist
from results.services import submit_result
from specimens import services
from specimens.models import Discrepancy, Shipment, Specimen
from specimens.selectors import eligible_specimens, portal_discrepancies
from studies.models import StudyMember, Visit
from studies.scheduling import change_visit_status
from studies.services import change_member
from studies.tests.factories import make_visit

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db


def _resolve(actor, issue, **kwargs):
    return services.resolve_query(
        actor=actor,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="Review complete",
        **kwargs,
    )


def _assert_timing_audits(issue, item, actor, decision):
    resolution = AuditEvent.objects.get(action="discrepancy.resolved")
    transition = AuditEvent.objects.get(action="specimen.timing_reviewed")
    assert resolution.actor == transition.actor == actor
    assert resolution.object_id == str(issue.pk) and transition.object_id == str(item.pk)
    assert resolution.after == {"resolved": True, "timing_decision": decision}
    assert transition.before == {"status": "timing"} and transition.after == {"status": decision}


def _outside(visit, actor):
    values = manifest(visit)
    return services.dispatch(
        actor=actor, **values, collected_at=values["dispatched_at"] - timedelta(days=2)
    )


@pytest.mark.requirement("REC-017")
@override_settings(TIME_ZONE="America/New_York")
@pytest.mark.parametrize(("hour", "outside"), [(3, True), (4, False)])
def test_preserves_calendar_basis_over_midnight_and_lab_zone_changes(receiver, hour, outside):
    # These two observations share a UTC date but lie on different laboratory dates.
    visit = make_visit(receiver, scheduled_on=date(2020, 6, 8))
    values = manifest(visit)
    observed = datetime(2020, 6, 8, hour, tzinfo=UTC)
    values["dispatched_at"] = observed
    shipment = services.dispatch(actor=receiver, **values, collected_at=observed)
    assert shipment.outside_window is outside
    assert shipment.collection_timezone == "America/New_York"
    assert Discrepancy.objects.filter(kind="window").count() == (2 if outside else 0)
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        shipment.refresh_from_db()
        assert shipment.outside_window is outside


def test_collection_must_be_aware_and_not_later_than_dispatch(receiver, visit):
    values = manifest(visit)
    for bad in (
        timezone.now() + timedelta(minutes=5),
        values["dispatched_at"] + timedelta(seconds=1),
        datetime(2020, 1, 1),
    ):
        with pytest.raises(ValidationError, match="collected_at"):
            services.dispatch(actor=receiver, **values, collected_at=bad)
    assert not Shipment.objects.exists()
    shipment = services.dispatch(actor=receiver, **values)
    assert (
        shipment.collection_date is shipment.collection_timezone is shipment.outside_window is None
    )
    assert not Discrepancy.objects.exists()


@pytest.mark.requirement("POR-006", "REC-018", "REC-029")
def test_only_sent_containers_get_timing_questions_and_replies_do_not_release(
    receiver, site_user, visit, client
):
    values = manifest(visit)
    values["barcodes"][visit.requirements().last().pk] = ""
    shipment = services.dispatch(
        actor=site_user,
        **values,
        confirm_omissions=True,
        collected_at=values["dispatched_at"] - timedelta(days=2),
    )
    assert shipment.outside_window
    queries = portal_discrepancies(site_user)
    assert queries.count() == 2
    timing = queries.get(kind="window")
    assert timing.specimen.barcode and not queries.get(kind="not_sent").specimen.barcode
    client.force_login(receiver)
    page = client.get(reverse("reconcile-visit", args=[visit.pk]))
    assert b"Outside visit window" in page.content
    assert bytes(shipment.collection_timezone, "utf8") in page.content
    receive_url = reverse("specimen-receive", args=[timing.specimen_id])
    assert b"Timing hold" in client.get(receive_url).content
    specimen = services.receive(actor=receiver, **arrival(timing.specimen))
    assert specimen.status == Specimen.Status.TIMING
    with pytest.raises(ValidationError, match="changed"):
        _resolve(receiver, timing)  # Review started before acceptance has a different effect.
    services.answer_query(actor=site_user, discrepancy_id=timing.pk, answer="Site verified.")
    assert not eligible_specimens().exists()
    specimen.refresh_from_db()
    assert specimen.status == Specimen.Status.TIMING
    with pytest.raises(ValidationError, match="accepted"):
        services.record_aliquot(
            actor=receiver,
            specimen_id=specimen.pk,
            expected_revision=specimen.revision,
            barcode="CHILD",
            occurred_at=timezone.now(),
            location="Shelf",
        )
    timing.refresh_from_db()
    assert timing.answered_by == site_user and not timing.resolved_at
    resolution_url = reverse("discrepancy-resolve", args=[timing.pk])
    assert b"Decide the timing hold" in client.get(resolution_url).content
    _resolve(receiver, timing, decision="accepted")
    assert eligible_specimens().get() == specimen
    assert client.get(resolution_url).status_code == 302


@pytest.mark.requirement("REC-041")
def test_timing_decision_rechecks_role_and_assignment(receiver, visit, client, account, site_user):
    study = visit.participant.study
    supervisor = account("supervisor", "supervisor")
    analyst = account("analyst", "analyst")
    for user in (supervisor, analyst):
        StudyMember.objects.create(study=study, user=user)
    _outside(visit, site_user)
    item = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    issue = item.discrepancies.get(kind="window")
    url = reverse("discrepancy-resolve", args=[issue.pk])
    client.force_login(receiver)
    revision = client.get(url).context["form"]["expected_revision"].value()
    data = {"expected_revision": revision, "decision": "accepted", "reason": "Timing verified"}
    change_member(
        actor=supervisor,
        study_id=study.pk,
        user_id=receiver.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    assert client.post(url, data).status_code == 404
    client.force_login(analyst)
    assert client.post(url, data).status_code == 403
    for actor in (receiver, analyst, site_user):
        with pytest.raises(PermissionDenied):
            _resolve(actor, issue, decision="accepted")
    item.refresh_from_db()
    assert item.status == Specimen.Status.TIMING
    assert not AuditEvent.objects.filter(
        action__in=["discrepancy.resolved", "specimen.timing_reviewed"]
    ).exists()
    resolved = _resolve(supervisor, issue, decision="accepted")
    assert resolved.resolved_by == supervisor and eligible_specimens().get() == item


@pytest.mark.requirement("REC-042")
def test_timing_hold_requires_one_explicit_choice_and_a_reason(receiver, visit, client):
    _outside(visit, receiver)
    item = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    issue = item.discrepancies.get(kind="window")
    client.force_login(receiver)
    url = reverse("discrepancy-resolve", args=[issue.pk])
    form = client.get(url).context["form"]
    assert not form["decision"].value() and form.fields["decision"].required
    data = {"expected_revision": issue.revision, "reason": "Timing verified"}
    count = AuditEvent.objects.count()
    for choice in ({}, {"decision": ""}, {"decision": "held"}):
        with pytest.raises(ValidationError, match="decision"):
            _resolve(receiver, issue, **choice)
        assert "decision" in client.post(url, {**data, **choice}).context["form"].errors
    duplicate = {**data, "decision": ["rejected", "accepted"]}
    assert "decision" in client.post(url, duplicate).context["form"].errors
    for decision in ("accepted", "rejected"):
        invalid = {**data, "decision": decision, "reason": " "}
        assert "reason" in client.post(url, invalid).context["form"].errors
        with pytest.raises(ValidationError, match="reason"):
            services.resolve_query(actor=receiver, discrepancy_id=issue.pk, **invalid)
    issue.refresh_from_db()
    item.refresh_from_db()
    assert not issue.resolved_at and item.status == Specimen.Status.TIMING
    assert not eligible_specimens().exists()
    assert AuditEvent.objects.count() == count


@pytest.mark.requirement("REC-043", "REC-044")
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_decision_after_site_reply_is_final_and_controls_result_entry(
    receiver, visit, site_user, client, account, decision
):
    _outside(visit, site_user)
    item = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    issue = item.discrepancies.get(kind="window")
    client.force_login(receiver)
    url = reverse("discrepancy-resolve", args=[issue.pk])
    revision = client.get(url).context["form"]["expected_revision"].value()
    services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Earlier time confirmed")
    stale = {"expected_revision": revision, "decision": "accepted", "reason": "Old view"}
    assert b"This record changed" in client.post(url, stale).content
    assert not eligible_specimens().exists()
    issue.refresh_from_db()
    assert issue.answered_by == site_user and not issue.resolved_at
    assert b"Earlier time confirmed" in client.get(url).content
    current = {
        "expected_revision": issue.revision,
        "decision": decision,
        "reason": "Reviewed site reply",
    }
    result = client.post(url, current)
    assert result.url == reverse("specimen-detail", args=[item.pk])
    assert client.post(url, {**current, "decision": "accepted"}).status_code == 302
    with pytest.raises(ValidationError, match="changed"):
        _resolve(receiver, issue, decision="accepted")
    item.refresh_from_db()
    issue.refresh_from_db()
    assert item.status == decision
    assert issue.resolved_by == receiver and issue.resolution == current["reason"]
    _assert_timing_audits(issue, item, receiver, decision)
    detail = client.get(result.url).content.decode()
    assert f"Timing hold to {item.get_status_display()}" in detail
    analyst = account("analyst", "analyst")
    StudyMember.objects.create(study=visit.participant.study, user=analyst)
    args = dict(actor=analyst, specimen_id=item.pk, value="3.20", qc="pass", expected_revision=0)
    if decision == "accepted":
        row = result_worklist(analyst).get()
        assert eligible_specimens().get() == row.specimen == item
        assert row == item.test_requests.get() and row.requirement == item.requirement
        assert submit_result(**args).specimen_id == item.pk
    else:
        assert not eligible_specimens().exists() and not result_worklist(analyst).exists()
        with pytest.raises(PermissionDenied):
            submit_result(**args)
        with pytest.raises(ValidationError, match="Only a declared"):
            services.receive(actor=receiver, **arrival(item))


@pytest.mark.requirement("REC-046")
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_timing_decision_retry_after_audit_failure(
    receiver, visit, site_user, monkeypatch, decision
):
    _outside(visit, site_user)
    item = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    issue = item.discrepancies.get(kind="window")
    issue = services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Time confirmed")
    item.refresh_from_db()
    issue_revision, item_revision = issue.revision, item.revision
    record = services.record_event

    def interrupt(**event):
        record(**event)
        if event["action"] == "specimen.timing_reviewed":
            raise RuntimeError("Timing audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Timing audit failed"):
            _resolve(receiver, issue, decision=decision)
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.revision == issue_revision and item.revision == item_revision
    assert not issue.resolved_at and not issue.resolved_by_id and not issue.resolution
    assert item.status == Specimen.Status.TIMING and not eligible_specimens().exists()
    assert not AuditEvent.objects.filter(
        action__in=["discrepancy.resolved", "specimen.timing_reviewed"]
    ).exists()

    _resolve(receiver, issue, decision=decision)
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.revision == issue_revision + 1 and item.revision == item_revision + 1
    assert issue.answered_by == site_user and issue.answer == "Time confirmed"
    assert (
        issue.resolved_at
        and issue.resolved_by == receiver
        and issue.resolution == "Review complete"
    )
    assert item.status == decision
    _assert_timing_audits(issue, item, receiver, decision)


def test_unreceived_window_question_cannot_silently_discard_a_decision(receiver, visit, client):
    _outside(visit, receiver)
    item = visit.specimens.first()
    issue = item.discrepancies.get(kind="window")
    client.force_login(receiver)
    url = reverse("discrepancy-resolve", args=[issue.pk])
    assert "decision" not in client.get(url).context["form"].fields
    data = {"expected_revision": issue.revision, "reason": "Reviewed", "decision": "rejected"}
    assert client.post(url, data).context["form"].non_field_errors()
    with pytest.raises(ValidationError, match="timing decision"):
        _resolve(receiver, issue, decision="rejected")
    item.refresh_from_db()
    issue.refresh_from_db()
    assert item.status == Specimen.Status.DECLARED and not issue.resolved_at
    _resolve(receiver, issue)
    item.refresh_from_db()
    assert item.status == Specimen.Status.DECLARED and not eligible_specimens().exists()


def test_window_and_unsuitable_decisions_are_independent(receiver, visit):
    _outside(visit, receiver)
    first, second = visit.specimens.order_by("pk")
    for line in (first, second):
        held = services.receive(
            actor=receiver,
            **{
                **arrival(line),
                "decision": "held",
                "conditions": ["clotted"],
                "reason": "Manual review needed",
            },
        )
        timing = held.discrepancies.get(kind="window")
        unsuitable = held.discrepancies.get(kind="unsuitable")
        for issue in (timing, unsuitable):
            with pytest.raises(ValidationError, match="timing decision"):
                _resolve(receiver, issue, decision="accepted")
        if line == first:
            _resolve(receiver, timing)
            held.refresh_from_db()
            assert held.status == Specimen.Status.HELD
            _resolve(receiver, unsuitable)
        else:
            _resolve(receiver, unsuitable)
            timing.refresh_from_db()
            _resolve(receiver, timing)
        held.refresh_from_db()
        assert held.status == Specimen.Status.REJECTED
    assert not eligible_specimens().exists()


def test_timing_question_alone_cannot_reopen_missing_receipt(receiver, visit, client):
    _outside(visit, receiver)
    item = visit.specimens.first()
    missing = services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, reason="Absent"
    )
    _resolve(receiver, missing)
    item.refresh_from_db()
    assert item.discrepancies.filter(resolved_at__isnull=True).get().kind == "window"
    client.force_login(receiver)
    assert client.get(reverse("specimen-receive", args=[item.pk])).status_code == 302
    with pytest.raises(ValidationError, match="already been reconciled"):
        services.receive(actor=receiver, **arrival(item), reason="Unexpected attempt")


@pytest.mark.requirement("POR-007")
def test_site_reply_invalidates_a_pending_late_arrival_form(visit, receiver, site_user):
    services.dispatch(actor=receiver, **manifest(visit))
    item = visit.specimens.first()
    missing = services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, reason="Absent"
    )
    item.refresh_from_db()
    services.answer_query(actor=site_user, discrepancy_id=missing.pk, answer="Follow-up pending")
    with pytest.raises(ValidationError, match="changed"):
        services.receive(actor=receiver, **arrival(item), reason="Check-in complete")
    missing.refresh_from_db()
    assert not missing.resolved_at


@pytest.mark.parametrize("status", [Visit.Status.MISSED, Visit.Status.CANCELLED])
def test_unscheduled_visit_blocks_both_staff_and_site_dispatch(
    receiver, visit, site_user, client, status
):
    change_visit_status(
        actor=receiver,
        study_id=visit.participant.study_id,
        visit_id=visit.pk,
        status=status,
        expected_revision=visit.revision,
        reason="Recorded by study team.",
    )
    for actor in (receiver, site_user):
        with pytest.raises(ValidationError, match="no longer scheduled"):
            services.dispatch(actor=actor, **manifest(visit))
    client.force_login(receiver)
    page = client.get(reverse("reconcile-visit", args=[visit.pk]))
    assert status.label.encode() in page.content
    assert reverse("specimen-dispatch", args=[visit.pk]).encode() not in page.content
    assert client.get(reverse("specimen-dispatch", args=[visit.pk])).status_code == 302
    assert not Shipment.objects.exists()
