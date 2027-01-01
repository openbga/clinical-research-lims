"""C1 organization type, parent and account owner; C3 contact responsibilities and tap-to-call;
C4 portal access (linked contact and scope)."""

from datetime import UTC, datetime, time, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse

from accounts.grant_ends import TransactionTime, later_today
from clients import services
from clients.models import Client, ClientContact, ClientSite, PortalAccess
from clients.portal import portal_contacts, portal_sites
from clients.services import (
    add_contact,
    create_client,
    set_portal_access,
    update_client,
    update_contact,
)
from core.models import AuditEvent

from .conftest import MANAGERS, PASSWORD, READ_ONLY

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    return make_user("manager", "client_services")


def _reparent(actor, client, parent):
    client.refresh_from_db()
    return update_client(
        actor=actor,
        client_id=client.pk,
        expected_revision=client.revision,
        reason="Group change",
        parent=parent,
    )


# C1 -----------------------------------------------------------------------------------------


def test_parent_and_type_are_recorded_and_audited(manager):
    system = create_client(
        actor=manager, name="Example Health Network", organization_type="hospital"
    )
    hospital = create_client(actor=manager, name="Example Surgical Hospital", parent=system)
    assert hospital.parent == system
    assert list(system.children.all()) == [hospital]
    created = AuditEvent.objects.get(action="client.created", object_id=str(hospital.pk))
    assert created.after["parent"] == system.pk


@pytest.mark.parametrize(
    ("language", "parent", "member", "empty"),
    [
        ("en", "Parent organization", "Member organizations", "None"),
        ("es", "Organización matriz", "Organizaciones miembros", "Ninguna"),
        ("de", "Übergeordnete Organisation", "Mitgliedsorganisationen", "Keine"),
        ("fr", "Organisme de rattachement", "Organismes membres", "Aucun"),
    ],
)
def test_organization_relationships_render_localized_empty_facts(
    client, manager, clinic, language, parent, member, empty
):
    client.force_login(manager)
    response = client.get(
        reverse("clients:client-detail", args=[clinic.pk]), HTTP_ACCEPT_LANGUAGE=language
    )

    assert response.status_code == 200
    assert response["Content-Language"] == language
    for label in (parent, member):
        assert f'<dt>{label}</dt><dd><span class="vr-muted">{empty}</span></dd>' in (
            response.content.decode()
        )


def test_organization_cannot_be_its_own_parent(manager):
    org = create_client(actor=manager, name="Example Org")
    with pytest.raises(ValidationError) as exc:
        _reparent(manager, org, org)
    assert "parent" in exc.value.message_dict


def test_two_level_cycle_refused(manager):
    a = create_client(actor=manager, name="Example A")
    b = create_client(actor=manager, name="Example B", parent=a)
    with pytest.raises(ValidationError) as exc:
        _reparent(manager, a, b)
    assert "parent" in exc.value.message_dict
    a.refresh_from_db()
    assert a.parent is None


def test_three_level_cycle_refused(manager):
    a = create_client(actor=manager, name="Example A")
    b = create_client(actor=manager, name="Example B", parent=a)
    c = create_client(actor=manager, name="Example C", parent=b)
    with pytest.raises(ValidationError):
        _reparent(manager, a, c)
    # Moving within the tree without a loop is fine.
    _reparent(manager, c, a)
    assert Client.objects.get(pk=c.pk).parent == a


def test_database_refuses_self_parent():
    org = Client.objects.create(name="Example Org")
    org.parent_id = org.pk
    with pytest.raises(IntegrityError), transaction.atomic():
        org.save()


def test_account_owner_must_be_active_staff(manager, make_user, clinic):
    portal = make_user("portal", client=clinic)
    no_role = make_user("norole")
    inactive = make_user("gone", "client_services", is_active=False)
    for owner in (portal, no_role, inactive):
        with pytest.raises(ValidationError) as exc:
            create_client(actor=manager, name="Example Org", account_owner=owner)
        assert "account_owner" in exc.value.message_dict
    staff = make_user("owner", "client_services")
    org = create_client(actor=manager, name="Example Org", account_owner=staff)
    assert org.account_owner == staff
    # An owner who later lost their role does not block unrelated edits.
    staff.groups.clear()
    update_client(
        actor=manager, client_id=org.pk, expected_revision=1, reason="Phone", phone="555-0199"
    )
    with pytest.raises(ValidationError):
        update_client(
            actor=manager, client_id=clinic.pk, expected_revision=1, reason="x", account_owner=staff
        )


