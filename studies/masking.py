"""Study-wide local test selections and named permission to see the protected results.

Callers keep their normal action roles and scope. Check the actual requested test on the
worklist and under its write locks. A file can include several tests or no result links at all,
so it needs the whole study. All three paths use the same current grant.
"""

import json

from allauth.core import context
from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, Min, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce, Upper
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.acting import hold_actor, hold_actors
from accounts.models import Deactivation, User
from accounts.roles import MASKING_CAPABILITY, has_capability, has_role, require_role
from core.audit import record_event
from core.concurrency import is_reading_account, one_reading
from results.permissions import ENTRY_ROLES, EXPORT_ROLES, READ_ROLES

from .locking import advance_activity, is_locked, require_open
from .models import (
    ProtectedTest,
    Requirement,
    ResultAccessDecision,
    Study,
    StudyCloseout,
    StudyMember,
)
from .permissions import MANAGERS, lock_study_scope, staff_studies
from .site_results import hide_on_protection

RESULT_ROLES = {*READ_ROLES, *EXPORT_ROLES, "admin"}
STALE = _("Result masking changed. Review the current settings before confirming again.")


def _role_rows(user_id):
    return User.groups.through.objects.filter(user_id=user_id, group__name__in=RESULT_ROLES)


def _in_scope(user_id, study_id):
    """Study scope of a qualifying account, including admin's all-study access."""
    admin = _role_rows(user_id).filter(group__name="admin")
    team = StudyMember.objects.filter(study_id=study_id, user_id=user_id, is_active=True)
    return Exists(admin) | Exists(team)


def _markers(user_id, study_id):
    """Used both for the approval snapshot and to test it in SQL on every subsequent read."""
    member = StudyMember.objects.filter(study_id=study_id, user_id=user_id)
    ended = Deactivation.objects.filter(user_id=user_id).order_by("-pk")
    return {
        "member_revision": Coalesce(Subquery(member.values("revision")[:1]), 0),
        "deactivation_id": Coalesce(Subquery(ended.values("pk")[:1]), 0),
        "role_memberships": ArraySubquery(_role_rows(user_id).order_by("pk").values("pk")),
    }


def _latest():
    # The later row can be a revocation or an expired grant. Never fall back to its predecessor.
    newer = ResultAccessDecision.objects.filter(
        study_id=OuterRef("study_id"),
        user_id=OuterRef("user_id"),
        revision__gt=OuterRef("revision"),
    )
    return ResultAccessDecision.objects.exclude(Exists(newer))


def _effective_grants():
    user, study = OuterRef("user_id"), OuterRef("study_id")
    markers = _markers(user, study)
    current_roles = markers.pop("role_memberships")
    # Adding another role leaves the original memberships intact. Even removing and adding
    # the very same group replaces its through row, requiring a new approval.
    return _latest().filter(
        _in_scope(user, study),
        granted=True,
        user__is_active=True,
        user__client__isnull=True,
        user__credentials_locked=False,
        role_memberships__contained_by=current_roles,
        **markers,
    )


def _active_staff(actor):
    return bool(actor and actor.is_authenticated and actor.is_active and actor.client_id is None)


def _grants(actor):
    if not _active_staff(actor):
        return ResultAccessDecision.objects.none()
    return _effective_grants().filter(user_id=actor.pk)


def granted_studies(actor):
    """Studies where the person currently has named access, independent of the action role."""
    return Study.objects.filter(Exists(_grants(actor).filter(study_id=OuterRef("pk"))))


def _masked(actor, study_id, code=None):
    selected = ProtectedTest.objects.filter(study_id=study_id)
    if code is not None:
        selected = selected.alias(key=Upper("test_code")).filter(key=Upper(code))
    return Exists(selected) & ~Exists(_grants(actor).filter(study_id=study_id))


def whole_file_studies(actor, scoped_studies):
    """Narrow a caller's role-checked study queryset, retaining ordinary studies unchanged."""
    return scoped_studies.exclude(_masked(actor, OuterRef("pk")))


def with_masking(
    actor,
    requests,
    *,
    study_field="visit__participant__study_id",
    test_field="requirement__test_code",
):
    """Annotate each scoped request by its actual local test, independent of its container."""
    return requests.annotate(is_masked=_masked(actor, OuterRef(study_field), OuterRef(test_field)))


