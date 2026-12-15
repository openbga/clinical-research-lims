"""Switch by keyboard and touch, preserving input without writing an extra browser draft."""

import re

from conftest import View
from helpers import field, sign_in
from playwright.sync_api import Page, expect


def choose(page, name):
    menu = page.locator("[data-vr-language]")
    toggle = menu.locator("[data-bs-toggle]")
    toggle.click()
    option = menu.get_by_role("button", name=name)
    expect(option).to_be_visible()
    if page.viewport_size["width"] < 576:
        for control in (toggle, option):
            box = control.bounding_box()
            assert box["height"] >= 44 and box["width"] >= 44
    option.click()


def check_shell(page, code, *, pending=None):
    expect(page.locator("html")).to_have_attribute("lang", code)
    menu = page.locator("[data-vr-language]")
    expect(menu.locator("[data-bs-toggle]")).to_have_text((pending or code).upper())
    expect(menu.locator("[aria-current=true]")).to_have_attribute("value", pending or code)
    expect(menu.locator("[aria-current=true]")).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_language_across_sign_in_staff_and_site(page: Page, demo, view: View):
    page.goto("/accounts/login/?next=%2Fclients%2F")
    check_shell(page, "en")
    menu = page.locator("[data-vr-language]")
    menu.locator("[data-bs-toggle]").press("ArrowDown")
    expect(menu.get_by_role("button", name="Español")).to_be_focused()
    with page.expect_response("**/language/") as result:
        page.keyboard.press("Enter")
    assert b"clients" not in result.value.request.post_data_buffer
    assert "accounts" not in result.value.request.headers.get("referer", "")
    check_shell(page, "es")
    assert page.url.endswith("/accounts/login/?next=%2Fclients%2F")
    theme = page.get_by_role("button", name="Tema", exact=True)
    expect(theme).to_have_attribute("title", "Tema: Sistema")
    theme.click()
    page.get_by_role("button", name="Oscuro", exact=True).click()
    expect(theme).to_have_text("Tema: Oscuro")
    expect(theme).to_have_attribute("title", "Tema: Oscuro")
    theme.click()
    page.get_by_role("button", name="Sistema", exact=True).click()
    expect(theme).to_have_text("Tema: Sistema")
    page.locator(".vr-entrance-theme [data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    expect(panel.get_by_text("Tareas frecuentes", exact=True).first).to_be_visible()
    panel.get_by_role("button", name="Cerrar ayuda").click()
    choose(page, "English")
    check_shell(page, "en")

    sign_in(page, "demo_admin", demo.password, visit=False)
    expect(page.locator("#vr-nav")).to_be_attached()
    expect(page.locator(".vr-grid-toolbar select.tomselected").first).to_be_attached()
    page.get_by_role("link", name="New organization").first.click()
    expect(field(page.locator("#vr-form-dialog"), "Organization name")).to_be_focused()
    assert menu.evaluate("form => Boolean(form.closest('[inert]'))")
    page.keyboard.press("Escape")
    expect(page.locator("#vr-form-dialog")).to_be_hidden()
    choose(page, "Deutsch")
    check_shell(page, "de")
    assert page.url.endswith("/clients/")
    page.goto("/clients/?active=yes&contacts=none")
    choose(page, "Español")
    check_shell(page, "es")
    assert page.url.endswith("/clients/?active=yes&contacts=none")
    choose(page, "Deutsch")
    check_shell(page, "de")
    page.goto("/")
    check_shell(page, "de")
    if not view.phone:
        for width in (576, 768, 820, 992):
            page.set_viewport_size({**view.viewport, "width": width})
            brand = page.locator(".vr-brand").bounding_box()
            lookup = page.locator(".vr-lookup").bounding_box()
            assert brand["x"] + brand["width"] <= lookup["x"], width
        page.set_viewport_size(view.viewport)
    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    expect(page.locator(".vr-portal-nav")).to_be_attached()
    choose(page, "Français")
    check_shell(page, "fr")
    assert page.url.endswith("/portal/")
    assert not page.console_errors


def test_language_change_keeps_unsubmitted_input_on_the_page(page: Page, demo):
    page.goto("/accounts/login/")
    login = page.locator('input[name="login"]')
    login.fill("synthetic-unsent")
    with page.expect_response("**/language/") as result:
        choose(page, "Español")
    assert result.value.status == 204
    assert b"synthetic-unsent" not in result.value.request.post_data_buffer
    expect(page.locator("#vr-language-notice")).to_contain_text("Your next page")
    expect(login).to_have_value("synthetic-unsent")
    check_shell(page, "en", pending="es")
    choose(page, "English")
    expect(page.locator("#vr-language-notice")).to_contain_text("kept the current language")
    check_shell(page, "en")
    expect(login).to_have_value("synthetic-unsent")
    page.goto("/accounts/login/")
    check_shell(page, "en")


def test_without_scripts_a_new_tab_keeps_the_original_form(browser, live_server, demo):
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        original = context.new_page()
        original.goto("/accounts/login/")
        login = original.locator('input[name="login"]')
        login.fill("synthetic-unsent")
        with context.expect_page() as opened:
            original.get_by_role("button", name="Deutsch").click()
        expect(opened.value.locator("html")).to_have_attribute("lang", "de")
        expect(login).to_have_value("synthetic-unsent")
    finally:
        context.close()


def test_prefilled_local_time_switches_immediately_until_edited(page: Page, sign_in_as):
    # Keep the full-page form and the date widget, without the modal that hides the top bar.
    page.route(
        "**/js/form-dialog.js",
        lambda route: route.fulfill(content_type="application/javascript", body=""),
    )
    sign_in_as("admin")
    page.goto("/lab/announcements/new/")
    start = page.locator("#id_starts_at.vr-date-text")
    expect(start).to_have_value(re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"))
    choose(page, "Deutsch")
    check_shell(page, "de")
    start.fill("2099-04-03 11:12")
    choose(page, "Français")
    expect(page.locator("#vr-language-notice")).to_be_visible()
    expect(start).to_have_value("2099-04-03 11:12")
    check_shell(page, "de", pending="fr")
    page.goto("/lab/announcements/")
    check_shell(page, "fr")
