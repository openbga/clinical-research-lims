"""Laboratory-wide occupancy, study-scoped identifiers and inventory."""

import csv
from io import StringIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import has_role, require_role
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, protect_form, reading_account
from core.forms import SearchFilter
from core.lists import list_response
from core.models import AccessKind
from studies.permissions import staff_studies

from . import storage
from .models import StorageBox, StoragePlacement, StorageUnit
from .permissions import READ_ROLES, STORAGE_MANAGERS
from .selectors import staff_specimens
from .storage_forms import BoxForm, RetireForm, UnitForm


@login_required
@require_safe
@one_reading()
def overview(request):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)
    boxes = StorageBox.objects.annotate(occupied=Count("placements")).order_by("retired", "code")
    units = (
        StorageUnit.objects.annotate(occupied=Count("placements"))
        .prefetch_related(Prefetch("boxes", queryset=boxes))
        .order_by("retired", "code")
    )
    return render(
        request,
        "specimens/storage_list.html",
        {
            "page_title": _("Storage"),
            "units": units,
            "studies": staff_studies(actor),
            "can_manage": has_role(actor, *STORAGE_MANAGERS),
        },
    )


@login_required
@require_safe
@one_reading()
def box_detail(request, pk):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)
    box = get_object_or_404(StorageBox.objects.select_related("unit"), pk=pk)
    # A position can be known to be occupied without reading its specimen.
    occupied = dict.fromkeys(box.placements.values_list("row", "column"))
    readable = staff_specimens(actor).filter(placement__box=box).select_related("placement")
    for specimen in readable:
        occupied[specimen.placement.row, specimen.placement.column] = specimen
    columns = range(1, box.columns + 1)
    rows = [
        [occupied.get((row, column), False) for column in columns] for row in range(1, box.rows + 1)
    ]
    access.note(request, AccessKind.RECORD, target=box)
    return render(
        request,
        "specimens/storage_box.html",
        {
            "page_title": f"{box.unit.code} · {box.code}",
            "box": box,
            "rows": rows,
            "columns": columns,
            "occupied": len(occupied),
            "can_manage": has_role(actor, *STORAGE_MANAGERS),
        },
    )


def _inventory(request, pk):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)
    study = get_object_or_404(staff_studies(actor), pk=pk)
    rows = StoragePlacement.objects.filter(
        specimen__in=staff_specimens(actor), specimen__visit__participant__study=study
    ).select_related("specimen", "unit", "box")
    return study, rows


@login_required
@require_safe
@one_reading()
def inventory(request, pk):
    study, rows = _inventory(request, pk)
    return list_response(
        request,
        queryset=rows,
        columns={
            "barcode": "specimen__barcode",
            "unit": "unit__code",
            "box": "box__code",
            "row": "row",
            "column": "column",
            "condition": "unit__condition",
        },
        default_sort="barcode",
        form_class=SearchFilter,
        search_fields=("specimen__barcode", "unit__code", "box__code"),
        filter_fields={},
        template="specimens/storage_inventory.html",
        title=_("Study inventory"),
        placeholder=_("Barcode, unit or box code"),
        extra={"study": study},
    )


@login_required
@require_safe
@one_reading()
def download(request, pk):
    study, rows = _inventory(request, pk)
    output = StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(("study", "barcode", "unit", "box", "row", "column", "storage_condition"))
    for item in rows.order_by("specimen__barcode").iterator():
        writer.writerow(
            (
                study.code,
                item.specimen.barcode,
                item.unit.code,
                item.box.code if item.box_id else "",
                item.row,
                item.column,
                item.unit.condition,
            )
        )
    data = output.getvalue().encode()
    access.note(request, AccessKind.FILE, target=study)
    return file_response(
        data, content_type="text/csv; charset=utf-8", size=len(data), filename="inventory.csv"
    )


ACTIONS = {
    "storage-unit-create": (gettext_lazy("New storage unit"), UnitForm, storage.create_unit),
    "storage-box-create": (gettext_lazy("Add box"), BoxForm, storage.create_box),
    "storage-unit-retire": (gettext_lazy("Retire unit"), RetireForm, storage.retire_unit),
    "storage-box-retire": (gettext_lazy("Retire box"), RetireForm, storage.retire_box),
}


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, pk=None):
    name = request.resolver_match.url_name
    title, form_class, service = ACTIONS[name]
    target = {}
    record = ""
    back = reverse("storage-list")
    with one_reading():
        actor = reading_account(request)
        require_role(actor, *STORAGE_MANAGERS)
        if name == "storage-box-retire":
            box = get_object_or_404(StorageBox.objects.select_related("unit"), pk=pk)
            target = {"box_id": pk}
            record = f"{box.unit.code} · {box.code}"
            back = reverse("storage-box", args=[pk])
        elif pk is not None:
            unit = get_object_or_404(StorageUnit, pk=pk)
            target = {"unit_id": pk}
            record = f"{unit.code} · {unit.name}"
        form = form_class(request.POST if request.method == "POST" else None)
        if name == "storage-unit-retire":
            protect_form(form, storage.retirement_target(unit))
    if form.is_valid():
        try:
            service(actor=actor, **target, **form.cleaned_data)
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, errors in exc.message_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, _("Record saved."))
            return redirect(back)
    return render(
        request,
        "specimens/storage_form.html",
        {
            "page_title": title,
            "form": form,
            "record": record,
            "cancel_url": back,
            "retiring": form_class is RetireForm,
        },
    )
