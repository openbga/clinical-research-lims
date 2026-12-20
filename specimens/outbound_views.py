"""Study-scoped pick lists, frozen manifests and recipient replies."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading
from core.models import AccessKind

from . import outbound
from .disposition import Action
from .disposition_views import _page, _study, shipments_for
from .models import RetainedDispatch
from .outbound_forms import DispatchForm, PackForm, ReasonForm, ReceiptForm
from .permissions import RECEIVE_ROLES


@login_required
@require_safe
@one_reading()
def detail(request, study_id, pk):
    actor, study = _study(request, study_id, RECEIVE_ROLES)
    shipment = get_object_or_404(
        shipments_for(study).select_related(
            "packed_by",
            "dispatch__recorded_by",
            "cancellation__recorded_by",
            "dispatch__receipt__recorded_by",
            "dispatch__receipt__resolution__recorded_by",
        ),
        pk=pk,
    )
    lines = shipment.lines.select_related("item__specimen__visit__participant__site").order_by(
        "location", "item__specimen__barcode"
    )
    changed = shipment.packing and lines.exclude(revision=F("item__specimen__revision")).exists()
    access.note(request, AccessKind.RECORD, target=shipment)
    return render(
        request,
        "specimens/retained_shipment.html",
        {
            "page_title": str(shipment),
            "study": study,
            "shipment": shipment,
            "lines": _page(request, lines),
            "changed": changed,
        },
    )


@login_required
@require_safe
@one_reading()
def download(request, study_id, pk):
    actor, study = _study(request, study_id, RECEIVE_ROLES)
    sent = get_object_or_404(RetainedDispatch, shipment__instruction__study=study, shipment_id=pk)
    data = outbound.verified_manifest(sent)
    access.note(request, AccessKind.FILE, target=sent)
    return file_response(
        data, content_type="text/csv; charset=utf-8", size=len(data), filename="manifest.csv"
    )


ACTIONS = {
    "retained-pack": (gettext_lazy("Pack shipment"), PackForm, outbound.pack),
    "retained-dispatch": (gettext_lazy("Dispatch shipment"), DispatchForm, outbound.dispatch),
    "retained-cancel": (gettext_lazy("Cancel shipment"), ReasonForm, outbound.cancel),
    "retained-receipt": (gettext_lazy("Record receipt"), ReceiptForm, outbound.receive),
    "retained-resolve": (gettext_lazy("Resolve follow-up"), ReasonForm, outbound.resolve),
}


def _context(request, study_id, pk):
    actor, study = _study(request, study_id, RECEIVE_ROLES)
    name = request.resolver_match.url_name
    title, form_class, service = ACTIONS[name]
    posting = request.method == "POST"
    form = form_class(request.POST if posting else None)
    shipment = None
    if service is outbound.pack:
        instruction = get_object_or_404(
            study.disposition_instructions,
            pk=pk,
            action__in=(Action.SHIP, Action.RETURN),
            approval__isnull=False,
        )
        if instruction.action == Action.SHIP:
            del form.fields["site_code"]
        back = reverse("disposition-detail", args=[study.pk, pk])
        target = {"instruction_id": pk}
    else:
        shipment = get_object_or_404(shipments_for(study), pk=pk)
        instruction = shipment.instruction
        if not posting:
            sent = getattr(shipment, "dispatch", None)
            receipt = getattr(sent, "receipt", None)
            if service in (outbound.cancel, outbound.dispatch) and not shipment.packing:
                raise Http404
            if service is outbound.receive and (not sent or receipt):
                raise Http404
            if service is outbound.resolve and not (receipt and receipt.needs_follow_up):
                raise Http404
        back = reverse("retained-shipment", args=[study.pk, pk])
        target = {"shipment_id": pk}
    return (
        service,
        target,
        dict(
            form=form,
            study=study,
            page_title=title,
            instruction=instruction,
            shipment=shipment,
            cancel_url=back,
            action=name,
        ),
    )


def _render(request, context):
    access.note(request, AccessKind.RECORD, target=context["shipment"] or context["instruction"])
    return render(request, "specimens/retained_form.html", context)


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, study_id, pk):
    with one_reading():
        service, target, context = _context(request, study_id, pk)
        form = context["form"]
        if not form.is_valid():
            return _render(request, context)
    values = form.cleaned_data.copy()
    values.pop("confirm", None)
    try:
        record = service(actor=request.user, study_id=study_id, **target, **values)
    except ValidationError as exc:
        with one_reading():
            fresh = _context(request, study_id, pk)[2]
            if hasattr(exc, "message_dict"):
                for key, errors in exc.message_dict.items():
                    form.add_error(key if key in form.fields else None, errors)
            else:
                form.add_error(None, exc)
            fresh["form"] = form
            return _render(request, fresh)
    messages.success(request, _("Record saved."))
    return redirect("retained-shipment", study_id, record.pk if service is outbound.pack else pk)
