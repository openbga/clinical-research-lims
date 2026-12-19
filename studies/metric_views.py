"""Study metrics, matching records and the recorded table download."""

import csv
from datetime import date, timedelta
from io import StringIO

from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from accounts.roles import require_role
from attachments.downloads import file_response
from core import access
from core.models import AccessKind
from specimens.models import Discrepancy

from .forms import MetricsPeriod
from .metrics import Metrics
from .models import Visit
from .permissions import MANAGERS
from .views import study_read, study_tabs


def _tables(report, url):
    figures = report.figures()

    def row(site, keys, dimension=None):
        cells = []
        for key in keys:
            count = key in report.counts or key.startswith("open_")
            link = None
            if count:
                link = f"{url}&metric={key}"
                if site is not None:
                    link += f"&site={site}"
            cells.append(
                {
                    "key": key,
                    "label": report.counts[key][0] if key in report.counts else _("Age in days"),
                    "value": figures[key].get(site, 0 if count else None),
                    "url": link,
                }
            )
        return {
            "site": report.sites[site],
            "total": site is None,
            "dimension": dimension,
            "cells": cells,
        }

    def table(key, title, keys, headers=None):
        return {
            "key": key,
            "title": title,
            "headers": headers or [report.counts[k][0] for k in keys],
            "rows": [row(site, keys) for site in report.sites],
        }

    return [
        table("visits", _("Visits"), ["due", "dispatched", "missed", "cancelled"]),
        table("containers", _("Containers"), ["received", "missing", "unexpected", "held"]),
        table("results", _("Results"), ["returned", "qc_hold", "repeated", "corrected"]),
        table(
            "times",
            _("Median hours"),
            ["collection_receipt", "receipt_release", "release_handoff"],
            [_("Collection to receipt"), _("Receipt to release"), _("Release to handoff")],
        ),
        {
            "key": "issues",
            "title": _("Discrepancies"),
            "dimension": _("Kind"),
            "headers": [pgettext("metric column", "Opened"), _("Median days to resolution")],
            "rows": [
                row(site, [f"opened_{kind}", f"days_{kind}"], kind.label)
                for kind in Discrepancy.Kind
                for site in report.sites
            ],
        },
        {
            "key": "ages",
            "title": _("Open discrepancies"),
            "dimension": _("Age in days"),
            "headers": [_("Open discrepancies")],
            "rows": [row(site, ["open"], _("All ages")) for site in report.sites]
            + [
                row(site, [key], (report.today - date.fromisoformat(key[5:])).days)
                for key in figures
                if key.startswith("open_")
                for site in report.sites
                if site in figures[key]
            ],
        },
    ]


def _download(request, study, period, tables, today):
    output = StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(("study", "from", "through", "as_of", "site", "metric", "value"))
    for table in tables:
        for row in table["rows"]:
            for cell in row["cells"]:
                key = cell["key"]
                if key.startswith("open_"):
                    key = f"open_age_{row['dimension']}_days"
                elif table["key"] == "times":
                    key += "_hours"
                writer.writerow(
                    (
                        study.code,
                        period["date_from"],
                        period["date_to"],
                        today,
                        "" if row["total"] else row["site"],
                        key,
                        cell["value"],
                    )
                )
    data = output.getvalue().encode()
    access.note(request, AccessKind.FILE, target=study)
    return file_response(
        data, content_type="text/csv; charset=utf-8", size=len(data), filename="metrics.csv"
    )


def _matches(request, report):
    try:
        key = request.GET["metric"]
        site = int(request.GET["site"]) if "site" in request.GET else None
        name = report.sites[site]
        label, rows = report.matches(key, site)
        if key.startswith("open_"):
            age = (report.today - date.fromisoformat(key[5:])).days
            label = f"{label} · {_('Age in days')} {age}"
    except (ValueError, KeyError) as exc:
        raise Http404 from exc
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    for record in page:
        record["site"] = report.sites[record["location"]]
        if "issue_kind" in record:
            record["issue"] = Discrepancy.Kind(record["issue_kind"]).label
    return {"heading": f"{label} · {name}", "records": page, "visits": rows.model is Visit}


@study_read
def overview(request, studies, pk):
    require_role(request.user, *MANAGERS)
    study = get_object_or_404(studies, pk=pk)
    today = timezone.localdate()
    params = request.GET or {"date_from": today - timedelta(days=29), "date_to": today}
    form = MetricsPeriod(params)
    context = {"study": study, "page_title": _("Metrics"), "form": form}
    period = {}
    if form.is_valid():
        period = form.cleaned_data
        url = reverse("study-metrics", args=[pk], query=period)
        report = Metrics(study, **period, today=today)
        if "metric" in request.GET:
            context.update(_matches(request, report))
        else:
            tables = _tables(report, url)
            if "download" in request.GET:
                return _download(request, study, period, tables, today)
            context.update(
                tables=tables,
                download=f"{url}&download=1",
                toc=[(table["key"], table["title"]) for table in tables],
            )
    context["tabs"] = study_tabs(study, period=period)
    response = render(request, "studies/metrics.html", context)
    access.note(request, AccessKind.RECORD, target=study)
    return response
