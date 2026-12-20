"""Study-scoped kit assembly, independent review and printable label issues."""

from base64 import b64encode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache

from accounts.roles import require_role
from core import access
from core.models import AccessKind
from studies.actions import staff_form
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.views import study_read

from . import assembly
from .assembly_forms import AssemblyForm, Reason
from .barcodes import barcode_png
from .models import ContainerCode, KitBatch, KitDefinition, ShipmentItem, kit_used
from .permissions import RECEIVERS

EVENTS = {
    "kit.assembled": gettext_lazy("Batch assembled"),
    "kit.checked": gettext_lazy("Batch checked"),
    "kit.rejected": gettext_lazy("Batch rejected"),
    "kit.labels": gettext_lazy("Label sheet issued"),
    "kit.reprint": gettext_lazy("Label sheet reissued"),
}


@study_read
def overview(request, studies):
    require_role(request.user, *RECEIVERS)
    plans = (
        KitDefinition.objects.filter(
            study__in=studies.filter(locked=False), state=KitDefinition.State.APPROVED
        )
        .select_related("study", "plan__protocol")
        .order_by("study__code", "-plan__protocol__number", "pk")
    )
    batches = (
        KitBatch.objects.filter(definition__study__in=studies)
        .select_related("definition__study", "definition__plan__protocol", "review", "assembler")
        .annotate(
            dispatched=Exists(ShipmentItem.objects.filter(kit__batch_id=OuterRef("pk"))),
            used=Exists(
                ContainerCode.objects.filter(kit__batch_id=OuterRef("pk"), specimen__isnull=False)
            ),
        )
        .order_by("-pk")
    )
    return render(
        request,
        "kits/batches.html",
        {
            "page_title": _("Kit batches"),
            "plans": plans,
            "batches": batches,
        },
    )


@staff_form(RECEIVERS)
def create(request, studies, data, pk):
    definition = get_object_or_404(
        KitDefinition.objects.select_related("study", "plan__protocol"),
        pk=pk,
        study__in=studies,
        state=KitDefinition.State.APPROVED,
    )
    form = AssemblyForm(data, definition)
    back = reverse("kit-batches")
    if is_locked(definition.study_id):
        return locked_form(request, form, back, target=definition)
    if form.is_valid():
        try:
            batch = assembly.assemble(
                request.user,
                definition,
                count=form.cleaned_data["count"],
                choices=form.choices_by_line(),
            )
        except StudyLocked:
            return locked_form(request, form, back, target=definition)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("kit-batch", batch.pk)
    access.note(request, AccessKind.RECORD, target=definition)
    return render(
        request,
        "kits/assemble.html",
        {
            "page_title": _("Assemble kits"),
            "definition": definition,
            "form": form,
            "cancel_url": back,
        },
    )


def _label(code, types):
    return {"code": code, "types": types, "image": b64encode(barcode_png(code)).decode("ascii")}


def _sheet(request, batch, kits):
    labels = []
    for kit in kits:
        containers = list(kit.containers.all())
        types = [item.line.container.specimen_type for item in containers]
        labels.append(_label(kit.code, ", ".join(dict.fromkeys(types))))
        labels.extend(_label(item.code, item.line.container.specimen_type) for item in containers)
    access.note(request, AccessKind.RECORD, target=batch)
    return render(
        request,
        "kits/labels.html",
        {
            "page_title": _("Label sheet"),
            "batch": batch,
            "labels": labels,
        },
    )


@staff_form(RECEIVERS)
@never_cache
def detail(request, studies, data, pk):
    batch = get_object_or_404(
        KitBatch.objects.select_related(
            "definition__study", "definition__plan__protocol", "assembler", "review"
        ),
        pk=pk,
        definition__study__in=studies,
    )
    kits = (
        batch.kits.annotate(used=kit_used())
        .select_related("shipment_item__outcome", "shipment_item__discard", "batch__review")
        .prefetch_related(
            Prefetch("containers", queryset=ContainerCode.objects.select_related("line__container"))
        )
    )
    locked = is_locked(batch.definition.study_id)
    action = request.GET.get("action") if data is not None else None
    reject = Reason(data if action == "reject" else None, prefix="reject")
    reprint = Reason(data if action == "reprint" else None, prefix="reprint")
    if data is not None:
        form = reject if action == "reject" else reprint
        back = reverse("kit-batch", args=[pk])
        if locked:
            return locked_form(request, form, back, target=batch)
        try:
            if action == "check" or (action == "reject" and reject.is_valid()):
                assembly.review(
                    request.user,
                    batch,
                    accepted=action == "check",
                    **(reject.cleaned_data if action == "reject" else {}),
                )
                return redirect(back)
            if action == "labels" or (action == "reprint" and reprint.is_valid()):
                ids = assembly.issue_labels(
                    request.user, batch, **(reprint.cleaned_data if action == "reprint" else {})
                )
                return _sheet(request, batch, kits.filter(pk__in=ids))
            if action not in ("reject", "reprint"):
                raise Http404
        except StudyLocked:
            return locked_form(request, form, back, target=batch)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect(back)
    batch.used = any(kit.used for kit in kits)
    batch.discarded = any(hasattr(getattr(kit, "shipment_item", None), "discard") for kit in kits)
    events = assembly.history(batch).select_related("actor")
    for event in events:
        event.title = EVENTS[event.action]
    components = batch.components.select_related("line__container", "lot").order_by("line_id")
    today = timezone.localdate()
    for item in components:
        item.expired = item.lot.expiry and item.lot.expiry <= today
    access.note(request, AccessKind.RECORD, target=batch)
    access.note(request, AccessKind.HISTORY, target=batch)
    return render(
        request,
        "kits/batch.html",
        {
            "page_title": _("Kit batch %(number)s") % {"number": batch.pk},
            "batch": batch,
            "locked": locked,
            "kits": kits,
            "can_label": not locked
            and any(
                not kit.used and not hasattr(getattr(kit, "shipment_item", None), "discard")
                for kit in kits
            ),
            "components": components,
            "history": events,
            "lot_warning": any(item.blocks_check(today) for item in components),
            "issued": any(event.action == "kit.labels" for event in events),
            "can_review": not locked
            and not hasattr(batch, "review")
            and batch.assembler_id != request.user.pk,
            "void": hasattr(batch, "review") and not batch.review.accepted,
            "reject": reject,
            "reprint": reprint,
        },
    )