def require_result_access(actor, study_id, test_code):
    """The caller has already checked the specific action and resolved the published test."""
    require_role(actor, *READ_ROLES)
    scope = staff_studies(actor).filter(pk=study_id)
    if not test_code or not scope.exclude(_masked(actor, study_id, Value(test_code))).exists():
        raise PermissionDenied


def require_file_access(actor, study_id):
    """Check whole-study access in addition to the caller's specific file role."""
    require_role(actor, *ENTRY_ROLES, *EXPORT_ROLES)
    if not whole_file_studies(actor, staff_studies(actor)).filter(pk=study_id).exists():
        raise PermissionDenied


def _result_users(study_id):
    return User.objects.filter(
        _in_scope(OuterRef("pk"), study_id),
        Exists(_role_rows(OuterRef("pk"))),
        is_active=True,
        client__isnull=True,
    )


def masking_state(actor, study_id):
    """Bind a preview to the current policy and grant. A fresh grant needs a fresh preview."""
    if not _active_staff(actor):
        raise PermissionDenied
    # Recheck the person's study and roles in the same statement as both markers. A shared
    # demo account can still preview ordinary work, although it can never hold a named grant.
    reader = _result_users(study_id).filter(pk=actor.pk)
    selected = ProtectedTest.objects.filter(study_id=OuterRef("pk")).order_by("-pk")
    grants = _grants(actor).filter(study_id=OuterRef("pk"))
    state = (
        Study.objects.filter(Exists(reader), pk=study_id)
        .values_list(Subquery(selected.values("pk")[:1]), Subquery(grants.values("pk")[:1]))
        .first()
    )
    if state is None:
        raise PermissionDenied
    protection, grant = state
    return [protection, grant or 0] if protection else [0, 0]


def _can_manage(actor):
    return bool(
        actor
        and actor.is_authenticated
        and not actor.credentials_locked
        and has_role(actor, *MANAGERS)
        and has_capability(actor, MASKING_CAPABILITY)
    )


@one_reading()
def can_manage_masking(actor, study_id):
    if not _active_staff(actor):
        return False
    if not is_reading_account(actor):
        actor = User.objects.filter(pk=actor.pk).first()
    return _can_manage(actor) and staff_studies(actor).filter(pk=study_id).exists()


def _require_manager(actor, study_id):
    if not can_manage_masking(actor, study_id):
        raise PermissionDenied


def _eligible(study_id):
    return _result_users(study_id).filter(credentials_locked=False)


def eligible_recipients(actor, study_id):
    """Offer only people a manager can newly approve, including those needing fresh approval."""
    _require_manager(actor, study_id)
    if is_locked(study_id):
        return User.objects.none()
    active = _effective_grants().filter(study_id=study_id, user_id=OuterRef("pk"))
    return _eligible(study_id).exclude(pk=actor.pk).exclude(Exists(active))


def _available(study_id):
    selected = (
        ProtectedTest.objects.filter(study_id=study_id)
        .alias(key=Upper("test_code"))
        .filter(key=Upper(OuterRef("test_code")))
    )
    return Requirement.objects.filter(
        plan__protocol__study_id=study_id, plan__protocol__published_at__isnull=False
    ).exclude(Exists(selected))


def available_tests(actor, study_id):
    """Offer one exact published spelling for each still available PostgreSQL Upper key."""
    _require_manager(actor, study_id)
    tests = _available(study_id)
    if is_locked(study_id):
        tests = tests.none()
    return (
        tests.values(key=Upper("test_code"))
        .annotate(code=Min("test_code"))
        .order_by("key")
        .values_list("code", flat=True)
    )


def access_decisions(actor, study_id):
    """One current decision per recipient. A grant with effective=False needs fresh approval."""
    _require_manager(actor, study_id)
    return (
        _latest()
        .filter(study_id=study_id)
        .annotate(effective=Exists(_effective_grants().filter(pk=OuterRef("pk"))))
        .select_related("user", "actor")
    )


def _check_target(intent, test_code, user_id):
    if intent == "protect":
        if (
            user_id is None
            and isinstance(test_code, str)
            and 0 < len(test_code) <= 40
            and "\x00" not in test_code
        ):
            return
    elif intent in ("grant", "revoke") and test_code == "" and type(user_id) is int:
        if 0 < user_id < 2**63:
            return
    raise ValidationError(_("Choose a result masking action and its target."))


