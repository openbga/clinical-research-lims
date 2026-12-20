"""Batch assembly consumes stock once. Review and label issues only append history."""

from collections import Counter
from secrets import randbelow

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from core.audit import record_event, snapshot
from core.models import AuditEvent
from studies.permissions import lock_study

from .models import (
    AssembledKit,
    BatchLot,
    BatchReview,
    ContainerCode,
    KitBatch,
    KitDefinition,
    Lot,
    kit_used,
)
from .permissions import RECEIVERS
from .services import _reason

# Bound the number of barcodes generated and rendered in a single response.
MAX_LABELS = 1000


def available_lots(lines):
    return Lot.objects.filter(
        Q(expiry=None) | Q(expiry__gt=timezone.localdate()),
        material_id__in={line.material_id for line in lines},
        state=Lot.State.AVAILABLE,
        quantity__gt=0,
    ).order_by("expiry", "pk")


def _code(prefix):
    return f"{prefix}{randbelow(10**12):012d}"


def _reserve(batch, lines):
    # The same unique index also arbitrates concurrent specimen registrations.
    for _attempt in range(3):
        try:
            with transaction.atomic():
                kits = AssembledKit.objects.bulk_create(
                    AssembledKit(batch=batch, code=_code("K")) for _i in range(batch.count)
                )
                ContainerCode.objects.bulk_create(
                    ContainerCode(kit=kit, line=line, code=_code("C"))
                    for kit in kits
                    for line in lines
                    if line.container_id
                )
            return
        except IntegrityError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != "23505":
                raise
    raise ValidationError(_("Could not reserve unique codes. Try again."))


def _choose_lots(lines, choices, count):
    if not lines or set(choices) != {line.pk for line in lines}:
        raise ValidationError(_("Choose a lot for each component."))
    lots = {
        lot.pk: lot
        for lot in Lot.objects.select_related("material")
        .select_for_update(of=("self",))
        .filter(pk__in={choice.pk for choice in choices.values()})
        .order_by("pk")
    }
    today = timezone.localdate()
    amounts = Counter()
    for line in lines:
        choice = choices[line.pk]
        lot = lots.get(choice.pk)
        if (
            lot is None
            or lot.material_id != line.material_id
            or lot.material.unit != line.unit
            or lot.revision != choice.revision
            or lot.state != Lot.State.AVAILABLE
            or lot.stock_status(today)
        ):
            raise ValidationError(_("A lot changed or is unavailable. Choose the lots again."))
        amounts[lot.pk] += count * line.quantity
        if amounts[lot.pk] > lot.quantity:
            raise ValidationError(
                _("Lot %(lot)s has too little stock for the whole batch.") % {"lot": lot.number}
            )
    return lots, amounts


@transaction.atomic
def assemble(actor, definition, *, count, choices):
    actor = hold_actor(actor)
    study = lock_study(actor, definition.study_id, *RECEIVERS)
    definition = KitDefinition.objects.filter(
        pk=definition.pk, study=study, state=KitDefinition.State.APPROVED
    ).first()
    if not definition:
        raise ValidationError(_("Choose an approved kit."))
    lines = list(definition.lines.all())
    limit = MAX_LABELS // (1 + sum(bool(line.container_id) for line in lines))
    if type(count) is not int or not 1 <= count <= limit:
        raise ValidationError(_("Enter a batch size between 1 and %(limit)s.") % {"limit": limit})
    lots, amounts = _choose_lots(lines, choices, count)
    expiry = min((lot.expiry for lot in lots.values() if lot.expiry), default=None)
    batch = KitBatch.objects.create(
        definition=definition, assembler=actor, count=count, expiry=expiry
    )
    components = []
    for line in lines:
        lot = lots[choices[line.pk].pk]
        components.append(
            BatchLot(batch=batch, line=line, lot=lot, number=lot.number, expiry=lot.expiry)
        )
    BatchLot.objects.bulk_create(components)
    _reserve(batch, lines)
    for lot in lots.values():
        before = snapshot(lot)
        lot.quantity -= amounts[lot.pk]
        lot.revision += 1
        lot.save(update_fields=["quantity", "revision"])
        record_event(
            actor=actor, obj=lot, action="kit.stock_used", before=before, after=snapshot(lot)
        )
    record_event(
        actor=actor,
        obj=batch,
        action="kit.assembled",
        after={**snapshot(batch), "components": [snapshot(c) for c in components]},
    )
    return batch


def _locked(actor, batch):
    actor = hold_actor(actor)
    study = lock_study(actor, batch.definition.study_id, *RECEIVERS)
    current = KitBatch.objects.filter(pk=batch.pk, definition__study=study).first()
    if not current:
        raise PermissionDenied
    return actor, current


@transaction.atomic
def review(actor, batch, *, accepted, reason=""):
    actor, batch = _locked(actor, batch)
    if batch.assembler_id == actor.pk:
        raise PermissionDenied
    if hasattr(batch, "review"):
        raise ValidationError(_("Another account has already reviewed this batch."))
    if type(accepted) is not bool:
        raise ValidationError(_("Choose a decision."))
    if accepted:
        # A recall or a correction between assembly and review must be visible before stocking.
        components = list(
            batch.components.select_related("lot").select_for_update(of=("lot",)).order_by("lot_id")
        )
        today = timezone.localdate()
        if any(component.blocks_check(today) for component in components):
            raise ValidationError(_("Check the lot details. A lot changed or is unavailable."))
    decision = BatchReview.objects.create(
        batch=batch, reviewer=actor, accepted=accepted, reason="" if accepted else _reason(reason)
    )
    record_event(
        actor=actor,
        obj=batch,
        action="kit.checked" if accepted else "kit.rejected",
        after=snapshot(decision),
        reason=decision.reason,
    )


def history(batch):
    return AuditEvent.objects.filter(object_type=batch._meta.label_lower, object_id=str(batch.pk))


@transaction.atomic
def issue_labels(actor, batch, *, reason=""):
    actor, batch = _locked(actor, batch)
    if hasattr(batch, "review") and not batch.review.accepted:
        raise ValidationError(_("Rejected kits have void codes."))
    # Freeze the selection under the same study lock used by specimen dispatch.
    ids = list(
        batch.kits.filter(~kit_used(), shipment_item__discard__isnull=True).values_list(
            "pk", flat=True
        )
    )
    if not ids:
        raise ValidationError(_("All kits in this batch have been used or discarded."))
    reprint = history(batch).filter(action="kit.labels").exists()
    record_event(
        actor=actor,
        obj=batch,
        action="kit.reprint" if reprint else "kit.labels",
        reason=_reason(reason) if reprint else "",
        after={"kits": ids},
    )
    return ids
