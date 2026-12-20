"""Live stock per study site and kit version, including sites with no shipments."""

from datetime import timedelta

from django.db.models import Case, Count, Exists, F, OuterRef, Q, Subquery, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from studies.models import Visit

from . import resupply, shipments
from .models import AssembledKit, KitDefinition, KitMinimum, ShipmentOutcome, kit_used


def _count(queryset, group):
    # Each correlated queryset is restricted to one group. Count independently
    # so that adding visits or requests never multiplies kit counts.
    counts = queryset.order_by().values(group).annotate(n=Count("pk"))
    return Coalesce(Subquery(counts.values("n")), 0)


def rows(user, *, portal=False):
    today = timezone.localdate()
    end = today + timedelta(days=30)
    pair = {"study_site_id": OuterRef("pk"), "definition_id": OuterRef("definition_id")}
    minimum = KitMinimum.objects.filter(**pair).order_by("-pk")
    requests = resupply.orders(user, portal=portal).filter(**pair)
    sent = AssembledKit.objects.filter(
        shipment_item__shipment__study_site_id=OuterRef("pk"),
        batch__definition_id=OuterRef("definition_id"),
    )
    available = shipments.usable_kits().filter(
        shipment_item__shipment__study_site_id=OuterRef("pk"),
        batch__definition_id=OuterRef("definition_id"),
        shipment_item__outcome__state=ShipmentOutcome.State.RECEIVED,
        shipment_item__discard__isnull=True,
    )
    visits = Visit.objects.filter(
        participant__site_id=OuterRef("site_id"),
        participant__study_id=OuterRef("study_id"),
        plan_id=OuterRef("plan_id"),
        status=Visit.Status.SCHEDULED,
        scheduled_on__gte=today,
        scheduled_on__lt=end,
        shipment__isnull=True,
        specimens__isnull=True,
    )
    return (
        resupply.sites(user, portal=portal)
        .select_related("study", "site")
        .annotate(
            definition_id=F("study__kitdefinition__pk"),
            kit_code=F("study__kitdefinition__code"),
            version=F("study__kitdefinition__version"),
            plan_id=F("study__kitdefinition__plan_id"),
            kit_state=F("study__kitdefinition__state"),
        )
        .filter(
            Q(kit_state=KitDefinition.State.APPROVED)
            | (Q(kit_state=KitDefinition.State.RETIRED) & (Exists(sent) | Exists(requests)))
        )
        .annotate(
            minimum_id=Subquery(minimum.values("pk")[:1]),
            minimum=Coalesce(Subquery(minimum.values("quantity")[:1]), 0),
            usable=_count(available, "batch__definition_id"),
            expiring=_count(available.filter(batch__expiry__lte=end), "batch__definition_id"),
            used=_count(sent.filter(kit_used()), "batch__definition_id"),
            discarded=_count(
                sent.filter(shipment_item__discard__isnull=False), "batch__definition_id"
            ),
            coming=Case(
                When(kit_state=KitDefinition.State.APPROVED, then=_count(visits, "plan_id")),
                default=0,
            ),
            open_requests=_count(requests.filter(state__in=resupply.OPEN), "definition_id"),
        )
        .annotate(
            shortage=Q(kit_state=KitDefinition.State.APPROVED)
            & (Q(usable__lt=F("minimum")) | Q(usable__lt=F("coming")))
        )
    )
