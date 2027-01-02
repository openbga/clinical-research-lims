"""Email notices to the account holder about changes to how their account signs in
(accounts.security_notices): recorded in the change's transaction, worded at sending from the
account and the laboratory's security contact as they are then. All data is synthetic."""

import time

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import (
    SECRET_SESSION_KEY,
    TOTP,
    format_hotp_value,
    generate_totp_secret,
    hotp_value,
    yield_hotp_counters_from_time,
)
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client as HttpClient
from django.urls import resolve, reverse

from accounts import compromised, mfa_views, security_notices
from accounts.models import AccountSession, CompromisedPassword, SignInEvent, User
from core.models import AuditEvent, Lab, LabContact
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"
DUMMY = "django.core.mail.backends.dummy.EmailBackend"
LAB = "Example Reference Laboratory"
SITE = "https://clinical-research-lims.example.invalid"
SUBJECT_ADDED = f"{LAB}: an authenticator app was added to your account"


@pytest.fixture(autouse=True)
def email_on(settings):
    """Email on (Django's in-memory backend), the laboratory's name and a public address."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    settings.EMAIL_BACKEND = LOCMEM
    settings.PUBLIC_URL = SITE
    Lab.objects.update_or_create(pk=1, defaults={"name": LAB})
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def person(make_user):
    return make_user("notice_person", "analyst")


@pytest.fixture
def owner(make_user):
    return make_user("notice_owner", is_staff=True, is_superuser=True)


@pytest.fixture
def security_contact(db):
    return LabContact.objects.create(
        kind=LabContact.Kind.SECURITY,
        name="Information Security Office",
        email="security@example.invalid",
        phone="555-0100",
    )


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    """Run what a change registers for after its commit (the outbox's first attempt, allauth's
    messages), as a real commit would."""
    return lambda: django_capture_on_commit_callbacks(execute=True)


def code_for(secret):
    """The app's current code, with at least 5 seconds of its period left."""
    left = 30 - time.time() % 30
    if left < 5:
        time.sleep(left + 0.2)
    return format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))


def browser_for(user, *, reauthenticated=True):
    """A signed-in browser; re-authenticated with the password just now unless told otherwise."""
    browser = HttpClient()
    browser.force_login(user)
    if reauthenticated:
        response = browser.post(reverse("account_reauthenticate"), {"password": PASSWORD})
        assert response.status_code == 302, response.content[:300]
    return browser


def enrol(user):
    """An authenticator app and recovery codes, as adding an app leaves them."""
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    codes = RecoveryCodes.activate(user)
    return secret, codes.get_unused_codes()


def notice_of(user):
    notices = list(Notice.objects.filter(topic=security_notices.TOPIC, recipient=user))
    assert len(notices) == 1, notices
    return notices[0]


def only_mail():
    assert len(mail.outbox) == 1, [m.subject for m in mail.outbox]
    return mail.outbox[0]


def assert_nothing_secret(text, *secrets):
    for secret in secrets:
        assert secret not in text
    assert "127.0.0.1" not in text  # the test client's address
    assert "Mozilla" not in text and "user agent" not in text.lower()


def assert_data_is_codes_only(notice):
    assert set(notice.data) <= {"at", "by", "types", "mark"}
    assert notice.reference == "Account"
    assert notice.object_id == notice.recipient_id


def activate(browser, committed):
    page = browser.get(reverse("mfa_activate_totp"))
    assert page.status_code == 200
    secret = browser.session[SECRET_SESSION_KEY]
    with committed():
        response = browser.post(reverse("mfa_activate_totp"), {"code": code_for(secret)})
    return secret, response


# --- the routes ---------------------------------------------------------------------------------


def test_the_pages_that_change_factors_are_served_here_at_allauths_paths():
    expected = {
        "mfa_activate_totp": ("/accounts/2fa/totp/activate/", mfa_views.activate_totp),
        "mfa_deactivate_totp": ("/accounts/2fa/totp/deactivate/", mfa_views.deactivate_totp),
        "mfa_generate_recovery_codes": (
            "/accounts/2fa/recovery-codes/generate/",
            mfa_views.generate_recovery_codes,
        ),
    }
    for name, (path, view) in expected.items():
        assert reverse(name) == path
        assert resolve(path).func is view
    # The other two-factor pages stay allauth's.
    assert resolve(reverse("mfa_view_recovery_codes")).func.__module__.startswith("allauth.")


