"""Staff and site views of the same dispatch and immutable receipt."""

from datetime import timedelta
from functools import partial

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Count, Exists, OuterRef, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.timezone import now
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_role
from clients.portal import client_required
from core import access
from core.concurrency import check_original_state, one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from studies.actions import staff_form
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.models import StudySite
from studies.views import study_read

from . import shipments
from .models import ShipmentItem, ShipmentOutcome
from .permissions import RECEIVERS
from .shipment_forms import (
    STATES,
    DestinationForm,
    IncomingFilter,
    ReceiptForm,
    ResolutionForm,
    SendForm,
    ShipmentFilter,
)

COLUMNS = {
    "shipment": "pk",
    "status": "state",
    "study": "study_site__study__code",
    "site": "study_site__site__name",
    "sent": "dispatched_at",
    "count": "kit_count",
}
PRIVACY = gettext_lazy("Leave out personal details and participant codes.")


def _records(queryset):
    problems = ShipmentItem.objects.filter(
        shipment_id=OuterRef("pk"),
        outcome__state__in=(ShipmentOutcome.State.DAMAGED, ShipmentOutcome.State.MISSING),
    )
    return queryset.select_related("study_site__study", "study_site__site", "receipt").annotate(
        state=Case(
            When(receipt__isnull=True, then=Value("sent")),
            When(Exists(problems), then=Value("problems")),
            default=Value("confirmed"),
        ),
        unresolved=Exists(problems.filter(resolution__isnull=True)),
    )


def _interval():
    # Treat extremely large settings as no practical deadline.
    return timedelta(days=min(settings.KIT_CONFIRMATION_DAYS, 999999999))


def _describe(record):
    record.status = STATES[record.state]
    record.due = None
    if record.state == "sent":
        try:
            record.due = record.dispatched_at + _interval()
        except OverflowError:
            pass
    return record


def _list(request, records, *, studies=None):
    portal = studies is None
    rows = _records(records)
    try:
        cutoff = now() - _interval()
        overdue = rows.filter(receipt__isnull=True, dispatched_at__lt=cutoff)
    except OverflowError:
        overdue = rows.none()

    def refine(qs, data):
        match data["status"]:
            case "overdue":
                return qs.filter(pk__in=overdue.values("pk"))
            case "open":
                return qs.filter(unresolved=True)
            case "":
                return qs
            case state:
                return qs.filter(state=state)

    return list_response(
        request,
        queryset=rows.annotate(kit_count=Count("items")),
        columns=COLUMNS,
        default_sort="-sent",
        form_class=IncomingFilter if portal else partial(ShipmentFilter, studies=studies),
        search_fields=("study_site__study__code", "study_site__code", "study_site__site__name"),
        filter_fields={} if portal else {"study": "study_site__study", "site": "study_site__site"},
        refine=refine,
        prepare_page=lambda rows: [_describe(row) for row in rows],
        template="kits/shipments.html",
        title=_("Incoming kits") if portal else _("Kit shipments"),
        placeholder=_("Study code, site code or site name"),
        inline=("status",) if portal else ("status", "study", "site"),
        extra={
            "portal": portal,
            "layout": "layouts/portal.html" if portal else "base.html",
            "detail_route": "portal-kit-shipment" if portal else "kit-shipment",
            "overdue": None if portal else overdue.count(),
        },
    )


@study_read
def overview(request, studies):
    require_role(request.user, *RECEIVERS)
    return _list(request, shipments.staff_shipments(request.user), studies=studies)


@transaction.non_atomic_requests
@client_required
@require_safe
@one_reading()
def incoming(request):
    return _list(request, shipments.portal_shipments(reading_account(request)))


def _detail(request, records, pk, *, portal):
    rows = _records(records)
    items = ShipmentItem.objects.select_related("kit__batch__definition", "outcome", "discard")
    if not portal:
        rows = rows.select_related("sender", "receipt__confirmed_by")
        items = items.select_related("resolution__actor")
    shipment = _describe(get_object_or_404(rows, pk=pk))
    back = reverse(
        "portal-kits" if portal else "kit-shipments",
        query=return_list_params(request, IncomingFilter if portal else ShipmentFilter),
    )
    access.note(request, AccessKind.RECORD, target=shipment)
    return render(
        request,
        "kits/shipment.html",
        {
            "layout": "layouts/portal.html" if portal else "base.html",
            "page_title": _("Kit shipment %(number)s") % {"number": pk},
            "portal": portal,
            "shipment": shipment,
            "items": items.filter(shipment=shipment),
            "locked": is_locked(shipment.study_site.study_id),
            "back": back,
        },
    )


