"""Exercise a new version on a published plan and verify the two seeded approvals."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from studies.models import Study, Visit

pytestmark = pytest.mark.django_db(transaction=True)


def test_visit_kits(page, demo, view):
    sign_in(page, "demo_study_manager", demo.password)
    study = Study.objects.get(code="AURORA-01")
    page.goto(reverse("study-detail", args=[study.pk]))
    page.get_by_role("link", name="Kits", exact=True).press("Enter")
    expect(page.locator("#contents")).to_contain_text("AUR-BASE · Version 2")
    expect(page.get_by_text("AUR-BASE · Version 1").first).to_be_visible()
    page.get_by_role("link", name="New kit 1.0 · Follow-up").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_contain_text("refrigerated or frozen")
    field(dialog, "Kit code").fill("FOLLOW")
    field(dialog, "Sponsor agreement reference").fill("EX-21")
    for section in dialog.locator("fieldset").filter(has_text="Matrix").all():
        pick(field(section, "Material"), label="KM-01 · Collection tube · tube")
        field(section, "Quantity").fill("1")
    dialog.get_by_role("button", name="Save draft").press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    field(dialog, "Reason").fill("Agreed contents")
    dialog.get_by_role("button", name="Save draft").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#contents")).to_contain_text("FOLLOW · Version 1 · Draft")
    page.get_by_role("link", name="Add component").press("Enter")
    pick(field(dialog, "Material"), label="KM-03 · Transport box · box")
    field(dialog, "Quantity").fill("1")
    field(dialog, "Reason").fill("Add box")
    dialog.get_by_role("button", name="Add component").press("Enter")
    expect(dialog).to_be_hidden()
    for action, reason in [("Approve kit", "Checked contents"), ("Retire kit", "Replace kit")]:
        page.get_by_role("link", name=action).press("Enter")
        expect(dialog).to_contain_text("Transport box")
        field(dialog, "Reason").fill(reason)
        dialog.get_by_role("button", name=action).press("Enter")
        expect(dialog).to_be_hidden()
        expect(page.locator(".vr-timeline")).to_contain_text(reason)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("#contents")).to_contain_text("Retired")
    assert page.console_errors == []


def test_portal_kit(page, demo, view):
    sign_in(page, "demo_client", demo.password)
    visit = Visit.objects.get(participant__code="A-001", plan__day=1)
    page.goto(reverse("portal-visit", args=[visit.pk]))
    expect(page.get_by_text("AUR-BASE · Version 1")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []


def test_kit_help_and_release_notes(page, demo):
    from test_language import choose

    sign_in(page, "demo_study_manager", demo.password)
    study = Study.objects.get(code="AURORA-01")
    url = reverse("study-kits", args=[study.pk])
    page.goto(url)
    for language, title, summary, new in [
        ("English", "Define kits for published visits", "Find the kit a site sees", "New kit"),
        ("Español", "Definir kits para visitas publicadas", "Consulte el kit que ve", "Nuevo kit"),
        (
            "Deutsch",
            "Kits für veröffentlichte Visiten festlegen",
            "Sehen Sie nach, welches Kit",
            "Neues Kit",
        ),
        (
            "Français",
            "Définir les kits des visites publiées",
            "Retrouvez le kit que le centre",
            "Nouveau kit",
        ),
    ]:
        if language != "English":
            choose(page, language)
        expect(page.get_by_role("link", name=new).first).to_be_visible()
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
        page.goto(url)
    assert page.console_errors == []
