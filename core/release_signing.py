"""The laboratory's signing rule, shared by all studies."""

from allauth.account.adapter import get_adapter
from allauth.core import context, ratelimit
from django.contrib.auth.hashers import check_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation, signin_history
from accounts.acting import hold_actor
from accounts.models import SignInEvent, SignInFactor, User
from accounts.roles import require_role

from .audit import record_event
from .models import ReleaseSigningRule

MANAGER_ROLES = ("admin",)
ACTION = "lab.release_signing_changed"
# The advisory lock also covers the gap before the first save creates the row.
RULE_LOCK = (19563, 0)


@sensitive_variables()
def verify_password(actor, password):
    """Check before taking study locks. The service compares the accepted hash under lock."""
    request = context.request
    if request is not None:
        if not ratelimit.consume(request, action="reauthenticate", user=actor):
            raise ValidationError(
                _("Too many attempts to confirm it is you. Wait a minute, then try again.")
            )
        # The adapter records failures even if the decision never starts a transaction.
        if get_adapter(request).reauthenticate(actor, password):
            return request.__dict__.pop(confirmation.CHECKED, None)
    else:
        # A service call outside a browser (including the synthetic demo seed).
        stored = User.objects.values_list("password", flat=True).get(pk=actor.pk)
        if check_password(password, stored):
            return stored
        signin_history.record(
            actor, SignInEvent.Kind.REAUTHENTICATION_FAILED, None, factor=SignInFactor.PASSWORD
        )
    raise ValidationError({"confirm_password": _("Incorrect password.")})


@sensitive_variables()
def require_password(actor, checked):
    """Compare the one-use check to the password of the account held for this decision."""
    # The actor's FOR KEY SHARE lock allows a password-only update. It may have
    # committed while we waited for the study. Hold the current hash until commit.
    current = (
        User.objects.select_for_update(no_key=True)
        .values_list("password", flat=True)
        .get(pk=actor.pk)
    )
    if not checked or not constant_time_compare(current, checked):
        raise ValidationError(_("Enter your password again to sign this decision."))


def rule():
    return ReleaseSigningRule.objects.filter(pk=1).first() or ReleaseSigningRule(pk=1)


def locked_rule():
    """Read after holding the actor and keep the rule stable until the decision commits."""
    if not connection.in_atomic_block:
        raise RuntimeError("The signing rule must be held in the decision transaction.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", RULE_LOCK)
    return rule()


@transaction.atomic
def save_rule(*, actor, enabled, expected_revision, reason):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, *MANAGER_ROLES)
    if not isinstance(enabled, bool):
        raise ValidationError({"enabled": _("Choose yes or no.")})
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError({"reason": _("A reason is required.")})
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", RULE_LOCK)
    stored = ReleaseSigningRule.objects.select_for_update().filter(pk=1).first()
    if stored is None:
        stored = ReleaseSigningRule(pk=1)
    if type(expected_revision) is not int or stored.revision != expected_revision:
        raise ValidationError(
            _("The signature setting changed. Reload and compare it before saving again.")
        )
    if stored.enabled == enabled:
        return stored, False
    before = {"enabled": stored.enabled}
    stored.enabled = enabled
    stored.revision += 1
    stored.save()
    record_event(
        actor=actor,
        action=ACTION,
        obj=stored,
        before=before,
        after={"enabled": enabled},
        reason=reason.strip(),
    )
    return stored, True
