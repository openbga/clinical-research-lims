"""Results for assigned laboratory staff. Only the record and action pages display values."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import effective_roles, require_role
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.permissions import staff_studies

from . import csv_entry
from .forms import (
    ConfirmImportForm,
    EntryForm,
    ImportForm,
    ReviewForm,
    WorklistFilter,
    discard_uploads,
)
from .models import Decision, Quality
from .permissions import ENTRY_ROLES, REVIEW_ROLES
from .selectors import State, entry_studies, file_studies, result_worklist
from .services import confirm_import, preview_import, review_result, submit_result

COLUMNS = {
    "specimen": "barcode",
    "study": "visit__participant__study__code",
    "test": "requirement__test_code",
    "received": "received_at",
    "state": "result_state",
}


@login_required
@require_safe
@one_reading()
def result_list(request):
    actor = reading_account(request)
    can_enter = bool(effective_roles(actor).intersection(ENTRY_ROLES))
    return list_response(
        request,
        queryset=result_worklist(actor),
        columns=COLUMNS,
        default_sort="received",
        form_class=partial(WorklistFilter, studies=staff_studies(actor)),
        search_fields=("barcode", "visit__participant__study__code", "requirement__test_code"),
        filter_fields={"state": "result_state", "study": "visit__participant__study"},
        template="results/worklist.html",
        title=_("Results"),
        placeholder=_("Barcode, study code or test code"),
        inline=("state", "study"),
        extra={
            "can_enter": can_enter and entry_studies(actor).exists(),
            "can_files": can_enter and file_studies(actor).exists(),
        },
    )


@sensitive_variables()
def _record(request, pk):
    actor = reading_account(request)
    specimen = get_object_or_404(
        result_worklist(actor).select_related("visit__plan__protocol"), pk=pk
    )
    context = {
        "specimen": specimen,
        "locked": is_locked(specimen.visit.participant.study_id),
        "list_url": reverse("result-list", query=return_list_params(request, WorklistFilter)),
        "detail_url": reverse("result-detail", args=[pk]),
    }
    if specimen.is_masked:
        return context
    revisions = list(
        specimen.results.select_related("entered_by", "review__reviewer").order_by("revision")
    )
    latest = revisions[-1] if revisions else None
    roles = effective_roles(actor)
    entry_label = {
        State.NEW: _("Record result"),
        State.RELEASED: _("Amend result"),
        State.RETURNED: _("Correct result"),
        State.HOLD: _("Update held result"),
    }.get(specimen.result_state)
    return {
        **context,
        "latest": latest,
        "revisions": revisions,
        "prior_release": next((r for r in reversed(revisions[:-1]) if r.released_at), None),
        "can_enter": bool(roles.intersection(ENTRY_ROLES)),
        "can_review": bool(roles.intersection(REVIEW_ROLES)),
        "is_entrant": any(r.entered_by_id == actor.pk for r in revisions),
        "entry_label": entry_label,
    }


@login_required
@require_safe
@sensitive_variables()
@one_reading()
def result_detail(request, pk):
    context = _record(request, pk)
    specimen = context["specimen"]
    context["page_title"] = _("Result for %(barcode)s") % {"barcode": specimen.barcode}
    access.note(request, AccessKind.RECORD, target=context.get("latest") or specimen)
    if context.get("latest"):
        access.note(request, AccessKind.HISTORY, target=specimen)
    return render(request, "results/detail.html", context)


@sensitive_variables()
def _action_record(request, pk, review):
    context = _record(request, pk)
    if context["specimen"].is_masked:
        raise PermissionDenied
    if review:
        if not context["can_review"] or context["is_entrant"]:
            raise PermissionDenied
    elif not context["can_enter"]:
        raise PermissionDenied
    return context


@sensitive_variables()
def _show_action(request, context, form, review, *, locked=False):
    latest = context["latest"]
    if locked or context["locked"]:
        return locked_form(
            request, form, context["detail_url"], target=latest or context["specimen"]
        )
    if latest:
        access.note(request, AccessKind.RECORD, target=latest)
        if review and context["prior_release"]:
            access.note(request, AccessKind.RECORD, target=context["prior_release"])
    if review:
        title, submit_label = _("Review result"), _("Record decision")
    else:
        title = context["entry_label"] or _("Record result")
        submit_label = _("Save revision") if latest else _("Save result")
    return render(
        request,
        "results/action.html",
        {
            **context,
            "page_title": title,
            "submit_label": submit_label,
            "form": form,
            "review": review,
        },
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def result_action(request, pk, *, review=False):
    """Draw from one snapshot, then repeat authorization and state checks at the write."""
    posted = request.method == "POST"
    data = request.POST if posted else None
    with one_reading():
        context = _action_record(request, pk, review)
        specimen, latest = context["specimen"], context["latest"]
        if review:
            available = specimen.result_state == State.REVIEW
            form = ReviewForm(data, initial={"expected_revision": latest.revision if latest else 0})
        else:
            available = bool(context["entry_label"])
            form = EntryForm(data, specimen=specimen, latest=latest)
        if context["locked"]:
            return _show_action(request, context, form, review)
        if not available:
            messages.warning(request, _("Check the current status before continuing."))
            return redirect(context["detail_url"])
        if not posted:
            return _show_action(request, context, form, review)
    locked = False
    if form.is_valid():
        try:
            if review:
                decision = review_result(actor=request.user, specimen_id=pk, **form.cleaned_data)
                message = (
                    _("Result released.")
                    if decision.decision == Decision.RELEASE
                    else _("Result returned for correction.")
                )
            else:
                entry = submit_result(actor=request.user, specimen_id=pk, **form.cleaned_data)
                message = (
                    _("Result on QC hold.")
                    if entry.qc == Quality.HOLD
                    else _("Result saved for independent review.")
                )
        except StudyLocked:
            locked = True
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, message)
            return redirect(context["detail_url"])
    # A failed save or validation may have outlived the permission to see even unsaved text.
    with one_reading():
        context = _action_record(request, pk, review)
        return _show_action(request, context, form, review, locked=locked)


@login_required
@require_safe
@one_reading()
def result_template(request):
    require_role(reading_account(request), *ENTRY_ROLES)
    return file_response(
        csv_entry.HEADER,
        content_type="text/csv; charset=utf-8",
        size=len(csv_entry.HEADER),
        filename="result-template.csv",
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def result_import(request):
    """Preview without retaining an upload. Confirmation opens a fresh write transaction."""
    posted = request.method == "POST"
    with one_reading():
        try:
            actor = reading_account(request)
            require_role(actor, *ENTRY_ROLES)
            confirming = posted and "preview" in request.POST
            if not confirming:
                form = ImportForm(
                    request.POST if posted else None,
                    request.FILES if posted else None,
                    studies=entry_studies(actor),
                )
                valid = form.is_valid()
        finally:
            if posted:
                discard_uploads(request)
        if not confirming:
            context = {"page_title": _("Import results"), "form": form}
            if valid:
                study = form.cleaned_data["study"]
                try:
                    rows, token = preview_import(
                        actor=actor,
                        study_id=study.pk,
                        content=form.cleaned_data["file"],
                        as_results=True,
                    )
                except ValidationError as exc:
                    form.add_error("file", exc)
                else:
                    for row in rows:
                        access.note(request, AccessKind.RECORD, target=row.specimen)
                    context.update(
                        form=ConfirmImportForm(initial={"preview": token}),
                        study=study,
                        rows=rows,
                        holds=sum(row.qc == Quality.HOLD for row in rows),
                    )
            return render(request, "results/import.html", context)
    try:
        count = confirm_import(actor=actor, token=request.POST["preview"])
    except ValidationError as exc:
        messages.error(request, _("No results imported. %(error)s") % {"error": exc.messages[0]})
        return redirect("result-import")
    messages.success(
        request,
        ngettext(
            "Imported %(count)s result. Each passed result needs independent review.",
            "Imported %(count)s results. Each passed result needs independent review.",
            count,
        )
        % {"count": count},
    )
    return redirect("result-list")
