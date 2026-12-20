"""Read the latest release, independently of any later work awaiting a decision.

The portal, the visit and the staff visibility line use the same selection. A closed
request has no value. Never fall back to an older release if a signature is missing.
"""

from itertools import batched

from django.core.paginator import Paginator
from django.db.models import Exists, F, OuterRef, Q, Subquery, Value
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_role
from core import release_signing
from core.models import SignOff
from specimens.selectors import eligible_specimens
from studies.permissions import MANAGERS, portal_visits, staff_studies
from studies.site_results import effective_recipients, shown_tests

from . import signatures
from .models import (
    AlertNotification,
    CorrectionAcknowledgement,
    Decision,
    Disposition,
    NotificationChannel,
    Quality,
    RequestDisposition,
    Result,
    TestRequest,
)

PARTICIPANT = "specimen__visit__participant"


def has_site_results(user):
    if not user.is_authenticated or not user.is_active or user.client_id is None:
        return False
    return effective_recipients().filter(user=user, user__client_id=user.client_id).exists()


def _approved(field):
    return Exists(
        SignOff.objects.filter(
            record_type=Result._meta.label_lower,
            record_id=OuterRef(field),
            meaning=SignOff.Meaning.APPROVED,
        )
    )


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
    required = release_signing.rule().enabled
    rows = (
        requests.filter(Exists(audience), Exists(visible), specimen__in=eligible_specimens())
        .alias(
            last_action=Subquery(actions.values("action")[:1]),
        )
        .annotate(
            signature_required=Value(required),
            release_id=Subquery(releases.values("pk")[:1]),
            released_at=Subquery(releases.values("review__reviewed_at")[:1]),
            release_revision=Subquery(releases.values("revision")[:1]),
            previous_id=Subquery(releases.values("pk")[1:2]),
        )
    )
    released = Q(release_id__isnull=False)
    if required:
        released &= _approved("release_id")
    return rows.filter(released | Q(last_action=Disposition.CLOSE, release_id=None))


def _details(rows):
    return rows.select_related(
        "requirement",
        "specimen__visit__participant__study",
        "specimen__visit__participant__site",
        "specimen__visit__plan",
    )


def site_results(user):
    requests = TestRequest.objects.filter(specimen__visit__in=portal_visits(user))
    later = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"), test_code=OuterRef("requirement__test_code")
    ).filter(
        Q(revision__gt=OuterRef("release_revision"))
        | Q(revision=OuterRef("release_revision"), repeat__isnull=False)
    )
    rows = _visible(requests, effective_recipients().filter(user_id=user.pk))
    return _details(rows).annotate(correction_pending=Exists(later))


def _corrections(rows, recipient):
    """One row per pair of successive releases. A newer correction never clears an older one."""
    earlier = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"),
        test_code=OuterRef("requirement__test_code"),
        revision__lt=OuterRef("release_revision"),
        qc=Quality.PASS,
        review__decision=Decision.RELEASE,
    ).order_by("-revision")
    seen = CorrectionAcknowledgement.objects.filter(
        release_id=OuterRef("release_id"), user_id=recipient
    )
    rows = (
        # The detail page always opens on the latest release. Verify that signature
        # even when the recipient is following up on an earlier correction.
        rows.annotate(current_id=F("release_id"))
        .filter(
            specimen__results__test_code=F("requirement__test_code"),
            specimen__results__qc=Quality.PASS,
            specimen__results__review__decision=Decision.RELEASE,
        )
        .annotate(
            release_id=F("specimen__results__pk"),
            release_revision=F("specimen__results__revision"),
            released_at=F("specimen__results__review__reviewed_at"),
        )
        .annotate(previous_id=Subquery(earlier.values("pk")[:1]))
        .filter(previous_id__isnull=False)
        .exclude(Exists(seen))
    )
    for field in ("release_id", "previous_id"):
        rows = rows.filter(Q(signature_required=False) | _approved(field))
    return rows.order_by("-released_at", "-release_id")


def unseen_corrections(user):
    return _corrections(site_results(user), user.pk)


