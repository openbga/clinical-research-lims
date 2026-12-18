"""Specimen selection by audience. A portal sees only visit-level, site-facing facts."""

from django.db.models import Exists, OuterRef, Prefetch

from accounts.models import User
from accounts.roles import has_role
from studies.permissions import portal_visits, staff_studies

from .models import Arrival, Discrepancy, Specimen
from .permissions import READ_ROLES, RECEIVE_ROLES


def eligible_specimens():
    """Domain filter only. Callers must apply their own role and study scope."""
    unresolved = Discrepancy.objects.filter(specimen_id=OuterRef("pk"), resolved_at__isnull=True)
    return Specimen.objects.filter(
        ~Exists(unresolved),
        status=Specimen.Status.ACCEPTED,
        requirement__isnull=False,
        parent__isnull=True,
        received_at__isnull=False,
    )


def staff_specimens(user):
    if not has_role(user, *READ_ROLES):
        return Specimen.objects.none()
    return Specimen.objects.filter(visit__participant__study__in=staff_studies(user))


def receiving_team(study_id):
    """Keep the choice of assignee and the queue's ownership indicator in step."""
    return User.objects.filter(
        is_active=True,
        client_id__isnull=True,
        studymember__study_id=study_id,
        studymember__is_active=True,
        groups__name__in=(*RECEIVE_ROLES, "admin"),
    ).distinct()


def with_owner_status(issues):
    """Preserve the recorded owner if access ends, but flag work that needs reassignment."""
    members = receiving_team(OuterRef("specimen__visit__participant__study_id"))
    return issues.annotate(owner_available=Exists(members.filter(pk=OuterRef("assigned_to_id"))))


def staff_discrepancies(user):
    return Discrepancy.objects.filter(specimen__in=staff_specimens(user))


def current_arrival(path="arrivals"):
    """Load the latest site-facing facts only, even on visits with many corrections."""
    return Prefetch(
        path,
        queryset=Arrival.objects.only("specimen_id", "temperature", "conditions")[:1],
        to_attr="current_arrivals",
    )


def portal_specimens(user):
    return Specimen.objects.filter(visit__in=portal_visits(user), parent__isnull=True)


def portal_discrepancies(user):
    return Discrepancy.objects.filter(specimen__in=portal_specimens(user)).exclude(question="")
