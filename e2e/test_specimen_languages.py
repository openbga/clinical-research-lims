"""Exercise localized specimen receiving and site dispatch in headless Chromium."""

import re
import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_language import choose

from clients.models import ClientSite
from clients.services import set_portal_access
from specimens import services
from specimens.models import Discrepancy, Specimen
from studies.tests.closeout_helpers import lock
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db(transaction=True)

# Each locale runs at desktop and 360 px in both themes through the existing view fixture.
LANGUAGES = {
    "en": {
        "name": "English",
        "visits": "Study visits",
        "dispatch": "Record dispatch",
        "reference": "Manifest reference",
        "collection": "Collection time",
        "barcode": "Matrix A · MX1 barcode",
        "omissions": "Confirm the blank barcodes",
        "manifest": "Dispatch manifest",
        "answer": "Answer query",
        "reply": "Site reply",
        "reconcile": "Reconcile visit",
        "receipt": "Record receipt",
        "scan": "Scan or enter barcode",
        "receipt_location": "Receipt location",
        "suitability": "Suitability decision",
        "mismatch": "This barcode does not match",
        "timing_hold": "Timing hold",
        "resolve": "Resolve discrepancy",
        "timing": "Timing decision",
        "resolution": "Resolution",
        "reject": "Choose whether to accept or reject this specimen.",
        "rejected": "Rejected",
        "locked": "Study locked",
    },
    "es": {
        "name": "Español",
        "visits": "Visitas del estudio",
        "dispatch": "Registrar envío",
        "reference": "Referencia del manifiesto",
        "collection": "Hora de toma de muestra",
        "barcode": "Código de barras de Matrix A · MX1",
        "omissions": "Confirme los códigos de barras en blanco",
        "manifest": "Manifiesto de envío",
        "answer": "Responder consulta",
        "reply": "Respuesta del centro",
        "reconcile": "Conciliar visita",
        "receipt": "Registrar recepción",
        "scan": "Escanear o introducir código de barras",
        "receipt_location": "Lugar de recepción",
        "suitability": "Decisión sobre la idoneidad",
        "mismatch": "Este código de barras no coincide",
        "timing_hold": "Retenida por el momento de la toma",
        "resolve": "Resolver discrepancia",
        "timing": "Decisión sobre el momento de la toma",
        "resolution": "Resolución",
        "reject": "Indique si acepta o rechaza esta muestra.",
        "rejected": "Rechazada",
        "locked": "Estudio bloqueado",
    },
    "de": {
        "name": "Deutsch",
        "visits": "Studienvisiten",
        "dispatch": "Versand erfassen",
        "reference": "Versandmanifest-Referenz",
        "collection": "Entnahmezeit",
        "barcode": "Barcode für Matrix A · MX1",
        "omissions": "Bestätigen oder ergänzen Sie die leeren Barcodefelder",
        "manifest": "Versandmanifest",
        "answer": "Rückfrage beantworten",
        "reply": "Antwort des Prüfzentrums",
        "reconcile": "Visite abgleichen",
        "receipt": "Eingang erfassen",
        "scan": "Barcode scannen oder eingeben",
        "receipt_location": "Eingangsort",
        "suitability": "Eignungsentscheidung",
        "mismatch": "Dieser Barcode stimmt nicht",
        "timing_hold": "Sperre wegen Entnahmezeitpunkt",
        "resolve": "Abweichung lösen",
        "timing": "Entscheidung zum Entnahmezeitpunkt",
        "resolution": "Lösung",
        "reject": "Wählen Sie aus, ob die Probe angenommen oder abgelehnt werden soll.",
        "rejected": "Abgelehnt",
        "locked": "Studie gesperrt",
    },
    "fr": {
        "name": "Français",
        "visits": "Visites d’étude",
        "dispatch": "Enregistrer l’expédition",
        "reference": "Référence du manifeste",
        "collection": "Heure de prélèvement",
        "barcode": "Code-barres de Matrix A · MX1",
        "omissions": "Confirmez ou renseignez les codes-barres laissés vides",
        "manifest": "Manifeste d’expédition",
        "answer": "Répondre à la demande",
        "reply": "Réponse du centre",
        "reconcile": "Rapprocher la visite",
        "receipt": "Enregistrer la réception",
        "scan": "Scanner ou saisir le code-barres",
        "receipt_location": "Lieu de réception",
        "suitability": "Décision sur l’aptitude à l’analyse",
        "mismatch": "Ce code-barres ne correspond pas",
        "timing_hold": "Bloqué en raison du moment du prélèvement",
        "resolve": "Résoudre l’écart",
        "timing": "Décision sur le moment du prélèvement",
        "resolution": "Résolution",
        "reject": "Indiquez si vous acceptez ou rejetez cet échantillon.",
        "rejected": "Rejeté",
        "locked": "Étude verrouillée",
    },
}


def start_session(page, user, password, language):
    page.context.clear_cookies()
    sign_in(page, user.username, password)
    if language != "en":
        choose(page, LANGUAGES[language]["name"])
    expect(page.locator("html")).to_have_attribute("lang", language)


def check_width(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".vr-table-wrap:visible").evaluate_all(
        "tables => tables.every(t => t.scrollWidth <= t.clientWidth + 1)"
    )


