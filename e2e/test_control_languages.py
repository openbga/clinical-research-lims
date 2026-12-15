"""Translated shared controls keep their keyboard and submission contracts."""

import re
from datetime import timedelta

from conftest import View
from django.db.models.functions import Now
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import Page, expect


def language(page, code):
    menu = page.locator("[data-vr-language]")
    menu.locator("[data-bs-toggle]").click()
    menu.locator(f'[value="{code}"]').click()
    expect(page.locator("html")).to_have_attribute("lang", code)


def fits(page, region):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert region.evaluate("el => el.scrollWidth <= el.clientWidth + 1")


def test_translated_controls_and_dialogs(page: Page, sign_in_as, view: View):
    sign_in_as("admin")
    page.goto(reverse("clients:client-list"))
    language(page, "de")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    if view.phone:
        page.set_viewport_size({**view.viewport, "width": 360})
        expect(page.locator("[data-vr-sort-state]")).to_contain_text("Sortiert nach")
        expect(page.locator(".vr-sort-fallback")).to_be_hidden()
        filters = page.get_by_role("button", name="Filtern und sortieren")
        filters.click()
        sheet = page.get_by_role("dialog", name="Filtern und sortieren")
        expect(sheet.locator("[aria-current=true]")).to_contain_text("aufsteigend sortiert")
        fits(page, sheet)
    else:
        page.set_viewport_size({**view.viewport, "width": 1280})
        expect(page.get_by_role("searchbox", name="Suchen", exact=True)).to_be_visible()
        lookup = page.get_by_role("searchbox", name="Eine Kundenorganisation suchen", exact=True)
        lookup.fill("Synthetic")
        page.get_by_role("button", name="Text löschen").click()
        expect(lookup).to_be_focused()
        expect(lookup).to_have_value("")
    columns = page.get_by_role("button", name="Spalten", exact=True)
    columns.press("Enter")
    settings = page.get_by_role("dialog", name="Spalten", exact=True)
    expect(settings.get_by_text("Immer sichtbar")).to_be_visible()
    move = settings.get_by_role("button", name=re.compile("nach unten verschieben")).first
    move.press("Enter")
    expect(settings.locator("[data-vr-columns-status]")).to_contain_text("Position 2")
    settings.get_by_role("button", name="Spalten zurücksetzen").click()
    expect(settings.locator("[data-vr-columns-status]")).to_contain_text("wiederhergestellt")
    fits(page, settings.locator(".modal-body"))
    page.keyboard.press("Escape")
    expect(filters if view.phone else columns).to_be_focused()

    language(page, "es")
    new = page.locator(f'.vr-page-actions a[href="{reverse("clients:client-create")}"]')
    new.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    name = dialog.locator("input[name=name]")
    expect(name).to_be_focused()
    if not view.phone:
        dialog.get_by_role("button", name="Maximizar").click()
        dialog.get_by_role("button", name="Restaurar tamaño").click()
    parent = dialog.locator("select[name=parent] + .ts-wrapper")
    parent.locator(".ts-control").click()
    lookup = parent.get_by_placeholder("Escriba para filtrar")
    expect(lookup).to_be_focused()
    with page.expect_response("**/lookups/clients/?q=EXDERM&*") as response:
        lookup.fill("EXDERM")
    assert response.value.ok
    expect(parent.get_by_role("option", name=re.compile("Example Dermatology"))).to_be_visible()
    lookup.press("Escape")
    kind = dialog.locator("select[name=organization_type] + .ts-wrapper")
    kind.locator(".ts-control").click()
    search = kind.get_by_placeholder("Escriba para filtrar")
    expect(search).to_be_focused()
    query = "Demo <em>%(query)s</em>"
    search.fill(query)
    result = kind.locator(".no-results:visible")
    expect(result).to_have_text(f"No hay coincidencias para «{query}».")
    expect(result.locator("em")).to_have_count(0)
    search.press("Escape")
    name.fill(query)
    email = dialog.locator("input[name=email]")
    email.fill("invalid")
    dialog.locator(".vr-form-actions button[type=submit].btn-primary").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Revise el campo resaltado")
    expect(email).to_be_focused()
    expect(name).to_have_value(query)
    fits(page, dialog.locator(".modal-body"))
    email.fill("example@example.invalid")
    cancel = dialog.get_by_role("link", name="Cancelar", exact=True)
    cancel.press("Enter")
    discard = page.get_by_role("dialog", name="¿Descartar los cambios sin guardar?")
    keep = discard.get_by_role("button", name="Seguir editando")
    expect(keep).to_be_focused()
    keep.press("Enter")
    expect(email).to_have_value("example@example.invalid")
    cancel.click()
    discard.get_by_role("button", name="Descartar cambios").click()
    expect(dialog).to_be_hidden()
    expect(new).to_be_focused()

    language(page, "fr")
    page.goto(reverse("announcement-create"))
    starts = dialog.locator("#id_starts_at.vr-date-text")
    expect(starts).to_have_attribute("placeholder", "YYYY-MM-DD HH:MM")
    starts.fill("2026-13-32 09:30")
    starts.press("Tab")
    expect(dialog.locator(".vr-date-error:visible")).to_contain_text("Saisissez une date")
    starts.fill("2026-11-20 09:30")
    starts.press("Alt+ArrowDown")
    calendar = dialog.get_by_role("dialog", name="Choisir une date et une heure")
    expect(calendar.get_by_role("button", name="Mois précédent")).to_be_visible()
    expect(calendar.get_by_role("button", name="20 novembre 2026")).to_be_focused()
    expect(calendar.locator("[data-vc-week-day]").first).to_have_attribute(
        "aria-label", re.compile("dimanche", re.I)
    )
    fits(page, calendar)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    time = calendar.get_by_label("Heure", exact=True)
    expect(time).to_be_focused()
    time.fill("17:45")
    time.press("Enter")
    expect(starts).to_have_value("2026-11-21 17:45")
    expect(dialog.locator("input[name=starts_at]")).to_have_value("2026-11-21T17:45")
    starts.press("Alt+ArrowDown")
    page.keyboard.press("Escape")
    expect(starts).to_be_focused()
    assert not page.console_errors


