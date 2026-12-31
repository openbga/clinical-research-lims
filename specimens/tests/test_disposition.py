"""Retained containers leave custody exactly once against a reviewed instruction."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from core.models import AuditEvent
from specimens import disposition, services, storage
from specimens.models import (
    DispositionApproval,
    DispositionExecution,
    DispositionItem,
    StorageBox,
    StoragePlacement,
    StorageUnit,
)
from studies.locking import StudyLocked
from studies.models import StudyCloseout
from studies.tests.factories import make_visit

from .factories import arrival, make_specimen, manifest
from .test_concurrency import _race

pytestmark = pytest.mark.django_db


@pytest.fixture
def study(visit):
    return visit.participant.study


@pytest.fixture
def manager(study, account):
    actor = account("manager", "study_manager")
    study.members.create(user=actor)
    return actor


@pytest.fixture
def supervisor(study, account):
    actor = account("supervisor", "supervisor")
    study.members.create(user=actor)
    return actor


@pytest.fixture
def primary(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    return services.receive(actor=receiver, **arrival(visit.specimens.first()))


def instruct(actor, study, *, action="destroy", source="sponsor", **scope):
    return disposition.record_instruction(
        actor=actor, study_id=study.pk, action=action, source=source, reference="INS-1", **scope
    )


def movement(specimen):
    return dict(
        specimen_id=specimen.pk, expected_revision=specimen.revision, occurred_at=timezone.now()
    )


def execute(actor, item, *, when=None, **evidence):
    return disposition.execute_disposition(
        actor=actor,
        item_id=item.pk,
        expected_revision=item.specimen.revision,
        occurred_at=when or timezone.now(),
        **evidence,
    )


@pytest.mark.requirement("RET-017")
def test_retention_correction_requires_current_terms_and_reason(
    study, manager, supervisor, receiver
):
    values = dict(study_id=study.pk, agreement="AGR-2", expected_previous=None)
    for invalid in [
        dict(kind="years", years=0),
        dict(kind="years", years=1, until=timezone.localdate()),
        dict(kind="instruction", years=3),
        dict(kind="date"),
        dict(kind="other"),
    ]:
        with pytest.raises(ValidationError):
            disposition.record_retention(actor=manager, **values, **invalid)
    with pytest.raises(PermissionDenied):
        disposition.record_retention(actor=receiver, **values, kind="instruction")
    first = disposition.record_retention(actor=manager, **values, kind="instruction")
    with pytest.raises(ValidationError, match="changed"):
        disposition.record_retention(actor=manager, **values, kind="years", years=2)
    values["expected_previous"] = first.pk
    with pytest.raises(ValidationError, match="reason"):
        disposition.record_retention(actor=supervisor, **values, kind="years", years=2)
    second = disposition.record_retention(
        actor=supervisor, **values, kind="years", years=2, reason="Revised terms"
    )
    event = AuditEvent.objects.get(action="retention.recorded", object_id=str(second.pk))
    assert event.actor == supervisor and event.reason == second.reason == "Revised terms"
    assert event.before == {"rule": first.pk}
    with pytest.raises(ValidationError, match="changed"):
        disposition.record_retention(
            actor=manager, **values, kind="years", years=3, reason="Earlier proposal"
        )
    values["expected_previous"] = second.pk
    final = disposition.record_retention(
        actor=manager, **values, kind="date", until=timezone.localdate(), reason="New end date"
    )
    assert list(study.retention_rules.all()) == [final, second, first]
    with pytest.raises(DatabaseError), transaction.atomic():
        study.retention_rules.filter(pk=first.pk).update(agreement="New")


@pytest.mark.requirement("RET-019", "REC-037")
def test_instruction_freezes_participant_and_types_including_aliquots(
    study, visit, primary, manager, receiver
):
    other = make_specimen(make_visit(study=study, site=visit.participant.site))
    second = services.receive(actor=receiver, **arrival(visit.specimens.get(status="declared")))
    child = services.record_aliquot(
        actor=receiver, **movement(primary), barcode="T-1", location="Lab"
    )
    instruction = instruct(
        manager,
        study,
        source="withdrawal",
        participant_id=visit.participant_id,
        specimen_types=[primary.specimen_type],
    )
    assert set(instruction.items.values_list("specimen_id", flat=True)) == {primary.pk, child.pk}
    assert not hasattr(other, "disposition_item") and not hasattr(second, "disposition_item")
    with pytest.raises(ValidationError, match="already covers"):
        instruct(manager, study)
    primary.refresh_from_db()
    with pytest.raises(ValidationError, match="instruction"):
        services.record_aliquot(actor=receiver, **movement(primary), barcode="T-2", location="Lab")
    with pytest.raises(ValidationError, match="instruction"):
        services.record_custody(actor=receiver, **movement(child), location="Other")
    unit = StorageUnit.objects.create(code="UNIT", name="Storage", condition="ambient")
    storage.store(actor=receiver, **movement(primary), unit_id=unit.pk)
    primary.refresh_from_db()
    with pytest.raises(ValidationError, match="instruction"):
        storage.take_out(actor=receiver, **movement(primary), location="Bench")
    assert unit.placements.get().specimen == primary


@pytest.mark.requirement("RET-018")
def test_scope_must_match_retained_material_in_the_selected_study(
    primary, manager, study, receiver
):
    site = study.study_sites.get()
    other = make_visit(code="OTHER")
    make_specimen(other)
    for invalid in [
        dict(site_id=other.participant.study.study_sites.get().pk),
        dict(participant_id=other.participant_id),
        dict(site_id=site.pk, participant_id=primary.visit.participant_id),
        dict(specimen_types=["unknown", primary.specimen_type]),
        dict(source="withdrawal"),
        dict(destination="REF-1"),
        dict(action="ship"),
    ]:
        with pytest.raises(ValidationError):
            instruct(manager, study, **invalid)
    make_specimen(make_visit(study=study))
    instruction = instruct(manager, study, site_id=site.pk, action="ship", destination="DEPOT-3")
    assert instruction.items.get().specimen == primary
    pending = primary.visit.specimens.get(status="declared")
    later = services.receive(actor=receiver, **(arrival(pending) | {"received_at": timezone.now()}))
    assert later.status == "accepted"
    assert instruction.items.get().specimen == primary
    assert not hasattr(later, "disposition_item")


@pytest.mark.requirement("RET-004", "RET-020")
def test_scope_and_separation_of_duties(
    primary, study, supervisor, manager, receiver, site_user, account
):
    outsider = account("elsewhere", "supervisor")
    for denied in (receiver, site_user, outsider):
        with pytest.raises(PermissionDenied):
            instruct(denied, study)
    instruction = instruct(supervisor, study)
    item = instruction.items.get()
    with pytest.raises(ValidationError, match="Another supervisor"):
        disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    for denied in (receiver, manager, site_user, outsider):
        with pytest.raises(PermissionDenied):
            disposition.approve_instruction(actor=denied, instruction_id=instruction.pk)
    with pytest.raises(ValidationError, match="approve"):
        execute(receiver, item, method="M1")
    study.members.create(user=outsider)
    disposition.approve_instruction(actor=outsider, instruction_id=instruction.pk)
    with pytest.raises(ValidationError, match="changed"):
        disposition.approve_instruction(actor=outsider, instruction_id=instruction.pk)
    assignment = study.members.filter(user=receiver)
    assert assignment.update(is_active=False) == 1
    for denied in (receiver, manager, site_user):
        with pytest.raises(PermissionDenied):
            execute(denied, item, method="M1")
    assert not DispositionExecution.objects.exists()
    assert not AuditEvent.objects.filter(action="disposition.executed").exists()
    assignment.update(is_active=True)
    assert execute(receiver, item, method="M1").recorded_by == receiver


@pytest.mark.requirement("RET-021")
def test_failed_approval_audit_leaves_instruction_pending_until_retry(
    primary, study, manager, supervisor, receiver, monkeypatch
):
    instruction = instruct(manager, study)
    item = instruction.items.get(specimen=primary)
    record_event = disposition.record_event

    def fail_after_insert(**kwargs):
        event = record_event(**kwargs)
        assert event.action == "disposition.approved"
        assert DispositionApproval.objects.get().instruction == instruction
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(disposition, "record_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    events = AuditEvent.objects.filter(action="disposition.approved")
    assert not DispositionApproval.objects.exists()
    assert not events.exists()
    with pytest.raises(ValidationError, match="approve"):
        execute(receiver, item, method="M1")
    assert not DispositionExecution.objects.exists()
    assert not primary.custody_events.filter(kind="dispose").exists()

    approval = disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    assert DispositionApproval.objects.get() == approval
    assert approval.instruction == instruction and approval.approved_by == supervisor
    event = events.get()
    assert event.actor == supervisor and event.object_id == str(approval.pk)
    assert event.object_type == "specimens.dispositionapproval"
    assert event.after == {"study": study.pk, "instruction": instruction.pk}
    assert execute(receiver, item, method="M1").recorded_by == receiver


@pytest.mark.requirement("RET-022")
@pytest.mark.parametrize(
    ("action", "destination", "location"),
    [("return", "", "Returned to site"), ("ship", "DEPOT-1", "Shipped")],
)
def test_return_or_shipment_requires_current_custody(
    study, primary, manager, supervisor, action, destination, location
):
    instruction = instruct(manager, study, action=action, destination=destination)
    disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    item = instruction.items.select_related("specimen").get()
    with pytest.raises(ValidationError, match="only to destruction"):
        execute(supervisor, item, method="M1")
    for code, kind in (("UNIT-1", "store"), ("UNIT-2", "move")):
        unit = StorageUnit.objects.create(code=code, name=code, condition="ambient")
        event = storage.store(actor=supervisor, **movement(item.specimen), unit_id=unit.pk)
        assert event.kind == kind
        with pytest.raises(ValidationError, match="changed"):
            execute(supervisor, item)
        assert unit.placements.get().specimen == primary
        assert primary.custody_events.last() == event
        assert not DispositionExecution.objects.exists()
        item.specimen.refresh_from_db()
    assert execute(supervisor, item).custody.display_location == location
    assert not StoragePlacement.objects.filter(specimen=primary).exists()


@pytest.mark.requirement("RET-005")
def test_destroy_after_closeout_keeps_history_releases_position_and_rolls_back_on_audit_failure(
    study, primary, manager, receiver, supervisor, monkeypatch
):
    unit = StorageUnit.objects.create(code="UNIT", name="Storage", condition="ambient")
    box = StorageBox.objects.create(unit=unit, code="BX", rows=1, columns=1)
    position = dict(unit_id=unit.pk, box_id=box.pk, row=1, column=1)
    placed = storage.store(
        actor=receiver,
        **{**movement(primary), "occurred_at": timezone.now() - timedelta(minutes=20)},
        **position,
    )
    new = make_specimen(make_visit(receiver, code="STUDY-2"))
    StudyCloseout.objects.create(
        study=study, actor=supervisor, revision=1, reason="EX-1", locked=True, checklist={}
    )
    with pytest.raises(StudyLocked):
        disposition.record_retention(
            actor=manager,
            study_id=study.pk,
            kind="instruction",
            agreement="A",
            expected_previous=None,
        )
    instruction = instruct(manager, study, source="expiry")
    item = instruction.items.select_related("specimen").get()
    approval = disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    with pytest.raises(ValidationError, match="witness"):
        execute(receiver, item)
    with pytest.raises(ValidationError, match="precede approval"):
        execute(receiver, item, when=approval.approved_at - timedelta(minutes=2), witness="W3")
    with pytest.raises(ValidationError, match="future"):
        execute(receiver, item, when=timezone.now() + timedelta(minutes=2), witness="W3")

    def fail(**kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(disposition, "record_event", fail)
        with pytest.raises(RuntimeError):
            execute(receiver, item, witness="W3")
    assert box.placements.get().specimen == primary
    assert primary.custody_events.last() == placed
    assert not DispositionExecution.objects.exists()
    execution = execute(
        receiver, item, when=approval.approved_at.replace(second=0, microsecond=0), witness="W3"
    )
    assert execution.occurred_at == approval.approved_at
    assert execution.recorded_by == receiver and execution.witness == "W3"
    assert execution.custody.kind == "dispose" and execution.custody.display_location == "Destroyed"
    assert list(primary.custody_events.all())[-2:] == [placed, execution.custody]
    assert not box.placements.exists()
    assert AuditEvent.objects.get(action="disposition.approved").actor == supervisor
    assert AuditEvent.objects.get(action="disposition.recorded").actor == manager
    event = AuditEvent.objects.get(action="disposition.executed")
    assert event.actor == receiver and event.after["custody"] == execution.custody_id
    assert "W3" not in str(event.after)
    primary.refresh_from_db()
    with pytest.raises(ValidationError, match="already been recorded"):
        storage.store(actor=receiver, **movement(primary), **position)
    with pytest.raises(ValidationError, match="changed"):
        execute(receiver, item, method="EX")
    for record in [instruction, approval, item, execution]:
        with pytest.raises(DatabaseError), transaction.atomic():
            type(record).objects.filter(pk=record.pk).update(id=record.pk)
    with pytest.raises(ValidationError, match="not yet free"):
        storage.store(
            actor=receiver, **{**movement(new), "occurred_at": new.received_at}, **position
        )
    storage.store(actor=receiver, **movement(new), **position)
    assert box.placements.get().specimen == new


@pytest.mark.requirement("RET-023", "RET-024")
@pytest.mark.django_db(transaction=True)
def test_concurrent_instruction_and_execution_each_commit_once(
    study, primary, manager, supervisor, receiver, account
):
    second = account("second", "study_manager")
    study.members.create(user=second)
    outcomes = _race(lambda: instruct(manager, study), lambda: instruct(second, study))
    assert outcomes.count("") == 1 and "already covers" in "".join(outcomes)
    instruction = study.disposition_instructions.get()
    assert instruction.recorded_by == (manager, second)[outcomes.index("")]
    event = AuditEvent.objects.get(action="disposition.recorded")
    assert event.actor == instruction.recorded_by and event.object_id == str(instruction.pk)
    item = DispositionItem.objects.select_related("specimen").get()
    assert item.instruction == instruction and item.specimen == primary
    disposition.approve_instruction(actor=supervisor, instruction_id=item.instruction_id)
    outcomes = _race(
        lambda: execute(receiver, item, method="EX-2"),
        lambda: execute(supervisor, item, method="EX-1"),
    )
    assert outcomes.count("") == 1 and "changed" in "".join(outcomes)
    execution = DispositionExecution.objects.get()
    assert execution.item == item
    assert execution.custody == primary.custody_events.get(kind="dispose")
    assert execution.recorded_by == (receiver, supervisor)[outcomes.index("")]
    assert execution.method == ("EX-2", "EX-1")[outcomes.index("")]
    event = AuditEvent.objects.get(action="disposition.executed")
    assert event.actor == execution.recorded_by and event.object_id == str(execution.pk)
    assert event.after["custody"] == execution.custody_id
    custody_event = AuditEvent.objects.get(action="custody.recorded", after__kind="dispose")
    assert custody_event.actor == execution.recorded_by
    assert custody_event.object_id == str(execution.custody_id)
