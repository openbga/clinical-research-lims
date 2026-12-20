"""The named recipient and the study's staff open the same issued file."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST, require_safe

from clients.portal import client_required
from core import access
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lists import list_response, return_list_params
from core.models import AccessKind
from results import site_reports
from results.site_results import has_site_results
from studies.views import study_read


@transaction.non_atomic_requests
@client_required
@require_POST
def issue(request, pk, cumulative):
    try:
        report = site_reports.issue(actor=request.user, visit_id=pk, cumulative=cumulative)
    except PermissionDenied:
        raise Http404 from None
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("portal-visit", pk=pk)
    return redirect("portal-report", pk=report.pk)


def _list(request, reports, study=None):
    columns = {
        "report": "pk",
        "participant": "participant__code",
        "study": "participant__study__code",
        "issued": "issued_at",
    }
    if study:
        columns["account"] = "recipient__username"
    response = list_response(
        request,
        queryset=reports.select_related("participant__site", "participant__study", "recipient"),
        columns=columns,
        default_sort="-issued",
        form_class=SearchFilter,
        search_fields=("participant__study__code", "participant__site__name"),
        filter_fields={},
        template="portalresearch/report_list.html",
        title=_("Reports"),
        placeholder=_("Study code or site"),
        extra={"study": study, "layout": "base.html" if study else "layouts/portal.html"},
    )
    if response.status_code == 200:
        access.note(request, AccessKind.RECORD, target=study or request.user.portal_access)
    return response


@sensitive_variables()
def _open(request, reports, pk, download, study=None):
    report = get_object_or_404(reports.defer(None), pk=pk)
    try:
        content = site_reports.verified_content(report)
    except PermissionDenied:
        raise Http404 from None
    if download:
        access.note(request, AccessKind.FILE, target=report)
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="report-{report.pk}.csv"'
        return response
    access.note(request, AccessKind.RECORD, target=report)
    args = [study.pk] if study else []
    return render(
        request,
        "portalresearch/report.html",
        {
            "layout": "base.html" if study else "layouts/portal.html",
            "page_title": _("Report %(number)s") % {"number": report.pk},
            "report": report,
            "rows": site_reports.printable_rows(content),
            "list_url": reverse(
                "study-reports" if study else "portal-reports",
                args=args,
                query=return_list_params(request, SearchFilter),
            ),
            "download_url": reverse(
                "study-report-download" if study else "portal-report-download", args=[*args, pk]
            ),
        },
    )


@transaction.non_atomic_requests
@client_required
@require_safe
def portal(request, pk=None, download=False):
    with one_reading():
        user = reading_account(request)
        if not has_site_results(user):
            raise Http404
        reports = site_reports.portal_reports(user, pk=pk)
        if pk is None:
            return _list(request, reports)
        return _open(request, reports, pk, download)


@study_read
def staff(request, studies, study_id, pk=None, download=False):
    study = get_object_or_404(studies, pk=study_id)
    reports = site_reports.staff_reports(request.user, study_id)
    if pk is None:
        return _list(request, reports, study)
    return _open(request, reports, pk, download, study)
