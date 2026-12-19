"""Follow the synthetic expired container from site query to an attributed decision."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_language import choose

from specimens.models import Specimen
from studies.models import Study

pytestmark = pytest.mark.django_db(transaction=True)


def test_review_kit_and_follow_the_withdrawn_lot(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("discrepancy-list", query={"kind": "kit"}))
    expect(page.locator("tbody tr")).to_have_count(2)
    expect(page.locator("tbody")).to_contain_text("Unrecognized kit barcode")
    page.get_by_role("link", name="C000000000801").press("Enter")
    page.get_by_role("link", name="KT-100", exact=True).press("Enter")
    page.get_by_role("link", name="C000000000701").press("Enter")
    expect(page.locator("main")).to_contain_text("K000000000007")
    page.go_back()
    page.get_by_role("link", name="C000000000801").press("Enter")
    page.get_by_role("link", name="Resolve discrepancy").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Kit decision"), "accepted")
    save = dialog.get_by_role("button", name="Resolve discrepancy")
    save.click()
    expect(field(dialog, "Resolution")).to_be_focused()
    field(dialog, "Resolution").fill("Exception reviewed with site.")
    save.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Kit hold to Accepted")
    assert Specimen.objects.get(barcode="C000000000801").status == "accepted"

    study = Study.objects.get(code="ORBIT-02")
    page.goto(reverse("study-detail", args=[study.pk]))
    page.get_by_role("link", name="Use laboratory kits").press("Enter")
    field(dialog, "Reason").fill("Agreement K1")
    dialog.get_by_role("button", name="Use laboratory kits").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Agreement K1")
    assert study.uses_lab_kits
    assert page.console_errors == []


def test_translated_kit_hold_and_help(page, demo):
    sign_in(page, "demo_client_services", demo.password)
    sample = Specimen.objects.get(barcode="C000000000801")
    for language, hold, title in (
        ("English", "Kit hold", "Trace containers to collection kits"),
        ("Español", "Retenida por el kit", "Rastrear los recipientes hasta los kits de toma"),
        ("Deutsch", "Sperre wegen Kit", "Behälter zu Entnahmekits zurückverfolgen"),
        ("Français", "Blocage lié au kit", "Retrouver les kits de prélèvement des contenants"),
    ):
        page.goto(reverse("specimen-detail", args=[sample.pk]))
        if language != "English":
            choose(page, language)
        expect(page.locator("main")).to_contain_text(hold)
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        expect(page.locator("#vr-documentation")).to_contain_text(hold)
        page.keyboard.press("Escape")
        page.goto(reverse("whats-new"))
        expect(page.locator(".vr-change-list")).to_contain_text(title)
    assert page.console_errors == []
