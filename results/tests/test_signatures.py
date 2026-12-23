"""One password per release, including corrections and selected observations."""

from secrets import token_urlsafe

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse

from accounts.models import SignInEvent
from core import release_signing, signoffs
from core.models import AuditEvent, SignOff
from results import services, signatures
from results.models import ResultReview
from results.tests.factories import worker
from results.tests.test_masking import masking_decisions
from results.tests.test_ranges import main
from results.tests.test_repeats import ask, enter
from results.tests.test_request_views import proof, url
from results.tests.test_services import review, state, submit


@pytest.fixture
def signing(team):
    admin = worker("admin")
    release_signing.save_rule(
        actor=admin, enabled=True, expected_revision=0, reason="Require signatures"
    )
    password = token_urlsafe(20)
    team.reviewer.first_name = "Demo"
    team.reviewer.last_name = "Reader"
    team.reviewer.set_password(password)
    team.reviewer.save()
    return password


@pytest.mark.requirement("SIG-005", "SIG-009")
def test_password_is_fresh_and_never_echoed_or_saved_with_the_result(team, signing, client):
    result = submit(team, value="1.2300")
    row = team.specimen.test_requests.get()
    client.force_login(team.reviewer)
    post = proof(client, row, "review") | {"decision": "release"}
    path = url(row, "review")
    assert b"Enter your password again" in client.post(path, post).content
    refused = client.post(path, post | {"confirm_password": signing + "x"})
    assert b"Incorrect password." in refused.content and signing.encode() not in refused.content
    assert (
        SignInEvent.objects.filter(
            user=team.reviewer, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED, factor="password"
        ).count()
        == 1
    )
    assert not ResultReview.objects.exists() and not SignOff.objects.exists()
    assert not AuditEvent.objects.filter(action="result.released").exists()
    assert state(team) == "review"

    saved = client.post(path, post | {"confirm_password": signing})
    assert saved.url == url(row)
    signature = signoffs.for_record("results.result", result.pk).get()
    assert signature.request_ref == saved["X-Request-ID"]
    assert signature.meaning == "approved" and signoffs.intact(signature)
    signed = signoffs.signed(signature)
    assert signed["signer"] == {
        "id": team.reviewer.pk,
        "name": "Demo Reader",
        "username": "reviewer",
        "roles": "Reviewer",
    }
    assert signed["record"] == {
        "study": team.study.code,
        "participant": team.visit.participant.code,
        "visit_id": team.visit.pk,
        "visit": team.visit.label,
        "barcode": team.specimen.barcode,
        "test": "MX1",
        "revision": 1,
        "reported_id": result.pk,
        "reported_revision": 1,
        "value": "1.2300",
        "unit": "AU",
        "decision": "release",
        "review": result.review.pk,
        "reason": "",
    }
    event = AuditEvent.objects.get(action="result.released")
    assert event.after == {"review": result.review.pk, "revision": 1, "signature": signature.pk}
    assert signing not in signature.content
    stale = client.post(path, post | {"confirm_password": signing, "reason": "Kept text"})
    assert b"Kept text" in stale.content and signing.encode() not in stale.content
    assert SignOff.objects.count() == 1
    for write in (
        lambda: SignOff.objects.update(signer_name="Rewrite"),
        SignOff.objects.all().delete,
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            write()


@pytest.mark.requirement("RES-009")
def test_correction_needs_its_own_signature_and_preserves_history(team, signing, client):
    first = submit(team)
    review(team, confirm_password=signing)
    team.reviewer.last_name = "Newname"
    team.reviewer.save()
    second = submit(team, value="2.00", expected_revision=1, reason="Source correction")
    with pytest.raises(ValidationError, match="password"):
        review(team, expected_revision=2)
    review(team, expected_revision=2, confirm_password=signing)
    assert list(SignOff.objects.order_by("pk").values_list("record_id", "signer_name")) == [
        (first.pk, "Demo Reader"),
        (second.pk, "Demo Newname"),
    ]
    release_signing.save_rule(
        actor=worker("admin", "another"), enabled=False, expected_revision=1, reason="Trial over"
    )
    client.force_login(team.analyst)
    detail = reverse("result-detail", args=[team.specimen.pk])
    page = main(client.get(detail))
    assert page.count(b"Signed facts match") == 3 and b"Demo Reader" in page
    masking_decisions(team)()
    page = main(client.get(detail))
    assert b"Masked" in page and b"Approved" not in page and b"Demo Reader" not in page


@pytest.mark.requirement("SIG-008")
def test_repeat_signs_the_selected_value_and_detects_drift(team, signing, client, monkeypatch):
    first = submit(team, value="2.040")
    second = enter(team, first, "2.10", repeat=ask(team, first))
    review(
        team,
        expected_revision=2,
        reported_id=first.pk,
        reason="Original confirmed",
        confirm_password=signing,
    )
    signature = SignOff.objects.get(record_id=second.pk)
    facts = signoffs.signed(signature)["record"]
    assert (facts["value"], facts["reported_id"], facts["revision"]) == ("2.040", first.pk, 2)
    client.force_login(team.reviewer)
    detail = url(team.specimen.test_requests.get())
    assert main(client.get(detail)).count(b"Signed facts match") == 2
    original = signatures._facts
    monkeypatch.setattr(signatures, "_facts", lambda *args: original(*args) | {"value": "2.10"})
    assert main(client.get(detail)).count(b"Signature mismatch") == 2


@pytest.mark.requirement("SIG-004", "SIG-007")
def test_return_is_unsigned_and_rule_changes_invalidate_pending_reviews(team, signing, client):
    submit(team)
    client.force_login(team.reviewer)
    row = team.specimen.test_requests.get()
    post = proof(client, row, "review") | {"decision": "release", "confirm_password": signing}
    admin = worker("admin", "another")
    for version, enabled in enumerate((False, True), 1):
        release_signing.save_rule(
            actor=admin, enabled=enabled, expected_revision=version, reason="Change"
        )
    page = client.post(url(row, "review"), post).content
    assert b"Changes not saved" in page and signing.encode() not in page
    assert not ResultReview.objects.exists()
    review(team, decision="return", reason="Please check")
    assert state(team) == "returned"
    assert not SignOff.objects.exists()


@pytest.mark.requirement("SIG-005", "SIG-006")
def test_service_rechecks_password_and_permissions(team, signing, monkeypatch):
    submit(team)
    with pytest.raises(ValidationError, match="password"):
        review(team)
    with pytest.raises(PermissionDenied):
        review(team, actor=team.analyst)
    with pytest.raises(ValidationError, match="Incorrect password"):
        review(team, confirm_password=signing + "x")
    assert SignInEvent.objects.filter(kind=SignInEvent.Kind.REAUTHENTICATION_FAILED).exists()
    assert state(team) == "review"
    assert not ResultReview.objects.exists() and not SignOff.objects.exists()

    verify = release_signing.verify_password

    def change_password(actor, password):
        checked = verify(actor, password)
        actor.set_password(token_urlsafe(20))
        actor.save()
        return checked

    monkeypatch.setattr(release_signing, "verify_password", change_password)
    with pytest.raises(ValidationError, match="password"):
        review(team, confirm_password=signing)
    assert not ResultReview.objects.exists() and not SignOff.objects.exists()


@pytest.mark.requirement("SIG-010")
def test_signed_release_can_be_retried_after_audit_failure(team, signing, monkeypatch):
    result = submit(team)
    events = AuditEvent.objects.filter(action="result.released")
    record_event = services.record_event

    def fail(**kwargs):
        event = record_event(**kwargs)
        assert event.after["signature"] == SignOff.objects.get().pk
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            review(team, confirm_password=signing)
    assert not events.exists()
    assert state(team) == "review"
    assert not ResultReview.objects.exists() and not SignOff.objects.exists()

    saved = review(team, confirm_password=signing)
    assert state(team) == "released"
    assert ResultReview.objects.get() == saved
    signature = SignOff.objects.get()
    assert signature.record_id == saved.result_id == result.pk
    event = events.get()
    assert event.object_id == str(result.pk)
    assert event.after == {
        "review": saved.pk,
        "revision": result.revision,
        "signature": signature.pk,
    }


def test_signed_legacy_route_requires_current_form_and_localizes_history(
    team, signing, client, settings
):
    submit(team)
    client.force_login(team.reviewer)
    path = reverse("result-review", args=[team.specimen.pk])
    data = {"decision": "release", "expected_revision": 1, "confirm_password": signing}
    refused = client.post(path, data)
    assert b"Changes not saved" in refused.content and signing.encode() not in refused.content
    assert not ResultReview.objects.exists()
    row = team.specimen.test_requests.get()
    labels = {
        "es": ("Su contraseña", "Aprobado", "Los datos firmados coinciden"),
        "de": ("Ihr Passwort", "Genehmigt", "Signierte Angaben stimmen überein"),
        "fr": ("Votre mot de passe", "Approuvée", "Les données signées concordent"),
    }
    for language, (label, approved, _) in labels.items():
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        form = main(client.get(path)).decode()
        assert label in form and approved in form
    saved = client.post(path, data | proof(client, row, "review", legacy=True))
    assert saved.status_code == 302
    for language, (_, approved, matches) in labels.items():
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        page = main(client.get(saved.url)).decode()
        assert page.count(f"{approved}</strong> · Demo Reader") == 2
        assert page.count(matches) == 2
