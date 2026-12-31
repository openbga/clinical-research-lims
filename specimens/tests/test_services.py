from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from core.models import AuditEvent
from specimens import services
from specimens.forms import DispatchForm
from specimens.models import CustodyEvent, Discrepancy, Shipment, Specimen
from specimens.selectors import (
    eligible_specimens,
    portal_discrepancies,
    portal_specimens,
    staff_specimens,
)
from studies.models import StudyActivity, StudyMember, StudySite
from studies.tests.factories import make_visit

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db


@pytest.mark.requirement("REC-015")
def test_omission_needs_deliberate_confirmation_and_site_only_sees_authorized_records(
    visit, receiver, site_user
):
    values = manifest(visit)
    values["barcodes"][visit.requirements().last().pk] = ""
    with pytest.raises(ValidationError, match="Confirm"):
        services.dispatch(actor=site_user, **values)
    assert not Shipment.objects.exists()
    shipment = services.dispatch(actor=site_user, **values, confirm_omissions=True)
    assert shipment.declared_by == site_user
    omitted = visit.specimens.get(status=Specimen.Status.NOT_SENT)
    assert omitted.barcode is None
    assert not omitted.custody_events.exists()
    issue = portal_discrepancies(site_user).get()
    assert issue.specimen == omitted
    assert issue.kind == Discrepancy.Kind.NOT_SENT
    assert portal_specimens(site_user).count() == 2
    assert not staff_specimens(site_user).exists()
    assert not portal_specimens(receiver).exists()
    assert not eligible_specimens().exists()
    with pytest.raises(ValidationError, match="already"):
        services.dispatch(actor=receiver, **values)
    with pytest.raises(PermissionDenied):
        services.answer_query(actor=receiver, discrepancy_id=issue.pk, answer="Internal reply")
    services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Site explanation")
    with pytest.raises(ValidationError, match="already"):
        services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Overwrite")
    with pytest.raises(ValidationError, match="changed"):
        services.resolve_query(
            actor=receiver, discrepancy_id=issue.pk, expected_revision=issue.revision, reason="Read"
        )
    issue.refresh_from_db()
    assert issue.answer == "Site explanation" and issue.answered_by == site_user
    services.resolve_query(
        actor=receiver, discrepancy_id=issue.pk, expected_revision=issue.revision, reason="Reviewed"
    )
    assert not eligible_specimens().exists()
    for event in AuditEvent.objects.filter(object_type__startswith="specimens."):
        assert "Site explanation" not in str(event.after)
        assert shipment.reference not in str(event.after)
        assert "CODE-" not in str(event.after)


def test_dispatch_form_reconciles_requirement_keys_and_reports_duplicates(visit):
    first, second = visit.requirements()
    data = {
        "dispatched_at": "2020-01-01T10:00",
        "reference": "BOX",
        f"barcode_{first.pk}": "A",
        f"barcode_{second.pk}": "a",
    }
    assert not DispatchForm(data, visit=visit).is_valid()
    data[f"barcode_{second.pk}"] = ""
    assert not DispatchForm(data, visit=visit).is_valid()
    data["confirm_omissions"] = "on"
    form = DispatchForm(data, visit=visit)
    assert form.is_valid()
    assert form.cleaned_data["barcodes"] == {first.pk: "A", second.pk: ""}
    assert not DispatchForm({**data, "barcode_9999": "B"}, visit=visit).is_valid()
    del data[f"barcode_{second.pk}"]
    assert not DispatchForm(data, visit=visit).is_valid()


def test_duplicate_and_stale_manifests_roll_back_all_records(visit, receiver):
    values = manifest(visit)
    services.dispatch(actor=receiver, **values)
    other = make_visit(receiver)
    values = manifest(other, "AAA")
    values["barcodes"][other.requirements().last().pk] = "code-0"
    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError, match="unavailable"):
        services.dispatch(actor=receiver, **values)
    assert not other.specimens.exists()
    assert not Shipment.objects.filter(visit=other).exists()
    assert AuditEvent.objects.count() == before
    values["barcodes"][0] = "EXTRA"
    with pytest.raises(ValidationError, match="requirements"):
        services.dispatch(actor=receiver, **values)


@pytest.mark.requirement("REC-001")
def test_read_and_write_scope_holds_for_unassigned_and_wrong_roles(receiver, visit, account):
    reader = account("reader", "reviewer")
    other = account("unassigned", "client_services")
    biller = account("billing", "billing")
    for user in (reader, biller):
        StudyMember.objects.create(study=visit.participant.study, user=user)
    for user in (reader, other, biller):
        with pytest.raises(PermissionDenied):
            services.dispatch(actor=user, **manifest(visit))
    services.dispatch(actor=receiver, **manifest(visit))
    line = visit.specimens.first()
    assert staff_specimens(reader).count() == 2
    for user in (other, biller):
        assert not staff_specimens(user).exists()
    visit.participant.study.members.filter(user=receiver).update(is_active=False)
    for user in (receiver, reader, other, biller):
        with pytest.raises(PermissionDenied):
            services.receive(actor=user, **arrival(line))
    line.refresh_from_db()
    assert line.status == Specimen.Status.DECLARED


