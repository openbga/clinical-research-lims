"""Follow up each alert separately, including superseded result revisions."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Case, OuterRef, Subquery, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.locked_forms import locked_form
from studies.locking import StudyLocked
from studies.permissions import staff_studies

from .alert_forms import AlertFilter, NotificationForm
from .alerts import alerts_for, record_notification
from .models import AlertNotification
from .ranges import limits

COLUMNS = {
    "specimen": "specimen__barcode",
    "status": "notification_status",
    "test": "test_code",
    "study": "specimen__visit__participant__study__code",
    "site": "specimen__visit__participant__site__name",
    "entered": "entered_at",
}


def _with_status(actor):
    latest = AlertNotification.objects.filter(result_id=OuterRef("pk")).order_by("-version")
    return (
        alerts_for(actor)
        .alias(notification_time=Subquery(latest.values("notified_at")[:1]))
        .annotate(
            notification_status=Case(
                When(notified=False, then=Value("")),
                When(notification_time__isnull=True, then=Value("no")),
                default=Value("yes"),
            )
        )
    )


def _status_filter(rows, data):
    if data["status"] == "any":
        return rows
    return rows.filter(notification_status=data["status"])


@login_required
@require_safe
@one_reading()
def alert_list(request):
    actor = reading_account(request)

    def note_alerts(rows):
        for row in rows:
            access.note(request, AccessKind.RECORD, target=row)
        return rows

    return list_response(
        request,
        queryset=_with_status(actor),
        columns=COLUMNS,
        default_sort="entered",
        form_class=partial(AlertFilter, studies=staff_studies(actor)),
        search_fields=(COLUMNS["specimen"], COLUMNS["study"], COLUMNS["test"]),
        filter_fields={"study": "specimen__visit__participant__study"},
        refine=_status_filter,
        prepare_page=note_alerts,
        template="results/alerts.html",
        title=_("Alert values to notify"),
        placeholder=_("Barcode, study code or test code"),
        inline=("status", "study"),
    )


@sensitive_variables()
def _context(request, pk):
    result = get_object_or_404(_with_status(reading_account(request)), pk=pk)
    return {
        "result": result,
        "participant": result.specimen.visit.participant,
        "identifier": f"{result.specimen.barcode} · {result.test_code}",
        "list_url": reverse("alert-list", query=return_list_params(request, AlertFilter)),
        "action": _("Correct notification") if result.notified else _("Record notification"),
    }


@login_required
@require_safe
@sensitive_variables()
@one_reading()
def alert_detail(request, pk):
    context = _context(request, pk)
    result = context["result"]
    history = list(result.alert_notifications.select_related("actor").order_by("version"))
    access.note(request, AccessKind.RECORD, target=result)
    if history:
        access.note(request, AccessKind.HISTORY, target=result)
    return render(
        request,
        "results/alert_detail.html",
        {
            **context,
            "page_title": context["identifier"],
            "limits": limits(result.alert_limit),
            "history": history,
            "current": history[-1] if history else None,
        },
    )


@sensitive_variables()
def _show_form(request, context, form, *, stale=False):
    result = context["result"]
    access.note(request, AccessKind.RECORD, target=result)
    if result.notified:
        access.note(request, AccessKind.HISTORY, target=result)
    return render(
        request,
        "results/alert_record.html",
        {
            **context,
            "page_title": context["action"],
            "form": form,
            "stale": stale,
        },
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def alert_record(request, pk):
    detail_url = reverse("alert-detail", args=[pk])
    with one_reading():
        context = _context(request, pk)
        result = context["result"]
        current = result.alert_notifications.select_related("contact").first()
        form = NotificationForm(
            request.POST if request.method == "POST" else None,
            result=result,
            current=current,
        )
        if not form.is_bound:
            if result.locked:
                return locked_form(request, form, detail_url, target=result)
            return _show_form(request, context, form)

    locked = result.locked
    if not locked and form.is_valid():
        data = form.cleaned_data.copy()
        contact = data.pop("contact")
        try:
            record_notification(
                actor=request.user,
                result_id=pk,
                contact_id=contact.pk if contact else None,
                contact_revision=contact.revision if contact else None,
                **data,
            )
        except StudyLocked:
            locked = True
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Notification saved."))
            return redirect(detail_url)

    # A grant withdrawal or study lock during validation applies to unsaved text, too.
    with one_reading():
        context = _context(request, pk)
        result = context["result"]
        if locked or result.locked:
            return locked_form(request, form, detail_url, target=result)
        version = result.alert_notifications.values_list("version", flat=True).first() or 0
        stale = form.cleaned_data.get("expected_version") != version
        if stale and not form.non_field_errors():
            form.add_error(None, _("The notification changed. Review the latest record."))
        return _show_form(request, context, form, stale=stale)
