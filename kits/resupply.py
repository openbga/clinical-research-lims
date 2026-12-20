"""Site stock decisions and requests share the study lock with kit use and dispatch."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.acting import hold_actor, holding
from accounts.roles import require_role
from clients.portal import portal_sites
from core.audit import record_event, snapshot
from studies.locking import begin_change
from studies.models import Study, StudySite
from studies.permissions import MANAGERS, lock_study_scope, staff_studies
from studies.services import active_site

from . import shipments
from .models import (
    AssembledKit,
    KitDefinition,
    KitDiscard,
    KitMinimum,
    ResupplyEvent,
    ResupplyRequest,
    ShipmentItem,
    ShipmentOutcome,
    kit_used,
)
from .permissions import READERS, RECEIVERS
from .services import _reason

State = ResupplyEvent.State
OPEN = (State.REQUESTED, State.ACCEPTED)


def sites(user, *, portal):
    rows = StudySite.objects.filter(
        is_active=True, site__is_active=True, site__client__is_active=True
    )
    if portal:
        return rows.filter(site__in=portal_sites(user))
    require_role(user, *READERS)
    return rows.filter(study__in=staff_studies(user))


def orders(user, *, portal):
    rows = ResupplyRequest.objects.filter(study_site__in=sites(user, portal=portal))
    if portal:
        rows = rows.filter(requested_by=user)
    latest = ResupplyEvent.objects.filter(order_id=OuterRef("pk")).order_by("-pk")
    return rows.annotate(
        state=Subquery(latest.values("state")[:1]),
        reason=Subquery(latest.values("reason")[:1]),
        shipment_id=Subquery(latest.values("shipment_id")[:1]),
    )


def _locked_site(actor, link_id, *, roles=None):
    """Recheck scope after both study and directory changes have settled."""
    if actor is None:
        raise PermissionDenied
    visible = sites(actor, portal=roles is None).filter(pk=link_id)
    link = visible.first()
    if link is None:
        raise PermissionDenied
    if roles is None:
        Study.objects.select_for_update().get(pk=link.study_id)
    else:
        lock_study_scope(actor, link.study_id, *roles)
    active_site(link.site_id, no_key=True)
    if not visible.filter(study_id=link.study_id, site_id=link.site_id).exists():
        raise PermissionDenied
    return link


def _approved(link, definition):
    if not KitDefinition.objects.filter(
        pk=definition.pk, study_id=link.study_id, state=KitDefinition.State.APPROVED
    ).exists():
        raise ValidationError(_("Choose an approved kit for this study."))


@transaction.atomic
def set_minimum(actor, link, definition, *, quantity, expected_id, reason):
    actor = hold_actor(actor)
    link = _locked_site(actor, link.pk, roles=MANAGERS)
    begin_change(link.study_id)
    _approved(link, definition)
    previous = KitMinimum.objects.filter(study_site=link, definition=definition).last()
    if expected_id != (previous.pk if previous else None):
        raise ValidationError(_("The minimum changed. Reload and check the current minimum."))
    if type(quantity) is not int or not 0 <= quantity <= 2**31 - 1:
        raise ValidationError(_("Enter a whole number of kits, zero or more."))
    if previous and previous.quantity == quantity:
        raise ValidationError(_("Enter a different quantity."))
    minimum = KitMinimum.objects.create(
        study_site=link,
        definition=definition,
        quantity=quantity,
        actor=actor,
        reason=_reason(reason),
    )
    record_event(
        actor=actor,
        obj=minimum,
        action="kit.minimum",
        before=snapshot(previous) if previous else None,
        after=snapshot(minimum),
        reason=minimum.reason,
    )
    return minimum


@transaction.atomic
def discard(actor, item, *, kind, reason):
    actor = hold_actor(actor)
    link = _locked_site(actor, item.shipment.study_site_id)
    begin_change(link.study_id)
    current = ShipmentItem.objects.filter(pk=item.pk, shipment__study_site=link)
    if not current.exists():
        raise PermissionDenied
    if not AssembledKit.objects.filter(
        ~kit_used(),
        shipment_item__in=current,
        shipment_item__outcome__state=ShipmentOutcome.State.RECEIVED,
        shipment_item__discard__isnull=True,
    ).exists():
        raise ValidationError(_("Only an unused kit received at this site can be discarded."))
    if kind not in KitDiscard.Kind.values:
        raise ValidationError(_("Choose why the kit was discarded."))
    row = KitDiscard.objects.create(item=item, actor=actor, kind=kind, reason=_reason(reason))
    record_event(
        actor=actor, obj=row, action="kit.discarded", after=snapshot(row), reason=row.reason
    )
    return row


def _event(actor, order, state, *, reason="", shipment=None):
    event = ResupplyEvent.objects.create(
        order=order, actor=actor, state=state, reason=reason, shipment=shipment
    )
    record_event(
        actor=actor,
        obj=order,
        action=f"kit.resupply_{state}",
        after={**snapshot(order), "event": snapshot(event)},
        reason=reason,
    )
    return event


@transaction.atomic
def request_kits(actor, link, definition, *, quantity, needed_by, note):
    actor = hold_actor(actor)
    link = _locked_site(actor, link.pk)
    begin_change(link.study_id)
    _approved(link, definition)
    if type(quantity) is not int or not 1 <= quantity <= 2**31 - 1:
        raise ValidationError(_("Enter a positive whole number of kits."))
    limit = shipments.shipment_limit()
    if limit is not None and quantity > limit:
        raise ValidationError(_("Request at most %(limit)s kits at a time.") % {"limit": limit})
    if type(needed_by) is not date or needed_by < timezone.localdate():
        raise ValidationError(_("Choose today or a later date."))
    if len(note.strip()) > 500:
        raise ValidationError(_("Keep the note to 500 characters."))
    order = ResupplyRequest.objects.create(
        study_site=link,
        definition=definition,
        quantity=quantity,
        needed_by=needed_by,
        note=note.strip(),
        requested_by=actor,
    )
    _event(actor, order, State.REQUESTED)
    return order


def _open_order(actor, order, *, portal=False):
    link = _locked_site(actor, order.study_site_id, roles=None if portal else RECEIVERS)
    current = (
        orders(actor, portal=portal)
        .filter(pk=order.pk, study_site=link)
        .select_related("study_site", "definition")
        .first()
    )
    if current is None:
        raise PermissionDenied
    if current.state not in OPEN:
        raise ValidationError(_("This request is no longer open."))
    return current


@transaction.atomic
def accept(actor, order):
    actor = hold_actor(actor)
    current = _open_order(actor, order)
    begin_change(current.study_site.study_id)
    if current.state != State.REQUESTED:
        raise ValidationError(_("This request has already been accepted."))
    _approved(current.study_site, current.definition)
    return _event(actor, current, State.ACCEPTED)


@transaction.atomic
def decline(actor, order, *, reason):
    actor = hold_actor(actor)
    current = _open_order(actor, order)
    begin_change(current.study_site.study_id)
    return _event(actor, current, State.DECLINED, reason=_reason(reason))


@transaction.atomic
def cancel(actor, order):
    actor = hold_actor(actor)
    current = _open_order(actor, order, portal=True)
    begin_change(current.study_site.study_id)
    return _event(actor, current, State.CANCELLED)


@transaction.atomic
def send(actor, order, *, kits, reference, dispatched_at, expected_address):
    # Dispatch rechecks the lots and open study, and advances the study activity counter.
    with holding(actor) as actor:
        current = _open_order(actor, order)
        if current.state != State.ACCEPTED:
            raise ValidationError(_("Accept this request before sending kits."))
        ids = [kit.pk for kit in kits]
        selected = AssembledKit.objects.filter(pk__in=ids, batch__definition=current.definition)
        if len(ids) != current.quantity or selected.count() != current.quantity:
            raise ValidationError(_("Choose the requested number of kits of this version."))
        shipment = shipments.dispatch(
            actor,
            current.study_site,
            kits=kits,
            reference=reference,
            dispatched_at=dispatched_at,
            expected_address=expected_address,
        )
        accepted = current.events.get(state=State.ACCEPTED)
        if dispatched_at < accepted.recorded_at.replace(second=0, microsecond=0):
            raise ValidationError(_("Dispatch cannot precede acceptance of the request."))
        _event(actor, current, State.SENT, shipment=shipment)
        return shipment
