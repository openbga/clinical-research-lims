"""The laboratory's result release rule, shared by all studies."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from accounts.roles import require_role

from .audit import record_event
from .models import ReleaseSigningRule

MANAGER_ROLES = ("admin",)
ACTION = "lab.release_signing_changed"
# The advisory lock also covers the gap before the first save creates the row.
RULE_LOCK = (19563, 0)


def rule():
    return ReleaseSigningRule.objects.filter(pk=1).first() or ReleaseSigningRule(pk=1)


def locked_rule():
    """Read after holding the actor and keep the rule stable until release commits."""
    if not connection.in_atomic_block:
        raise RuntimeError("The signing rule must be held in the release transaction.")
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
