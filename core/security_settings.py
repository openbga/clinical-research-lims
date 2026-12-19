"""What protects sign-in, sessions, records and patient information in this deployment, and who
sets it (docs/safeguards.md).

`in_force()` reads the running configuration and the database at the time of the request and
returns facts, not a judgement: nothing here scores, rates or tells a laboratory it complies.

Each fact describes this release's configuration (config/settings.py) and follows the deployment
settings that configuration reads from the environment (debug mode, HSTS, the content security
policy, the email backend). The configuration settings each fact depends on are listed with
their values in this release (RELEASE). Where a deployment has changed one of them, the fact says
so, names the setting and describes nothing further: describing every possible Django and allauth
configuration is not this page's job, and a guess would mislead.

Each fact names where it is set: this release's code, the application's configuration, a
deployment setting (an environment variable), each person, or a page of the application. Later
safeguards items add the settings a laboratory changes; each such change takes the setting's row
lock, checks the revision the form showed, rereads the acting account, needs a reason and records
one audit event, like the contacts in core.lab_profile.
"""

import contextvars
from dataclasses import dataclass, field

from allauth import app_settings as allauth_settings
from allauth.account import app_settings as account_settings
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, OuterRef, Q
from django.utils.translation import get_language, gettext_lazy, ngettext, pgettext
from django.utils.translation import gettext as _

from accounts.roles import CAPABILITIES, PATIENT_CAPABILITY, ROLES

from .security_headers import DEFAULT_CONTENT_SECURITY_POLICY

SECURITY_ROLES = ("admin",)

# source key: how the page names where a fact is set
SOURCES = {
    "release": gettext_lazy("This release"),
    "configuration": gettext_lazy("Application configuration"),
    "deployment": gettext_lazy("Deployment setting"),
    "person": gettext_lazy("Each person"),
    "accounts": gettext_lazy("Accounts & roles"),
    "unavailable": gettext_lazy("Not available yet"),
    "session-limits": gettext_lazy("Session limits, above"),
    "second-factor": gettext_lazy("Second sign-in factor, above"),
    "reveal-confirmation": gettext_lazy("Revealing patient information, above"),
}
CHANGED = gettext_lazy("Changed in the application configuration")
SETTINGS_MODULE = "config.settings"
# SHA-256 of the two files this release's configuration is written in. A deployment that edits
# either changes code the facts below rely on, so every fact that depends on the configuration
# says so and names the file. Whoever changes either file in this repository checks each fact
# against it and updates the value (tests/test_security_settings.py prints it).
RELEASE_FILES = ("config/settings.py", "config/logging.py")
RELEASE_SETTINGS_SHA256 = "081c96246e33adfd44ae64a3b5201723dfacd7586fd2f7f93db422d8a4bb9b8f"
RELEASE_LOGGING_SHA256 = "ca4aaff0aa4cc877d50260cad2bbd5918b5cfbf88d26cbaa5b50e4e888e99fe0"
MODULE = "settings module"
FILES = (MODULE, *RELEASE_FILES)


def settings_module_name():
    """The settings module Django loaded, from the loaded settings themselves. While a test
    overrides settings, the override's SETTINGS_MODULE is None and the loaded module is the one
    beneath it; the environment variable can change after start-up and is not read."""
    settings.INSTALLED_APPS  # noqa: B018 - make sure the settings are loaded
    layer = getattr(settings, "_wrapped", None)
    while layer is not None and not getattr(layer, "SETTINGS_MODULE", None):
        layer = getattr(layer, "default_settings", None)
    return getattr(layer, "SETTINGS_MODULE", "") or ""


_LOADED = {"config.settings": "SETTINGS_SHA256", "config.logging": "LOGGING_SHA256"}


def module_digest(module_name):
    """SHA-256 of a configuration module's source as config/settings.py recorded it while the
    configuration loaded (config.digest): the source as read then, with nothing imported or read
    here. It identifies the source file, not the bytecode Python may have run from its cache. ""
    when the source could not be read; None when the loaded settings record nothing, which this
    release's config/settings.py always does."""
    return getattr(settings, _LOADED[module_name], None)


def settings_file_digest():
    """SHA-256 of config/settings.py as loaded (kept for the release pin test)."""
    return module_digest(SETTINGS_MODULE)


