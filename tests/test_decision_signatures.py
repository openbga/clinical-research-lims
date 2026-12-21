"""The same signing rule protects closeout decisions and both kinds of handoff."""

from datetime import timedelta
from secrets import token_urlsafe

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from accounts.models import SignInEvent, User
from core import release_signing, signoffs
from core.models import AuditEvent, SignOff
from results.services import submit_result
from studies import closeout
from studies.models import Study
from transfers import layout, services
from transfers.models import State, Transfer
from transfers.selectors import preview


@pytest.fixture
def lab(db, monkeypatch, settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = token_urlsafe(24)
    monkeypatch.setenv("DEMO_PASSWORD", password)
    call_command("seed_demo", verbosity=0)
    users = {user.username.removeprefix("demo_"): user for user in User.objects.all()}
    return users, password


def prepared(users):
    actor = users["data_manager"]
    study = Study.objects.get(code="AURORA-01")
    return services.prepare(actor=actor, study_id=study.pk, token=preview(actor, study).token)


def main(response):
    # Exclude the help drawer, which explains both signature states.
    return response.content.split(b"<main", 1)[1].split(b"</main>", 1)[0]


def signature(event, action, response, password):
    approval = signoffs.for_record(event._meta.label_lower, event.pk).get()
    assert approval.request_ref == response["X-Request-ID"]
    assert approval.signed_by == event.actor
    assert approval.meaning == SignOff.Meaning.APPROVED and signoffs.intact(approval)
    audit = AuditEvent.objects.get(action=action, after__signature=approval.pk)
    assert audit.actor == event.actor
    assert password not in approval.content
    assert password not in str(audit.after)
    return signoffs.signed(approval)["record"]


@pytest.mark.requirement("CLS-004")
def test_lock_and_reopening_need_individual_approvals(client, lab, monkeypatch):
    users, password = lab
    study = Study.objects.get(code="ZENITH-03")
    url = reverse("study-closeout", args=[study.pk])
    client.force_login(users["study_manager"])
    sheet = client.get(url).context["sheet"]
    assert sheet.ready
    data = {"intent": "lock", "reason": "Enrollment ended", "token": sheet.token}
    assert client.post(url, data).context["form"].has_error("confirm_password")
    refused = client.post(url, data | {"confirm_password": password + "x"})
    assert password.encode() not in refused.content and b"Incorrect password" in refused.content
    assert not study.closeouts.exists()
    assert not SignOff.objects.filter(record_type="studies.studycloseout").exists()

    saved = client.post(url, data | {"confirm_password": password})
    event = study.closeouts.get()
    facts = signature(event, "study.locked", saved, password)
    assert facts["locked"] and facts["reason"] == data["reason"]
    assert facts["checklist"] == event.checklist and not any(
        event.checklist["outstanding"].values()
    )
    assert client.post(url, {"intent": "reopen", "confirm_password": password}).status_code == 403

    client.force_login(users["supervisor"])
    form = client.get(url).context["form"]
    data = {
        "intent": "reopen",
        "token": form["token"].value(),
        "reason": "Correct setup",
        "approval_reference": "EX-APPROVAL",
    }
    assert client.post(url, data).context["form"].has_error("confirm_password")
    saved = client.post(url, data | {"confirm_password": password})
    facts = signature(study.closeouts.last(), "study.reopened", saved, password)
    assert not facts["locked"] and facts["approval_reference"] == "EX-APPROVAL"
    assert main(client.get(url)).count(b"Signed facts match") == 2

    release_signing.save_rule(
        actor=users["admin"], enabled=False, expected_revision=1, reason="End"
    )
    assert b'name="confirm_password"' not in client.get(url).content
    assert main(client.get(url)).count(b"Signed facts match") == 2
    original = closeout.approval_facts
    monkeypatch.setattr(closeout, "approval_facts", lambda e: original(e) | {"reason": "Other"})
    assert main(client.get(url)).count(b"Signature mismatch") == 2


@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.requirement("TRF-006")
def test_handoffs_sign_frozen_file_and_evidence(client, lab, prior, monkeypatch):
    users, password = lab
    batch = prepared(users)
    actor = users["supervisor" if prior else "data_manager"]
    data = {"reference": "EX-SENT"}
    route = "transfer-handoff"
    if prior:
        route = "transfer-prior-delivery"
        row = batch.rows.first()
        submit_result(
            actor=users["analyst"],
            specimen_id=row.result.specimen_id,
            value="6.401",
            qc="pass",
            expected_revision=row.result.revision,
            reason="Check amendment",
        )
        delivered = batch.prepared_at + timedelta(seconds=10)
        now = delivered + timedelta(minutes=2)
        monkeypatch.setattr(timezone, "now", lambda: now)
        data.update(confirmed="on", reason="Late record", occurred_at=delivered.isoformat())
    client.force_login(actor)
    url = reverse(route, args=[batch.pk])
    page = client.get(url)
    assert batch.checksum.encode() in page.content and b"6 releases" in page.content
    data["token"] = page.context["form"]["token"].value()
    assert client.post(url, data).context["form"].has_error("confirm_password")
    refused = client.post(url, data | {"confirm_password": password + "x"})
    assert b"Incorrect password" in refused.content and password.encode() not in refused.content
    assert SignInEvent.objects.filter(
        user=actor, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    ).exists()
    assert not batch.events.exists()
    if prior:
        with monkeypatch.context() as patch:
            patch.setattr(layout, "csv_bytes", lambda spec, rows: b"Changed")
            detail = reverse("transfer-detail", args=[batch.pk])
            damaged = main(client.get(detail))
            assert b"checksum does not match" in damaged and url.encode() not in damaged
            assert client.get(url).url == detail
    saved = client.post(url, data | {"confirm_password": password})
    event = batch.events.get()
    facts = signature(event, "transfer.sent", saved, password)
    assert facts["batch"] == str(batch) and facts["sha256"] == batch.checksum
    assert facts["releases"] == 6 and facts["reference"] == data["reference"]
    if prior:
        assert facts["occurred_at"] == delivered.isoformat() and facts["reason"] == data["reason"]
    detail = reverse("transfer-detail", args=[batch.pk])
    assert b"Signed facts match" in main(client.get(detail))
    original = services.approval_facts
    monkeypatch.setattr(services, "approval_facts", lambda e, n: original(e, n + 1))
    assert b"Signature mismatch" in main(client.get(detail))
    client.force_login(users["study_manager"])
    assert client.get(detail).status_code in (403, 404)


def test_rule_changes_invalidate_decisions_and_audit_failure_rolls_back(lab, monkeypatch):
    users, password = lab
    batch = prepared(users)
    study = Study.objects.get(code="ZENITH-03")
    manager = users["study_manager"]
    owner = users["data_manager"]
    decision = dict(actor=manager, study_id=study.pk, intent="lock", reason="Complete")
    handoff = dict(
        actor=owner,
        study_id=batch.specification.study_id,
        transfer_id=batch.pk,
        action=State.SENT,
        reference="EX-SENT",
    )
    token = services.handoff_token(owner, batch, release_signing.rule(), False)
    close_token = closeout.checklist(actor=manager, study_id=study.pk).token
    with pytest.raises(ValidationError, match="password"):
        services.record_step(**handoff)
    with pytest.raises(ValidationError, match="password"):
        closeout.decide(**decision, token=close_token)
    with pytest.raises(PermissionDenied):
        services.record_step(**(handoff | {"actor": manager}), confirm_password=password)
    release_signing.save_rule(
        actor=users["admin"], enabled=False, expected_revision=1, reason="End"
    )
    with pytest.raises(ValidationError, match="changed"):
        services.record_step(**handoff, token=token)
    with pytest.raises(ValidationError, match="changed"):
        closeout.decide(**decision, token=close_token)
    release_signing.save_rule(actor=users["admin"], enabled=True, expected_revision=2, reason="New")
    before = SignOff.objects.count()

    def fail(**kwargs):
        assert SignOff.objects.count() == before + 1
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", fail)
    monkeypatch.setattr(closeout, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        services.record_step(**handoff, confirm_password=password)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        closeout.decide(
            **decision,
            token=closeout.checklist(actor=manager, study_id=study.pk).token,
            confirm_password=password,
        )
    assert SignOff.objects.count() == before
    assert not batch.events.exists() and not study.closeouts.exists()


def test_password_changed_while_waiting_for_the_study_refuses_signature(lab, monkeypatch):
    users, password = lab
    batch = prepared(users)
    owner = users["data_manager"]
    check = services._check_step

    def rotate(actor, transfer, action):
        check(actor, transfer, action)
        # Simulate a committed password change after the actor was loaded.
        owner.set_password(token_urlsafe(24))
        User.objects.filter(pk=actor.pk).update(password=owner.password)

    monkeypatch.setattr(services, "_check_step", rotate)
    with pytest.raises(ValidationError, match="password"):
        services.record_step(
            actor=owner,
            study_id=batch.specification.study_id,
            transfer_id=batch.pk,
            action=State.SENT,
            reference="EX-SENT",
            confirm_password=password,
        )
    assert not batch.events.exists()


def test_localized_approvals_and_missing_signature_after_restore(
    client, lab, settings, monkeypatch
):
    users, _ = lab
    client.force_login(users["admin"])
    study = Study.objects.get(code="ZENITH-03")
    close_url = reverse("study-closeout", args=[study.pk])
    handoff = reverse("transfer-handoff", args=[prepared(users).pk])
    delivered = Transfer.objects.get(specification__study__code="ORBIT-02")
    history = reverse("transfer-detail", args=[delivered.pk])
    for code, field, releases, match, title in [
        (
            "es",
            "Su contraseña",
            "6 liberaciones",
            "Los datos firmados coinciden",
            "Firmar decisiones del estudio y entregas al patrocinador",
        ),
        (
            "de",
            "Ihr Passwort",
            "6 Freigaben",
            "Signierte Angaben stimmen überein",
            "Studienentscheidungen und Übergaben an den Sponsor signieren",
        ),
        (
            "fr",
            "Votre mot de passe",
            "6 libérations",
            "Les données signées concordent",
            "Signer les décisions d’étude et les remises au promoteur",
        ),
    ]:
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
        form = main(client.get(handoff)).decode()
        assert field in form and releases in form
        assert field in main(client.get(close_url)).decode()
        assert match in main(client.get(history)).decode()
        assert title in main(client.get(reverse("whats-new"))).decode()
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    monkeypatch.setattr(SignOff.objects, "filter", lambda **kwargs: SignOff.objects.none())
    page = main(client.get(history))
    assert b"Signature mismatch" in page and b"Signed facts match" not in page
