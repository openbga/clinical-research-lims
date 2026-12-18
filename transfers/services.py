"""Prepare under the study lock and record each externally confirmed step once."""

from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_role
from core.audit import record_event
from studies.locking import advance_activity

from . import acknowledgements
from .layout import EDC_PROFILE, checksum, column_keys, edc_bytes, validate_mapping, verified_csv
from .models import (
    Acknowledgement,
    AcknowledgementFinding,
    AcknowledgementReview,
    Event,
    Specification,
    State,
    Transfer,
    TransferRow,
)
from .permissions import PRIOR_DELIVERY_ROLE, hold_study
from .selectors import batches_for, current_spec, preview, published_codes, stale, transfer_files

STALE_PREVIEW = gettext_lazy("The transfer changed. Check the latest rows before preparing a file.")
STALE_BATCH = gettext_lazy(
    "A release or specimen condition has changed. Void this preparation only if it is still "
    "unsent. If delivery already took place, a supervisor can record it with the delivery "
    "reference."
)
OUTSTANDING = gettext_lazy(
    "Record the handoff or void the prepared transfer before revising the specification."
)


def _text(value, name, limit, required=True):
    if not isinstance(value, str) or "\x00" in value or len(value.strip()) > limit:
        raise ValidationError({name: _("Use up to %(limit)s characters.") % {"limit": limit}})
    if required and not value.strip():
        raise ValidationError({name: _("This field is required.")})
    return value.strip()


@transaction.atomic
def save_specification(*, actor, study_id, expected_version, headers, test_codes, reason):
    actor, study = hold_study(actor, study_id)
    latest = current_spec(actor, study)
    if type(expected_version) is not int or expected_version != (latest.version if latest else 0):
        raise ValidationError(
            _("The specification changed. Reload and compare the current version.")
        )
    if batches_for(study).filter(state=State.PREPARED).exists():
        raise ValidationError(OUTSTANDING)
    validate_mapping(headers, test_codes, required_codes=published_codes(actor, study))
    columns = [[key, headers[key]] for key in column_keys(headers)]
    if latest and columns == latest.columns and test_codes == latest.test_codes:
        raise ValidationError(_("Change a column heading or a test code to save a new version."))
    spec = Specification.objects.create(
        study=study,
        version=expected_version + 1,
        columns=columns,
        test_codes=test_codes,
        created_by=actor,
        reason=_text(reason, "reason", 500),
    )
    record_event(
        actor=actor,
        action="transfer.specification",
        obj=spec,
        after={"study": study.pk, "version": spec.version},
    )
    return spec


@sensitive_variables()
@transaction.atomic
def prepare(*, actor, study_id, token):
    actor, study = hold_study(actor, study_id)
    plan = preview(actor, study)
    if not plan or not isinstance(token, str) or not constant_time_compare(plan.token, token):
        raise ValidationError(STALE_PREVIEW)
    transfer = Transfer.objects.create(
        specification=plan.specification,
        checksum=plan.digest,
        prepared_by=actor,
    )
    for row in plan.rows:
        row.transfer = transfer
    TransferRow.objects.bulk_create(plan.rows)
    record_event(
        actor=actor,
        action="transfer.prepared",
        obj=transfer,
        after={
            "specification": plan.specification.pk,
            "rows": len(plan.rows),
            "sha256": plan.digest,
        },
    )
    return transfer


def _held_transfer(actor, study_id, transfer_id, *, comparing=False):
    # Every writer holds the study, including results staff entering an amendment.
    # Re-read state after that lock so a concurrent void or delivery takes effect.
    actor, study = hold_study(actor, study_id, comparing=comparing)
    transfer = (
        transfer_files(actor)
        .select_related("specification__study")
        .filter(pk=transfer_id, specification__study=study)
        .first()
    )
    if not transfer:
        raise PermissionDenied
    return actor, transfer


def _append_event(actor, transfer, action, reference, reason, *, occurred_at=None):
    prior = occurred_at is not None
    event = Event.objects.create(
        actor=actor,
        transfer=transfer,
        action=action,
        occurred_at=occurred_at,
        reference=_text(reference, "reference", 120, required=action != State.VOID),
        reason=_text(
            reason, "reason", 500, required=prior or action in (State.VOID, State.REJECTED)
        ),
    )
    # References and explanations stay on the scoped history record.
    after = {"state": action, "event": event.pk}
    if prior:
        after["prior_delivery_confirmed"] = True
    record_event(
        actor=actor,
        action=f"transfer.{action}",
        obj=transfer,
        before={"state": transfer.state},
        after=after,
    )
    return event