_VALIDATORS = "django.contrib.auth.password_validation."
# setting name: (how to read it now, its value in this release's configuration)
RELEASE = {
    # The settings module and the two files of the configuration: any other change to it.
    MODULE: (settings_module_name, SETTINGS_MODULE),
    "config/settings.py": (lambda: module_digest("config.settings"), RELEASE_SETTINGS_SHA256),
    "config/logging.py": (lambda: module_digest("config.logging"), RELEASE_LOGGING_SHA256),
    "MIDDLEWARE": (
        lambda: list(settings.MIDDLEWARE),
        [
            "accounts.sessions.NoStoreMiddleware",
            "core.security_headers.SecurityHeadersMiddleware",
            "core.request_logging.RequestLogMiddleware",
            "core.request_limits.RequestBodyLimitMiddleware",
            "core.access.AccessRecordMiddleware",
            "django.middleware.security.SecurityMiddleware",
            "whitenoise.middleware.WhiteNoiseMiddleware",
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.middleware.locale.LocaleMiddleware",
            "django.middleware.common.CommonMiddleware",
            "django.middleware.csrf.CsrfViewMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "core.preferences.GridPreferenceMiddleware",
            "allauth.account.middleware.AccountMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
            "accounts.middleware.LockedCredentialsMiddleware",
            "accounts.sessions.SessionLimitMiddleware",
            "accounts.enrolment.EnrolmentMiddleware",
            "accounts.compromised.PasswordChangeMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
            "core.form_dialog.FormDialogMiddleware",
            "core.access.AccessBindMiddleware",
        ],
    ),
    "ACCOUNT_ADAPTER": (lambda: settings.ACCOUNT_ADAPTER, "accounts.adapter.ClosedSignupAdapter"),
    "ACCOUNT_LOGIN_METHODS": (lambda: set(account_settings.LOGIN_METHODS), {"username", "email"}),
    # Follows EMAIL_BACKEND at startup in this release.
    "ACCOUNT_LOGIN_BY_CODE_ENABLED": (
        lambda: (
            account_settings.LOGIN_BY_CODE_ENABLED
            == (settings.STARTUP_EMAIL_BACKEND != f"{_MAIL}dummy.EmailBackend")
        ),
        True,
    ),
    "ACCOUNT_LOGIN_BY_CODE_TRUST_ENABLED": (
        lambda: account_settings.LOGIN_BY_CODE_TRUST_ENABLED,
        False,
    ),
    "MFA_RECOVERY_CODE_COUNT": (lambda: mfa_settings.RECOVERY_CODE_COUNT, 10),
    "AUTHENTICATION_BACKENDS": (
        lambda: list(settings.AUTHENTICATION_BACKENDS),
        [
            "django.contrib.auth.backends.ModelBackend",
            "allauth.account.auth_backends.AuthenticationBackend",
        ],
    ),
    "AUTH_PASSWORD_VALIDATORS": (
        lambda: [dict(entry) for entry in settings.AUTH_PASSWORD_VALIDATORS],
        [
            {"NAME": "accounts.passwords.LengthByFactorValidator"},
            {"NAME": "accounts.passwords.AccountSimilarityValidator"},
            {"NAME": f"{_VALIDATORS}CommonPasswordValidator"},
            {"NAME": "accounts.passwords.ExpectedPasswordValidator"},
            {"NAME": "accounts.passwords.MarkedPasswordValidator"},
        ],
    ),
    # The password forms that state the rule for their account (accounts.forms).
    "ACCOUNT_FORMS": (
        lambda: dict(account_settings.FORMS),
        {
            "change_password": "accounts.forms.ChangePasswordForm",
            "set_password": "accounts.forms.SetPasswordForm",
            "reset_password_from_key": "accounts.forms.ResetPasswordKeyForm",
            "reauthenticate": "accounts.forms.PasswordReauthenticateForm",
        },
    ),
    # How stored passwords are read and written: Django's own list in this release. A mark of a
    # password as compromised keeps its stored hash, which only a listed hasher can read again.
    "PASSWORD_HASHERS": (
        lambda: list(settings.PASSWORD_HASHERS),
        [
            "django.contrib.auth.hashers.PBKDF2PasswordHasher",
            "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
            "django.contrib.auth.hashers.Argon2PasswordHasher",
            "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
            "django.contrib.auth.hashers.ScryptPasswordHasher",
        ],
    ),
    "MFA_SUPPORTED_TYPES": (
        lambda: sorted(mfa_settings.SUPPORTED_TYPES),
        ["recovery_codes", "totp"],
    ),
    # The second step's forms: they record a code refused by the failed sign-in limit in the
    # account's sign-in history (accounts.forms.RecordedLockout).
    "MFA_FORMS": (
        lambda: dict(mfa_settings.FORMS),
        {
            "authenticate": "accounts.forms.MFAAuthenticateForm",
            "reauthenticate": "accounts.forms.MFAReauthenticateForm",
        },
    ),
    "MFA_TRUST_ENABLED": (lambda: mfa_settings.TRUST_ENABLED, False),
    "MFA_ALLOW_UNVERIFIED_EMAIL": (lambda: mfa_settings.ALLOW_UNVERIFIED_EMAIL, True),
    "MFA_REAUTHENTICATION_REQUIRED": (lambda: mfa_settings.REAUTHENTICATION_REQUIRED, True),
    "ACCOUNT_REAUTHENTICATION_TIMEOUT": (lambda: account_settings.REAUTHENTICATION_TIMEOUT, 300),
    "ACCOUNT_RATE_LIMITS": (
        lambda: account_settings.RATE_LIMITS.get("login_failed"),
        "10/m/ip,5/300s/key",
    ),
    "ALLAUTH_RATE_LIMIT_IPV6_PREFIX": (lambda: allauth_settings.RATE_LIMIT_IPV6_PREFIX, 64),
    "CACHES": (
        lambda: settings.CACHES,
        {
            "default": {
                "BACKEND": "core.cache.SharedCache",
                "LOCATION": "research_lims_cache",
                "KEY_FUNCTION": "core.cache.keyed_digest",
            }
        },
    ),
    "ACCOUNT_LOGIN_BY_CODE_TIMEOUT": (lambda: account_settings.LOGIN_BY_CODE_TIMEOUT, 300),
    "SESSION_ENGINE": (lambda: settings.SESSION_ENGINE, "django.contrib.sessions.backends.db"),
    "SESSION_COOKIE_AGE": (lambda: settings.SESSION_COOKIE_AGE, 86400),
    # allauth's own session age for a remembered password sign-in (deprecated; defaults to
    # Django's): equal to SESSION_COOKIE_AGE in this release.
    "ACCOUNT_SESSION_COOKIE_AGE": (
        lambda: account_settings.SESSION_COOKIE_AGE == settings.SESSION_COOKIE_AGE,
        True,
    ),
    "SESSION_SAVE_EVERY_REQUEST": (lambda: settings.SESSION_SAVE_EVERY_REQUEST, False),
    "SESSION_EXPIRE_AT_BROWSER_CLOSE": (lambda: settings.SESSION_EXPIRE_AT_BROWSER_CLOSE, False),
    "ACCOUNT_SESSION_REMEMBER": (lambda: account_settings.SESSION_REMEMBER, None),
    "ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE": (
        lambda: account_settings.LOGOUT_ON_PASSWORD_CHANGE,
        False,
    ),
    "SESSION_COOKIE_HTTPONLY": (lambda: settings.SESSION_COOKIE_HTTPONLY, True),
    # Both follow debug mode at startup in this release: on exactly when debug mode is off.
    "SESSION_COOKIE_SECURE": (
        lambda: settings.SESSION_COOKIE_SECURE == (not settings.STARTUP_DEBUG),
        True,
    ),
    "SECURE_SSL_REDIRECT": (
        lambda: settings.SECURE_SSL_REDIRECT == (not settings.STARTUP_DEBUG),
        True,
    ),
    "SECURE_REDIRECT_EXEMPT": (lambda: list(settings.SECURE_REDIRECT_EXEMPT), []),
    # Debug mode sets HSTS to 0 in this release; HSTS is sent only with the redirect on.
    "SECURE_HSTS_SECONDS": (
        lambda: settings.SECURE_SSL_REDIRECT or not settings.SECURE_HSTS_SECONDS,
        True,
    ),
}


