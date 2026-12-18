"""Instrument checks use a write transaction. History, including downloads, stays read-only."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_role
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.locking import LOCKED, is_locked

from . import instruments
from .forms import ConfirmImportForm, ImportForm, InstrumentFilter, discard_uploads
from .models import InstrumentReason, InstrumentStatus, Quality, TestRequest
from .permissions import ENTRY_ROLES
from .selectors import file_studies, instrument_attempts, instrument_entry_studies


@login_required
@require_safe
@one_reading()
def instrument_list(request):
    actor = reading_account(request)
    studies = file_studies(actor)
    can_check = instrument_entry_studies(actor).exists()
    can_files = can_check or studies.exists()
    return list_response(
        request,
        queryset=instrument_attempts(actor).select_related("study", "actor"),
        columns={
            "run": "run",
            "status": "status",
            "attempt": "attempt",
            "study": "study__code",
            "source": "source",
            "recorded": "recorded_at",
            "actor": "actor__username",
        },
        default_sort="-recorded",
        form_class=partial(InstrumentFilter, studies=studies),
        search_fields=("study__code", "source", "run"),
        filter_fields={"study": "study", "status": "status"},
        template="results/instruments.html",
        title=_("Instrument files"),
        placeholder=_("Study code, source or run"),
        inline=("study", "status"),
        extra={
            "can_check": can_check,
            "empty_title": _("No instrument receipts yet")
            if can_files
            else _("No studies available for instrument files"),
            "empty_body": _("Rejected files and confirmed imports appear here.")
            if can_files
            else _(
                "Ask a study manager to check your study assignment and access to protected "
                "results."
            ),
        },
    )


@login_required
@require_safe
@one_reading()
def template(request):
    require_role(reading_account(request), *ENTRY_ROLES)
    return file_response(
        instruments.HEADER,
        content_type="text/csv; charset=utf-8",
        size=len(instruments.HEADER),
        filename="INS1.csv",
    )


def _require_file_study(actor, study_id):
    if not file_studies(actor).filter(pk=study_id).exists():
        raise PermissionDenied


@one_reading()
def _show_receipt(request, outcome):
    _require_file_study(reading_account(request), outcome.attempt.study_id)
    if not outcome.created:
        messages.info(request, _("This file already has a receipt. Showing the original."))
    elif outcome.attempt.status == InstrumentStatus.REJECTED:
        messages.warning(request, _("Rejection recorded. No results were saved."))
    else:
        messages.success(request, _("Results saved. Passed results need independent review."))
    return redirect("instrument-receipt", pk=outcome.attempt.pk)


@sensitive_variables()
@one_reading()
def _confirmation_error(request, token, error):
    actor = reading_account(request)
    require_role(actor, *ENTRY_ROLES)
    try:
        study_id = instruments.preview_study_id(actor, token)
    except ValidationError as exc:
        error = exc
    else:
        _require_file_study(actor, study_id)
    messages.error(request, _("No results imported. %(error)s") % {"error": error.messages[0]})
    return redirect("instrument-check")


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def check(request):
    posted = request.method == "POST"
    context = {"instrument": True, "page_title": _("Check instrument file")}
    with one_reading():
        try:
            actor = reading_account(request)
            require_role(actor, *ENTRY_ROLES)
            confirming = posted and "preview" in request.POST
            if confirming:
                token = request.POST["preview"] if not request.FILES else None
            else:
                studies = instrument_entry_studies(actor)
                if not posted and not studies.exists():
                    return redirect("instrument-list")
                form = ImportForm(
                    request.POST if posted else None,
                    request.FILES if posted else None,
                    studies=studies,
                    instrument=True,
                )
                context["form"] = form
                if form.is_valid() and len(request.FILES) != 1:
                    form.add_error("file", _("Choose one CSV file at a time."))
        finally:
            if posted:
                discard_uploads(request)
        if not confirming and not form.is_valid():
            return render(request, "results/import.html", context)

    # A row failure saves a receipt. Do not promote a page's read snapshot to a write.
    if confirming:
        try:
            outcome = instruments.confirm_file(actor=actor, token=token)
        except ValidationError as exc:
            return _confirmation_error(request, token, exc)
        return _show_receipt(request, outcome)
    study = form.cleaned_data["study"]
    try:
        outcome = instruments.check_file(
            actor=actor, study_id=study.pk, content=form.cleaned_data["file"]
        )
    except ValidationError as exc:
        form.add_error("file", exc)
        outcome = None
    else:
        if isinstance(outcome, instruments.Receipt):
            return _show_receipt(request, outcome)
    # The check released its locks. A preview and even an attempt conflict are private.
    with one_reading():
        actor = reading_account(request)
        _require_file_study(actor, study.pk)
        form.fields["study"].queryset = instrument_entry_studies(actor)
        if is_locked(study.pk):
            form.add_error("study", LOCKED)
        elif outcome:
            for row in outcome.rows:
                target = row.test_request if row.test_request.grouped else row.specimen
                access.note(request, AccessKind.RECORD, target=target)
            context.update(
                form=ConfirmImportForm(initial={"preview": outcome.token}),
                file=outcome.file,
                study=study,
                rows=outcome.rows,
                holds=sum(row.qc == Quality.HOLD for row in outcome.rows),
            )
        return render(request, "results/import.html", context)


@login_required
@require_safe
@sensitive_variables()
@one_reading()
def receipt(request, pk):
    attempts = instrument_attempts(reading_account(request))
    attempt = get_object_or_404(attempts.select_related("study", "actor"), pk=pk)
    requests = TestRequest.objects.filter(specimen_id=OuterRef("result__specimen_id"))
    code = OuterRef("result__test_code")
    lines = list(
        attempt.lines.annotate(
            test_request_id=Subquery(requests.filter(requirement__test_code=code).values("pk")),
            grouped=Exists(requests.exclude(requirement__test_code=code)),
        )
        .select_related("result__specimen")
        .only(
            "attempt",
            "line",
            "status",
            "reason_code",
            "result__qc",
            "result__test_code",
            "result__specimen__barcode",
        )
    )
    run = attempts.filter(study=attempt.study, source=attempt.source, run=attempt.run)
    previous = run.filter(attempt=attempt.attempt - 1).first()
    following = run.filter(attempt=attempt.attempt + 1).first()
    access.note(request, AccessKind.RECORD, target=attempt)
    access.note(request, AccessKind.HISTORY, target=attempt)
    for line in lines:
        if line.result_id:
            access.note(request, AccessKind.RECORD, target=line.result)
    return render(
        request,
        "results/instrument_receipt.html",
        {
            "page_title": _("Instrument receipt"),
            "list_url": reverse(
                "instrument-list", query=return_list_params(request, InstrumentFilter)
            ),
            "attempt": attempt,
            "locked": is_locked(attempt.study_id),
            "lines": lines,
            "duplicate": any(line.reason_code == InstrumentReason.DUPLICATE for line in lines),
            "previous": previous,
            "following": following,
            "exhausted": instruments.EXHAUSTED
            if attempt.attempt == instruments.LAST_ATTEMPT
            else "",
        },
    )


@login_required
@require_safe
@sensitive_variables()
@one_reading()
def download(request, pk):
    attempt = get_object_or_404(instrument_attempts(reading_account(request)), pk=pk)
    content = instruments.receipt_bytes(attempt, attempt.lines.all())
    access.note(request, AccessKind.FILE, target=attempt)
    return file_response(
        content,
        content_type="text/csv; charset=utf-8",
        size=len(content),
        filename=f"instrument-receipt-{attempt.pk}.csv",
    )
