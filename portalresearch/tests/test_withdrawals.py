"""A site notice concerns the participant. Staff assess it once under the study lock."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from clients.models import ClientSite
from core.models import AccessRecord, AuditEvent
from portalresearch import withdrawals
from portalresearch.models import WithdrawalNotice, WithdrawalResolution
from results.tests.factories import worker
from specimens.tests.factories import make_specimen
from studies.models import StudyCloseout, StudyMember
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(recipient):
    team = recipient
    team.report = reverse("portal-withdrawal", args=[team.visit.pk])
    team.data = {
        "participant_code": team.visit.participant.code,
        "withdrawn_on": timezone.localdate(),
    }
    team.grant.whole_organization = False
    team.grant.save()
    team.grant.sites.add(team.visit.participant.site)
    team.lead = worker("study_manager")
    StudyMember.objects.create(study=team.study, user=team.lead)
    return team


def send(team):
    return withdrawals.report_withdrawal(actor=team.account, visit_id=team.visit.pk, **team.data)


def test_locked_site_notice_to_participant_instruction(client, team):
    other = make_visit(site=team.visit.participant.site, study=team.study)
    make_specimen(other)
    StudyCloseout.objects.create(
        study=team.study, revision=1, locked=True, checklist={}, actor=team.lead, reason="Complete"
    )
    assert team.report.encode() in client.get(team.visit_url).content
    assert client.post(team.report, team.data).url == team.visit_url
    notice = WithdrawalNotice.objects.get()
    assert notice.reported_by == team.account and notice.participant == team.visit.participant
    assert AuditEvent.objects.get(action="withdrawal.reported").actor == team.account
    page = client.get(team.visit_url)
    assert (
        b"Awaiting laboratory review" in page.content and team.report.encode() not in page.content
    )
    assert AccessRecord.objects.filter(
        account=team.account,
        object_type="portalresearch.withdrawalnotice",
        object_id=str(notice.pk),
    ).exists()
    assert client.post(team.report, team.data).url == team.visit_url
    assert WithdrawalNotice.objects.count() == 1

    client.force_login(team.lead)
    url = reverse("instruct-withdrawal", args=[team.study.pk, notice.pk])
    assert not {"scope", "code", "source"}.intersection(client.get(url).context["form"].fields)
    response = client.post(
        url,
        {
            "source": "sponsor",
            "scope": "study",
            "code": other.participant.code,
            "reference": "N-01",
            "action": "destroy",
        },
    )
    instruction = notice.resolution.instruction
    assert response.url == reverse("disposition-detail", args=[team.study.pk, instruction.pk])
    assert instruction.source == "withdrawal" and instruction.participant == notice.participant
    assert instruction.items.get().specimen == team.specimen
    assert AuditEvent.objects.get(action="withdrawal.reviewed").actor == team.lead
    with pytest.raises(ValidationError):
        withdrawals.decline_withdrawal(
            actor=team.lead, study_id=team.study.pk, notice_id=notice.pk, reason="Too late"
        )


@pytest.mark.parametrize("bound", ["other_client", "other_site", "expired", "unlinked"])
@pytest.mark.requirement("RET-003")
def test_site_scope_protects_the_form_and_service(client, team, bound):
    visit = team.visit
    if bound == "other_client":
        visit = make_visit(study=team.study)
    elif bound == "other_site":
        visit = make_visit(
            study=team.study,
            site=ClientSite.objects.create(client=team.account.client, name="Other"),
        )
    elif bound == "expired":
        team.grant.ends_at = timezone.now() - timedelta(days=1)
        team.grant.save()
    else:
        team.study.study_sites.update(is_active=False)
    url = reverse("portal-withdrawal", args=[visit.pk])
    payload = {**team.data, "participant_code": visit.participant.code}
    assert client.get(url).status_code == 404
    assert client.post(url, payload).status_code == 404
    with pytest.raises(PermissionDenied):
        withdrawals.report_withdrawal(actor=team.account, visit_id=visit.pk, **payload)
    assert not WithdrawalNotice.objects.exists() and not AccessRecord.objects.exists()


@pytest.mark.parametrize(
    "language, report, close",
    [
        ("en", "Report consent withdrawal", "Close without instruction"),
        ("es", "Notificar retirada del consentimiento", "Cerrar sin instrucción"),
        ("de", "Widerruf der Einwilligung melden", "Ohne Anweisung abschließen"),
        ("fr", "Signaler le retrait du consentement", "Clore sans instruction"),
    ],
)
def test_notice_validation_and_private_resolution(client, team, settings, language, report, close):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    form = client.get(team.report, headers={"X-VR-Form": "1"})
    assert report in form.content.decode() and b"data-vr-keep" not in form.content
    assert set(form.context["form"].fields) == {"participant_code", "withdrawn_on"}
    for key, bad in (
        ("participant_code", "WRONG"),
        ("withdrawn_on", timezone.localdate() + timedelta(days=1)),
    ):
        error = client.post(team.report, {**team.data, key: bad})
        assert key in error.context["form"].errors
    assert not WithdrawalNotice.objects.exists()
    notice = send(team)
    with pytest.raises(ValidationError):
        send(team)
    args = [team.study.pk, notice.pk]
    url = reverse("decline-withdrawal", args=args)
    for account in (team.account, team.analyst):
        client.force_login(account)
        assert client.get(url).status_code == 403
        with pytest.raises(PermissionDenied):
            withdrawals.decline_withdrawal(
                actor=account, study_id=team.study.pk, notice_id=notice.pk, reason="X"
            )
    client.force_login(team.supervisor)
    assert client.get(team.report).status_code == 403
    assert close in client.get(url).content.decode()
    assert "reason" in client.post(url, {"reason": " "}).context["form"].errors
    assert client.post(url, {"reason": "Internal only"}).url == reverse(
        "disposition", args=[team.study.pk]
    )
    assert client.post(url, {"reason": "Stale"}).context["form"].non_field_errors()
    assert notice.resolution.reason == "Internal only"
    assert AuditEvent.objects.get(action="withdrawal.reviewed").reason == "Internal only"
    with pytest.raises(DatabaseError), transaction.atomic():
        WithdrawalNotice.objects.update(withdrawn_on=timezone.localdate())
    with pytest.raises(DatabaseError), transaction.atomic():
        WithdrawalResolution.objects.all().delete()
    client.force_login(team.account)
    page = client.get(team.visit_url)
    assert b"Internal only" not in page.content and team.report.encode() in page.content
    assert client.post(team.report, team.data).context["form"].non_field_errors()


def test_unassigned_staff_and_failed_audit_cannot_resolve(client, team, monkeypatch):
    notice = send(team)
    target = dict(
        actor=team.lead,
        study_id=team.study.pk,
        notice_id=notice.pk,
        action="destroy",
        reference="N1",
    )
    with pytest.raises(PermissionDenied):
        withdrawals.instruct_withdrawal(
            **{**target, "study_id": make_visit(team.lead, code="ELSE-02").participant.study_id}
        )
    with monkeypatch.context() as change:

        def fail(**kwargs):
            raise RuntimeError("No audit")

        change.setattr(withdrawals, "record_event", fail)
        with pytest.raises(RuntimeError):
            withdrawals.instruct_withdrawal(**target)
    assert not WithdrawalResolution.objects.exists()
    assert not team.study.disposition_instructions.exists()
    assert not AuditEvent.objects.filter(action="disposition.recorded").exists()
    team.study.members.filter(user=team.lead).update(is_active=False)
    client.force_login(team.lead)
    assert (
        client.get(reverse("decline-withdrawal", args=[team.study.pk, notice.pk])).status_code
        == 404
    )
    with pytest.raises(PermissionDenied):
        withdrawals.instruct_withdrawal(**target)


@pytest.mark.django_db(transaction=True)
def test_instruction_and_decline_cannot_both_resolve_the_notice(team):
    notice = send(team)
    ready = Barrier(2, timeout=15)

    def compete(actor):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait()
                target = dict(actor=actor, study_id=team.study.pk, notice_id=notice.pk)
                if actor == team.lead:
                    withdrawals.instruct_withdrawal(**target, action="destroy", reference="N2")
                else:
                    withdrawals.decline_withdrawal(**target, reason="No instruction")
        except ValidationError as error:
            return error.messages[0]
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, [team.lead, team.supervisor], timeout=30))
    assert outcomes.count("saved") == 1 and "already reviewed" in str(outcomes)
    assert WithdrawalResolution.objects.count() == 1
    assert team.study.disposition_instructions.count() == bool(notice.resolution.instruction_id)
    assert AuditEvent.objects.filter(action="withdrawal.reviewed").count() == 1