def changed_settings(*names):
    """Which of `names` differ from this release's configuration (RELEASE), in that order."""
    differ = []
    for name in names:
        read, release = RELEASE[name]
        try:
            current = read()
        except Exception:  # a setting so changed it cannot be read is changed
            differ.append(name)
            continue
        if current != release:
            differ.append(name)
    return differ


@dataclass(frozen=True)
class Fact:
    key: str
    label: str
    value: str
    source: str
    note: str = ""
    # The deployment setting (environment variable) behind a "deployment" fact.
    setting: str = ""

    @property
    def source_label(self) -> str:
        return str(SOURCES[self.source])


@dataclass(frozen=True)
class Group:
    key: str
    title: str
    facts: list = field(default_factory=list)


# The settings module and the configuration files, read once for every fact of one in_force().
_files_reading = contextvars.ContextVar("security_settings_files", default=None)
_FILE_MODULES = (("config/settings.py", "config.settings"), ("config/logging.py", "config.logging"))


def _read_files():
    """{MODULE: loaded settings module name, file name: its digest ("" when unreadable)}."""
    return {
        MODULE: settings_module_name(),
        **{name: module_digest(module) for name, module in _FILE_MODULES},
    }


def _files_differ(reading):
    return [name for name in FILES if reading[name] != RELEASE[name][1]]


def _file_reasons(reading, differ):
    """Why the settings module or a configuration file differs, from the same reading."""
    reasons = []
    if MODULE in differ:
        reasons.append(
            _("this deployment loads its settings from %(module)s") % {"module": reading[MODULE]}
            if reading[MODULE]
            else _("this deployment's settings were configured without a settings module")
        )
    if MODULE in differ:
        # Another settings module: what it recorded describes that module, not these files.
        return reasons
    for name, _module in _FILE_MODULES:
        if name not in differ:
            continue
        if reading[name] == "":
            reasons.append(_("this deployment's %(file)s could not be read") % {"file": name})
        elif reading[name] is not None:
            reasons.append(_("this deployment's %(file)s differs from it") % {"file": name})
        elif name == "config/logging.py":
            # No record of the logging file: the settings did not take one, not a changed file.
            reasons.append(
                _("this deployment's config/settings.py does not record config/logging.py")
            )
        elif name == "config/settings.py":
            reasons.append(_("this deployment's %(file)s differs from it") % {"file": name})
    return reasons


def _fact(key, label, depends_on, build):
    """The fact `build()` returns, or the changed-configuration fact when a setting it depends
    on differs from this release's."""
    reading = _files_reading.get() or _read_files()
    differ = _files_differ(reading) + changed_settings(*depends_on)
    if not differ:
        return build()
    files = _file_reasons(reading, differ)
    names = [name for name in differ if name not in FILES]
    note = (
        _("This page describes this release's configuration, and %(differences)s.")
        % {"differences": _(" and ").join(files)}
        if files
        else _("This page describes this release's configuration.")
    )
    if names:
        where = (
            "config/settings.py"
            if reading[MODULE] == SETTINGS_MODULE
            else (reading[MODULE] or _("the deployment's settings"))
        )
        note += " " + _("Check %(settings)s in %(location)s.") % {
            "settings": _either(names),
            "location": where,
        }
    return Fact(key, label, CHANGED, "configuration", note)


def _duration_unit(seconds):
    for size in (604800, 86400, 3600, 60):
        if seconds >= size and seconds % size == 0:
            return size
    return 1


def duration_text(seconds):
    """`1209600` -> "2 weeks", `300` -> "5 minutes": the largest unit that divides evenly."""
    seconds = int(seconds)
    size = _duration_unit(seconds)
    count = seconds // size
    if size == 604800:
        text = ngettext("%(count)s week", "%(count)s weeks", count)
    elif size == 86400:
        text = ngettext("%(count)s day", "%(count)s days", count)
    elif size == 3600:
        text = ngettext("%(count)s hour", "%(count)s hours", count)
    elif size == 60:
        text = ngettext("%(count)s minute", "%(count)s minutes", count)
    else:
        text = ngettext("%(count)s second", "%(count)s seconds", count)
    return text % {"count": count}


