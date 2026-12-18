"""An empty deployment reaches a scheduled visit without demo records or role shortcuts."""

import secrets

import pytest
from django.core.management import call_command
from django.urls import reverse
from helpers import field, pick, sign_in, sign_out
from playwright.sync_api import expect

from accounts.models import User
from studies.models import Visit

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]


def test_owner_manager_and_coordinator_start_the_first_study(page, monkeypatch):
    owner, manager, coordinator = (secrets.token_urlsafe(24) for _ in range(3))
    assert not User.objects.exists()
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", owner)
    call_command(
        "setup_lab",
        "--lab-name",
        "Example Research Centre",
        "--admin-username",
        "owner",
        "--admin-email",
        "owner@example.invalid",
    )
    monkeypatch.delenv("SETUP_ADMIN_PASSWORD")
    sign_in(page, "owner", owner)

    def follow(label):
        page.get_by_role("link", name=label, exact=True).first.click()

    def save(label):
        dialog.get_by_role("button", name=label, exact=True).click()
        expect(dialog).to_be_hidden()

    follow("Accounts & roles")
    page.locator(f'main a[href="{reverse("admin:accounts_user_add")}"]').click()
    for name, password, role in [
        ("lead", manager, "study_manager"),
        ("coordinator", coordinator, "client_services"),
    ]:
        page.locator("#id_username").fill(name)
        page.locator("#id_email").fill(f"{name}@example.invalid")
        page.locator("#id_password1").fill(password)
        page.locator("#id_password2").fill(password)
        page.locator("#id_groups_from").select_option(label=role)
        page.locator("#id_groups_add").click()
        if name == "lead":
            page.get_by_label("Your password").fill(owner)
        button = "Save and add another" if name == "lead" else "Save"
        page.get_by_role("button", name=button, exact=True).click()
        expect(page.locator(".messagelist .success")).to_be_visible()
        account = User.objects.get(username=name)
        assert not account.is_staff and not account.is_superuser
        assert account.groups.get().name == role

    follow("View site")
    dialog = page.locator("#vr-form-dialog")
    follow("Client organizations")
    follow("New organization")
    field(dialog, "Organization name").fill("Example Study Clinic")
    save("Create organization")
    follow("Add site")
    field(dialog, "Site name").fill("East office")
    field(dialog, "Site code").fill("EAST")
    save("Add site")
    sign_out(page, who="^owner$")

    sign_in(page, "lead", manager)
    follow("Studies")
    follow("New study")
    field(dialog, "Study code").fill("EXAMPLE-01")
    field(dialog, "Study title").fill("Example first study")
    field(dialog, "Sponsor").fill("Example sponsor")
    field(dialog, "Protocol version").fill("1.0")
    save("Create study")
    follow("Add team member")
    pick(field(dialog, "Team member"), label="coordinator")
    field(dialog, "Your password").fill(manager)
    save("Add team member")
    follow("Add site")
    pick(field(dialog, "Investigator site"), label="East office (Example Study Clinic)")
    field(dialog, "Study site code").fill("S01")
    save("Add site")
    follow("Review draft")
    follow("Add visit")
    field(dialog, "Visit name").fill("Baseline")
    field(dialog, "Study day").fill("1")
    save("Add visit")
    follow("Add requirement to Baseline")
    field(dialog, "Specimen type").fill("Matrix A")
    pick(field(dialog, "Required condition"), value="frozen")
    field(dialog, "Test code").fill("MX1")
    field(dialog, "Unit").fill("AU")
    save("Add requirement")
    follow("Publish protocol")
    field(dialog, "Reason").fill("Example schedule reviewed")
    save("Publish protocol")
    sign_out(page, who="^lead$")

    sign_in(page, "coordinator", coordinator)
    follow("Studies")
    follow("EXAMPLE-01")
    follow("Add participant")
    pick(field(dialog, "Study site"), index=1)
    field(dialog, "Participant code").fill("P-001")
    field(dialog, "Day 1").fill("2027-01-04")
    field(dialog, "Day 1").press("Tab")
    save("Add participant")
    follow("Baseline")
    visit = Visit.objects.get()
    assert visit.status == Visit.Status.SCHEDULED and visit.scheduled_on.isoformat() == "2027-01-04"
    assert visit.participant.code == "P-001" and visit.participant.site.code == "EAST"
    assert visit.plan.protocol.published_by.username == "lead"
    assert visit.requirements().get().test_code == "MX1"
    assert page.console_errors == []
