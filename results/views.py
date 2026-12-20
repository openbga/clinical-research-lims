"""Results for assigned laboratory staff. Only the record and action pages display values."""

from collections import defaultdict
from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import effective_roles, require_role
from attachments.downloads import file_response
from core import access, release_signing
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.permissions import staff_studies

from . import csv_entry, ranges, signatures
from .forms import (
    ConfirmImportForm,
    DispositionForm,
    EntryForm,
    ImportForm,
    RepeatForm,
    ReviewForm,
    WorklistFilter,
    discard_uploads,
)
from .models import Decision, Disposition, Quality, TestRequest
from .permissions import ENTRY_ROLES, REVIEW_ROLES
from .selectors import State, entry_studies, file_studies, reportable_observations, result_worklist
from .services import (
    STALE,
    confirm_import,
    confirmation_token,
    decide_request,
    preview_import,
    request_repeat,
    review_result,
    submit_result,
)
from .site_results import site_publication

COLUMNS = {
    "specimen": "specimen__barcode",
    "study": "specimen__visit__participant__study__code",
    "test": "requirement__test_code",
    "received": "specimen__received_at",
    "state": "result_state",
}


def _requests(actor):
    # A sibling still makes the specimen ambiguous when masked or filtered out.
    siblings = TestRequest.objects.filter(specimen_id=OuterRef("specimen_id")).exclude(
        pk=OuterRef("pk")
    )
    return result_worklist(actor).annotate(grouped=Exists(siblings))


@login_required
@require_safe
@one_reading()
def result_list(request):
    actor = reading_account(request)
    roles = effective_roles(actor)
    can_enter = bool(roles.intersection(ENTRY_ROLES))
    return list_response(
        request,
        queryset=ranges.with_indicators(_requests(actor)),
        columns=COLUMNS,
        default_sort="received",
        form_class=partial(WorklistFilter, studies=staff_studies(actor)),
        search_fields=(COLUMNS["specimen"], COLUMNS["study"], COLUMNS["test"]),
        filter_fields={"state": "result_state", "study": "specimen__visit__participant__study"},
        template="results/worklist.html",
        title=_("Results"),
        placeholder=_("Barcode, study code or test code"),
        inline=("state", "study"),
        extra={
            "can_enter": can_enter and entry_studies(actor).exists(),
            "can_files": can_enter and file_studies(actor).exists(),
            "can_review": bool(roles.intersection(REVIEW_ROLES)),
        },
    )


@sensitive_variables()
def _record(request, pk, *, legacy, intent=None):
    actor = reading_account(request)
    lookup = {"specimen_id": pk, "grouped": False} if legacy else {"pk": pk}
    row = get_object_or_404(
        _requests(actor).select_related(
            "specimen__visit__plan__protocol",
            "specimen__visit__shipment",
            "specimen__disposition_item",
        ),
        **lookup,
    )
    specimen = row.specimen
    context = {
        "test_request": row,
        "specimen": specimen,
        "identifier": f"{specimen.barcode} · {row.requirement.test_code}"
        if row.grouped
        else specimen.barcode,
        "locked": is_locked(specimen.visit.participant.study_id),
        "list_url": reverse("result-list", query=return_list_params(request, WorklistFilter)),
        "detail_url": reverse("result-detail" if legacy else "result-request-detail", args=[pk]),
        "target": specimen if legacy else row,
        "legacy": legacy,
    }
    if row.is_masked:
        if intent:
            raise PermissionDenied
        return context
    roles = effective_roles(actor)
    can_enter = bool(roles.intersection(ENTRY_ROLES))
    can_review = bool(roles.intersection(REVIEW_ROLES))
    if intent and not (can_enter if intent in ("entry", "repeat") else can_review):
        raise PermissionDenied
    revisions = list(
        row.results()
        .select_related(
            "entered_by",
            "review__reviewer",
            "reference_range",
            "review__reported__entered_by",
            "review__reported__reference_range",
            "repeat__actor",
        )
        .order_by("revision")
    )
    is_entrant = any(r.entered_by_id == actor.pk for r in revisions)
    if intent and intent not in ("entry", "repeat") and is_entrant:
        raise PermissionDenied
    prior_release = next((r for r in reversed(revisions[:-1]) if r.released_at), None)
    actions = {}
    if can_enter:
        entry = {
            State.NEW: _("Record result"),
            State.REPEAT: _("Record repeat"),
            State.RELEASED: _("Amend result"),
            State.RETURNED: _("Correct result"),
            State.HOLD: _("Update held result"),
        }.get(row.result_state)
        restricted = hasattr(specimen, "disposition_item")
        if entry and (revisions or not restricted):
            actions["entry"] = entry
        if revisions and not restricted and row.result_state not in (State.CLOSED, State.REPEAT):
            actions["repeat"] = _("Request repeat")
    if can_review and not is_entrant:
        if row.result_state == State.REVIEW:
            actions["review"] = _("Review result")
        elif row.result_state == State.CLOSED:
            actions["reopen"] = Disposition.REOPEN.label
        elif not prior_release and row.result_state in (State.NEW, State.HOLD, State.RETURNED):
            actions["close"] = Disposition.CLOSE.label
    latest = revisions[-1] if revisions else None
    return {
        **context,
        "latest": latest,
        "current": latest.reported if latest else None,
        "repeat_count": latest.repeat_count if latest else 0,
        "revisions": revisions,
        "prior_release": prior_release,
        "is_entrant": is_entrant,
        "actions": actions,
    }


