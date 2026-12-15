"""A manager takes one synthetic study from setup to a scheduled visit."""

import secrets

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_publish_register_cancel_and_restore(page: Page, view: View):
    from clients.models import Client, ClientSite
    from specimens import services as receiving
    from specimens.models import Specimen
    from studies.models import Visit
    from studies.services import add_member

    password = secrets.token_urlsafe(18)
    manager = make_user("study_lead", password, "study_manager")
    site = ClientSite.objects.create(
        client=Client.objects.create(name="Example organization"), name="West office"
    )
    sign_in(page, manager.username, password)
    page.goto(reverse("study-list"))
    dialog = page.locator("#vr-form-dialog")

    def open_form(label):
        page.get_by_role("link", name=label).first.click()
        expect(dialog).to_be_visible()

    def save(label):
        dialog.get_by_role("button", name=label, exact=True).click()
        expect(dialog).to_be_hidden()

    open_form("New study")
    field(dialog, "Study code").fill("EX-17")
    field(dialog, "Study title").fill("Example visit schedule")
    field(dialog, "Sponsor").fill("Example sponsor")
    field(dialog, "Protocol version").fill("1.0")
    save("Create study")
    page.get_by_role("link", name="Review draft").first.click()
    open_form("Edit version")
    field(dialog, "Protocol version").fill("1.1")
    field(dialog, "Reason").fill("Correct sponsor label")
    save("Save changes")
    expect(page.get_by_role("heading", level=1)).to_contain_text("1.1")
    open_form("Add visit")
    field(dialog, "Visit name").fill("Baseline")
    field(dialog, "Time point").fill("Morning")
    field(dialog, "Study day").fill("1")
    field(dialog, "Late days").fill("1")
    save("Add visit")
    expect(page.get_by_role("link", name="Publish protocol")).to_have_count(0)
    open_form("Add requirement")
    field(dialog, "Specimen type").fill("Matrix A")
    field(dialog, "Test code").fill("M1")
    field(dialog, "Unit").fill("AU")
    save("Add requirement")
    open_form("Publish protocol")
    field(dialog, "Reason").fill("Example schedule reviewed")
    save("Publish protocol")

    open_form("Add site")
    pick(field(dialog, "Investigator site"), label=str(site))
    field(dialog, "Study site code").fill("W1")
    save("Add site")
    open_form("Add participant")
    pick(field(dialog, "Study site"), index=1)
    field(dialog, "Participant code").fill("PX-04")
    field(dialog, "Day 1").fill("2026-09-03")
    field(dialog, "Day 1").press("Tab")
    save("Add participant")
    page.get_by_role("link", name="Baseline").first.click()
    expect(page.get_by_text("2026-09-04", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Reconcile specimens").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    open_form("Change visit status")
    pick(field(dialog, "Visit status"), value="cancelled")
    field(dialog, "Reason").fill("Site confirmed cancellation")
    save("Change visit status")
    expect(page.get_by_text("Site confirmed cancellation", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Reconcile specimens")).to_have_count(0)
    open_form("Restore visit")
    field(dialog, "Reason").fill("Site corrected cancellation")
    save("Restore visit")
    expect(page.get_by_role("link", name="Reconcile specimens").first).to_be_visible()
    visit = Visit.objects.get()
    assert visit.status == Visit.Status.SCHEDULED
    if not view.phone:
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        panel = page.locator("#vr-documentation")
        expect(panel.locator("[data-vr-documentation-id]")).to_have_attribute(
            "data-vr-documentation-id", "studies-visit-detail"
        )
        expect(panel.get_by_role("heading", level=2)).to_be_focused()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
    # Another assigned staff member records a held arrival. Review the queue as the manager.
    receiver = make_user("receiver", password, "client_services")
    add_member(actor=manager, study_id=visit.participant.study_id, user_id=receiver.pk)
    receiving.dispatch(
        actor=receiver,
        visit_id=visit.pk,
        dispatched_at=timezone.now(),
        reference="EX-1",
        barcodes={visit.requirements().get().pk: "E2E-01"},
    )
    line = visit.specimens.get()
    receiving.receive(
        actor=receiver,
        specimen_id=line.pk,
        expected_revision=line.revision,
        barcode=line.barcode,
        received_at=timezone.now(),
        location="Receiving",
        decision=Specimen.Status.HELD,
        reason="Review requested",
    )
    page.goto(reverse("visit-list", query={"attention": "open"}))
    row = page.locator('table[data-vr-grid="studies.visits"] tbody tr')
    expect(row).to_have_count(1)
    expect(row).to_contain_text("1 of 1")
    expect(row.get_by_text("0 accepted")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    row.get_by_role("link", name="1 open").click()
    expect(page).to_have_url(reverse("reconcile-visit", args=[visit.pk]))
    assert page.console_errors == []
