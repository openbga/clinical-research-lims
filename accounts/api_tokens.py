"""Administrator-issued, read-only credentials. Never put the secret or digest in history."""

import hashlib
import re
import secrets
from datetime import timedelta

from allauth.core.internal import ratelimit
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from core.audit import record_event
from core.models import AccessRecord
from studies.permissions import READERS

from . import grant_ends
from .acting import hold_actor, hold_actors
from .models import ApiToken, User
from .roles import has_role, require_role

LIMITS = {"read": "60/m/key", "failed": "30/m/ip"}


def eligible_accounts():
    return User.objects.filter(
        is_active=True, client=None, groups__name__in=(*READERS, "admin")
    ).distinct()


def visible_tokens(user):
    if not user or not user.is_authenticated or not user.is_active or user.client_id is not None:
        raise PermissionDenied
    uses = AccessRecord.objects.filter(api_token_id=OuterRef("pk")).order_by("-occurred_at")
    tokens = (
        ApiToken.objects.select_related("account", "issued_by", "revoked_by")
        .defer("digest")
        .annotate(
            expired=grant_ends.has_ended(), last_used_at=Subquery(uses.values("occurred_at")[:1])
        )
    )
    return tokens if has_role(user, "admin") else tokens.filter(account=user)


def _digest(secret):
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


@sensitive_variables("secret")
@transaction.atomic
def issue_token(*, actor, account_id, label, end_date):
    if not getattr(actor, "pk", None) or not account_id:
        raise PermissionDenied
    held = {u.pk: u for u in hold_actors([actor, User(pk=account_id)])}
    actor = held.get(actor.pk)
    if not actor:
        raise PermissionDenied
    require_role(actor, "admin")
    if account_id not in held or not has_role(held[account_id], *READERS):
        raise ValidationError(_("Choose an active staff account with a study role."))
    label = label.strip()
    if not label or len(label) > 64 or not label.isprintable():
        raise ValidationError(_("Enter a label of 1 to 64 printable characters."))
    # Serialize issues for the same account, including a resubmitted confirmation.
    User.objects.select_for_update(no_key=True).get(pk=account_id)
    today = grant_ends.database_today()
    if not today <= end_date <= today + timedelta(days=365):
        raise ValidationError(_("Choose today or a date within the next 365 days."))
    if ApiToken.objects.filter(
        grant_ends.in_force(), account_id=account_id, label__iexact=label, revoked_at=None
    ).exists():
        raise ValidationError(_("This account already has an active token with that label."))
    secret = secrets.token_urlsafe(32)
    token = ApiToken.objects.create(
        account_id=account_id,
        label=label,
        ends_at=grant_ends.end_of(end_date),
        digest=_digest(secret),
        issued_by=actor,
    )
    record_event(
        actor=actor,
        action="api_token.issued",
        obj=token,
        after={"account": account_id, "label": label, "end_date": end_date.isoformat()},
    )
    return token, secret


@transaction.atomic
def revoke_token(*, actor, token_id):
    actor = hold_actor(actor)
    token = visible_tokens(actor).select_for_update(of=("self",)).filter(pk=token_id).first()
    if token is None:
        raise PermissionDenied
    if token.revoked_at or token.expired:
        raise ValidationError(_("This token is no longer active."))
    token.revoked_by = actor
    token.revoked_at = timezone.now()
    token.save(update_fields=("revoked_by", "revoked_at"))
    record_event(
        actor=actor,
        action="api_token.revoked",
        obj=token,
        after={"account": token.account_id, "revoked_at": token.revoked_at.isoformat()},
    )


@sensitive_variables("match")
def admit_request(request):
    """Limit GETs outside the study snapshot so cache writes can see concurrent counters.

    Return the credential lookup, never an authorization decision. Re-evaluate it with
    the account and scope in the same reading as the response.
    """
    match = re.fullmatch(
        r"Bearer +([A-Za-z0-9_-]{43})", request.headers.get("Authorization", ""), re.I | re.ASCII
    )
    tokens = (
        ApiToken.objects.filter(grant_ends.in_force(), digest=_digest(match[1]), revoked_at=None)
        if match
        else ApiToken.objects.none()
    )
    key = tokens.values_list("pk", flat=True).first()
    allowed = ratelimit.consume(
        request,
        app="personal_api",
        config=LIMITS,
        action="read" if key else "failed",
        key=str(key),
        limit_get=True,
    )
    return tokens, bool(allowed)