@pytest.mark.requirement("POR-002")
def test_portal_scope_is_rechecked_for_each_action(receiver, visit, site_user):
    other = make_visit(receiver)
    with pytest.raises(PermissionDenied):
        services.dispatch(actor=site_user, **manifest(other))
    services.dispatch(actor=site_user, **manifest(visit))
    line = visit.specimens.first()
    with pytest.raises(PermissionDenied):
        services.receive(actor=site_user, **arrival(line))
    issue = services.mark_missing(
        actor=receiver, specimen_id=line.pk, expected_revision=1, reason="Absent at receipt"
    )
    StudySite.objects.filter(site=visit.participant.site).update(is_active=False)
    assert not portal_discrepancies(site_user).exists()
    with pytest.raises(PermissionDenied):
        services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Cannot reply")


@pytest.mark.requirement("REC-004")
def test_missing_container_requires_a_late_receipt_reason(visit, receiver):
    services.dispatch(actor=receiver, **manifest(visit))
    line = visit.specimens.first()
    stale = arrival(line)
    issue = services.mark_missing(
        actor=receiver, specimen_id=line.pk, expected_revision=1, reason="Absent"
    )
    with pytest.raises(ValidationError, match="changed"):
        services.receive(actor=receiver, **stale)
    line.refresh_from_db()
    with pytest.raises(ValidationError, match="reason"):
        services.receive(actor=receiver, **arrival(line))
    line = services.receive(actor=receiver, **arrival(line), reason="Arrived separately")
    issue.refresh_from_db()
    assert issue.resolution == "Arrived separately"
    assert issue.resolved_by == receiver
    assert eligible_specimens().get() == line
    with pytest.raises(ValidationError):
        services.mark_missing(
            actor=receiver, specimen_id=line.pk, expected_revision=line.revision, reason="Invalid"
        )


@pytest.mark.requirement("REC-002", "REC-003")
def test_receipt_requires_matching_code_chronology_and_decision(visit, receiver):
    shipment = services.dispatch(actor=receiver, **manifest(visit))
    line = visit.specimens.first()
    for patch in (
        {"barcode": "WRONG"},
        {"received_at": timezone.now() + timedelta(hours=1)},
        {"received_at": shipment.dispatched_at - timedelta(seconds=1)},
        {"decision": "aliquot"},
        {"decision": "held"},
        {"location": "  "},
    ):
        with pytest.raises(ValidationError):
            services.receive(actor=receiver, **{**arrival(line), **patch})
    line.refresh_from_db()
    assert not line.received_at
    assert line.custody_events.count() == 1
    assert not Discrepancy.objects.exists()
    assert not eligible_specimens().exists()


def test_holds_are_excluded_after_closure_and_cannot_be_relabelled(visit, receiver):
    services.dispatch(actor=receiver, **manifest(visit))
    first = visit.specimens.first()
    held = services.receive(
        actor=receiver,
        **{
            **arrival(first),
            "decision": "held",
            "conditions": ["clotted"],
            "reason": "Review required",
        },
    )
    extra = services.record_unexpected(
        actor=receiver,
        visit_id=visit.pk,
        barcode="EXTRA",
        specimen_type="Matrix X",
        received_at=timezone.now(),
        location="Reception",
        reason="Not on manifest",
    )
    assert not extra.requirement
    assert held.requirement
    assert not eligible_specimens().exists()
    for item in (held, extra):
        issue = item.discrepancies.get()
        services.resolve_query(
            actor=receiver, discrepancy_id=issue.pk, expected_revision=1, reason="Confirmed refusal"
        )
        item.refresh_from_db()
        assert item.status == Specimen.Status.REJECTED
        with pytest.raises(ValidationError):
            services.receive(actor=receiver, **arrival(item))
    assert not eligible_specimens().exists()


