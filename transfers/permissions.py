"""A data manager or laboratory supervisor acts only on an assigned study."""

from django.core.exceptions import PermissionDenied

from accounts.acting import hold_actor
from accounts.roles import require_role
from results.permissions import EXPORT_ROLES
from studies.permissions import lock_study, staff_studies

PRIOR_DELIVERY_ROLE = "supervisor"


def transfer_studies(user):
    require_role(user, *EXPORT_ROLES)
    return staff_studies(user)


def hold_study(actor, study_id):
    """The study serializes publication, amendment, receipt and transfer decisions."""
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    return actor, lock_study(actor, study_id, *EXPORT_ROLES)
