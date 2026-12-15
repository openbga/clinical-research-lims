"""Append one observation or one decision under the laboratory's shared lock order.

The study and specimen locks cover the gap before the first entry and serialize amendments
with sponsor transfers. A revision belongs to the observation, independent of who reviews it.
"""

import re
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.roles import require_role
from core.audit import record_event
from core.concurrency import one_reading
from specimens.selectors import eligible_specimens
from studies.locking import require_open
from studies.masking import masking_state, require_result_access, with_masking
from studies.models import ResultFormat, Visit
from studies.permissions import lock_study, staff_studies
from studies.validators import validate_export_text

from . import csv_entry
from .models import (
    MAX_DECIMALS,
    MAX_DIGITS,
    MAX_QUALITATIVE,
    Decision,
    InstrumentReason,
    Quality,
    Result,
    ResultReview,
)
from .permissions import ENTRY_ROLES, REVIEW_ROLES

# Restrict the syntax before conversion. No floating point or exponent expansion and no
# silent rounding by the database. The recorded number of places survives a database read.
DECIMAL = re.compile(rf"-?[0-9]{{1,{MAX_DIGITS - MAX_DECIMALS}}}(?:\.[0-9]{{1,{MAX_DECIMALS}}})?")
STALE = gettext_lazy("This result changed. Open the specimen again and check the latest revision.")


class FirstEntryErrors(ValidationError):
    """Only actual data errors, with a stable code for each failed line."""

    @property
    def codes_by_line(self):
        return {error.params["line"]: error.code for error in self.error_list}


@sensitive_variables()
def _value(requirement, value):
    if requirement.result_format == ResultFormat.CODED:
        if not isinstance(value, str) or value not in requirement.allowed_codes:
            raise ValidationError(
                {"value": _("Use an allowed code exactly as listed for this test.")}
            )
        return {"code": value}
    if requirement.result_format == ResultFormat.QUALITATIVE:
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_QUALITATIVE:
            raise ValidationError({"value": _("Enter an observation of 1 to 100 characters.")})
        try:
            validate_export_text(value)
        except ValidationError as exc:
            raise ValidationError({"value": exc}) from exc
        return {"qualitative": value.strip()}
    if requirement.result_format != ResultFormat.NUMERIC:
        raise ValidationError({"value": _("Check the result format on the protocol.")})
    if not isinstance(value, str) or not DECIMAL.fullmatch(value.strip()):
        raise ValidationError(
            {
                "value": _(
                    "Enter a number with up to 12 digits before and 12 after the decimal point."
                )
            }
        )
    text = value.strip()
    number = Decimal(text)
    # PostgreSQL numeric stores a single zero, regardless of sign.
    return {
        "number": number if number else abs(number),
        "decimal_places": len(text.partition(".")[2]),
    }


@sensitive_variables()
def _reason(reason, *, required):
    if not isinstance(reason, str) or "\x00" in reason or len(reason.strip()) > 500:
        raise ValidationError({"reason": _("Enter a reason of at most 500 characters.")})
    if required and not reason.strip():
        raise ValidationError({"reason": _("Give a reason for this change.")})
    return reason.strip()


@sensitive_variables()
def _lock(actor, specimen_id, roles, expected_revision):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, *roles)
    scope = (
        eligible_specimens()
        .filter(pk=specimen_id, visit__participant__study__in=staff_studies(actor))
        .values_list("visit__participant__study_id", "visit_id")
        .first()
    )
    if not scope:
        raise PermissionDenied
    study_id, visit_id = scope
    lock_study(actor, study_id, *roles)
    Visit.objects.select_for_update(of=("self",)).get(pk=visit_id, participant__study_id=study_id)
    specimen = (
        eligible_specimens()
        .filter(pk=specimen_id, visit_id=visit_id)
        .select_related("requirement")
        .select_for_update(of=("self",))
        .first()
    )
    if specimen is None:
        raise ValidationError(_("This specimen is no longer available for testing."))
    require_result_access(actor, study_id, specimen.requirement.test_code)
    latest = Result.objects.filter(specimen=specimen).order_by("-revision").first()
    if type(expected_revision) is not int or expected_revision != (
        latest.revision if latest else 0
    ):
        raise ValidationError(STALE)
    return actor, specimen, latest