def test_client_form_saves_type_parent_and_owner(client, manager, clinic):
    system = Client.objects.create(name="Example Health Network")
    client.force_login(manager)
    response = client.post(
        reverse("clients:client-edit", args=[clinic.pk]),
        {
            "name": clinic.name,
            "account_number": clinic.account_number,
            "organization_type": "physician_practice",
            "parent": system.pk,
            "account_owner": manager.pk,
            "email": clinic.email,
            "phone": clinic.phone,
            "city": clinic.city,
            "region": clinic.region,
            "notes": clinic.notes,
            "is_active": "on",
            "expected_revision": clinic.revision,
            "reason": "Joined the health network",
        },
    )
    assert response.status_code == 302
    clinic.refresh_from_db()
    assert (clinic.organization_type, clinic.parent, clinic.account_owner) == (
        "physician_practice",
        system,
        manager,
    )
    page = client.get(reverse("clients:client-detail", args=[system.pk])).content.decode()
    assert "Member organizations" in page and clinic.name in page


def test_list_filters_by_organization_type(client, manager, clinic, hospital):
    hospital.organization_type = "public_health"
    hospital.save()
    client.force_login(manager)
    page = client.get(reverse("clients:client-list"), {"organization_type": "public_health"})
    names = [c.name for c in page.context["page_obj"]]
    assert names == [hospital.name]


# C3 -----------------------------------------------------------------------------------------


def test_contact_responsibilities_are_validated_and_ordered(manager, clinic):
    contact = add_contact(
        actor=manager,
        client_id=clinic.pk,
        name="Example Liaison",
        email="liaison@clinic.example.invalid",
        responsibilities=["results", "ordering"],
    )
    assert contact.responsibilities == ["ordering", "results"]
    assert contact.get_responsibilities_display() == [
        "Ordering and requisitions",
        "Results and reports",
    ]
    with pytest.raises(ValidationError):
        update_contact(
            actor=manager,
            contact_id=contact.pk,
            expected_revision=1,
            reason="x",
            responsibilities=["signing_authority"],
        )


def test_contact_list_has_tap_to_call_and_email(client, manager, clinic):
    ClientContact.objects.create(
        client=clinic,
        name="Example Courier",
        email="courier@clinic.example.invalid",
        phone="555 0102",
        responsibilities=["logistics"],
    )
    client.force_login(manager)
    page = client.get(reverse("clients:client-detail", args=[clinic.pk])).content.decode()
    assert 'href="tel:5550102"' in page
    assert 'href="mailto:courier@clinic.example.invalid"' in page
    assert 'href="tel:555-0100"' in page  # the organization's main phone
    assert "Supplies, couriers and shipping" in page


def test_contact_form_saves_responsibilities(client, manager, clinic, pat):
    client.force_login(manager)
    response = client.post(
        reverse("clients:contact-edit", args=[clinic.pk, pat.pk]),
        {
            "name": pat.name,
            "role": pat.role,
            "email": pat.email,
            "responsibilities": ["billing", "general"],
            "is_active": "on",
            "expected_revision": 1,
            "reason": "Also the general contact",
        },
    )
    assert response.status_code == 302
    pat.refresh_from_db()
    assert pat.responsibilities == ["billing", "general"]


# C4 -----------------------------------------------------------------------------------------


@pytest.fixture
def portal_account(make_user, clinic):
    return make_user("portal", client=clinic)


@pytest.mark.requirement("ACC-042", "ACC-044")
@pytest.mark.parametrize("role", MANAGERS)
def test_portal_access_set_then_changed_with_reason_and_audit(make_user, role, portal_account, pat):
    manager = make_user("manager", role)
    access = set_portal_access(
        actor=manager,
        user_id=portal_account.pk,
        expected_client_id=portal_account.client_id,
        contact=pat,
        whole_organization=True,
    )
    assert (access.contact, access.whole_organization, access.revision) == (pat, True, 1)
    with pytest.raises(ValidationError):  # changing it needs a reason
        set_portal_access(
            actor=manager,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            contact=None,
            whole_organization=True,
            expected_revision=1,
        )
    set_portal_access(
        actor=manager,
        user_id=portal_account.pk,
        expected_client_id=portal_account.client_id,
        contact=None,
        whole_organization=True,
        expected_revision=1,
        reason="Contact left",
    )
    events = AuditEvent.objects.filter(action="portal_access.set").order_by("occurred_at")
    assert [e.reason for e in events] == ["", "Contact left"]
    assert all(e.actor == manager and e.object_id == str(access.pk) for e in events)
    assert events[1].before["contact"] == pat.pk and events[1].after["contact"] is None
    assert events[1].after["client"] == portal_account.client_id
    assert PortalAccess.objects.get().revision == 2


