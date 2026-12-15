"""Localized core navigation, demo picker and shared free entry with keyboard and pointer."""

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, native_select
from playwright.sync_api import Page, expect
from test_language import choose

LANGUAGES = [
    pytest.param(
        "Español",
        "Panel de control",
        "Configuración de seguridad",
        "Cuenta de demostración",
        "Supervisor del laboratorio",
        "Función",
        "Otro…",
        "Describa el valor tras elegir «Otro».",
        "Añadir contacto",
        "Límites de sesión",
        id="es",
    ),
    pytest.param(
        "Deutsch",
        "Übersicht",
        "Sicherheitseinstellungen",
        "Demokonto",
        "Laboraufsicht",
        "Funktion",
        "Andere…",
        "Beschreiben Sie den Wert, nachdem Sie „Andere“ ausgewählt haben.",
        "Kontakt hinzufügen",
        "Sitzungsgrenzen",
        id="de",
    ),
    pytest.param(
        "Français",
        "Tableau de bord",
        "Paramètres de sécurité",
        "Compte de démonstration",
        "Responsable de la supervision du laboratoire",
        "Fonction",
        "Autre…",
        "Décrivez la valeur après avoir choisi « Autre ».",
        "Ajouter un contact",
        "Limites de session",
        id="fr",
    ),
]


@pytest.mark.parametrize(
    "language, dashboard, security, picker, supervisor, role, other, error, add_contact, limits",
    LANGUAGES,
)
def test_core_pages_and_free_entry(
    page: Page,
    demo,
    view,
    language,
    dashboard,
    security,
    picker,
    supervisor,
    role,
    other,
    error,
    add_contact,
    limits,
):
    from clients.models import Client, ClientContact
    from core.management.commands.seed_demo import ACCOUNTS_ANNOUNCEMENT
    from core.models import Announcement

    Announcement.objects.create(
        title=ACCOUNTS_ANNOUNCEMENT,
        body=f"Public demonstration with synthetic data.\n**demo_supervisor**: Example\n"
        f"Password for each: {demo.password}",
        show_on_sign_in=True,
        starts_at=timezone.now(),
    )
    org = Client.objects.create(name="Example Core Language Clinic")
    page.goto(reverse("account_login"))
    choose(page, language)
    demo_picker = field(page, picker)
    demo_picker.press("ArrowDown")
    expect(page.get_by_role("option", name=supervisor, exact=True)).to_be_visible()
    page.keyboard.press(supervisor[0].lower())
    page.keyboard.press("Enter")

    username = page.locator('input[name="login"]')
    password = page.locator('input[name="password"]')
    expect(username).to_have_value("demo_supervisor")
    assert password.input_value() == demo.password
    username.fill("demo_admin")
    password.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(dashboard)
    nav = page.locator("#vr-nav")
    if view.phone:
        page.locator('.vr-thumbbar [aria-controls="vr-nav"]').press("Enter")
        page.locator("#vr-nav.show").wait_for()
    expect(nav.get_by_role("link", name=dashboard, exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    nav.get_by_role("link", name=security, exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(security)
    expect(page.get_by_role("heading", name=limits, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.goto(reverse("clients:client-detail", args=[org.pk]))
    page.get_by_role("link", name=add_contact, exact=True).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    dialog.locator("#id_name").fill("Example Language Contact")
    dialog.locator("#id_email").fill("core-language@example.invalid")
    control = field(dialog, role)
    control.press("Enter")
    expect(dialog.get_by_role("option", name=other, exact=True)).to_be_visible()
    for character in other.removesuffix("…"):
        page.keyboard.press(character.lower())
    page.keyboard.press("Enter")
    expect(native_select(control)).to_have_value("__other__")
    custom = dialog.locator("#id_role_other")
    expect(custom).to_be_visible()
    submit = dialog.get_by_role("button", name=add_contact, exact=True)
    submit.press("Enter")
    expect(dialog.get_by_text(error, exact=True)).to_be_visible()
    custom.fill("Example Laboratory Liaison")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Example Laboratory Liaison", exact=True)).to_be_visible()
    assert ClientContact.objects.get(client=org).role == "Example Laboratory Liaison"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
