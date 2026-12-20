"""Batch disposition under the same study lock as individual custody operations."""

import csv
from hashlib import sha256
from io import StringIO

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core.audit import record_event
from studies.locking import advance_activity
from studies.models import Requirement
from studies.permissions import lock_study_scope
from studies.validators import validate_export_text

from .disposition import Action, _complete
from .models import (
    RetainedCancellation,
    RetainedDispatch,
    RetainedLine,
    RetainedReceipt,
    RetainedResolution,
    RetainedShipment,
    Specimen,
    validate_barcode,
)
from .permissions import RECEIVE_ROLES
from .services import STALE, _check_time, _text


def _change(actor, study_id, shipment_id):
    actor = hold_actor(actor)
    study = lock_study_scope(actor, study_id, *RECEIVE_ROLES)
    shipment = RetainedShipment.objects.filter(pk=shipment_id, instruction__study=study).first()
    if not shipment:
        raise PermissionDenied
    return actor, study, shipment


def _record(actor, study, shipment, action, record, *, reason="", **facts):
    advance_activity(study.pk)
    record_event(
        actor=actor,
        obj=record,
        action=action,
        after={"study": study.pk, "shipment": shipment.pk, **facts},
        reason=reason,
    )


@transaction.atomic
def pack(*, actor, study_id, instruction_id, barcodes, condition, site_code=""):
    actor = hold_actor(actor)
    study = lock_study_scope(actor, study_id, *RECEIVE_ROLES)
    instruction = study.disposition_instructions.filter(pk=instruction_id).first()
    if not instruction:
        raise PermissionDenied
    if instruction.action not in (Action.SHIP, Action.RETURN) or not hasattr(
        instruction, "approval"
    ):
        raise ValidationError(_("Choose an approved shipping or return instruction."))
    if condition not in Requirement.StorageCondition.values:
        raise ValidationError(_("Choose a required condition."))
    if not barcodes or len(set(barcodes)) != len(barcodes):
        raise ValidationError(
            {"barcodes": _("Enter at least one barcode and list each only once.")}
        )

    for barcode in barcodes:
        validate_barcode(barcode)

    specimens = Specimen.objects.filter(
        visit__participant__study=study,
        disposition_item__instruction=instruction,
        disposition_item__execution__isnull=True,
        barcode__in=barcodes,
    )
    destination = instruction.destination
    if instruction.action == Action.RETURN:
        site = study.study_sites.filter(code=site_code).first()
        if not site:
            raise ValidationError({"site_code": _("Enter the study site code for the return.")})
        specimens = specimens.filter(visit__participant__site_id=site.site_id)
        destination = site.code
    elif site_code:
        raise ValidationError(_("Use the destination on the instruction."))

    selected = list(
        specimens.select_for_update(of=("self",))
        .select_related("disposition_item", "placement__unit", "placement__box")
        .order_by("pk")
    )
    if len(selected) != len(barcodes):
        raise ValidationError(
            {"barcodes": _("Check the barcodes against pending containers for this destination.")}
        )
    # A cancelled list stays in history but no longer reserves its items.
    if RetainedLine.objects.filter(
        item__specimen__in=selected, shipment__cancellation__isnull=True
    ).exists():
        raise ValidationError({"barcodes": _("A selected container is already on a shipment.")})
    shipment = RetainedShipment.objects.create(
        instruction=instruction, destination=destination, condition=condition, packed_by=actor
    )
    RetainedLine.objects.bulk_create(
        [
            RetainedLine(
                shipment=shipment,
                item=s.disposition_item,
                revision=s.revision,
                location=s.placement.location if hasattr(s, "placement") else "",
            )
            for s in selected
        ]
    )
    _record(
        actor,
        study,
        shipment,
        "retained.packed",
        shipment,
        instruction=instruction.pk,
        containers=len(selected),
    )
    return shipment


@transaction.atomic
def cancel(*, actor, study_id, shipment_id, reason):
    actor, study, shipment = _change(actor, study_id, shipment_id)
    if not shipment.packing:
        raise ValidationError(STALE)
    cancellation = RetainedCancellation.objects.create(
        shipment=shipment, recorded_by=actor, reason=_text(reason, "reason")
    )
    _record(actor, study, shipment, "retained.cancelled", cancellation, reason=cancellation.reason)
    return cancellation


@sensitive_variables()
def verified_manifest(sent):
    """Read only after authorization, in the same snapshot as the access decision."""
    data = bytes(sent.manifest)
    if sha256(data).hexdigest() != sent.checksum:
        raise PermissionDenied
    return data


