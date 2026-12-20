"""Dispatch, site confirmation and problem resolution only append records."""

from datetime import date, datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from accounts.roles import require_role
from clients.portal import portal_sites
from core.audit import record_event, snapshot
from studies.locking import begin_change, with_lock_state
from studies.models import Study, StudySite
from studies.permissions import lock_study, staff_studies
from studies.services import active_site

from . import shipment_notices
from .models import (
    AssembledKit,
    BatchLot,
    KitDefinition,
    Lot,
    Shipment,
    ShipmentItem,
    ShipmentOutcome,
    ShipmentReceipt,
    ShipmentResolution,
    kit_used,
)
from .permissions import RECEIVERS
from .services import _reason


def staff_shipments(user):
    require_role(user, *RECEIVERS)
    return Shipment.objects.filter(study_site__study__in=staff_studies(user))


def portal_shipments(user):
    return Shipment.objects.filter(
        study_site__is_active=True,
        study_site__site__in=portal_sites(user).filter(client__is_active=True),
    )


def _open_studies(user):
    require_role(user, *RECEIVERS)
    return with_lock_state(staff_studies(user)).filter(locked=False)


def destinations(user):
    return StudySite.objects.filter(
        study__in=_open_studies(user),
        is_active=True,
        site__is_active=True,
        site__client__is_active=True,
    ).select_related("study", "site__client")


def address(site):
    return ", ".join(
        part.strip()
        for part in (
            site.address_line1,
            site.address_line2,
            site.city,
            site.region,
            site.postal_code,
            site.country,
        )
        if part.strip()
    )


def usable_kits():
    # Assembly has already consumed the material. Its remaining quantity is irrelevant.
    # A changed lot number or expiry would make the issued labels unreliable.
    blocked = BatchLot.objects.filter(batch_id=OuterRef("batch_id")).exclude(
        Q(expiry__isnull=True, lot__expiry__isnull=True)
        | Q(expiry=F("lot__expiry"), expiry__gt=timezone.localdate()),
        number=F("lot__number"),
        lot__state=Lot.State.AVAILABLE,
    )
    return AssembledKit.objects.filter(
        ~Exists(blocked),
        ~kit_used(),
        batch__definition__state=KitDefinition.State.APPROVED,
        batch__review__accepted=True,
    )


def _stock():
    return usable_kits().filter(shipment_item__isnull=True)


def available_kits(user):
    return _stock().filter(batch__definition__study__in=_open_studies(user))


def shipment_limit():
    # Each receipt submits a date and CSRF token plus a state and note per kit.
    limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    return (limit - 2) // 2 if limit is not None else None


def _checked_kits(study, kits, dispatched_at):
    ids = [kit.pk for kit in kits]
    limit = shipment_limit()
    if not ids or len(set(ids)) != len(ids):
        raise ValidationError(_("Choose at least one kit and include each kit only once."))
    if limit is not None and len(ids) > limit:
        raise ValidationError(_("Send at most %(limit)s kits at a time.") % {"limit": limit})

    # Study writes serialize on its row. A lot can change outside the study, so lock
    # every lot in the same order as assembly, then read eligibility again.
    components = BatchLot.objects.filter(batch__kits__pk__in=ids, batch__definition__study=study)
    list(Lot.objects.select_for_update().filter(pk__in=components.values("lot")).order_by("pk"))
    selected = list(
        _stock().filter(pk__in=ids, batch__definition__study=study).select_related("batch__review")
    )
    if len(selected) != len(ids):
        raise ValidationError(_("A kit is no longer available. Check the stock and select again."))
    # The form records local time to the minute.
    if any(
        dispatched_at < kit.batch.review.reviewed_at.replace(second=0, microsecond=0)
        for kit in selected
    ):
        raise ValidationError(_("Dispatch cannot precede the batch check."))
    return selected


