"""Kit stock for the laboratory, independent of study assignments."""

from datetime import date, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import has_role, require_role
from core import access
from core.concurrency import one_reading, protect_form, reading_account
from core.models import AccessKind, AuditEvent
from specimens.selectors import staff_specimens
from studies.permissions import staff_studies

from . import forms, services
from .models import AssembledKit, BatchLot, Lot, Material, kit_used
from .permissions import MANAGERS, READERS, RECEIVERS


def _stock(today):
    available = Q(lots__state=Lot.State.AVAILABLE) & (
        Q(lots__expiry__isnull=True) | Q(lots__expiry__gt=today)
    )
    return Material.objects.annotate(
        on_hand=Sum("lots__quantity", default=0),
        available=Sum("lots__quantity", filter=available, default=0),
    )


def _reader(request):
    actor = reading_account(request)
    require_role(actor, *READERS)
    return actor


@login_required
@require_safe
@one_reading()
def overview(request):
    actor = _reader(request)
    today = timezone.localdate()
    through = today + timedelta(days=min(settings.KIT_EXPIRY_DAYS, (date.max - today).days))
    expiring = (
        Lot.objects.select_related("material")
        .filter(quantity__gt=0, expiry__gt=today, expiry__lte=through)
        .order_by("expiry", "material__code", "number")
    )
    return render(
        request,
        "kits/overview.html",
        {
            "page_title": _("Kit materials"),
            "can_manage": has_role(actor, *MANAGERS),
            "can_assemble": has_role(actor, *RECEIVERS),
            "materials": _stock(today).order_by("code"),
            "expiring": expiring,
            "through": through,
        },
    )


TITLES = {
    "kit.material_created": gettext_lazy("Material created"),
    "kit.material_corrected": gettext_lazy("Material corrected"),
    "kit.lot_received": gettext_lazy("Lot received"),
    "kit.lot_corrected": gettext_lazy("Lot corrected"),
    "kit.stock_used": gettext_lazy("Stock used for kits"),
    "kit.stock_adjusted": gettext_lazy("Stock adjusted"),
    "kit.status_changed": gettext_lazy("Lot status changed"),
}


def _display(field, value):
    if field.name == "expires":
        return _("Yes") if value else _("No")
    if field.name == "state":
        return Lot.State(value).label
    return value


def _history(record):
    events = AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk)
    ).select_related("actor")
    for event in events:
        event.title = TITLES[event.action]
        event.changes = []
        if event.before:
            for field in record._meta.fields:
                if field.name in ("id", "revision", "state_reason"):
                    continue
                old = event.before.get(field.name)
                new = event.after.get(field.name)
                if old != new:
                    event.changes.append(
                        (field.verbose_name, _display(field, old), _display(field, new))
                    )
    return events


def _detail(request, actor, record, template, **context):
    access.note(request, AccessKind.RECORD, target=record)
    return render(
        request,
        template,
        {
            "page_title": str(record),
            "can_manage": has_role(actor, *MANAGERS),
            "can_receive": has_role(actor, *RECEIVERS),
            "history": _history(record),
            **context,
        },
    )


@login_required
@require_safe
@one_reading()
def material_detail(request, pk):
    actor = _reader(request)
    today = timezone.localdate()
    material = get_object_or_404(_stock(today), pk=pk)
    lots = material.lots.order_by("expiry", "number")
    for lot in lots:
        lot.stock_flag = lot.stock_status(today)
    return _detail(request, actor, material, "kits/material.html", material=material, lots=lots)


@login_required
@require_safe
@one_reading()
def lot_detail(request, pk):
    actor = _reader(request)
    lot = get_object_or_404(Lot.objects.select_related("material"), pk=pk)
    lot.stock_flag = lot.stock_status(timezone.localdate())
    kits = specimens = None
    if has_role(actor, *RECEIVERS) and lot.state == Lot.State.WITHDRAWN:
        kits = (
            AssembledKit.objects.filter(
                batch__definition__study__in=staff_studies(actor), batch__components__lot=lot
            )
            .annotate(used=kit_used())
            .distinct()
            .select_related(
                "batch__definition__study",
                "batch__review",
                "shipment_item__outcome",
                "shipment_item__discard",
            )
        )
        components = BatchLot.objects.filter(
            BatchLot.for_container(OuterRef("kit_container__line_id")),
            batch_id=OuterRef("kit_container__kit__batch_id"),
            lot=lot,
        )
        specimens = (
            staff_specimens(actor)
            .filter(
                Exists(components),
                kit_container__kit__batch__definition__study_id=F("visit__participant__study_id"),
            )
            .select_related("kit_container__kit", "visit__participant__study")
            .order_by("kit_container__kit_id", "pk")
        )
    return _detail(request, actor, lot, "kits/lot.html", lot=lot, kits=kits, specimens=specimens)


ACTIONS = {
    "kit-material-create": (
        gettext_lazy("New material"),
        MANAGERS,
        forms.MaterialForm,
        services.save_material,
    ),
    "kit-material-correct": (
        gettext_lazy("Correct material"),
        MANAGERS,
        forms.CorrectMaterialForm,
        services.save_material,
    ),
    "kit-lot-receive": (
        gettext_lazy("Receive lot"),
        RECEIVERS,
        forms.ReceiveForm,
        services.receive_lot,
    ),
    "kit-lot-correct": (
        gettext_lazy("Correct lot"),
        RECEIVERS,
        forms.CorrectLotForm,
        services.correct_lot,
    ),
    "kit-stock-adjust": (
        gettext_lazy("Adjust stock"),
        RECEIVERS,
        forms.AdjustForm,
        services.adjust_stock,
    ),
    "kit-status-change": (
        gettext_lazy("Change lot status"),
        MANAGERS,
        forms.StateForm,
        services.change_state,
    ),
}


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, pk=None):
    name = request.resolver_match.url_name
    title, roles, form_class, service = ACTIONS[name]
    record = None
    target = {}
    cancel = reverse("kit-materials")
    with one_reading():
        actor = reading_account(request)
        require_role(actor, *roles)
        if name in ("kit-material-correct", "kit-lot-receive"):
            record = get_object_or_404(Material, pk=pk)
            target = {"material_id": pk}
            cancel = reverse("kit-material", args=[pk])
        elif pk is not None:
            record = get_object_or_404(Lot.objects.select_related("material"), pk=pk)
            target = {"lot_id": pk}
            cancel = reverse("kit-lot", args=[pk])
        initial = model_to_dict(record) if record and name != "kit-lot-receive" else {}
        form = form_class(request.POST if request.method == "POST" else None, initial=initial)
        protect_form(form, record)
        if isinstance(record, Lot):
            record.stock_flag = record.stock_status(timezone.localdate())
            forms.configure_lot_form(form, record.material, editing=True)
        elif name == "kit-lot-receive":
            forms.configure_lot_form(form, record, editing=False)
        elif record and record.lots.exists():
            # Browsers omit disabled fields. A form opened before the first receipt
            # includes the old inputs, which must survive the stale-edit response.
            if (
                "unit" not in form.data
                or form["original_state"].value() == form["original_state"].initial
            ):
                form.fields["expires"].disabled = True
                form.fields["unit"].disabled = True
    if form.is_valid():
        try:
            saved = service(actor=actor, **target, **form.cleaned_data)
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, errors in exc.message_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, _("Record saved."))
            return redirect("kit-material" if isinstance(saved, Material) else "kit-lot", saved.pk)
    return render(
        request,
        "kits/form.html",
        {
            "page_title": title,
            "form": form,
            "record": record,
            "cancel_url": cancel,
        },
    )