@pytest.mark.requirement("REC-005")
def test_custody_transfer_requires_a_different_location(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    receipt = arrival(visit.specimens.first())
    item = services.receive(actor=receiver, **receipt)
    history = list(item.custody_events.all())
    transfer = dict(
        actor=receiver,
        specimen_id=item.pk,
        expected_revision=item.revision,
        occurred_at=timezone.now(),
    )
    with pytest.raises(ValidationError, match="different location"):
        services.record_custody(**transfer, location=receipt["location"])
    assert list(item.custody_events.all()) == history
    moved = services.record_custody(**transfer, location="Shelf 1")
    assert moved.location == "Shelf 1"
    assert list(item.custody_events.all()) == [*history, moved]


def test_aliquot_and_custody_are_independent_of_manifest_counts(receiver, visit, site_user):
    services.dispatch(actor=site_user, **manifest(visit))
    parent = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    child = services.record_aliquot(
        actor=receiver,
        specimen_id=parent.pk,
        expected_revision=parent.revision,
        occurred_at=timezone.now(),
        barcode="ALIQUOT-1",
        location="Shelf 2",
    )
    assert child.parent == parent
    assert list(eligible_specimens()) == [parent]
    assert child not in portal_specimens(site_user)
    values = dict(
        actor=receiver,
        specimen_id=child.pk,
        expected_revision=1,
        occurred_at=timezone.now(),
        location="Shelf 3",
    )
    services.record_custody(**values)
    assert list(child.custody_events.values_list("location", flat=True)) == ["Shelf 2", "Shelf 3"]
    with pytest.raises(ValidationError, match="changed"):
        services.record_custody(**values)
    with pytest.raises(ValidationError, match="precede"):
        services.record_custody(
            **{
                **values,
                "expected_revision": 2,
                "occurred_at": child.received_at - timedelta(hours=1),
            }
        )


def test_audit_failure_cancels_the_dispatch(visit, receiver, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Audit failed")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failed"):
        services.dispatch(actor=receiver, **manifest(visit))
    assert not Shipment.objects.exists()
    assert not Specimen.objects.exists()


def test_database_preserves_evidence_on_update_or_delete(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    for modify in (
        lambda: Shipment.objects.update(reference="REWRITE"),
        lambda: CustodyEvent.objects.all().delete(),
        lambda: Specimen.objects.update(barcode="REWRITE"),
    ):
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            modify()


@pytest.mark.requirement("POR-005", "POR-010")
def test_site_reply_can_be_retried_after_audit_failure(visit, receiver, site_user, monkeypatch):
    services.dispatch(actor=site_user, **manifest(visit))
    specimen = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        reason="Absent",
    )
    activity = StudyActivity.objects.get(study_id=visit.participant.study_id)
    reply = dict(actor=site_user, discrepancy_id=issue.pk, answer="Sent separately")
    events = AuditEvent.objects.filter(action="discrepancy.answered")
    record = services.record_event

    def fail_after_insert(**kwargs):
        record(**kwargs)
        raise RuntimeError("Audit failed")

    def revisions():
        issue.refresh_from_db()
        specimen.refresh_from_db()
        activity.refresh_from_db()
        return issue.revision, specimen.revision, activity.revision

    before = revisions()
    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="Audit failed"):
            services.answer_query(**reply)
    assert revisions() == before
    assert issue.answer == "" and issue.answered_by is None and issue.answered_at is None
    assert not events.exists()

    services.answer_query(**reply)
    assert revisions() == tuple(revision + 1 for revision in before)
    assert issue.answer == reply["answer"] and issue.answered_at and not issue.resolved_at
    event = events.get()
    assert event.actor == issue.answered_by == site_user
    assert event.study_id == visit.participant.study_id
    assert event.object_type == "specimens.discrepancy" and event.object_id == str(issue.pk)
    assert event.before == {} and event.after == {"answered": True} and event.reason == ""


@pytest.mark.requirement("POR-008")
def test_database_retains_each_attributed_discrepancy_record(receiver, visit, site_user):
    services.dispatch(actor=site_user, **manifest(visit))
    issue = services.mark_missing(
        actor=receiver, specimen_id=visit.specimens.first().pk, expected_revision=1, reason="Absent"
    )
    issue = services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Site report")
    rows = Discrepancy.objects.filter(pk=issue.pk)
    for change in (
        {"answer": "Different"},
        {"finding": "Different"},
        {"answered_by": receiver},
        {"answered_at": issue.answered_at + timedelta(minutes=1)},
    ):
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            rows.update(**change)
    services.resolve_query(
        actor=receiver, discrepancy_id=issue.pk, expected_revision=issue.revision, reason="Closed"
    )
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        rows.update(resolution="Changed")
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        rows.delete()


@pytest.mark.requirement("REC-022")
def test_assignment_requires_active_receiving_team_membership(visit, receiver, account):
    services.dispatch(actor=receiver, **manifest(visit))
    issue = services.mark_missing(
        actor=receiver, specimen_id=visit.specimens.first().pk, expected_revision=1, reason="Absent"
    )
    reader = account("viewer", "analyst")
    StudyMember.objects.create(study=visit.participant.study, user=reader)
    other = account("other", "client_services")
    assign = dict(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="follow_up",
    )
    for ineligible in (other, reader):
        with pytest.raises(ValidationError, match="active member"):
            services.assign_query(**assign, assignee=ineligible)
    member = StudyMember.objects.create(study=visit.participant.study, user=other, is_active=False)
    with pytest.raises(ValidationError, match="active member"):
        services.assign_query(**assign, assignee=other)
    member.is_active = True
    member.save(update_fields=["is_active"])
    other.is_active = False
    other.save(update_fields=["is_active"])
    with pytest.raises(ValidationError, match="active member"):
        services.assign_query(**assign, assignee=other)
    other.is_active = True
    other.save(update_fields=["is_active"])
    assigned = services.assign_query(**assign, assignee=other)
    assert assigned.assigned_to == other
    with pytest.raises(ValidationError, match="changed"):
        services.assign_query(**assign, assignee=receiver)
    assert AuditEvent.objects.get(action="discrepancy.assigned").reason == "Follow up with the site"
