"""API requests use the current credential, account, role and study assignment together."""

import hashlib
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import api_tokens
from accounts.models import ApiToken
from core.models import AccessRecord, AuditEvent
from results.tests.factories import make_grouped_visit
from studies import api
from studies.tests.factories import make_visit


def issue(actor, account, label="Inventory", days=0):
    return api_tokens.issue_token(
        actor=actor,
        account_id=account.pk,
        label=label,
        end_date=timezone.localdate() + timedelta(days=days),
    )


def url(study):
    return reverse("api-study-visits", args=[study.pk])


@pytest.fixture
def admin(staff):
    return staff("issuer", "admin")


@pytest.fixture
def reader(staff):
    return staff("monitor", "data_manager")


@pytest.mark.requirement("API-005")
@pytest.mark.parametrize("change", ["role_removed", "deactivated"])
def test_issue_rechecks_eligibility_after_account_changes(admin, reader, change):
    assert api_tokens.eligible_accounts().filter(pk=reader.pk).exists()
    if change == "role_removed":
        reader.groups.clear()
    else:
        reader.is_active = False
        reader.save()
    with pytest.raises(ValidationError):
        issue(admin, reader)
    assert not ApiToken.objects.exists()
    assert not AuditEvent.objects.filter(action="api_token.issued").exists()


@pytest.mark.requirement("API-005", "API-009")
def test_issue_checks_current_roles_dates_and_unique_live_labels(admin, reader, closeout_team):
    with pytest.raises(PermissionDenied):
        issue(reader, reader)
    with pytest.raises(ValidationError):
        issue(admin, closeout_team.portal)
    for label, days in [(" ", 0), ("x" * 65, 0), ("two\nlines", 0), ("a", -1), ("a", 366)]:
        with pytest.raises(ValidationError):
            issue(admin, reader, label, days)
    token, secret = issue(admin, reader, days=365)
    assert token.digest == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in str(ApiToken.objects.values().get())
    assert api_tokens.visible_tokens(reader).get().last_used_at is None
    with pytest.raises(ValidationError):
        issue(admin, reader, " inventory ")
    with pytest.raises(PermissionDenied):
        api_tokens.revoke_token(actor=closeout_team.manager, token_id=token.pk)
    api_tokens.revoke_token(actor=reader, token_id=token.pk)
    with pytest.raises(ValidationError):
        api_tokens.revoke_token(actor=admin, token_id=token.pk)
    events = AuditEvent.objects.filter(object_type="accounts.apitoken").order_by("action")
    assert list(events.values_list("action", "actor_id", "object_id")) == [
        ("api_token.issued", admin.pk, str(token.pk)),
        ("api_token.revoked", reader.pk, str(token.pk)),
    ]
    assert all(value not in str(list(events.values())) for value in (secret, token.digest))
    replacement, new_secret = issue(admin, reader)
    assert replacement.pk != token.pk and secret != new_secret
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        issue(admin, reader, "New")


@pytest.mark.requirement("API-010")
def test_audit_failure_rolls_back_issue_and_revoke(admin, reader, monkeypatch):
    token, _ = issue(admin, reader)
    record_event = api_tokens.record_event

    def fail(**kwargs):
        record_event(**kwargs)
        raise RuntimeError("History unavailable")

    monkeypatch.setattr(api_tokens, "record_event", fail)
    with pytest.raises(RuntimeError):
        issue(admin, reader, "Second")
    with pytest.raises(RuntimeError):
        api_tokens.revoke_token(actor=admin, token_id=token.pk)
    saved = ApiToken.objects.get()
    assert saved.pk == token.pk and saved.revoked_at is None and saved.revoked_by_id is None
    event = AuditEvent.objects.get(object_type="accounts.apitoken")
    assert event.action == "api_token.issued" and event.object_id == str(token.pk)


