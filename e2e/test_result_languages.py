"""Enter, import and independently review synthetic results in every interface language."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect
from test_language import choose

from core.models import AuditEvent
from results.models import Result
from specimens.tests.factories import make_specimen
from studies.tests.factories import amend_result_formats, make_visit

LANGUAGES = {
    "en": {
        "name": "English",
        "results": "Results",
        "received": "Received",
        "detail": "Result",
        "entry": "Record result",
        "review": "Review result",
        "value": "Result value",
        "qc": "Quality control",
        "held": "On hold",
        "qc_hold": "QC hold",
        "passed": "Passed",
        "save": "Save result",
        "reason": "Give a reason for this change.",
        "import": "Import results",
        "study": "Study",
        "download": "Download CSV template",
        "preview": "Preview results",
        "count": "3 results",
        "proposed": "Proposed results",
        "confirm": "Confirm import",
        "rejected": "No results imported. A specimen changed after preview.",
        "imported": "Imported 3 results. Each passed result needs independent review.",
        "waiting": "Awaiting review",
        "decision": "Decision",
        "release": "Release",
        "record_decision": "Record decision",
        "released": "Result released.",
        "reviewed": "Reviewed",
        "history_entry": "Revision 1 · 5.060 AU · QC passed",
        "history_release": "Released for transfer",
    },
    "es": {
        "name": "Español",
        "results": "Resultados",
        "received": "Recibido",
        "detail": "Resultado",
        "entry": "Registrar resultado",
        "review": "Revisar resultado",
        "value": "Valor del resultado",
        "qc": "Control de calidad",
        "held": "En espera",
        "qc_hold": "Retenido por control de calidad",
        "passed": "Aprobado",
        "save": "Guardar resultado",
        "reason": "Indique el motivo de este cambio.",
        "import": "Importar resultados",
        "study": "Estudio",
        "download": "Descargar plantilla CSV",
        "preview": "Vista previa de resultados",
        "count": "3 resultados",
        "proposed": "Resultados propuestos",
        "confirm": "Confirmar importación",
        "rejected": "No se importó ningún resultado. Una muestra ha cambiado",
        "imported": (
            "Se importaron 3 resultados. Cada resultado aprobado requiere una revisión "
            "independiente."
        ),
        "waiting": "Pendiente de revisión",
        "decision": "Decisión",
        "release": "Liberar",
        "record_decision": "Registrar decisión",
        "released": "Se liberó el resultado.",
        "reviewed": "Revisado",
        "history_entry": "Revisión 1 · 5.060 AU · CC aprobado",
        "history_release": "Liberado para transferencia",
    },
    "de": {
        "name": "Deutsch",
        "results": "Ergebnisse",
        "received": "Eingegangen",
        "detail": "Ergebnis",
        "entry": "Ergebnis erfassen",
        "review": "Ergebnis prüfen",
        "value": "Ergebniswert",
        "qc": "Qualitätskontrolle",
        "held": "Zurückgestellt",
        "qc_hold": "QK-Sperre",
        "passed": "Bestanden",
        "save": "Ergebnis speichern",
        "reason": "Geben Sie einen Grund für diese Änderung an.",
        "import": "Ergebnisse importieren",
        "study": "Studie",
        "download": "CSV-Vorlage herunterladen",
        "preview": "Ergebnisvorschau öffnen",
        "count": "3 Ergebnisse",
        "proposed": "Vorgeschlagene Ergebnisse",
        "confirm": "Import bestätigen",
        "rejected": (
            "Es wurden keine Ergebnisse importiert. Eine Probe wurde nach der Vorschau geändert."
        ),
        "imported": (
            "3 Ergebnisse wurden importiert. Jedes Ergebnis mit bestandener Qualitätskontrolle "
            "muss unabhängig geprüft werden."
        ),
        "waiting": "Prüfung ausstehend",
        "decision": "Entscheidung",
        "release": "Freigeben",
        "record_decision": "Entscheidung erfassen",
        "released": "Das Ergebnis wurde freigegeben.",
        "reviewed": "Geprüft",
        "history_entry": "Revision 1 · 5.060 AU · QK bestanden",
        "history_release": "Für den Transfer freigegeben",
    },
    "fr": {
        "name": "Français",
        "results": "Résultats",
        "received": "Reçu",
        "detail": "Résultat",
        "entry": "Saisir un résultat",
        "review": "Vérifier le résultat",
        "value": "Valeur du résultat",
        "qc": "Contrôle qualité",
        "held": "En attente",
        "qc_hold": "Bloqué pour contrôle qualité",
        "passed": "Conforme",
        "save": "Enregistrer le résultat",
        "reason": "Indiquez le motif de cette modification.",
        "import": "Importer des résultats",
        "study": "Étude",
        "download": "Télécharger le modèle CSV",
        "preview": "Afficher l’aperçu des résultats",
        "count": "3 résultats",
        "proposed": "Résultats proposés",
        "confirm": "Confirmer l’importation",
        "rejected": "Aucun résultat importé. Un échantillon a changé après l’aperçu.",
        "imported": (
            "3 résultats importés. Chaque résultat conforme nécessite une vérification "
            "indépendante."
        ),
        "waiting": "En attente de vérification",
        "decision": "Décision",
        "release": "Libérer",
        "record_decision": "Enregistrer la décision",
        "released": "Le résultat a été libéré.",
        "reviewed": "Vérifié",
        "history_entry": "Révision 1 · 5.060 AU · CQ conforme",
        "history_release": "Libéré pour transfert",
    },
}


def check_help(page, owner, *, key, title, label, also=()):
    toggle = owner.locator("[data-vr-documentation-toggle]")
    expect(toggle).to_be_visible()
    toggle.press("Enter")
    drawer = page.locator("#vr-documentation")
    expect(drawer.locator(".vr-help-title")).to_have_text(title)
    expect(drawer.locator(f'[data-vr-documentation-id="results-{key}"]')).to_be_visible()
    for visible_label in (label, *also):
        expect(drawer.get_by_text(visible_label, exact=True).first).to_be_visible()
    drawer.locator("[data-vr-documentation-close]").press("Enter")
    expect(drawer).to_be_hidden()
    expect(toggle).to_be_focused()


def check_widths(page, view):
    widths = (360, 430) if view.phone else (view.viewport["width"],)
    tooltips = page.locator(".tooltip.show:visible")
    focused_tip = tooltips.evaluate_all(
        """tips => {
            const ids = document.activeElement.getAttribute("aria-describedby")?.split(" ");
            return tips.find(tip => ids?.includes(tip.id))?.id;
        }"""
    )
    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        page.wait_for_function("width => window.innerWidth === width", arg=width)
        # Popper positions the focused Help tooltip again on the next resize frame.
        page.evaluate(
            """() => new Promise(resolve => {
                requestAnimationFrame(() => requestAnimationFrame(resolve));
            })"""
        )
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if focused_tip:
            expect(tooltips.and_(page.locator(f"#{focused_tip}"))).to_be_visible()
        assert tooltips.evaluate_all(
            """tips => tips.every(tip => {
                const {left, right} = tip.getBoundingClientRect();
                return left >= 0 && right <= window.innerWidth;
            })"""
        )
        assert page.locator(".vr-table-wrap:visible").evaluate_all(
            "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
        )
    page.set_viewport_size(view.viewport)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("language", LANGUAGES)
def test_localized_result_entry_mixed_import_and_review(page, view, language):
    ui = LANGUAGES[language]
    password = secrets.token_urlsafe(18)
    analyst = make_user("result-editor", password, "supervisor")
    reviewer = make_user("result-reviewer", password, "reviewer")
    visit = make_visit(analyst, reviewer)
    study = visit.participant.study
    numeric = make_specimen(visit, barcode="EX-NUM")
    manual = make_specimen(visit, barcode="EX-MAN", requirement=visit.requirements().last())
    amend_result_formats(analyst, study)
    new_visit = make_visit(study=study, site=visit.participant.site)
    coded_req, text_req = new_visit.requirements()
    coded = make_specimen(new_visit, requirement=coded_req, barcode="EX-CODE")
    text = make_specimen(new_visit, requirement=text_req, barcode="EX-TEXT")
    original_text = "Bande,  Zéro"
    original_reason = "Check source"
    topbar = page.locator(".vr-topbar")
    dialog = page.locator("#vr-form-dialog")

    sign_in(page, analyst.username, password)
    page.goto(reverse("result-list"))
    if language != "en":
        choose(page, ui["name"])
    expect(page.locator("html")).to_have_attribute("lang", language)
    expect(page.get_by_role("heading", level=1)).to_have_text(ui["results"])
    expect(page.locator(".vr-table thead th").last).to_contain_text(ui["received"])
    check_help(
        page, topbar, key="worklist", title=ui["results"], label=ui["import"], also=(ui["qc_hold"],)
    )
    check_widths(page, view)
    row_link = page.get_by_role("link", name=manual.barcode, exact=True)
    row_link.press("Enter")
    check_help(page, topbar, key="detail", title=ui["detail"], label=ui["entry"])
    expect(page.get_by_text(ui["received"], exact=True)).to_be_visible()
    page.get_by_role("link", name=ui["entry"], exact=True).first.press("Enter")
    expect(dialog).to_be_visible()
    value = field(dialog, ui["value"])
    expect(value).to_be_focused()
    check_help(page, dialog, key="entry", title=ui["entry"], label=ui["save"])
    value.fill("5.060")
    qc = field(dialog, ui["qc"])
    pick(qc, label=ui["held"])
    save = dialog.get_by_role("button", name=ui["save"], exact=True)
    save.press("Enter")
    expect(dialog.get_by_text(ui["reason"], exact=True)).to_be_visible()
    expect(dialog.locator("#id_reason")).to_be_focused()
    expect(value).to_have_value("5.060")
    assert not Result.objects.exists()
    check_widths(page, view)
    pick(qc, label=ui["passed"])
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(ui["waiting"], exact=True).first).to_be_visible()
    expect(page.get_by_text("5.060 AU", exact=True)).to_be_visible()

    page.goto(reverse("result-list"))
    page.get_by_role("link", name=ui["import"], exact=True).first.click()
    check_help(page, topbar, key="import", title=ui["import"], label=ui["download"])
    with page.expect_download() as pending:
        page.get_by_role("link", name=ui["download"], exact=True).press("Enter")
    header = pending.value.path().read_bytes()
    assert header == b"barcode,test_code,unit,value,qc,reason\r\n"
    data = (
        "EX-NUM,MX1,AU,-00.0200,pass,\r\n"
        "EX-CODE,MX1,,007,pass,\r\n"
        f'EX-TEXT,MX2,,"{original_text}",hold,{original_reason}\r\n'
    ).encode()

    def preview():
        pick(field(page, ui["study"]), label=study.code)
        page.locator('input[type="file"]').set_input_files(
            {"name": "example.csv", "mimeType": "text/csv", "buffer": header + data}
        )
        page.get_by_role("button", name=ui["preview"], exact=True).press("Enter")
        expect(page.get_by_text(ui["count"], exact=True)).to_be_visible()
        table = page.get_by_role("table", name=ui["proposed"])
        for content in ("-0.0200 AU", "007", original_text, ui["held"], original_reason):
            expect(table.get_by_text(content, exact=True)).to_be_visible()

    preview()
    check_widths(page, view)
    confirm = page.get_by_role("button", name=ui["confirm"], exact=True)
    text.revision += 1
    text.save(update_fields=["revision"])
    confirm.press("Enter")
    expect(page.get_by_text(ui["rejected"], exact=False)).to_be_visible()
    imported = Result.objects.filter(specimen__in=(numeric, coded, text))
    assert not imported.exists()

    preview()
    confirm.press("Enter")
    expect(page.get_by_text(ui["imported"], exact=True)).to_be_visible()
    assert list(imported.order_by("pk").values_list("test_code", "unit", "qc", "reason")) == [
        ("MX1", "AU", "pass", ""),
        ("MX1", "", "pass", ""),
        ("MX2", "", "hold", original_reason),
    ]
    assert [result.value for result in imported.order_by("pk")] == ["-0.0200", "007", original_text]
    assert {
        event.after["line"]
        for event in AuditEvent.objects.filter(action="result.submitted", after__has_key="line")
    } == {2, 3, 4}

    page.goto(reverse("result-detail", args=[text.pk]))
    expect(page.locator(".vr-page-meta .vr-status")).to_have_text(ui["qc_hold"])

    page.context.clear_cookies()
    sign_in(page, reviewer.username, password)
    page.goto(reverse("result-detail", args=[manual.pk]))
    if language != "en":
        choose(page, ui["name"])
    page.get_by_role("link", name=ui["review"], exact=True).first.press("Enter")
    expect(dialog).to_be_visible()
    check_help(page, dialog, key="review", title=ui["review"], label=ui["release"])
    expect(dialog.get_by_text("5.060 AU", exact=True)).to_be_visible()
    pick(field(dialog, ui["decision"]), label=ui["release"])
    check_widths(page, view)
    dialog.get_by_role("button", name=ui["record_decision"], exact=True).press("Enter")
    expect(page.get_by_text(ui["released"], exact=True)).to_be_visible()
    expect(page.get_by_text(ui["reviewed"], exact=True)).to_be_visible()
    timeline = page.locator(".vr-timeline")
    expect(timeline.get_by_text(ui["history_entry"], exact=True)).to_be_visible()
    expect(timeline.get_by_text(ui["history_release"], exact=True)).to_be_visible()
    result = Result.objects.get(specimen=manual)
    assert result.review.reviewer == reviewer and result.review.decision == "release"
    check_widths(page, view)
    assert page.console_errors == []
