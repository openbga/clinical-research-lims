"""Visit queues for the client portal. Never start from an unscoped study record."""

from django.db.models import Case, Exists, F, OuterRef, Q, Value, When

from specimens.selectors import portal_discrepancies
from studies.models import Visit
from studies.permissions import portal_visits


def visits_for(user):
    unanswered = portal_discrepancies(user).filter(
        specimen__visit_id=OuterRef("pk"), answered_at__isnull=True, resolved_at__isnull=True
    )
    return (
        portal_visits(user)
        .select_related("participant__site", "participant__study", "plan__protocol", "shipment")
        .annotate(
            portal_status=Case(
                When(~Q(status=Visit.Status.SCHEDULED), then=F("status")),
                When(Exists(unanswered), then=Value("reply")),
                When(shipment__isnull=True, then=Value("awaiting")),
                default=Value("declared"),
            )
        )
    )
