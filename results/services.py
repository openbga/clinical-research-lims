"""Append one observation or one decision under the laboratory's shared lock order.

The study lock serializes entry with sponsor transfers. The request lock protects the
gap before the first revision, including decisions to close and reopen a request.
"""

import json
from collections import Counter
from decimal import Decimal
from uuid import uuid4

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import Deactivation, User
from accounts.roles import require_role
from core import release_signing
from core.audit import record_event
from core.concurrency import is_reading_account, one_reading
from specimens.models import Specimen
from specimens.selectors import eligible_specimens
from studies.locking import LOCKED, StudyLocked, require_open, with_lock_state
from studies.masking import masking_state, require_result_access
from studies.models import ResultFormat, StudyMember, Visit
from studies.permissions import lock_study, staff_studies
from studies.validators import DECIMAL, validate_export_text

from . import correction_notices, csv_entry, ranges, signatures
from .models import (
    MAX_QUALITATIVE,
    Decision,
    Disposition,
    InstrumentReason,
    Quality,
    RangeIndicator,
    RepeatReason,
    RepeatRequest,
    RequestDisposition,
    Result,
    ResultReview,
    TestRequest,
)
from .permissions import ENTRY_ROLES, REVIEW_ROLES
from .selectors import (
    State,
    reportable_observations,
    result_worklist,
    with_request_masking,
    with_result_state,
)

STALE = gettext_lazy("This result changed. Open the test request again and check its status.")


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


def _roles(intent):
    if intent in ("entry", "repeat"):
        return ENTRY_ROLES
    if intent == "review" or intent in Disposition.values:
        return REVIEW_ROLES
    raise ValidationError(_("Choose a test request action."))


@sensitive_variables()
def _latest(actor, request, study_id, intent):
    require_result_access(actor, study_id, request.requirement.test_code)
    revisions = request.results()
    if intent not in ("entry", "repeat") and revisions.filter(entered_by=actor).exists():
        raise PermissionDenied(_("Another person must review this result."))
    return revisions.select_related("review__reported", "repeat").order_by("-revision").first()


def _confirmation_scope(actor, study_id, intent):
    """Invalidate pending work after lost and restored access, even on ordinary studies.

    These markers only bind an authorized action. Admins need no study membership.
    """
    roles = actor.groups.through.objects.filter(
        user=actor, group__name__in=(*_roles(intent), "admin")
    ).order_by("pk")
    member = StudyMember.objects.filter(user_id=actor.pk, study_id=study_id)
    ended = Deactivation.objects.filter(user_id=actor.pk).order_by("-pk")
    return {
        "role_ids": ArraySubquery(roles.values("pk")),
        "member_revision": Coalesce(Subquery(member.values("revision")[:1]), 0),
        "deactivation_id": Coalesce(Subquery(ended.values("pk")[:1]), 0),
    }


@sensitive_variables()
def _proof(actor, request, study_id, intent, latest, sequence):
    # A review can change the available actions without advancing the revision.
    scope = _confirmation_scope(actor, study_id, intent)
    payload = [
        actor.pk,
        User.objects.values(**scope).get(pk=actor.pk),
        intent,
        study_id,
        request.pk,
        request.specimen_id,
        request.specimen.revision,
        request.requirement_id,
        latest.pk if latest else 0,
        latest.revision if latest else 0,
        latest.review.pk if latest and hasattr(latest, "review") else 0,
        latest.repeat.pk if latest and hasattr(latest, "repeat") else 0,
        sequence,
        masking_state(actor, study_id),
    ]
    if intent == "entry":
        day, version, alert = request.entry_range
        payload.extend([str(day), version.pk if version else None, alert.pk if alert else None])
    if intent == "review":
        payload.append(request.signing_rule.revision)
    return salted_hmac("results.request", json.dumps(payload), algorithm="sha256").hexdigest()


