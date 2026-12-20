"""Study-scoped retention, notice decisions and frozen disposition lists."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.roles import has_role, require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.grids import PAGE_SIZES
from core.models import AccessKind
from portalresearch.withdrawals import instruct_withdrawal, notices_for
from studies.locked_forms import locked_form
from studies.locking import with_lock_state
from studies.permissions import COORDINATORS, MANAGERS, staff_studies

from . import disposition
from .disposition_forms import ExecutionForm, InstructionForm, RetentionForm
from .models import DispositionItem, RetainedLine, RetainedShipment
from .permissions import RECEIVE_ROLES, can_receive


def _study(request, study_id, roles):
    actor = reading_account(request)
    require_role(actor, *roles)
    study = get_object_or_404(with_lock_state(staff_studies(actor)), pk=study_id)
    return actor, study


def _page(request, rows, key="page"):
    size = request.GET.get("per_page")
    return Paginator(rows, int(size) if size in map(str, PAGE_SIZES) else PAGE_SIZES[0]).get_page(
        request.GET.get(key)
    )


def shipments_for(study):
    return (
        RetainedShipment.objects.filter(instruction__study=study)
        .select_related("instruction", "cancellation", "dispatch__receipt__resolution")
        .defer("dispatch__manifest")
        .order_by("-pk")
    )


def _instructions(study):
    return study.disposition_instructions.select_related(
        "approval__approved_by", "site", "participant", "recorded_by"
    ).annotate(total=Count("items"), completed=Count("items__execution"))


@login_required
@require_safe
@one_reading()
def overview(request, study_id):
    actor, study = _study(request, study_id, COORDINATORS)
    manager = has_role(actor, *MANAGERS)
    access.note(request, AccessKind.HISTORY, target=study)
    return render(
        request,
        "specimens/disposition.html",
        {
            "study": study,
            "page_title": _("Retention and disposition"),
            "manager": manager,
            "shipments": _page(request, shipments_for(study), "shipments")
            if can_receive(actor)
            else None,
            "rules": study.retention_rules.select_related("recorded_by"),
            "instructions": _page(request, _instructions(study).order_by("-pk")),
            "notices": _page(request, notices_for(actor, study), "notices") if manager else None,
        },
    )


@login_required
@require_safe
@one_reading()
def detail(request, study_id, pk):
    actor, study = _study(request, study_id, COORDINATORS)
    instruction = get_object_or_404(_instructions(study), pk=pk)
    active = RetainedLine.objects.filter(
        item_id=OuterRef("pk"), shipment__cancellation__isnull=True
    )
    items = (
        instruction.items.annotate(shipment_id=Subquery(active.values("shipment_id")[:1]))
        .select_related(
            "specimen__visit__participant__site",
            "specimen__placement__unit",
            "specimen__placement__box",
            "execution__custody__recorded_by",
        )
        .order_by("specimen__barcode")
    )
    access.note(request, AccessKind.RECORD, target=instruction)
    return render(
        request,
        "specimens/instruction.html",
        {
            "study": study,
            "instruction": instruction,
            "page_title": instruction.reference,
            "items": _page(request, items),
            "can_approve": has_role(actor, "supervisor") and instruction.recorded_by_id != actor.pk,
            "can_execute": can_receive(actor),
            "can_pack": can_receive(actor)
            and hasattr(instruction, "approval")
            and instruction.action in (disposition.Action.SHIP, disposition.Action.RETURN)
            and items.filter(execution__isnull=True, shipment_id__isnull=True).exists(),
        },
    )


@login_required
@require_POST
def approve(request, study_id, pk):
    with one_reading():
        actor, study = _study(request, study_id, ("supervisor",))
        get_object_or_404(study.disposition_instructions, pk=pk)
    try:
        disposition.approve_instruction(actor=actor, instruction_id=pk)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, _("Instruction approved."))
    return redirect("disposition-detail", study_id, pk)


def _action(request, study_id, notice_id, item_id):
    actor, study = _study(request, study_id, RECEIVE_ROLES if item_id is not None else MANAGERS)
    data = request.POST if request.method == "POST" else None
    back = reverse("disposition", args=[study.pk])
    notice = item = None
    target = {"study_id": study.pk}
    if item_id is not None:
        item = get_object_or_404(
            DispositionItem.objects.select_related(
                "specimen__visit__participant__site", "instruction"
            ),
            pk=item_id,
            instruction__study=study,
            specimen__visit__participant__study=study,
            instruction__approval__isnull=False,
            **({"execution__isnull": True} if data is None else {}),
        )
        if (
            data is None
            and item.shipment_lines.filter(shipment__cancellation__isnull=True).exists()
        ):
            raise Http404
        form = ExecutionForm(data, item)
        title = _("Record disposition")
        service = disposition.execute_disposition
        target = {"item_id": item.pk}
        back = reverse("disposition-detail", args=[study.pk, item.instruction_id])
    elif request.resolver_match.url_name == "retention-record":
        previous = study.retention_rules.first()
        form = RetentionForm(data, previous)
        title = _("Correct retention rule") if previous else _("Record retention rule")
        service = disposition.record_retention
    else:
        if notice_id is not None:
            notice = get_object_or_404(
                notices_for(actor, study),
                pk=notice_id,
                **({"resolution__isnull": True} if data is None else {}),
            )
            target["notice_id"] = notice.pk
        form = InstructionForm(data, study, notice)
        title = _("Record instruction")
        service = instruct_withdrawal if notice else disposition.record_instruction
    return (
        service,
        target,
        dict(study=study, page_title=title, form=form, notice=notice, item=item, cancel_url=back),
    )


def _render(request, context):
    access.note(
        request, AccessKind.RECORD, target=context["item"] or context["notice"] or context["study"]
    )
    return render(request, "specimens/disposition_form.html", context)


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, study_id, notice_id=None, item_id=None):
    with one_reading():
        service, target, context = _action(request, study_id, notice_id, item_id)
        form = context["form"]
        if service == disposition.record_retention and context["study"].locked:
            return locked_form(request, form, context["cancel_url"], target=context["study"])
        if not form.is_valid():
            return _render(request, context)
        actor = request.user
    values = form.cleaned_data.copy()
    values.pop("confirm", None)
    try:
        record = service(actor=actor, **target, **values)
    except ValidationError as exc:
        with one_reading():
            fresh = _action(request, study_id, notice_id, item_id)[2]
            if hasattr(exc, "message_dict"):
                for key, errors in exc.message_dict.items():
                    form.add_error(key if key in form.fields else None, errors)
            else:
                form.add_error(None, exc)
            fresh["form"] = form
            return _render(request, fresh)
    messages.success(request, _("Record saved."))
    if "action" in values:
        return redirect("disposition-detail", study_id, record.pk)
    return redirect(context["cancel_url"])
