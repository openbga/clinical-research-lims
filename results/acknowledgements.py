"""A site account acknowledges one specific correction, never a moving latest value."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core import release_signing
from core.audit import record_event
from studies.locking import begin_change
from studies.models import Study
from studies.services import active_site

from .models import CorrectionAcknowledgement
from .site_results import reviewable, unseen_corrections


@sensitive_variables()
@transaction.atomic
def mark_seen(*, actor, request_id, release_id):
    actor = hold_actor(actor)
    if not actor or not actor.is_active or not actor.client_id:
        raise PermissionDenied
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in (request_id, release_id)):
        raise PermissionDenied

    def selection():
        return unseen_corrections(actor).filter(pk=request_id, release_id=release_id)

    target = (
        selection()
        .values_list(
            "specimen__visit__participant__study_id", "specimen__visit__participant__site_id"
        )
        .first()
    )
    if not target:
        raise PermissionDenied
    study_id, site_id = target
    Study.objects.select_for_update().get(pk=study_id)
    try:
        active_site(site_id)
    except ValidationError:
        raise PermissionDenied from None
    release_signing.locked_rule()
    if not reviewable(
        selection().filter(
            specimen__visit__participant__study_id=study_id,
            specimen__visit__participant__site_id=site_id,
        )
    ):
        raise PermissionDenied
    begin_change(study_id)
    seen = CorrectionAcknowledgement.objects.create(user=actor, release_id=release_id)
    record_event(
        actor=actor, action="result.correction_seen", obj=seen, after={"release": release_id}
    )
    return seen
