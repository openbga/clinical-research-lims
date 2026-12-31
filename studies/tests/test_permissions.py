"""The intersection of study team membership, laboratory roles and directory grants."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import ClientSite, PortalAccess
from core.models import AuditEvent
from studies import services
from studies.models import Study, StudyActivity
from studies.permissions import portal_visits, staff_studies
from studies.tests.factories import make_visit


def test_admin_has_global_access_but_does_not_retain_a_hidden_assignment(study, staff):
    admin = staff("laboratory", "admin")
    superuser = staff("owner")
    superuser.is_superuser = True
    superuser.save(update_fields=["is_superuser"])
    assert not staff_studies(superuser).exists()
    created = services.create_study(
        actor=admin, code="EX-202", title="Demo", sponsor="Example", label="Version B"
    )
    assert not created.members.exists()
    assert set(staff_studies(admin)) == {study, created}
    admin.groups.clear()
    assert not staff_studies(admin).exists()
    with pytest.raises(PermissionDenied):
        services.create_study(actor=admin, code="X", title="Demo", sponsor="Y", label="1")
    assert Study.objects.count() == 2


@pytest.mark.requirement("STU-024")
def test_assignment_never_grants_roles_and_stale_changes_fail(study, manager, staff):
    peer = staff("peer", "supervisor")
    assert not staff_studies(peer).exists()
    key = {"actor": manager, "study_id": study.pk, "user_id": peer.pk}
    with pytest.raises(PermissionDenied):
        services.add_member(actor=peer, study_id=study.pk, user_id=manager.pk)
    services.add_member(**key)
    assert list(staff_studies(peer)) == [study]
    with pytest.raises(ValidationError, match="already has"):
        services.add_member(**key)
    with pytest.raises(ValidationError, match="reason"):
        services.change_member(**key, expected_revision=1, reason="")
    services.change_member(**key, expected_revision=1, reason="Rotating off team")
    assert not staff_studies(peer).exists()
    with pytest.raises(PermissionDenied):
        services.add_member(actor=peer, study_id=study.pk, user_id=manager.pk)
    with pytest.raises(ValidationError, match="Reload"):
        services.change_member(**key, expected_revision=1, reason="Old request")
    with pytest.raises(ValidationError, match="reason"):
        services.change_member(**key, expected_revision=2, reason=" ")
    services.change_member(**key, expected_revision=2, reason="Back on team")
    with pytest.raises(ValidationError, match="Reload"):
        services.change_member(**key, expected_revision=1, reason="Outdated suspension")
    assert list(staff_studies(peer)) == [study]
    peer.groups.clear()
    assert not staff_studies(peer).exists()
    peer.refresh_from_db()
    with pytest.raises(PermissionDenied):
        services.add_member(actor=peer, study_id=study.pk, user_id=manager.pk)


@pytest.mark.requirement("STU-022")
def test_team_picker_and_service_both_exclude_ineligible_accounts(
    study, manager, staff, site, client
):
    eligible = staff("analyst", "analyst")
    inactive = staff("inactive", "reviewer")
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    portal = User.objects.create_user("portal", "site@example.invalid", client=site.client)
    for user in [manager, staff("billing", "billing"), staff("admin", "admin"), inactive, portal]:
        with pytest.raises(ValidationError):
            services.add_member(actor=manager, study_id=study.pk, user_id=user.pk)
    client.force_login(manager)
    route = reverse("lookup", args=["study-team"])
    assert [row["text"] for row in client.get(route).json()["results"]] == ["analyst"]
    client.force_login(eligible)
    assert client.get(route).status_code == 403
    assert client.get(reverse("lookup", args=["study-sites"])).status_code == 403
    mine = reverse("lookup", args=["staff-studies"])
    assert client.get(mine).json()["results"] == []
    services.add_member(actor=manager, study_id=study.pk, user_id=eligible.pk)
    make_visit(code="OTHER-202")
    assert [row["text"] for row in client.get(mine).json()["results"]] == [study.code]
    client.force_login(portal)
    assert client.get(mine).status_code == 403


@pytest.mark.requirement("STU-023")
def test_suspension_requires_another_manager_with_study_access(closeout_team, staff):
    t = closeout_team
    change = dict(study_id=t.study.pk, user_id=t.manager.pk, expected_revision=1, reason="Handoff")
    for actor in (t.analyst, t.portal, staff("unassigned", "study_manager")):
        with pytest.raises(PermissionDenied):
            services.change_member(actor=actor, **change)
    with pytest.raises(ValidationError, match="another manager"):
        services.change_member(actor=t.manager, **change)
    assert staff_studies(t.manager).filter(pk=t.study.pk).exists()
    assert not AuditEvent.objects.filter(action="study.assignment_suspended").exists()

    services.change_member(actor=t.supervisor, **change)
    assert not staff_studies(t.manager).filter(pk=t.study.pk).exists()


def _check_competing_suspensions(t, change, link, action_prefix, **target):
    start = Barrier(2, timeout=10)

    def suspend(actor):
        try:
            start.wait()
            change(
                actor=actor,
                study_id=t.study.pk,
                expected_revision=link.revision,
                reason=f"Handoff by {actor.username}",
                **target,
            )
            return actor
        except ValidationError as error:
            assert "Reload" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(suspend, [t.manager, t.supervisor]))

    assert outcomes.count(None) == 1
    winner = next(actor for actor in outcomes if actor is not None)
    link.refresh_from_db()
    assert not link.is_active and link.revision == 2
    assert StudyActivity.objects.get(study=t.study).revision == 1
    event = AuditEvent.objects.get(action__startswith=action_prefix)
    assert event.action == action_prefix + "suspended"
    assert event.actor == winner and event.reason == f"Handoff by {winner.username}"
    assert event.study == t.study and event.object_id == str(link.pk)
    assert event.before["is_active"] and not event.after["is_active"]
    assert (event.before["revision"], event.after["revision"]) == (1, 2)


@pytest.mark.requirement("STU-026")
@pytest.mark.django_db(transaction=True)
def test_competing_suspensions_record_only_the_winning_decision(closeout_team):
    t = closeout_team
    member = t.study.members.get(user=t.analyst)
    _check_competing_suspensions(
        t, services.change_member, member, "study.assignment_", user_id=t.analyst.pk
    )


@pytest.mark.requirement("STU-027")
def test_failed_restoration_preserves_suspension_until_retry(closeout_team, monkeypatch):
    t = closeout_team
    member = services.change_member(
        **t.scope, user_id=t.analyst.pk, expected_revision=1, reason="Rotation ended"
    )
    restore = dict(**t.scope, user_id=t.analyst.pk, expected_revision=2, reason="Reassigned")
    events = AuditEvent.objects.filter(action="study.assignment_restored")
    activity = StudyActivity.objects.get(study=t.study)
    record_event = services.record_event

    def interrupt(**kwargs):
        record_event(**kwargs)
        assert events.get().object_id == str(member.pk)
        assert staff_studies(t.analyst).filter(pk=t.study.pk).exists()
        raise RuntimeError("Audit interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            services.change_member(**restore)

    member.refresh_from_db()
    activity.refresh_from_db()
    assert not member.is_active and member.revision == 2
    assert activity.revision == 1 and not events.exists()
    assert not staff_studies(t.analyst).filter(pk=t.study.pk).exists()

    services.change_member(**restore)
    member.refresh_from_db()
    activity.refresh_from_db()
    assert member.is_active and member.revision == 3
    assert activity.revision == 2 and staff_studies(t.analyst).filter(pk=t.study.pk).exists()
    event = events.get()
    assert event.actor == t.supervisor and event.reason == restore["reason"]
    assert event.object_id == str(member.pk) and event.study == t.study
    assert not event.before["is_active"] and event.after["is_active"]


@pytest.mark.requirement("STU-028", "STU-029")
def test_site_changes_require_manager_in_scope_reason_and_current_revision(closeout_team, staff):
    t = closeout_team
    denied = (t.analyst, t.portal, staff("unassigned", "study_manager"))
    key = dict(study_id=t.study.pk, site_id=t.site.pk)
    events = AuditEvent.objects.filter(action__in=["study.site_suspended", "study.site_restored"])
    for revision, manager in [(1, t.manager), (2, t.supervisor)]:
        for actor in denied:
            with pytest.raises(PermissionDenied):
                services.change_site(
                    **key, actor=actor, expected_revision=revision, reason="Change"
                )
        with pytest.raises(ValidationError, match="reason"):
            services.change_site(**key, actor=manager, expected_revision=revision, reason=" ")
        assert events.count() == revision - 1
        change = dict(**key, actor=manager, expected_revision=revision, reason="Site review")
        services.change_site(**change)
        with pytest.raises(ValidationError, match="Reload"):
            services.change_site(**change)
        assert events.count() == revision
    assert list(portal_visits(t.portal)) == [t.visit]


@pytest.mark.requirement("STU-033")
@pytest.mark.django_db(transaction=True)
def test_competing_site_suspensions_record_only_the_winning_decision(closeout_team):
    t = closeout_team
    link = t.study.study_sites.get(site=t.site)
    _check_competing_suspensions(t, services.change_site, link, "study.site_", site_id=t.site.pk)
    assert not portal_visits(t.portal).exists()


@pytest.mark.requirement("STU-034")
def test_failed_site_restoration_keeps_visits_hidden_until_retry(closeout_team, monkeypatch):
    t = closeout_team
    key = dict(**t.scope, site_id=t.site.pk)
    link = services.change_site(**key, expected_revision=1, reason="Site paused")
    restore = dict(**key, expected_revision=2, reason="Site resumed")
    events = AuditEvent.objects.filter(action="study.site_restored")
    activity = StudyActivity.objects.get(study=t.study)
    record_event = services.record_event

    def interrupt(**kwargs):
        record_event(**kwargs)
        assert events.get().object_id == str(link.pk)
        assert list(portal_visits(t.portal)) == [t.visit]
        raise RuntimeError("Audit interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            services.change_site(**restore)

    link.refresh_from_db()
    activity.refresh_from_db()
    assert not link.is_active and link.revision == 2
    assert activity.revision == 1 and not events.exists()
    assert not portal_visits(t.portal).exists()

    services.change_site(**restore)
    link.refresh_from_db()
    activity.refresh_from_db()
    assert link.is_active and link.revision == 3
    assert activity.revision == 2 and list(portal_visits(t.portal)) == [t.visit]
    event = events.get()
    assert event.actor == t.supervisor and event.reason == restore["reason"]
    assert event.object_id == str(link.pk) and event.study == t.study
    assert not event.before["is_active"] and event.after["is_active"]


@pytest.mark.requirement("STU-030", "STU-031")
def test_portal_requires_current_grant_active_organization_and_matching_site(manager):
    first = make_visit(manager)
    site = first.participant.site
    other = ClientSite.objects.create(client=site.client, name="West")
    second = make_visit(manager, site=other)
    make_visit(manager, code="OTHER-202")
    portal = User.objects.create_user("portal", "site@example.invalid", client=site.client)
    assert not staff_studies(portal).exists()
    assert not portal_visits(manager).exists()
    assert not portal_visits(portal).exists()
    grant = PortalAccess.objects.create(user=portal, client=site.client)
    grant.sites.add(site)
    assert list(portal_visits(portal)) == [first]
    grant.sites.add(other)
    assert set(portal_visits(portal)) == {first, second}
    same_site = make_visit(manager, site=site, code="OTHER-303")
    assert set(portal_visits(portal)) == {first, second, same_site}
    change = {"actor": manager, "study_id": first.participant.study_id, "site_id": site.pk}
    services.change_site(**change, expected_revision=1, reason="Study access suspended")
    assert list(portal_visits(portal).order_by("pk")) == [second, same_site]
    with pytest.raises(ValidationError, match="Reload"):
        services.change_site(**change, expected_revision=1, reason="Stale")
    site.is_active = False
    site.save(update_fields=["is_active"])
    with pytest.raises(ValidationError, match="active site"):
        services.change_site(**change, expected_revision=2, reason="Restore")
    site.is_active = True
    site.save(update_fields=["is_active"])
    site.client.is_active = False
    site.client.save(update_fields=["is_active"])
    with pytest.raises(ValidationError, match="active organization"):
        services.change_site(**change, expected_revision=2, reason="Restore")
    site.client.is_active = True
    site.client.save(update_fields=["is_active"])
    services.change_site(**change, expected_revision=2, reason="Restore")
    assert set(portal_visits(portal)) == {first, second, same_site}
    site.client.is_active = False
    site.client.save(update_fields=["is_active"])
    assert not portal_visits(portal).exists()
    site.client.is_active = True
    site.client.save(update_fields=["is_active"])
    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save(update_fields=["ends_at"])
    assert not portal_visits(portal).exists()


def test_invalid_initial_version_rolls_back_the_entire_study(manager):
    with pytest.raises(ValidationError):
        services.create_study(
            actor=manager, code="INVALID", title="Example", sponsor="Example", label=" "
        )
    assert not Study.objects.exists()