def _either(names):
    """["a", "b", "c"] -> "a, b or c"."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + _(" or ") + names[-1]


def _second_factor_counts():
    """(staff with a second factor, active staff, portal with one, active portal), counted in one
    statement so the four numbers describe one reading of the accounts."""
    from .second_factor import second_factor_types

    # The types this deployment offers, less recovery codes (core.second_factor): a credential of
    # a type it no longer offers is not counted.
    enrolled = Exists(
        Authenticator.objects.filter(user=OuterRef("pk"), type__in=second_factor_types())
    )
    counts = (
        get_user_model()
        .objects.filter(is_active=True)
        .annotate(enrolled=enrolled)
        .aggregate(
            staff_with=Count("pk", filter=Q(client_id__isnull=True, enrolled=True)),
            staff=Count("pk", filter=Q(client_id__isnull=True)),
            portal_with=Count("pk", filter=Q(client_id__isnull=False, enrolled=True)),
            portal=Count("pk", filter=Q(client_id__isnull=False)),
        )
    )
    return counts["staff_with"], counts["staff"], counts["portal_with"], counts["portal"]


_MAIL = "django.core.mail.backends."


def _delivery():
    """Where an emailed code goes, from the exact backend configured (EMAIL_BACKEND)."""
    backend = settings.EMAIL_BACKEND
    if backend == f"{_MAIL}smtp.EmailBackend":
        return ""
    if backend == f"{_MAIL}console.EmailBackend":
        return _("This deployment writes email to its console instead of sending it.")
    if backend == f"{_MAIL}locmem.EmailBackend":
        return _("This deployment keeps email in memory instead of sending it.")
    if backend == f"{_MAIL}filebased.EmailBackend":
        if getattr(settings, "EMAIL_FILE_PATH", None):
            return _("This deployment writes email to files instead of sending it.")
        return _("This deployment cannot send email: EMAIL_FILE_PATH is not set.")
    return _("Whether the code reaches the address depends on this deployment's email backend.")


def _sign_in_code():
    if not account_settings.LOGIN_BY_CODE_ENABLED:
        return Fact(
            "sign-in-code",
            _("Sign-in with an emailed code"),
            _("Off"),
            "deployment",
            _("Available only while the deployment sends email."),
            "EMAIL_BACKEND",
        )
    note = _(
        "A code emailed to the account's address takes the place of the password and is valid for"
        " %(duration)s. The second factor is still asked for where the account has one."
    ) % {"duration": duration_text(account_settings.LOGIN_BY_CODE_TIMEOUT)}
    kept = _delivery()
    return Fact(
        "sign-in-code",
        _("Sign-in with an emailed code"),
        _("On"),
        "deployment",
        f"{note} {kept}".strip(),
        "EMAIL_BACKEND",
    )


def _second_factor_rule():
    """The second-factor rule as it stands (a database reading, core.second_factor)."""
    from .second_factor import rule

    return rule()


def _second_factor(staff_with, staff, portal_with, portal):
    """The second-factor rule as it stands (core.second_factor) and how many accounts have one."""
    from .second_factor import requires_any, summary, values

    current = _second_factor_rule()
    counted = _(
        "Active staff accounts with one: %(staff_with)s of %(staff)s. Active client portal "
        "accounts with one: %(portal_with)s of %(portal)s."
    ) % {"staff_with": staff_with, "staff": staff, "portal_with": portal_with, "portal": portal}
    if not requires_any(current):
        return Fact(
            "second-factor",
            _("Second sign-in factor"),
            _("Optional"),
            "second-factor",
            _(
                "An account's holder can add an authenticator app, with recovery codes. The admin "
                "role can require one above. Shared demonstration accounts cannot add one. "
            )
            + counted,
        )
    return Fact(
        "second-factor",
        _("Second sign-in factor"),
        _("Required of %(accounts)s") % {"accounts": _lower_first(summary(values(current)))},
        "second-factor",
        _(
            "An account the rule covers that has no second factor sets up an authenticator app, "
            "with "
            "recovery codes, at its next sign-in and opens nothing else first. A session the rule"
            " did "
            "not cover at sign-in is not interrupted; one it covered is sent back to setting one "
            "up "
            "whenever its account has none while the rule covers it. Other accounts' holders can "
            "add "
            "one. Shared demonstration accounts cannot add one. "
        )
        + counted,
    )


def _passwords():
    """The password rule (accounts.passwords), with whom the second-factor rule covers now: the
    accounts whose new passwords need 8 characters rather than 15."""
    from accounts.passwords import SINGLE_FACTOR_MINIMUM as LONG
    from accounts.passwords import WITH_SECOND_FACTOR_MINIMUM as SHORT
    from accounts.passwords import common_password_count

    from .second_factor import requires_any, summary, values

    current = _second_factor_rule()
    if requires_any(current):
        covered = _(
            "The rule now covers: %(accounts)s. Their new passwords need %(short_minimum)s "
            "characters; everyone else's need %(long_minimum)s."
        ) % {
            "accounts": _lower_first(summary(values(current))),
            "short_minimum": SHORT,
            "long_minimum": LONG,
        }
    else:
        covered = _(
            "The rule covers nobody now, so every new password needs %(long_minimum)s characters."
        ) % {"long_minimum": LONG}
    return Fact(
        "passwords",
        _("Passwords"),
        _(
            "At least %(long_minimum)s characters, or %(short_minimum)s where a second sign-in "
            "factor is required; common and expected passwords refused"
        )
        % {"long_minimum": LONG, "short_minimum": SHORT},
        "configuration",
        _(
            "Checked whenever a password is chosen: on the account pages, through an emailed "
            "reset link, in the admin console, at setup, by the changepassword command and for "
            "the demonstration's published passwords; Django's createsuperuser checks it only "
            "when it asks for the password, and lets its operator go past it. %(short_minimum)s "
            "characters are enough for an account the second sign-in factor rule covers when the "
            "password is checked, and an account not yet created needs %(long_minimum)s. "
            "%(covered)s Refused: a password on a list of %(password_count)s common passwords "
            "taken from breached ones; one whose letters, where it has at least four, are those "
            "of a common password with only digits, symbols, spaces or letter case changed; one "
            "whose letters are the laboratory's name, this application's name or the account's "
            "username, email name, first or last name with only those changed; one character or a"
            " text of fewer than %(long_minimum)s characters repeated; a run such as 123456789 or"
            " qwertyuiop; and one too similar to the account's username, names or email address "
            "as they stand; and one marked as compromised for the account. No rule asks for kinds"
            " of characters, letters of any language, digits, symbols and spaces can be used, and"
            " passwords never expire. A password chosen earlier keeps working, also after the "
            "rule stops covering its account, and meets the rule in force when it is next "
            "changed. Each password form states the rule for its account."
        )
        % {
            "short_minimum": SHORT,
            "long_minimum": LONG,
            "covered": covered,
            "password_count": format(common_password_count(), ","),
        },
    )


def _lower_first(text):
    return text[:1].lower() + text[1:] if get_language() == "en" else text


def _sign_in(facts):
    staff_with, staff, portal_with, portal = _second_factor_counts()
    facts += [
        _fact(
            "accounts",
            _("New accounts"),
            ["ACCOUNT_ADAPTER"],
            lambda: Fact(
                "accounts",
                _("New accounts"),
                _("Created by the laboratory"),
                "release",
                _("Nobody can sign up."),
            ),
        ),
        _fact(
            "passwords",
            _("Passwords"),
            ["AUTH_PASSWORD_VALIDATORS", "ACCOUNT_ADAPTER", "ACCOUNT_FORMS", "PASSWORD_HASHERS"],
            _passwords,
        ),
        _fact(
            "second-factor",
            _("Second sign-in factor"),
            [
                "MFA_SUPPORTED_TYPES",
                "MFA_RECOVERY_CODE_COUNT",
                "MFA_ALLOW_UNVERIFIED_EMAIL",
                "MIDDLEWARE",
            ],
            lambda: _second_factor(staff_with, staff, portal_with, portal),
        ),
        _fact(
            "second-factor-changes",
            _("Changing the second factor"),
            [
                "MFA_REAUTHENTICATION_REQUIRED",
                "ACCOUNT_REAUTHENTICATION_TIMEOUT",
                "MFA_SUPPORTED_TYPES",
            ],
            lambda: Fact(
                "second-factor-changes",
                _("Changing the second factor"),
                _("Needs a recent re-authentication"),
                "configuration",
                _(
                    "Adding or removing an authenticator app, or seeing or renewing recovery "
                    "codes, "
                    "asks a person with a usable password or a second factor to confirm who they "
                    "are "
                    "again unless they did so in the last 5 minutes. An account with neither has "
                    "no "
                    "method to confirm with and is not asked."
                ),
            ),
        ),
        _fact(
            "confirm-before-changes",
            _("Changing access and security settings"),
            # accounts.confirmation: the window, the password check and the code check.
            [
                "ACCOUNT_REAUTHENTICATION_TIMEOUT",
                "ACCOUNT_ADAPTER",
                "AUTHENTICATION_BACKENDS",
                "MFA_FORMS",
                "MFA_SUPPORTED_TYPES",
            ],
            lambda: Fact(
                "confirm-before-changes",
                _("Changing access and security settings"),
                _("Asks again for the password and second factor the person has"),
                "release",
                _(
                    "Saving a change to an account or a role in account administration (adding "
                    "one, its page, an account's password page, marking a password as "
                    "compromised, removing an authenticator), or to the session limits, the "
                    "second-factor rule or the confirmation before revealing patient information "
                    "on this page, asks for the person's password where they have one, and a code"
                    " from their authenticator app or a recovery code where they have one, unless"
                    " they gave them in the last %(duration)s in that browser and still have that"
                    " password and that app. A password or code not accepted is kept in their "
                    "sign-in history. An account with neither cannot make these changes. Ending "
                    "an account's sessions does not ask."
                )
                % {"duration": duration_text(account_settings.REAUTHENTICATION_TIMEOUT)},
            ),
        ),
        _fact(
            "failed-sign-ins",
            _("Failed sign-ins"),
            [
                "ACCOUNT_RATE_LIMITS",
                "ALLAUTH_RATE_LIMIT_IPV6_PREFIX",
                "CACHES",
                "ACCOUNT_LOGIN_METHODS",
            ],
            lambda: Fact(
                "failed-sign-ins",
                _("Failed sign-ins"),
                _(
                    "Refused for a time after 5 failures within 5 minutes for one username or "
                    "email "
                    "address, or 10 failures within a minute from one network address"
                ),
                "configuration",
                _(
                    "A username and the account's email address are counted separately. An IPv6 "
                    "/64 "
                    "network counts as one address. The counts are kept in the database, so every "
                    "server process of the deployment counts the same attempts, under a keyed "
                    "digest "
                    "of the name or address rather than the name or address itself; a count is "
                    "removed once it expires, never to make room. A completed sign-in with a "
                    "second "
                    "factor, and a password reset through an emailed link, clear the failures "
                    "counted "
                    "for the network address they came from; the reset also clears those counted "
                    "for "
                    "the account's email addresses."
                ),
            ),
        ),
        _fact(
            "sign-in-code",
            _("Sign-in with an emailed code"),
            [
                "ACCOUNT_LOGIN_BY_CODE_ENABLED",
                "ACCOUNT_LOGIN_BY_CODE_TIMEOUT",
                "MFA_TRUST_ENABLED",
                "ACCOUNT_LOGIN_BY_CODE_TRUST_ENABLED",
            ],
            _sign_in_code,
        ),
        _fact(
            "sign-in-records",
            _("Record of sign-ins"),
            [
                "SESSION_ENGINE",
                "ACCOUNT_ADAPTER",
                "ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE",
                "MIDDLEWARE",
                # The stored times of recent failures are the cache's.
                "CACHES",
            ],
            lambda: Fact(
                "sign-in-records",
                _("Record of sign-ins"),
                _("Sign-in log, and the last sign-in time"),
                "release",
                _(
                    "The application passes completed sign-ins, refused passwords, wrong codes "
                    "entered for an existing account, sign-outs made with Sign out and sessions "
                    "ended by the session limits, a deactivation, a new password, the person from "
                    "another of their sessions or a superuser to its sign-in log "
                    "(research_lims.signin), "
                    "with the username when the account is known. Some "
                    "refusals are not passed: a code entered after its emailed sign-in attempt "
                    "expired, a code for an address with no account, and a request stopped by the "
                    "request limit before any check. Where that log goes and how long it is kept "
                    "is "
                    "set by the logging configuration and the host. The database keeps each "
                    "account's last sign-in time and, for each session, when it started, the "
                    "browser and address it reported at sign-in, when it was last active and when "
                    "and why it ended. Each person sees their own open sessions on Where you are "
                    "signed in, and their past sign-ins, sign-outs and failed attempts on Sign-in "
                    "history (Sign-in history)."
                ),
            ),
        ),
        _fact(
            "sign-in-history",
            _("Sign-in history"),
            ["ACCOUNT_ADAPTER", "ACCOUNT_FORMS", "AUTHENTICATION_BACKENDS", "MFA_FORMS"],
            lambda: Fact(
                "sign-in-history",
                _("Sign-in history"),
                _("Kept in the database; each person reads their own"),
                "release",
                _(
                    "Every sign-in, with what it proved, and every sign-out, with why the session "
                    "ended; a password, an authenticator or recovery code or an emailed code not "
                    "accepted, at sign-in or when a page asks for it again (also the current "
                    "password on Change password); an attempt refused by the failed sign-in "
                    "limit, at "
                    "most once a minute for each account, step and address; and a sign-in refused "
                    "because the account is deactivated or its password, marked as compromised, "
                    "was "
                    "given alone. Each entry has the time and the browser and address the request "
                    "reported, never a password, a code or the username or email address typed. A "
                    "failed or limited attempt at sign-in is kept only when it names exactly one "
                    "account, and a refused sign-in for the account whose password or code was "
                    "accepted. The database refuses to change or delete an entry, and entries have "
                    "no retention period. Each person reads their own entries of the last 90 days"
                    " on "
                    "Sign-in history."
                ),
            ),
        ),
    ]


def _session_limits():
    """The staff and the client portal session limits, as they stand now (a database reading)."""
    from .session_limits import limits

    return limits()


def _limits_text(field_name):
    """`30 minutes for staff and client portal accounts`, or each audience's value when they
    differ: the limits as they stand now (core.session_limits)."""
    staff, portal = _session_limits()
    unit = 60 if field_name == "inactivity_minutes" else 3600
    staff_value = duration_text(getattr(staff, field_name) * unit)
    portal_value = duration_text(getattr(portal, field_name) * unit)
    if staff_value == portal_value:
        return _("%(staff_value)s for staff and client portal accounts") % {
            "staff_value": staff_value
        }
    return _("%(staff_value)s for staff, %(portal_value)s for client portal accounts") % {
        "staff_value": staff_value,
        "portal_value": portal_value,
    }


def _session_address():
    """Where the address a session records comes from, by the deployment's proxy settings as
    allauth reads them (the ones the sign-in limits use, accounts.sessions.reported_by)."""
    header = allauth_settings.TRUSTED_CLIENT_IP_HEADER
    proxies = allauth_settings.TRUSTED_PROXY_COUNT
    if header:
        return _(
            "the address is read from the %(header)s header (ALLAUTH_TRUSTED_CLIENT_IP_HEADER)."
        ) % {"header": header}
    if proxies > 0:
        proxy_count = ngettext("%(count)s trusted proxy", "%(count)s trusted proxies", proxies)
        return _(
            "the address is read from X-Forwarded-For behind %(proxies)s "
            "(ALLAUTH_TRUSTED_PROXY_COUNT), or is the connecting one when a request carries no "
            "X-Forwarded-For."
        ) % {"proxies": proxy_count % {"count": proxies}}
    return _(
        "the address is the connecting one, so behind a proxy every session shows the proxy's "
        "address until ALLAUTH_TRUSTED_PROXY_COUNT or ALLAUTH_TRUSTED_CLIENT_IP_HEADER is set."
    )


def _sessions(facts):
    facts += [
        _fact(
            "inactivity",
            _("Sign-out after a period without activity"),
            # Saving the session on every request would make its cookie's age a second, shorter
            # inactivity limit where it is below this one.
            ["MIDDLEWARE", "SESSION_SAVE_EVERY_REQUEST"],
            lambda: Fact(
                "inactivity",
                _("Sign-out after a period without activity"),
                _limits_text("inactivity_minutes"),
                "session-limits",
                _(
                    "Opening a page, saving, searching or Stay signed in counts as activity; "
                    "reading "
                    "or typing on a page does not. Pages warn 2 minutes before and offer Stay "
                    "signed "
                    "in; the admin console does not warn. Signing in again returns to the page. "
                    "Set "
                    "from 5 to 60 minutes."
                ),
            ),
        ),
        _fact(
            "session-length",
            _("Longest session"),
            [
                "MIDDLEWARE",
                "SESSION_COOKIE_AGE",
                "ACCOUNT_SESSION_COOKIE_AGE",
                "SESSION_SAVE_EVERY_REQUEST",
            ],
            lambda: Fact(
                "session-length",
                _("Longest session"),
                _limits_text("maximum_hours"),
                "session-limits",
                _(
                    "Counted from sign-in, whatever the activity. Pages warn 5 minutes before, so "
                    "that work can be saved; nothing extends it. Set from 1 to 24 hours. The "
                    "browser's session cookie expires 24 hours after the session was last saved: "
                    "at "
                    "sign-in, at some account steps such as confirming or changing the password or "
                    "setting up a second factor, and when messages too long for their cookie are "
                    "kept in it. Opening pages and changing a display preference do not otherwise "
                    "save it. The cookie does not extend the session."
                ),
            ),
        ),
        _fact(
            "browser-close",
            _("Closing the browser"),
            [
                "ACCOUNT_SESSION_REMEMBER",
                "SESSION_EXPIRE_AT_BROWSER_CLOSE",
                "ACCOUNT_LOGIN_BY_CODE_ENABLED",
            ],
            lambda: Fact(
                "browser-close",
                _("Closing the browser"),
                _("Ends a password sign-in, unless Remember me was ticked")
                + (
                    "; does not end a sign-in with an emailed code"
                    if account_settings.LOGIN_BY_CODE_ENABLED
                    else ""
                ),
                "person",
                _("Some browsers keep a session when they reopen the last one."),
            ),
        ),
        _fact(
            "deactivation",
            _("Deactivating an account"),
            ["AUTHENTICATION_BACKENDS", "MIDDLEWARE"],
            lambda: Fact(
                "deactivation",
                _("Deactivating an account"),
                _("Ends its sessions at once"),
                "release",
                _(
                    "Each of its browsers is signed out at its next request. The sessions stay "
                    "ended if the account is made active again."
                ),
            ),
        ),
        _fact(
            "new-password",
            _("A new password"),
            ["ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE", "MIDDLEWARE"],
            lambda: Fact(
                "new-password",
                _("A new password"),
                _("Ends the account's other sessions at once"),
                "configuration",
                _(
                    "Whoever changes their own password, on the account pages or in the admin "
                    "console, stays signed in where they changed it. A password a superuser sets "
                    "for "
                    "another account, or a reset by email, ends every session of that account."
                ),
            ),
        ),
        _fact(
            "own-sessions",
            _("Where you are signed in"),
            # The address is the account adapter's (accounts.sessions.reported_by).
            ["MIDDLEWARE", "ACCOUNT_ADAPTER"],
            lambda: Fact(
                "own-sessions",
                _("Where you are signed in"),
                _("Each person sees their own open sessions and signs out the others"),
                "person",
                _(
                    "Opened from the account menu by staff and client portal accounts. Each "
                    "session "
                    "shows the browser and the address it reported at sign-in; "
                )
                + _session_address()
                + " "
                + _("A shared demonstration account sees only its own session."),
            ),
        ),
        _fact(
            "end-sessions",
            _("Ending a person's sessions"),
            ["MIDDLEWARE"],
            lambda: Fact(
                "end-sessions",
                _("Ending a person's sessions"),
                _("A superuser, from the account's page in the admin console, with a reason"),
                "accounts",
                _(
                    "Every open session of the account ends, except the one in use when superusers "
                    "end their own account's sessions, and its browsers go to the sign-in page at "
                    "their next request. The account can sign in again unless it is also "
                    "deactivated. Each ending is kept in the audit history."
                ),
            ),
        ),
        _fact(
            "compromised-password",
            _("A password marked as compromised"),
            ["MIDDLEWARE", "AUTH_PASSWORD_VALIDATORS", "PASSWORD_HASHERS"],
            lambda: Fact(
                "compromised-password",
                _("A password marked as compromised"),
                _("A superuser, from the account's page in the admin console, with a reason"),
                "accounts",
                _(
                    "Every session of the account ends, and the password no longer signs it in on "
                    "its own: a sign-in with the password alone is signed out at once. One that "
                    "also "
                    "gives an authenticator code, or a code emailed to the account, opens only "
                    "Choose "
                    "a new password until a new password is saved, once it has set up a second "
                    "sign-in factor where the laboratory requires one of the account. A reset "
                    "through an emailed link, or a password a superuser sets, also lifts the mark; "
                    "the marked password cannot "
                    "be chosen again. Superusers cannot mark their own password, a shared "
                    "demonstration account's or one of an account without a password. Where the "
                    "deployment sends email, the person is sent a notice of the mark. Each mark is "
                    "kept in the audit history."
                ),
            ),
        ),
        _fact(
            "page-storage",
            _("Pages kept by the browser"),
            ["MIDDLEWARE"],
            lambda: Fact(
                "page-storage",
                _("Pages kept by the browser"),
                _("None"),
                "release",
                _(
                    "Every answer to a signed-in session is marked not to be stored (no-store), so "
                    "the browser keeps no copy of a page to show after sign-out. Static files, "
                    "such "
                    "as styles and scripts, and the laboratory's logo are kept."
                ),
            ),
        ),
        _fact(
            "kept-typing",
            _("Typing at a sign-out"),
            # The keep cookie follows the session cookie's Secure setting (accounts.kept).
            ["MIDDLEWARE", "SESSION_COOKIE_SECURE"],
            lambda: Fact(
                "kept-typing",
                _("Typing at a sign-out"),
                _("Kept for 24 hours when a session limit signs the person out"),
                "release",
                _(
                    "What was typed in a form that keeps typing (a client organization's form, and "
                    "the forms feature work marks) is kept in the database, for that account in "
                    "that "
                    "browser only, never in the browser's storage, and given back once in the same "
                    "form when the person signs in again. A form that names the version of the "
                    "record it was typed against keeps it, and its save is refused when the record "
                    "changed since. Files, passwords and fields that hold patient information are"
                    " not "
                    "kept. Sign out discards it; the scheduled job removes it 24 hours after the "
                    "sign-out."
                ),
            ),
        ),
        _fact(
            "session-cookie",
            _("Session cookie"),
            ["SESSION_COOKIE_HTTPONLY", "SESSION_COOKIE_SECURE"],
            lambda: Fact(
                "session-cookie",
                _("Session cookie"),
                _("Sent over HTTPS only and hidden from page scripts")
                if settings.SESSION_COOKIE_SECURE
                else _("Also sent over plain HTTP and hidden from page scripts"),
                "deployment",
                ""
                if settings.SESSION_COOKIE_SECURE
                else _(
                    "In this release's configuration that happens only in debug mode, for local "
                    "development."
                ),
                "DEBUG",
            ),
        ),
    ]


def _reauthentication_window():
    from accounts.confirmation import window

    return window()


def patient_capability_holders():
    """Active staff accounts that can view patient information: a laboratory role and the
    explicit grant, directly (while the grant has not ended: accounts.roles.direct_grants) or
    through a group. A grant to an account without a role is not counted: it opens nothing."""
    from accounts.roles import direct_grants

    grant = {"codename": PATIENT_CAPABILITY, "content_type__app_label": "accounts"}
    direct = direct_grants(**{f"permission__{key}": value for key, value in grant.items()})
    return (
        get_user_model()
        .objects.filter(is_active=True, client_id__isnull=True, groups__name__in=ROLES)
        .filter(
            Q(pk__in=direct.values("user_id"))
            | Q(**{f"groups__permissions__{key}": value for key, value in grant.items()})
        )
        .distinct()
        .count()
    )


def _reveal_confirmation_rule():
    """The confirmation before revealing as it stands (a database reading,
    core.reveal_confirmation)."""
    from .reveal_confirmation import rule

    return rule()


def _reveal_confirmation():
    """Whether staff confirm it is them before the first reveal in a session."""
    from .reveal_confirmation import summary

    on = _reveal_confirmation_rule().first_reveal
    return Fact(
        "patient-reveal-confirmation",
        _("Confirmation before a reveal"),
        summary(on),
        "reveal-confirmation",
        _(
            "Staff confirm it is them before the first reveal in each session: their password "
            "and, where they have an authenticator app, a code from it or a recovery code (an "
            "account without a password gives the code alone). A confirmation given in the last "
            "%(duration)s for another change counts."
        )
        % {"duration": duration_text(_reauthentication_window())}
        if on
        else _(
            "A reveal asks for nothing more than the permission. The admin role can ask staff to "
            "confirm it is them before the first reveal in each session."
        ),
    )


def _patient(facts):
    from .patient_information import field_names

    marked = len(field_names())
    holders = patient_capability_holders()
    facts += [
        Fact(
            "patient-capability",
            _(CAPABILITIES[PATIENT_CAPABILITY]),
            ngettext("%(count)s active staff account", "%(count)s active staff accounts", holders)
            % {"count": holders},
            "accounts",
            _(
                "A superuser grants it to a person or to a role group, with an optional last day;"
                " no "
                "role has it otherwise, the admin role included. Counted: active staff accounts "
                "with "
                "a laboratory role that hold it. The second-factor rule above can require a second "
                "factor of every holder."
            ),
        ),
        Fact(
            "patient-fields",
            _("Fields that hold patient information"),
            ngettext("%(count)s field", "%(count)s fields", marked) % {"count": marked}
            if marked
            else _("None in this release"),
            "release",
            _(
                "This application uses participant codes only. There are no fields for a "
                "participant's identifying details. Study assignments and site grants control "
                "access to coded records. Keep the key linking codes to people outside this system."
            ),
        ),
        _reveal_confirmation(),
        Fact(
            "patient-kept-out",
            _("Kept out of"),
            _("Email, logs, audit details and kept typing"),
            "release",
            _(
                "A notice names a record's number only and is refused if it carries a marked "
                "field. "
                "The request log and the sign-in log hold no path, query, form value or record "
                "content. A change history says that a marked field changed, never what it held. "
                "Typing kept at a sign-out never keeps a marked field."
            ),
        ),
        Fact(
            "patient-browser",
            _("Browser copies"),
            _("Not stored"),
            "release",
            _(
                "Every answer to a signed-in session is marked not to be stored (no-store), so a "
                "page "
                "that showed patient information is not kept by the browser after sign-out."
            ),
        ),
    ]


def _records(facts):
    facts += [
        Fact(
            "change-history",
            _("Change history"),
            _("Kept, never changed"),
            "release",
            _(
                "Each change to the laboratory profile, client organizations, accounts, roles and "
                "settings is recorded with who made it, when and, where the page asks, why. The "
                "database refuses to change or delete a recorded change, an access record, a "
                "sign-in history entry, a deactivation record or a file."
            ),
        ),
        Fact(
            "access-records",
            _("Access records"),
            _("Recorded for each sensitive read"),
            "release",
            _(
                "Each file download, and each read of a record the application marks as sensitive, "
                "is recorded with the account, the time and the request ID, never with what was "
                "shown. A page is not sent if its record cannot be written."
            ),
        ),
        Fact(
            "kept-out",
            _("Kept out of"),
            _("Email, logs and audit details"),
            "release",
            _(
                "Email notices name a record's number only. The request log and the sign-in log "
                "hold no record content, typed sign-in name or password. A file's audit details "
                "hold its size, type and checksum, never its name."
            ),
        ),
    ]


def _https():
    if settings.SECURE_SSL_REDIRECT:
        hsts = settings.SECURE_HSTS_SECONDS
        if hsts > 0:
            told = _(
                "Browsers are told to use only HTTPS for %(duration)s (SECURE_HSTS_SECONDS)."
            ) % {"duration": duration_text(hsts)}
        elif hsts == 0:
            told = _("Browsers are not told to keep using HTTPS (SECURE_HSTS_SECONDS is 0).")
        else:
            told = _(
                "The value sent to tell browsers to keep using HTTPS is invalid, so browsers "
                "ignore it (SECURE_HSTS_SECONDS is negative)."
            )
        note = _("Plain HTTP requests are redirected. ") + told
        return Fact("https", "HTTPS", _("Required"), "deployment", note, "DEBUG")
    return Fact(
        "https",
        "HTTPS",
        _("Not required"),
        "deployment",
        _(
            "Plain HTTP requests are not redirected. In this release's configuration that happens "
            "only in debug mode, for local development."
        ),
        "DEBUG",
    )


def _connection(facts):
    facts.append(
        _fact(
            "https",
            "HTTPS",
            [
                "SECURE_SSL_REDIRECT",
                "SECURE_REDIRECT_EXEMPT",
                "SECURE_HSTS_SECONDS",
                "MIDDLEWARE",
            ],
            _https,
        )
    )
    facts.append(
        _fact("content-security-policy", _("Content security policy"), ["MIDDLEWARE"], _policy)
    )


def _policy():
    # As SecurityHeadersMiddleware sends it: whitespace runs are one space, blank is no header.
    policy = " ".join((settings.CONTENT_SECURITY_POLICY or "").split())
    if not policy:
        value, note = (
            _("None"),
            _("The deployment set an empty policy, so pages may load anything."),
        )
    elif policy == " ".join(DEFAULT_CONTENT_SECURITY_POLICY.split()):
        value = _("The application's default")
        note = _(
            "Pages load scripts, styles and fonts only from the application, and images from "
            "the application or embedded in the page (data:)."
        )
    else:
        value = _("Replaced by the deployment")
        note = _("The deployment's policy decides what pages may load.")
    return Fact(
        "content-security-policy",
        _("Content security policy"),
        value,
        "deployment",
        note,
        "CONTENT_SECURITY_POLICY",
    )


def in_force():
    """Groups of facts, in page order: sign-in, sessions, records, patient information,
    connection. The settings module and configuration files are read once for all of them."""
    token = _files_reading.set(_read_files())
    try:
        return _groups()
    finally:
        _files_reading.reset(token)


def _groups():
    groups = []
    for key, title, fill in (
        ("sign-in", _("Sign-in"), _sign_in),
        ("sessions", pgettext("security settings section", "Sessions"), _sessions),
        ("records", _("Records and history"), _records),
        ("patient-information", _("Patient information"), _patient),
        ("connection", _("Connection"), _connection),
    ):
        facts = []
        fill(facts)
        groups.append(Group(key, title, facts))
    return groups