@sensitive_variables()
def _history(row, revisions):
    # A decision follows its revision and any review, or precedes the first
    # entry. Preserve sequence order even if the recorded times coincide.
    decisions = defaultdict(list)
    if row.disposition_sequence:
        for decision in row.dispositions.select_related("actor"):
            decisions[decision.result_id].append(decision)
    history = decisions[None]
    for revision in revisions:
        history.append(revision)
        history.extend(decisions[revision.pk])
        # A repeat can follow a reopening. Once requested, it blocks any
        # further dispositions on this revision.
        if hasattr(revision, "repeat"):
            history.append(revision.repeat)
    return history


def _note_current(request, context):
    latest = context.get("latest")
    access.note(request, AccessKind.RECORD, target=latest or context["target"])
    if latest:
        access.note(request, AccessKind.RECORD, target=latest.reported)
        if hasattr(latest, "repeat"):
            access.note(request, AccessKind.RECORD, target=latest.repeat)


@login_required
@require_safe
@sensitive_variables()
@one_reading()
def result_detail(request, pk, *, legacy=False):
    context = _record(request, pk, legacy=legacy)
    row = context["test_request"]
    context["page_title"] = _("Result for %(barcode)s") % {"barcode": context["identifier"]}
    if not row.is_masked:
        if not context["locked"]:
            for action, label in context["actions"].items():
                if legacy and action in ("entry", "review"):
                    url = reverse(f"result-{action}", args=[pk])
                else:
                    url = reverse(f"result-request-{action}", args=[row.pk])
                if action == "repeat" and len(context["actions"]) > 1:
                    context["repeat_action"] = {"url": url, "label": label}
                else:
                    secondary = action == "close" and "entry" in context["actions"]
                    context["secondary" if secondary else "primary"] = {"url": url, "label": label}
        signatures.attach_signatures(row, context["revisions"])
        context["site_publication"] = site_publication(row, context["revisions"])
        context["history"] = _history(row, context["revisions"])
        if row.result_state == State.CLOSED:
            context["closure"] = context["history"][-1]
        if context["history"]:
            access.note(request, AccessKind.HISTORY, target=context["target"])
    _note_current(request, context)
    return render(request, "results/detail.html", context)


@sensitive_variables()
def _action_form(request, context, intent):
    row = context["test_request"]
    latest = context["latest"]
    data = request.POST if request.method == "POST" else None
    initial = {}
    if request.method == "GET" and not context["locked"] and intent in context["actions"]:
        initial = {
            "expected_revision": latest.revision if latest else 0,
            "expected_sequence": row.disposition_sequence,
            "token": confirmation_token(actor=request.user, request_id=row.pk, intent=intent),
        }
    legacy_post = (
        context["legacy"]
        and data is not None
        and not row.disposition_sequence
        and not (latest and (latest.repeat_count or hasattr(latest, "repeat")))
        and "token" not in data
        and "expected_sequence" not in data
    )
    if intent == "entry":
        return EntryForm(
            data,
            initial=initial,
            legacy_post=legacy_post,
            requirement=row.requirement,
            restricted_repeat=row.result_state == State.REPEAT
            and hasattr(row.specimen, "disposition_item"),
            latest=latest,
        )
    if intent == "repeat":
        return RepeatForm(data, initial=initial)
    if intent == "review":
        observations = (
            reportable_observations(context["revisions"]) if context["repeat_count"] else ()
        )
        signing = release_signing.rule().enabled
        return ReviewForm(
            data,
            initial=initial,
            # Signed releases always require the form bound to this revision and rule.
            legacy_post=legacy_post and not signing,
            observations=observations,
            signing=signing,
        )
    return DispositionForm(data, initial=initial)


