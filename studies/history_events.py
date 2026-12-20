"""One study's change events, including the period before events carried a study."""

from operator import attrgetter

from django.core.exceptions import PermissionDenied
from django.db.models import Case, CharField, Exists, OuterRef, Q, Value, When
from django.db.models.functions import Cast
from django.utils.translation import gettext_lazy as _

from accounts.roles import has_role, require_role
from core.models import AuditEvent
from results.models import AlertNotification, Quality, Result, TestRequest
from results.permissions import READ_ROLES, REVIEW_ROLES
from results.selectors import with_request_masking
from specimens.models import CustodyEvent, Discrepancy, Shipment, Specimen
from specimens.selectors import eligible_specimens
from transfers.models import Specification, Transfer

from .masking import can_manage_masking, with_masking
from .models import Participant, Protocol, Study, StudyHistoryReview, StudyMember, StudySite, Visit
from .permissions import MANAGERS, staff_studies
from .selectors import can_view_transfers

KINDS = {
    "study": _("Study"),
    "protocol": _("Protocol"),
    "visit": _("Visit"),
    "specimen": _("Specimen"),
    "discrepancy": _("Discrepancy"),
    "result": _("Result"),
    "review": _("Result review"),
    "request": _("Request decision"),
    "masking": _("Result masking"),
    "transfer": _("Sponsor transfer"),
    "closeout": _("Study closeout"),
}
SHORTCUTS = {
    "corrections": _("Corrections"),
    "returns": _("Returns"),
    "holds": _("Holds"),
    "reopenings": _("Reopenings"),
}

# Use the same ownership path at insertion and when finding older records. The
# study is never inferred from a user's filter or a key in an event payload.
_RECORDS = {
    Study: ("study", "pk"),
    StudySite: ("study", "study_id"),
    StudyMember: ("study", "study_id"),
    Protocol: ("protocol", "study_id"),
    Participant: ("visit", "study_id"),
    Visit: ("visit", "participant__study_id"),
    Shipment: ("specimen", "visit__participant__study_id"),
    Specimen: ("specimen", "visit__participant__study_id"),
    CustodyEvent: ("specimen", "specimen__visit__participant__study_id"),
    Discrepancy: ("discrepancy", "specimen__visit__participant__study_id"),
    Result: ("result", "specimen__visit__participant__study_id"),
    AlertNotification: ("result", "result__specimen__visit__participant__study_id"),
    TestRequest: ("request", "specimen__visit__participant__study_id"),
    Specification: ("transfer", "study_id"),
    Transfer: ("transfer", "specification__study_id"),
}
_MASKING = ("study.test_protected", "study.result_access_granted", "study.result_access_revoked")


def event_study_id(obj):
    """Index covered events at the time of change, including reviews kept separately."""
    if isinstance(obj, StudyHistoryReview):
        return obj.study_id
    if type(obj) in _RECORDS:
        return attrgetter(_RECORDS[type(obj)][1].replace("__", "."))(obj)
    return None


def _keys(records):
    # object_id can also hold non-numeric keys. Cast the source PK, never the audit column.
    return records.order_by().values(key=Cast("pk", CharField()))


def _on(records):
    return Q(object_type=records.model._meta.label_lower, object_id__in=_keys(records))


def _results(actor, study):
    """Check each request by its own test, even for a shared specimen or a past release."""
    specimens = eligible_specimens().filter(visit__participant__study=study)
    results = with_masking(
        actor,
        Result.objects.filter(specimen__in=specimens),
        study_field="specimen__visit__participant__study_id",
        test_field="test_code",
    ).filter(is_masked=False)
    requests = with_request_masking(
        actor, TestRequest.objects.filter(specimen__in=specimens)
    ).filter(is_masked=False)
    allowed = _on(results) | _on(requests)
    if has_role(actor, *REVIEW_ROLES):
        allowed |= _on(AlertNotification.objects.filter(result__in=results))
    return allowed


def events(actor, study):
    """Use within one reading or under the held account and study locks for review."""
    require_role(actor, *MANAGERS)
    if not staff_studies(actor).filter(pk=study.pk).exists():
        raise PermissionDenied
    transfers = can_view_transfers(actor, study.pk)
    ordinary = []
    legacy = Q()
    kinds = [
        When(action__in=_MASKING, then=Value("masking")),
        When(action__in=["study.locked", "study.reopened"], then=Value("closeout")),
        When(action__in=["result.returned", "result.released"], then=Value("review")),
    ]
    for model, (kind, path) in _RECORDS.items():
        label = model._meta.label_lower
        kinds.append(When(object_type=label, then=Value(kind)))
        if kind in ("result", "request") or (kind == "transfer" and not transfers):
            continue
        ordinary.append(label)
        legacy |= _on(model.objects.filter(**{path: study.pk}))

    scope = Q(study=study, object_type__in=ordinary) | (Q(study=None) & legacy)
    if has_role(actor, *READ_ROLES):
        # Even indexed events require a current per-test decision.
        scope |= (Q(study=study) | Q(study=None)) & _results(actor, study)
    rows = AuditEvent.objects.filter(scope)
    if not can_manage_masking(actor, study.pk):
        rows = rows.exclude(action__in=_MASKING)
    return rows.annotate(kind=Case(*kinds)).order_by("-occurred_at", "-id")


def refine(qs, study, kind="", shortcut=""):
    if kind:
        qs = qs.filter(kind=kind)
    if shortcut == "corrections":
        # As in Metrics, the first submission after a repeat request is a repeat,
        # even though it increments the revision. A later correction still counts.
        repeat = Result.objects.filter(
            specimen_id=OuterRef("specimen_id"),
            test_code=OuterRef("test_code"),
            revision=OuterRef("revision") - 1,
            repeat__isnull=False,
        )
        corrections = Result.objects.filter(
            specimen__visit__participant__study=study, revision__gt=1
        ).exclude(Exists(repeat))
        return qs.filter(
            Q(action__endswith="_corrected") | (Q(action="result.submitted") & _on(corrections))
        )
    if shortcut == "returns":
        return qs.filter(action="result.returned")
    if shortcut == "holds":
        return qs.filter(
            Q(action="result.submitted", after__qc=Quality.HOLD)
            | Q(
                object_type="specimens.specimen",
                after__status__in=[
                    Specimen.Status.HELD,
                    Specimen.Status.TIMING,
                    Specimen.Status.KIT,
                ],
            )
        )
    if shortcut == "reopenings":
        return qs.filter(action__in=["study.reopened", "result.request_reopened", "visit.restored"])
    return qs.none() if shortcut else qs
