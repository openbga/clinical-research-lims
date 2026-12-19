"""Generic sign-in notices for site accounts with incoming kits."""

from django.conf import settings
from django.db.models import Q
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from accounts.acting import share_access
from accounts.grant_ends import in_force
from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from jobs import outbox
from jobs.locks import share_lock
from studies.models import Study

from .models import Shipment

TOPIC = "kits.shipment"
EVENT = "kit_shipment_sent"


@sensitive_variables()
def enqueue(shipment):
    """Dispatch already holds the study, site and organization."""
    if not settings.KIT_SHIPMENT_EMAILS:
        return
    site = shipment.study_site.site
    grants = (
        PortalAccess.objects.filter(
            in_force(),
            Q(whole_organization=True) | Q(sites=site),
            client_id=site.client_id,
            user__client_id=site.client_id,
            user__is_active=True,
        )
        .exclude(user__email="")
        .values_list("user_id", flat=True)
        .distinct()
    )
    notices = [
        outbox.record(
            topic=TOPIC,
            object_id=shipment.pk,
            recipient=User(pk=user_id),
            reference="Shipment",
            events=[EVENT],
        ).pk
        for user_id in grants
    ]
    outbox.send_after_commit(notices)


@sensitive_variables()
def prepare(notice):
    """Hold portal access and the shipment's study until sending completes."""
    from .shipments import portal_shipments

    if not settings.KIT_SHIPMENT_EMAILS or notice.events != [EVENT]:
        return None
    share_access([notice.recipient_id])
    if not share_lock(User, [notice.recipient_id], nowait=True):
        return None
    account = User.objects.get(pk=notice.recipient_id)
    if not account.is_active or not account.client_id or not account.email:
        return None
    scope = (
        Shipment.objects.filter(pk=notice.object_id)
        .values_list("study_site__study_id", "study_site__site_id")
        .first()
    )
    if scope is None:
        return None
    study_id, site_id = scope
    # Confirmations and study site changes lock the study before writing.
    share_lock(Study, [study_id], nowait=True)
    share_lock(Client, [account.client_id], nowait=True)
    share_lock(ClientSite, [site_id], nowait=True)
    if not portal_shipments(account).filter(pk=notice.object_id, receipt__isnull=True).exists():
        return None
    sign_in = f"{outbox.base_url()}{reverse('account_login')}"
    return outbox.Prepared(
        to=account.email,
        subject="A kit shipment is on its way",
        body=f"A kit shipment is on its way.\n\nSign in at {sign_in}\n",
        event=EVENT,
    )