def outstanding_corrections(actor, study_id):
    """Pair each request with the current recipients of its own site only."""
    require_role(actor, *MANAGERS)
    requests = TestRequest.objects.filter(
        specimen__visit__participant__study__in=staff_studies(actor).filter(pk=study_id)
    )
    return corrections_by_recipient(requests)


def corrections_by_recipient(requests):
    """For the authorized study page or the release transaction."""
    links = f"{PARTICIPANT}__study__study_sites"
    decision = f"{links}__siterecipientdecision"
    rows = requests.filter(
        **{
            f"{links}__site_id": F(f"{PARTICIPANT}__site_id"),
            f"{decision}__in": effective_recipients(),
        },
    ).annotate(
        recipient_id=F(f"{decision}__user_id"),
        recipient_name=F(f"{decision}__user__username"),
        site_code=F(f"{links}__code"),
    )
    visible = _visible(rows, effective_recipients())
    return _corrections(_details(visible), OuterRef("recipient_id")).order_by(
        "-released_at", "-release_id", "recipient_id"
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
    rows = list(rows)
    ids = {
        pk
        for row in rows
        for pk in (row.release_id, row.previous_id, getattr(row, "current_id", None))
        if pk
    }
    releases = Result.objects.select_related(
        "review__reported__reference_range", "reference_range"
    ).in_bulk(ids)
    signed = {}
    for signature in SignOff.objects.filter(
        record_type=Result._meta.label_lower, record_id__in=ids
    ):
        signed.setdefault(signature.record_id, []).append(signature)

    def valid(row, release):
        approvals = signed.get(release.pk, [])
        return (not row.signature_required or bool(approvals)) and all(
            signatures.matches(row, release.review, item) for item in approvals
        )

    visible = []
    for row in rows:
        row.release = releases.get(row.release_id)
        if row.release and not valid(row, row.release):
            continue
        current_id = getattr(row, "current_id", row.release_id)
        if current_id != row.release_id and not valid(row, releases[current_id]):
            continue
        row.signature = signed.get(row.release_id, [None])[0]
        row.previous = releases.get(row.previous_id)
        if row.previous and not valid(row, row.previous):
            row.previous = None
        visible.append(row)
    return visible


@sensitive_variables()
def visit_results(user, visit):
    """Only show how and when the site was notified for a verified, reported alert."""
    rows = site_results(user).filter(specimen__visit=visit).order_by("requirement_id")
    visible = hydrate_results(rows)
    alerts = {
        row.release.reported.pk: row
        for row in visible
        if row.release and row.release.reported.is_alert
    }
    # Select the latest record before checking for a notification. A correction
    # can withdraw an earlier notification, even if the result is unchanged.
    latest = (
        AlertNotification.objects.filter(result_id__in=alerts)
        .order_by("result_id", "-version")
        .distinct("result_id")
        .values_list("result_id", "site_id", "channel", "notified_at")
    )
    for result_id, site_id, channel, notified_at in latest:
        if notified_at and site_id == visit.participant.site_id:
            alerts[result_id].notification = {
                "channel": NotificationChannel(channel).label,
                "notified_at": notified_at,
            }
    return visible


def reviewable(rows):
    return [row for row in hydrate_results(rows) if row.previous]


def correction_page(rows, number):
    """Only metadata reaches the queues. Check signed rows before counting or paging.

    A signature mismatch on any page must not shift a later correction onto two
    different pages. Missing mandatory signatures are already excluded in SQL.
    """
    signed = SignOff.objects.filter(
        Q(record_id=OuterRef("release_id"))
        | Q(record_id=OuterRef("previous_id"))
        | Q(record_id=OuterRef("current_id")),
        record_type=Result._meta.label_lower,
    )
    candidates = rows.filter(Exists(signed)).iterator(chunk_size=100)
    invalid = set()
    for batch in batched(candidates, 100, strict=False):
        valid = {row.release_id for row in reviewable(batch)}
        invalid.update(row.release_id for row in batch if row.release_id not in valid)
    return Paginator(rows.exclude(release_id__in=invalid), 10).get_page(number)
