"""Competing changes to declarations, discrepancies, custody, aliquots and storage placements."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connections
from django.utils import timezone

from clients.models import PortalAccess
from core.models import AuditEvent
from specimens import services, storage
from specimens.models import (
    CustodyEvent,
    Shipment,
    Specimen,
    StorageBox,
    StoragePlacement,
    StorageUnit,
)
from studies.models import StudyMember
from studies.tests.factories import make_visit

from .factories import arrival, make_specimen, manifest

pytestmark = pytest.mark.django_db(transaction=True)


def _race(first, second):
    ready = Barrier(2, timeout=10)

    def attempt(operation):
        try:
            ready.wait()
            operation()
        except ValidationError as error:
            return str(error)
        else:
            return ""
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        return tuple(pool.map(attempt, (first, second)))


def test_overlapping_barcodes_on_two_studies_save_one_complete_manifest(receiver, visit):
    other = make_visit(receiver, code="OTHER-STUDY")
    first = manifest(visit)
    second = manifest(other)
    # The reservation order must not depend on which requirement appears first on the form.
    second["barcodes"] = dict(
        zip(second["barcodes"], reversed(second["barcodes"].values()), strict=True)
    )
    outcomes = _race(
        lambda: services.dispatch(actor=receiver, **first),
        lambda: services.dispatch(actor=receiver, **second),
    )
    assert outcomes.count("") == 1
    assert "unavailable" in "".join(outcomes)
    saved = Shipment.objects.get()
    assert saved.visit.specimens.count() == Specimen.objects.count() == 2
    assert CustodyEvent.objects.count() == 2


@pytest.mark.requirement("REC-019")
def test_site_and_staff_compete_to_declare_one_manifest(receiver, visit, site_user):
    site = manifest(visit, "SITE")
    staff = manifest(visit, "STAFF")
    outcomes = _race(
        lambda: services.dispatch(actor=site_user, **site),
        lambda: services.dispatch(actor=receiver, **staff),
    )
    assert outcomes.count("") == 1 and "already has a manifest" in "".join(outcomes)
    actor, values = (site_user, site) if not outcomes[0] else (receiver, staff)
    shipment = Shipment.objects.get(visit=visit)
    assert shipment.declared_by == actor and shipment.reference == values["reference"]
    assert dict(visit.specimens.values_list("requirement_id", "barcode")) == values["barcodes"]
    event = AuditEvent.objects.get(action="shipment.declared")
    assert event.actor == actor and event.object_id == str(shipment.pk)
    assert event.after == {"visit": visit.pk}


@pytest.mark.requirement("REC-025")
def test_competing_assignments_save_one_owner_and_reason(account, receiver, visit):
    supervisor = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=supervisor)
    services.dispatch(actor=receiver, **manifest(visit))
    item = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, reason="Missing"
    )
    item.refresh_from_db()
    revisions = issue.revision, item.revision

    def assign(actor, owner, reason):
        services.assign_query(
            actor=actor,
            discrepancy_id=issue.pk,
            expected_revision=issue.revision,
            assignee=owner,
            reason=reason,
        )

    outcomes = _race(
        lambda: assign(receiver, supervisor, "handover"),
        lambda: assign(supervisor, receiver, "follow_up"),
    )
    assert outcomes.count("") == 1 and "changed" in "".join(outcomes)
    if not outcomes[0]:
        actor, owner, reason = receiver, supervisor, "Hand over responsibility"
    else:
        actor, owner, reason = supervisor, receiver, "Follow up with the site"
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.assigned_to == owner
    assert (issue.revision, item.revision) == (revisions[0] + 1, revisions[1] + 1)
    event = AuditEvent.objects.get(action="discrepancy.assigned")
    assert event.actor == actor and event.object_id == str(issue.pk)
    assert event.before == {"assigned_to": None} and event.after == {"assigned_to": owner.pk}
    assert event.reason == reason


@pytest.mark.requirement("POR-009")
def test_competing_site_replies_save_one_answer_and_its_audit(account, visit, receiver, site_user):
    site = visit.participant.site
    other = account("second_site_user", client=site.client)
    PortalAccess.objects.create(user=other, client=site.client).sites.add(site)
    services.dispatch(actor=site_user, **manifest(visit))
    specimen = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        reason="Absent",
    )
    revision = issue.revision
    first = (site_user, "Sent separately")
    second = (other, "Checking dispatch")

    def reply(actor, answer):
        services.answer_query(actor=actor, discrepancy_id=issue.pk, answer=answer)

    outcomes = _race(lambda: reply(*first), lambda: reply(*second))
    assert outcomes.count("") == 1 and "already" in "".join(outcomes)
    winner = first if not outcomes[0] else second
    issue.refresh_from_db()
    assert (issue.answered_by, issue.answer) == winner
    assert issue.answered_at and issue.revision == revision + 1
    event = AuditEvent.objects.get(action="discrepancy.answered")
    assert event.actor == issue.answered_by and event.object_id == str(issue.pk)


@pytest.mark.requirement("POR-007")
def test_late_arrival_cannot_close_a_missing_question_with_an_unseen_reply(
    receiver, visit, site_user
):
    services.dispatch(actor=site_user, **manifest(visit))
    specimen = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        reason="Absent",
    )
    specimen.refresh_from_db()
    values = arrival(specimen)
    reply_error, receipt_error = _race(
        lambda: services.answer_query(
            actor=site_user, discrepancy_id=issue.pk, answer="Site check"
        ),
        lambda: services.receive(actor=receiver, **values, reason="Late arrival"),
    )
    assert bool(reply_error) != bool(receipt_error)
    assert "changed" in (reply_error or receipt_error)
    issue.refresh_from_db()
    specimen.refresh_from_db()
    if reply_error:
        assert specimen.status == Specimen.Status.ACCEPTED
        assert issue.resolved_by == receiver and not issue.answered_at
    else:
        assert specimen.status == Specimen.Status.MISSING
        assert issue.answered_by == site_user and not issue.resolved_at


@pytest.mark.requirement("REC-011")
def test_competing_arrival_corrections_save_only_the_winner(account, receiver, visit):
    supervisor = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=supervisor)
    services.dispatch(actor=receiver, **manifest(visit))
    line = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    original = line.arrival
    revision = line.revision

    def correct(actor, temperature, reason):
        services.correct_arrival(
            actor=actor,
            specimen_id=line.pk,
            expected_revision=revision,
            temperature=temperature,
            reason=reason,
        )

    first = (receiver, "outside", "EX-1")
    second = (supervisor, "as_required", "EX-2")
    outcomes = _race(lambda: correct(*first), lambda: correct(*second))
    assert outcomes.count("") == 1 and "changed" in "".join(outcomes)
    winner = first if not outcomes[0] else second
    line.refresh_from_db()
    assert line.revision == revision + 1
    current = line.arrival
    assert list(line.arrivals.all()) == [current, original]
    assert (current.recorded_by, current.temperature, current.reason) == winner
    event = AuditEvent.objects.get(action="specimen.arrival_corrected")
    assert event.actor == current.recorded_by and event.object_id == str(line.pk)
    assert event.after == {"arrival": current.pk}


@pytest.mark.requirement("REC-045")
def test_competing_timing_decisions_save_one_outcome_and_both_audits(account, receiver, visit):
    supervisor = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=supervisor)
    values = manifest(visit)
    services.dispatch(
        actor=receiver, **values, collected_at=values["dispatched_at"] - timedelta(days=2)
    )
    item = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    issue = item.discrepancies.get(kind="window")
    issue_revision, item_revision = issue.revision, item.revision

    def decide(actor, decision, reason):
        services.resolve_query(
            actor=actor,
            discrepancy_id=issue.pk,
            expected_revision=issue_revision,
            decision=decision,
            reason=reason,
        )

    first = (receiver, "accepted", "Exception approved")
    second = (supervisor, "rejected", "Outside agreed window")
    outcomes = _race(lambda: decide(*first), lambda: decide(*second))
    assert outcomes.count("") == 1 and "record changed" in "".join(outcomes)
    winner = first if not outcomes[0] else second
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.revision == issue_revision + 1 and item.revision == item_revision + 1
    assert issue.resolved_at and (issue.resolved_by, item.status, issue.resolution) == winner
    resolution = AuditEvent.objects.get(action="discrepancy.resolved")
    transition = AuditEvent.objects.get(action="specimen.timing_reviewed")
    assert resolution.actor == transition.actor == issue.resolved_by
    assert resolution.object_id == str(issue.pk) and transition.object_id == str(item.pk)
    assert resolution.after == {"resolved": True, "timing_decision": item.status}
    assert transition.before == {"status": "timing"} and transition.after == {"status": item.status}


@pytest.mark.requirement("REC-031")
def test_competing_aliquot_entries_use_one_parent_revision(account, receiver, visit):
    supervisor = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=supervisor)
    parent = make_specimen(visit)
    revision = parent.revision

    def register(actor, barcode, location):
        services.record_aliquot(
            actor=actor,
            specimen_id=parent.pk,
            expected_revision=revision,
            occurred_at=timezone.now(),
            barcode=barcode,
            location=location,
        )

    first = (receiver, "AL-1", "Shelf A")
    second = (supervisor, "AL-2", "Shelf B")
    outcomes = _race(lambda: register(*first), lambda: register(*second))
    assert outcomes.count("") == 1 and "record changed" in "".join(outcomes)
    winner = first if not outcomes[0] else second
    parent.refresh_from_db()
    assert parent.revision == revision + 1
    child = parent.aliquots.get()
    movement = CustodyEvent.objects.get()
    assert movement.specimen == child and movement.kind == CustodyEvent.Kind.ALIQUOT
    assert (movement.recorded_by, child.barcode, movement.location) == winner
    registration = AuditEvent.objects.get(action="specimen.registered")
    custody = AuditEvent.objects.get(action="custody.recorded")
    assert registration.actor == custody.actor == movement.recorded_by
    assert registration.object_id == str(child.pk) and custody.object_id == str(movement.pk)


@pytest.mark.requirement("REC-039")
def test_competing_transfers_record_one_location_and_its_audit(account, receiver, visit):
    supervisor = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=supervisor)
    item = make_specimen(visit)
    revision = item.revision
    instant = timezone.now()

    def move(actor, location):
        services.record_custody(
            actor=actor,
            specimen_id=item.pk,
            expected_revision=revision,
            occurred_at=instant,
            location=location,
        )

    first = (receiver, "Bench A")
    second = (supervisor, "Bench B")
    outcomes = _race(lambda: move(*first), lambda: move(*second))
    assert outcomes.count("") == 1 and "record changed" in "".join(outcomes)
    winner = first if not outcomes[0] else second
    item.refresh_from_db()
    assert item.revision == revision + 1
    moved = item.custody_events.get()
    assert moved.kind == CustodyEvent.Kind.TRANSFER and moved.occurred_at == instant
    assert (moved.recorded_by, moved.location) == winner
    audit = AuditEvent.objects.get(action="custody.recorded")
    assert audit.actor == moved.recorded_by and audit.object_id == str(moved.pk)
    assert audit.after == {"specimen": item.pk, "kind": "transfer"}


@pytest.mark.requirement("RET-008")
def test_studies_competing_for_one_position(receiver, visit):
    unit = StorageUnit.objects.create(code="U", name="North", condition="ambient")
    box = StorageBox.objects.create(unit=unit, code="B", rows=1, columns=1)
    first = make_specimen(visit)
    second = make_specimen(make_visit(receiver, code="SECOND"))

    def place(specimen):
        storage.store(
            actor=receiver,
            specimen_id=specimen.pk,
            expected_revision=1,
            occurred_at=timezone.now(),
            unit_id=unit.pk,
            box_id=box.pk,
            row=1,
            column=1,
        )

    outcomes = _race(lambda: place(first), lambda: place(second))
    assert outcomes.count("") == 1 and "occupied" in "".join(outcomes)
    winner, loser = (first, second) if not outcomes[0] else (second, first)
    placement = StoragePlacement.objects.get()
    event = CustodyEvent.objects.get()
    assert placement.specimen == event.specimen == winner
    assert placement.location == event.location == "U · B · 1,1"
    assert event.kind == "store"
    audit = AuditEvent.objects.get(action="custody.recorded")
    assert audit.object_id == str(event.pk) and audit.actor == receiver
    winner.refresh_from_db()
    loser.refresh_from_db()
    assert (winner.revision, loser.revision) == (2, 1)


@pytest.mark.requirement("RET-009")
def test_move_and_removal_compete_for_one_revision(receiver, visit):
    unit = StorageUnit.objects.create(code="U", name="North", condition="ambient")
    box = StorageBox.objects.create(unit=unit, code="B", rows=1, columns=1)
    specimen = make_specimen(visit)
    placed = storage.store(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        occurred_at=timezone.now(),
        unit_id=unit.pk,
    )
    specimen.refresh_from_db()
    revision = specimen.revision
    movement = dict(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=revision,
        occurred_at=timezone.now(),
    )
    move_error, removal_error = _race(
        lambda: storage.store(**movement, unit_id=unit.pk, box_id=box.pk, row=1, column=1),
        lambda: storage.take_out(**movement, location="Bench"),
    )
    assert bool(move_error) != bool(removal_error)
    assert "record changed" in (move_error or removal_error)
    specimen.refresh_from_db()
    assert specimen.revision == revision + 1
    event = specimen.custody_events.exclude(pk=placed.pk).get()
    if move_error:
        assert event.kind == "take_out" and event.location == "Bench"
        assert not StoragePlacement.objects.exists()
    else:
        assert event.kind == "move" and event.location == "U · B · 1,1"
        assert specimen.placement.location == event.location
    audits = AuditEvent.objects.filter(action="custody.recorded")
    assert sorted(audits.values_list("object_id", flat=True)) == sorted(
        [str(placed.pk), str(event.pk)]
    )
