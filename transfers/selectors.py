"""Study-scoped work queues, row previews and frozen files."""

from dataclasses import dataclass
from datetime import UTC

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, Func, OuterRef, Q, Subquery, TextField, Value
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from core.concurrency import one_reading
from results.models import RangeIndicator, Result
from results.selectors import released_results
from specimens.models import Arrival
from studies.locking import with_lock_state
from studies.masking import masking_state
from studies.models import Requirement

from .layout import checksum, column_keys, csv_bytes
from .models import Acknowledgement, Specification, State, Transfer, TransferRow
from .permissions import transfer_studies

BATCH_SIZE = 100
QUEUES = {
    "ready": {"has_results": True, "awaiting_handoff": False, "mapping_version__isnull": False},
    "prepared": {"awaiting_handoff": True},
    "sent": {"awaiting_response": True},
    "setup": {"mapping_version__isnull": True, "locked": False},
    "changed": {"changed_since_delivery": True},
    "acknowledgements": {"acknowledgements_to_review": True},
}


def open_acknowledgements():
    """For composition within a study scope already authorized by the caller."""
    return Acknowledgement.objects.filter(review__isnull=True).exclude(
        missing=0, unknown=0, duplicates=0, rejected=0
    )


def transfer_files(user):
    """Whole-file scope, shared by detail, history, downloads and locked comparisons."""
    return Transfer.objects.with_state().filter(specification__study__in=transfer_studies(user))


def unresolved_acknowledgements(user, study):
    return open_acknowledgements().filter(
        transfer__in=transfer_files(user).filter(specification__study=study)
    )


def study_queue(user):
    scoped = transfer_studies(user)
    specs = Specification.objects.filter(study_id=OuterRef("pk")).order_by("-version")
    batches = Transfer.objects.with_state().filter(specification__study_id=OuterRef("pk"))
    # Let PostgreSQL compute each set of study IDs once for the dashboard counts.
    # Scope the transfer independently of the release referenced by its frozen row.
    pending = _next_results(user, None).order_by().values("specimen__visit__participant__study_id")
    changed = (
        _changed_rows(user)
        .filter(transfer__specification__study__in=scoped)
        .order_by()
        .values("transfer__specification__study_id")
    )
    return with_lock_state(scoped).annotate(
        has_results=Q(pk__in=pending),
        changed_since_delivery=Q(pk__in=changed),
        mapping_version=Subquery(specs.values("version")[:1]),
        awaiting_handoff=Exists(batches.filter(state=State.PREPARED)),
        awaiting_response=Exists(batches.filter(state=State.SENT)),
        acknowledgements_to_review=Exists(
            open_acknowledgements().filter(transfer__specification__study_id=OuterRef("pk"))
        ),
    )


def current_spec(user, study):
    return (
        Specification.objects.select_related("created_by")
        .filter(study=study, study__in=transfer_studies(user))
        .order_by("-version")
        .first()
    )


def published_codes(user, study):
    return list(
        Requirement.objects.filter(
            plan__protocol__study=study,
            plan__protocol__study__in=transfer_studies(user),
            plan__protocol__published_at__isnull=False,
        )
        .order_by("test_code")
        .values_list("test_code", flat=True)
        .distinct()
    )


def batches_for(study):
    """For an already authorized study, including the value-free closeout counts."""
    return Transfer.objects.with_state().filter(specification__study=study)


def _condition_codes(specimen_id):
    """One CSV cell per container. Read just the latest codes, never the receipt notes."""
    latest = Arrival.objects.filter(specimen_id=OuterRef(specimen_id)).order_by("-pk")
    codes = Func(
        Subquery(latest.values("conditions")[:1]),
        Value(","),
        function="ARRAY_TO_STRING",
        output_field=TextField(),
    )
    return Coalesce(codes, Value(""), output_field=TextField())


def _with_condition_changes(rows):
    # Compare only the codes the file disclosed. An omitted column, a logger change
    # or a correction to another receipt field cannot invalidate a preparation.
    return rows.alias(frozen_condition=KT("cells__specimen_condition")).annotate(
        condition_changed=Q(
            cells__has_key="specimen_condition",
            result__specimen__visit__participant__study_id=F("transfer__specification__study_id"),
        )
        & ~Q(frozen_condition=_condition_codes("result__specimen_id"))
    )


def _changed_rows(user):
    """A pending amendment suspends a release. Only a later handoff clears its flag.

    There can be one outstanding preparation per study, so the latest delivered
    row for a requested test has the greatest transfer ID among its handoffs.
    Compare IDs, never exposing an unreviewed amendment or its value.
    """
    sent = TransferRow.objects.filter(transfer__events__action=State.SENT)
    later = sent.filter(
        result__specimen_id=OuterRef("result__specimen_id"),
        result__test_code=OuterRef("result__test_code"),
        transfer_id__gt=OuterRef("transfer_id"),
    )
    return _with_condition_changes(sent.exclude(Exists(later))).filter(
        ~Q(result__in=released_results(user)) | Q(condition_changed=True)
    )


def delivery_history(user, study):
    changes = _changed_rows(user).filter(transfer_id=OuterRef("pk"))
    return (
        transfer_files(user)
        .filter(specification__study=study)
        .annotate(
            changed_since_delivery=Exists(changes),
            acknowledgements_to_review=Exists(
                open_acknowledgements().filter(transfer_id=OuterRef("pk"))
            ),
        )
    )


def _prior_rows(study, results):
    """Last handoff for each requested test, even if the sponsor mapping changed."""
    selected = Result.objects.filter(
        pk__in=[result.pk for result in results],
        specimen_id=OuterRef("result__specimen_id"),
        test_code=OuterRef("result__test_code"),
    )
    previous = (
        TransferRow.objects.filter(
            Exists(selected),
            transfer__specification__study=study,
            transfer__events__action=State.SENT,
        )
        .select_related("result", "transfer")
        .order_by("result__specimen_id", "result__test_code", "-transfer_id")
        .distinct("result__specimen_id", "result__test_code")
    )
    return {(row.result.specimen_id, row.result.test_code): row for row in previous}


