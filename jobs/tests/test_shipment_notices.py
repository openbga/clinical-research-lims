"""Only current site accounts receive a generic sign-in link after dispatch commits."""

from datetime import timedelta

import pytest
from django.core import mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from clients.models import ClientSite, PortalAccess
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason
from kits.tests.test_shipments import receive, send, shipment_team
from studies.services import change_site

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("locmem")]


@pytest.fixture
def team(settings):
    settings.KIT_SHIPMENT_EMAILS = True
    return shipment_team()


def test_dispatch_without_email(team, settings):
    settings.KIT_SHIPMENT_EMAILS = False
    send(team)
    assert not Notice.objects.exists()


def test_dispatch_notifies_current_site_accounts_after_commit(
    team, make_user, other_clinic, settings, django_capture_on_commit_callbacks
):
    client = team.link.site.client
    organization = make_user("all_sites", client=client)
    PortalAccess.objects.create(user=organization, client=client, whole_organization=True)
    other = make_user("other", client=other_clinic)
    PortalAccess.objects.create(user=other, client=other_clinic, whole_organization=True)
    limited = make_user("limited", client=client)
    grant = PortalAccess.objects.create(user=limited, client=client)
    grant.sites.add(ClientSite.objects.create(client=client, name="Other site", code="OTHER"))
    PortalAccess.objects.create(
        user=make_user("expired", client=client),
        client=client,
        whole_organization=True,
        ends_at=timezone.now() - timedelta(days=1),
    )
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            send(team)
            assert Notice.objects.count() == 2
            transaction.set_rollback(True)
        assert not Notice.objects.exists()
        shipment = send(team)
        assert Notice.objects.count() == 2
        for notice in Notice.objects.all():
            assert notice.status == NoticeStatus.WAITING
            assert notice.object_id == shipment.pk and notice.reference == "Shipment"
            assert notice.data == {}
        assert mail.outbox == []
    assert Notice.objects.filter(status=NoticeStatus.SENT).count() == 2
    assert len(mail.outbox) == 2
    assert {msg.to[0] for msg in mail.outbox} == {team.portal.email, organization.email}
    for message in mail.outbox:
        assert len(message.to) == 1 and not message.cc and not message.bcc
        assert message.subject == "A kit shipment is on its way"
        assert message.body == (
            "A kit shipment is on its way.\n\n"
            f"Sign in at {settings.PUBLIC_URL}{reverse('account_login')}\n"
        )


@pytest.mark.parametrize("change", ["disabled", "confirmed", "expired", "revoked", "unlinked"])
def test_attempt_rechecks_access_and_confirmation(team, settings, change):
    shipment = send(team)
    notice = Notice.objects.get()
    if change == "disabled":
        settings.KIT_SHIPMENT_EMAILS = False
    elif change == "confirmed":
        receive(team, shipment)
    elif change == "expired":
        team.grant.ends_at = timezone.now() - timedelta(days=1)
        team.grant.save()
    elif change == "revoked":
        team.grant.sites.clear()
    else:
        change_site(
            actor=team.supervisor,
            study_id=team.link.study_id,
            site_id=team.link.site_id,
            expected_revision=team.link.revision,
            reason="Suspend site",
        )
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert mail.outbox == []
