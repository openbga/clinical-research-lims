"""Each query starts with the caller's assigned studies. The worklist contains no values."""

from django.db import models
from django.db.models import Case, Exists, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce

from accounts.roles import require_role
from specimens.selectors import eligible_specimens
from studies.permissions import staff_studies

from .models import Decision, Quality, Result
from .permissions import EXPORT_ROLES, READ_ROLES


class State(models.TextChoices):
    NEW = "new", "Awaiting entry"
    HOLD = "hold", "QC hold"
    REVIEW = "review", "Awaiting review"
    RETURNED = "returned", "Returned"
    RELEASED = "released", "Released"


TONES = {
    State.NEW: "neutral",
    State.HOLD: "hold",
    State.REVIEW: "progress",
    State.RETURNED: "warning",
    State.RELEASED: "success",
}


def _specimens(user):
    return eligible_specimens().filter(visit__participant__study__in=staff_studies(user))


def result_worklist(user):
    """One row per eligible specimen, including specimens with no result yet."""
    require_role(user, *READ_ROLES)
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
    return (
        _specimens(user)
        .select_related("requirement", "visit__participant__study", "visit__plan")
        .annotate(result_state=Coalesce(Subquery(latest.values("state")[:1]), Value(State.NEW)))
    )


def released_results(user, study=None):
    """Transfer only the latest revision if released. A pending correction pauses new exports.

    Callers freezing a new batch hold the study lock through selection and creation.
    Existing transfer records refer directly to the revision they contained.
    """
    require_role(user, *EXPORT_ROLES)
    specimens = _specimens(user)
    if study is not None:
        specimens = specimens.filter(visit__participant__study=study)
    newer = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"), revision__gt=OuterRef("revision")
    )
    return (
        Result.objects.filter(
            specimen__in=specimens,
            qc=Quality.PASS,
            review__decision=Decision.RELEASE,
        )
        .exclude(Exists(newer))
        .select_related("review")
    )
