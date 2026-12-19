"""Keep the current inventory and its attributed history in one transaction."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from accounts.roles import require_role
from core.audit import record_event, snapshot
from core.concurrency import check_original_state

from .models import Lot, Material
from .permissions import MANAGERS, RECEIVERS


def _actor(actor, roles):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, *roles)
    return actor


def _reason(reason):
    if not reason.strip() or len(reason.strip()) > 500:
        raise ValidationError({"reason": _("Enter a reason of up to 500 characters.")})
    return reason.strip()


def _save(actor, obj, action, *, before=None, reason=""):
    obj.full_clean(validate_constraints=False)
    if before:
        reason = _reason(reason)
        if before == snapshot(obj):
            raise ValidationError(_("Change at least one value."))
        obj.revision += 1
    try:
        with transaction.atomic():
            obj.save()
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "kit_material_code":
            raise ValidationError({"code": _("This material code is already in use.")}) from exc
        if constraint == "kit_lot_number":
            raise ValidationError(
                {"number": _("This lot already exists for this material.")}
            ) from exc
        raise
    record_event(
        actor=actor, obj=obj, action=action, before=before, after=snapshot(obj), reason=reason
    )
    return obj


@transaction.atomic
def save_material(
    *,
    actor,
    code,
    description,
    unit,
    storage,
    expires,
    material_id=None,
    original_state=None,
    reason="",
):
    actor = _actor(actor, MANAGERS)
    material = Material()
    before = None
    if material_id is not None:
        material = Material.objects.select_for_update().get(pk=material_id)
        check_original_state(material, original_state)
        before = snapshot(material)
        if material.lots.exists():
            if expires != material.expires:
                raise ValidationError(
                    {"expires": _("The expiry rule is fixed after the first lot.")}
                )
            if unit.strip() != material.unit:
                raise ValidationError({"unit": _("The unit is fixed after the first lot.")})
    material.code = code.strip()
    material.description = description.strip()
    material.unit = unit.strip()
    material.storage = storage.strip()
    material.expires = expires
    return _save(
        actor,
        material,
        "kit.material_corrected" if before else "kit.material_created",
        before=before,
        reason=reason,
    )


def _quantity(value):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValidationError({"quantity": _("Enter an exact quantity.")})
    return value


@transaction.atomic
def receive_lot(
    *, actor, material_id, number, received, reference, expiry, quantity, original_state=None
):
    actor = _actor(actor, RECEIVERS)
    material = Material.objects.select_for_update().get(pk=material_id)
    check_original_state(material, original_state)
    if _quantity(quantity) <= 0:
        raise ValidationError({"quantity": _("Enter a positive quantity.")})
    lot = Lot(
        material=material,
        number=number.strip(),
        received=received,
        reference=reference.strip(),
        expiry=expiry,
        quantity=quantity,
    )
    # The first receipt fixes the unit and expiry rule. Invalidate any material
    # forms opened before that decision, under the same lock as corrections.
    if not material.lots.exists():
        material.revision += 1
        material.save(update_fields=["revision"])
    return _save(actor, lot, "kit.lot_received")


def _locked_lot(lot_id, original_state, material_state):
    lot = Lot.objects.select_related("material").select_for_update().get(pk=lot_id)
    check_original_state(lot.material, material_state)
    check_original_state(lot, original_state)
    return lot


@transaction.atomic
def correct_lot(
    *,
    actor,
    lot_id,
    number,
    received,
    reference,
    expiry,
    reason,
    original_state=None,
    material_state=None,
):
    actor = _actor(actor, RECEIVERS)
    lot = _locked_lot(lot_id, original_state, material_state)
    before = snapshot(lot)
    lot.number = number.strip()
    lot.received = received
    lot.reference = reference.strip()
    lot.expiry = expiry
    return _save(actor, lot, "kit.lot_corrected", before=before, reason=reason)


@transaction.atomic
def adjust_stock(*, actor, lot_id, quantity, reason, original_state=None, material_state=None):
    actor = _actor(actor, RECEIVERS)
    lot = _locked_lot(lot_id, original_state, material_state)
    before = snapshot(lot)
    if lot.quantity == _quantity(quantity):
        raise ValidationError({"quantity": _("Enter a different quantity.")})
    lot.quantity = quantity
    return _save(actor, lot, "kit.stock_adjusted", before=before, reason=reason)


@transaction.atomic
def change_state(*, actor, lot_id, state, reason, original_state=None, material_state=None):
    actor = _actor(actor, MANAGERS)
    lot = _locked_lot(lot_id, original_state, material_state)
    if lot.state == state:
        raise ValidationError({"state": _("Choose a different status.")})
    before = snapshot(lot)
    lot.state = state
    lot.state_reason = _reason(reason)
    return _save(actor, lot, "kit.status_changed", before=before, reason=reason)
