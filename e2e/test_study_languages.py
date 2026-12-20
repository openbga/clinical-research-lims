"""Study setup and closeout use the selected language through validation and a stale decision."""

import re
import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_language import choose

from core import page_docs
from studies.protocols import amend_protocol
from studies.scheduling import change_visit_status
from studies.services import add_member
from studies.tests.factories import make_visit

LANGUAGES = {
    "es": {
        "option": "Español",
        "width": 360,
        "studies": "Estudios",
        "visits": "Visitas",
        "current_version": "Vigente",
        "qc_hold": "Retenido por control de calidad",
        "condition": "Condición requerida",
        "frozen": "Congelado",
        "format": "Formato del resultado",
        "coded": "Codificado",
        "codes": "Códigos permitidos",
        "unit": "Unidad",
        "unit_error": "Deje la unidad en blanco para un resultado cualitativo o codificado.",
        "reason": "Motivo",
        "password": "Su contraseña",
        "save": "Guardar cambios",
        "revision": "Requisito del protocolo editado",
        "planned": "1 visita planificada",
        "change_status": "Cambiar estado de la visita",
        "status": "Estado de la visita",
        "cancelled": "Cancelada",
        "restore": "Restablecer visita",
        "closeout": "Cierre del estudio",
        "checklist": "Lista de comprobación de cierre",
        "blocked": "Tareas pendientes",
        "ready": "Listo para bloquear",
        "lock": "Bloquear estudio",
        "stale": "Decisión sin guardar",
        "saved": "Se bloqueó el estudio.",
        "unsaved": "Cambios sin guardar",
        "reopen": "Reabrir estudio",
        "approval": "Referencia de aprobación",
        "decision": "Decisión del laboratorio",
        "history": "Historial",
        "open_form": "selecciónelo para abrir el formulario",
        "submit_form": "Envíe el formulario con",
    },
    "de": {
        "option": "Deutsch",
        "width": 430,
        "studies": "Studien",
        "visits": "Visiten",
        "current_version": "Aktuell",
        "qc_hold": "QK-Sperre",
        "condition": "Vorgeschriebene Bedingung",
        "frozen": "Gefroren",
        "format": "Ergebnisformat",
        "coded": "Kodiert",
        "codes": "Zulässige Codes",
        "unit": "Einheit",
        "unit_error": "Lassen Sie die Einheit für ein qualitatives oder kodiertes Ergebnis leer.",
        "reason": "Grund",
        "password": "Ihr Passwort",
        "save": "Änderungen speichern",
        "revision": "Probenanforderung im Protokoll bearbeitet",
        "planned": "1 geplante Visite",
        "change_status": "Visitenstatus ändern",
        "status": "Visitenstatus",
        "cancelled": "Abgesagt",
        "restore": "Visite wiederherstellen",
        "closeout": "Studienabschluss",
        "checklist": "Checkliste zum Studienabschluss",
        "blocked": "Offene Aufgaben",
        "ready": "Bereit zur Sperrung",
        "lock": "Studie sperren",
        "stale": "Entscheidung nicht gespeichert",
        "saved": "Die Studie wurde gesperrt.",
        "unsaved": "Änderungen nicht gespeichert",
        "reopen": "Studie wiedereröffnen",
        "approval": "Genehmigungsreferenz",
        "decision": "Entscheidung des Labors",
        "history": "Verlauf",
        "open_form": "öffnen Sie damit das Formular",
        "submit_form": "Senden Sie das Formular mit",
    },
    "fr": {
        "option": "Français",
        "width": 1280,
        "studies": "Études",
        "visits": "Visites",
        "current_version": "En vigueur",
        "qc_hold": "Bloqué pour contrôle qualité",
        "condition": "Condition requise",
        "frozen": "Congelé",
        "format": "Format du résultat",
        "coded": "Codé",
        "codes": "Codes autorisés",
        "unit": "Unité",
        "unit_error": "Laissez l’unité vide pour un résultat qualitatif ou codé.",
        "reason": "Motif",
        "password": "Votre mot de passe",
        "save": "Enregistrer les modifications",
        "revision": "Exigence du protocole modifiée",
        "planned": "1 visite prévue",
        "change_status": "Modifier le statut de la visite",
        "status": "Statut de la visite",
        "cancelled": "Annulée",
        "restore": "Rétablir la visite",
        "closeout": "Clôture de l’étude",
        "checklist": "Liste de vérification de clôture",
        "blocked": "Travail en attente",
        "ready": "Prête à être verrouillée",
        "lock": "Verrouiller l’étude",
        "stale": "Décision non enregistrée",
        "saved": "L’étude a été verrouillée.",
        "unsaved": "Modifications non enregistrées",
        "reopen": "Rouvrir l’étude",
        "approval": "Référence d’approbation",
        "decision": "Décision du laboratoire",
        "history": "Historique",
        "open_form": "sélectionnez-le pour ouvrir le formulaire",
        "submit_form": "Envoyez le formulaire avec",
    },
}


