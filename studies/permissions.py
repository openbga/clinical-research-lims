"""Study scope is required in addition to laboratory roles or portal grants."""

from django.core.exceptions import PermissionDenied
from django.db.models import F

from accounts.roles import effective_roles
from clients.portal import portal_sites

from .locking import begin_change
from .models import Study, Visit

MANAGERS = ("study_manager", "supervisor")
REOPEN_ROLES = ("supervisor",)
COORDINATORS = (*MANAGERS, "client_services")
READERS = (*COORDINATORS, "analyst", "reviewer", "data_manager")


def staff_studies(user):
    roles = effective_roles(user)
    if "admin" in roles:
        return Study.objects.all()
    if not roles.intersection(READERS):
        return Study.objects.none()
    return Study.objects.filter(members__user=user, members__is_active=True)


def lock_study_scope(actor, study_id, *roles):
    """For a held actor, inside a change. Every assignment change locks the study too.

    Read the assignment *after* any wait for the study row so a removal just committed by
    another transaction takes effect before we decide.
    """
    current_roles = effective_roles(actor) if actor is not None else set()
    if not current_roles.intersection(roles or READERS):
        raise PermissionDenied
    study = Study.objects.select_for_update().filter(pk=study_id).first()
    if study is None or (
        "admin" not in current_roles
        and not study.members.filter(user=actor, is_active=True).exists()
    ):
        raise PermissionDenied
    return study


def lock_study(actor, study_id, *roles):
    """Only closeout, access suspension and revoking result access can change a locked study."""
    study = lock_study_scope(actor, study_id, *roles)
    begin_change(study.pk)
    return study


def portal_visits(user):
    if not user.is_authenticated or not user.is_active or user.client_id is None:
        return Visit.objects.none()
    return Visit.objects.filter(
        participant__site__in=portal_sites(user).filter(client__is_active=True),
        participant__study__study_sites__site_id=F("participant__site_id"),
        participant__study__study_sites__is_active=True,
    )
