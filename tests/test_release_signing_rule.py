"""Administration and transaction boundaries of the result signature requirement."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, connections, transaction
from django.urls import reverse

from core import release_signing
from core.models import AuditEvent, ReleaseSigningRule

pytestmark = pytest.mark.django_db

CHANGE = {"enabled": True, "expected_revision": 0, "reason": "Require approval on release."}


@pytest.mark.requirement("SIG-001")
def test_only_active_admins_can_change_the_rule(client, staff, portal_user, client_org):
    url = reverse("release-signing-edit")
    for actor in (staff("lab", "supervisor"), portal_user(client_org)):
        client.force_login(actor)
        assert client.get(url).status_code == client.post(url, CHANGE).status_code == 403
        with pytest.raises(PermissionDenied):
            release_signing.save_rule(actor=actor, **CHANGE)
    admin = staff("owner", "admin")
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        release_signing.save_rule(actor=admin, **CHANGE)
    assert not ReleaseSigningRule.objects.exists()


@pytest.mark.requirement("SIG-001", "SIG-002")
@pytest.mark.confirmation
def test_confirmed_admin_changes_the_rule_with_reasons_and_history(client, staff):
    admin = staff("owner", "admin")
    admin.set_password("synthetic-test-password")
    admin.save()
    client.force_login(admin)
    url = reverse("release-signing-edit")
    assert not release_signing.rule().enabled
    assert b'name="confirm_password"' in client.get(url).content
    assert client.post(url, {**CHANGE, "confirm_password": "incorrect"}).status_code == 200
    assert not ReleaseSigningRule.objects.exists()

    saved = client.post(url, {**CHANGE, "confirm_password": "synthetic-test-password"})
    assert saved.status_code == 302 and saved.url == reverse("security-settings")
    assert release_signing.rule().enabled
    changes = AuditEvent.objects.filter(action=release_signing.ACTION)
    event = changes.get()
    assert event.actor == admin and event.reason == CHANGE["reason"]
    assert event.before == {"enabled": False} and event.after == {"enabled": True}
    page = client.get(saved.url).content.decode()
    assert "Result signatures changed" in page and CHANGE["reason"] in page
    assert "Required (was Not required)" in page
    assert f'href="{url}"' in page

    stale = client.post(url, {"expected_revision": 0, "reason": "Review policy changed."})
    assert b"Reload and compare" in stale.content and b"Review policy changed." in stale.content
    assert release_signing.rule().enabled and changes.count() == 1
    saved = client.post(url, {"expected_revision": 1, "reason": "Revision approved."})
    assert saved.status_code == 302 and not release_signing.rule().enabled
    assert release_signing.rule().revision == 2
    disabled = changes.exclude(pk=event.pk).get()
    assert disabled.before == {"enabled": True} and disabled.after == {"enabled": False}


@pytest.mark.requirement("SIG-002")
def test_only_real_changes_with_a_reason_are_recorded(staff, monkeypatch):
    admin = staff("owner", "admin")
    for invalid in ({"reason": " "}, {"enabled": "yes"}):
        with pytest.raises(ValidationError):
            release_signing.save_rule(actor=admin, **(CHANGE | invalid))
    _, changed = release_signing.save_rule(actor=admin, **(CHANGE | {"enabled": False}))
    assert not changed
    assert not AuditEvent.objects.filter(action=release_signing.ACTION).exists()

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(release_signing, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        release_signing.save_rule(actor=admin, **CHANGE)
    assert not ReleaseSigningRule.objects.exists()


@pytest.mark.requirement("SIG-003")
@pytest.mark.django_db(transaction=True)
def test_first_save_waits_for_a_release_using_the_default(staff):
    admin = staff("owner", "admin")

    def enable():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '300ms'")
                release_signing.save_rule(actor=admin, **CHANGE)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assert not release_signing.locked_rule().enabled
            with pytest.raises(OperationalError) as blocked:
                pool.submit(enable).result(timeout=10)
            assert blocked.value.__cause__.sqlstate == "55P03"  # lock_not_available
        pool.submit(enable).result(timeout=10)
    assert release_signing.rule().enabled