def check_layout(page, width):
    for theme in ("light", "dark"):
        page.locator("[data-vr-theme-button]:visible").click()
        page.locator(f"[data-vr-theme-value='{theme}']:visible").click()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        for test_width in (360, 430, 1280):
            page.set_viewport_size({"width": test_width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator(".vr-table-wrap:visible").evaluate_all(
                "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
            ), (theme, test_width)
    page.set_viewport_size({"width": width, "height": 900})


@pytest.fixture
def _isolate_page_help_cache():
    # Keep the deliberately missing guide separate from the real cached translations.
    page_docs._cached_documents.cache_clear()
    yield
    page_docs._cached_documents.cache_clear()


@pytest.fixture
def missing_closeout_help(monkeypatch, _isolate_page_help_cache):
    """Simulate the guide being missing even after companion guide translations are installed."""
    read = page_docs.read_translation

    def without_closeout(path, document):
        if document["id"] == "studies-closeout":
            raise FileNotFoundError(path)
        return read(path, document)

    monkeypatch.setattr(page_docs, "read_translation", without_closeout)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("code", LANGUAGES)
def test_study_formats_and_closeout_in_each_language(page, code, missing_closeout_help):
    ui = LANGUAGES[code]
    password = secrets.token_urlsafe(18)
    supervisor = make_user("study_supervisor", password, "supervisor")
    visit = make_visit(supervisor)
    study = visit.participant.study
    draft = amend_protocol(
        actor=supervisor,
        study_id=study.pk,
        source_id=visit.plan.protocol_id,
        label="SYN-2",
        reason="Synthetic format setup",
    )
    item = draft.plans.get().requirements.get(test_code="MX1")
    sign_in(page, supervisor.username, password)
    page.set_viewport_size({"width": ui["width"], "height": 900})
    page.goto(reverse("study-list"))
    choose(page, ui["option"])
    expect(page.locator("html")).to_have_attribute("lang", code)
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["studies"])
    expect(page.locator(".vr-pagination .vr-count").first).to_contain_text(
        re.compile(ui["studies"], re.IGNORECASE)
    )

    page.goto(reverse("study-detail", args=[study.pk]))
    version_link = page.get_by_role("link", name=visit.plan.protocol.label, exact=True)
    version_row = page.get_by_role("row").filter(has=version_link)
    expect(version_row.locator(".vr-status")).to_have_text(ui["current_version"])
    version_link.press("Enter")
    expect(page.locator(".vr-page-meta .vr-status")).to_have_text(ui["current_version"])

    page.goto(reverse("protocol-detail", args=[draft.pk]))
    expect(page.get_by_text(ui["planned"], exact=True)).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_contain_text("SYN-2")
    editor = page.get_by_role("link", name=re.compile(r"^MX1\b"))
    editor.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.locator("#id_specimen_type")).to_be_focused()
    page.keyboard.press("Escape")
    expect(editor).to_be_focused()
    editor.press("Enter")

    pick(field(dialog, ui["condition"]), label=ui["frozen"])
    pick(field(dialog, ui["format"]), label=ui["coded"])
    codes = field(dialog, ui["codes"])
    codes.fill("007\nA-2")
    field(dialog, ui["reason"]).fill("Unchanged synthetic reason")
    save = dialog.get_by_role("button", name=ui["save"], exact=True)
    save.press("Enter")
    unit = field(dialog, ui["unit"])
    expect(unit).to_be_focused()
    expect(unit).to_have_attribute("aria-invalid", "true")
    expect(dialog.get_by_text(ui["unit_error"], exact=True)).to_be_visible()
    expect(codes).to_have_value("007\nA-2")
    unit.fill("")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator("table")).to_contain_text(ui["frozen"])
    expect(page.locator("table")).to_contain_text(ui["coded"])
    expect(page.locator("table")).to_contain_text("007, A-2")
    expect(page.get_by_text(ui["revision"], exact=True)).to_be_visible()
    expect(page.get_by_text("Unchanged synthetic reason", exact=True)).to_be_visible()
    item.refresh_from_db()
    assert item.storage_condition == "frozen"
    assert item.result_format == "coded"
    assert item.allowed_codes == ["007", "A-2"]
    check_layout(page, ui["width"])

    visit_url = reverse("visit-detail", args=[visit.pk])
    closeout_url = reverse("study-closeout", args=[study.pk])
    page.goto(closeout_url)
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["closeout"])
    expect(page.get_by_text(ui["blocked"], exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name=ui["checklist"])).to_be_visible()
    expect(page.get_by_role("rowheader", name=ui["qc_hold"], exact=True)).to_be_visible()
    page.locator(".vr-topbar [data-vr-documentation-toggle]").press("Enter")
    drawer = page.locator("#vr-documentation")
    expect(drawer.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", "studies-closeout"
    )
    expect(drawer.get_by_role("heading", level=2)).to_have_text("Study closeout")
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()

    page.goto(visit_url)
    page.get_by_role("link", name=ui["change_status"], exact=True).first.press("Enter")
    pick(field(dialog, ui["status"]), label=ui["cancelled"])
    field(dialog, ui["reason"]).fill("Synthetic cancellation")
    dialog.get_by_role("button", name=ui["change_status"], exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-page-meta").get_by_text(ui["cancelled"], exact=True)).to_be_visible()
    visit.refresh_from_db()
    assert visit.status == "cancelled"

    pending = page.context.new_page()
    pending.goto(visit_url)
    pending.get_by_role("link", name=ui["restore"], exact=True).first.press("Enter")
    pending_form = pending.locator("#vr-form-dialog")
    original = "Unsaved  correction\nrequest"
    field(pending_form, ui["reason"]).fill(original)

    page.goto(closeout_url)
    expect(page.get_by_text(ui["ready"], exact=True)).to_be_visible()
    check_layout(page, ui["width"])
    lock = page.get_by_role("main").get_by_role("button", name=ui["lock"], exact=True)
    confirm = dialog.get_by_role("button", name=ui["lock"], exact=True)
    lock.press("Enter")
    field(dialog, ui["reason"]).fill("Original review")
    reviewer = make_user("study_reviewer", password, "reviewer")
    add_member(actor=supervisor, study_id=study.pk, user_id=reviewer.pk)
    confirm.press("Enter")
    expect(page.get_by_text(ui["stale"], exact=True)).to_be_visible()
    expect(page.get_by_text("Original review", exact=True)).to_be_visible()
    expect(lock).to_have_count(0)
    assert not study.closeouts.exists()

    page.goto(closeout_url)
    lock.press("Enter")
    field(dialog, ui["reason"]).fill("Synthetic closeout")
    confirm.press("Enter")
    expect(page.get_by_text(ui["saved"], exact=True)).to_be_visible()
    assert study.closeouts.get().reason == "Synthetic closeout"
    pending_form.get_by_role("button", name=ui["restore"], exact=True).press("Enter")
    expect(pending_form.get_by_text(ui["unsaved"], exact=True)).to_be_visible()
    assert pending_form.locator(".vr-verbatim").inner_text() == original
    pending.close()

    page.get_by_role("main").get_by_role("button", name=ui["reopen"], exact=True).press("Enter")
    approval = field(dialog, ui["approval"])
    field(dialog, ui["reason"]).fill("Synthetic correction")
    reopen = dialog.get_by_role("button", name=ui["reopen"], exact=True)
    reopen.press("Enter")
    expect(approval).to_be_focused()
    expect(approval).to_have_attribute("aria-invalid", "true")
    approval.fill("SYN-APPROVAL-01")
    reopen.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(f"{ui['approval']} · SYN-APPROVAL-01", exact=True)).to_be_visible()
    assert list(study.closeouts.values_list("locked", flat=True)) == [True, False]

    page.goto(reverse("visit-list", query={"study": study.pk}))
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["visits"])
    expect(page.locator("tbody")).to_contain_text(ui["cancelled"])
    assert page.console_errors == []


