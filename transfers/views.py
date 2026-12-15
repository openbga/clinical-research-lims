"""Manual sponsor transfers. A download does not record delivery or sponsor acceptance."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.roles import has_role, require_role
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from core.models import AccessKind

from . import services
from .forms import (
    HandoffForm,
    PriorDeliveryForm,
    QueueFilter,
    ResponseForm,
    SpecificationForm,
    VoidForm,
)
from .layout import FIELDS, checksum, csv_bytes
from .models import State, Transfer
from .permissions import PRIOR_DELIVERY_ROLE, transfer_studies
from .selectors import (
    QUEUES,
    batches_for,
    current_spec,
    delivery_history,
    frozen_rows,
    preview,
    published_codes,
    stale,
    study_queue,
)

TITLE = "Sponsor transfers"


def _refine(queryset, cleaned):
    return queryset.filter(**QUEUES.get(cleaned["queue"], {}))


@login_required
@require_safe
def transfer_list(request):
    with one_reading():
        return list_response(
            request,
            queryset=study_queue(reading_account(request)),
            columns={
                key: key
                for key in (
                    "code",
                    "sponsor",
                    "mapping_version",
                    "has_results",
                    "awaiting_handoff",
                    "awaiting_response",
                    "changed_since_delivery",
                )
            },
            default_sort="code",
            form_class=QueueFilter,
            search_fields=("code", "title", "sponsor"),
            filter_fields={},
            inline=("queue",),
            refine=_refine,
            template="transfers/list.html",
            title=TITLE,
            placeholder="Study code, title or sponsor",
        )


def _mapping(spec):
    return [(FIELDS[key], heading) for key, heading in spec.columns] if spec else []


@login_required
@require_safe
def study_detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        study = get_object_or_404(transfer_studies(actor), pk=pk)
        spec = current_spec(study)
        batches = (
            delivery_history(actor, study)
            .select_related("specification")
            .annotate(row_count=Count("rows"))
            .order_by("-pk")
        )
        prepared = batches.filter(state=State.PREPARED).first()
        changed = batches.filter(changed_since_delivery=True)
        latest_changed = changed.first()
        changes_only = request.GET.get("changed") == "yes"
        page = Paginator(changed if changes_only else batches, 20).get_page(request.GET.get("page"))
        plan = None
        warning = ""
        if spec and not prepared:
            try:
                plan = preview(actor, study)
            except ValidationError as error:
                warning = error.messages[0]
        if plan:
            for row in plan.rows:
                access.note(request, AccessKind.RECORD, target=row.result)
        access.note(request, AccessKind.RECORD, target=study)
        if spec:
            access.note(request, AccessKind.RECORD, target=spec)
        return render(
            request,
            "transfers/study.html",
            {
                "page_title": study.code,
                "study": study,
                "spec": spec,
                "mapping": _mapping(spec),
                "has_tests": bool(published_codes(study)),
                "prepared": prepared,
                "prepared_blocked": prepared and stale(actor, prepared),
                "latest_changed": latest_changed,
                "changes_only": changes_only,
                "batches": page,
                "plan": plan,
                "warning": warning,
                "toc": [
                    ("next-transfer-heading", "Next transfer"),
                    ("transfer-rows-heading", "Released results"),
                    ("specification-heading", "File specification"),
                    ("transfers-heading", "Transfers"),
                ],
            },
        )


def _form_response(request, *, title, study, form, label, batch=None, destructive=False):
    crumbs = [
        (TITLE, reverse("transfer-list")),
        (study.code, reverse("transfer-study", args=[study.pk])),
    ]
    if batch:
        crumbs.append((str(batch), reverse("transfer-detail", args=[batch.pk])))
    cancel = crumbs[-1][1]
    return render(
        request,
        "transfers/form.html",
        {
            "page_title": title,
            "form": form,
            "study": study,
            "batch": batch,
            "destructive": destructive,
            "prior_delivery": isinstance(form, PriorDeliveryForm),
            "submit_label": label,
            "cancel_url": cancel,
            "crumbs": [*crumbs, (title, None)],
        },
    )


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def specification(request, pk):
    with one_reading():
        actor = reading_account(request)
        study = get_object_or_404(transfer_studies(actor), pk=pk)
        current = current_spec(study)
        codes = published_codes(study)
        outstanding = batches_for(study).filter(state=State.PREPARED).exists()
    if not codes or outstanding:
        messages.warning(
            request, services.OUTSTANDING if codes else "Publish a protocol with tests first."
        )
        return redirect("transfer-study", pk=pk)
    form = SpecificationForm(
        request.POST if request.method == "POST" else None, current=current, codes=codes
    )
    if form.is_valid():
        try:
            services.save_specification(actor=request.user, study_id=pk, **form.values())
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(
                request, "Specification saved. Check the next file before preparing it."
            )
            return redirect("transfer-study", pk=pk)
    if current:
        access.note(request, AccessKind.RECORD, target=current)
    return _form_response(
        request,
        study=study,
        form=form,
        title="Revise specification" if current else "New specification",
        label="Save specification",
    )


@login_required
@require_POST
def prepare(request, pk):
    get_object_or_404(transfer_studies(request.user), pk=pk)
    try:
        batch = services.prepare(actor=request.user, study_id=pk, token=request.POST.get("token"))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("transfer-study", pk=pk)
    messages.success(request, "File prepared. Download and deliver it through your agreed channel.")
    return redirect("transfer-detail", pk=batch.pk)


def _transfer(actor, pk):
    return get_object_or_404(
        Transfer.objects.with_state()
        .select_related("specification__study", "specification__created_by", "prepared_by")
        .filter(specification__study__in=transfer_studies(actor)),
        pk=pk,
    )


@login_required
@require_safe
def detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        batch = _transfer(actor, pk)
        rows = list(frozen_rows(actor, batch).select_related("result", "previous"))
        superseded = batch.state != State.VOID and any(row.release_changed for row in rows)
        blocked = batch.state == State.PREPARED and superseded
        later = (
            batches_for(batch.specification.study)
            .filter(rows__previous__transfer=batch)
            .exclude(state=State.VOID)
            .distinct()
        )
        access.note(request, AccessKind.RECORD, target=batch)
        access.note(request, AccessKind.HISTORY, target=batch)
        return render(
            request,
            "transfers/detail.html",
            {
                "page_title": str(batch),
                "batch": batch,
                "study": batch.specification.study,
                "rows": rows,
                "mapping": _mapping(batch.specification),
                "blocked": blocked,
                "can_record_prior": blocked and has_role(actor, PRIOR_DELIVERY_ROLE),
                "historical": superseded and not blocked,
                "later": later,
                "warning": services.STALE_BATCH if blocked else "",
                "history": [batch, *batch.events.select_related("actor")],
                "toc": [
                    ("file-heading", "Transfer file"),
                    ("transfer-rows-heading", "Frozen results"),
                    ("specification-heading", "File specification"),
                    ("history-heading", "History"),
                ],
            },
        )


@login_required
@require_safe
def download(request, pk):
    with one_reading():
        actor = reading_account(request)
        batch = _transfer(actor, pk)
        if batch.state == State.VOID:
            raise Http404
        if batch.state == State.PREPARED and stale(actor, batch):
            messages.error(request, services.STALE_BATCH)
            return redirect("transfer-detail", pk=pk)
        content = csv_bytes(batch.specification, batch.rows.all())
        if checksum(content) != batch.checksum:
            raise PermissionDenied("The file checksum does not match the frozen transfer.")
        access.note(request, AccessKind.FILE, target=batch)
        return file_response(
            content,
            content_type="text/csv; charset=utf-8",
            size=len(content),
            filename=f"{batch}.csv",
        )


_STEPS = {
    "handoff": (HandoffForm, State.PREPARED, "Record handoff", State.SENT),
    "prior-delivery": (PriorDeliveryForm, State.PREPARED, "Record prior delivery", State.SENT),
    "response": (ResponseForm, State.SENT, "Record response", None),
    "void": (VoidForm, State.PREPARED, "Void transfer", State.VOID),
}


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def transition(request, pk, step):
    form_class, required, title, fixed = _STEPS[step]
    prior = step == "prior-delivery"
    with one_reading():
        actor = reading_account(request)
        if prior:
            require_role(actor, PRIOR_DELIVERY_ROLE)
        batch = _transfer(actor, pk)
        available = batch.state == required
        if available and fixed == State.SENT:
            available = stale(actor, batch) == prior
    if not available:
        messages.warning(request, "Check the latest transfer state before continuing.")
        return redirect("transfer-detail", pk=pk)
    study = batch.specification.study
    form = form_class(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            target = {"actor": actor, "study_id": study.pk, "transfer_id": pk}
            if prior:
                event = services.record_prior_delivery(**target, **form.cleaned_data)
            else:
                event = services.record_step(
                    **target,
                    action=fixed or form.cleaned_data["decision"],
                    reference=form.cleaned_data.get("reference", ""),
                    reason=form.cleaned_data.get("reason", ""),
                )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, f"{batch} · {event.label}")
            return redirect("transfer-detail", pk=pk)
    access.note(request, AccessKind.RECORD, target=batch)
    return _form_response(
        request,
        title=title,
        study=study,
        form=form,
        label=title,
        batch=batch,
        destructive=step == "void",
    )
