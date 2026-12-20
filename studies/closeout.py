"""Laboratory closeout records a decision about the study's current work."""

import json
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.roles import require_role
from core import release_signing, signoffs
from core.audit import record_event
from core.concurrency import one_reading
from results.models import Result, TestRequest
from results.selectors import State as ResultState
from results.selectors import current_release_ids, with_result_state
from specimens.models import Discrepancy
from specimens.selectors import eligible_specimens
from transfers.models import State, TransferRow
from transfers.selectors import batches_for, open_acknowledgements

from .locking import advance_activity, is_locked
from .masking import with_masking
from .models import Study, StudyActivity, StudyCloseout, Visit
from .permissions import MANAGERS, REOPEN_ROLES, lock_study_scope, staff_studies
from .selectors import visits_to_reconcile

STALE = _("The study changed. Review the latest closeout checklist before confirming again.")


@dataclass(frozen=True)
class Checklist:
    study: Study
    locked: bool
    revision: int
    counts: dict[str, int]
    released: int
    closed: int
    draft_id: int | None
    token: str
    signing: bool

    @property
    def ready(self):
        return not self.locked and not any(self.counts.values())


def _counts(actor, study):
    """The caller has authorized this study. Never select a value, barcode or participant code."""
    visits = Visit.objects.filter(participant__study=study)
    queries = Discrepancy.objects.filter(specimen__visit__in=visits, resolved_at=None)
    eligible = eligible_specimens().filter(visit__in=visits)
    # Include protected tests even when the manager cannot read their results.
    requests = TestRequest.objects.filter(specimen__in=eligible)
    states = dict(
        with_result_state(requests)
        .values("result_state")
        .annotate(total=Count("pk"))
        .values_list("result_state", "total")
    )
    batches = batches_for(study)
    # A successful reissue of this exact revision is sufficient. Acceptance of a superseded
    # revision cannot cover a correction. Every sent file still needs its own final response.
    accepted = TransferRow.objects.filter(
        result_id=OuterRef("pk"),
        transfer__specification__study=study,
        transfer__events__action=State.ACCEPTED,
    )
    pending = Result.objects.filter(
        specimen__visit__in=visits, is_alert=True, alert_notifications__isnull=True
    )
    alerts = with_masking(
        actor, pending, study_field="specimen__visit__participant__study_id", test_field="test_code"
    )
    counts = {
        "alerts": alerts.filter(is_masked=False).count(),
        "visits": visits_to_reconcile(visits).count(),
        "queries": queries.count(),
        **{
            state: states.get(state, 0)
            for state in ResultState
            if state not in (ResultState.RELEASED, ResultState.CLOSED)
        },
        **batches.aggregate(
            prepared=Count("pk", filter=Q(state=State.PREPARED)),
            sent=Count("pk", filter=Q(state=State.SENT)),
        ),
        "comparisons": open_acknowledgements().filter(transfer__specification__study=study).count(),
        "unaccepted": current_release_ids(eligible).exclude(Exists(accepted)).count(),
    }
    # Do not signal a masked decision while ordinary work still blocks closeout.
    # Once all visible checks clear, request a review without revealing a category or total.
    if not any(counts.values()) and alerts.filter(is_masked=True).exists():
        counts["restricted"] = 1
    return counts, states.get(ResultState.RELEASED, 0), states.get(ResultState.CLOSED, 0)


def _checklist(actor, study, rule):
    locked = is_locked(study.pk)
    revision = StudyActivity.objects.filter(study=study).values_list("revision", flat=True).first()
    revision = revision or 0
    draft = study.protocols.filter(published_at=None).values_list("pk", flat=True).first()
    counts, released, closed = _counts(actor, study)
    payload = json.dumps(
        [actor.pk, study.pk, locked, revision, counts, released, closed, draft, rule.revision],
        sort_keys=True,
    )
    token = salted_hmac("studies.closeout", payload, algorithm="sha256").hexdigest()
    return Checklist(study, locked, revision, counts, released, closed, draft, token, rule.enabled)


@one_reading()
def checklist(*, actor, study_id):
    require_role(actor, *MANAGERS)
    return _checklist(actor, staff_studies(actor).get(pk=study_id), release_signing.rule())


def _evidence(value, field, limit):
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or len(value.strip()) > limit
    ):
        raise ValidationError({field: _("Enter 1 to %(limit)s characters.") % {"limit": limit}})
    return value.strip()


def approval_facts(event):
    return {
        "study": event.study.code,
        "revision": event.revision,
        "locked": event.locked,
        "checklist": event.checklist,
        "reason": event.reason,
        "approval_reference": event.approval_reference,
        "recorded_at": event.recorded_at.isoformat(),
    }


@sensitive_variables()
def decide(*, actor, study_id, intent, token, reason, approval_reference="", confirm_password=None):
    checked = release_signing.verify_password(actor, confirm_password) if confirm_password else None
    return _decide(actor, study_id, intent, token, reason, approval_reference, checked)


@sensitive_variables()
@transaction.atomic
def _decide(actor, study_id, intent, token, reason, approval_reference, checked):
    """Check the same snapshot the person reviewed, under the lock shared by all writers."""
    actor = hold_actor(actor)
    reopening = intent == "reopen"
    roles = REOPEN_ROLES if reopening else MANAGERS
    study = lock_study_scope(actor, study_id, *roles)
    sheet = _checklist(actor, study, release_signing.locked_rule())
    if (
        intent not in ("lock", "reopen")
        or reopening != sheet.locked
        or not isinstance(token, str)
        or not constant_time_compare(sheet.token, token)
    ):
        raise ValidationError(STALE)
    if reopening:
        approval_reference = _evidence(approval_reference, "approval_reference", 120)
    elif not sheet.ready:
        raise ValidationError(_("Resolve every outstanding check before locking this study."))
    elif approval_reference != "":
        raise ValidationError(_("An approval reference belongs to a reopening."))

    if sheet.signing:
        release_signing.require_password(actor, checked)
    advance_activity(study.pk)
    event = StudyCloseout.objects.create(
        study=study,
        actor=actor,
        revision=sheet.revision + 1,
        locked=not reopening,
        checklist={
            "outstanding": sheet.counts,
            "released": sheet.released,
            "closed": sheet.closed,
            "unused_draft": bool(sheet.draft_id),
        },
        reason=_evidence(reason, "reason", 500),
        approval_reference=approval_reference,
    )
    after = {"locked": event.locked, "closeout": event.pk, "revision": event.revision}
    if sheet.signing:
        after["signature"] = signoffs.approve_event(event, approval_facts(event)).pk
    # Private reasons and approval references belong only to the manager's history.
    record_event(
        actor=actor,
        action="study.reopened" if reopening else "study.locked",
        obj=study,
        before={"locked": sheet.locked},
        after=after,
    )
    return event
