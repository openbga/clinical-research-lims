"""Freeze the scope when recording an instruction, before independent approval.

All custody writers serialize on the study. The account and study locks also
protect the assignment when removing a container after closeout.
"""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from accounts.acting import hold_actor
from core.audit import record_event
from studies.locking import advance_activity
from studies.permissions import MANAGERS, lock_study, lock_study_scope

from .models import (
    CustodyEvent,
    DispositionApproval,
    DispositionExecution,
    DispositionInstruction,
    DispositionItem,
    RetentionRule,
    Specimen,
    StoragePlacement,
)
from .permissions import RECEIVE_ROLES
from .services import STALE, _check_time, _movement, _text, _touch

Kind = RetentionRule.Kind
Action = DispositionInstruction.Action
Source = DispositionInstruction.Source
OUTCOMES = {
    Action.DESTROY: gettext_noop("Destroyed"),
    Action.RETURN: gettext_noop("Returned to site"),
    Action.SHIP: gettext_noop("Shipped"),
}


@transaction.atomic
def record_retention(
    *, actor, study_id, kind, agreement, expected_previous, until=None, years=None, reason=""
):
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    previous = study.retention_rules.first()
    if expected_previous != getattr(previous, "pk", None):
        raise ValidationError(STALE)
    if kind not in Kind.values:
        raise ValidationError(_("Choose a retention rule."))
    if (kind == Kind.DATE and type(until) is not date) or (kind != Kind.DATE and until is not None):
        raise ValidationError({"until": _("Enter a date only for a rule that ends on a date.")})
    if kind == Kind.YEARS:
        if type(years) is not int or not 1 <= years <= 32767:
            raise ValidationError({"years": _("Enter a positive number of years.")})
    elif years is not None:
        raise ValidationError({"years": _("Leave years blank for this rule.")})
    terms = dict(kind=kind, until=until, years=years, agreement=_text(agreement, "agreement", 120))
    if previous and all(getattr(previous, field) == value for field, value in terms.items()):
        raise ValidationError(_("The retention rule has not changed."))
    rule = study.retention_rules.create(
        **terms, recorded_by=actor, reason=_text(reason, "reason") if previous else ""
    )
    record_event(
        actor=actor,
        obj=rule,
        action="retention.recorded",
        before={"rule": previous.pk} if previous else {},
        after={"study": study.pk, "kind": kind},
        reason=rule.reason,
    )
    return rule


def _containers(study, site_id, participant_id, specimen_types):
    # A closed site still has retained material. The scope must belong to this
    # study even when its link to the site has since been suspended.
    specimens = Specimen.objects.filter(
        visit__participant__study=study,
        status__in=(Specimen.Status.ACCEPTED, Specimen.Status.ALIQUOT),
        disposition_item__execution__isnull=True,
    )
    if site_id is not None:
        site = study.study_sites.filter(pk=site_id).first()
        if site is None or participant_id is not None:
            raise ValidationError(_("Choose one study site or one participant."))
        specimens = specimens.filter(visit__participant__site_id=site.site_id)
    if participant_id is not None:
        specimens = specimens.filter(visit__participant_id=participant_id)
    if specimen_types:
        specimens = specimens.filter(specimen_type__in=specimen_types)
    selected = list(
        specimens.select_for_update(of=("self",))
        .order_by("pk")
        .values_list("pk", "specimen_type", "disposition_item")
    )
    if not selected or set(specimen_types) - {kind for _, kind, _ in selected}:
        raise ValidationError(
            _("Check the scope and specimen types. No retained container matches a selection.")
        )
    if any(item_id is not None for _, _, item_id in selected):
        raise ValidationError(_("Another open instruction already covers a selected container."))
    return [pk for pk, _, _ in selected]


