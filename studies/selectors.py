"""Study links and visit progress for the current laboratory account."""

from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from accounts.roles import has_role
from results.permissions import EXPORT_ROLES
from specimens.models import Shipment, Specimen

from .masking import whole_file_studies
from .models import Requirement, Visit
from .permissions import staff_studies


def can_view_transfers(actor, study_id):
    return (
        has_role(actor, *EXPORT_ROLES)
        and whole_file_studies(actor, staff_studies(actor)).filter(pk=study_id).exists()
    )


def visits_to_reconcile(visits):
    """A resolved absence needs no receipt. An open query has its own closeout check."""
    # Start from the schedule. A manifest alone (or a matching extra or child container)
    # cannot stand in for an expected line.
    manifest_line = Specimen.objects.filter(
        visit_id=OuterRef(OuterRef("pk")),
        requirement_id=OuterRef("pk"),
        parent__isnull=True,
    )
    missing = Requirement.objects.filter(
        plan_id=OuterRef("plan_id"), container__isnull=True
    ).exclude(Exists(manifest_line))
    # An additional arrival can also be on hold, even without an open discrepancy.
    pending = Specimen.objects.filter(
        visit_id=OuterRef("pk"),
        parent__isnull=True,
        status__in=(
            Specimen.Status.DECLARED,
            Specimen.Status.HELD,
            Specimen.Status.TIMING,
            Specimen.Status.KIT,
        ),
    )
    return visits.filter(
        Q(shipment__isnull=True) | Exists(missing) | Exists(pending),
        status=Visit.Status.SCHEDULED,
    )


def visit_queue(studies):
    # Count requirements separately, avoiding a product of requirements and received lines.
    # A planned container can have multiple queries. Count its requirement once even then.
    planned = (
        Requirement.objects.filter(plan_id=OuterRef("plan_id"), container__isnull=True)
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
