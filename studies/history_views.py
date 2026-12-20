"""One authorized reading for the study history tab or its complete CSV."""

import csv
import hashlib
import unicodedata
from datetime import timedelta
from io import StringIO
from itertools import batched

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts.roles import require_role
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind

from . import history, history_events
from .history_details import describe
from .history_forms import HistoryFilters, HistoryReviewForm
from .locking import with_lock_state
from .permissions import MANAGERS, staff_studies
from .templatetags.study_history import study_event_label
from .views import study_tabs


def _cell(value):
    text = str(value)
    if unicodedata.normalize("NFKC", text).lstrip().startswith(
        ("=", "+", "-", "@")
    ) or text.startswith(("\t", "\n", "\r")):
        return "'" + text
    return text


def _download(request, study, changes):
    output = StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(
        (
            "study",
            "recorded",
            "account_id",
            "username",
            "kind",
            "action",
            "record",
            "id",
            "test",
            "before",
            "after",
            "reason",
        )
    )
    for batch in batched(changes.iterator(), 500, strict=False):
        for event in describe(batch, study):
            writer.writerow(
                map(
                    _cell,
                    (
                        study.code,
                        timezone.localtime(event.occurred_at).isoformat(),
                        event.actor_id,
                        event.actor.username,
                        event.kind,
                        event.action,
                        event.object_type,
                        event.object_id,
                        getattr(event, "code", ""),
                        event.old,
                        event.new,
                        event.reason,
                    ),
                )
            )
    data = output.getvalue().encode()
    access.note(request, AccessKind.FILE, target=study)
    return file_response(
        data, content_type="text/csv; charset=utf-8", size=len(data), filename="changes.csv"
    )


def _scope(request, pk):
    actor = reading_account(request)
    require_role(actor, *MANAGERS)
    study = get_object_or_404(with_lock_state(staff_studies(actor)), pk=pk)
    today = timezone.localdate()
    params = (
        request.GET
        if "date_from" in request.GET or "date_to" in request.GET
        else {
            **request.GET.dict(),
            "date_from": today - timedelta(days=29),
            "date_to": today,
        }
    )
    visible = history_events.events(actor, study)
    actions = visible.order_by("action").values_list("action", flat=True).distinct()
    return study, visible, HistoryFilters(params, actions=actions)


def _url(study, selection, **extra):
    return reverse(
        "study-history",
        args=[study.pk],
        query={
            "date_from": selection.date_from,
            "date_to": selection.date_to,
            **selection.filters,
            **extra,
        },
    )


def _summary(filters):
    labels = {"kind": history_events.KINDS, "shortcut": history_events.SHORTCUTS}
    parts = []
    for key, field in HistoryFilters.base_fields.items():
        value = filters.get(key)
        if not value:
            continue
        if key in labels:
            value = labels[key][value]
        elif key == "action":
            value = study_event_label(value)
        parts.append(f"{field.label} · {value}")
    return " · ".join(parts)


@transaction.non_atomic_requests
@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def overview(request, pk):
    review = None
    if request.method == "POST":
        study, visible, filters = _scope(request, pk)
        review = HistoryReviewForm(request.POST)
        if filters.is_valid() and review.is_valid():
            selection = history.Selection(**filters.cleaned_data)
            try:
                history.record_review(
                    actor=request.user, study_id=pk, selection=selection, **review.cleaned_data
                )
            except ValidationError as error:
                review.add_error(None, error)
            else:
                messages.success(request, _("Review recorded."))
                return redirect(_url(study, selection))

    with one_reading():
        study, visible, filters = _scope(request, pk)
        actor = request.user
        context = {
            "study": study,
            "tabs": study_tabs(study, history=True),
            "page_title": _("Change history"),
            "filters": filters,
            "zone": timezone.get_current_timezone_name(),
        }
        if filters.is_valid():
            selection = history.Selection(**filters.cleaned_data)
            changes = selection.changes(visible, study).select_related("actor")
            if "download" in request.GET and request.method != "POST":
                return _download(request, study, changes)
            page = Paginator(changes, 25).get_page(request.GET.get("page"))
            page.object_list = list(describe(list(page), study))
            context.update(
                changes=page,
                download=_url(study, selection, download=1),
                review_url=_url(study, selection),
                summary=_summary(selection.filters),
            )
            if page and not study.locked:
                _count, token = selection.confirmation(actor, study, changes)
                # Preserve the original set across pagination without putting the
                # signed POST confirmation in a URL. Applying filters starts over.
                snapshot = hashlib.sha256(token.encode()).hexdigest()
                request.GET = request.GET.copy()
                original = request.GET.setdefault("snapshot", snapshot)
                if not constant_time_compare(snapshot, original):
                    context["stale"] = True
                elif review is None:
                    review = HistoryReviewForm(initial={"token": token})
                elif not constant_time_compare(token, request.POST.get("token", "")):
                    context["stale"] = True
        if review is not None and (
            context.get("stale") or study.locked or not context.get("changes")
        ):
            context["unsaved"] = review
            review = None
        reviews = Paginator(study.history_reviews.select_related("actor"), 10).get_page(
            request.GET.get("reviews")
        )
        for entry in reviews:
            entry.summary = _summary(entry.filters)
        context.update(reviews=reviews, review=review)
        response = render(request, "studies/history.html", context)
        access.note(request, AccessKind.HISTORY, target=study)
        return response