@pytest.mark.parametrize("language", LANGUAGES)
def test_localized_dispatch_query_and_reconciliation(page, view, language):
    ui = LANGUAGES[language]
    if view.phone:
        page.set_viewport_size({**view.viewport, "width": 360})
    password = secrets.token_urlsafe(18)
    staff = make_user("specimen-lang-staff", password, "supervisor")
    visit = make_visit(staff, code="LONG-TRIAL-01")
    site = visit.participant.site
    other_site = ClientSite.objects.create(client=site.client, name="Other coded site")
    other_visit = make_visit(staff, site=other_site, code="LONG-TRIAL-02")
    portal = make_user("specimen-lang-site", password, client=site.client)
    set_portal_access(
        actor=staff, user_id=portal.pk, sites=[site], expected_client_id=site.client_id
    )

    start_session(page, portal, password, language)
    page.goto(reverse("research-portal"))
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["visits"])
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.locator("main")).not_to_contain_text(other_visit.participant.code)
    link = page.get_by_role(
        "link", name=re.compile(f"Baseline .*{visit.participant.code}.*LONG-TRIAL-01")
    )
    link.press("Enter")
    check_width(page)

    dispatch = page.get_by_role("link", name=ui["dispatch"], exact=True)
    dispatch.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, ui["reference"])).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(dispatch).to_be_focused()
    dispatch.press("Enter")

    reference, barcode = "Ref_" + "X" * 76, "00MiXeD-" + "A" * 72
    field(dialog, ui["reference"]).fill(reference)
    field(dialog, ui["collection"]).fill("2020-01-02 10:15")
    field(dialog, ui["barcode"]).fill(barcode)
    save = dialog.get_by_role("button", name=ui["dispatch"], exact=True)
    save.press("Enter")
    expect(dialog).to_contain_text(ui["omissions"])
    expect(field(dialog, ui["barcode"])).to_have_value(barcode)
    expect(dialog.get_by_role("checkbox")).to_be_focused()
    dialog.get_by_role("checkbox").press("Space")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    check_width(page)
    timing = Discrepancy.objects.get(specimen__barcode=barcode, kind=Discrepancy.Kind.WINDOW)
    omitted = Discrepancy.objects.get(specimen__visit=visit, kind=Discrepancy.Kind.NOT_SENT)
    answer_url = reverse("portal-answer", args=[omitted.pk])
    reply_link = page.locator(f'a[href="{answer_url}"]')
    expect(reply_link).to_have_accessible_name(
        re.compile(rf"^{re.escape(ui['answer'])} .+{omitted.specimen.pk},")
    )
    reply_link.press("Enter")
    reply = "MX2 <00Ab>  KO"
    field(dialog, ui["reply"]).fill(reply)
    dialog.get_by_role("button", name=ui["answer"], exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("MX2 <00Ab>")
    page.get_by_role("link", name=ui["manifest"], exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["manifest"])
    expect(page.locator("main")).to_contain_text(reference)
    expect(page.locator("main")).to_contain_text(barcode)
    expect(page.locator("main")).not_to_contain_text("MX2 <00Ab>")
    check_width(page)
    assert not page.console_errors

    start_session(page, staff, password, language)
    page.goto(reverse("reconcile-visit", args=[visit.pk]))
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["reconcile"])
    page.get_by_role("link", name=barcode, exact=True).press("Enter")
    page.get_by_role("link", name=ui["receipt"], exact=True).press("Enter")
    field(dialog, ui["scan"]).fill("OTHER-00")
    field(dialog, ui["receipt_location"]).fill("Dock  07")
    pick(dialog.locator('select[name="temperature"]'), "unknown")
    pick(field(dialog, ui["suitability"]), "accepted")
    save = dialog.get_by_role("button", name=ui["receipt"], exact=True)
    save.press("Enter")
    expect(dialog).to_contain_text(ui["mismatch"])
    expect(field(dialog, ui["scan"])).to_be_focused()
    expect(field(dialog, ui["receipt_location"])).to_have_value("Dock  07")
    field(dialog, ui["scan"]).fill(barcode)
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(ui["timing_hold"], exact=True)).to_be_visible()
    check_width(page)

    page.get_by_role("link", name=ui["resolve"], exact=True).press("Enter")
    resolution = "Review  00.R"
    field(dialog, ui["resolution"]).fill(resolution)
    save = dialog.get_by_role("button", name=ui["resolve"], exact=True)
    save.press("Enter")
    expect(dialog).to_contain_text(ui["reject"])
    expect(field(dialog, ui["resolution"])).to_have_value(resolution)
    pick(field(dialog, ui["timing"]), "rejected")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(ui["rejected"], exact=True).first).to_be_visible()
    check_width(page)

    omitted.refresh_from_db()
    services.resolve_query(
        actor=staff,
        discrepancy_id=omitted.pk,
        expected_revision=omitted.revision,
        reason="M2 never sent",
    )
    lock(staff, visit.participant.study, reason="LOCK-02")
    page.goto(reverse("reconcile-visit", args=[visit.pk]))
    expect(page.get_by_text(ui["locked"], exact=True)).to_be_visible()
    assert not page.console_errors

    start_session(page, portal, password, language)
    page.goto(reverse("portal-visit", args=[visit.pk]))
    expect(page.get_by_text(ui["locked"], exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=ui["manifest"], exact=True)).to_be_visible()
    check_width(page)
    omitted.refresh_from_db()
    timing.refresh_from_db()
    assert omitted.answer == reply
    assert timing.resolution == resolution
    assert Specimen.objects.get(barcode=barcode).status == Specimen.Status.REJECTED
    assert not page.console_errors
