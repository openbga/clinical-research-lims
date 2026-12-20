"""Issue a site recipient's visible releases together and keep the original file intact."""

import csv
import hashlib
import io
from itertools import batched

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core import release_signing
from core.audit import record_event
from core.models import Lab
from studies.locking import begin_change
from studies.masking import with_masking
from studies.models import Study
from studies.permissions import portal_visits, staff_studies
from studies.services import active_site
from studies.validators import validate_export_text

from .models import Decision, Quality, Result, SiteReport, SiteReportLine
from .ranges import limits
from .site_results import hydrate_results, site_results


def _cell(text):
    """Quote spreadsheet expressions in directory labels, preserving literal apostrophes."""
    try:
        validate_export_text(text)
    except ValidationError:
        return "'" + text
    return "'" + text if text.startswith("'") else text


def _timestamp(instant):
    return timezone.localtime(instant).isoformat(timespec="seconds")


@sensitive_variables()
def _file(rows, issued_at, cumulative):
    participant = rows[0].specimen.visit.participant
    laboratory = Lab.objects.filter(pk=1).values_list("name", flat=True).first()
    if not laboratory:
        raise ValidationError(_("The laboratory must set its name before issuing reports."))
    header = {
        "laboratory": laboratory,
        "issued": _timestamp(issued_at),
        "scope": "cumulative" if cumulative else "visit",
        "study": participant.study.code,
        "site": participant.site.name,
        "participant": participant.code,
    }
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    for index, row in enumerate(rows):
        value = row.release.reported
        signature = row.signature
        line = {
            **header,
            "visit": row.specimen.visit.label,
            "barcode": row.specimen.display_identifier,
            "test": row.requirement.test_code,
            "value": value.value,
            "unit": value.unit,
            "range": limits(value.reference_range) if value.reference_range_id else "",
            "indicator": value.get_range_indicator_display() if value.range_indicator else "",
            "alert": _("Alert value") if value.is_alert else "",
            "revision": str(row.release.revision),
            "released": _timestamp(row.released_at),
            "approval": _("Approved") if signature else "",
            "signer": signature.signer_name if signature else "",
            "signed": _timestamp(signature.signed_at) if signature else "",
        }
        if not index:
            writer.writerow(line)
        writer.writerow(
            text if key == "value" and value.number is not None else _cell(text)
            for key, text in line.items()
        )
    return output.getvalue().encode("utf-8")


@sensitive_variables()
@transaction.atomic
def issue(*, actor, visit_id, cumulative):
    actor = hold_actor(actor)
    if not actor or not actor.is_active or not actor.client_id:
        raise PermissionDenied
    target = (
        portal_visits(actor)
        .filter(pk=visit_id)
        .values_list("participant_id", "participant__study_id", "participant__site_id")
        .first()
    )
    if not target:
        raise PermissionDenied
    participant_id, study_id, site_id = target
    Study.objects.select_for_update().get(pk=study_id)
    try:
        active_site(site_id)
    except ValidationError:
        raise PermissionDenied from None
    release_signing.locked_rule()
    requests = site_results(actor).filter(
        specimen__visit__participant_id=participant_id,
        specimen__visit__participant__study_id=study_id,
        specimen__visit__participant__site_id=site_id,
        release_id__isnull=False,
    )
    if not cumulative:
        requests = requests.filter(specimen__visit_id=visit_id)
    rows = hydrate_results(
        requests.order_by("specimen__visit__scheduled_on", "specimen__visit_id", "pk")
    )
    if not any(row.specimen.visit_id == visit_id for row in rows):
        raise PermissionDenied
    begin_change(study_id)
    issued_at = timezone.now()
    content = _file(rows, issued_at, cumulative)
    report = SiteReport.objects.create(
        participant_id=participant_id,
        visit_id=None if cumulative else visit_id,
        recipient=actor,
        issued_at=issued_at,
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
    )
    SiteReportLine.objects.bulk_create(
        [SiteReportLine(report=report, request=row, release=row.release) for row in rows]
    )
    record_event(
        actor=actor,
        action="result.site_report_issued",
        obj=report,
        after={"sha256": report.sha256, "releases": [row.release_id for row in rows]},
    )
    return report


def _reports():
    """A later release of any included request supersedes the whole report, even if unchanged."""
    later = Result.objects.filter(
        specimen_id=OuterRef("release__specimen_id"),
        test_code=OuterRef("release__test_code"),
        revision__gt=OuterRef("release__revision"),
        qc=Quality.PASS,
        review__decision=Decision.RELEASE,
    )
    changed = SiteReportLine.objects.filter(Exists(later), report_id=OuterRef("pk"))
    return SiteReport.objects.annotate(superseded=Exists(changed)).defer("content")


@sensitive_variables()
def portal_reports(user, *, pk=None, correction=None):
    """Use the same scope and signature checks for links, lists and both file views."""
    requests = site_results(user).filter(release_id__isnull=False)
    visible = requests.filter(pk=OuterRef("request_id"))
    unavailable = SiteReportLine.objects.filter(~Exists(visible), report_id=OuterRef("pk"))
    reports = _reports().filter(~Exists(unavailable), recipient=user)
    if pk is not None:
        reports = reports.filter(pk=pk)
    if correction is not None:
        reports = reports.filter(
            lines__request=correction, lines__release__revision__lt=correction.release_revision
        )

    # Verify each distinct historical release together with today's release only once,
    # even when it appears in many copies. Reject the whole file if any row fails.
    releases = (
        requests.filter(sitereportline__report__in=reports)
        .annotate(current_id=F("release_id"), release_id=F("sitereportline__release_id"))
        .order_by("sitereportline__release_id")
        .distinct("sitereportline__release_id")
    )
    invalid = set()
    for batch in batched(releases.iterator(chunk_size=100), 100, strict=False):
        verified = {row.release_id for row in hydrate_results(batch)}
        invalid.update(row.release_id for row in batch if row.release_id not in verified)
    return reports.exclude(lines__release_id__in=invalid)


def staff_reports(user, study_id):
    restricted = with_masking(
        user,
        SiteReportLine.objects.filter(report_id=OuterRef("pk")),
        study_field="report__participant__study_id",
        test_field="release__test_code",
    ).filter(is_masked=True)
    return _reports().filter(
        ~Exists(restricted), participant__study__in=staff_studies(user).filter(pk=study_id)
    )


@sensitive_variables()
def verified_content(report):
    """Only read an authorized report inside the same database snapshot."""
    content = bytes(report.content)
    if hashlib.sha256(content).hexdigest() != report.sha256:
        raise PermissionDenied
    return content


@sensitive_variables()
def printable_rows(content):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8"), newline=""))
    return [{key: value.removeprefix("'") for key, value in line.items()} for line in reader]
