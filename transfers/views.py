"""Manual sponsor transfers. A download does not record delivery or sponsor acceptance."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.roles import has_role, require_role
from attachments.downloads import file_response
from core import access, release_signing, signoffs
from core.concurrency import one_reading, reading_account
from core.lists import list_response
from core.models import AccessKind
from studies.locked_forms import locked_form
from studies.locking import LOCKED, is_locked, with_lock_state
from studies.permissions import staff_studies

from . import services
from .forms import (
    AcknowledgementReviewForm,
    CompareAcknowledgementForm,
    HandoffForm,
    PriorDeliveryForm,
    QueueFilter,
    ResponseForm,
    SpecificationForm,
    VoidForm,
)
from .layout import FIELDS, FrozenFileMismatch, checksum, edc_bytes, verified_csv
from .models import State
from .permissions import PRIOR_DELIVERY_ROLE, transfer_studies
from .selectors import (
    QUEUES,
    batches_for,
    current_spec,
    delivery_history,
    frozen_rows,
    open_acknowledgements,
    preview,
    published_codes,
    stale,
    study_queue,
    transfer_files,
)

TITLE = gettext_lazy("Sponsor transfers")


def _refine(queryset, cleaned):
    return queryset.filter(**QUEUES.get(cleaned["queue"], {}))


@login_required
@require_safe
def transfer_list(request):
    with one_reading():
        actor = reading_account(request)
        return list_response(
            request,
            queryset=study_queue(actor),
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
                    "acknowledgements_to_review",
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
            placeholder=_("Study code, title or sponsor"),
            # Only the unfiltered empty state needs to distinguish missing assignments.
            extra={"has_studies": staff_studies(actor).exists},
        )


def _mapping(spec):
    return [(FIELDS[key], heading) for key, heading in spec.columns] if spec else []


@login_required
@sensitive_variables()
@require_safe
def study_detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        study = get_object_or_404(with_lock_state(transfer_studies(actor)), pk=pk)
        spec = current_spec(actor, study)
        batches = (
            delivery_history(actor, study)
            .select_related("specification")
            .annotate(row_count=Count("rows"))
            .order_by("-pk")
        )
        prepared = batches.filter(state=State.PREPARED).first()
        changed = batches.filter(changed_since_delivery=True)
        latest_changed = changed.first()
        to_review = batches.filter(acknowledgements_to_review=True)
        reviews_only = request.GET.get("review") == "yes"
        changes_only = not reviews_only and request.GET.get("changed") == "yes"
        visible = to_review if reviews_only else changed if changes_only else batches
        pending = request.GET.get("pending")
        pending_label = ""
        if not (reviews_only or changes_only) and pending in (State.PREPARED, State.SENT):
            visible = batches.filter(state=pending)
            pending_label = State(pending).label
        page = Paginator(visible, 20).get_page(request.GET.get("page"))
        plan = None
        warning = ""
        if not study.locked and spec and not prepared:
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
                "has_tests": bool(published_codes(actor, study)),
                "prepared": prepared,
                "prepared_blocked": prepared and stale(actor, prepared),
                "latest_changed": latest_changed,
                "changes_only": changes_only,
                "reviews_only": reviews_only,
                "pending_label": pending_label,
                "has_reviews": to_review.exists(),
                "batches": page,
                "plan": plan,
                "warning": warning,
                "toc": [
                    ("next-transfer-heading", _("Next transfer")),
                    ("transfer-rows-heading", _("Released results")),
                    ("specification-heading", _("File specification")),
                    ("transfers-heading", _("Transfers")),
                ],
            },
        )


@sensitive_variables()
@one_reading()
def _form_response(
    request, *, title, study, form, label, batch=None, destructive=False, comparison=None, spec=None
):
    # Form validation and failed writes take place outside the initial reading.
    # Reauthorize before returning even the submitted text or an error about a file.
    actor = reading_account(request)
    if isinstance(form, PriorDeliveryForm):
        require_role(actor, PRIOR_DELIVERY_ROLE)
    study = get_object_or_404(with_lock_state(transfer_studies(actor)), pk=study.pk)
    crumbs = [
        (TITLE, reverse("transfer-list")),
        (study.code, reverse("transfer-study", args=[study.pk])),
    ]
    if batch:
        crumbs.append((str(batch), reverse("transfer-detail", args=[batch.pk])))
    if comparison:
        crumbs.append(
            (str(comparison), reverse("transfer-acknowledgement", args=[batch.pk, comparison.pk]))
        )
    cancel = crumbs[-1][1]
    target = comparison or batch or spec
    if study.locked:
        return locked_form(request, form, cancel, target=target)
    if target:
        access.note(request, AccessKind.RECORD, target=target)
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
            "comparison": comparison,
            "submit_label": label,
            "cancel_url": cancel,
            "crumbs": [*crumbs, (title, None)],
        },
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def specification(request, pk):
    with one_reading():
        actor = reading_account(request)
        study = get_object_or_404(transfer_studies(actor), pk=pk)
        current = current_spec(actor, study)
        codes = published_codes(actor, study)
        form = SpecificationForm(
            request.POST if request.method == "POST" else None, current=current, codes=codes
        )
        back = reverse("transfer-study", args=[pk])
        if is_locked(study.pk):
            return locked_form(request, form, back, target=current)
        outstanding = batches_for(study).filter(state=State.PREPARED).exists()
    if not codes or outstanding:
        messages.warning(
            request, services.OUTSTANDING if codes else _("Publish a protocol with tests first.")
        )
        return redirect("transfer-study", pk=pk)
    if form.is_valid():
        try:
            services.save_specification(actor=actor, study_id=pk, **form.values())
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(
                request, _("Specification saved. Check the next file before preparing it.")
            )
            return redirect("transfer-study", pk=pk)
    return _form_response(
        request,
        study=study,
        spec=current,
        form=form,
        title=_("Revise specification") if current else _("New specification"),
        label=_("Save specification"),
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_POST
def prepare(request, pk):
    with one_reading():
        actor = reading_account(request)
        get_object_or_404(transfer_studies(actor), pk=pk)
    try:
        batch = services.prepare(actor=actor, study_id=pk, token=request.POST.get("token"))
    except ValidationError as exc:
        with one_reading():
            get_object_or_404(transfer_studies(reading_account(request)), pk=pk)
        messages.error(request, exc.messages[0])
        return redirect("transfer-study", pk=pk)
    messages.success(
        request, _("File prepared. Download and deliver it through your agreed channel.")
    )
    return redirect("transfer-detail", pk=batch.pk)


def _transfer(actor, pk):
    return get_object_or_404(
        transfer_files(actor).select_related(
            "specification__study", "specification__created_by", "prepared_by"
        ),
        pk=pk,
    )


@login_required
@sensitive_variables()
@require_safe
def detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        batch = _transfer(actor, pk)
        rows = list(frozen_rows(actor, batch).select_related("result", "previous"))
        superseded = batch.state != State.VOID and any(
            row.release_changed or row.condition_changed for row in rows
        )
        blocked = batch.state == State.PREPARED and superseded
        locked = is_locked(batch.specification.study_id)
        downloadable = batch.delivered or (
            batch.state == State.PREPARED and not (blocked or locked)
        )
        package_checksum = package_warning = file_error = ""
        can_record_prior = blocked and has_role(actor, PRIOR_DELIVERY_ROLE)
        try:
            if downloadable:
                package_checksum = checksum(edc_bytes(batch, rows))
            elif can_record_prior and release_signing.rule().enabled:
                verified_csv(batch, rows)
        except FrozenFileMismatch as exc:
            downloadable = can_record_prior = False
            file_error = str(exc)
        except ValidationError as exc:
            package_warning = exc.messages[0]
        # The whole study was authorized by _transfer in this same snapshot.
        later = (
            batches_for(batch.specification.study)
            .filter(rows__previous__transfer=batch)
            .exclude(state=State.VOID)
            .distinct()
        )
        reviews_only = request.GET.get("review") == "yes"
        comparisons = None
        has_reviews = False
        toc = [("file-heading", _("Transfer file"))]
        if batch.delivered:
            toc.append(("acknowledgements-heading", _("Acknowledgements")))
            pending = open_acknowledgements().filter(transfer=batch)
            has_reviews = pending.exists()
            records = pending if reviews_only else batch.acknowledgements.all()
            comparisons = Paginator(records.select_related("actor", "review"), 20).get_page(
                request.GET.get("page")
            )
        access.note(request, AccessKind.RECORD, target=batch)
        history = list(batch.events.select_related("actor"))
        signoffs.attach_approvals(
            batch,
            history,
            actions=("transfer.sent",),
            event_key="event",
            facts=lambda event: (
                services.approval_facts(event, len(rows)) if not file_error else None
            ),
        )
        access.note(request, AccessKind.HISTORY, target=batch)
        return render(
            request,
            "transfers/detail.html",
            {
                "page_title": str(batch),
                "locked": locked,
                "batch": batch,
                "study": batch.specification.study,
                "rows": rows,
                "mapping": _mapping(batch.specification),
                "blocked": blocked,
                "downloadable": downloadable,
                "file_error": file_error,
                "package_checksum": package_checksum,
                "package_warning": package_warning,
                "can_record_prior": can_record_prior,
                "historical": superseded and not blocked,
                "later": later,
                "warning": services.STALE_BATCH if blocked else "",
                "history": [batch, *history],
                "has_reviews": has_reviews,
                "reviews_only": reviews_only,
                "comparisons": comparisons,
                "toc": [
                    *toc,
                    ("transfer-rows-heading", _("Frozen results")),
                    ("specification-heading", _("File specification")),
                    ("history-heading", _("History")),
                ],
            },
        )


@login_required
@sensitive_variables()
@require_safe
def download(request, pk, edc=False):
    with one_reading():
        actor = reading_account(request)
        batch = _transfer(actor, pk)
        if batch.state == State.VOID:
            raise Http404
        if batch.state == State.PREPARED and is_locked(batch.specification.study_id):
            messages.warning(request, LOCKED)
            return redirect("transfer-detail", pk=pk)
        if batch.state == State.PREPARED and stale(actor, batch):
            messages.error(request, services.STALE_BATCH)
            return redirect("transfer-detail", pk=pk)
        render_file = edc_bytes if edc else verified_csv
        try:
            content = render_file(batch, batch.rows.all())
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect("transfer-detail", pk=pk)
        access.note(request, AccessKind.FILE, target=batch)
        return file_response(
            content,
            content_type="application/octet-stream" if edc else "text/csv; charset=utf-8",
            size=len(content),
            filename=f"{batch}.edc" if edc else f"{batch}.csv",
        )


_STEPS = {
    "handoff": (HandoffForm, State.PREPARED, gettext_lazy("Record handoff"), State.SENT),
    "prior-delivery": (
        PriorDeliveryForm,
        State.PREPARED,
        gettext_lazy("Record prior delivery"),
        State.SENT,
    ),
    "response": (ResponseForm, State.SENT, gettext_lazy("Record response"), None),
    "void": (VoidForm, State.PREPARED, gettext_lazy("Void transfer"), State.VOID),
}


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def transition(request, pk, step):
    form_class, required, title, fixed = _STEPS[step]
    prior = step == "prior-delivery"
    with one_reading():
        actor = reading_account(request)
        if prior:
            require_role(actor, PRIOR_DELIVERY_ROLE)
        batch = _transfer(actor, pk)
        data = request.POST if request.method == "POST" else None
        if fixed == State.SENT:
            token = services.handoff_token(actor, batch, release_signing.rule(), prior)
            form = form_class(data, token=token)
            if token:
                form.release_count = batch.rows.count()
        else:
            form = form_class(data)
        back = reverse("transfer-detail", args=[pk])
        if is_locked(batch.specification.study_id):
            return locked_form(request, form, back, target=batch)
        available = batch.state == required
        if available and fixed == State.SENT:
            available = stale(actor, batch) == prior
            if available and (not prior or token):
                try:
                    verified_csv(batch, batch.rows.all())
                except FrozenFileMismatch:
                    return redirect("transfer-detail", pk=pk)
    if not available:
        messages.warning(request, _("Check the latest transfer state before continuing."))
        return redirect("transfer-detail", pk=pk)
    study = batch.specification.study
    if form.is_valid():
        try:
            target = {"actor": actor, "study_id": study.pk, "transfer_id": pk}
            if prior:
                event = services.record_prior_delivery(**target, **form.cleaned_data)
            elif fixed == State.SENT:
                event = services.record_step(**target, action=fixed, **form.cleaned_data)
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
            messages.success(request, f"{TITLE} · {event.label}")
            return redirect("transfer-detail", pk=pk)
    return _form_response(
        request,
        title=title,
        study=study,
        form=form,
        label=title,
        batch=batch,
        destructive=step == "void",
    )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def compare(request, pk, edc=False):
    posted = request.method == "POST"
    try:
        with one_reading():
            actor = reading_account(request)
            batch = _transfer(actor, pk)
            if is_locked(batch.specification.study_id):
                messages.warning(request, LOCKED)
                return redirect("transfer-detail", pk=pk)
        if not batch.delivered:
            messages.warning(request, _("Only a delivered transfer can have an acknowledgement."))
            return redirect("transfer-detail", pk=pk)
        form = CompareAcknowledgementForm(
            request.POST if posted else None, request.FILES if posted else None, edc=edc
        )
        valid = form.is_valid()
    finally:
        # Django's exception reporter lists request.FILES separately from the
        # sensitive POST fields. Drop the original names as soon as validation ends.
        if posted:
            for _field_name, uploads in request.FILES.lists():
                for upload in uploads:
                    upload.close()
            request.FILES.clear()
    if valid:
        try:
            comparison, created = services.compare_acknowledgement(
                actor=actor,
                study_id=batch.specification.study_id,
                transfer_id=pk,
                content=form.cleaned_data.pop("file"),
                edc=edc,
            )
        except ValidationError as exc:
            form.add_error("file", exc)
        else:
            if created:
                messages.success(request, _("Acknowledgement compared. The transfer is unchanged."))
            else:
                messages.info(
                    request, _("This file was already compared. Showing the original comparison.")
                )
            return redirect("transfer-acknowledgement", pk=pk, ack_pk=comparison.pk)
    title = _("Compare EDC receipt") if edc else _("Compare acknowledgement")
    return _form_response(
        request,
        title=title,
        study=batch.specification.study,
        batch=batch,
        form=form,
        label=title,
    )


def _comparison(batch, ack_pk):
    return get_object_or_404(
        batch.acknowledgements.select_related("actor", "review__actor"), pk=ack_pk
    )


@login_required
@sensitive_variables()
@require_safe
def acknowledgement(request, pk, ack_pk):
    with one_reading():
        batch = _transfer(reading_account(request), pk)
        comparison = _comparison(batch, ack_pk)
        findings = comparison.findings.select_related("row")
        page = Paginator(findings, 25).get_page(request.GET.get("page"))
        access.note(request, AccessKind.RECORD, target=comparison)
        access.note(request, AccessKind.HISTORY, target=comparison)
        return render(
            request,
            "transfers/acknowledgement.html",
            {
                "page_title": str(comparison),
                "locked": is_locked(batch.specification.study_id),
                "study": batch.specification.study,
                "batch": batch,
                "comparison": comparison,
                "findings": page,
            },
        )


@login_required
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def review(request, pk, ack_pk):
    with one_reading():
        actor = reading_account(request)
        batch = _transfer(actor, pk)
        comparison = _comparison(batch, ack_pk)
        form = AcknowledgementReviewForm(request.POST if request.method == "POST" else None)
        back = reverse("transfer-acknowledgement", args=[pk, ack_pk])
        if is_locked(batch.specification.study_id):
            return locked_form(request, form, back, target=comparison)
    if not comparison.outstanding:
        messages.warning(request, _("This acknowledgement has no outstanding findings."))
        return redirect("transfer-acknowledgement", pk=pk, ack_pk=ack_pk)
    if form.is_valid():
        try:
            services.review_acknowledgement(
                actor=actor,
                study_id=batch.specification.study_id,
                transfer_id=pk,
                acknowledgement_id=ack_pk,
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Review recorded. The transfer is unchanged."))
            return redirect("transfer-acknowledgement", pk=pk, ack_pk=ack_pk)
    return _form_response(
        request,
        title=_("Review acknowledgement"),
        study=batch.specification.study,
        batch=batch,
        comparison=comparison,
        form=form,
        label=_("Review acknowledgement"),
    )
