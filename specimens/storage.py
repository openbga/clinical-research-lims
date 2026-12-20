"""Storage configuration and study-scoped movements of retained containers."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from accounts.roles import require_role
from core.audit import record_event, snapshot
from core.concurrency import check_original_state
from studies.locking import advance_activity
from studies.permissions import lock_study_scope

from .models import CustodyEvent, Specimen, StorageBox, StoragePlacement, StorageUnit
from .permissions import RECEIVE_ROLES, STORAGE_MANAGERS
from .services import STALE, _check_time, _movement, _require_available, _text, _touch


def _manager(actor):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, *STORAGE_MANAGERS)
    return actor


def _create(actor, obj, action):
    obj.full_clean(validate_constraints=False)
    try:
        with transaction.atomic():
            obj.save(force_insert=True)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint in ("storage_unit_code", "storage_box_code"):
            raise ValidationError({"code": _("This storage code is already in use.")}) from exc
        raise
    record_event(actor=actor, obj=obj, action=action, after=snapshot(obj))
    return obj


@transaction.atomic
def create_unit(*, actor, code, name, condition):
    actor = _manager(actor)
    unit = StorageUnit(
        code=_text(code, "code", 32), name=_text(name, "name", 80), condition=condition
    )
    return _create(actor, unit, "storage.unit_created")


def _unit(unit_id):
    unit = StorageUnit.objects.select_for_update().filter(pk=unit_id, retired=False).first()
    if not unit:
        raise ValidationError(_("Choose an active storage unit."))
    return unit


@transaction.atomic
def create_box(*, actor, unit_id, code, rows, columns):
    actor = _manager(actor)
    unit = _unit(unit_id)
    if any(type(n) is not int or not 1 <= n <= 100 for n in (rows, columns)):
        raise ValidationError(_("Enter 1 to 100 rows and columns."))
    box = StorageBox(unit=unit, code=_text(code, "code", 32), rows=rows, columns=columns)
    return _create(actor, box, "storage.box_created")


def _retire(actor, obj, action, reason):
    if obj.placements.exists():
        raise ValidationError(_("Move all containers out before retiring this location."))
    obj.retired = True
    obj.save(update_fields=["retired"])
    record_event(
        actor=actor,
        obj=obj,
        action=action,
        before={"retired": False},
        after={"retired": True},
        reason=_text(reason, "reason"),
    )
    return obj


def retirement_target(unit):
    # Boxes are never removed or reassigned. Each addition changes the newest
    # identity and invalidates an open confirmation covering the entire unit.
    return unit.boxes.order_by("-pk").first() or unit


@transaction.atomic
def retire_unit(*, actor, unit_id, reason, original_state=None):
    actor = _manager(actor)
    unit = _unit(unit_id)
    check_original_state(retirement_target(unit), original_state)
    for box in unit.boxes.select_for_update().filter(retired=False):
        _retire(actor, box, "storage.box_retired", reason)
    return _retire(actor, unit, "storage.unit_retired", reason)


@transaction.atomic
def retire_box(*, actor, box_id, reason):
    actor = _manager(actor)
    box = StorageBox.objects.select_for_update().filter(pk=box_id, retired=False).first()
    if not box:
        raise ValidationError(_("Choose an active box."))
    return _retire(actor, box, "storage.box_retired", reason)


def _container(actor, specimen_id, expected_revision, occurred_at):
    # Storage remains writable after closeout. Serialize with assignment
    # changes and invalidate any pending closeout confirmation as usual.
    study_id = (
        Specimen.objects.filter(pk=specimen_id)
        .values_list("visit__participant__study_id", flat=True)
        .first()
    )
    study = lock_study_scope(actor, study_id, *RECEIVE_ROLES)
    specimen = (
        Specimen.objects.select_for_update(of=("self",))
        .select_related("requirement", "parent__requirement", "disposition_item__execution")
        .get(pk=specimen_id, visit__participant__study=study)
    )
    if specimen.revision != expected_revision:
        raise ValidationError(STALE)
    if hasattr(getattr(specimen, "disposition_item", None), "execution"):
        raise ValidationError(_("Disposition has already been recorded for this container."))
    if not specimen.can_store:
        raise ValidationError(_("Only an accepted container or aliquot can enter storage."))
    latest = specimen.custody_events.last()
    _check_time(occurred_at, "occurred_at", latest.occurred_at if latest else specimen.received_at)
    advance_activity(study.pk)
    _touch(specimen)
    return specimen


def _position(unit, box_id, row, column, occurred_at):
    if box_id is None:
        if row is not None or column is not None:
            raise ValidationError({"box_id": _("Choose a box for this position.")})
        return None
    box = unit.boxes.select_for_update().filter(pk=box_id, retired=False).first()
    if not box:
        raise ValidationError({"box_id": _("Choose an active box in this unit.")})
    for key, value, limit in (("row", row, box.rows), ("column", column, box.columns)):
        if type(value) is not int or not 1 <= value <= limit:
            raise ValidationError(
                {key: _("Enter a position from 1 to %(limit)s.") % {"limit": limit}}
            )
    if box.placements.filter(row=row, column=column).exists():
        raise ValidationError(_("This position is occupied. Choose another position."))
    # Even a vacant position cannot be reused before its previous occupant left.
    # The box lock serializes arrivals. Movements of one specimen are serialized
    # under its own lock, including two entered with the same event time.
    previous = (
        CustodyEvent.objects.filter(box=box, row=row, column=column)
        .only("specimen_id")
        .order_by("-pk")
        .first()
    )
    if previous:
        departure = (
            CustodyEvent.objects.filter(
                specimen_id=previous.specimen_id,
                pk__gt=previous.pk,
                kind__in=(
                    CustodyEvent.Kind.MOVE,
                    CustodyEvent.Kind.TAKE_OUT,
                    CustodyEvent.Kind.DISPOSE,
                ),
            )
            .order_by("pk")
            .values_list("occurred_at", flat=True)
            .first()
        )
        if not departure or occurred_at < departure:
            raise ValidationError(
                {"occurred_at": _("This position was not yet free at that time.")}
            )
    return box


@transaction.atomic
def store(
    *,
    actor,
    specimen_id,
    expected_revision,
    occurred_at,
    unit_id,
    box_id=None,
    row=None,
    column=None,
    reason="",
):
    actor = hold_actor(actor)
    specimen = _container(actor, specimen_id, expected_revision, occurred_at)
    unit = _unit(unit_id)
    required = specimen.storage_requirement.storage_condition
    reason = reason.strip()
    if required and required != unit.condition and not reason:
        raise ValidationError(
            {"reason": _("Explain why the storage condition differs from the requirement.")}
        )
    if reason:
        reason = _text(reason, "reason")
    current = getattr(specimen, "placement", None)
    if current and (current.unit_id, current.box_id, current.row, current.column) == (
        unit_id,
        box_id,
        row,
        column,
    ):
        raise ValidationError(_("Choose a different storage location."))
    box = _position(unit, box_id, row, column, occurred_at)
    address = dict(unit=unit, box=box, row=row, column=column)
    placement, created = StoragePlacement.objects.update_or_create(
        specimen=specimen, defaults=address
    )
    kind = CustodyEvent.Kind.STORE if created else CustodyEvent.Kind.MOVE
    return _movement(
        actor, specimen, kind, occurred_at, placement.location, storage_reason=reason, **address
    )


@transaction.atomic
def take_out(*, actor, specimen_id, expected_revision, occurred_at, location):
    actor = hold_actor(actor)
    specimen = _container(actor, specimen_id, expected_revision, occurred_at)
    current = getattr(specimen, "placement", None)
    _require_available(specimen)
    if current is None:
        raise ValidationError(_("This container is not in storage."))
    location = _text(location, "location", 120)
    if location == current.location:
        raise ValidationError({"location": _("Enter a different location.")})
    current.delete()
    return _movement(actor, specimen, CustodyEvent.Kind.TAKE_OUT, occurred_at, location)