@transaction.atomic
def dispatch(actor, study_site, *, kits, reference, dispatched_at, expected_address):
    actor = hold_actor(actor)
    study = lock_study(actor, study_site.study_id, *RECEIVERS)
    link = study.study_sites.filter(pk=study_site.pk, is_active=True).first()
    if not link:
        raise ValidationError(_("Choose an active study site."))
    # Block address and status edits, but allow a concurrent portal grant to
    # reference this site while our notice references the grant's account.
    link.site = active_site(link.site_id, no_key=True)
    destination = address(link.site)
    if not destination or destination != expected_address:
        raise ValidationError(_("Check the site address and reload the form."))
    if not reference.strip() or len(reference.strip()) > 120:
        raise ValidationError(_("Enter a courier reference of up to 120 characters."))
    if (
        not isinstance(dispatched_at, datetime)
        or timezone.is_naive(dispatched_at)
        or dispatched_at > timezone.now()
    ):
        raise ValidationError(_("Enter a dispatch time that is not in the future."))
    selected = _checked_kits(study, kits, dispatched_at)
    shipment = Shipment.objects.create(
        sender=actor,
        study_site=link,
        reference=reference.strip(),
        dispatched_at=dispatched_at,
        destination=destination,
    )
    items = ShipmentItem.objects.bulk_create(
        ShipmentItem(shipment=shipment, kit=kit) for kit in selected
    )
    record_event(
        actor=actor,
        action="kit.sent",
        obj=shipment,
        after={**snapshot(shipment), "items": [snapshot(item) for item in items]},
    )
    shipment_notices.enqueue(shipment)
    return shipment


@transaction.atomic
def confirm(actor, shipment, *, received_on, outcomes):
    actor = hold_actor(actor)
    if actor is None or not actor.is_active or actor.client_id is None:
        raise PermissionDenied
    current = portal_shipments(actor).filter(pk=shipment.pk).select_related("study_site").first()
    if current is None:
        raise PermissionDenied
    study_id = current.study_site.study_id
    Study.objects.select_for_update().get(pk=study_id)
    active_site(current.study_site.site_id)
    if not portal_shipments(actor).filter(pk=current.pk).exists():
        raise PermissionDenied
    begin_change(study_id)
    if hasattr(current, "receipt"):
        raise ValidationError(_("This shipment has already been confirmed."))
    if (
        type(received_on) is not date
        or not timezone.localdate(current.dispatched_at) <= received_on <= timezone.localdate()
    ):
        raise ValidationError(_("Enter a receipt date from the dispatch date through today."))
    items = list(current.items.all())
    if not items or set(outcomes) != {item.pk for item in items}:
        raise ValidationError(_("Record an outcome for each kit in this shipment."))
    rows = []
    for item in items:
        state, note = outcomes[item.pk]
        note = note.strip()
        if state not in ShipmentOutcome.State.values or len(note) > 500:
            raise ValidationError(_("Check each outcome and keep notes to 500 characters."))
        if state != ShipmentOutcome.State.RECEIVED and not note:
            raise ValidationError(_("Enter a note for each missing or damaged kit."))
        rows.append(ShipmentOutcome(item=item, state=state, note=note))
    receipt = ShipmentReceipt.objects.create(
        shipment=current, confirmed_by=actor, received_on=received_on
    )
    ShipmentOutcome.objects.bulk_create(rows)
    record_event(
        actor=actor,
        action="kit.confirmed",
        obj=current,
        after={**snapshot(receipt), "outcomes": [snapshot(row) for row in rows]},
    )
    return receipt


@transaction.atomic
def resolve(actor, item, *, reason):
    actor = hold_actor(actor)
    study = lock_study(actor, item.shipment.study_site.study_id, *RECEIVERS)
    current = (
        ShipmentItem.objects.filter(pk=item.pk, shipment__study_site__study=study)
        .select_related("shipment", "outcome", "resolution")
        .first()
    )
    if current is None:
        raise PermissionDenied
    if (
        not hasattr(current, "outcome")
        or current.outcome.state == ShipmentOutcome.State.RECEIVED
        or hasattr(current, "resolution")
    ):
        raise ValidationError(_("This kit has no open problem."))
    resolution = ShipmentResolution.objects.create(
        item=current, actor=actor, reason=_reason(reason)
    )
    record_event(
        actor=actor,
        action="kit.resolved",
        obj=current.shipment,
        after=snapshot(resolution),
        reason=resolution.reason,
    )
    return resolution