@pytest.mark.requirement("API-007", "API-012")
@pytest.mark.parametrize("revoker", ["owner", "administrator"])
def test_rotation_retires_only_the_old_token(client, admin, reader, study, revoker):
    study.members.create(user=reader)
    old, original = issue(admin, reader)
    replacement, new_secret = issue(admin, reader, "Replacement")

    def read(secret):
        return client.get(url(study), HTTP_AUTHORIZATION="Bearer " + secret)

    assert read(original).status_code == 200
    assert read(new_secret).status_code == 200
    actor = reader if revoker == "owner" else admin
    api_tokens.revoke_token(actor=actor, token_id=old.pk)
    assert read(original).status_code == 401
    response = read(new_secret)
    assert response.status_code == 200
    record = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
    assert record.api_token_id == replacement.pk and record.account == reader


@pytest.mark.requirement("API-001")
def test_authorization_ignores_session_and_tracks_changes(client, admin, reader, study):
    member = study.members.create(user=reader)
    token, secret = issue(admin, reader)
    client.force_login(admin)
    for header in ["", "Basic " + secret, "Bearer " + secret + "x", "Bearer " + "x" * 43]:
        denied = client.get(url(study), HTTP_AUTHORIZATION=header)
        assert denied.status_code == 401 and denied["WWW-Authenticate"] == "Bearer"
    assert client.get(url(study), {"token": secret}).status_code == 401
    assert not AccessRecord.objects.exists()
    client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
    page = client.get(url(study))
    assert page.json() == {"study_id": study.pk, "visits": [], "next_after": None}
    assert "no-store" in page["Cache-Control"]
    record = AccessRecord.objects.get(request_ref=page["X-Request-ID"])
    assert record.account == reader and record.api_token_label == token.label
    assert record.object_type == "studies.study" and record.object_id == str(study.pk)
    assert api_tokens.visible_tokens(reader).get().last_used_at == record.occurred_at
    member.is_active = False
    member.save()
    denied = client.get(url(study))
    assert denied.status_code == 404
    assert denied.json() == client.get(reverse("api-study-visits", args=[99999999])).json()
    refusal = AccessRecord.objects.get(request_ref=denied["X-Request-ID"])
    assert refusal.api_token_id == token.pk and refusal.object_type == "accounts.apitoken"
    member.is_active = True
    member.save()
    assert client.get(url(study)).status_code == 200
    reader.groups.clear()
    assert client.get(url(study)).status_code == 401
    api_tokens.revoke_token(actor=reader, token_id=token.pk)


@pytest.mark.requirement("API-002")
def test_cancelled_credentials_and_sessionless_requests(client, admin, reader, study):
    study.members.create(user=reader)
    token, secret = issue(admin, reader)
    client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
    strict = Client(enforce_csrf_checks=True, HTTP_AUTHORIZATION="Bearer " + secret)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(strict, method)(url(study)).status_code == 403
    for method in ("post", "put", "patch", "delete", "head", "options"):
        assert getattr(client, method)(url(study)).status_code == 405
    assert client.get(reverse("study-detail", args=[study.pk])).status_code != 200
    assert client.get(url(study)).status_code == 200
    api_tokens.revoke_token(actor=admin, token_id=token.pk)
    assert client.get(url(study)).status_code == 401
    token, secret = issue(admin, reader)
    client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
    ApiToken.objects.filter(pk=token.pk).update(ends_at=timezone.now() - timedelta(days=1))
    assert client.get(url(study)).status_code == 401
    _, secret = issue(admin, reader)
    client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
    reader.is_active = False
    reader.save()
    assert client.get(url(study)).status_code == 401


