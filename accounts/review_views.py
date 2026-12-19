"""Administrator overview, review form and CSVs of current and recorded access."""

import csv
import unicodedata
from datetime import date, datetime, timedelta
from io import StringIO

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.forms import StyledForm
from core.models import AccessKind

from .access_reviews import directory, record_review
from .grant_ends import database_today
from .models import AccessReview, User
from .roles import CAPABILITIES, ROLE_LABELS, require_role


class Filters(StyledForm, forms.Form):
    idle = forms.IntegerField(
        label=gettext_lazy("Days since last sign-in (at least)"),
        required=False,
        min_value=1,
        max_value=36500,
    )
    ending = forms.IntegerField(
        label=gettext_lazy("Grants ending within days"),
        required=False,
        min_value=0,
        max_value=36500,
    )

    def matches(self, row, today):
        idle, ending = self.cleaned_data["idle"], self.cleaned_data["ending"]
        if idle and row["last_login"]:
            last = timezone.localdate(datetime.fromisoformat(row["last_login"]))
            if (today - last).days < idle:
                return False
        if ending is None:
            return True
        return any(
            grant.get("last_day")
            and not grant["ended"]
            and date.fromisoformat(grant["last_day"]) <= today + timedelta(days=ending)
            for grant in [*row["capabilities"], row["portal"]]
        )


DATE = forms.DateInput(attrs={"type": "date", "autocomplete": "off"}, format="%Y-%m-%d")


class ReviewForm(StyledForm, forms.Form):
    expected = forms.CharField(widget=forms.HiddenInput)
    period_start = forms.DateField(label=gettext_lazy("Period start"), widget=DATE)
    period_end = forms.DateField(label=gettext_lazy("Period end"), widget=DATE)
    changes = forms.CharField(
        label=gettext_lazy("Changed accounts"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=gettext_lazy(
            "One per line. Enter the username, a space and the change reference. "
            "Leave blank if all access was kept."
        ),
    )
    note = forms.CharField(
        label=gettext_lazy("Review note"),
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=gettext_lazy("Keep study details and personal information out of this review."),
    )
    confirmed = forms.BooleanField(
        label=gettext_lazy("I reviewed every account and kept access for all others."),
        widget=forms.CheckboxInput(attrs={"autocomplete": "off"}),
    )


def _cell(value):
    # Names and references need not conform to the sponsor file entry rules.
    if isinstance(value, str):
        cleaned = unicodedata.normalize("NFKC", value).lstrip()
        if cleaned.startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            return "'" + value
    return value


def _grant(label, grant):
    if grant.get("last_day"):
        return f"{label} ({'ended' if grant['ended'] else 'last day'} {grant['last_day']})"
    return label


def _csv(request, rows, review=None):
    stream = StringIO()
    writer = csv.writer(stream)
    header = [
        "username",
        "active",
        "last_sign_in",
        "roles",
        "capabilities",
        "active_studies",
        "ended_studies",
        "organization",
        "organization_id",
        "organization_active",
        "all_sites",
        "sites",
        "grant_last_day",
        "grant_ended",
    ]
    if review:
        header.extend(
            [
                "outcome",
                "reference",
                "reviewer",
                "recorded_at",
                "period_start",
                "period_end",
                "note",
            ]
        )
    writer.writerow(header)
    for row in rows:
        portal = row["portal"]
        values = [
            row["username"],
            row["active"],
            row["last_login"],
            "; ".join(row["roles"]),
            "; ".join(
                _grant(grant["code"] + " / " + grant.get("group", "direct"), grant)
                for grant in row["capabilities"]
            ),
            "; ".join(item["code"] for item in row["studies"] if item["active"]),
            "; ".join(item["code"] for item in row["studies"] if not item["active"]),
            row["organization"],
            row["organization_id"],
            row["organization_active"],
            portal.get("all"),
            "; ".join(
                f"{site['label']} #{site['id']}" + ("" if site["active"] else " (inactive)")
                for site in portal.get("sites", [])
            ),
            portal.get("last_day"),
            portal.get("ended"),
        ]
        if review:
            values.extend(
                [
                    row["outcome"],
                    row["reference"],
                    review.reviewer_username,
                    review.recorded_at.isoformat(),
                    review.period_start,
                    review.period_end,
                    review.note,
                ]
            )
        writer.writerow(map(_cell, values))
    data = stream.getvalue().encode()
    if review:
        access.note(request, AccessKind.FILE, target=review)
    else:
        for row in rows:
            access.note(request, AccessKind.FILE, target=User(pk=row["id"]))
    return file_response(
        data,
        content_type="text/csv; charset=utf-8",
        size=len(data),
        filename=f"access-review-{review.pk}.csv" if review else "account-access.csv",
    )


def _display(row, previous):
    row["previous"] = previous.get(row["id"])
    row["login"] = datetime.fromisoformat(row["last_login"]) if row["last_login"] else None
    row["roles"] = [_(ROLE_LABELS[role]) for role in row["roles"]]
    for grant in row["capabilities"]:
        grant["label"] = _(CAPABILITIES[grant["code"]])
        if grant.get("group") in ROLE_LABELS:
            grant["group"] = _(ROLE_LABELS[grant["group"]])
    return row


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def access_review(request):
    posting = request.method == "POST"
    form = ReviewForm(request.POST) if posting else None
    if posting:
        require_role(request.user, "admin")
        if form.is_valid():
            try:
                data = form.cleaned_data.copy()
                data.pop("confirmed")
                record_review(actor=request.user, **data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Access review recorded."))
                return redirect("access-review")

    with one_reading():
        reader = reading_account(request)
        require_role(reader, "admin")
        download = request.GET.get("download") if not posting else None
        if download is not None and download != "current":
            if not download.isascii() or not download.isdecimal() or len(download) > 18:
                raise Http404
            review = get_object_or_404(AccessReview, pk=int(download))
            return _csv(request, review.accounts, review)
        rows, previous, token = directory(reader)
        today = database_today()
        filters = Filters({} if posting else request.GET)
        valid = filters.is_valid()
        filtered = valid and any(v is not None for v in filters.cleaned_data.values())
        rows = [row for row in rows if valid and filters.matches(row, today)]
        if download and rows:
            return _csv(request, rows)
        if valid and not filtered and not posting:
            form = ReviewForm(initial={"expected": token, "period_end": today})
        findings = {row["id"]: row for row in previous.accounts} if previous else {}
        history = list(AccessReview.objects.defer("accounts").order_by("-pk"))
        if previous:
            access.note(request, AccessKind.RECORD, target=previous)
        context = {
            "page_title": _("Access review"),
            "filters": filters,
            "filtered": filtered,
            "form": form,
            "rows": [_display(row, findings) for row in rows],
            "history": history,
            "toc": [
                ("filters", _("Find accounts")),
                ("accounts", _("Account access")),
                ("record", _("Record review")),
                ("reviews", _("Recorded reviews")),
            ]
            if form
            else [],
            "download": reverse(
                "access-review",
                query={
                    "download": "current",
                    **{k: v for k, v in filters.cleaned_data.items() if v is not None},
                },
            )
            if rows
            else None,
        }
    return render(request, "accounts/access_review.html", context)
