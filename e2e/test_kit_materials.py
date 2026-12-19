"""Follow a lot from the expiry list to its stock and status history."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_review_and_adjust_lots(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("kit-materials"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.locator("table").first.locator("tbody tr")).to_have_count(4)
    expect(page.get_by_role("link", name="KM-04")).to_be_visible()
    expect(page.get_by_role("link", name="KT-101")).to_be_visible()
    page.get_by_role("link", name="KM-02").press("Enter")
    expect(page.get_by_text("Quarantined", exact=True)).to_be_visible()
    expect(page.get_by_text("Packaging damaged on arrival.", exact=True)).to_be_visible()
    page.get_by_role("link", name="KT-202").press("Enter")
    page.get_by_role("link", name="Adjust stock").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "New quantity on hand").fill("37")
    dialog.get_by_role("button", name="Adjust stock").press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(field(dialog, "New quantity on hand")).to_have_value("37")
    field(dialog, "Reason").fill("Count verified")
    dialog.get_by_role("button", name="Adjust stock").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-timeline")).to_contain_text("Count verified")
    expect(page.get_by_text("Quarantined", exact=True).first).to_be_visible()
    page.get_by_role("link", name="Change lot status").press("Enter")
    pick(field(dialog, "Lot status"), label="Withdrawn")
    field(dialog, "Reason").fill("Recall REF-27")
    dialog.get_by_role("button", name="Change lot status").click()
    expect(dialog).to_be_hidden()
    history = page.locator(".vr-timeline")
    for text in ("Packaging damaged on arrival.", "Recall REF-27", "Withdrawn"):
        expect(history).to_contain_text(text)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []


def test_receive_non_expiring_lot(page, demo):
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("kit-materials"))
    expect(page.get_by_role("link", name="New material")).to_have_count(0)
    page.get_by_role("link", name="KM-03").click()
    page.get_by_role("link", name="Receive lot").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.locator("#id_quantity_unit")).to_have_text("box")
    field(dialog, "Lot number").fill("KT-304")
    field(dialog, "Supplier reference").fill("REF-304")
    field(dialog, "Quantity received").fill("18")
    dialog.get_by_role("button", name="Receive lot").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", name="KM-03 · KT-304")).to_be_visible()
    expect(page.get_by_role("link", name="Change lot status")).to_have_count(0)
    expect(page.get_by_text("Lot received", exact=True)).to_be_visible()
    assert page.console_errors == []


def test_materials_help_and_release_notes(page, demo):
    from test_language import choose

    sign_in(page, "demo_study_manager", demo.password)
    page.goto(reverse("kit-materials"))
    for language, heading, summary, title in [
        ("English", "Kit materials", "Check how much kit material", "Track kit materials and lots"),
        (
            "Español",
            "Materiales de kits",
            "Consulte cuánto material",
            "Seguimiento de materiales de kits y lotes",
        ),
        (
            "Deutsch",
            "Kit-Materialien",
            "Prüfen Sie die Bestände",
            "Kit-Materialien und Chargen verfolgen",
        ),
        (
            "Français",
            "Matériel des kits",
            "Vérifiez le stock",
            "Suivi du matériel des kits et des lots",
        ),
    ]:
        if language != "English":
            choose(page, language)
        expect(page.get_by_role("heading", level=1)).to_have_text(heading)
        for width in (360, 430, 1280):
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        panel = page.locator("#vr-documentation")
        expect(panel.get_by_text(summary, exact=False).first).to_be_visible()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        page.goto(reverse("whats-new"))
        expect(page.locator(".vr-change-list")).to_contain_text(title)
        page.goto(reverse("kit-materials"))
    assert page.console_errors == []