@sensitive_variables()
def _show_action(request, context, form, intent, *, locked=False, stale=False):
    latest = context["latest"]
    if locked or context["locked"]:
        return locked_form(request, form, context["detail_url"], target=latest or context["target"])
    title = context["actions"].get(intent)
    if not title and not form.is_bound:
        messages.warning(request, _("Check the current status before continuing."))
        return redirect(context["detail_url"])
    if not title or stale:
        access.note(request, AccessKind.RECORD, target=context["target"])
        return render(
            request,
            "results/action.html",
            {
                **context,
                "page_title": _("Changes not saved"),
                "stale": STALE,
                "submitted": form.submitted_text(),
            },
        )
    _note_current(request, context)
    if intent == "entry":
        row = context["test_request"]
        day, version, _alert_limit = ranges.for_entry(row, row.specimen.visit.participant.study_id)
        context.update(range_on=day, version=version, limits=ranges.limits(version))
    if intent == "review" and context["repeat_count"]:
        access.note(request, AccessKind.HISTORY, target=context["test_request"])
    if intent == "review" and context["prior_release"]:
        access.note(request, AccessKind.RECORD, target=context["prior_release"])
        access.note(request, AccessKind.RECORD, target=context["prior_release"].reported)
    if intent == Disposition.REOPEN:
        closure = context["test_request"].dispositions.last()
        access.note(request, AccessKind.RECORD, target=closure)
        context["closure"] = closure
    submit_label = {
        "entry": _("Save revision") if latest else _("Save result"),
        "review": _("Record decision"),
    }.get(intent, title)
    return render(
        request,
        "results/action.html",
        {
            **context,
            "page_title": title,
            "submit_label": submit_label,
            "form": form,
            "intent": intent,
        },
    )


@sensitive_variables()
def _save_action(actor, row, intent, data, *, legacy, latest):
    target = {"specimen_id": row.specimen_id} if legacy else {"request_id": row.pk}
    if intent == "review":
        decision = review_result(actor=actor, **target, **data)
        return (
            _("Result released.")
            if decision.decision == Decision.RELEASE
            else _("Result returned for correction.")
        )
    if intent == "repeat":
        request_repeat(actor=actor, **target, **data)
        return _("Repeat requested.")
    if intent == "entry":
        if latest and hasattr(latest, "repeat"):
            data = {**data, "repeat_id": latest.repeat.pk}
        entry = submit_result(actor=actor, **target, **data)
        return (
            _("Result on QC hold.")
            if entry.qc == Quality.HOLD
            else _("Result saved for independent review.")
        )
    decide_request(actor=actor, request_id=row.pk, action=intent, **data)
    return (
        _("Request closed without result.")
        if intent == Disposition.CLOSE
        else _("Request reopened.")
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def result_action(request, pk, *, intent, legacy=False):
    """Draw from one snapshot, then repeat authorization and state checks at the write."""
    with one_reading():
        context = _record(request, pk, legacy=legacy, intent=intent)
        form = _action_form(request, context, intent)
        if context["locked"] or not form.is_bound or intent not in context["actions"]:
            return _show_action(request, context, form, intent)
    locked = False
    stale = False
    if form.is_valid():
        try:
            message = _save_action(
                request.user,
                context["test_request"],
                intent,
                form.cleaned_data,
                legacy=legacy,
                latest=context["latest"],
            )
        except StudyLocked:
            locked = True
        except ValidationError as exc:
            stale = getattr(exc, "code", None) == "stale"
            form.add_error(None, exc)
        else:
            messages.success(request, message)
            return redirect(context["detail_url"])
    elif any(field.errors for field in form.hidden_fields()):
        stale = True
    # Even field validation may have outlived permission to see unsaved text.
    with one_reading():
        context = _record(request, pk, legacy=legacy, intent=intent)
        return _show_action(request, context, form, intent, locked=locked, stale=stale)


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
                        target = row.test_request if row.test_request.grouped else row.specimen
                        access.note(request, AccessKind.RECORD, target=target)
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