def test_portal_access_refuses_stale_and_unchanged(manager, portal_account):
    set_portal_access(
        actor=manager,
        user_id=portal_account.pk,
        expected_client_id=portal_account.client_id,
        whole_organization=True,
    )
    with pytest.raises(ValidationError, match="changed"):
        set_portal_access(
            actor=manager,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            whole_organization=False,
            expected_revision=0,
            reason="x",
        )
    with pytest.raises(ValidationError, match="at least one"):
        set_portal_access(
            actor=manager,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            whole_organization=True,
            expected_revision=1,
            reason="x",
        )


@pytest.mark.requirement("ACC-043")
def test_portal_access_refuses_contact_of_another_organization(manager, portal_account, hospital):
    stranger = ClientContact.objects.create(client=hospital, name="Other", phone="555-0109")
    with pytest.raises(ValidationError) as exc:
        set_portal_access(
            actor=manager,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            contact=stranger,
            whole_organization=True,
        )
    assert "contact" in exc.value.message_dict
    assert not PortalAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="portal_access.set").exists()


@pytest.mark.requirement("ACC-043")
def test_portal_access_refuses_a_foreign_site_among_local_sites(manager, portal_account, hospital):
    local = ClientSite.objects.create(client=portal_account.client, name="North")
    other = ClientSite.objects.create(client=hospital, name="West")
    with pytest.raises(ValidationError) as exc:
        set_portal_access(
            actor=manager,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            sites=[local, other],
        )
    assert "sites" in exc.value.message_dict
    assert not PortalAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="portal_access.set").exists()


@pytest.mark.requirement("ACC-042")
def test_portal_access_is_for_portal_accounts_and_client_managers(
    make_user, manager, portal_account
):
    staff = make_user("staffer", "analyst")
    with pytest.raises(ValidationError):
        set_portal_access(
            actor=manager,
            user_id=staff.pk,
            expected_client_id=staff.client_id,
            whole_organization=True,
        )
    for role in (*READ_ONLY, "study_manager", "data_manager"):
        with pytest.raises(PermissionDenied):
            set_portal_access(
                actor=make_user(f"r-{role}", role),
                user_id=portal_account.pk,
                expected_client_id=portal_account.client_id,
                whole_organization=True,
            )
    with pytest.raises(PermissionDenied):
        set_portal_access(
            actor=portal_account,
            user_id=portal_account.pk,
            expected_client_id=portal_account.client_id,
            whole_organization=True,
        )
    assert not PortalAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="portal_access.set").exists()


@pytest.mark.requirement("ACC-045")
def test_changing_only_the_last_day_blocks_a_stale_site_edit(manager, portal_account, clinic):
    north = ClientSite.objects.create(client=clinic, name="North")
    west = ClientSite.objects.create(client=clinic, name="West")
    account = dict(actor=manager, user_id=portal_account.pk, expected_client_id=clinic.pk)
    original = set_portal_access(**account, sites=[north])
    dated = set_portal_access(
        **account,
        sites=[north],
        last_day=later_today() + timedelta(days=5),
        expected_revision=original.revision,
        reason="Temporary access",
    )
    with pytest.raises(ValidationError, match="changed"):
        set_portal_access(
            **account, sites=[west], expected_revision=original.revision, reason="Site changed"
        )
    original.refresh_from_db()
    assert original.revision == 2
    assert dated.ends_at is not None and original.ends_at == dated.ends_at
    assert list(portal_sites(portal_account)) == [north]
    assert AuditEvent.objects.filter(action="portal_access.set").count() == 2


