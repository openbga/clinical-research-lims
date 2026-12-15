"""The intersection of study team membership, laboratory roles and directory grants."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import ClientSite, PortalAccess
from studies import services
from studies.models import Study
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
    services.change_member(**key, expected_revision=2, reason="Back on team")
    assert list(staff_studies(peer)) == [study]
    peer.groups.clear()
    assert not staff_studies(peer).exists()
    peer.refresh_from_db()
    with pytest.raises(PermissionDenied):
        services.add_member(actor=peer, study_id=study.pk, user_id=manager.pk)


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
    change = {"actor": manager, "study_id": first.participant.study_id, "site_id": site.pk}
    services.change_site(**change, expected_revision=1, reason="Study access suspended")
    assert list(portal_visits(portal)) == [second]
    with pytest.raises(ValidationError, match="Reload"):
        services.change_site(**change, expected_revision=1, reason="Stale")
    site.is_active = False
    site.save(update_fields=["is_active"])
    with pytest.raises(ValidationError, match="active site"):
        services.change_site(**change, expected_revision=2, reason="Restore")
    site.is_active = True
    site.save(update_fields=["is_active"])
    services.change_site(**change, expected_revision=2, reason="Restore")
    assert set(portal_visits(portal)) == {first, second}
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
