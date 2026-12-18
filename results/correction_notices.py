"""Optional sign-in reminders for site recipients. No study details leave the portal."""

from django.conf import settings
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from accounts.acting import share_access
from accounts.models import User
from clients.models import Client, ClientSite
from core import release_signing
from jobs import outbox
from jobs.locks import share_lock
from studies.models import Study

from . import site_results
from .models import Result, TestRequest

TOPIC = "results.correction"
EVENT = "result_corrected"


@sensitive_variables()
def record(request, result):
    """Called under the release's study lock, after signing and recording the audit event."""
    if not settings.SITE_CORRECTION_EMAILS or result.revision == 1:
        return
    requests = TestRequest.objects.filter(pk=request.pk)
    rows = site_results.corrections_by_recipient(requests).filter(release_id=result.pk)
    notices = [
        outbox.record(
            topic=TOPIC,
            object_id=result.pk,
            recipient=User(pk=row.recipient_id),
            reference="Result",
            events=[EVENT],
        ).pk
        for row in site_results.reviewable(rows)
    ]
    outbox.send_after_commit(notices)


@sensitive_variables()
def prepare(notice):
    """At every attempt, hold access and the sharing decisions until delivery completes."""
    if not settings.SITE_CORRECTION_EMAILS or notice.events != [EVENT]:
        return None
    # The access gate covers portal grant and site membership changes. The outbox
    # bounds the wait for advisory locks and retries when a lock is busy.
    share_access([notice.recipient_id])
    if not share_lock(User, [notice.recipient_id], nowait=True):
        return None
    account = User.objects.get(pk=notice.recipient_id)
    if not account.is_active or not account.client_id or not account.email:
        return None
    scope = (
        Result.objects.filter(pk=notice.object_id)
        .values_list(
            "specimen__visit__participant__study_id", "specimen__visit__participant__site_id"
        )
        .first()
    )
    if scope is None:
        return None
    study_id, site_id = scope
    share_lock(Study, [study_id], nowait=True)
    share_lock(Client, [account.client_id], nowait=True)
    share_lock(ClientSite, [site_id], nowait=True)
    release_signing.locked_rule()
    rows = site_results.unseen_corrections(account).filter(release_id=notice.object_id)
    if not site_results.reviewable(rows):
        return None
    sign_in = f"{outbox.base_url()}{reverse('account_login')}"
    return outbox.Prepared(
        to=account.email,
        subject="Corrected results to review",
        body=f"You have corrected results to review.\n\nSign in at {sign_in}\n",
        event=EVENT,
    )