@pytest.mark.requirement("API-003")
def test_page_contract_includes_plans_and_receipts_without_results(
    client, admin, closeout_received, monkeypatch
):
    team = closeout_received
    later = make_visit(study=team.study)
    _, secret = issue(admin, team.analyst)
    client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
    path = url(team.study)
    for query in ["after=-1", "after=1&after=2", "after=x", "after=9223372036854775808", "all=1"]:
        assert client.get(path + "?" + query).status_code == 400
    monkeypatch.setattr(api, "PAGE_SIZE", 1)
    first = client.get(path).json()
    assert first["next_after"] == team.visit.pk
    (visit,) = first["visits"]
    assert set(visit) == {
        "id",
        "participant_code",
        "visit",
        "time_point",
        "scheduled_on",
        "status",
        "containers",
    }
    assert visit["participant_code"] == team.visit.participant.code
    assert visit["visit"] == "Baseline" and visit["time_point"] == "Morning"
    received, missing = visit["containers"]
    assert set(received) == {
        "requirement_id",
        "specimen_type",
        "barcode",
        "status",
        "received_at",
        "storage",
    }
    assert received["status"] == "accepted" and received["received_at"]
    assert received["barcode"] == team.line.barcode
    assert missing["status"] == "missing" and missing["received_at"] is None
    second = client.get(path, {"after": first["next_after"]}).json()
    assert second["next_after"] is None
    (planned,) = second["visits"]
    assert planned["id"] == later.pk
    assert [c["status"] for c in planned["containers"]] == ["expected", "expected"]


def test_limits_are_per_token_and_failed_attempts_per_address(client, admin, study, monkeypatch):
    monkeypatch.setattr(api_tokens, "LIMITS", {"read": "1/m/key", "failed": "1/m/ip"})
    assert client.get(url(study)).status_code == 401
    assert client.get(url(study)).status_code == 429
    for label in ("First", "Second"):
        token, secret = issue(admin, admin, label)
        client.defaults["HTTP_AUTHORIZATION"] = "Bearer " + secret
        assert client.get(url(study)).status_code == 200
        limited = client.get(url(study))
        assert limited.status_code == 429 and limited["Retry-After"] == "60"
        assert (
            AccessRecord.objects.get(request_ref=limited["X-Request-ID"]).api_token_id == token.pk
        )


@pytest.mark.requirement("API-004")
def test_revocation_during_rate_check_is_seen_before_read(client, admin, study, monkeypatch):
    token, secret = issue(admin, admin)

    def revoke(*args, **kwargs):
        api_tokens.revoke_token(actor=admin, token_id=token.pk)
        return True

    monkeypatch.setattr(api_tokens.ratelimit, "consume", revoke)
    assert client.get(url(study), HTTP_AUTHORIZATION="Bearer " + secret).status_code == 401
    assert not AccessRecord.objects.exists()


def test_grouped_tests_share_one_container_and_pages_use_bounded_queries(
    reader, django_assert_num_queries
):
    visit = make_grouped_visit(reader)
    study = visit.participant.study
    for _ in range(api.PAGE_SIZE):
        make_visit(study=study, site=visit.participant.site)
    with django_assert_num_queries(3):
        first = api._page(study, 0)
    assert len(first["visits"]) == api.PAGE_SIZE
    assert first["next_after"] == first["visits"][-1]["id"]
    assert all(len(row["containers"]) == 2 for row in first["visits"])
    assert visit.plan.requirements.count() == 4


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("API-008")
def test_concurrent_issue_for_one_label_creates_only_one_credential(admin, reader):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections

    ready = Barrier(2)

    def submit(label):
        try:
            ready.wait(timeout=10)
            issue(admin, reader, label, days=1)
            return True
        except ValidationError as error:
            assert "already has an active token" in str(error)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ("Inventory", "inventory"))) == [False, True]
    assert ApiToken.objects.count() == 1
    assert AuditEvent.objects.filter(action="api_token.issued").count() == 1


@pytest.mark.requirement("API-011")
def test_expiry_keeps_the_original_instant_when_the_laboratory_moves(admin, reader, settings):
    from accounts import grant_ends

    settings.TIME_ZONE = "Pacific/Auckland"
    day = grant_ends.database_today() + timedelta(days=3)
    token, _ = api_tokens.issue_token(
        actor=admin, account_id=reader.pk, label="Inventory", end_date=day
    )
    assert token.ends_at == grant_ends.end_of(day)
    settings.TIME_ZONE = "America/Los_Angeles"
    saved = api_tokens.visible_tokens(reader).get()
    assert saved.ends_at == token.ends_at and not saved.expired
    assert saved.end_date == day