@pytest.mark.requirement("ACC-046")
@pytest.mark.parametrize("whole", [True, False], ids=["organization", "listed-sites"])
def test_portal_scope_at_the_expiry_instant(manager, portal_account, clinic, pat, whole):
    site = ClientSite.objects.create(client=clinic, name="North")
    local = ClientContact.objects.create(client=clinic, name="North desk", phone="555-0101")
    local.sites.add(site)
    access = set_portal_access(
        actor=manager,
        user_id=portal_account.pk,
        expected_client_id=clinic.pk,
        whole_organization=whole,
        sites=[] if whole else [site],
        last_day=later_today() + timedelta(days=1),
    )
    assert list(portal_sites(portal_account)) == [site]
    assert set(portal_contacts(portal_account)) == {pat, local}

    # The database clock used for access checks is fixed throughout this test transaction.
    PortalAccess.objects.filter(pk=access.pk).update(ends_at=TransactionTime())
    assert not portal_sites(portal_account).exists()
    assert list(portal_contacts(portal_account)) == [pat]


@pytest.mark.requirement("ACC-047")
@override_settings(TIME_ZONE="UTC")
def test_failed_portal_audit_preserves_sites_and_expiry_for_retry(
    manager, portal_account, clinic, monkeypatch
):
    north = ClientSite.objects.create(client=clinic, name="North")
    west = ClientSite.objects.create(client=clinic, name="West")
    account = dict(actor=manager, user_id=portal_account.pk, expected_client_id=clinic.pk)
    day = later_today() + timedelta(days=5)
    access = set_portal_access(**account, sites=[north], last_day=day)
    old_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)
    new_end = old_end + timedelta(days=1)
    change = dict(
        **account,
        sites=[west],
        last_day=day + timedelta(days=1),
        expected_revision=access.revision,
        reason="Cover the west site",
    )
    events = AuditEvent.objects.filter(action="portal_access.set")
    initial = events.get()
    record_event = services.record_event

    def interrupt(**kwargs):
        record_event(**kwargs)
        assert events.count() == 2
        assert list(portal_sites(portal_account)) == [west]
        assert PortalAccess.objects.get(pk=access.pk).ends_at == new_end
        raise RuntimeError("Audit interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            set_portal_access(**change)

    access.refresh_from_db()
    assert access.revision == 1 and access.ends_at == old_end
    assert list(portal_sites(portal_account)) == [north]
    assert events.get() == initial

    set_portal_access(**change)
    access.refresh_from_db()
    assert access.revision == 2 and access.ends_at == new_end
    assert list(portal_sites(portal_account)) == [west]
    event = events.exclude(pk=initial.pk).get()
    assert event.actor == manager and event.reason == change["reason"]
    assert event.object_id == str(access.pk) and event.after["user"] == portal_account.pk
    assert event.before["sites"] == [north.pk] and event.before["ends_at"] == old_end.isoformat()
    assert event.after["sites"] == [west.pk] and event.after["ends_at"] == new_end.isoformat()


def test_portal_access_page(client, make_user, manager, portal_account, pat, hospital):
    url = reverse("clients:portal-access-edit", args=[pat.client_id, portal_account.pk])
    client.force_login(make_user("tech", "analyst"))
    assert client.get(url).status_code == 403
    client.force_login(manager)
    # Another organization's URL for this account is a 404.
    assert (
        client.get(
            reverse("clients:portal-access-edit", args=[hospital.pk, portal_account.pk])
        ).status_code
        == 404
    )
    page = client.get(url)
    assert page.status_code == 200 and "Access not set" in page.content.decode()
    response = client.post(
        url, {"contact": pat.pk, "scope": "organization", "expected_revision": 0}
    )
    assert response.status_code == 302
    detail = client.get(reverse("clients:client-detail", args=[pat.client_id])).content.decode()
    assert "The whole organization" in detail
    # A stale second form keeps its input and explains.
    response = client.post(
        url,
        {"contact": "", "scope": "organization", "expected_revision": 0, "reason": "Stale"},
    )
    assert response.status_code == 200
    assert "changed" in response.content.decode()


def test_portal_account_cannot_reach_staff_pages(client, portal_account, clinic):
    client.login(username=portal_account.username, password=PASSWORD)
    url = reverse("clients:portal-access-edit", args=[clinic.pk, portal_account.pk])
    assert client.get(url).status_code == 403
