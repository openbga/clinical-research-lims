"""Stored material stays traceable after closeout without reopening other writes."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import services, storage
from specimens.models import CustodyEvent, StorageBox, StoragePlacement, StorageUnit
from studies.locking import StudyLocked
from studies.models import StudyCloseout

from .factories import arrival, manifest
from .test_views import route, shown

pytestmark = pytest.mark.django_db


@pytest.fixture
def supervisor(account):
    return account("storekeeper", "supervisor")


@pytest.fixture
def unit(supervisor):
    return storage.create_unit(actor=supervisor, code="U-1", name="Archive", condition="ambient")


@pytest.fixture
def box(supervisor, unit):
    return storage.create_box(actor=supervisor, unit_id=unit.pk, code="BX", rows=3, columns=2)


@pytest.fixture
def item(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    return services.receive(actor=receiver, **arrival(visit.specimens.first()))


def movement(item):
    return dict(specimen_id=item.pk, expected_revision=item.revision, occurred_at=timezone.now())


@pytest.mark.requirement("RET-001", "REC-036")
def test_storage_moves_are_atomic_and_invalidate_pending_custody(
    item, receiver, unit, box, supervisor, monkeypatch
):
    original = movement(item)
    position = dict(unit_id=unit.pk, box_id=box.pk, row=2, column=1)
    placed = storage.store(actor=receiver, **original, **position)
    assert placed.location == "U-1 · BX · 2,1"
    assert placed.kind == "store" and placed.box == box and placed.unit == unit
    event = AuditEvent.objects.get(
        object_type="specimens.custodyevent", object_id=str(placed.pk), action="custody.recorded"
    )
    assert event.actor == receiver and event.after == {"kind": "store", "specimen": item.pk}
    with pytest.raises(ValidationError, match="changed"):
        storage.store(actor=receiver, **original, unit_id=unit.pk)
    item.refresh_from_db()
    with pytest.raises(ValidationError, match="storage"):
        services.record_custody(actor=receiver, **movement(item), location="Room B")
    with pytest.raises(ValidationError, match="different"):
        storage.store(actor=receiver, **movement(item), **position)
    with pytest.raises(ValidationError, match="precede"):
        storage.take_out(
            actor=receiver,
            location="Bench",
            **{**movement(item), "occurred_at": placed.occurred_at - timedelta(minutes=1)},
        )
    with pytest.raises(ValidationError, match="Move all"):
        storage.retire_unit(actor=supervisor, unit_id=unit.pk, reason="R1")

    def fail(**kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError):
            storage.take_out(actor=receiver, **movement(item), location="Bench")
    assert StoragePlacement.objects.get().location == placed.location
    assert item.custody_events.last() == placed
    moved = storage.store(actor=receiver, **movement(item), unit_id=unit.pk)
    assert moved.kind == "move" and moved.location == unit.code and not box.placements.exists()
    with pytest.raises(ValidationError, match="Move all"):
        storage.retire_unit(actor=supervisor, unit_id=unit.pk, reason="R1")
    box.refresh_from_db()
    assert not box.retired
    item.refresh_from_db()
    taken = storage.take_out(actor=receiver, **movement(item), location="Station 3")
    assert taken.kind == "take_out" and not unit.placements.exists()
    item.refresh_from_db()
    returned = storage.store(actor=receiver, **movement(item), **position)
    assert returned.kind == "store" and returned.location == placed.location
    for records, change in [
        (CustodyEvent.objects.filter(pk=placed.pk), {"row": 1}),
        (StorageUnit.objects.all(), {"condition": "frozen"}),
        (StorageBox.objects.all(), {"columns": 1}),
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            records.update(**change)


def test_position_bounds_and_retirement(receiver, item, supervisor, unit, box):
    other = storage.create_unit(actor=supervisor, code="U-2", name="South", condition="ambient")
    details = dict(actor=receiver, **movement(item))
    for target, container, row, column in (
        (unit, box.pk, 0, 1),
        (unit, box.pk, 1, 3),
        (unit, box.pk, None, 2),
        (unit, None, 2, None),
        (other, box.pk, 2, 2),
    ):
        with pytest.raises(ValidationError):
            storage.store(**details, unit_id=target.pk, box_id=container, row=row, column=column)
    storage.retire_unit(actor=supervisor, unit_id=unit.pk, reason="EX-3")
    assert AuditEvent.objects.get(action="storage.box_retired").reason == "EX-3"
    assert AuditEvent.objects.get(action="storage.unit_retired").actor == supervisor
    assert StorageBox.objects.get().retired
    with pytest.raises(ValidationError):
        storage.store(**details, unit_id=unit.pk)
    with pytest.raises(ValidationError):
        storage.create_box(actor=supervisor, unit_id=unit.pk, code="New", rows=1, columns=1)
    assert not StoragePlacement.objects.exists()


@pytest.mark.requirement("RET-010", "RET-011")
def test_locked_study_aliquot_inherits_condition_and_scope(client, item, receiver, supervisor):
    study = item.visit.participant.study
    study.members.create(user=supervisor)
    other = storage.create_unit(actor=supervisor, code="FR", name="North", condition="frozen")
    child = services.record_aliquot(
        actor=receiver, **movement(item), barcode="AL-1", location="Bench"
    )
    StudyCloseout.objects.create(
        study=study, actor=supervisor, revision=1, reason="EX-1", locked=True, checklist={}
    )
    client.force_login(receiver)
    record = route("specimen-detail", child)
    store = route("specimen-store", child)
    shown(client.get(record), "Study locked", "Store or move", "Ambient")
    form = client.get(store)
    shown(form, "Ambient", "Storage unit")
    assert b"data-vr-keep" not in form.content
    data = dict(expected_revision=1, unit_id=other.pk, occurred_at=timezone.now().isoformat())
    shown(client.post(store, data), "Explain why")
    assert not StoragePlacement.objects.filter(specimen=child).exists()
    data["reason"] = "EX-17"
    assert client.post(store, data).url == record
    shown(client.get(record), "EX-17", "Frozen", "Take out for analysis")
    placed = child.custody_events.get(kind="store")
    assert placed.storage_reason == "EX-17" and placed.unit == other
    shown(client.post(store, data), "This record changed")
    assert "EX-17" not in str(
        AuditEvent.objects.filter(action="custody.recorded").values_list("after")
    )
    child.refresh_from_db()
    with pytest.raises(StudyLocked):
        services.record_custody(actor=receiver, **movement(child), location="Test")
    storage.take_out(actor=supervisor, **movement(child), location="STATION-2")
    shown(client.get(reverse("specimen-list"), {"q": "AL-1"}), "STATION-2")
    child.refresh_from_db()
    data.update(expected_revision=child.revision, occurred_at=timezone.now().isoformat())
    study.members.filter(user=receiver).update(is_active=False)
    assert client.post(store, data).status_code == 404
    with pytest.raises(PermissionDenied):
        storage.store(actor=receiver, **movement(child), unit_id=other.pk, reason="EX-17")
    assert not StoragePlacement.objects.filter(specimen=child).exists()
    assert child.custody_events.last().kind == "take_out"


def test_staff_roles_status_and_active_lookups(client, item, box, account, receiver, site_user):
    reader = account("reader", "analyst")
    item.visit.participant.study.members.create(user=reader)
    lookups = [reverse("lookup", args=[f"storage-{name}"]) for name in ("units", "boxes")]
    for user in (site_user, reader):
        client.force_login(user)
        for path in [*lookups, route("specimen-store", item), route("specimen-take-out", item)]:
            assert client.get(path).status_code == 403
        with pytest.raises(PermissionDenied):
            storage.store(actor=user, **movement(item), unit_id=box.unit_id)
    with pytest.raises(PermissionDenied):
        storage.retire_box(actor=receiver, box_id=box.pk, reason="R1")
    pending = item.visit.specimens.get(status="declared")
    with pytest.raises(ValidationError, match="accepted"):
        storage.store(actor=receiver, **movement(pending), unit_id=box.unit_id)
    client.force_login(receiver)
    StorageBox.objects.bulk_create(
        [StorageBox(unit=box.unit, code=f"L-{n}", rows=1, columns=1) for n in range(21)]
    )
    StorageBox.objects.create(unit=box.unit, code="L-99", retired=True, rows=1, columns=1)
    assert client.get(lookups[0], {"q": "Archive"}).json()["results"][0]["value"] == str(
        box.unit_id
    )
    assert client.get(lookups[1], {"q": "U-1 L-"}).json()["more"]
    assert len(client.get(lookups[1], {"q": "L-", "page": 2}).json()["results"]) == 1


@pytest.mark.parametrize("leave", ["move", "take_out"])
@pytest.mark.requirement("RET-002")
def test_reuse_cannot_overlap_earlier_custody(receiver, item, box, leave):
    second = services.receive(
        actor=receiver, **arrival(item.visit.specimens.get(status="declared"))
    )
    position = dict(unit_id=box.unit_id, box_id=box.pk, row=1, column=1)
    departure = timezone.now() - timedelta(minutes=10)
    storage.store(
        actor=receiver,
        specimen_id=item.pk,
        expected_revision=item.revision,
        occurred_at=departure - timedelta(minutes=20),
        **position,
    )
    item.refresh_from_db()
    data = dict(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, occurred_at=departure
    )
    if leave == "move":
        storage.store(**data, unit_id=box.unit_id)
    else:
        storage.take_out(**data, location="Bench")
    next_item = dict(actor=receiver, specimen_id=second.pk, expected_revision=second.revision)
    with pytest.raises(ValidationError, match="not yet free"):
        storage.store(**next_item, **position, occurred_at=departure - timedelta(minutes=1))
    storage.store(**next_item, **position, occurred_at=departure)
    assert box.placements.get().specimen == second


def test_missing_manager_is_denied():
    with pytest.raises(PermissionDenied):
        storage.create_unit(actor=None, code="F", name="Freezer", condition="frozen")
