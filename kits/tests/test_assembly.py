"""Assembly, label issuance and independent batch review share a permanent code namespace."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from core.models import AuditEvent
from kits import assembly, definitions, services
from kits.models import BatchReview, CodeReservation, KitBatch, Lot, Material
from kits.tests.test_definitions import values
from kits.tests.test_inventory import staff
from specimens.models import Shipment, Specimen
from specimens.services import dispatch
from studies.locking import StudyLocked
from studies.models import StudyCloseout
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


def ready_kit(supervisor, visit, material):
    draft = definitions.create_definition(
        supervisor,
        visit.plan,
        **values(visit.plan, material),
        extras=[(material, Decimal("0.250"))],
    )
    return definitions.approve_definition(supervisor, draft, expected_revision=1, reason="Agreed")


def choices(kit, lot):
    return {line.pk: lot for line in kit.lines.all()}


@pytest.fixture
def supervisor():
    return staff("supervisor")


@pytest.fixture
def receiver():
    return staff("client_services")


@pytest.fixture
def visit(supervisor, receiver):
    return make_visit(supervisor, receiver)


@pytest.fixture
def lot(receiver):
    material = Material.objects.create(
        code="B1", description="Blue cap", unit="each", storage="Dry"
    )
    return services.receive_lot(
        actor=receiver,
        material_id=material.pk,
        number="CAP-1",
        quantity=Decimal("12.625"),
        received=timezone.localdate(),
        expiry=timezone.localdate() + timedelta(days=30),
        reference="REF-1",
    )


@pytest.fixture
def kit(supervisor, visit, lot):
    return ready_kit(supervisor, visit, lot.material)


@pytest.fixture
def batch(receiver, kit, lot):
    return assembly.assemble(receiver, kit, count=1, choices=choices(kit, lot))


def test_earliest_expiry_and_shared_lot_deducted_once(kit, receiver, lot):
    early = services.receive_lot(
        actor=receiver,
        material_id=lot.material_id,
        number="CAP-2",
        quantity=Decimal("1.250"),
        received=lot.received,
        expiry=lot.expiry - timedelta(days=10),
        reference="REF-2",
    )
    assert list(assembly.available_lots(kit.lines.all())) == [early, lot]
    selection = choices(kit, lot)
    selection[kit.lines.get(container=None).pk] = early
    batch = assembly.assemble(receiver, kit, count=5, choices=selection)
    assert batch.assembler == receiver and batch.expiry == early.expiry
    assert batch.count == batch.kits.count() == 5
    container_lines = set(kit.lines.exclude(container=None).values_list("pk", flat=True))
    for item in batch.kits.all():
        assert set(item.containers.values_list("line_id", flat=True)) == container_lines
    assert CodeReservation.objects.count() == 15
    lot.refresh_from_db()
    early.refresh_from_db()
    assert lot.quantity == Decimal("1.375") and early.quantity == 0
    assert lot.revision == early.revision == 2
    used = AuditEvent.objects.filter(action="kit.stock_used", actor=receiver)
    assert used.count() == 2
    event = used.get(object_id=str(lot.pk))
    assert event.before["quantity"] == "12.625" and event.after["quantity"] == "1.375"
    assert len(assembly.history(batch).get(action="kit.assembled").after["components"]) == 3


def test_shortage_stale_selection_and_retired_kit(supervisor, receiver, kit, lot):
    selection = choices(kit, lot)
    for count in (0, True, assembly.MAX_LABELS // 3 + 1):
        with pytest.raises(ValidationError, match="batch size"):
            assembly.assemble(receiver, kit, count=count, choices=selection)
    with pytest.raises(ValidationError, match="each component"):
        assembly.assemble(receiver, kit, count=1, choices={})
    # Each component alone fits, but together they would use 15 units.
    with pytest.raises(ValidationError, match="too little"):
        assembly.assemble(receiver, kit, count=6, choices=selection)
    services.adjust_stock(actor=receiver, lot_id=lot.pk, quantity=Decimal("20"), reason="Count")
    with pytest.raises(ValidationError, match="changed"):
        assembly.assemble(receiver, kit, count=1, choices=selection)
    lot.refresh_from_db()
    definitions.retire_definition(supervisor, kit, expected_revision=2, reason="Replace")
    with pytest.raises(ValidationError, match="approved"):
        assembly.assemble(receiver, kit, count=1, choices=selection)
    assert not KitBatch.objects.exists()
    assert not CodeReservation.objects.exists()


@pytest.mark.parametrize("status", ["expired", "today", "used", "quarantined", "withdrawn"])
def test_unavailable_lot_is_hidden_and_refused(supervisor, receiver, kit, lot, status):
    if status in {"expired", "today"}:
        Lot.objects.filter(pk=lot.pk).update(
            expiry=timezone.localdate() - timedelta(days=int(status == "expired"))
        )
    elif status == "used":
        services.adjust_stock(actor=receiver, lot_id=lot.pk, quantity=Decimal(0), reason="Used")
    else:
        services.change_state(actor=supervisor, lot_id=lot.pk, state=status, reason="Check")
    lot.refresh_from_db()
    assert not assembly.available_lots(kit.lines.all()).exists()
    with pytest.raises(ValidationError, match="unavailable"):
        assembly.assemble(receiver, kit, count=1, choices=choices(kit, lot))
    assert not KitBatch.objects.exists()


def test_each_write_requires_role_assignment_and_open_study(supervisor, receiver, kit, lot, batch):
    manager = staff("study_manager")
    kit.study.members.create(user=manager)
    kit.study.members.filter(user=supervisor).update(is_active=False)
    for account in [manager, supervisor]:
        with pytest.raises(PermissionDenied):
            assembly.assemble(account, kit, count=1, choices=choices(kit, lot))
        with pytest.raises(PermissionDenied):
            assembly.review(account, batch, accepted=True)
        with pytest.raises(PermissionDenied):
            assembly.issue_labels(account, batch)
    StudyCloseout.objects.create(
        study=kit.study, actor=manager, revision=1, locked=True, checklist={}, reason="Done"
    )
    with pytest.raises(StudyLocked):
        assembly.assemble(receiver, kit, count=1, choices=choices(kit, lot))
    with pytest.raises(StudyLocked):
        assembly.review(receiver, batch, accepted=True)
    with pytest.raises(StudyLocked):
        assembly.issue_labels(receiver, batch)
    assert assembly.history(batch).count() == 1


@pytest.mark.requirement("KIT-003")
def test_independent_check_reprint_and_history(batch, supervisor, receiver):
    assert batch.status == "Assembled"
    assembly.issue_labels(receiver, batch)
    with pytest.raises(ValidationError, match="reason"):
        assembly.issue_labels(receiver, batch, reason=" ")
    assembly.issue_labels(supervisor, batch, reason="Sheet damaged")
    with pytest.raises(PermissionDenied):
        assembly.review(receiver, batch, accepted=True)
    with pytest.raises(DatabaseError), transaction.atomic():
        BatchReview.objects.create(batch=batch, reviewer=receiver, accepted=True)
    assembly.review(supervisor, batch, accepted=True)
    with pytest.raises(ValidationError, match="already"):
        assembly.review(supervisor, batch, accepted=False, reason="Replace")
    batch.refresh_from_db()
    assert batch.review.accepted and batch.review.reviewer == supervisor
    assert "in stock" in batch.status
    assert [(e.actor, e.action, e.reason) for e in assembly.history(batch)] == [
        (receiver, "kit.assembled", ""),
        (receiver, "kit.labels", ""),
        (supervisor, "kit.reprint", "Sheet damaged"),
        (supervisor, "kit.checked", ""),
    ]
    with pytest.raises(DatabaseError), transaction.atomic():
        BatchReview.objects.filter(batch=batch).update(accepted=False, reason="Rewrite")
    with pytest.raises(DatabaseError), transaction.atomic():
        batch.components.update(number="Changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        batch.kits.get().containers.all().delete()


def register(visit, receiver, barcode):
    first, second = visit.requirements()
    dispatch(
        actor=receiver,
        visit_id=visit.pk,
        reference="SHIP-1",
        dispatched_at=timezone.now(),
        barcodes={first.pk: barcode, second.pk: "A-1"},
    )


def test_recalled_lot_blocks_check_and_void_codes_stay_reserved(
    supervisor, receiver, batch, lot, visit
):
    item = batch.kits.get()
    codes = [item.code, item.containers.first().code.lower()]
    services.change_state(actor=supervisor, lot_id=lot.pk, state="withdrawn", reason="Recall")
    with pytest.raises(ValidationError, match="unavailable"):
        assembly.review(supervisor, batch, accepted=True)
    with pytest.raises(ValidationError, match="reason"):
        assembly.review(supervisor, batch, accepted=False, reason=" ")
    for code in codes:
        with pytest.raises(ValidationError, match="unavailable"):
            register(visit, receiver, code)
    assembly.review(supervisor, batch, accepted=False, reason="Recall")
    assert assembly.history(batch).get(action="kit.rejected").reason == "Recall"
    with pytest.raises(ValidationError, match="void"):
        assembly.issue_labels(receiver, batch)
    for code in codes:
        with pytest.raises(ValidationError, match="unavailable"):
            register(visit, receiver, code)
    assert not Shipment.objects.exists() and not Specimen.objects.exists()
    lot.refresh_from_db()
    assert lot.quantity == Decimal("10.125")


def test_existing_specimen_forces_fresh_codes_without_double_deduction(
    monkeypatch, visit, receiver, lot, kit
):
    register(visit, receiver, "c000000000002")
    numbers = iter([1, 2, 3, 4, 5, 6])
    monkeypatch.setattr(assembly, "randbelow", lambda limit: next(numbers))
    batch = assembly.assemble(receiver, kit, count=1, choices=choices(kit, lot))
    assert batch.kits.get().code == "K000000000004"
    assert set(CodeReservation.objects.values_list("barcode", flat=True)) == {
        "C000000000002",
        "K000000000004",
        "C000000000005",
        "C000000000006",
    }
    lot.refresh_from_db()
    assert lot.quantity == Decimal("10.125")
    assert AuditEvent.objects.filter(action="kit.stock_used").count() == 1


@pytest.mark.requirement("KIT-004")
def test_audit_failure_rolls_back_stock_batch_and_codes(monkeypatch, receiver, lot, kit):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(assembly, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        assembly.assemble(receiver, kit, count=1, choices=choices(kit, lot))
    lot.refresh_from_db()
    assert lot.quantity == Decimal("12.625") and lot.revision == 1
    assert not KitBatch.objects.exists()
    assert not CodeReservation.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_assembly_across_studies_cannot_spend_stock_twice(
    receiver, supervisor, kit, lot
):
    second_visit = make_visit(supervisor, code="TRIAL-02")
    other = ready_kit(supervisor, second_visit, lot.material)
    ready = Barrier(2, timeout=10)

    def assemble(actor, definition):
        try:
            selection = choices(definition, lot)
            ready.wait()
            assembly.assemble(actor, definition, count=3, choices=selection)
        except ValidationError as error:
            assert "changed" in str(error)
            return False
        finally:
            connections.close_all()
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(assemble, [receiver, supervisor], [kit, other], timeout=30))
    assert outcomes.count(True) == 1
    lot.refresh_from_db()
    assert lot.quantity == Decimal("5.125") and lot.revision == 2
    assert KitBatch.objects.count() == 1
    assert CodeReservation.objects.count() == 9
    assert AuditEvent.objects.filter(action="kit.stock_used").count() == 1