@sensitive_variables()
@one_reading()
def confirmation_token(*, actor, request_id, intent):
    """Opaque confirmation for an action form drawn in the caller's authorized reading."""
    if not is_reading_account(actor):
        actor = User.objects.filter(pk=getattr(actor, "pk", None)).first()
    if actor is None:
        raise PermissionDenied
    require_role(actor, *_roles(intent))
    request = result_worklist(actor).filter(pk=request_id).first()
    if request is None or request.is_masked:
        raise PermissionDenied
    study_id = request.specimen.visit.participant.study_id
    require_open(study_id)
    latest = _latest(actor, request, study_id, intent)
    if intent == "entry":
        request.entry_range = ranges.for_entry(request, study_id)
    if intent == "review":
        request.signing_rule = release_signing.rule()
    return _proof(actor, request, study_id, intent, latest, request.disposition_sequence)


def _target(actor, request_id, specimen_id):
    """Resolve a legacy ID against all scheduled tests, before masking or completion."""
    if (request_id is None) == (specimen_id is None):
        raise ValidationError(_("Choose one test request."))
    specimens = eligible_specimens().filter(visit__participant__study__in=staff_studies(actor))
    scope = TestRequest.objects.filter(specimen__in=specimens).values_list(
        "pk", "specimen_id", "specimen__visit_id", "specimen__visit__participant__study_id"
    )
    try:
        if request_id is not None:
            return scope.get(pk=request_id)
        return scope.get(specimen_id=specimen_id)
    except TestRequest.DoesNotExist:
        raise PermissionDenied from None
    except TestRequest.MultipleObjectsReturned:
        raise ValidationError(_("Choose one test request.")) from None


@sensitive_variables()
def _lock(actor, request_id, specimen_id, intent, expected_revision, expected_sequence, token):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    roles = _roles(intent)
    require_role(actor, *roles)
    request_id, specimen_id, visit_id, study_id = _target(actor, request_id, specimen_id)
    lock_study(actor, study_id, *roles)
    Visit.objects.select_for_update(of=("self",)).get(pk=visit_id, participant__study_id=study_id)
    specimens = eligible_specimens().filter(pk=specimen_id, visit_id=visit_id)
    if not specimens.select_for_update(of=("self",)).exists():
        raise ValidationError(_("This specimen is no longer available for testing."))
    request = (
        TestRequest.objects.filter(pk=request_id, specimen__in=specimens)
        .select_related("specimen__visit__shipment", "specimen__visit__participant", "requirement")
        .select_for_update(of=("self",))
        .first()
    )
    if request is None:
        raise ValidationError(_("This specimen is no longer available for testing."))
    latest = _latest(actor, request, study_id, intent)
    # Preserve review and correction of work already recorded. The same study
    # lock serializes new work with the creation of a disposition instruction.
    if (intent == "repeat" or (intent == "entry" and not latest)) and hasattr(
        request.specimen, "disposition_item"
    ):
        raise ValidationError(_("This container is covered by a disposition instruction."))
    disposition = request.dispositions.values_list("sequence", "action").last()
    sequence, action = disposition or (0, None)
    if (
        type(expected_revision) is not int
        or expected_revision != (latest.revision if latest else 0)
        or type(expected_sequence) is not int
        or expected_sequence != sequence
    ):
        raise ValidationError(STALE, code="stale")
    if intent == "entry":
        request.entry_range = ranges.for_entry(request, study_id)
    if intent == "review":
        request.signing_rule = release_signing.locked_rule()
    if token is not None and (
        not isinstance(token, str)
        or not constant_time_compare(
            token, _proof(actor, request, study_id, intent, latest, sequence)
        )
    ):
        raise ValidationError(STALE, code="stale")
    if (action == Disposition.CLOSE) != (intent == Disposition.REOPEN):
        raise ValidationError(_("Check whether this test request is open or closed."))
    if latest and hasattr(latest, "repeat") and intent != "entry":
        raise ValidationError(STALE, code="stale")
    return actor, request, latest


@sensitive_variables()
def _require_completed_review(latest):
    if latest and latest.qc == Quality.PASS and not hasattr(latest, "review"):
        raise ValidationError(
            _("An independent reviewer must release or return this revision first.")
        )