# --- added by the person ------------------------------------------------------------------------


@pytest.mark.requirement("ACC-094")
def test_activation_requires_confirmation_again_if_it_expires_before_submit(person, committed):
    browser = browser_for(person)
    url = reverse("mfa_activate_totp")
    assert browser.get(url).status_code == 200
    session = browser.session
    confirmation = session[AUTHENTICATION_METHODS_SESSION_KEY][-1]
    assert confirmation["reauthenticated"] and confirmation["method"] == "password"
    confirmation["at"] -= account_settings.REAUTHENTICATION_TIMEOUT + 1
    session.save()

    with committed():
        response = browser.post(url, {"code": code_for(session[SECRET_SESSION_KEY])})
    assert response.status_code == 302
    assert response.url.split("?")[0] == reverse("account_reauthenticate")
    assert not Authenticator.objects.filter(user=person).exists()
    assert not AuditEvent.objects.exists() and not Notice.objects.exists() and mail.outbox == []


@pytest.mark.requirement("ACC-095")
def test_invalid_app_code_leaves_the_account_unchanged(person, committed):
    browser = browser_for(person)
    url = reverse("mfa_activate_totp")
    assert browser.get(url).status_code == 200
    with committed():
        response = browser.post(url, {"code": "invalid"})
    assert response.status_code == 200
    assert response.context["form"].has_error("code", "incorrect_code")
    assert not Authenticator.objects.filter(user=person).exists()
    assert not AuditEvent.objects.exists() and not Notice.objects.exists() and mail.outbox == []


@pytest.mark.requirement("ACC-097", "ACC-098")
def test_adding_an_app_records_one_notice_with_both_events_and_sends_it(
    person, security_contact, committed
):
    browser = browser_for(person)
    secret, response = activate(browser, committed)
    # allauth's flow, redirect and message are unchanged.
    assert response.status_code == 302 and response.url == reverse("mfa_view_recovery_codes")
    totp = Authenticator.objects.get(user=person, type=Authenticator.Type.TOTP)
    codes = Authenticator.objects.get(user=person, type=Authenticator.Type.RECOVERY_CODES)
    secrets = (secret, totp.data["secret"], codes.data["seed"], *codes.wrap().get_unused_codes())

    notice = notice_of(person)
    assert notice.events == ["authenticator_added", "recovery_codes_replaced"]
    assert notice.data["by"] == "self"
    assert notice.data["types"] == ["recovery_codes", "totp"]
    assert_data_is_codes_only(notice)
    assert notice.status == NoticeStatus.SENT

    sent = only_mail()
    assert sent.to == [person.email]
    assert sent.subject == SUBJECT_ADDED
    body = sent.body
    assert f"An authenticator app was added to your account {person.username} on " in body
    assert " UTC." in body
    assert "New recovery codes were issued with it." in body
    assert (
        "contact the laboratory's security contact, Information Security Office "
        "(security@example.invalid, 555-0100) straight away." in body
    )
    assert LAB in body and SITE in body
    assert_nothing_secret(sent.subject + body + str(notice.data), *secrets)

    event = AuditEvent.objects.get(action="account.authenticator_added")
    assert event.actor == person
    assert (event.object_type, event.object_id) == ("accounts.user", str(person.pk))
    added = event.after["authenticators"]
    assert [(a["authenticator_id"], a["type"]) for a in added] == [
        (totp.pk, "totp"),
        (codes.pk, "recovery_codes"),
    ]
    assert_nothing_secret(str(event.before) + str(event.after) + event.reason, *secrets)


@pytest.mark.requirement("ACC-099")
def test_adding_an_app_keeps_existing_recovery_codes(person, committed):
    original = RecoveryCodes.activate(person)
    unused = original.get_unused_codes()
    browser = browser_for(person)
    _, response = activate(browser, committed)
    assert response.status_code == 302 and response.url == reverse("mfa_index")
    factors = Authenticator.objects.filter(user=person)
    app = factors.get(type=Authenticator.Type.TOTP)
    kept = factors.get(type=Authenticator.Type.RECOVERY_CODES)
    assert kept.pk == original.instance.pk and kept.wrap().get_unused_codes() == unused
    event = AuditEvent.objects.get(action="account.authenticator_added")
    assert [(a["authenticator_id"], a["type"]) for a in event.after["authenticators"]] == [
        (app.pk, "totp")
    ]
    notice = notice_of(person)
    assert notice.events == ["authenticator_added"] and notice.data["types"] == ["totp"]
    sent = only_mail()
    assert sent.to == [person.email] and sent.subject == SUBJECT_ADDED
    assert "recovery codes" not in sent.body.lower()


