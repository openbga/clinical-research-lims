"""Point-in-time access reviews. Store only the directory facts shown to the administrator."""

import json
from collections import defaultdict
from datetime import date

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Prefetch
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _

from clients.models import ClientSite, PortalAccess
from core.audit import record_event
from core.concurrency import one_reading
from studies.models import StudyMember

from .acting import hold_actor
from .grant_ends import database_today, has_ended, iso, last_day_of
from .models import AccessReview, CapabilityEnd, User
from .roles import CAPABILITIES, ROLES, require_role

ACTION = "account.access_reviewed"


def _end(grant):
    if grant is None or grant.ends_at is None:
        return {}
    return {"last_day": last_day_of(grant.ends_at).isoformat(), "ended": grant.ended}


def _portal(user):
    grant = getattr(user, "portal_access", None)
    if not grant or not grant.applies_to(user):
        return {}
    sites = user.client.sites if grant.whole_organization else grant.sites
    return {
        "all": grant.whole_organization,
        "sites": [
            {
                "id": site.pk,
                "label": site.name + (f" ({site.code})" if site.code else ""),
                "active": site.is_active,
            }
            for site in sites.all()
            if site.client_id == user.client_id
        ],
        **_end(grant),
    }


def _directory():
    # Batch the many-to-many reads, including capabilities inherited through non-role groups.
    capabilities = Permission.objects.filter(
        content_type__app_label="accounts", codename__in=CAPABILITIES
    ).order_by("codename")
    sites = ClientSite.objects.only("client_id", "name", "code", "is_active").order_by("name", "pk")
    users = (
        User.objects.only(
            "username", "is_active", "last_login", "client__name", "client__is_active"
        )
        .select_related("client")
        .prefetch_related(
            Prefetch("groups__permissions", capabilities),
            Prefetch("user_permissions", capabilities),
            Prefetch("capability_ends", CapabilityEnd.objects.annotate(ended=has_ended())),
            Prefetch("portal_access", PortalAccess.objects.annotate(ended=has_ended())),
            Prefetch("portal_access__sites", sites),
            Prefetch("client__sites", sites),
        )
        .order_by("username")
    )
    assignments = defaultdict(list)
    for user_id, code, active in StudyMember.objects.order_by("study__code").values_list(
        "user_id", "study__code", "is_active"
    ):
        assignments[user_id].append({"code": code, "active": active})

    rows = []
    for user in users:
        groups = sorted(user.groups.all(), key=lambda group: group.name)
        ends = {end.permission_id: end for end in user.capability_ends.all()}
        grants = [
            {"code": permission.codename, **_end(ends.get(permission.pk))}
            for permission in user.user_permissions.all()
        ]
        grants.extend(
            {"code": permission.codename, "group": group.name}
            for group in groups
            for permission in group.permissions.all()
        )
        rows.append(
            {
                "id": user.pk,
                "username": user.username,
                "active": user.is_active,
                "last_login": iso(user.last_login),
                "roles": [group.name for group in groups if group.name in ROLES],
                "capabilities": grants,
                "studies": assignments[user.pk],
                "organization": user.client.name if user.client_id else "",
                "organization_id": user.client_id,
                "organization_active": user.client.is_active if user.client_id else None,
                "portal": _portal(user),
            }
        )
    return rows


def directory(actor):
    """Read inside one_reading. A review always covers the complete directory."""
    require_role(actor, "admin")
    previous = AccessReview.objects.order_by("-pk").first()
    rows = _directory()
    # A sign-in changes no access. Capture the latest sign-in when saving without
    # making every administrator restart the review whenever someone signs in.
    grants = [{k: v for k, v in row.items() if k != "last_login"} for row in rows]
    state = json.dumps([previous.pk if previous else None, grants], sort_keys=True)
    token = salted_hmac("accounts.access_review", state, algorithm="sha256").hexdigest()
    return rows, previous, token


def _references(changes, rows):
    names = {row["username"] for row in rows}
    references = {}
    for line in changes.splitlines():
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or parts[0] not in names or parts[0] in references:
            raise ValidationError(
                {
                    "changes": _(
                        "Use each listed username once, followed by a space and a change reference."
                    )
                }
            )
        references[parts[0]] = parts[1].strip()
    return references


def _record(actor, period_start, period_end, note, changes, expected):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    rows, previous, token = directory(actor)
    if not constant_time_compare(expected, token):
        raise ValidationError(
            _("Accounts or the previous review changed. Reload and compare before recording.")
        )
    if not (
        type(period_start) is date
        and type(period_end) is date
        and period_start <= period_end <= database_today()
    ):
        raise ValidationError({"period_end": _("Choose a date from the start date through today.")})
    if not note.strip() or len(note) > 1000:
        raise ValidationError({"note": _("Enter a note of up to 1,000 characters.")})
    references = _references(changes, rows)
    for row in rows:
        row["reference"] = references.get(row["username"], "")
        row["outcome"] = "changed" if row["reference"] else "kept"

    review = AccessReview.objects.create(
        reviewer=actor,
        reviewer_username=actor.username,
        previous=previous,
        period_start=period_start,
        period_end=period_end,
        note=note.strip(),
        accounts=rows,
    )
    record_event(
        actor=actor,
        action=ACTION,
        obj=review,
        after={"accounts": len(rows), "changed": len(references)},
    )
    return review


def record_review(*, actor, period_start, period_end, note, changes, expected):
    # One consistent snapshot, without locking every account in the laboratory.
    # The unique predecessor also serializes two submissions of the same initial state.
    try:
        with one_reading(), transaction.atomic():
            return _record(actor, period_start, period_end, note, changes, expected)
    except (IntegrityError, OperationalError) as exc:
        cause = exc.__cause__
        if (
            getattr(getattr(cause, "diag", None), "constraint_name", None)
            != "access_review_successor"
            and getattr(cause, "sqlstate", None) != "40001"
        ):
            raise
        raise ValidationError(
            _("Accounts or the previous review changed. Reload and compare before recording.")
        ) from exc