@pytest.fixture
def ready_closeout(page, transactional_db):
    password = secrets.token_urlsafe(18)
    supervisor = make_user("closeout_supervisor", password, "supervisor")
    visit = make_visit(supervisor)
    study = visit.participant.study
    change_visit_status(
        actor=supervisor,
        study_id=study.pk,
        visit_id=visit.pk,
        status="cancelled",
        expected_revision=visit.revision,
        reason="Synthetic cancellation",
    )
    sign_in(page, supervisor.username, password)
    page.goto(reverse("study-closeout", args=[study.pk]))
    return study


@pytest.mark.parametrize("code", LANGUAGES)
def test_translated_closeout_help_matches_the_decision_forms(page, code, ready_closeout):
    ui = LANGUAGES[code]
    choose(page, ui["option"])
    expect(page.locator("html")).to_have_attribute("lang", code)
    page.locator(".vr-topbar [data-vr-documentation-toggle]").press("Enter")
    drawer = page.locator("#vr-documentation")
    expect(drawer).to_be_visible()
    guide = drawer.locator('[data-vr-documentation-id="studies-closeout"]')
    expect(guide.get_by_role("heading", level=2)).to_have_text(ui["closeout"])

    tasks = guide.locator(".vr-help-task")
    lock_steps = tasks.nth(1).get_by_role("listitem")
    reopen_steps = tasks.nth(2).get_by_role("listitem")
    for step in (lock_steps.nth(1), reopen_steps.nth(0)):
        expect(step).to_contain_text(ui["decision"])
        expect(step).to_contain_text(ui["open_form"])
    for step in (lock_steps.nth(3), reopen_steps.nth(2)):
        expect(step).to_contain_text(ui["submit_form"], ignore_case=True)
    expect(lock_steps.nth(1).locator(".vr-help-ui")).to_have_text([ui["ready"], ui["lock"]])
    expect(lock_steps.nth(2).locator(".vr-help-ui")).to_have_text([ui["reason"], ui["password"]])
    expect(lock_steps.nth(3).locator(".vr-help-ui")).to_have_text([ui["lock"], ui["history"]])
    expect(reopen_steps.nth(0).locator(".vr-help-ui")).to_have_text(ui["reopen"])
    expect(reopen_steps.nth(1).locator(".vr-help-ui")).to_have_text(
        [ui["approval"], ui["reason"], ui["password"]]
    )
    expect(reopen_steps.nth(2).locator(".vr-help-ui")).to_have_text(ui["reopen"])
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()

    study = ready_closeout
    closeout_url = reverse("study-closeout", args=[study.pk])
    posts = []

    def record_decision(request):
        if request.method == "POST" and request.url.endswith(closeout_url):
            posts.append(request)

    page.on("request", record_decision)
    decision = page.get_by_role("region", name=ui["decision"], exact=True)
    dialog = page.locator("#vr-form-dialog")
    lock = decision.get_by_role("button", name=ui["lock"], exact=True)
    expect(lock).to_have_attribute("type", "button")
    lock.press("Enter")
    field(dialog, ui["reason"]).fill("Synthetic closeout")
    assert posts == []
    submit = dialog.get_by_role("button", name=ui["lock"], exact=True)
    expect(submit).to_have_attribute("type", "submit")
    submit.press("Enter")
    expect(page.get_by_text(ui["saved"], exact=True)).to_be_visible()
    assert len(posts) == 1

    reopen = decision.get_by_role("button", name=ui["reopen"], exact=True)
    expect(reopen).to_have_attribute("type", "button")
    reopen.press("Enter")
    field(dialog, ui["approval"]).fill("SYN-APPROVAL-01")
    field(dialog, ui["reason"]).fill("Synthetic correction")
    assert len(posts) == 1
    submit = dialog.get_by_role("button", name=ui["reopen"], exact=True)
    expect(submit).to_have_attribute("type", "submit")
    submit.press("Enter")
    expect(page.get_by_text(f"{ui['approval']} · SYN-APPROVAL-01", exact=True)).to_be_visible()
    assert len(posts) == 2
    assert list(study.closeouts.values_list("locked", "reason", "approval_reference")) == [
        (True, "Synthetic closeout", ""),
        (False, "Synthetic correction", "SYN-APPROVAL-01"),
    ]
    assert page.console_errors == []


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_closeout_decision_form_is_inline_without_javascript(page, ready_closeout):
    decision = page.get_by_role("region", name="Laboratory decision", exact=True)
    field(decision, "Reason").fill("Synthetic closeout")
    lock = decision.get_by_role("button", name="Lock study", exact=True)
    expect(lock).to_have_attribute("type", "submit")
    lock.press("Enter")
    expect(page.get_by_text("Study locked.", exact=True)).to_be_visible()

    field(decision, "Approval reference").fill("SYN-APPROVAL-02")
    field(decision, "Reason").fill("Synthetic correction")
    reopen = decision.get_by_role("button", name="Reopen study", exact=True)
    expect(reopen).to_have_attribute("type", "submit")
    reopen.press("Enter")
    expect(page.get_by_text("Approval reference · SYN-APPROVAL-02", exact=True)).to_be_visible()
    assert list(ready_closeout.closeouts.values_list("locked", flat=True)) == [True, False]
