"""Assemble from shared stock and check the printed identifiers as a second account."""

import pytest
from django.urls import reverse
from helpers import field, sign_in, sign_out
from playwright.sync_api import expect

from kits.models import KitBatch, Lot

pytestmark = pytest.mark.django_db(transaction=True)


def test_assemble_and_check(page, demo, view):
    seeded = KitBatch.objects.distinct().get(kits__shipment_item__isnull=True)
    assert seeded.review.accepted and seeded.review.reviewer != seeded.assembler
    assert seeded.kits.count() == 5
    assert Lot.objects.get(number="KT-101").quantity == 110
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("kit-materials"))
    page.get_by_role("link", name="Kit batches").press("Enter")
    page.get_by_role("link", name="Assemble kits").first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Number of kits").fill("99")
    dialog.get_by_role("button", name="Assemble kits").press("Enter")
    expect(dialog).to_contain_text("too little stock")
    expect(field(dialog, "Number of kits")).to_have_value("99")
    field(dialog, "Number of kits").fill("5")
    dialog.get_by_role("button", name="Assemble kits").press("Enter")
    expect(page.get_by_text("Another account must", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Check batch")).to_have_count(0)
    assert Lot.objects.get(number="KT-101").quantity == 100
    url = page.url
    page.get_by_role("button", name="Issue labels").press("Enter")
    labels = page.locator(".vr-kit-label")
    expect(labels).to_have_count(15)
    assert page.locator(".vr-kit-label img").evaluate_all(
        "images => images.every(i => i.complete && i.naturalWidth === 572)"
    )
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.emulate_media(media="print")
    expect(labels.first).to_be_visible()
    expect(page.get_by_role("button", name="Print")).to_be_hidden()
    page.emulate_media(media="screen")
    page.set_viewport_size(view.viewport)
    page.evaluate("window.dispatchEvent(new Event('afterprint'))")
    expect(page).to_have_url(url)
    page.get_by_role("button", name="Reprint labels").click()
    field(dialog, "Reason").fill("Paper jam")
    dialog.get_by_role("button", name="Reprint labels").click()
    expect(labels).to_have_count(15)
    sign_out(page, who=r"^(Demo |Account$)")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(url)
    expect(page.locator(".vr-timeline")).to_contain_text("Paper jam")
    page.get_by_role("button", name="Check batch").press("Enter")
    expect(page.get_by_text("Checked · in stock", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []


def test_batch_help_and_release_notes(page, demo):
    from test_language import choose

    sign_in(page, "demo_supervisor", demo.password)
    for language, heading, summary, title in [
        ("English", "Kit batches", "Find the kit for a visit", "Assemble and check kit batches"),
        (
            "Español",
            "Lotes de kits",
            "Localice el kit de una visita",
            "Preparar y verificar lotes de kits",
        ),
        (
            "Deutsch",
            "Kit-Chargen",
            "Finden Sie das Kit für eine Visite",
            "Kit-Chargen zusammenstellen und prüfen",
        ),
        (
            "Français",
            "Lots de kits",
            "Retrouvez le kit d’une visite",
            "Assembler et vérifier les lots de kits",
        ),
    ]:
        page.goto(reverse("kit-batches"))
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
    assert page.console_errors == []