@sensitive_variables()
def _observation(specimen, value, qc, reason, previous=None):
    if previous and previous.qc == Quality.PASS and not hasattr(previous, "review"):
        raise ValidationError(
            _("An independent reviewer must release or return this revision first.")
        )
    if qc not in Quality.values:
        raise ValidationError({"qc": _("Choose a quality control disposition.")})
    requirement = specimen.requirement
    result = Result(
        specimen=specimen,
        revision=previous.revision + 1 if previous else 1,
        test_code=requirement.test_code,
        unit=requirement.unit,
        qc=qc,
        **_value(requirement, value),
        reason=_reason(reason, required=previous is not None or qc == Quality.HOLD),
    )
    if previous and previous.released_at and (result.value, qc) == (previous.value, previous.qc):
        raise ValidationError(_("An amendment must change the value, precision or QC disposition."))
    return result


@sensitive_variables()
def _append(actor, result, *, batch=None, instrument=None, line=None):
    """Manual and CSV submissions use the same checks, record and audit event."""
    result.entered_by = actor
    result.save(force_insert=True)
    # Reasons and observations live only on the access-controlled, immutable records.
    details = {"revision": result.revision, "qc": result.qc}
    if batch:
        details.update(csv_batch=batch, line=line)
    if instrument:
        details.update(instrument_attempt=instrument.pk, line=line)
    record_event(actor=actor, action="result.submitted", obj=result, after=details)
    return result


@sensitive_variables()
@transaction.atomic
def submit_result(*, actor, specimen_id, value, qc, expected_revision, reason=""):
    """A first entry, correction after a return, resolution of a hold, or proposed amendment."""
    actor, specimen, previous = _lock(actor, specimen_id, ENTRY_ROLES, expected_revision)
    observation = _observation(specimen, value, qc, reason, previous)
    return _append(actor, observation)


@sensitive_variables()
def _first_entries(actor, study_id, rows, *, lock=False, expected=None):
    """The caller holds study scope. Each failed line has one stable code, never an input.

    The current protocol has one test per barcode. Keep resolution of the test and
    the target revision here so both file formats follow the same first-entry rules.
    """
    candidates = (
        eligible_specimens()
        .filter(
            visit__participant__study_id=study_id,
            barcode__in=[r.barcode for r in rows],
            results__isnull=True,
        )
        .select_related("requirement")
        .order_by("pk")
    )
    if lock:
        # Lock each level in primary key order, independent of file order. The study
        # row already serializes new results, changes in eligibility and closeout.
        list(
            Visit.objects.filter(pk__in=candidates.values("visit_id"))
            .order_by("pk")
            .select_for_update(of=("self",))
            .values_list("pk", flat=True)
        )
        candidates = candidates.select_for_update(of=("self",))
    available = {item.barcode: item for item in with_masking(actor, candidates)}
    # Check every resolved request before validating even the first observation.
    # The uploaded test code is untrusted and cannot identify the protected test.
    if any(item.is_masked for item in available.values()):
        raise PermissionDenied
    state = masking_state(actor, study_id)
    if expected is not None and any(
        [target.protection_id, target.grant_id] != state for target in expected
    ):
        raise ValidationError(_("Result masking changed. Check the file and preview again."))
    entries, targets, errors = [], [], []
    seen = set()
    for line, row in enumerate(rows, 2):
        specimen = available.get(row.barcode)
        if row.barcode in seen:
            errors.append(
                ValidationError(
                    _("Line %(line)s repeats a barcode already in this file."),
                    code=InstrumentReason.DUPLICATE,
                    params={"line": line},
                )
            )
        elif specimen is None:
            errors.append(
                ValidationError(
                    _(
                        "Line %(line)s has no specimen awaiting entry in this study. "
                        "Check the barcode."
                    ),
                    code=InstrumentReason.UNAVAILABLE,
                    params={"line": line},
                )
            )
        elif (
            row.test_code != specimen.requirement.test_code or row.unit != specimen.requirement.unit
        ):
            errors.append(
                ValidationError(
                    _("Line %(line)s must match the protocol test code and unit exactly."),
                    code=InstrumentReason.PROTOCOL,
                    params={"line": line},
                )
            )
        else:
            try:
                observation = _observation(specimen, row.value, row.qc, row.reason)
            except ValidationError as exc:
                errors.append(
                    ValidationError(
                        _("Line %(line)s. %(error)s"),
                        code=InstrumentReason(next(iter(exc.error_dict))),
                        params={"line": line, "error": exc.messages[0]},
                    )
                )
            else:
                entries.append(observation)
                targets.append(
                    csv_entry.Target(
                        specimen.pk,
                        specimen.revision,
                        specimen.visit_id,
                        specimen.requirement_id,
                        *state,
                    )
                )
        seen.add(row.barcode)
    if errors:
        raise FirstEntryErrors(errors)
    return entries, targets