@transaction.atomic
def record_step(*, actor, study_id, transfer_id, action, reference="", reason=""):
    actor, transfer = _held_transfer(actor, study_id, transfer_id)
    if action in (State.VOID, State.SENT):
        required = State.PREPARED
    elif action in (State.ACCEPTED, State.REJECTED):
        required = State.SENT
    else:
        raise ValidationError(_("Choose a handoff, response or void."))
    if transfer.state != required:
        raise ValidationError(_("The transfer is no longer at this step. Check its history."))
    if action == State.SENT:
        if stale(actor, transfer):
            raise ValidationError(STALE_BATCH)
        verified_csv(transfer, transfer.rows.all())
    return _append_event(actor, transfer, action, reference, reason)


@transaction.atomic
def record_prior_delivery(
    *, actor, study_id, transfer_id, confirmed, occurred_at, reference, reason
):
    """Document an external delivery of a blocked file. Never send a file."""
    actor, transfer = _held_transfer(actor, study_id, transfer_id)
    require_role(actor, PRIOR_DELIVERY_ROLE)
    if transfer.state != State.PREPARED or not stale(actor, transfer):
        raise ValidationError(_("Only a blocked preparation can have a prior delivery recorded."))
    if confirmed is not True:
        raise ValidationError(
            {"confirmed": _("Confirm that this exact file was already delivered.")}
        )
    if not isinstance(occurred_at, datetime) or timezone.is_naive(occurred_at):
        raise ValidationError({"occurred_at": _("Enter the date and time of the delivery.")})
    if occurred_at <= transfer.prepared_at:
        raise ValidationError({"occurred_at": _("Delivery must be after the file was prepared.")})
    if occurred_at > timezone.now():
        raise ValidationError({"occurred_at": _("Delivery cannot be in the future.")})
    return _append_event(actor, transfer, State.SENT, reference, reason, occurred_at=occurred_at)


@sensitive_variables()
@transaction.atomic
def compare_acknowledgement(*, actor, study_id, transfer_id, content, edc=False):
    """Return the original comparison on a retry, even after its review or a final response."""
    actor, transfer = _held_transfer(actor, study_id, transfer_id, comparing=True)
    if not transfer.delivered:
        raise ValidationError(_("Only a delivered transfer can have an acknowledgement."))
    if not isinstance(content, bytes) or len(content) > acknowledgements.MAX_BYTES:
        raise ValidationError(_("Choose a CSV file no larger than 128 KiB."))
    digest = checksum(content)
    # Verify the complete package even for a replay. Use the same frozen rows
    # for its header, checksum and comparison, including after a reissue.
    if edc:
        rows = transfer.rows.all()
        package_sha256 = checksum(edc_bytes(transfer, rows))
        expected = ((row.cells["release"], row.pk) for row in rows)
    else:
        package_sha256 = None
        expected = transfer.rows.values_list("cells__release", "pk")
    # A file seen through one form must still fail validation in the other.
    previous = transfer.acknowledgements.filter(
        checksum=digest, edc_receipt__isnull=not edc
    ).first()
    if previous:
        return previous, False
    summary, findings = acknowledgements.compare(
        content, str(transfer), expected, package_sha256=package_sha256
    )
    # Keep the sponsor's reference on the scoped acknowledgement, outside audit details.
    receipt = summary.pop("edc_receipt", None)
    if receipt is not None and transfer.acknowledgements.filter(edc_receipt=receipt).exists():
        raise ValidationError(
            _(
                "This receipt number already identifies a different file. "
                "Ask the sponsor for a new number for a corrected receipt."
            )
        )
    advance_activity(transfer.specification.study_id)
    comparison = Acknowledgement.objects.create(
        actor=actor, transfer=transfer, checksum=digest, edc_receipt=receipt, **summary
    )
    for finding in findings:
        finding.acknowledgement = comparison
    AcknowledgementFinding.objects.bulk_create(findings)
    after = {"acknowledgement": comparison.pk, "sha256": digest, **summary}
    if edc:
        after["profile"] = EDC_PROFILE
    record_event(
        actor=actor,
        action="transfer.compared",
        obj=transfer,
        after=after,
    )
    return comparison, True


@sensitive_variables()
@transaction.atomic
def review_acknowledgement(*, actor, study_id, transfer_id, acknowledgement_id, reason):
    actor, transfer = _held_transfer(actor, study_id, transfer_id)
    comparison = (
        transfer.acknowledgements.select_related("review").filter(pk=acknowledgement_id).first()
    )
    if not comparison:
        raise PermissionDenied
    if not comparison.outstanding:
        raise ValidationError(
            _("This acknowledgement has no outstanding findings. Check its history.")
        )
    review = AcknowledgementReview.objects.create(
        actor=actor, acknowledgement=comparison, reason=_text(reason, "reason", 500)
    )
    record_event(
        actor=actor,
        action="transfer.acknowledgement_reviewed",
        obj=transfer,
        after={"acknowledgement": comparison.pk, "review": review.pk},
    )
    return review