@sensitive_variables()
def _observation(request, value, qc, reason, previous=None):
    repeating = previous and hasattr(previous, "repeat")
    if not repeating:
        _require_completed_review(previous)
    if qc not in Quality.values:
        raise ValidationError({"qc": _("Choose a quality control disposition.")})
    requirement = request.requirement
    result = Result(
        specimen=request.specimen,
        revision=previous.revision + 1 if previous else 1,
        test_code=requirement.test_code,
        unit=requirement.unit,
        qc=qc,
        **_value(requirement, value),
        reason=_reason(reason, required=previous is not None or qc == Quality.HOLD),
    )
    if previous:
        result.repeat_count = previous.repeat_count + int(repeating)
        result.observation = result.repeat_count + 1 if repeating else previous.reported.observation
    if result.number is not None:
        result.range_on, result.reference_range, result.alert_limit = request.entry_range
        result.is_alert = ranges.compare(result.number, result.alert_limit) in (
            RangeIndicator.LOW,
            RangeIndicator.HIGH,
        )
        result.range_indicator = ranges.compare(result.number, result.reference_range)
    if (
        previous
        and not repeating
        and previous.released_at
        and result.alert_limit_id == previous.reported.alert_limit_id
        and (result.value, qc, result.reference_range_id)
        == (previous.reported.value, previous.reported.qc, previous.reported.reference_range_id)
    ):
        raise ValidationError(
            _(
                "An amendment must change the value, precision, reference range, "
                "alert limits or QC disposition."
            )
        )
    return result


@sensitive_variables()
def _append(actor, result, *, batch=None, instrument=None, line=None, prior_instruction=None):
    """Manual and CSV submissions use the same checks, record and audit event."""
    result.entered_by = actor
    result.save(force_insert=True)
    # Reasons and observations live only on the access-controlled, immutable records.
    details = {"revision": result.revision, "qc": result.qc}
    if prior_instruction:
        details["measured_before_instruction"] = prior_instruction
    if batch:
        details.update(csv_batch=batch, line=line)
    if instrument:
        details.update(instrument_attempt=instrument.pk, line=line)
    record_event(actor=actor, action="result.submitted", obj=result, after=details)
    return result


@sensitive_variables()
@transaction.atomic
def request_repeat(
    *,
    actor,
    request_id,
    expected_revision,
    expected_sequence=0,
    category,
    note="",
    token=None,
):
    actor, request, latest = _lock(
        actor, request_id, None, "repeat", expected_revision, expected_sequence, token
    )
    if not latest:
        raise ValidationError(_("Record a result before requesting a repeat."))
    if category not in RepeatReason.values:
        raise ValidationError({"category": _("Choose a repeat reason.")})
    if not isinstance(note, str) or "\x00" in note or len(note.strip()) > 500:
        raise ValidationError({"note": _("Enter up to 500 characters.")})
    if not note.strip() and category in (RepeatReason.SPONSOR, RepeatReason.OTHER):
        raise ValidationError({"note": _("Give the sponsor reference or explain the reason.")})
    repeat = RepeatRequest.objects.create(
        after=latest, category=category, note=note.strip(), actor=actor
    )
    record_event(
        actor=actor, action="result.repeat_requested", obj=request, after={"repeat": repeat.pk}
    )
    return repeat


@sensitive_variables()
@transaction.atomic
def submit_result(
    *,
    actor,
    request_id=None,
    specimen_id=None,
    value,
    qc,
    expected_revision,
    repeat_id=None,
    measured_before_instruction=False,
    expected_sequence=0,
    reason="",
    token=None,
):
    """Append one entry. A pending repeat must be confirmed explicitly."""
    actor, request, previous = _lock(
        actor, request_id, specimen_id, "entry", expected_revision, expected_sequence, token
    )
    pending = getattr(previous, "repeat", None)
    if (pending.pk if pending else None) != repeat_id or (pending and type(repeat_id) is not int):
        raise ValidationError(STALE, code="stale")
    item = getattr(request.specimen, "disposition_item", None) if pending else None
    if item and measured_before_instruction is not True:
        raise ValidationError(_("This container is covered by a disposition instruction."))
    observation = _observation(request, value, qc, reason, previous)
    return _append(actor, observation, prior_instruction=item.instruction_id if item else None)


