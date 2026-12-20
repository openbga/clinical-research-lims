"""Alert decisions belong to individual submitted revisions, including repeats and holds."""

from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.roles import require_role
from clients.models import ClientContact
from core.audit import record_event
from studies.locking import with_lock_state
from studies.masking import require_result_access, with_masking
from studies.permissions import lock_study, staff_studies

from .models import AlertNotification, NotificationChannel, Result, TestRequest
from .permissions import REVIEW_ROLES


def alerts_for(actor):
    """Apply masking before counting, filtering or looking up an individual alert."""
    require_role(actor, *REVIEW_ROLES)
    studies = staff_studies(actor)
    results = Result.objects.filter(is_alert=True, specimen__visit__participant__study__in=studies)
    visible = with_masking(
        actor, results, study_field="specimen__visit__participant__study_id", test_field="test_code"
    ).filter(is_masked=False)
    requests = TestRequest.objects.filter(
        specimen_id=OuterRef("specimen_id"), requirement__test_code=OuterRef("test_code")
    )
    return visible.annotate(
        request_id=Subquery(requests.values("pk")[:1]),
        notified=Exists(AlertNotification.objects.filter(result_id=OuterRef("pk"))),
        locked=Exists(
            with_lock_state(studies).filter(
                pk=OuterRef("specimen__visit__participant__study_id"), locked=True
            )
        ),
    ).select_related(
        "specimen__visit__participant__site",
        "specimen__visit__participant__study",
        "specimen__visit__plan",
        "alert_limit",
    )


def contacts_for(result):
    """For an authorized alert, include organization-wide and site-specific contacts."""
    site = result.specimen.visit.participant.site
    return ClientContact.objects.filter(
        Q(sites__isnull=True) | Q(sites=site),
        client_id=site.client_id,
        is_active=True,
    )


def _recipient(result, contact_id, revision, role):
    if bool(contact_id) == bool(role):
        raise ValidationError({"contact": _("Choose a contact or enter a role.")})
    if role:
        return None
    # A contact edit locks this row before changing the sites. Re-read the
    # many-to-many membership in a fresh statement after any wait.
    contact = (
        ClientContact.objects.select_for_update()
        .filter(pk=contact_id, client_id=result.specimen.visit.participant.site.client_id)
        .first()
    )
    if (
        not contact
        or contact.revision != revision
        or not contacts_for(result).filter(pk=contact.pk).exists()
    ):
        raise ValidationError({"contact": _("Choose an active contact for this site.")})
    return contact


@sensitive_variables()
@transaction.atomic
def record_notification(
    *,
    actor,
    result_id,
    expected_version,
    notified,
    contact_id=None,
    contact_revision=None,
    contact_role="",
    channel="",
    notified_at=None,
    read_back=None,
    note="",
    reason="",
    correction_reason="",
):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, *REVIEW_ROLES)
    result = alerts_for(actor).filter(pk=result_id).first()
    if result is None:
        raise PermissionDenied
    participant = result.specimen.visit.participant
    lock_study(actor, participant.study_id, *REVIEW_ROLES)
    require_result_access(actor, participant.study_id, result.test_code)
    latest = result.alert_notifications.first()
    version = latest.version if latest else 0
    if type(expected_version) is not int or expected_version != version:
        raise ValidationError(_("The notification changed. Review the latest record."))
    correction_reason = correction_reason.strip()
    if latest and not correction_reason:
        raise ValidationError({"correction_reason": _("Give a reason for the correction.")})
    if not latest and correction_reason:
        raise ValidationError(_("A correction needs a previous record."))
    contact_role, reason = contact_role.strip(), reason.strip()
    contact = None
    if notified is True:
        contact = _recipient(result, contact_id, contact_revision, contact_role)
        if channel not in NotificationChannel.values:
            raise ValidationError({"channel": _("Choose a channel.")})
        if (
            not isinstance(notified_at, datetime)
            or timezone.is_naive(notified_at)
            or not result.entered_at.replace(second=0, microsecond=0)
            <= notified_at
            <= timezone.now()
        ):
            raise ValidationError({"notified_at": _("Enter a time between result entry and now.")})
        if type(read_back) is not bool:
            raise ValidationError({"read_back": _("Record whether the value was read back.")})
        if reason:
            raise ValidationError({"reason": _("Leave this blank when the site was notified.")})
    elif notified is False:
        if (
            contact_id is not None
            or contact_role
            or channel
            or notified_at is not None
            or read_back is not None
        ):
            raise ValidationError(
                {"notified": _("Clear the notification details or choose Notified.")}
            )
        if not reason:
            raise ValidationError({"reason": _("Explain why the site was not notified.")})
    else:
        raise ValidationError({"notified": _("Choose a notification status.")})

    record = AlertNotification(
        actor=actor,
        result=result,
        site=participant.site,
        version=version + 1,
        contact=contact,
        contact_name=contact.name if contact else "",
        contact_role=contact_role,
        notified_at=notified_at,
        channel=channel,
        read_back=read_back,
        note=note.strip(),
        reason=reason,
        correction_reason=correction_reason,
    )
    record.full_clean()
    record.save(force_insert=True)
    record_event(
        actor=actor,
        action="result.notification_corrected" if latest else "result.notification_recorded",
        obj=record,
        after={"version": record.version},
    )
    return record