@sensitive_variables()
def _manifest(study, shipment, specimens):
    sites = dict(study.study_sites.values_list("site_id", "code"))
    output = StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(
        (
            "barcode",
            "study",
            "site",
            "participant",
            "visit",
            "time_point",
            "specimen_type",
            "condition",
            "parent_barcode",
        )
    )
    for specimen in specimens:
        visit = specimen.visit
        site = sites.get(visit.participant.site_id)
        if not site or (
            shipment.instruction.action == Action.RETURN and site != shipment.destination
        ):
            raise ValidationError(STALE)
        row = (
            specimen.barcode,
            study.code,
            site,
            visit.participant.code,
            visit.plan.name,
            visit.plan.timepoint,
            specimen.specimen_type,
            shipment.condition,
            specimen.parent.barcode if specimen.parent_id else "",
        )
        for cell in row:
            validate_export_text(cell)
        writer.writerow(row)
    return output.getvalue().encode()


@transaction.atomic
@sensitive_variables()
def dispatch(*, actor, study_id, shipment_id, courier_reference, occurred_at):
    actor, study, shipment = _change(actor, study_id, shipment_id)
    if not shipment.packing:
        raise ValidationError(STALE)
    courier_reference = _text(courier_reference, "courier_reference", 120)
    _check_time(occurred_at, "occurred_at")
    # Packing follows approval and all custody on the pick list. A form time
    # in that same minute means the first possible instant after packing.
    if occurred_at == shipment.packed_at.replace(second=0, microsecond=0):
        occurred_at = shipment.packed_at
    if occurred_at < shipment.packed_at:
        raise ValidationError({"occurred_at": _("Dispatch cannot precede packing.")})

    revisions = dict(shipment.lines.values_list("item_id", "revision"))
    specimens = list(
        Specimen.objects.select_for_update(of=("self",))
        .filter(
            visit__participant__study=study,
            disposition_item__instruction=shipment.instruction,
            disposition_item__instruction__approval__isnull=False,
            disposition_item__pk__in=revisions,
            disposition_item__execution__isnull=True,
        )
        .select_related(
            "visit__participant", "visit__plan", "parent", "disposition_item__instruction"
        )
        .order_by("pk")
    )
    if (
        not specimens
        or len(specimens) != len(revisions)
        or any(s.revision != revisions[s.disposition_item.pk] for s in specimens)
    ):
        raise ValidationError(
            _("The pick list has changed. Cancel this shipment and pack a new one.")
        )
    manifest = _manifest(study, shipment, specimens)
    for specimen in specimens:
        _complete(actor, specimen.disposition_item, specimen, occurred_at)
    sent = RetainedDispatch.objects.create(
        shipment=shipment,
        recorded_by=actor,
        occurred_at=occurred_at,
        courier_reference=courier_reference,
        manifest=manifest,
        checksum=sha256(manifest).hexdigest(),
    )
    _record(actor, study, shipment, "retained.dispatched", sent, checksum=sent.checksum)
    return sent


@transaction.atomic
def receive(*, actor, study_id, shipment_id, reference, missing, damaged):
    actor, study, shipment = _change(actor, study_id, shipment_id)
    if not hasattr(shipment, "dispatch") or hasattr(shipment.dispatch, "receipt"):
        raise ValidationError(STALE)
    codes = [*missing, *damaged]
    if len(set(codes)) != len(codes) or not set(codes).issubset(
        shipment.lines.values_list("item__specimen__barcode", flat=True)
    ):
        raise ValidationError(_("List only barcodes from this shipment, once each."))
    receipt = RetainedReceipt.objects.create(
        dispatch=shipment.dispatch,
        recorded_by=actor,
        reference=_text(reference, "reference", 120),
        missing=missing,
        damaged=damaged,
    )
    _record(
        actor,
        study,
        shipment,
        "retained.received",
        receipt,
        missing=len(missing),
        damaged=len(damaged),
    )
    return receipt


@transaction.atomic
def resolve(*, actor, study_id, shipment_id, reason):
    actor, study, shipment = _change(actor, study_id, shipment_id)
    receipt = getattr(getattr(shipment, "dispatch", None), "receipt", None)
    if not receipt or not receipt.needs_follow_up:
        raise ValidationError(STALE)
    resolution = RetainedResolution.objects.create(
        receipt=receipt, recorded_by=actor, reason=_text(reason, "reason")
    )
    _record(actor, study, shipment, "retained.resolved", resolution, reason=resolution.reason)
    return resolution
