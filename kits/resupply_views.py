"""Staff and portal views of site stock and attributable resupply requests."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import has_role, require_role
from clients.portal import client_required
from core import access
from core.concurrency import check_original_state, one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.actions import staff_form
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.permissions import MANAGERS
from studies.views import study_read

from . import resupply, shipments, stock
from .models import KitDefinition, ShipmentItem
from .permissions import READERS, RECEIVERS
from .resupply_forms import DiscardForm, MinimumForm, ReasonForm, RequestForm, StockFilter
from .shipment_forms import SendForm
from .shipment_views import PRIVACY


def _layout(portal):
    return "layouts/portal.html" if portal else "base.html"


def _list(request, *, portal):
    def refine(rows, data):
        if data["stock"] == "short":
            return rows.filter(shortage=True)
        if data["stock"] == "open":
            return rows.filter(open_requests__gt=0)
        return rows

    return list_response(
        request,
        queryset=stock.rows(request.user, portal=portal),
        columns={
            "kit": "kit_code",
            "site": "code",
            "study": "study__code",
            "requests": "open_requests",
            "usable": "usable",
            "minimum": "minimum",
            "visits": "coming",
            "expiring": "expiring",
            "used": "used",
            "discarded": "discarded",
        },
        default_sort="-requests",
        row_key=("pk", "definition_id"),
        form_class=StockFilter,
        search_fields=("study__code", "code", "site__name", "kit_code"),
        filter_fields={},
        refine=refine,
        template="kits/resupply.html",
        title=_("Kit resupply"),
        placeholder=_("Study, site or kit code"),
        inline=("stock",),
        extra={
            "layout": _layout(portal),
            "detail_route": "portal-kit-stock" if portal else "kit-stock",
        },
    )


@study_read
def overview(request, studies):
    return _list(request, portal=False)


@transaction.non_atomic_requests
@client_required
@require_safe
@one_reading()
def portal_overview(request):
    reading_account(request)
    return _list(request, portal=True)


def _stock_url(link, version, portal):
    return reverse("portal-kit-stock" if portal else "kit-stock", args=[link.pk, version])


def _detail(request, data, site, version, *, portal):
    user = request.user
    row = get_object_or_404(stock.rows(user, portal=portal), pk=site, definition_id=version)
    orders = resupply.orders(user, portal=portal).filter(study_site=row, definition_id=version)
    if data is not None:
        if not portal:
            require_role(user, *RECEIVERS)
        order = get_object_or_404(orders, pk=whole_number(data.get("order")))
        try:
            if portal:
                resupply.cancel(user, order)
            else:
                resupply.accept(user, order)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        return redirect(_stock_url(row, version, portal))

    orders = orders.order_by("-requested_at", "-pk")
    for order in orders:
        order.status = resupply.State(order.state).label
        order.is_open = order.state in resupply.OPEN
    access.note(request, AccessKind.RECORD, target=row)
    return render(
        request,
        "kits/stock.html",
        {
            "layout": _layout(portal),
            "page_title": _("Site kit stock"),
            "row": row,
            "back": reverse(
                "portal-kit-resupply" if portal else "kit-resupply",
                query=return_list_params(request, StockFilter),
            ),
            "orders": orders,
            "portal": portal,
            "locked": is_locked(row.study_id),
            "manage": has_role(user, *MANAGERS),
            "receive": has_role(user, *RECEIVERS),
            "shipment_route": "portal-kit-shipment" if portal else "kit-shipment",
        },
    )


@staff_form(READERS)
def detail(request, studies, data, site, version):
    return _detail(request, data, site, version, portal=False)


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def portal_detail(request, site, version):
    if request.method == "POST":
        reading_account(request)
        return _detail(request, request.POST, site, version, portal=True)
    with one_reading():
        reading_account(request)
        return _detail(request, None, site, version, portal=True)


def _show(
    request, link, definition, form, title, save, *, order=None, destination=None, destructive=False
):
    portal = request.user.client_id is not None
    back = _stock_url(link, definition.pk, portal)
    if is_locked(link.study_id):
        return locked_form(request, form, back, target=link)
    if form.is_valid():
        try:
            shipment = save(**form.cleaned_data)
        except StudyLocked:
            return locked_form(request, form, back, target=link)
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for name, errors in error.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, error)
        else:
            if shipment:
                return redirect("kit-shipment", shipment.pk)
            messages.success(request, _("Changes saved."))
            return redirect(back)
    access.note(request, AccessKind.RECORD, target=order or link)
    return render(
        request,
        "kits/resupply_form.html",
        {
            "layout": _layout(portal),
            "link": link,
            "definition": definition,
            "order": order,
            "cancel_url": back,
            "page_title": title,
            "form": form,
            "note": PRIVACY,
            "destination": destination,
            "destructive": destructive,
        },
    )


@staff_form(MANAGERS)
def minimum(request, studies, data, site, version):
    link = get_object_or_404(stock.rows(request.user), pk=site, definition_id=version)
    definition = get_object_or_404(
        KitDefinition, pk=version, study=link.study, state=KitDefinition.State.APPROVED
    )
    form = MinimumForm(data, initial={"quantity": link.minimum, "expected_id": link.minimum_id})

    def save(**values):
        resupply.set_minimum(request.user, link, definition, **values)

    return _show(request, link, definition, form, _("Set minimum"), save)


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def portal_action(request, site, version):
    discard = request.resolver_match.url_name == "portal-kit-discard"
    data = request.POST if request.method == "POST" else None
    with one_reading():
        user = reading_account(request)
        link = get_object_or_404(stock.rows(user, portal=True), pk=site, definition_id=version)
        definition = get_object_or_404(KitDefinition, pk=version, study=link.study)
        if discard:
            form = DiscardForm(data)
            title = _("Record discard")
        else:
            if definition.state != KitDefinition.State.APPROVED:
                raise Http404
            form = RequestForm(data)
            title = _("Request kits")

    def save(**values):
        if discard:
            item = (
                ShipmentItem.objects.filter(
                    shipment__in=shipments.portal_shipments(user),
                    shipment__study_site=link,
                    kit__batch__definition=definition,
                    kit__code=values.pop("code").upper(),
                )
                .select_related("shipment")
                .first()
            )
            if item is None:
                raise ValidationError({"code": _("Check the kit code, site and version.")})
            resupply.discard(user, item, **values)
        else:
            resupply.request_kits(user, link, definition, **values)

    return _show(request, link, definition, form, title, save, destructive=discard)


@staff_form(RECEIVERS)
def process(request, studies, data, pk):
    user = request.user
    order = get_object_or_404(
        resupply.orders(user, portal=False).select_related(
            "study_site__study", "study_site__site", "definition"
        ),
        pk=pk,
    )
    link = order.study_site
    decline = request.resolver_match.url_name == "kit-decline"
    if data is None and (
        order.state not in resupply.OPEN
        or (
            not decline
            and (
                order.state != resupply.State.ACCEPTED
                or order.definition.state != KitDefinition.State.APPROVED
            )
        )
    ):
        return redirect(_stock_url(link, order.definition_id, False))
    destination = None if decline else shipments.address(link.site)
    form = (
        ReasonForm(data)
        if decline
        else SendForm(data, user, link, definition_id=order.definition_id)
    )

    def save(**values):
        if decline:
            resupply.decline(user, order, **values)
            return None
        check_original_state(link.site, values.pop("original_state"))
        return resupply.send(user, order, expected_address=destination, **values)

    return _show(
        request,
        link,
        order.definition,
        form,
        _("Decline request") if decline else _("Send kits"),
        save,
        order=order,
        destination=destination,
        destructive=decline,
    )
