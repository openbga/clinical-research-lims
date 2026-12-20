"""Site withdrawal notices and the single laboratory response, including after closeout."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.acting import hold_actor, holding
from accounts.roles import require_role
from core.audit import record_event, snapshot
from specimens.disposition import record_instruction
from specimens.models import DispositionInstruction
from studies.locking import advance_activity
from studies.models import Study
from studies.permissions import MANAGERS, lock_study_scope, portal_visits, staff_studies
from studies.services import active_site

from .models import WithdrawalNotice, WithdrawalResolution


@transaction.atomic
def report_withdrawal(*, actor, visit_id, participant_code, withdrawn_on):
    actor = hold_actor(actor)
    if not actor or not actor.is_active or not actor.client_id:
        raise PermissionDenied
    target = (
        portal_visits(actor)
        .filter(pk=visit_id)
        .values_list("participant_id", "participant__study_id", "participant__site_id")
        .first()
    )
    if not target:
        raise PermissionDenied
    participant_id, study_id, site_id = target
    Study.objects.select_for_update().get(pk=study_id)
    try:
        active_site(site_id, no_key=True)
    except ValidationError:
        raise PermissionDenied from None
    visit = (
        portal_visits(actor)
        .filter(
            pk=visit_id,
            participant_id=participant_id,
            participant__study_id=study_id,
            participant__site_id=site_id,
        )
        .select_related("participant")
        .first()
    )
    if not visit:
        raise PermissionDenied
    if participant_code != visit.participant.code:
        raise ValidationError({"participant_code": _("Enter the participant code for this visit.")})
    if type(withdrawn_on) is not date or withdrawn_on > timezone.localdate():
        raise ValidationError({"withdrawn_on": _("Enter a withdrawal date no later than today.")})
    if visit.participant.withdrawal_notices.filter(
        Q(withdrawn_on=withdrawn_on) | Q(resolution__isnull=True)
    ).exists():
        raise ValidationError(
            _("This date was already reported or a notice is awaiting review. Check the visit.")
        )
    advance_activity(study_id)
    notice = WithdrawalNotice.objects.create(
        participant_id=participant_id, withdrawn_on=withdrawn_on, reported_by=actor
    )
    record_event(actor=actor, action="withdrawal.reported", obj=notice, after=snapshot(notice))
    return notice


def notices_for(user, study):
    require_role(user, *MANAGERS)
    return WithdrawalNotice.objects.filter(
        participant__study=study, participant__study__in=staff_studies(user)
    ).select_related(
        "participant__site", "reported_by", "resolution__recorded_by", "resolution__instruction"
    )


def _pending(actor, study_id, notice_id):
    # Both responses share the study lock, as do assignment changes and new notices.
    study = lock_study_scope(actor, study_id, *MANAGERS)
    notice = WithdrawalNotice.objects.filter(pk=notice_id, participant__study=study).first()
    if not notice:
        raise PermissionDenied
    if hasattr(notice, "resolution"):
        raise ValidationError(_("The laboratory already reviewed this withdrawal notice."))
    return notice


def _resolve(actor, notice, *, instruction=None, reason=""):
    response = WithdrawalResolution.objects.create(
        notice=notice, instruction=instruction, recorded_by=actor, reason=reason
    )
    record_event(
        actor=actor,
        action="withdrawal.reviewed",
        obj=response,
        after=snapshot(response),
        reason=reason,
    )
    return response


@transaction.atomic
def instruct_withdrawal(
    *, actor, study_id, notice_id, reference, action, specimen_types=(), destination=""
):
    with holding(actor) as current:
        notice = _pending(current, study_id, notice_id)
        instruction = record_instruction(
            actor=current,
            study_id=study_id,
            source=DispositionInstruction.Source.WITHDRAWAL,
            participant_id=notice.participant_id,
            reference=reference,
            action=action,
            specimen_types=specimen_types,
            destination=destination,
        )
        _resolve(current, notice, instruction=instruction)
        return instruction


@transaction.atomic
def decline_withdrawal(*, actor, study_id, notice_id, reason):
    actor = hold_actor(actor)
    notice = _pending(actor, study_id, notice_id)
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= 500 or "\x00" in reason:
        raise ValidationError({"reason": _("Explain in 500 characters or fewer.")})
    advance_activity(study_id)
    return _resolve(actor, notice, reason=reason)
