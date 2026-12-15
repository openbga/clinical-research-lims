"""Shared study write boundary. Read decisions only after acquiring the study row."""

from django.core.exceptions import ValidationError
from django.db.models import F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _

from .models import StudyActivity, StudyCloseout

LOCKED = _("This study is locked. Its records are read-only.")


class StudyLocked(ValidationError):
    """A closeout won the lock while this form was open."""


def with_lock_state(studies):
    """Annotate a scoped study list without a separate lookup for each row."""
    latest = StudyCloseout.objects.filter(study_id=OuterRef("pk")).order_by("-revision")
    return studies.annotate(locked=Coalesce(Subquery(latest.values("locked")[:1]), False))


def is_locked(study_id):
    return bool(
        StudyCloseout.objects.filter(study_id=study_id).values_list("locked", flat=True).last()
    )


def require_open(study_id):
    if is_locked(study_id):
        raise StudyLocked(LOCKED)


def advance_activity(study_id):
    """The caller holds the study row, including on the first write after an upgrade.

    A rejected change rolls back its increment. Reads and idempotent retries never advance it.
    This counter invalidates confirmations only. A lock is always read from the event history.
    """
    if not StudyActivity.objects.filter(study_id=study_id).update(revision=F("revision") + 1):
        StudyActivity.objects.create(study_id=study_id)


def begin_change(study_id):
    require_open(study_id)
    advance_activity(study_id)