@sensitive_variables()
def _normalized_rows(rows, entries):
    """Sign exactly what the preview shows, including precision and a single sign for zero."""
    return [
        row._replace(value=entry.value, reason=entry.reason)
        for row, entry in zip(rows, entries, strict=True)
    ]


@sensitive_variables()
@one_reading()
def preview_import(*, actor, study_id, content, as_results=False):
    """Return six-column rows, or the unsaved observations for a format-aware preview."""
    require_role(actor, *ENTRY_ROLES)
    if not staff_studies(actor).filter(pk=study_id).exists():
        raise PermissionDenied
    require_open(study_id)
    rows = csv_entry.read_rows(content)
    entries, targets = _first_entries(actor, study_id, rows)
    rows = _normalized_rows(rows, entries)
    return (entries if as_results else rows), csv_entry.sign(actor, study_id, rows, targets)


@sensitive_variables()
@transaction.atomic
def confirm_import(*, actor, token):
    """Commit every first entry with its audit event, or commit none. No bulk release."""
    actor = hold_actor(actor)
    study_id, rows, expected = csv_entry.read_preview(actor, token)
    lock_study(actor, study_id, *ENTRY_ROLES)
    entries, current = _first_entries(actor, study_id, rows, lock=True, expected=expected)
    if expected != current:
        raise ValidationError(
            _("A specimen changed after preview. Check the file and preview again.")
        )
    batch = uuid4().hex
    for line, observation in enumerate(entries, 2):
        _append(actor, observation, batch=batch, line=line)
    return len(entries)


@sensitive_variables()
@transaction.atomic
def review_result(*, actor, specimen_id, expected_revision, decision, reason=""):
    """Decide only on the current QC-passed observation. A return never overwrites the entry."""
    actor, specimen, result = _lock(actor, specimen_id, REVIEW_ROLES, expected_revision)
    if result is None or result.qc != Quality.PASS or hasattr(result, "review"):
        raise ValidationError(_("This specimen has no result awaiting review."))
    if Result.objects.filter(specimen=specimen, entered_by=actor).exists():
        raise PermissionDenied(_("Another person must review this result."))
    if decision not in Decision.values:
        raise ValidationError({"decision": _("Choose a review decision.")})
    reason = _reason(reason, required=decision == Decision.RETURN)
    review = ResultReview.objects.create(
        result=result, reviewer=actor, decision=decision, reason=reason
    )
    record_event(
        actor=actor,
        action="result.released" if decision == Decision.RELEASE else "result.returned",
        obj=result,
        after={"revision": result.revision, "review": review.pk},
    )
    return review
