"""Review exactly the visible set of changes, across all pages of the selected period."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core.audit import record_event

from . import history_events
from .models import StudyHistoryReview
from .permissions import MANAGERS, lock_study


@dataclass(frozen=True)
class Selection:
    date_from: date
    date_to: date
    kind: str = ""
    account: int | None = None
    action: str = ""
    shortcut: str = ""
    hours: str = ""

    @property
    def filters(self):
        return {k: v for k, v in asdict(self).items() if v and k not in ("date_from", "date_to")}

    def changes(self, visible, study):
        # Keep the timestamp index usable, including on days with offset changes.
        start = timezone.make_aware(datetime.combine(self.date_from, time.min))
        rows = visible.filter(occurred_at__gte=start)
        if self.date_to < date.max:
            end = datetime.combine(self.date_to + timedelta(days=1), time.min)
            rows = rows.filter(occurred_at__lt=timezone.make_aware(end))
        if self.account:
            rows = rows.filter(actor_id=self.account)
        if self.action:
            rows = rows.filter(action=self.action)
        if self.hours:
            start, end = working_hours(self.hours)
            early = Q(occurred_at__time__lt=start)
            late = Q(occurred_at__time__gte=end)
            rows = rows.filter((early | late) if start < end else (early & late))
        return history_events.refine(rows, study, kind=self.kind, shortcut=self.shortcut)

    def confirmation(self, actor, study, rows):
        # Events are immutable. Bind the complete ordered set, including older events
        # newly visible under a grant. A repeated POST must not add another review.
        last = study.history_reviews.filter(actor=actor).values_list("pk", flat=True).first()
        payload = [actor.pk, study.pk, last, timezone.get_current_timezone_name(), asdict(self)]
        digest = salted_hmac(
            "studies.history", json.dumps(payload, default=str), algorithm="sha256"
        )
        count = 0
        for pk in rows.values_list("pk", flat=True).iterator():
            digest.update(pk.bytes)
            count += 1
        return count, digest.hexdigest()


def working_hours(value):
    try:
        start, end = value.split("-")
        opening, closing = time.fromisoformat(start), time.fromisoformat(end)
        if opening != closing and value == f"{opening:%H:%M}-{closing:%H:%M}":
            return opening, closing
    except ValueError:
        pass
    raise ValidationError(_("Enter two different times as HH:MM-HH:MM."))


@sensitive_variables()
@transaction.atomic
def record_review(*, actor, study_id, selection, token, outcome, reference, note):
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    rows = selection.changes(history_events.events(actor, study), study)
    count, expected = selection.confirmation(actor, study, rows)
    if not count or not constant_time_compare(expected, token):
        raise ValidationError(_("Changes or filters differ. Reload and review the list again."))
    reference = reference.strip()
    if bool(reference) != (outcome == StudyHistoryReview.Outcome.FINDINGS):
        raise ValidationError({"reference": _("Give a follow-up reference only for findings.")})
    review = StudyHistoryReview(
        actor=actor,
        study=study,
        date_from=selection.date_from,
        date_to=selection.date_to,
        timezone=timezone.get_current_timezone_name(),
        filters=selection.filters,
        event_count=count,
        outcome=outcome,
        reference=reference,
        note=note.strip(),
    )
    review.full_clean()
    review.save(force_insert=True)
    record_event(
        actor=actor,
        obj=review,
        action="study.history_reviewed",
        after={"outcome": outcome, "events": count},
    )
    return review