def _next_results(user, study):
    # A rejected or voided batch frees the revision for another attempt.
    taken = TransferRow.objects.filter(result=OuterRef("pk")).exclude(
        transfer__events__action__in=(State.VOID, State.REJECTED)
    )
    return (
        released_results(user, study)
        .exclude(Exists(taken))
        .select_related(
            "reference_range",
            "review__reported__reference_range",
            "specimen__visit__participant",
            "specimen__visit__plan__protocol",
            "specimen__visit__shipment",
        )
        .order_by("review__reviewed_at", "pk")
    )


def _utc(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else ""


def _row(spec, sites, result, previous, ordinal):
    specimen = result.specimen
    participant = specimen.visit.participant
    plan = specimen.visit.plan
    shipment = getattr(specimen.visit, "shipment", None)
    if participant.site_id not in sites or plan.protocol.study_id != spec.study_id:
        raise ValidationError(
            _("Row %(ordinal)s: Check its study and site assignment.") % {"ordinal": ordinal}
        )
    if result.test_code not in spec.test_codes:
        raise ValidationError(_("A released test has no sponsor code. Revise the specification."))
    # The release identifies the decision even when the reviewer chose an earlier observation.
    reported = result.reported
    cells = {
        "study": spec.study.code,
        "protocol": plan.protocol.label,
        "site": sites[participant.site_id],
        "participant": participant.code,
        "visit": plan.name,
        "timepoint": plan.timepoint,
        "collected_at": _utc(shipment.collected_at) if shipment else "",
        "specimen": specimen.barcode,
        "material": specimen.specimen_type,
        "test": spec.test_codes[result.test_code],
        "result": reported.value,
        "unit": reported.unit,
        "repeat_count": str(result.repeat_count),
        "release": str(result.pk),
        "revision": str(result.revision),
        "released_at": _utc(result.released_at),
        "change": "NEW",
        "prior_batch": "",
        "prior_release": "",
        "prior_revision": "",
    }
    if previous:
        cells["change"] = "REISSUE" if previous.result_id == result.pk else "CORRECTION"
        cells["prior_batch"] = str(previous.transfer)
        cells["prior_release"] = str(previous.result_id)
        cells["prior_revision"] = previous.cells["revision"]
    # The reported observation keeps the limits in force at entry.
    limits = reported.reference_range
    cells.update(
        range_lower=limits.lower_text if limits else "",
        range_upper=limits.upper_text if limits else "",
        range_indicator=reported.range_indicator
        or (RangeIndicator.NONE if reported.number is not None else ""),
    )
    if "specimen_condition" in dict(spec.columns):
        cells["specimen_condition"] = result.specimen_condition
    return TransferRow(
        result=result,
        ordinal=ordinal,
        previous=previous,
        cells={key: cells[key] for key, _ in spec.columns},
    )


@dataclass(frozen=True)
class Preview:
    specification: Specification
    rows: list[TransferRow]
    more: bool
    digest: str
    token: str


@sensitive_variables()
@one_reading()
def preview(user, study):
    """Check the release set and produce the same files for preview and preparation.

    The preview runs inside the page's single reading. Preparation repeats it
    after taking the study lock. Changes to the rows, mapping, latest batch,
    protected tests or named grant invalidate a pending confirmation.
    """
    locked = (
        with_lock_state(transfer_studies(user))
        .filter(pk=study.pk)
        .values_list("locked", flat=True)
        .first()
    )
    if locked is None:
        raise PermissionDenied
    if locked:
        return None
    spec = current_spec(user, study)
    batches = batches_for(study)
    if not spec or batches.filter(state=State.PREPARED).exists():
        return None
    # A new required field needs explicit sign-off. Frozen files always use
    # the exact column list saved with their original specification.
    if [key for key, _ in spec.columns] != column_keys(dict(spec.columns)):
        raise ValidationError(_("Revise the specification to confirm the updated file columns."))
    pending = _next_results(user, study)
    if "specimen_condition" in dict(spec.columns):
        pending = pending.annotate(specimen_condition=_condition_codes("specimen_id"))
    results = list(pending[: BATCH_SIZE + 1])
    if not results:
        return None
    sites = dict(study.study_sites.values_list("site_id", "code"))
    selected = results[:BATCH_SIZE]
    prior = _prior_rows(study, selected)
    rows = [
        _row(spec, sites, result, prior.get((result.specimen_id, result.test_code)), i)
        for i, result in enumerate(selected, 1)
    ]
    digest = checksum(csv_bytes(spec, rows))
    latest = batches.values_list("pk", flat=True).first()
    protection, grant = masking_state(user, study.pk)
    token = salted_hmac(
        "transfers.preview",
        f"{spec.pk}:{latest}:{digest}:{protection}:{grant}",
        algorithm="sha256",
    ).hexdigest()
    return Preview(spec, rows, len(results) > BATCH_SIZE, digest, token)


def frozen_rows(user, batch):
    """A previously loaded batch cannot authorize its frozen values after revocation."""
    current = released_results(user).filter(pk=OuterRef("result_id"))
    rows = batch.rows.filter(transfer__in=transfer_files(user))
    return _with_condition_changes(rows).annotate(release_changed=~Exists(current))


def stale(user, batch):
    """Do not send a preparation if its releases or included specimen conditions changed."""
    return (
        frozen_rows(user, batch)
        .filter(Q(release_changed=True) | Q(condition_changed=True))
        .exists()
    )