@study_read
def detail(request, studies, pk):
    require_role(request.user, *RECEIVERS)
    return _detail(request, shipments.staff_shipments(request.user), pk, portal=False)


@transaction.non_atomic_requests
@client_required
@require_safe
@one_reading()
def portal_detail(request, pk):
    return _detail(request, shipments.portal_shipments(reading_account(request)), pk, portal=True)


@staff_form(RECEIVERS)
def send(request, studies, data):
    user = request.user
    back = reverse("kit-shipments")
    # On submit, distinguish destinations that changed from those outside the
    # reader's assignment. Preserve the submitted text if closeout won the race.
    sites = (
        shipments.destinations(user)
        if data is None
        else StudySite.objects.filter(study__in=studies).select_related("study", "site__client")
    )
    choice = DestinationForm(
        request.GET if "site" in request.GET or data is not None else None, sites
    )
    context = {"page_title": _("Send kits"), "cancel_url": back, "form": choice}
    if not choice.is_valid():
        return render(request, "kits/send.html", context)
    link = choice.cleaned_data["site"]
    destination = shipments.address(link.site)
    if not destination and data is None:
        choice.add_error("site", _("Record the site address before sending kits."))
        return render(request, "kits/send.html", context)

    form = SendForm(data, user, link)
    if is_locked(link.study_id):
        return locked_form(request, form, back, target=link)
    if form.is_valid():
        values = form.cleaned_data
        try:
            check_original_state(link.site, values["original_state"])
            shipment = shipments.dispatch(
                user,
                link,
                kits=list(values["kits"]),
                reference=values["reference"],
                dispatched_at=values["dispatched_at"],
                expected_address=destination,
            )
        except StudyLocked:
            return locked_form(request, form, back, target=link)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("kit-shipment", shipment.pk)
    access.note(request, AccessKind.RECORD, target=link)
    context.update(form=form, link=link, destination=destination, note=PRIVACY)
    return render(request, "kits/send.html", context)


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request, pk):
    with one_reading():
        user = reading_account(request)
        shipment = get_object_or_404(
            shipments.portal_shipments(user).select_related("study_site", "receipt"), pk=pk
        )
        back = reverse("portal-kit-shipment", args=[pk])
        if hasattr(shipment, "receipt"):
            messages.info(request, _("This shipment has already been confirmed."))
            return redirect(back)
        form = ReceiptForm(
            request.POST if request.method == "POST" else None,
            list(shipment.items.select_related("kit")),
        )
        if is_locked(shipment.study_site.study_id):
            return locked_form(request, form, back, target=shipment)
    if form.is_valid():
        try:
            shipments.confirm(
                user,
                shipment,
                received_on=form.cleaned_data["received_on"],
                outcomes=form.cleaned_data["outcomes"],
            )
        except StudyLocked:
            return locked_form(request, form, back, target=shipment)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect(back)
    access.note(request, AccessKind.RECORD, target=shipment)
    return render(
        request,
        "kits/confirm.html",
        {
            "page_title": _("Confirm receipt"),
            "shipment": shipment,
            "cancel_url": back,
            "form": form,
            "note": PRIVACY,
        },
    )


@staff_form(RECEIVERS)
def resolve(request, studies, data, pk):
    item = get_object_or_404(
        ShipmentItem.objects.select_related("shipment__study_site", "kit", "outcome", "resolution"),
        pk=pk,
        shipment__in=shipments.staff_shipments(request.user),
        outcome__state__in=(ShipmentOutcome.State.MISSING, ShipmentOutcome.State.DAMAGED),
    )
    back = reverse("kit-shipment", args=[item.shipment_id])
    if hasattr(item, "resolution"):
        messages.info(request, _("This problem has already been resolved."))
        return redirect(back)
    form = ResolutionForm(data)
    if is_locked(item.shipment.study_site.study_id):
        return locked_form(request, form, back, target=item.shipment)
    if form.is_valid():
        try:
            shipments.resolve(request.user, item, reason=form.cleaned_data["reason"])
        except StudyLocked:
            return locked_form(request, form, back, target=item.shipment)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect(back)
    access.note(request, AccessKind.RECORD, target=item.shipment)
    return render(
        request,
        "kits/resolve.html",
        {
            "page_title": _("Resolve problem"),
            "item": item,
            "cancel_url": back,
            "form": form,
            "note": PRIVACY,
        },
    )