def _locked_ids(records):
    return list(records.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))


@sensitive_variables()
def _entry_requests(actor, study_id, rows, lock):
    """Resolve all published tests for each barcode, including closed or completed work."""
    specimens = Specimen.objects.filter(
        visit__participant__study_id=study_id, barcode__in={row.barcode for row in rows}
    )
    if lock:
        # The caller holds the study. Lock each level in PK order, independent of file
        # order, then read status and authorization in a fresh statement after any wait.
        _locked_ids(Visit.objects.filter(pk__in=specimens.values("visit_id")))
        specimens = _locked_ids(specimens)
    requests = TestRequest.objects.filter(specimen__in=specimens)
    if lock:
        requests = TestRequest.objects.filter(pk__in=_locked_ids(requests))
    return (
        with_result_state(with_request_masking(actor, requests))
        .select_related("specimen__visit__shipment", "specimen__visit__participant", "requirement")
        .annotate(
            eligible=Exists(
                eligible_specimens().filter(
                    pk=OuterRef("specimen_id"), disposition_item__isnull=True
                )
            ),
            **_confirmation_scope(actor, study_id, "entry"),
        )
    )


@sensitive_variables()
def _first_entries(actor, study_id, rows, *, lock=False, expected=None):
    """The caller holds study scope. Each failed line has one stable code, never an input."""
    candidates = _entry_requests(actor, study_id, rows, lock)
    requests = {(r.specimen.barcode, r.requirement.test_code): r for r in candidates}
    per_specimen = Counter(r.specimen_id for r in candidates)
    protected = {r.specimen.barcode for r in candidates if r.is_masked}
    awaiting_entry = {
        r.specimen.barcode for r in candidates if r.eligible and r.result_state == State.NEW
    }
    # Check the entire file before validating any value. An exact unmasked sibling is
    # allowed. An unknown test on a protected container cannot establish that access.
    for row in rows:
        request = requests.get((row.barcode, row.test_code))
        unresolved = request is None and row.barcode in protected
        if unresolved or (request is not None and request.is_masked):
            raise PermissionDenied
    state = masking_state(actor, study_id)
    if expected is not None and any(
        [target.protection_id, target.grant_id] != state for target in expected
    ):
        raise ValidationError(_("Result masking changed. Check the file and preview again."))
    versions = ranges.index_ranges(study_id, (r for r in candidates if not r.is_masked))
    entries, targets, errors = [], [], []
    seen = set()
    for line, row in enumerate(rows, 2):
        pair = (row.barcode, row.test_code)
        request = requests.get(pair)
        if pair in seen:
            errors.append(
                ValidationError(
                    _("Line %(line)s repeats a barcode and test code already in this file."),
                    code=InstrumentReason.DUPLICATE,
                    params={"line": line},
                )
            )
        elif row.barcode not in awaiting_entry or (
            request is not None and request.result_state != State.NEW
        ):
            errors.append(
                ValidationError(
                    _(
                        "Line %(line)s has no specimen awaiting entry in this study. "
                        "Check the barcode and test code."
                    ),
                    code=InstrumentReason.UNAVAILABLE,
                    params={"line": line},
                )
            )
        elif request is None or row.unit != request.requirement.unit:
            errors.append(
                ValidationError(
                    _("Line %(line)s must match the protocol test code and unit exactly."),
                    code=InstrumentReason.PROTOCOL,
                    params={"line": line},
                )
            )
        else:
            try:
                request.entry_range = ranges.applicable(request, versions)
                observation = _observation(request, row.value, row.qc, row.reason)
            except ValidationError as exc:
                errors.append(
                    ValidationError(
                        _("Line %(line)s. %(error)s"),
                        code=InstrumentReason(next(iter(exc.error_dict))),
                        params={"line": line, "error": exc.messages[0]},
                    )
                )
            else:
                # Preview renderers need this test's format, which can differ from
                # the first requirement, and its own access record even if the
                # file omits every other request on this specimen.
                request.grouped = per_specimen[request.specimen_id] > 1
                observation.test_request = request
                entries.append(observation)
                specimen = request.specimen
                targets.append(
                    csv_entry.Target(
                        specimen.pk,
                        specimen.revision,
                        specimen.visit_id,
                        request.requirement_id,
                        request.pk,
                        request.disposition_sequence,
                        *state,
                        request.role_ids,
                        request.member_revision,
                        request.deactivation_id,
                        observation.reference_range_id,
                        observation.range_on.isoformat() if observation.range_on else "",
                        observation.alert_limit_id,
                    )
                )
        seen.add(pair)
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
    study = with_lock_state(staff_studies(actor)).filter(pk=study_id).first()
    if study is None:
        raise PermissionDenied
    if study.locked:
        raise StudyLocked(LOCKED)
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
def review_result(
    *,
    actor,
    request_id=None,
    specimen_id=None,
    expected_revision,
    expected_sequence=0,
    decision,
    reported_id=None,
    reason="",
    token=None,
    confirm_password=None,
):
    """Decide only on the current QC-passed observation. A return never overwrites the entry."""
    checked = None
    if decision == Decision.RELEASE and confirm_password:
        checked = release_signing.verify_password(actor, confirm_password)
    with transaction.atomic():
        actor, request, result = _lock(
            actor, request_id, specimen_id, "review", expected_revision, expected_sequence, token
        )
        if result is None or result.qc != Quality.PASS or hasattr(result, "review"):
            raise ValidationError(_("This test request has no result awaiting review."))
        if decision not in Decision.values:
            raise ValidationError({"decision": _("Choose a review decision.")})
        choose = decision == Decision.RELEASE and result.repeat_count > 0
        if choose:
            eligible = reportable_observations(
                request.results().select_related("review").order_by("revision")
            )
            if type(reported_id) is not int or reported_id not in {row.pk for row in eligible}:
                raise ValidationError({"reported_id": _("Choose a reported observation.")})
        elif reported_id is not None:
            raise ValidationError(_("Choose an observation only when releasing a repeat."))
        reason = _reason(reason, required=choose or decision == Decision.RETURN)
        signing = decision == Decision.RELEASE and request.signing_rule.enabled
        if signing and confirm_password is None:
            # A pre-signing singleton form had neither a rule token nor a password field.
            raise ValidationError(_("Reopen the review to enter your password."), code="stale")
        if signing and (not checked or not constant_time_compare(actor.password, checked)):
            raise ValidationError(
                {"confirm_password": _("Enter your password again to sign this release.")}
            )
        review = ResultReview.objects.create(
            result=result, reviewer=actor, decision=decision, reason=reason, reported_id=reported_id
        )
        after = {"revision": result.revision, "review": review.pk}
        if signing:
            after["signature"] = signatures.approve(request, review).pk
        record_event(
            actor=actor,
            action="result.released" if decision == Decision.RELEASE else "result.returned",
            obj=result,
            after=after,
        )
        if decision == Decision.RELEASE:
            correction_notices.record(request, result)

    return review


@sensitive_variables()
@transaction.atomic
def decide_request(
    *, actor, request_id, expected_revision, expected_sequence, action, reason, token=None
):
    """Close without a release or reopen, preserving all entries and decisions."""
    if action not in Disposition.values:
        raise ValidationError(_("Choose whether to close or reopen this request."))
    actor, request, latest = _lock(
        actor, request_id, None, action, expected_revision, expected_sequence, token
    )
    _require_completed_review(latest)
    if request.results().filter(review__decision=Decision.RELEASE).exists():
        raise ValidationError(
            _("A test with a previous release cannot be closed without a result.")
        )
    disposition = RequestDisposition.objects.create(
        request=request,
        sequence=expected_sequence + 1,
        action=action,
        actor=actor,
        result=latest,
        reason=_reason(reason, required=True),
    )
    record_event(
        actor=actor,
        action="result.request_closed"
        if action == Disposition.CLOSE
        else "result.request_reopened",
        obj=request,
        after={"disposition": disposition.pk},
    )
    return disposition
