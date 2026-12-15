"""Visit progress across the studies already scoped to the current laboratory account."""

from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from specimens.models import Shipment, Specimen

from .models import Requirement, Visit


def visit_queue(studies):
    # Count requirements separately, avoiding a product of requirements and received lines.
    # A planned container can have multiple queries. Count its requirement once even then.
    planned = (
        Requirement.objects.filter(plan_id=OuterRef("plan_id"))
        .order_by()
        .values("plan_id")
        .annotate(total=Count("pk"))
        .values("total")
    )
    received = Q(
        specimens__received_at__isnull=False,
        specimens__parent__isnull=True,
        specimens__requirement__isnull=False,
    )
    accepted = received & Q(specimens__status=Specimen.Status.ACCEPTED)
    return (
        Visit.objects.filter(participant__study__in=studies)
        .select_related("participant__study", "participant__site__client", "plan__protocol")
        .annotate(
            dispatched=Exists(Shipment.objects.filter(visit_id=OuterRef("pk"))),
            expected=Coalesce(Subquery(planned), 0),
            received=Count("specimens__requirement", filter=received, distinct=True),
            accepted=Count("specimens__requirement", filter=accepted, distinct=True),
            open_count=Count(
                "specimens__discrepancies",
                filter=Q(specimens__discrepancies__resolved_at__isnull=True),
            ),
        )
    )
