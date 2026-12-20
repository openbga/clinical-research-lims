"""Record limits under the same study lock as result submission and closeout."""

from datetime import date
from decimal import Decimal
from functools import partial

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Max
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core.audit import record_event

from .models import AlertLimit, ReferenceRange, Requirement, ResultFormat
from .permissions import MANAGERS, lock_study
from .services import require_reason
from .validators import MAX_DECIMALS, MAX_DIGITS

STALE = gettext_lazy("The ranges changed. Open Reference ranges again and check the versions.")


def published_numeric(study_id):
    """The caller supplies an authorized study, including its earlier protocols."""
    return Requirement.objects.filter(
        plan__protocol__study_id=study_id,
        plan__protocol__published_at__isnull=False,
        result_format=ResultFormat.NUMERIC,
    )


def current_ranges(study_id):
    """Unreplaced versions for a scoped study. The caller selects the test, unit and date."""
    return ReferenceRange.objects.filter(study_id=study_id, replacement__isnull=True)


def current_alert_limits(study_id):
    return AlertLimit.objects.filter(study_id=study_id, replacement__isnull=True)


def latest_version(study_id, test_code, unit, *, alerts=False):
    model = AlertLimit if alerts else ReferenceRange
    records = model.objects.filter(study_id=study_id, test_code=test_code, unit=unit)
    return records.aggregate(version=Max("version", default=0))["version"]


def _places(field, limit):
    if limit is None:
        return 0
    if not isinstance(limit, Decimal) or not limit.is_finite():
        raise ValidationError({field: _("Enter a decimal number.")})
    try:
        DecimalValidator(MAX_DIGITS, MAX_DECIMALS)(limit)
    except ValidationError as error:
        raise ValidationError({field: error}) from error
    return max(0, -limit.as_tuple().exponent)


@sensitive_variables()
@transaction.atomic
def _record_limits(
    alerts,
    *,
    actor,
    study_id,
    test_code,
    unit,
    lower,
    upper,
    effective_on,
    source,
    reason,
    expected_version,
    replaces_id=None,
):
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    if not published_numeric(study.pk).filter(test_code=test_code, unit=unit).exists():
        raise ValidationError(_("Choose a published numeric test with its original unit."))
    stale = (
        _("The alert limits changed. Open Alert limits again and check the versions.")
        if alerts
        else STALE
    )
    version = latest_version(study.pk, test_code, unit, alerts=alerts)
    if version != expected_version:
        raise ValidationError(stale)
    versions = current_alert_limits(study.pk) if alerts else current_ranges(study.pk)
    current = versions.filter(test_code=test_code, unit=unit)
    if replaces_id is not None and not current.filter(pk=replaces_id).exists():
        raise ValidationError(stale)
    if type(effective_on) is not date:
        raise ValidationError({"effective_on": _("Enter a date.")})
    if current.filter(effective_on=effective_on).exclude(pk=replaces_id).exists():
        message = (
            _("Alert limits already start on this date. Correct that version instead.")
            if alerts
            else _("A range already starts on this date. Correct that version instead.")
        )
        raise ValidationError({"effective_on": message})
    entry = versions.model(
        study=study,
        actor=actor,
        test_code=test_code,
        unit=unit,
        version=version + 1,
        lower=lower,
        upper=upper,
        lower_places=_places("lower", lower),
        upper_places=_places("upper", upper),
        effective_on=effective_on,
        source=source,
        reason=require_reason(reason),
        replaces_id=replaces_id,
    )
    if lower is None and upper is None:
        raise ValidationError({"lower": _("Enter at least one limit.")})
    if lower is not None and upper is not None and lower > upper:
        raise ValidationError({"upper": _("The upper limit must be at least the lower limit.")})
    entry.full_clean()
    entry.save(force_insert=True)
    # Keep the limits and reason on the manager-only history, off the wider study timeline.
    kind = "alert_limit" if alerts else "range"
    record_event(
        actor=actor,
        action=f"study.{kind}_corrected" if replaces_id else f"study.{kind}_recorded",
        obj=study,
        after={kind: entry.pk},
    )
    return entry


record_range = partial(_record_limits, False)
record_alert_limit = partial(_record_limits, True)