@pytest.mark.django_db(transaction=True)
def test_with_real_commits_allauths_message_shows_and_the_notice_is_sent(make_user):
    """No test transaction around the request: the change commits when the view's block ends, so
    allauth's after-commit message and the outbox's first attempt run then, in the request."""
    Lab.objects.update_or_create(pk=1, defaults={"name": LAB})
    person = make_user("committing_person", "analyst")
    browser = browser_for(person)
    browser.get(reverse("mfa_activate_totp"))
    secret = browser.session[SECRET_SESSION_KEY]
    response = browser.post(reverse("mfa_activate_totp"), {"code": code_for(secret)})
    assert response.status_code == 302 and response.url == reverse("mfa_view_recovery_codes")
    shown = [str(m) for m in browser.get(response.url).context["messages"]]
    assert any("recovery codes" in m.lower() for m in shown), shown
    assert notice_of(person).status == NoticeStatus.SENT
    assert only_mail().subject == SUBJECT_ADDED


@pytest.mark.requirement("ACC-100")
def test_a_change_that_rolls_back_leaves_no_notice(person, committed, monkeypatch):
    failure = RuntimeError("audit store unavailable")

    def fail(**kwargs):
        raise failure

    monkeypatch.setattr(mfa_views, "record_event", fail)
    browser = browser_for(person)
    browser.raise_request_exception = False
    _secret, response = activate(browser, committed)
    assert response.status_code == 500 and response.exc_info[1] is failure
    assert not Authenticator.objects.filter(user=person).exists()
    assert not AuditEvent.objects.exists() and not Notice.objects.exists() and mail.outbox == []


