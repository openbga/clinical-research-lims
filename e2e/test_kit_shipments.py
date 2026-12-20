"""Send three demo kits, confirm two intact, then close the damaged kit problem."""

import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from core.lookups import LOOKUPS
from kits.models import KitBatch, Shipment
from studies.models import StudySite

pytestmark = pytest.mark.django_db(transaction=True)


def test_shipment(page, demo, view):
    batch = KitBatch.objects.distinct().get(kits__shipment_item__isnull=True)
    link = StudySite.objects.get(study__code="AURORA-01", code="S01")
    kits = list(batch.kits.all()[:3])
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("kit-shipments"))
    page.get_by_role("link", name="Send kits").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Study site"), label=LOOKUPS["kit-destinations"].label(link))
    dialog.get_by_role("button", name="Continue").press("Enter")
    expect(dialog).to_contain_text(link.site.address_line1)
    pick(field(dialog, "Kit codes"), label=[LOOKUPS["ready-kits"].label(kit) for kit in kits])
    dialog.get_by_role("button", name="Send kits").press("Enter")
    expect(field(dialog, "Courier reference")).to_be_focused()
    for kit in kits:
        expect(dialog).to_contain_text(kit.code)
    field(dialog, "Courier reference").fill("BOX-417")
    dialog.get_by_role("button", name="Send kits").press("Enter")
    expect(page.locator("main")).to_contain_text("BOX-417")
    shipment = Shipment.objects.get(reference="BOX-417")
    expect(page).to_have_url(reverse("kit-shipment", args=[shipment.pk]))
    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.get_by_role("link", name="Incoming kits").press("Enter")
    page.get_by_role("link", name=str(shipment.pk), exact=True).press("Enter")
    page.get_by_role("link", name="Confirm receipt").press("Enter")
    for kit, state in zip(kits, ["received", "received", "damaged"], strict=True):
        group = dialog.get_by_role("group", name=kit.code)
        pick(field(group, "Condition"), value=state)
    dialog.get_by_role("button", name="Confirm receipt").press("Enter")
    expect(dialog).to_contain_text("Explain what was missing or damaged.")
    field(dialog.get_by_role("group", name=kits[-1].code), "Note").fill("Cracked lid")
    dialog.get_by_role("button", name="Confirm receipt").press("Enter")
    expect(page.get_by_text("At site", exact=True)).to_have_count(2)
    expect(page.get_by_text("Damaged", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Confirm receipt")).to_have_count(0)

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("kit-shipments") + "?status=open")
    expect(page.locator("table")).to_contain_text("Confirmed with problems")
    page.locator("a.vr-row-link").first.press("Enter")
    expect(page.get_by_text("Cracked lid")).to_be_visible()
    page.get_by_role("link", name=re.compile("^Resolve problem")).press("Enter")
    field(dialog, "Resolution").fill("Replacement sent in BOX-418")
    dialog.get_by_role("button", name="Resolve problem").press("Enter")
    expect(page.get_by_text("Replacement sent", exact=False)).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("^Resolve problem"))).to_have_count(0)
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []


def test_localized_shipment_help_and_release_notes(page, demo):
    from test_language import choose

    sign_in(page, "demo_supervisor", demo.password)
    for language, heading, summary, title in [
        ("English", "Kit shipments", "Send checked kits to a site", "Send kits to study sites"),
        (
            "Español",
            "Envíos de kits",
            "Envíe kits verificados a un centro",
            "Enviar kits a los centros del estudio",
        ),
        (
            "Deutsch",
            "Kit-Sendungen",
            "Versenden Sie geprüfte Kits",
            "Kits an Studienzentren versenden",
        ),
        (
            "Français",
            "Envois de kits",
            "Envoyez des kits vérifiés à un centre",
            "Envoyer des kits aux centres de l’étude",
        ),
    ]:
        page.goto(reverse("kit-shipments"))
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
