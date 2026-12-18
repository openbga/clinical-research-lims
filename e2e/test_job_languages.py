"""Open the localized scheduled jobs and its help by keyboard at phone widths."""

import pytest
from playwright.sync_api import Page, expect
from test_language import choose

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(("width", "theme"), [(360, "light"), (430, "dark"), (1280, "light")])
def test_french_scheduled_jobs_help(page: Page, sign_in_as, width, theme):
    page.set_viewport_size({"width": width, "height": 800})
    page.emulate_media(color_scheme=theme)
    sign_in_as("admin")
    choose(page, "Français")
    expect(page.locator("html")).to_have_attribute("lang", "fr")
    if width < 576:
        page.locator('.vr-thumbbar [aria-controls="vr-nav"]').press("Enter")
        page.locator("#vr-nav.show").wait_for()
    page.locator("#vr-nav").get_by_role("link", name="Tâches planifiées", exact=True).press("Enter")

    expect(page.get_by_role("heading", level=1)).to_have_text("Tâches planifiées")
    main = page.get_by_role("main")
    expect(main.get_by_role("table", name="Tâches", exact=True)).to_contain_text(
        "Envoyer les avis par e-mail"
    )
    expect(main).to_contain_text("Aucun avis à examiner")
    expect(main.locator("code")).to_have_text("python manage.py run_scheduled_jobs")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    help_button = page.get_by_role("button", name="Aide", exact=True)
    help_button.press("Enter")
    help_panel = page.locator("#vr-documentation")
    expect(help_panel.get_by_role("heading", name="Tâches planifiées", exact=True)).to_be_visible()
    expect(help_panel.get_by_text("Dernière exécution", exact=True).first).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    expect(help_button).to_be_focused()
    assert page.console_errors == []