@pytest.mark.requirement("ACC-101")
@pytest.mark.django_db(transaction=True)
def test_failed_activation_notice_rolls_back_both_factors_and_allows_retry(person, monkeypatch):
    browser = browser_for(person)
    url = reverse("mfa_activate_totp")
    factors = Authenticator.objects.filter(user=person)
    events = AuditEvent.objects.filter(action="account.authenticator_added")
    record = security_notices.record

    def submit():
        assert browser.get(url).status_code == 200
        return browser.post(url, {"code": code_for(browser.session[SECRET_SESSION_KEY])})

    def check_activation():
        app = factors.get(type=Authenticator.Type.TOTP)
        codes = factors.get(type=Authenticator.Type.RECOVERY_CODES)
        assert {a["authenticator_id"] for a in events.get().after["authenticators"]} == {
            app.pk,
            codes.pk,
        }
        notice = notice_of(person)
        assert notice.events == ["authenticator_added", "recovery_codes_replaced"]
        return notice

    def fail_after_recording(*args, **kwargs):
        record(*args, **kwargs)
        check_activation()
        assert mail.outbox == []
        raise RuntimeError("Notice unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(security_notices, "record", fail_after_recording)
        with pytest.raises(RuntimeError, match="Notice unavailable"):
            submit()

    assert not factors.exists() and not events.exists()
    assert not Notice.objects.exists() and mail.outbox == []

    response = submit()
    assert response.status_code == 302 and response.url == reverse("mfa_view_recovery_codes")
    assert check_activation().status == NoticeStatus.SENT
    assert only_mail().to == [person.email]


@pytest.mark.requirement("ACC-096")
def test_an_app_added_meanwhile_is_not_added_again(person, rf, committed):
    # Added in another tab after allauth checked, before this save took the account's lock.
    original = TOTP.activate(person, generate_totp_secret()).instance
    view = mfa_views.ActivateTOTPView()
    view.request = rf.post(reverse("mfa_activate_totp"))
    view.request.user = person
    with committed():
        response = view.form_valid(form=None)  # decided under the lock, before allauth's flow
    assert response.url == reverse("mfa_deactivate_totp")
    kept = Authenticator.objects.get(user=person)
    assert kept.pk == original.pk and kept.data == original.data
    assert not Notice.objects.exists() and not AuditEvent.objects.exists() and mail.outbox == []


# --- new recovery codes -------------------------------------------------------------------------


@pytest.mark.requirement("ACC-058", "ACC-059")
def test_new_recovery_codes_record_a_notice_and_an_audit_event(person, committed):
    secret, old_codes = enrol(person)
    old = Authenticator.objects.get(user=person, type=Authenticator.Type.RECOVERY_CODES)
    browser = browser_for(person)
    with committed():
        response = browser.post(reverse("mfa_generate_recovery_codes"))
    assert response.status_code == 302 and response.url == reverse("mfa_view_recovery_codes")
    new = Authenticator.objects.get(user=person, type=Authenticator.Type.RECOVERY_CODES)
    assert new.pk != old.pk
    new_codes = new.wrap().get_unused_codes()
    assert new_codes and new_codes != old_codes
    secrets = (secret, old.data["seed"], new.data["seed"], *old_codes, *new_codes)

    notice = notice_of(person)
    assert notice.events == ["recovery_codes_replaced"]
    assert notice.data["types"] == ["recovery_codes"] and notice.data["by"] == "self"
    assert_data_is_codes_only(notice)
    assert notice.status == NoticeStatus.SENT

    sent = only_mail()
    assert sent.to == [person.email]
    assert sent.subject == f"{LAB}: new recovery codes were issued for your account"
    assert f"New recovery codes were issued for your account {person.username} on " in sent.body
    assert "Any earlier recovery codes no longer work." in sent.body
    assert "your laboratory's administrator" in sent.body  # no security contact recorded
    assert_nothing_secret(sent.subject + sent.body + str(notice.data), *secrets)

    event = AuditEvent.objects.get(action="account.recovery_codes_replaced")
    assert event.actor == person
    assert (event.object_type, event.object_id) == ("accounts.user", str(person.pk))
    assert [a["authenticator_id"] for a in event.before["authenticators"]] == [old.pk]
    assert [a["authenticator_id"] for a in event.after["authenticators"]] == [new.pk]
    assert_nothing_secret(str(event.before) + str(event.after) + event.reason, *secrets)


@pytest.mark.requirement("ACC-057")
@pytest.mark.parametrize("removal", ["before_post", "after_validation"])
def test_new_codes_are_refused_once_the_app_is_gone(person, committed, monkeypatch, removal):
    enrol(person)
    factors = Authenticator.objects.filter(user=person)
    app = factors.get(type=Authenticator.Type.TOTP)
    original = factors.get(type=Authenticator.Type.RECOVERY_CODES)
    browser = browser_for(person)
    url = reverse("mfa_generate_recovery_codes")
    assert browser.get(url).status_code == 200
    if removal == "before_post":
        app.delete()
    else:
        view = mfa_views.GenerateRecoveryCodesView
        save = view.form_valid

        def remove_then_save(self, form):
            app.delete()
            return save(self, form)

        monkeypatch.setattr(view, "form_valid", remove_then_save)

    with committed():
        response = browser.post(url)
    assert response.status_code == 200
    assert response.context["form"].has_error("__all__", "cannot_generate_recovery_codes")
    remaining = factors.get()
    assert remaining.pk == original.pk and remaining.data == original.data
    assert not Notice.objects.exists() and not AuditEvent.objects.exists()
    assert mail.outbox == []


@pytest.mark.requirement("ACC-060")
@pytest.mark.django_db(transaction=True)
def test_failed_notice_rolls_back_recovery_code_replacement_and_allows_retry(person, monkeypatch):
    _, old_codes = enrol(person)
    codes = Authenticator.objects.filter(user=person, type=Authenticator.Type.RECOVERY_CODES)
    original = codes.get()
    events = AuditEvent.objects.filter(action="account.recovery_codes_replaced")
    browser = browser_for(person)
    url = reverse("mfa_generate_recovery_codes")
    record = security_notices.record

    def fail_after_recording(*args, **kwargs):
        notice = record(*args, **kwargs)
        assert notice.events == ["recovery_codes_replaced"]
        replacement = codes.get()
        assert replacement.pk != original.pk
        assert events.get().after["authenticators"][0]["authenticator_id"] == replacement.pk
        assert mail.outbox == []
        raise RuntimeError("Notice unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(security_notices, "record", fail_after_recording)
        with pytest.raises(RuntimeError, match="Notice unavailable"):
            browser.post(url)

    restored = codes.get()
    assert restored.pk == original.pk and restored.wrap().get_unused_codes() == old_codes
    assert not events.exists() and not Notice.objects.exists() and mail.outbox == []

    response = browser.post(url)
    assert response.status_code == 302 and response.url == reverse("mfa_view_recovery_codes")
    replacement = codes.get()
    assert replacement.pk != original.pk
    new_codes = replacement.wrap().get_unused_codes()
    assert new_codes and new_codes != old_codes
    event = events.get()
    assert event.before["authenticators"][0]["authenticator_id"] == original.pk
    assert event.after["authenticators"][0]["authenticator_id"] == replacement.pk
    notice = notice_of(person)
    assert notice.events == ["recovery_codes_replaced"] and notice.status == NoticeStatus.SENT
    assert only_mail().to == [person.email]


# --- removed by the person ----------------------------------------------------------------------


@pytest.mark.requirement("ACC-063", "ACC-064")
def test_removing_ones_own_app_removes_its_codes_and_records_one_notice(person, committed):
    secret, codes = enrol(person)
    factors = Authenticator.objects.filter(user=person)
    app = factors.get(type=Authenticator.Type.TOTP)
    recovery = factors.get(type=Authenticator.Type.RECOVERY_CODES)
    secrets = (secret, recovery.data["seed"], *codes)
    browser = browser_for(person)
    with committed():
        response = browser.post(reverse("mfa_deactivate_totp"))
    assert response.status_code == 302 and response.url == reverse("mfa_index")
    assert not factors.exists()

    notice = notice_of(person)
    assert notice.events == ["authenticator_removed"]
    assert notice.data["types"] == ["recovery_codes", "totp"] and notice.data["by"] == "self"
    assert_data_is_codes_only(notice)
    assert notice.status == NoticeStatus.SENT

    sent = only_mail()
    assert sent.to == [person.email]
    assert sent.subject == f"{LAB}: an authenticator app was removed from your account"
    assert (
        f"The authenticator app and its recovery codes were removed from your account "
        f"{person.username} on " in sent.body
    )
    assert_nothing_secret(sent.subject + sent.body + str(notice.data), *secrets)

    event = AuditEvent.objects.get(action="account.authenticator_removed")
    assert event.actor == person
    assert (event.object_type, event.object_id) == ("accounts.user", str(person.pk))
    assert {(a["authenticator_id"], a["type"]) for a in event.before["authenticators"]} == {
        (app.pk, "totp"),
        (recovery.pk, "recovery_codes"),
    }
    assert_nothing_secret(str(event.before) + str(event.after) + event.reason, *secrets)


@pytest.mark.requirement("ACC-062")
def test_removal_leaves_an_app_replaced_after_validation_intact(person, committed, monkeypatch):
    enrol(person)
    factors = Authenticator.objects.filter(user=person)
    original = factors.get(type=Authenticator.Type.TOTP)
    browser = browser_for(person)
    view = mfa_views.DeactivateTOTPView
    save = view.form_valid
    replacement = {}

    def replace_then_save(self, form):
        assert self.authenticator.pk == original.pk
        factors.delete()
        enrol(person)
        replacement.update(factors.values_list("pk", "data"))
        return save(self, form)

    monkeypatch.setattr(view, "form_valid", replace_then_save)
    with committed():
        response = browser.post(reverse("mfa_deactivate_totp"))
    assert response.status_code == 302 and response.url == reverse("mfa_index")
    assert len(replacement) == 2 and original.pk not in replacement
    assert dict(factors.values_list("pk", "data")) == replacement
    assert not AuditEvent.objects.exists() and not Notice.objects.exists() and mail.outbox == []


@pytest.mark.requirement("ACC-065")
@pytest.mark.django_db(transaction=True)
def test_failed_notice_rolls_back_own_app_removal_and_allows_retry(person, monkeypatch):
    enrol(person)
    factors = Authenticator.objects.filter(user=person)
    original = dict(factors.values_list("pk", "data"))
    events = AuditEvent.objects.filter(action="account.authenticator_removed")
    browser = browser_for(person)
    url = reverse("mfa_deactivate_totp")
    record = security_notices.record
    failure = RuntimeError("Notice unavailable")

    def removed_ids():
        return {a["authenticator_id"] for a in events.get().before["authenticators"]}

    def fail_after_recording(*args, **kwargs):
        notice = record(*args, **kwargs)
        assert notice.events == ["authenticator_removed"]
        assert not factors.exists()
        assert removed_ids() == original.keys()
        assert mail.outbox == []
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(security_notices, "record", fail_after_recording)
        # Let the client keep the failed response's cookies, including any queued message.
        patch.setattr(browser, "raise_request_exception", False)
        failed = browser.post(url)
    assert failed.status_code == 500 and failed.exc_info[1] is failure

    assert dict(factors.values_list("pk", "data")) == original
    assert not events.exists() and not Notice.objects.exists() and mail.outbox == []
    message = "Authenticator app deactivated."
    assert message not in [str(m) for m in browser.get(reverse("mfa_index")).context["messages"]]

    response = browser.post(url)
    assert response.status_code == 302 and response.url == reverse("mfa_index")
    assert not factors.exists()
    assert removed_ids() == original.keys()
    notice = notice_of(person)
    assert notice.events == ["authenticator_removed"] and notice.status == NoticeStatus.SENT
    assert only_mail().to == [person.email]
    assert message in [str(m) for m in browser.get(response.url).context["messages"]]


# --- allauth's reauthentication still guards the three pages ------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "mfa_activate_totp",
        pytest.param("mfa_deactivate_totp", marks=pytest.mark.requirement("ACC-061")),
        pytest.param("mfa_generate_recovery_codes", marks=pytest.mark.requirement("ACC-056")),
    ],
)
def test_a_post_without_reauthentication_changes_nothing(person, committed, name):
    if name != "mfa_activate_totp":
        enrol(person)
    before = set(Authenticator.objects.filter(user=person).values_list("pk", "type"))
    browser = browser_for(person, reauthenticated=False)
    session = browser.session
    # Signed in long ago: no authentication within allauth's reauthentication timeout.
    session[AUTHENTICATION_METHODS_SESSION_KEY] = [
        {"method": "password", "at": time.time() - 3600, "username": person.username}
    ]
    session.save()
    with committed():
        response = browser.post(reverse(name), {"code": "123456"})
    assert response.status_code == 302
    assert "reauthenticate" in response.url
    assert set(Authenticator.objects.filter(user=person).values_list("pk", "type")) == before
    assert not Notice.objects.exists() and not AuditEvent.objects.exists()
    assert mail.outbox == []


