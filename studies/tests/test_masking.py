"""Opt-in result protection. Every identifier, account and test is synthetic."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from threading import Barrier
from types import SimpleNamespace

import pytest
from allauth.core.context import request_context
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.utils import timezone

from accounts import confirmation
from accounts.models import CapabilityEnd, Deactivation, User
from accounts.roles import MASKING_CAPABILITY, PATIENT_CAPABILITY
from accounts.tests.test_confirm_identity import http_for, records, request_for
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent
from studies import masking, protocols, services
from studies.locking import StudyLocked
from studies.models import (
    ProtectedTest,
    Requirement,
    ResultAccessDecision,
    StudyActivity,
    StudyMember,
    Visit,
)
from studies.permissions import staff_studies
from studies.tests.factories import make_visit

from .closeout_helpers import lock, reopen, sheet
from .test_visit_status import change


def permission(code=MASKING_CAPABILITY):
    return Permission.objects.get(content_type__app_label="accounts", codename=code)


@pytest.fixture
def team(closeout_team):
    t = closeout_team
    t.manager.user_permissions.add(permission())
    return t


def target(t, intent="protect", *, actor=None, test_code="MX1", user=None):
    scope = dict(actor=actor or t.manager, study_id=t.study.pk, intent=intent)
    if intent == "protect":
        return dict(**scope, test_code=test_code)
    return dict(**scope, user_id=(user or t.analyst).pk)


def confirm(t, intent="protect", **fields):
    action = target(t, intent, **fields)
    return dict(**action, token=masking.confirmation_token(**action))


def decide(t, intent="protect", **fields):
    return masking.decide(**confirm(t, intent, **fields), reason=" Review completed ")


@pytest.mark.requirement("MSK-001")
def test_management_needs_a_personal_account_role_assignment_and_capability(closeout_team, staff):
    t = closeout_team
    code = permission()
    admin, wrong, shared = staff("admin", "admin"), staff("outside", "supervisor"), t.supervisor
    owner = User.objects.create_superuser("owner", "owner@example.invalid")
    shared.credentials_locked = True
    shared.save(update_fields=["credentials_locked"])
    t.manager.user_permissions.add(permission(PATIENT_CAPABILITY))
    t.portal.groups.add(Group.objects.get(name="admin"))
    for user in [t.portal, t.analyst, wrong, shared, owner]:
        user.user_permissions.add(code)
    assert code.name == "Can manage study result masking"
    for actor in [AnonymousUser(), t.manager, admin, t.portal, t.analyst, wrong, shared, owner]:
        assert not masking.can_manage_masking(actor, t.study.pk)
        for selector in [
            masking.eligible_recipients,
            masking.access_decisions,
            masking.available_tests,
        ]:
            with pytest.raises(PermissionDenied):
                selector(actor, t.study.pk)
        with pytest.raises(PermissionDenied):
            masking.confirmation_token(**target(t, actor=actor))
        with pytest.raises(PermissionDenied):
            masking.decide(**target(t, actor=actor), token="old", reason="Review")
    admin.user_permissions.add(code)
    assert masking.can_manage_masking(admin, t.study.pk)
    t.manager.user_permissions.add(code)
    opened = confirm(t)
    CapabilityEnd.objects.create(
        user=t.manager, permission=code, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not masking.can_manage_masking(t.manager, t.study.pk)
    with pytest.raises(PermissionDenied):
        masking.decide(**opened, reason="Review")
    group = Group.objects.create(name="study-approvers")
    group.permissions.add(code)
    t.manager.groups.add(group)
    assert masking.can_manage_masking(t.manager, t.study.pk)
    gone = User.objects.get(pk=t.manager.pk)
    gone.is_active = False
    gone.save(update_fields=["is_active"])
    assert not masking.can_manage_masking(t.manager, t.study.pk)
    with pytest.raises(PermissionDenied):
        masking.decide(**opened, reason="Review")
    assert not ProtectedTest.objects.exists()


@pytest.mark.requirement("MSK-002")
def test_recipient_picker_and_confirmation_enforce_the_same_eligibility(team, staff):
    t = team
    admin, reviewer, exporter = (
        staff("admin", "admin"),
        staff("review", "reviewer"),
        staff("files", "data_manager"),
    )
    shared, inactive = staff("shared", "analyst"), staff("former", "analyst")
    for user in [reviewer, exporter, shared, inactive]:
        services.add_member(actor=t.manager, study_id=t.study.pk, user_id=user.pk)
    shared.credentials_locked = True
    shared.save(update_fields=["credentials_locked"])
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    t.supervisor.user_permissions.add(permission())
    owner = User.objects.create_superuser("owner", "owner@example.invalid")
    outside = staff("other", "analyst")
    make_visit(outside, code="OTHER")
    t.portal.groups.add(Group.objects.get(name="admin"))
    assert set(masking.eligible_recipients(t.supervisor, t.study.pk)) == {
        admin,
        reviewer,
        exporter,
        t.analyst,
    }
    with pytest.raises(ValidationError, match="another manager"):
        confirm(t, "grant", actor=t.supervisor, user=t.supervisor)
    for user in [owner, outside, t.supervisor, t.manager, t.portal, shared, inactive]:
        refused = target(t, "grant", actor=t.supervisor, user=user)
        with pytest.raises(ValidationError):
            masking.confirmation_token(**refused)
        with pytest.raises(ValidationError):
            masking.decide(**refused, token="old", reason="Review")
    assert not ResultAccessDecision.objects.exists()
    for user in [admin, reviewer, exporter, t.analyst]:
        grant = decide(t, "grant", user=user)
        assert grant.granted and grant.revision == 1
        assert grant.member_revision == (0 if user == admin else 1)
        assert grant.role_memberships == list(
            User.groups.through.objects.filter(user=user).values_list("pk", flat=True)
        )
        with pytest.raises(ValidationError, match="already"):
            confirm(t, "grant", user=user)
    assert not masking.eligible_recipients(t.supervisor, t.study.pk).exists()
    assert not t.study.members.filter(user=admin).exists()
    decide(t)
    masking.require_file_access(exporter, t.study.pk)
    masking.require_result_access(reviewer, t.study.pk, "MX1")
    with pytest.raises(PermissionDenied):
        masking.require_file_access(reviewer, t.study.pk)
    with pytest.raises(PermissionDenied):
        masking.require_result_access(exporter, t.study.pk, "MX1")


def test_named_grants_are_additional_to_role_and_scope_and_apply_per_requested_test(
    team, staff, django_assert_num_queries
):
    t = team
    other = make_visit(t.analyst, code="OTHER").participant.study
    admin = staff("admin", "admin")
    admin.user_permissions.add(permission())
    t.supervisor.user_permissions.add(permission())
    scoped = staff_studies(t.analyst)
    assert set(masking.whole_file_studies(t.analyst, scoped)) == {t.study, other}
    with django_assert_num_queries(1):
        assert masking.masking_state(t.analyst, t.study.pk) == [0, 0]
    for user in [t.manager, t.portal, AnonymousUser()]:
        with pytest.raises(PermissionDenied):
            masking.masking_state(user, t.study.pk)
    with pytest.raises(PermissionDenied):
        masking.masking_state(t.supervisor, other.pk)
    protection = decide(t)
    for user in [t.analyst, t.supervisor, admin]:
        assert not masking.granted_studies(user).exists()
        with pytest.raises(PermissionDenied):
            masking.require_result_access(user, t.study.pk, "mx1")
        masking.require_result_access(user, t.study.pk, "MX2")
        with pytest.raises(PermissionDenied):
            masking.require_file_access(user, t.study.pk)
    with django_assert_num_queries(1):
        assert list(masking.whole_file_studies(t.analyst, scoped)) == [other]
    rows = Requirement.objects.filter(plan__protocol__study__in=scoped)

    def flags():
        with django_assert_num_queries(1):
            return list(
                masking.with_masking(
                    t.analyst, rows, study_field="plan__protocol__study_id", test_field="test_code"
                ).values_list("is_masked", flat=True)
            )

    assert flags() == [True, False, False, False]
    grant = decide(t, "grant")
    with django_assert_num_queries(1):
        assert masking.masking_state(t.analyst, t.study.pk) == [protection.pk, grant.pk]
    assert flags() == [False] * 4
    with django_assert_num_queries(1):
        assert list(masking.granted_studies(t.analyst)) == [t.study]
    assert set(masking.whole_file_studies(t.analyst, scoped)) == {t.study, other}
    masking.require_file_access(t.analyst, t.study.pk)
    masking.require_result_access(t.analyst, t.study.pk, "MX1")
    with pytest.raises(PermissionDenied):
        masking.require_result_access(t.supervisor, other.pk, "MX1")
    second = decide(t, test_code="MX2")
    assert masking.masking_state(t.analyst, t.study.pk) == [second.pk, grant.pk]
    assert flags() == [False] * 4
    revoke = decide(t, "revoke", actor=admin)
    assert revoke.revision == 2 and not revoke.granted
    assert not masking.granted_studies(t.analyst).exists()
    assert masking.masking_state(t.analyst, t.study.pk) == [second.pk, 0]
    assert flags() == [True, True, False, False]
    with pytest.raises(ValidationError, match="no grant"):
        confirm(t, "revoke")
    renewed = decide(t, "grant")
    assert renewed.revision == 3 and renewed.pk != grant.pk
    assert masking.masking_state(t.analyst, t.study.pk) == [second.pk, renewed.pk]
    latest = masking.access_decisions(t.manager, t.study.pk)
    with django_assert_num_queries(1):
        row = latest.get()
        assert row == renewed and row.effective and row.user == t.analyst and row.actor == t.manager
    assert t.study.result_access_decisions.count() == 3


@pytest.mark.requirement("MSK-003")
def test_historical_and_future_published_codes_match_postgresql_upper_only(team):
    t = team
    draft = protocols.amend_protocol(
        **t.scope, source_id=t.study.current_protocol().pk, label="2", reason="New schedule"
    )
    plan = draft.plans.get()
    for revision, (original, replacement) in enumerate([("MX1", "mx1"), ("MX2", "NX2")], 1):
        item = plan.requirements.get(test_code=original)
        protocols.save_requirement(
            **t.scope,
            protocol_id=draft.pk,
            plan_id=plan.pk,
            requirement_id=item.pk,
            expected_revision=revision,
            specimen_type=item.specimen_type,
            test_code=replacement,
            unit=item.unit,
            reason="Local code changed",
        )
    assert list(masking.available_tests(t.manager, t.study.pk)) == ["MX1", "MX2"]
    for code in ["mx1", "NX2", "unknown"]:
        with pytest.raises(ValidationError, match="published"):
            confirm(t, test_code=code)
    decide(t)
    protocols.publish_protocol(
        **t.scope, protocol_id=draft.pk, expected_revision=3, reason="Agreed"
    )
    assert list(masking.available_tests(t.manager, t.study.pk)) == ["MX2", "NX2"]
    with pytest.raises(ValidationError, match="protected"):
        confirm(t, test_code="mx1")
    historical = decide(t, test_code="MX2")
    assert historical.test_code == "MX2"
    rows = masking.with_masking(
        t.analyst,
        Requirement.objects.all(),
        study_field="plan__protocol__study_id",
        test_field="test_code",
    )
    assert dict(rows.values_list("test_code", "is_masked")) == {
        "MX1": True,
        "MX2": True,
        "mx1": True,
        "NX2": False,
    }


@pytest.mark.parametrize("lost", ["assignment", "account", "role"])
@pytest.mark.requirement("RES-010")
def test_even_temporary_loss_of_eligibility_requires_another_approval(team, lost):
    t = team
    user = t.analyst
    reviewer = Group.objects.create(name="reviewer")
    analyst = Group.objects.get(name="analyst")
    user.groups.add(reviewer)
    decide(t)
    original = decide(t, "grant")
    assert len(original.role_memberships) == 2
    assert original.role_memberships == sorted(original.role_memberships)
    extra = Group.objects.create(name="data_manager")
    user.groups.add(extra)
    assert masking.granted_studies(user).exists()
    user.groups.remove(extra)
    assert masking.granted_studies(user).exists()

    def assignment(revision):
        services.change_member(
            **t.scope, user_id=user.pk, expected_revision=revision, reason="Team"
        )

    def set_active(active):
        current = User.objects.get(pk=user.pk)
        current.is_active = active
        current.save(update_fields=["is_active"])

    if lost == "assignment":
        assignment(1)
    elif lost == "account":
        set_active(False)
    else:
        user.groups.remove(analyst)
    assert not masking.granted_studies(user).exists()
    if lost == "assignment":
        assignment(2)
    elif lost == "account":
        set_active(True)
    else:
        user.groups.add(analyst)
    assert not masking.granted_studies(user).exists()
    assert not masking.whole_file_studies(user, staff_studies(user)).exists()
    with pytest.raises(PermissionDenied):
        masking.require_result_access(user, t.study.pk, "MX1")
    latest = masking.access_decisions(t.manager, t.study.pk).get()
    assert latest == original and latest.granted and not latest.effective
    assert masking.eligible_recipients(t.manager, t.study.pk).filter(pk=user.pk).exists()
    renewed = decide(t, "grant")
    assert renewed.revision == 2 and renewed.granted
    assert renewed.member_revision == (3 if lost == "assignment" else 1)
    if lost == "account":
        assert renewed.deactivation_id == Deactivation.objects.get(user=user).pk
    if lost == "role":
        assert set(original.role_memberships) - set(renewed.role_memberships)
    masking.require_result_access(user, t.study.pk, "MX1")
    # Losing the manager's authority alone does not withdraw someone else's approval.
    t.manager.groups.clear()
    assert masking.granted_studies(user).exists()


def test_admin_all_study_access_does_not_preserve_a_removed_role_or_a_grant(team, staff):
    t = team
    admin = staff("admin", "admin", "analyst")
    decide(t)
    original = decide(t, "grant", user=admin)
    assert original.member_revision == 0 and len(original.role_memberships) == 2
    admin.groups.remove(Group.objects.get(name="analyst"))
    assert staff_studies(admin).get() == t.study
    assert not masking.granted_studies(admin).exists()
    admin.groups.add(Group.objects.get(name="analyst"))
    assert not masking.granted_studies(admin).exists()
    decide(t, "grant", user=admin)
    admin.groups.remove(Group.objects.get(name="admin"))
    assert not staff_studies(admin).exists()
    admin.groups.add(Group.objects.get(name="admin"))
    assert not masking.granted_studies(admin).exists()
    assert not StudyMember.objects.filter(user=admin).exists()


@pytest.mark.parametrize("field", ["username", "first_name", "last_name"])
def test_opaque_confirmation_requires_review_after_a_recipient_rename(team, field):
    t = team
    pending = confirm(t, "grant")
    assert len(pending["token"]) == 64 and t.analyst.username not in pending["token"]
    setattr(t.analyst, field, "new-label")
    t.analyst.save(update_fields=[field])
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**pending, reason="Review")
    assert not ResultAccessDecision.objects.exists()
    decide(t, "grant")


def test_confirmations_bind_actor_study_action_target_and_eligibility(team):
    t = team
    t.supervisor.user_permissions.add(permission())
    other = make_visit(t.manager, code="OTHER")
    opened = confirm(t)
    for changes in [
        {"actor": t.supervisor},
        {"study_id": other.participant.study_id},
        {"test_code": "MX2"},
        {"token": "altered"},
        {"token": None},
        {"test_code": "", "user_id": t.analyst.pk, "intent": "grant"},
    ]:
        with pytest.raises(ValidationError, match="changed"):
            masking.decide(**{**opened, **changes}, reason="Reviewed")
    for changes in [
        {"intent": "remove"},
        {"user_id": t.analyst.pk},
        {"test_code": None},
        {"intent": "grant", "user_id": True, "test_code": ""},
    ]:
        with pytest.raises(ValidationError):
            masking.decide(**{**opened, **changes}, reason="Reviewed")
    pending = confirm(t, "grant")
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**{**pending, "user_id": t.supervisor.pk}, reason="Reviewed")
    role = Group.objects.get(name="analyst")
    t.analyst.groups.remove(role)
    with pytest.raises(ValidationError, match="eligible"):
        masking.decide(**pending, reason="Reviewed")
    t.analyst.groups.add(role)
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**pending, reason="Reviewed")
    assert not ProtectedTest.objects.exists() and not ResultAccessDecision.objects.exists()


@pytest.mark.requirement("MSK-005", "MSK-006")
def test_stale_confirmation_after_selection_or_decision_change(team):
    t = team
    opened = confirm(t)
    pending = confirm(t, "grant")
    decide(t, test_code="MX2")
    for action in [opened, pending]:
        with pytest.raises(ValidationError, match="changed"):
            masking.decide(**action, reason="Reviewed")
    opened = confirm(t)
    pending = confirm(t, "grant")
    decide(t, "grant")
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**opened, reason="Reviewed")
    earlier = confirm(t, "revoke")
    decide(t, "revoke")
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**pending, reason="Reviewed")
    decide(t, "grant")
    with pytest.raises(ValidationError, match="changed"):
        masking.decide(**earlier, reason="Reviewed")
    assert masking.granted_studies(t.analyst).get() == t.study


@pytest.mark.confirmation
@pytest.mark.requirement("MSK-004")
def test_management_checks_the_acting_persons_confirmation_at_save_time(team):
    t = team
    t.manager.set_password(token_urlsafe(32))
    t.manager.save(update_fields=["password"])
    browser = http_for(t.manager)
    for intent in ["protect", "grant", "revoke"]:
        opened = confirm(t, intent)
        with pytest.raises(ValidationError, match="Confirm"):
            masking.decide(**opened, reason="Review")
        records(browser, t.manager, "password", ago=confirmation.window() + 10)
        with (
            request_context(request_for(browser, t.manager)),
            pytest.raises(ValidationError, match="Confirm"),
        ):
            masking.decide(**opened, reason="Review")
        records(browser, t.manager, "password")
        with request_context(request_for(browser, t.analyst)), pytest.raises(PermissionDenied):
            masking.decide(**opened, reason="Review")
        with request_context(request_for(browser, t.manager)):
            masking.decide(**opened, reason="Review")
    assert ProtectedTest.objects.count() == 1 and ResultAccessDecision.objects.count() == 2


@pytest.mark.requirement("MSK-007")
def test_lock_keeps_access_but_allows_revocation_even_of_an_inactive_recipient(team):
    t = team
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    before = sheet(t.manager, t.study)
    decide(t)
    with pytest.raises(ValidationError, match="changed"):
        lock(t.manager, t.study, before.token)
    decide(t, "grant")
    selected = confirm(t, test_code="MX2")
    grant = confirm(t, "grant", user=t.supervisor)
    lock(t.manager, t.study)
    assert not masking.eligible_recipients(t.manager, t.study.pk).exists()
    assert not masking.available_tests(t.manager, t.study.pk).exists()
    masking.require_file_access(t.analyst, t.study.pk)
    for action in [selected, grant]:
        with pytest.raises(StudyLocked):
            masking.decide(**action, reason="Reviewed")
    frozen = sheet(t.supervisor, t.study)
    t.analyst.is_active = False
    t.analyst.save(update_fields=["is_active"])
    revoke = decide(t, "revoke")
    assert not revoke.granted and revoke.user == t.analyst
    with pytest.raises(ValidationError, match="changed"):
        reopen(t.supervisor, t.study, frozen.token)
    t.analyst.is_active = True
    t.analyst.save(update_fields=["is_active"])
    reopen(t.supervisor, t.study, sheet(t.supervisor, t.study).token)
    for action in [selected, grant]:
        with pytest.raises(ValidationError, match="changed"):
            masking.decide(**action, reason="Reviewed")
    lock(t.manager, t.study)
    assert not masking.granted_studies(t.analyst).exists()


@pytest.mark.requirement("MSK-009")
def test_reasons_and_study_history_disclose_only_the_decision_id(team):
    t = team
    for index, (intent, action, key) in enumerate(
        [
            ("protect", "study.test_protected", "protection"),
            ("grant", "study.result_access_granted", "access_decision"),
            ("revoke", "study.result_access_revoked", "access_decision"),
        ],
        1,
    ):
        opened = confirm(t, intent)
        for reason in ["   ", None, "N\0", "x" * 501]:
            with pytest.raises(ValidationError, match="reason"):
                masking.decide(**opened, reason=reason)
        row = decide(t, intent)
        assert row.actor == t.manager and row.recorded_at and row.reason == "Review completed"
        assert StudyActivity.objects.get(study=t.study).revision == index
        event = AuditEvent.objects.get(
            action=action, object_type="studies.study", object_id=str(t.study.pk)
        )
        assert event.actor == t.manager and event.after == {key: row.pk}
        assert event.reason == "" and event.before == {}


@pytest.mark.parametrize("intent", ["protect", "grant", "revoke"])
@pytest.mark.requirement("MSK-010")
def test_audit_failure_rolls_back_the_decision_and_activity(team, intent, monkeypatch):
    t = team
    if intent == "revoke":
        decide(t, "grant")
    before = sheet(t.manager, t.study)
    count = ResultAccessDecision.objects.count()
    opened = confirm(t, intent)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(masking, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit"):
        masking.decide(**opened, reason="Review")
    assert not ProtectedTest.objects.exists() and ResultAccessDecision.objects.count() == count
    assert sheet(t.manager, t.study).token == before.token
    assert masking.granted_studies(t.analyst).exists() == (intent == "revoke")


def test_database_guards_append_only_evidence_and_distinct_revisions(team):
    t = team
    selected = decide(t)
    granted = decide(t, "grant")
    for row in [selected, granted]:
        model = type(row)
        assert model._meta.default_permissions == ()
        assert not Permission.objects.filter(
            content_type__app_label="studies", content_type__model=model._meta.model_name
        ).exists()
        rows = model.objects.filter(pk=row.pk)
        for attempt in [lambda rows=rows: rows.update(reason="New"), rows.delete]:
            with (
                pytest.raises(DatabaseError, match="cannot be updated or deleted"),
                transaction.atomic(),
            ):
                attempt()
        row.refresh_from_db()
        assert row.reason == "Review completed"
    with pytest.raises(IntegrityError), transaction.atomic():
        ProtectedTest.objects.create(
            study=t.study, actor=t.manager, test_code="mx1", reason="Duplicate"
        )
    values = dict(
        actor=t.manager,
        study=t.study,
        user=t.analyst,
        revision=2,
        granted=True,
        role_memberships=granted.role_memberships,
        member_revision=1,
        reason="Review",
    )
    for changes in [
        {"revision": 1},
        {"actor": t.analyst},
        {"role_memberships": []},
        {"reason": ""},
        {"granted": False},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            ResultAccessDecision.objects.create(**{**values, **changes})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("intent", ["protect", "grant", "revoke"])
@pytest.mark.requirement("MSK-008")
def test_two_managers_cannot_commit_the_same_confirmation_twice(team, intent):
    t = team
    t.supervisor.user_permissions.add(permission())
    if intent == "revoke":
        decide(t, "grant")
    first, second = [confirm(t, intent, actor=actor) for actor in [t.manager, t.supervisor]]
    ready = Barrier(2, timeout=15)

    def compete(opened):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait()
                masking.decide(**opened, reason="Review")
        except ValidationError:
            return "refused"
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, [first, second], timeout=30))
    assert sorted(outcomes) == ["refused", "saved"]
    assert ProtectedTest.objects.count() == (1 if intent == "protect" else 0)
    assert ResultAccessDecision.objects.count() == {"protect": 0, "grant": 1, "revoke": 2}[intent]
    assert StudyActivity.objects.get(study=t.study).revision == (2 if intent == "revoke" else 1)


@pytest.mark.django_db
def test_reset_clears_masking_without_giving_announced_accounts_authority(monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    monkeypatch.setenv("DEMO_PASSWORD", token_urlsafe(32))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", token_urlsafe(32))
    call_command("seed_demo", verbosity=0)
    manager = User.objects.get(username="demo_study_manager")
    analyst = User.objects.get(username="demo_analyst")
    study = staff_studies(manager).first()
    assert not masking.can_manage_masking(manager, study.pk)
    manager.user_permissions.add(permission())
    assert masking.eligible_recipients(manager, study.pk).filter(pk=analyst.pk).exists()
    selected = masking.available_tests(manager, study.pk).first()
    for target_data in [
        dict(intent="protect", test_code=selected),
        dict(intent="grant", user_id=analyst.pk),
    ]:
        action = dict(actor=manager, study_id=study.pk, **target_data)
        masking.decide(**action, token=masking.confirmation_token(**action), reason="Review")
    assert masking.granted_studies(analyst).get() == study
    call_command("reset_demo", announce_accounts=True, interactive=False, verbosity=0)
    assert not ProtectedTest.objects.exists() and not ResultAccessDecision.objects.exists()
    assert not User.user_permissions.through.objects.exists()
    admin = User.objects.get(username="demo_admin")
    admin.user_permissions.add(permission())
    study = staff_studies(admin).first()
    shared = User.objects.get(username="demo_analyst")
    assert shared.credentials_locked
    assert masking.masking_state(shared, study.pk) == [0, 0]
    assert not masking.eligible_recipients(admin, study.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_one_reading_is_coherent_across_concurrent_revocation_and_the_next_read_is_fresh(team):
    t = team
    selection = decide(t)
    grant = decide(t, "grant")
    revocation = confirm(t, "revoke")

    def revoke():
        try:
            masking.decide(**revocation, reason="Review")
        finally:
            connections.close_all()

    request = SimpleNamespace(user=t.analyst)
    with one_reading():
        actor = reading_account(request)
        masking.require_result_access(actor, t.study.pk, "MX1")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(revoke).result(timeout=15)
        assert masking.masking_state(actor, t.study.pk) == [selection.pk, grant.pk]
        masking.require_file_access(actor, t.study.pk)
    with one_reading():
        actor = reading_account(request)
        assert masking.masking_state(actor, t.study.pk) == [selection.pk, 0]
        with pytest.raises(PermissionDenied):
            masking.require_result_access(actor, t.study.pk, "MX1")
        with pytest.raises(PermissionDenied):
            masking.require_file_access(actor, t.study.pk)