@transaction.atomic
def record_instruction(
    *,
    actor,
    study_id,
    source,
    reference,
    action,
    site_id=None,
    participant_id=None,
    specimen_types=(),
    destination="",
):
    actor = hold_actor(actor)
    study = lock_study_scope(actor, study_id, *MANAGERS)
    if source not in Source.values or action not in Action.values:
        raise ValidationError(_("Choose the instruction source and action."))
    if source == Source.WITHDRAWAL and participant_id is None:
        raise ValidationError(_("Choose the participant for the consent withdrawal."))
    if action == Action.SHIP:
        destination = _text(destination, "destination", 120)
    elif destination.strip():
        raise ValidationError({"destination": _("Enter a destination only for shipping.")})
    types = sorted(set(specimen_types))
    selected = _containers(study, site_id, participant_id, types)
    instruction = study.disposition_instructions.create(
        source=source,
        reference=_text(reference, "reference", 120),
        action=action,
        site_id=site_id,
        participant_id=participant_id,
        specimen_types=types,
        destination=destination.strip(),
        recorded_by=actor,
    )
    DispositionItem.objects.bulk_create(
        [DispositionItem(instruction=instruction, specimen_id=pk) for pk in selected]
    )
    advance_activity(study.pk)
    record_event(
        actor=actor,
        obj=instruction,
        action="disposition.recorded",
        after={"study": study.pk, "action": action, "containers": len(selected)},
    )
    return instruction


@transaction.atomic
def approve_instruction(*, actor, instruction_id):
    actor = hold_actor(actor)
    instruction = DispositionInstruction.objects.filter(pk=instruction_id).first()
    if instruction is None:
        raise PermissionDenied
    study = lock_study_scope(actor, instruction.study_id, "supervisor")
    if actor.pk == instruction.recorded_by_id:
        raise ValidationError(_("Another supervisor must approve this instruction."))
    if hasattr(instruction, "approval"):
        raise ValidationError(STALE)
    approval = DispositionApproval.objects.create(instruction=instruction, approved_by=actor)
    advance_activity(study.pk)
    record_event(
        actor=actor,
        obj=approval,
        action="disposition.approved",
        after={"study": study.pk, "instruction": instruction.pk},
    )
    return approval


@transaction.atomic
def execute_disposition(*, actor, item_id, expected_revision, occurred_at, witness="", method=""):
    actor = hold_actor(actor)
    item = DispositionItem.objects.select_related("instruction").filter(pk=item_id).first()
    if item is None:
        raise PermissionDenied
    instruction = item.instruction
    study = lock_study_scope(actor, instruction.study_id, *RECEIVE_ROLES)
    if not hasattr(instruction, "approval"):
        raise ValidationError(_("A supervisor must approve this instruction first."))
    specimen = Specimen.objects.select_for_update(of=("self",)).get(
        pk=item.specimen_id, visit__participant__study=study
    )
    if specimen.revision != expected_revision or hasattr(item, "execution"):
        raise ValidationError(STALE)
    if item.shipment_lines.filter(shipment__cancellation__isnull=True).exists():
        raise ValidationError(_("This container is on a shipment. Dispatch or cancel it there."))
    latest = specimen.custody_events.last()
    _check_time(occurred_at, "occurred_at")
    approved_at = instruction.approval.approved_at
    last_movement = latest.occurred_at if latest else specimen.received_at
    # The form supplies whole minutes. Within the same minute the first
    # possible instant is the later of approval and the previous movement.
    earliest = max(last_movement, approved_at)
    if occurred_at == earliest.replace(second=0, microsecond=0):
        occurred_at = earliest
    _check_time(occurred_at, "occurred_at", last_movement)
    if occurred_at < approved_at:
        raise ValidationError({"occurred_at": _("Disposition cannot precede approval.")})
    witness, method = witness.strip(), method.strip()
    if instruction.action == Action.DESTROY:
        if not witness and not method:
            raise ValidationError(_("Enter a witness or a destruction method."))
    elif witness or method:
        raise ValidationError(_("A witness or method applies only to destruction."))

    execution = _complete(actor, item, specimen, occurred_at, witness, method)
    advance_activity(study.pk)
    return execution


def _complete(actor, item, specimen, occurred_at, witness="", method=""):
    """Write final custody for a checked item under the study and specimen locks."""
    instruction = item.instruction
    StoragePlacement.objects.filter(specimen=specimen).delete()
    _touch(specimen)
    custody = _movement(
        actor, specimen, CustodyEvent.Kind.DISPOSE, occurred_at, OUTCOMES[instruction.action]
    )
    execution = DispositionExecution.objects.create(
        item=item,
        custody=custody,
        witness=_text(witness, "witness", 120) if witness else "",
        method=_text(method, "method", 120) if method else "",
    )
    record_event(
        actor=actor,
        obj=execution,
        action="disposition.executed",
        after={
            "study": instruction.study_id,
            "instruction": instruction.pk,
            "specimen": specimen.pk,
            "custody": custody.pk,
        },
    )
    return execution