# --- removed by a superuser in the account administration ---------------------------------------


@pytest.mark.requirement("ACC-053")
@pytest.mark.parametrize(
    ("kind", "subject", "line"),
    [
        (
            "totp",
            "an authenticator app was removed from your account",
            "An administrator removed the authenticator app from your account",
        ),
        (
            "recovery_codes",
            "your recovery codes were removed from your account",
            "An administrator removed the recovery codes from your account",
        ),
    ],
)
def test_a_superuser_removal_is_noticed_as_by_an_administrator(
    owner, person, security_contact, committed, kind, subject, line
):
    secret, codes = enrol(person)
    factor = Authenticator.objects.get(user=person, type=kind)
    browser = HttpClient()
    browser.force_login(owner)
    with committed():
        response = browser.post(
            reverse("admin:mfa_authenticator_delete", args=[factor.pk]), {"post": "yes"}
        )
    assert response.status_code == 302
    notice = notice_of(person)
    assert notice.events == ["authenticator_removed"]
    assert notice.data["types"] == [kind] and notice.data["by"] == "administrator"
    assert_data_is_codes_only(notice)
    sent = only_mail()
    assert sent.to == [person.email]
    assert sent.subject == f"{LAB}: {subject}"
    assert f"{line} {person.username} on " in sent.body
    assert owner.username not in sent.body
    assert_nothing_secret(sent.body, secret, *codes)
    # The existing audit event is unchanged: the superuser's, with the removed record.
    event = AuditEvent.objects.get(action="account.authenticator_removed")
    assert event.actor == owner and event.before["authenticator_id"] == factor.pk


