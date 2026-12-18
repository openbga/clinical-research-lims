"""Read the latest release, independently of any later work awaiting a decision.

The portal, the visit and the staff visibility line use the same selection. A closed
request has no value. Never fall back to an older release if a signature is missing.
"""

from django.db.models import Exists, OuterRef, Q, Subquery
from django.views.decorators.debug import sensitive_variables

from core import release_signing
from core.models import SignOff
from specimens.selectors import eligible_specimens
from studies.permissions import portal_visits
from studies.site_results import effective_recipients, shown_tests

from . import signatures
from .models import Decision, Disposition, Quality, RequestDisposition, Result, TestRequest

PARTICIPANT = "specimen__visit__participant"


def has_site_results(user):
    if not user.is_authenticated or not user.is_active or user.client_id is None:
        return False
    return effective_recipients().filter(user=user, user__client_id=user.client_id).exists()


def _visible(requests, recipients):
    study = OuterRef(f"{PARTICIPANT}__study_id")
    site = OuterRef(f"{PARTICIPANT}__site_id")
    audience = recipients.filter(study_site__study_id=study, study_site__site_id=site)
    visible = shown_tests(study, OuterRef("requirement__test_code"))
    actions = RequestDisposition.objects.filter(request_id=OuterRef("pk")).order_by("-sequence")
    releases = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"),
        test_code=OuterRef("requirement__test_code"),
        qc=Quality.PASS,
        review__decision=Decision.RELEASE,
    ).order_by("-revision")
    rows = (
        requests.filter(Exists(audience), Exists(visible), specimen__in=eligible_specimens())
        .alias(
            last_action=Subquery(actions.values("action")[:1]),
        )
        .annotate(
            release_id=Subquery(releases.values("pk")[:1]),
            released_at=Subquery(releases.values("review__reviewed_at")[:1]),
            release_revision=Subquery(releases.values("revision")[:1]),
        )
    )
    released = Q(release_id__isnull=False)
    if release_signing.rule().enabled:
        released &= Exists(
            SignOff.objects.filter(
                record_type=Result._meta.label_lower,
                record_id=OuterRef("release_id"),
                meaning=SignOff.Meaning.APPROVED,
            )
        )
    return rows.filter(released | Q(last_action=Disposition.CLOSE, release_id=None))


def site_results(user):
    requests = TestRequest.objects.filter(specimen__visit__in=portal_visits(user))
    return _visible(requests, effective_recipients().filter(user_id=user.pk)).select_related(
        "requirement",
        "specimen__visit__participant__study",
        "specimen__visit__participant__site",
        "specimen__visit__plan",
    )


def site_publication(row, revisions):
    """Only for the authorized staff detail. Do not disclose recipient names or counts."""
    publication = (
        _visible(TestRequest.objects.filter(pk=row.pk), effective_recipients())
        .values("release_revision", "release_id")
        .first()
    )
    if publication and publication["release_id"]:
        release = next(r for r in revisions if r.pk == publication["release_id"])
        if hasattr(release, "signature") and not release.signature.matches:
            return None
    return publication


@sensitive_variables()
def hydrate_results(rows):
    """Load only the releases for the authorized page, in the caller's one_reading."""
    by_id = {row.release_id: row for row in rows if row.release_id}
    releases = Result.objects.select_related(
        "review__reported__reference_range", "reference_range"
    ).in_bulk(by_id)
    for row in rows:
        row.release = releases.get(row.release_id)
        row.signature = None
    invalid = set()
    for signature in SignOff.objects.filter(
        record_type=Result._meta.label_lower, record_id__in=by_id
    ):
        row = by_id[signature.record_id]
        if not signatures.matches(row, row.release.review, signature):
            invalid.add(row.pk)
        row.signature = signature
    return [row for row in rows if row.pk not in invalid]
