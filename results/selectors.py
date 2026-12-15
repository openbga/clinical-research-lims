"""Each query starts with the caller's assigned studies. The worklist contains no values."""

from django.db import models
from django.db.models import Case, Exists, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _

from accounts.roles import require_role
from specimens.selectors import eligible_specimens
from studies.locking import with_lock_state
from studies.masking import whole_file_studies, with_masking
from studies.permissions import staff_studies

from .models import Decision, InstrumentAttempt, Quality, Result
from .permissions import ENTRY_ROLES, EXPORT_ROLES, READ_ROLES


class State(models.TextChoices):
    NEW = "new", _("Awaiting entry")
    HOLD = "hold", _("QC hold")
    REVIEW = "review", _("Awaiting review")
    RETURNED = "returned", _("Returned")
    RELEASED = "released", _("Released")


TONES = {
    State.NEW: "neutral",
    State.HOLD: "hold",
    State.REVIEW: "progress",
    State.RETURNED: "warning",
    State.RELEASED: "success",
}


def _specimens(studies):
    return eligible_specimens().filter(visit__participant__study__in=studies)


def entry_studies(user):
    """The ordinary CSV can target unprotected tests in any assigned open study."""
    require_role(user, *ENTRY_ROLES)
    return with_lock_state(staff_studies(user)).filter(locked=False)


def file_studies(user):
    """INS1 receipts, even rejected attempts without test links, need whole-study access."""
    require_role(user, *ENTRY_ROLES)
    return whole_file_studies(user, staff_studies(user))


def instrument_entry_studies(user):
    return with_lock_state(file_studies(user)).filter(locked=False)


def instrument_attempts(user):
    return InstrumentAttempt.objects.filter(study__in=file_studies(user))


def result_worklist(user):
    """One row per eligible specimen, including specimens with no result yet."""
    require_role(user, *READ_ROLES)
    specimens = with_masking(user, _specimens(staff_studies(user)))
    return with_result_state(specimens).select_related(
        "requirement", "visit__participant__study", "visit__plan"
    )


def with_result_state(specimens):
    """Value-free status for a caller's already scoped, eligible specimens."""
    latest = (
        Result.objects.filter(specimen_id=OuterRef("pk"))
        .annotate(
            state=Case(
                When(qc=Quality.HOLD, then=Value(State.HOLD)),
                When(review__decision=Decision.RETURN, then=Value(State.RETURNED)),
                When(review__decision=Decision.RELEASE, then=Value(State.RELEASED)),
                default=Value(State.REVIEW),
            )
        )
        .order_by("-revision")
    )
    return specimens.annotate(
        result_state=Coalesce(Subquery(latest.values("state")[:1]), Value(State.NEW))
    )


def released_results(user, study=None):
    """Transfer only the latest revision if released. A pending correction pauses new exports.

    Callers freezing a new batch hold the study lock through selection and creation.
    Existing transfer records refer directly to the revision they contained.
    """
    require_role(user, *EXPORT_ROLES)
    specimens = _specimens(whole_file_studies(user, staff_studies(user)))
    if study is not None:
        specimens = specimens.filter(visit__participant__study=study)
    return _current_releases(specimens).select_related("review")


def current_release_ids(specimens):
    """Only identifiers for comparison with sponsor decisions, never observations."""
    return _current_releases(specimens).values("pk")


def _current_releases(specimens):
    newer = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"), revision__gt=OuterRef("revision")
    )
    return Result.objects.filter(
        specimen__in=specimens,
        qc=Quality.PASS,
        review__decision=Decision.RELEASE,
    ).exclude(Exists(newer))
