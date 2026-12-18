"""A data manager or laboratory supervisor acts only on an assigned study."""

from django.core.exceptions import PermissionDenied

from accounts.acting import hold_actor
from accounts.roles import require_role
from results.permissions import EXPORT_ROLES
from studies.locking import begin_change, require_open
from studies.masking import require_file_access, whole_file_studies
from studies.permissions import lock_study_scope, staff_studies

PRIOR_DELIVERY_ROLE = "supervisor"


def transfer_studies(user):
    require_role(user, *EXPORT_ROLES)
    return whole_file_studies(user, staff_studies(user))


def hold_study(actor, study_id, *, comparing=False):
    """The study serializes publication, amendment, receipt and transfer decisions."""
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    study = lock_study_scope(actor, study_id, *EXPORT_ROLES)
    # Protection and grant changes take this same lock. Check them before any
    # locked-form response, activity increment or comparison with a saved file.
    require_file_access(actor, study.pk)
    if comparing:
        # A repeated file returns the earlier comparison without updating the study.
        require_open(study.pk)
    else:
        begin_change(study.pk)
    return actor, study