def test_translated_session_warning_keeps_dialog_input(page: Page, sign_in_as):
    from accounts.models import AccountSession

    page.clock.install()
    sign_in_as("client_services")
    language(page, "de")
    page.goto(reverse("clients:client-create"))
    dialog = page.locator("#vr-form-dialog")
    name = dialog.locator("input[name=name]")
    name.fill("Example und Demo")
    elapsed = timedelta(minutes=28, seconds=30)
    assert (
        AccountSession.objects.filter(
            user__username="demo_client_services", ended_at__isnull=True
        ).update(last_active_at=Now() - elapsed)
        == 1
    )
    page.clock.fast_forward(int(elapsed.total_seconds() * 1000))
    warning = page.get_by_role("alertdialog", name="Sind Sie noch da?")
    expect(warning).to_have_accessible_description(re.compile(r"Inaktivität.*24 Stunden"))
    stay = warning.get_by_role("button", name="Angemeldet bleiben")
    expect(stay).to_be_focused()
    stay.press("Enter")
    expect(warning).to_be_hidden()
    expect(name).to_have_value("Example und Demo")
    assert not page.console_errors


def test_phone_sort_and_validation_without_scripts(browser, live_server, demo):
    context = browser.new_context(
        base_url=live_server.url, java_script_enabled=False, viewport={"width": 360, "height": 844}
    )
    try:
        page = context.new_page()
        sign_in(page, "demo_client_services", demo.password)
        for code, sort, error in [
            ("en", "Sort by", "Error:"),
            ("es", "Ordenar por", "Error:"),
            ("de", "Sortieren nach", "Fehler:"),
            ("fr", "Trier par", "Erreur :"),
        ]:
            page.set_extra_http_headers({"Accept-Language": code})
            page.goto(reverse("clients:client-list", query={"sort": "name"}))
            expect(page.locator("html")).to_have_attribute("lang", code)
            heading = page.locator(".vr-sort-fallback")
            expect(heading).to_have_role("heading")
            expect(heading).to_be_visible()
            assert heading.text_content() == sort
            row = page.locator("thead:has(.vr-sort) tr")
            assert row.evaluate("el => getComputedStyle(el, '::before').content") == "none"
            first = row.get_by_role("link").first
            expect(first).to_be_visible()
            first.press("Enter")
            expect(page).to_have_url(re.compile(r"[?&]sort=-name\b"))
            page.goto(reverse("clients:client-create"))
            page.locator(".vr-form-actions .btn-primary").click()
            problem = page.locator("#id_name_error li")
            expect(problem).to_be_visible()
            assert problem.inner_text().startswith(error + " ")
            assert problem.evaluate("el => getComputedStyle(el, '::before').content") == "none"
            expect(page.locator("#id_name")).to_have_accessible_description(problem.inner_text())
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        context.close()
