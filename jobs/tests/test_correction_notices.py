"""Site correction email carries no study data and follows current portal access."""

from datetime import timedelta

import pytest
from django.core import mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from clients.models import PortalAccess
from core import release_signing
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason
from results.acknowledgements import mark_seen
from results.services import submit_result
from results.tests.factories import make_grouped_team, release_result
from studies.site_results import set_recipient, set_visibility

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("locmem")]


@pytest.fixture
def team(make_user):
    team = make_grouped_team()
    site = team.visit.participant.site
    team.reader = make_user("reader", client=site.client)
    team.grant = PortalAccess.objects.create(user=team.reader, client=site.client)
    team.grant.sites.add(site)
    scope = {"actor": team.supervisor, "study_id": team.study.pk}
    team.recipient = set_recipient(
        **scope,
        study_site_id=team.study.study_sites.get().pk,
        user_id=team.reader.pk,
        granted=True,
        expected_revision=0,
        reason="Read site releases",
    )
    team.visibility = set_visibility(
        **scope, test_code="MX1", shown=True, reason="Site agreement", expected_revision=0
    )
    return team


def correct(team):
    return release_result(
        team.numeric, team.analyst, team.reviewer, value="78.090", reason="Rechecked"
    )


def test_no_reminder_when_disabled(team, settings):
    settings.SITE_CORRECTION_EMAILS = False
    release_result(team.numeric, team.analyst, team.reviewer)
    correct(team)
    assert not Notice.objects.exists()


@pytest.mark.requirement("SIT-005", "SIT-021")
def test_only_a_visible_correction_sends_after_commit(
    team, settings, django_capture_on_commit_callbacks
):
    settings.SITE_CORRECTION_EMAILS = True
    # A later revision can be the first release. A sibling test shares this specimen.
    submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="2.10",
        qc="hold",
        reason="Check",
        expected_revision=0,
    )
    release_result(team.numeric, team.analyst, team.reviewer, reason="Rechecked")
    release_result(team.text, team.analyst, team.reviewer, value="Synthetic")
    release_result(team.text, team.analyst, team.reviewer, value="Revised", reason="Rechecked")
    assert not Notice.objects.exists()
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            correct(team)
            assert Notice.objects.exists()
            transaction.set_rollback(True)
        assert not Notice.objects.exists()
        release = correct(team)
        notice = Notice.objects.get()
        assert notice.status == NoticeStatus.WAITING and mail.outbox == []
        assert notice.object_id == release.pk and notice.recipient == team.reader
        assert notice.reference == "Result" and notice.data == {}
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.SENT
    (message,) = mail.outbox
    assert message.to == [team.reader.email]
    assert message.subject == "Corrected results to review"
    assert message.body == (
        "You have corrected results to review.\n\n"
        f"Sign in at {settings.PUBLIC_URL}{reverse('account_login')}\n"
    )


@pytest.mark.requirement("SIT-022")
@pytest.mark.parametrize("change", ["disabled", "seen", "hidden", "expired", "revoked", "unsigned"])
def test_attempt_rechecks_the_recipient_and_both_releases(team, settings, change, make_user):
    settings.SITE_CORRECTION_EMAILS = True
    release_result(team.numeric, team.analyst, team.reviewer)
    release = correct(team)
    notice = Notice.objects.get()
    assert notice.status == NoticeStatus.WAITING and notice.recipient == team.reader
    assert notice.object_id == release.pk
    if change == "disabled":
        settings.SITE_CORRECTION_EMAILS = False
    elif change == "seen":
        mark_seen(actor=team.reader, request_id=team.numeric.pk, release_id=release.pk)
    elif change == "hidden":
        set_visibility(
            actor=team.supervisor,
            study_id=team.study.pk,
            test_code="MX1",
            shown=False,
            expected_revision=team.visibility.pk,
            reason="Stop sharing",
        )
    elif change == "revoked":
        set_recipient(
            actor=team.supervisor,
            study_id=team.study.pk,
            study_site_id=team.recipient.study_site_id,
            user_id=team.reader.pk,
            granted=False,
            expected_revision=team.recipient.pk,
            reason="End result access",
        )
    elif change == "expired":
        team.grant.ends_at = timezone.now() - timedelta(days=1)
        team.grant.save()
    else:
        release_signing.save_rule(
            actor=make_user("signing_admin", "admin"),
            enabled=True,
            expected_revision=0,
            reason="Require signatures",
        )
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES and mail.outbox == []
