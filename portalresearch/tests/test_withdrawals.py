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
from core.audit import record_event
from core.models import AccessRecord, AuditEvent
from portalresearch import withdrawals
from portalresearch.models import WithdrawalNotice, WithdrawalResolution
from results.tests.factories import worker
from specimens.tests.factories import make_specimen
from studies.models import StudyActivity, StudyCloseout, StudyMember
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


@pytest.mark.requirement("RET-043")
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


@pytest.mark.requirement("RET-041", "RET-045")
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
    assert notice.withdrawn_on == team.data["withdrawn_on"]
    with pytest.raises(ValidationError):
        send(team)
    args = [team.study.pk, notice.pk]
    url = reverse("decline-withdrawal", args=args)
    client.force_login(team.supervisor)
    assert client.get(team.report).status_code == 403
    assert close in client.get(url).content.decode()
    assert "reason" in client.post(url, {"reason": " "}).context["form"].errors
    with pytest.raises(ValidationError) as error:
        withdrawals.decline_withdrawal(
            actor=team.supervisor, study_id=team.study.pk, notice_id=notice.pk, reason=" "
        )
    assert "reason" in error.value.message_dict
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


@pytest.mark.requirement("RET-044")
@pytest.mark.parametrize("bound", ["portal", "analyst", "other_study", "assignment_ended"])
def test_only_managers_with_current_study_access_can_review(client, team, bound):
    notice = send(team)
    study_id = team.study.pk
    account = team.lead
    if bound == "portal":
        account = team.account
    elif bound == "analyst":
        account = team.analyst
    elif bound == "other_study":
        study_id = make_visit(team.lead, code="ELSE-02").participant.study_id
    else:
        team.study.members.filter(user=team.lead).update(is_active=False)
    client.force_login(account)
    for route in ("decline-withdrawal", "instruct-withdrawal"):
        url = reverse(route, args=[study_id, notice.pk])
        assert client.get(url).status_code == (404 if account == team.lead else 403)
    target = dict(actor=account, study_id=study_id, notice_id=notice.pk)
    with pytest.raises(PermissionDenied):
        withdrawals.instruct_withdrawal(**target, action="destroy", reference="N1")
    with pytest.raises(PermissionDenied):
        withdrawals.decline_withdrawal(**target, reason="No instruction")
    assert not WithdrawalResolution.objects.exists()
    assert not team.study.disposition_instructions.exists()
    assert not AuditEvent.objects.filter(
        action__in=["withdrawal.reviewed", "disposition.recorded"]
    ).exists()


def fail_audit(**kwargs):
    record_event(**kwargs)
    raise RuntimeError("Audit interrupted")


@pytest.mark.requirement("RET-047")
def test_failed_notice_audit_allows_the_same_report_to_be_retried(team, monkeypatch):
    activity = StudyActivity.objects.get(study=team.study)
    with monkeypatch.context() as change:
        change.setattr(withdrawals, "record_event", fail_audit)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            send(team)
    assert not WithdrawalNotice.objects.exists()
    assert not AuditEvent.objects.filter(action="withdrawal.reported").exists()
    assert StudyActivity.objects.get(study=team.study).revision == activity.revision

    notice = send(team)
    assert WithdrawalNotice.objects.get() == notice
    event = AuditEvent.objects.get(action="withdrawal.reported")
    assert event.actor == team.account and event.object_id == str(notice.pk)
    assert StudyActivity.objects.get(study=team.study).revision == activity.revision + 1


@pytest.mark.requirement("RET-048")
@pytest.mark.parametrize("decision", ["instruction", "decline"])
def test_failed_review_audit_leaves_the_notice_pending_for_retry(team, monkeypatch, decision):
    notice = send(team)
    activity = StudyActivity.objects.get(study=team.study)
    target = dict(actor=team.lead, study_id=team.study.pk, notice_id=notice.pk)

    def review():
        if decision == "instruction":
            withdrawals.instruct_withdrawal(**target, action="destroy", reference="N1")
        else:
            withdrawals.decline_withdrawal(**target, reason="No instruction")

    with monkeypatch.context() as change:
        change.setattr(withdrawals, "record_event", fail_audit)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            review()
    assert WithdrawalNotice.objects.get(resolution__isnull=True) == notice
    assert not team.study.disposition_instructions.exists()
    assert not AuditEvent.objects.filter(
        action__in=["withdrawal.reviewed", "disposition.recorded"]
    ).exists()
    assert StudyActivity.objects.get(study=team.study).revision == activity.revision

    review()
    response = WithdrawalResolution.objects.get()
    assert response.notice == notice and response.recorded_by == team.lead
    event = AuditEvent.objects.get(action="withdrawal.reviewed")
    assert event.actor == team.lead and event.object_id == str(response.pk)
    assert StudyActivity.objects.get(study=team.study).revision == activity.revision + 1
    if decision == "instruction":
        assert response.instruction == team.study.disposition_instructions.get()
        assert response.instruction.items.get().specimen == team.specimen
        assert AuditEvent.objects.get(action="disposition.recorded").object_id == str(
            response.instruction_id
        )
    else:
        assert response.reason == event.reason == "No instruction"
        assert not team.study.disposition_instructions.exists()
        assert not AuditEvent.objects.filter(action="disposition.recorded").exists()


def race(first, second):
    ready = Barrier(2, timeout=15)

    def compete(operation):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait()
                operation()
        except ValidationError as error:
            return error.messages[0]
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(compete, [first, second], timeout=30))


@pytest.mark.requirement("RET-042")
@pytest.mark.django_db(transaction=True)
def test_different_withdrawal_dates_compete_for_one_pending_notice(team):
    today = team.data["withdrawn_on"]
    yesterday = today - timedelta(days=1)
    outcomes = race(
        lambda: send(team),
        lambda: withdrawals.report_withdrawal(
            actor=team.account,
            visit_id=team.visit.pk,
            participant_code=team.data["participant_code"],
            withdrawn_on=yesterday,
        ),
    )
    assert outcomes.count("saved") == 1 and "awaiting review" in str(outcomes)
    notice = WithdrawalNotice.objects.get()
    assert notice.participant == team.visit.participant and not hasattr(notice, "resolution")
    assert notice.withdrawn_on == (today if outcomes[0] == "saved" else yesterday)
    event = AuditEvent.objects.get(action="withdrawal.reported")
    assert event.actor == team.account and event.object_id == str(notice.pk)


@pytest.mark.requirement("RET-046")
@pytest.mark.django_db(transaction=True)
def test_instruction_and_decline_cannot_both_resolve_the_notice(team):
    notice = send(team)
    target = dict(study_id=team.study.pk, notice_id=notice.pk)
    outcomes = race(
        lambda: withdrawals.instruct_withdrawal(
            actor=team.lead, **target, action="destroy", reference="N2"
        ),
        lambda: withdrawals.decline_withdrawal(
            actor=team.supervisor, **target, reason="No instruction"
        ),
    )
    assert outcomes.count("saved") == 1 and "already reviewed" in str(outcomes)
    assert WithdrawalResolution.objects.count() == 1
    instructed = outcomes[0] == "saved"
    assert team.study.disposition_instructions.count() == instructed
    assert bool(notice.resolution.instruction_id) == instructed
    event = AuditEvent.objects.get(action="withdrawal.reviewed")
    reviewer = team.lead if instructed else team.supervisor
    assert event.actor == notice.resolution.recorded_by == reviewer
    assert event.object_id == str(notice.resolution.pk)