@sensitive_variables()
def _access_change(actor, study_id, user_id, grant):
    latest = (
        ResultAccessDecision.objects.filter(study_id=study_id, user_id=user_id)
        .order_by("-revision")
        .first()
    )
    if grant:
        if actor.pk == user_id:
            raise ValidationError(_("Ask another manager to grant you access."))
        if _effective_grants().filter(study_id=study_id, user_id=user_id).exists():
            raise ValidationError(_("This account already has access to the protected results."))
    elif not latest or not latest.granted:
        raise ValidationError(_("There is no grant to revoke for this account."))

    # Revoke even after the recipient has lost their role, assignment or account access.
    users = _eligible(study_id) if grant else User.objects.all()
    markers = _markers(OuterRef("pk"), study_id)
    recipient = (
        users.filter(pk=user_id)
        .annotate(**markers)
        .values("username", "first_name", "last_name", "is_active", "credentials_locked", *markers)
        .first()
    )
    if recipient is None:
        raise ValidationError(_("Choose an eligible laboratory account for this study."))
    decision = ResultAccessDecision(
        actor=actor,
        study_id=study_id,
        user_id=user_id,
        revision=latest.revision + 1 if latest else 1,
        granted=grant,
        **({field: recipient[field] for field in markers} if grant else {}),
    )
    return decision, [latest.pk if latest else 0, recipient]


@sensitive_variables()
def _proposal(actor, study_id, intent, test_code, user_id):
    if intent != "revoke":
        require_open(study_id)
    if intent == "protect":
        if not _available(study_id).filter(test_code=test_code).exists():
            raise ValidationError(_("Choose a published test that is not already protected."))
        decision = ProtectedTest(actor=actor, study_id=study_id, test_code=test_code)
        # A new named grant changes who would see the test being selected.
        basis = (
            ResultAccessDecision.objects.filter(study_id=study_id)
            .values_list("pk", flat=True)
            .last()
        )
    else:
        decision, basis = _access_change(actor, study_id, user_id, intent == "grant")
    protection = ProtectedTest.objects.filter(study_id=study_id).values_list("pk", flat=True).last()
    closeout = StudyCloseout.objects.filter(study_id=study_id).values_list("pk", flat=True).last()
    payload = [actor.pk, study_id, intent, test_code, user_id, basis, protection, closeout]
    token = salted_hmac(
        "studies.masking", json.dumps(payload, sort_keys=True), algorithm="sha256"
    ).hexdigest()
    return decision, token


@one_reading()
def confirmation_token(*, actor, study_id, intent, test_code="", user_id=None):
    """Draw one specific change. No code, account details or reasons in the token."""
    _require_manager(actor, study_id)
    _check_target(intent, test_code, user_id)
    return _proposal(actor, study_id, intent, test_code, user_id)[1]


@sensitive_variables()
@transaction.atomic
def decide(*, actor, study_id, intent, token, reason, test_code="", user_id=None):
    """An authorized change and its history commit together under the shared study lock."""
    if not actor or not actor.is_authenticated or actor.pk is None:
        raise PermissionDenied
    _check_target(intent, test_code, user_id)
    if user_id is None:
        actor = hold_actor(actor)
    else:
        held = {u.pk: u for u in hold_actors([actor, User(pk=user_id)])}
        actor = held.get(actor.pk)
    study = lock_study_scope(actor, study_id, *MANAGERS)
    if not _can_manage(actor):
        raise PermissionDenied

    # ConfirmIdentity checks before form validation. Check the same person's proof again
    # after waiting for the gates and study, in case it expired or their factors changed.
    request = context.request
    if request is not None and request.user.pk != actor.pk:
        raise PermissionDenied
    if not confirmation.current(request):
        raise ValidationError(_(confirmation.AGAIN))

    decision, expected = _proposal(actor, study.pk, intent, test_code, user_id)
    if not isinstance(token, str) or not constant_time_compare(expected, token):
        raise ValidationError(STALE)
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or "\x00" in reason:
        raise ValidationError({"reason": _("Enter a reason of 1 to 500 characters.")})
    decision.reason = reason.strip()
    advance_activity(study.pk)
    decision.save(force_insert=True)
    if intent == "protect":
        hide_on_protection(study, decision)
        action, key = "study.test_protected", "protection"
    else:
        action = (
            "study.result_access_granted" if decision.granted else "study.result_access_revoked"
        )
        key = "access_decision"
    # The general study timeline carries no reasons, recipients, test codes or results.
    record_event(actor=actor, action=action, obj=study, after={key: decision.pk})
    return decision