@pytest.mark.requirement("ACC-051")
@pytest.mark.confirmation
def test_a_removal_refused_by_the_superusers_confirmation_records_no_notice(
    owner, person, committed
):
    enrol(person)
    factor = Authenticator.objects.get(user=person, type="totp")
    browser = HttpClient()
    browser.force_login(owner)
    with committed():
        response = browser.post(
            reverse("admin:mfa_authenticator_delete", args=[factor.pk]), {"post": "yes"}
        )
    assert response.status_code == 200
    assert Authenticator.objects.filter(pk=factor.pk).exists()
    assert not Notice.objects.exists() and mail.outbox == []


@pytest.mark.requirement("ACC-055")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["totp", "recovery_codes"])
def test_failed_notice_rolls_back_authenticator_removal_and_allows_retry(
    owner, person, client, kind, monkeypatch
):
    enrol(person)
    factors = Authenticator.objects.filter(user=person)
    factor = factors.get(type=kind)
    kept = factors.exclude(pk=factor.pk).get()
    events = AuditEvent.objects.filter(action="account.authenticator_removed")
    client.force_login(owner)
    url = reverse("admin:mfa_authenticator_delete", args=[factor.pk])
    record = security_notices.record

    def fail_after_recording(*args, **kwargs):
        notice = record(*args, **kwargs)
        assert notice.data["types"] == [kind]
        assert factors.get() == kept
        assert events.get().before["authenticator_id"] == factor.pk
        assert mail.outbox == []
        raise RuntimeError("Notice unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(security_notices, "record", fail_after_recording)
        with pytest.raises(RuntimeError, match="Notice unavailable"):
            client.post(url, {"post": "yes"})

    assert set(factors) == {factor, kept}
    assert not events.exists()
    assert not Notice.objects.exists() and mail.outbox == []

    assert client.post(url, {"post": "yes"}).status_code == 302
    assert factors.get() == kept
    assert events.get().before["authenticator_id"] == factor.pk
    notice = notice_of(person)
    assert notice.events == ["authenticator_removed"] and notice.data["types"] == [kind]
    assert notice.status == NoticeStatus.SENT
    assert only_mail().to == [person.email]


# --- password marked as compromised -------------------------------------------------------------


def mark(owner, person, committed):
    browser = HttpClient()
    browser.force_login(owner)
    url = reverse("admin:accounts_user_compromised", args=[person.pk])
    drawn = browser.get(url).context["form"].initial["drawn"]
    with committed():
        response = browser.post(url, {"reason": "Typed into a look-alike page", "drawn": drawn})
    assert response.status_code == 302
    return compromised.open_mark(person.pk)


@pytest.mark.requirement("ACC-032")
def test_a_compromised_mark_is_noticed_with_what_to_do_next(owner, person, committed, settings):
    settings.ACCOUNT_LOGIN_BY_CODE_ENABLED = True
    marked = mark(owner, person, committed)
    notice = notice_of(person)
    assert notice.events == ["password_marked_compromised"]
    assert notice.data["mark"] == marked.pk and notice.data["by"] == "administrator"
    assert_data_is_codes_only(notice)
    sent = only_mail()
    assert sent.subject == f"{LAB}: your password was marked as compromised"
    assert (
        f"An administrator marked the password of your account {person.username} as "
        "compromised on " in sent.body
    )
    assert "signed out every session of the account" in sent.body
    assert (
        'Your password no longer signs you in. Choose a new one with "Forgot your password?" on '
        'the sign-in page, or choose "Email me a sign-in code" and then a new password.'
    ) in sent.body
    assert "Typed into a look-alike page" not in sent.subject + sent.body
    assert PASSWORD not in sent.body and owner.username not in sent.body


@pytest.mark.requirement("ACC-032")
def test_a_marked_account_with_a_second_factor_is_told_to_sign_in_with_it(owner, person, committed):
    enrol(person)
    mark(owner, person, committed)
    sent = only_mail()
    assert sent.to == [person.email]
    assert "Typed into a look-alike page" not in sent.subject + sent.body
    assert (
        "Sign in with your password and your second sign-in factor: you will be asked to choose "
        "a new password before anything else."
    ) in sent.body


@pytest.mark.requirement("ACC-033")
@pytest.mark.django_db(transaction=True)
def test_failed_security_notice_rolls_back_the_mark_and_allows_retry(owner, person, monkeypatch):
    for _ in range(2):
        browser_for(person, reauthenticated=False)
    sessions = AccountSession.objects.filter(user=person)
    ids = list(sessions.order_by("pk").values_list("pk", flat=True))
    assert len(ids) == 2
    marks = CompromisedPassword.objects.filter(user=person)
    events = AuditEvent.objects.filter(action=compromised.ACTION)
    sign_outs = SignInEvent.objects.filter(user=person, kind=SignInEvent.Kind.SIGNED_OUT)
    drawn = compromised.drawn_password(person)
    record = security_notices.record

    def submit():
        return compromised.mark_compromised(
            actor=owner, account_id=person.pk, reason="Reported exposure", drawn=drawn
        )

    def fail_after_recording(*args, **kwargs):
        notice = record(*args, **kwargs)
        assert notice.data["mark"] == marks.get().pk == events.get().after["mark"]
        assert sign_outs.count() == 2
        assert mail.outbox == []
        raise RuntimeError("Notice unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(security_notices, "record", fail_after_recording)
        with pytest.raises(RuntimeError, match="Notice unavailable"):
            submit()

    assert not marks.exists() and not events.exists()
    assert sessions.filter(ended_at__isnull=True, ending="").count() == 2
    assert not sign_outs.exists()
    assert not Notice.objects.exists() and mail.outbox == []

    result = submit()
    assert marks.get() == result.mark
    assert events.get().after == {
        "mark": result.mark.pk,
        "sessions": [str(pk) for pk in ids],
        "count": 2,
    }
    ending = AccountSession.Ending.MARKED_COMPROMISED
    assert sessions.filter(ended_at__isnull=False, ending=ending).count() == 2
    assert list(sign_outs.order_by("session").values_list("session", "ending")) == [
        (pk, ending) for pk in ids
    ]
    notice = notice_of(person)
    assert notice.data["mark"] == result.mark.pk and notice.status == NoticeStatus.SENT
    assert only_mail().to == [person.email]


@pytest.mark.requirement("ACC-032")
def test_a_mark_lifted_before_sending_says_a_new_password_was_chosen(owner, person):
    with transaction.atomic():  # committed; its first attempt is not made
        compromised.mark_compromised(
            actor=owner,
            account_id=person.pk,
            reason="Leaked",
            drawn=compromised.drawn_password(person),
        )
    person.refresh_from_db()
    person.set_password("a long synthetic replacement 8841")
    person.save(update_fields=["password"])
    assert compromised.open_mark(person.pk) is None
    assert outbox.deliver_due()["sent"] == 1
    sent = only_mail()
    assert sent.to == [person.email]
    assert "Leaked" not in sent.subject + sent.body
    assert "A new password has been chosen for the account since." in sent.body
    assert "Your password no longer signs you in." not in sent.body


@pytest.mark.parametrize("case", ["own", "fingerprint"])
def test_a_refused_mark_records_no_notice(owner, person, case):
    target = owner if case == "own" else person
    with pytest.raises(ValidationError), transaction.atomic():
        compromised.mark_compromised(
            actor=owner,
            account_id=target.pk,
            reason="Leaked",
            drawn="" if case == "fingerprint" else compromised.drawn_password(target),
        )
    assert not Notice.objects.exists()


# --- at sending ---------------------------------------------------------------------------------


def recorded(user, events=("authenticator_added",), **kwargs):
    """A notice recorded and committed, its first attempt not yet made."""
    with transaction.atomic():
        notice = security_notices.record(user, list(events), by="self", **kwargs)
    return notice


@pytest.mark.parametrize("change", ["inactive", "no_email"])
def test_a_notice_no_longer_applies_to_an_inactive_account_or_one_without_an_address(
    person, change
):
    notice = recorded(person, types=["totp"])
    if change == "inactive":
        User.objects.filter(pk=person.pk).update(is_active=False)
    else:
        User.objects.filter(pk=person.pk).update(email="")
    assert outbox.deliver_due()["not_sent"] == 1
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert mail.outbox == []


def test_the_contact_is_read_when_the_notice_is_sent(person):
    recorded(person, types=["totp"])
    LabContact.objects.create(kind=LabContact.Kind.SECURITY, name="Laboratory Director")
    outbox.deliver_due()
    assert "contact the laboratory's security contact, Laboratory Director straight away." in (
        only_mail().body
    )


def test_with_email_off_the_notice_is_recorded_as_not_sent(person, settings, committed):
    settings.EMAIL_BACKEND = DUMMY
    browser = browser_for(person)
    activate(browser, committed)
    notice = notice_of(person)
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.MAIL_OFF
    assert mail.outbox == []


def test_unknown_events_or_codes_are_not_worded(person):
    notice = recorded(person, events=["something_else"])
    assert outbox.deliver_due()["not_sent"] == 1
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    with transaction.atomic():
        security_notices.record(person, ["authenticator_removed"], by="self", types=["webauthn"])
    outbox.deliver_due()
    assert "A sign-in factor was removed from your account" in only_mail().body
