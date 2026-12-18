"""Client services and site staff use localized client pages in each supported language."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_language import choose

LANGUAGES = {
    "es": {
        "option": "Español",
        "email": "Correo electrónico",
        "directory": "Organizaciones cliente",
        "new": "Nueva organización",
        "name": "Nombre de la organización",
        "create": "Crear organización",
        "add_contact": "Añadir contacto",
        "role": "Función",
        "primary_contact": "Contacto principal",
        "contact_saved": "Se guardó el contacto.",
        "timeline": "Cronología",
        "contact_added": "Contacto de la organización añadido",
        "open_visits": "Abrir visitas del estudio",
        "site_kind": "Centro quirúrgico",
        "portal_guide": "Inicio del portal de clientes",
    },
    "de": {
        "option": "Deutsch",
        "email": "E-Mail",
        "directory": "Kundenorganisationen",
        "new": "Neue Organisation",
        "name": "Name der Organisation",
        "create": "Organisation anlegen",
        "add_contact": "Kontakt hinzufügen",
        "role": "Funktion",
        "primary_contact": "Hauptkontakt",
        "contact_saved": "Der Kontakt wurde gespeichert.",
        "timeline": "Chronik",
        "contact_added": "Kontakt hinzugefügt",
        "open_visits": "Studienvisiten öffnen",
        "site_kind": "Operationszentrum",
        "portal_guide": "Startseite des Kundenportals",
    },
    "fr": {
        "option": "Français",
        "email": "E-mail",
        "directory": "Organismes clients",
        "new": "Nouvel organisme",
        "name": "Nom de l’organisme",
        "create": "Créer l’organisme",
        "add_contact": "Ajouter un contact",
        "role": "Fonction",
        "primary_contact": "Contact principal",
        "contact_saved": "Le contact a été enregistré.",
        "timeline": "Chronologie",
        "contact_added": "Contact de l’organisme ajouté",
        "open_visits": "Ouvrir les visites d’étude",
        "site_kind": "Centre de chirurgie",
        "portal_guide": "Accueil du portail client",
    },
}


def check_help(page, title, label):
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    expect(panel.get_by_role("heading", level=2)).to_have_text(title)
    expect(panel.get_by_text(label, exact=True).first).to_be_visible()
    panel.locator("[data-vr-documentation-close]").click()
    expect(panel).to_be_hidden()


@pytest.mark.parametrize("code", LANGUAGES)
def test_client_directory_and_scoped_portal(page: Page, demo, view, code):
    from clients.models import ClientContact

    ui = LANGUAGES[code]
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("clients:client-list"))
    choose(page, ui["option"])
    expect(page.locator("html")).to_have_attribute("lang", code)
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["directory"])
    directory = page.get_by_role("table", name=ui["directory"], exact=True)
    expect(directory).to_be_visible()
    expect(directory.locator('th[data-vr-col="email"]')).to_have_attribute(
        "data-vr-col-label", ui["email"]
    )
    check_help(page, ui["directory"], ui["new"])
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    page.get_by_role("link", name=ui["new"], exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    name = field(dialog, ui["name"])
    expect(name).to_be_focused()
    create = dialog.get_by_role("button", name=ui["create"], exact=True)
    create.click()
    expect(name).to_have_attribute("aria-invalid", "true")
    organization = "E2E Synthetic Client Directory"
    name.fill(organization)
    create.click()
    expect(page.get_by_role("heading", level=1)).to_have_text(organization)
    expect(dialog).to_be_hidden()

    page.get_by_role("link", name=ui["add_contact"], exact=True).click()
    contact = "E2E Synthetic Client Contact"
    email = "localized-contact@example.invalid"
    dialog.locator("#id_name").fill(contact)
    expect(dialog.locator("#id_email")).to_have_accessible_name(ui["email"])
    dialog.locator("#id_email").fill(email)
    pick(field(dialog, ui["role"]), label=ui["primary_contact"])
    dialog.get_by_role("button", name=ui["add_contact"], exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(ui["contact_saved"], exact=True)).to_be_visible()
    expect(page.get_by_text(ui["primary_contact"], exact=True)).to_be_visible()
    assert ClientContact.objects.get(email=email).role == "Primary contact"
    page.get_by_role("link", name=ui["timeline"], exact=True).click()
    expect(page.get_by_text(ui["contact_added"], exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    # This account can see the hospital's surgery center but has no grant for its main campus.
    page.context.clear_cookies()
    sign_in(page, "demo_client_site", demo.password)
    expect(page).to_have_url(reverse("portal:home"))
    choose(page, ui["option"])
    expect(page.locator("html")).to_have_attribute("lang", code)
    expect(page.get_by_role("heading", level=1)).to_have_text("Example Community Hospital")
    expect(page.get_by_text("Outpatient surgery center", exact=False)).to_be_visible()
    expect(page.get_by_text(ui["site_kind"], exact=True)).to_be_visible()
    expect(page.get_by_text("Main campus", exact=False)).to_have_count(0)
    expect(page.get_by_text(organization, exact=True)).to_have_count(0)
    check_help(page, ui["portal_guide"], ui["open_visits"])
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert page.console_errors == []
    assert page.goto(reverse("clients:client-list")).status == 403
