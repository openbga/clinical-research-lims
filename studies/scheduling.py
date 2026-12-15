"""Plan visits for coded participants. A scheduled visit never implies collection or receipt."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.acting import hold_actor
from core.audit import record_event

from .models import Participant, Visit
from .permissions import COORDINATORS, lock_study
from .services import active_site, require_reason, require_revision


def remaining_plans(participant, protocol):
    """A new visit or time point can be added after an amendment, never booked twice."""
    booked = participant.visits.filter(
        plan__name__iexact=OuterRef("name"), plan__timepoint__iexact=OuterRef("timepoint")
    )
    return protocol.plans.filter(~Exists(booked))


def _require_site(study, site_id):
    if not study.study_sites.filter(site_id=site_id, is_active=True).exists():
        raise ValidationError(_("Choose an active site linked to this study."))
    return active_site(site_id)


def _current(study, protocol_id):
    current = study.current_protocol()
    if current is None or current.pk != protocol_id:
        raise ValidationError(_("The schedule has changed. Review the current protocol first."))
    return current


def _book(actor, participant, plan):
    try:
        date = plan.target_on(participant.reference_on)
        # A stored visit must have a displayable window on both sides of the target.
        date - timedelta(days=plan.early_days)
        date + timedelta(days=plan.late_days)
    except OverflowError as exc:
        raise ValidationError(_("The visit window is outside the supported date range.")) from exc
    visit = Visit.objects.create(participant=participant, plan=plan, scheduled_on=date)
    record_event(actor=actor, action="visit.scheduled", obj=visit, after={"plan_id": plan.pk})
    return visit


@transaction.atomic
def register_participant(*, actor, study_id, protocol_id, site_id, code, reference_on):
    """Create all of a participant's expected visits together or none at all."""
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *COORDINATORS)
    site = _require_site(study, site_id)
    protocol = _current(study, protocol_id)
    participant = Participant(study=study, site=site, code=code.strip(), reference_on=reference_on)
    participant.full_clean()
    participant.save()
    # Codes and dates stay on their immutable source records, out of audit payloads.
    record_event(
        actor=actor,
        action="participant.registered",
        obj=participant,
        after={"study_id": study.pk, "protocol_id": protocol.pk, "site_id": site.pk},
    )
    for plan in protocol.plans.all():
        _book(actor, participant, plan)
    return participant


@transaction.atomic
def add_visit(*, actor, study_id, protocol_id, participant_id, plan_id):
    """Schedule a new time point explicitly, without rewriting any earlier plan."""
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *COORDINATORS)
    participant = study.participants.filter(pk=participant_id).first()
    if participant is None:
        raise ValidationError(_("Choose a participant in this study."))
    _require_site(study, participant.site_id)
    protocol = _current(study, protocol_id)
    plan = remaining_plans(participant, protocol).filter(pk=plan_id).first()
    if plan is None:
        raise ValidationError(_("Choose a visit that has not been scheduled in this study."))
    return _book(actor, participant, plan)


def has_specimen_activity(visit):
    """Use a fresh query, including specimens received outside a site manifest."""
    from specimens.models import Shipment

    return Shipment.objects.filter(visit_id=visit.pk).exists() or visit.specimens.exists()


@transaction.atomic
def change_visit_status(*, actor, study_id, visit_id, status, expected_revision, reason):
    """Record a missed or cancelled visit, or correct that entry without changing its plan.

    Taking the study and visit locks in the same order as dispatch makes the two decisions
    mutually exclusive. The immutable audit entry retains the reason, actor and time.
    """
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *COORDINATORS)
    visit = (
        Visit.objects.select_for_update(of=("self",))
        .select_related("participant", "plan")
        .filter(pk=visit_id, participant__study=study)
        .first()
    )
    if visit is None:
        raise ValidationError(_("Choose a visit in this study."))
    require_revision(visit, expected_revision)
    reason = require_reason(reason)
    if has_specimen_activity(visit):
        raise ValidationError(_("This visit already has specimen activity. Review reconciliation."))
    if visit.status == Visit.Status.SCHEDULED:
        if status not in (Visit.Status.MISSED, Visit.Status.CANCELLED):
            raise ValidationError(_("Choose Missed or Cancelled."))
        if status == Visit.Status.MISSED and timezone.localdate() < visit.window_from:
            raise ValidationError(_("A visit cannot be missed before its planned window opens."))
        action = f"visit.{status}"
    elif status == Visit.Status.SCHEDULED:
        _require_site(study, visit.participant.site_id)
        action = "visit.restored"
    else:
        raise ValidationError(_("Restore this visit before recording a different status."))

    before = {"status": visit.status, "revision": visit.revision}
    visit.status = status
    visit.revision += 1
    visit.save(update_fields=["status", "revision"])
    record_event(
        actor=actor,
        action=action,
        obj=visit,
        reason=reason,
        before=before,
        after={"status": status, "revision": visit.revision},
    )
    return visit
