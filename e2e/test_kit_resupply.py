"""A site requests five kits, the laboratory sends them and the site confirms receipt."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from core.lookups import LOOKUPS
from kits.models import AssembledKit, Shipment

pytestmark = pytest.mark.django_db(transaction=True)


def test_kit_resupply(page, demo, view):
    dialog = page.locator("#vr-form-dialog")
    main = page.locator("main")
    ready = AssembledKit.objects.filter(shipment_item__isnull=True).select_related(
        "batch__definition"
    )

    def open_stock(route, state):
        page.goto(reverse(route) + "?stock=" + state)
        row = main.locator("tbody tr").filter(has_text="S01").filter(has_text="Version 2")
        expect(row).to_contain_text("Shortage")
        row.locator("a.vr-row-link").press("Enter")
        expect(main.get_by_role("heading", level=1)).to_have_text("Site kit stock")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    sign_in(page, "demo_client", demo.password)
    open_stock("portal-kit-resupply", "short")
    page.get_by_role("link", name="Request kits").press("Enter")
    field(dialog, "Quantity").fill("5")
    field(dialog, "Note").fill("Afternoon delivery")
    dialog.get_by_role("button", name="Request kits").press("Enter")
    expect(field(dialog, "Needed by")).to_be_focused()
    field(dialog, "Needed by").fill((timezone.localdate() + timedelta(days=5)).isoformat())
    dialog.get_by_role("button", name="Request kits").press("Enter")
    expect(main).to_contain_text("Afternoon delivery")
    expect(main.get_by_role("button", name="Cancel request")).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_client_services", demo.password)
    open_stock("kit-resupply", "open")
    main.get_by_role("button", name="Accept request").press("Enter")
    main.get_by_role("link", name="Send kits").press("Enter")
    pick(field(dialog, "Kit codes"), label=[LOOKUPS["ready-kits"].label(kit) for kit in ready])
    field(dialog, "Courier reference").fill("BOX-420")
    dialog.get_by_role("button", name="Send kits").press("Enter")
    expect(main).to_contain_text("BOX-420")
    shipment = Shipment.objects.get(reference="BOX-420")
    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    open_stock("portal-kit-resupply", "short")
    main.get_by_role("link", name=f"Shipment {shipment.pk}").press("Enter")
    page.get_by_role("link", name="Confirm receipt").press("Enter")
    for kit in ready:
        pick(field(dialog.get_by_role("group", name=kit.code), "Condition"), value="received")
    dialog.get_by_role("button", name="Confirm receipt").press("Enter")
    expect(main.get_by_text("At site", exact=True)).to_have_count(5)
    page.goto(reverse("portal-kit-resupply"))
    row = main.locator("tbody tr").filter(has_text="S01").filter(has_text="Version 2")
    expect(row).not_to_contain_text("Shortage")
    row.locator("a.vr-row-link").press("Enter")
    expect(main.locator("dl.vr-facts dd").first).to_have_text("7")
    page.get_by_role("link", name="Record discard").press("Enter")
    field(dialog, "Kit code").fill(ready[0].code)
    pick(field(dialog, "Category"), value="damaged")
    field(dialog, "Reason").fill("Cracked case")
    dialog.get_by_role("button", name="Record discard").press("Enter")
    expect(main.locator("dl.vr-facts dd").first).to_have_text("6")
    assert page.console_errors == []


def test_localized_resupply_and_phone_navigation(page, demo):
    from test_language import choose

    page.set_viewport_size({"width": 360, "height": 800})
    labels = [
        (
            "English",
            "Kit resupply",
            "Find sites short of kits",
            "Check site stock and request kits",
        ),
        (
            "Español",
            "Reposición de kits",
            "Localice los centros con falta de kits",
            "Consultar existencias del centro y solicitar kits",
        ),
        (
            "Deutsch",
            "Kit-Nachschub",
            "Finden Sie Zentren mit zu wenigen Kits",
            "Bestand im Zentrum prüfen und Kits anfordern",
        ),
        (
            "Français",
            "Réapprovisionnement en kits",
            "Repérez les centres qui manquent de kits",
            "Vérifier le stock du centre et demander des kits",
        ),
    ]
    for account, route in [
        ("demo_supervisor", "kit-resupply"),
        ("demo_client", "portal-kit-resupply"),
    ]:
        page.context.clear_cookies()
        sign_in(page, account, demo.password)
        for language, title, summary, change in labels:
            page.goto(reverse(route))
            if language != "English":
                choose(page, language)
            expect(page.get_by_role("heading", level=1)).to_have_text(title)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if account == "demo_client":
                page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
                footer = page.locator(".vr-app-foot a").bounding_box()
                bar = page.locator(".vr-portal-nav").bounding_box()
                assert footer["y"] + footer["height"] <= bar["y"], language
            else:
                page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
                expect(page.locator("#vr-documentation")).to_contain_text(summary)
                page.keyboard.press("Escape")
                page.goto(reverse("whats-new"))
                expect(page.locator(".vr-change-list")).to_contain_text(change)
    assert page.console_errors == []
