"""Compare sponsor CSV and EDC receipts through localized transfer controls."""

from hashlib import sha256

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_acknowledgements import check_widths
from test_language import choose

from transfers.models import Acknowledgement, State, Transfer

LANGUAGES = {
    "en": (
        "English",
        "Sponsor transfers",
        "Download archive CSV",
        "Compare acknowledgement",
        "Use accepted or rejected on line 2.",
        "Findings",
        "Review acknowledgement",
        "Review reason",
        "Acknowledgement reviewed",
    ),
    "es": (
        "Español",
        "Transferencias al patrocinador",
        "Descargar CSV archivado",
        "Comparar acuse de recibo",
        "Use accepted o rejected en la línea 2.",
        "Incidencias",
        "Revisar acuse de recibo",
        "Motivo de la revisión",
        "Acuse de recibo revisado",
    ),
    "de": (
        "Deutsch",
        "Sponsortransfers",
        "Archiv-CSV herunterladen",
        "Empfangsbestätigung vergleichen",
        "Verwenden Sie in Zeile 2 accepted oder rejected.",
        "Auffälligkeiten",
        "Empfangsbestätigung prüfen",
        "Begründung der Prüfung",
        "Empfangsbestätigung geprüft",
    ),
    "fr": (
        "Français",
        "Transferts au promoteur",
        "Télécharger le CSV archivé",
        "Comparer l’accusé de réception",
        "Utilisez accepted ou rejected à la ligne 2.",
        "Écarts",
        "Vérifier l’accusé de réception",
        "Motif de la vérification",
        "Accusé de réception vérifié",
    ),
}


EDC_LABELS = {
    "en": (
        "Download archived EDC package",
        "Compare EDC receipt",
        "EDC receipt CSV",
        "EDC receipt number",
    ),
    "es": (
        "Descargar paquete EDC archivado",
        "Comparar acuse de recibo EDC",
        "CSV del acuse de recibo EDC",
        "Número de acuse de recibo EDC",
    ),
    "de": (
        "Archiviertes EDC-Paket herunterladen",
        "EDC-Empfangsbestätigung vergleichen",
        "CSV-Datei der EDC-Empfangsbestätigung",
        "EDC-Bestätigungsnummer",
    ),
    "fr": (
        "Télécharger le paquet EDC archivé",
        "Comparer l’accusé de réception EDC",
        "CSV de l’accusé de réception EDC",
        "Numéro d’accusé de réception EDC",
    ),
}


def download_archive(page, label, filename):
    with page.expect_download() as pending:
        page.get_by_role("link", name=label, exact=True).first.press("Enter")
    downloaded = pending.value
    assert downloaded.suggested_filename == filename
    return downloaded.path().read_bytes()


def check_file_note(page, view, dialog, batch, extension):
    study = batch.specification.study
    note = dialog.locator(".vr-form-note")
    expect(note).to_be_visible()
    page.set_viewport_size({**view.viewport, "width": 360 if view.phone else 1280})
    # The file and sponsor must stand apart from both the required-fields note and instructions.
    identity = f"{batch}.{extension} · {study.code} · {study.sponsor}"
    assert identity in note.inner_text().splitlines()[1:-1]
    assert note.evaluate(
        """note => {
            const box = note.getBoundingClientRect();
            const fields = note.closest("form").querySelector("fieldset");
            return note.scrollWidth <= note.clientWidth + 1
                && box.left >= 0 && box.right <= innerWidth + 1
                && box.bottom <= fields.getBoundingClientRect().top + 1;
        }"""
    )
    page.set_viewport_size(view.viewport)


@pytest.mark.parametrize("language", LANGUAGES)
def test_transfer_comparison_in_each_language(page, sign_in_as, view, language):
    option, title, download, compare, error, findings, review, reason_label, reviewed = LANGUAGES[
        language
    ]
    sign_in_as("supervisor" if view.phone else "data_manager")
    page.goto(reverse("transfer-list"))
    if language != "en":
        choose(page, option)
    expect(page.locator("html")).to_have_attribute("lang", language)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
    expect(page.get_by_role("table", name=title, exact=True)).to_be_visible()
    check_widths(page, view)

    batch = Transfer.objects.with_state().get(state=State.SENT)
    releases = [row.cells["release"] for row in batch.rows.all()]
    release = releases[0]
    detail = reverse("transfer-detail", args=[batch.pk])
    page.goto(detail)
    check_widths(page, view)
    csv_archive = download_archive(page, download, f"{batch}.csv")
    assert sha256(csv_archive).hexdigest() == batch.checksum

    compare_link = page.get_by_role("link", name=compare, exact=True).first
    compare_link.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    upload = dialog.locator('input[type="file"]')
    expect(upload).to_be_attached()
    expect(dialog).to_contain_text("transfer,release,status")
    check_file_note(page, view, dialog, batch, "csv")
    submit = dialog.get_by_role("button", name=compare, exact=True)
    header = "transfer,release,status\r\n"
    expect(submit).to_be_enabled()
    upload.set_input_files(
        {
            "name": "example.csv",
            "mimeType": "text/csv",
            "buffer": f"{header}{batch},{release},invalid\r\n".encode(),
        }
    )
    submit.press("Enter")
    expect(dialog).to_contain_text(error)
    assert not Acknowledgement.objects.exists()
    expect(submit).to_be_enabled()
    upload.set_input_files(
        {
            "name": "example.csv",
            "mimeType": "text/csv",
            "buffer": f"{header}{batch},{release},rejected\r\n".encode(),
        }
    )
    submit.press("Enter")
    expect(page.get_by_role("table", name=findings, exact=True)).to_be_visible()
    check_widths(page, view)
    page.get_by_role("link", name=review, exact=True).first.press("Enter")
    reason = field(dialog, reason_label)
    expect(reason).to_be_focused()
    submit = dialog.get_by_role("button", name=review, exact=True)
    submit.press("Enter")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    reason.fill("EX-REVIEW-01")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(reviewed, exact=True)).to_be_visible()
    expect(page.get_by_text("EX-REVIEW-01", exact=True)).to_be_visible()
    assert batch.events.get().action == State.SENT

    package_download, compare_edc, edc_field, receipt_label = EDC_LABELS[language]
    page.goto(detail)
    package = download_archive(page, package_download, f"{batch}.edc")
    envelope = f"EDC1,{batch},{batch.specification.version},{len(releases)},{batch.checksum}\r\n"
    assert package == envelope.encode("ascii") + csv_archive
    digest = sha256(package).hexdigest()

    page.get_by_role("link", name=compare_edc, exact=True).first.press("Enter")
    expect(page.get_by_role("dialog", name=compare_edc, exact=True)).to_be_visible()
    upload = field(dialog, edc_field)
    expect(upload).to_have_attribute("type", "file")
    expect(upload).to_be_enabled()
    edc_header = "profile,transfer,receipt,package_sha256,release,status"
    expect(dialog).to_contain_text(edc_header)
    check_file_note(page, view, dialog, batch, "edc")
    help_toggle = dialog.locator("[data-vr-documentation-toggle]")
    help_toggle.press("Enter")
    drawer = page.locator("#vr-documentation")
    guide = drawer.locator('[data-vr-documentation-id="transfers-edc-compare"]')
    expect(guide.locator(".vr-help-title")).to_have_text(compare_edc)
    expect(guide.get_by_text(edc_field, exact=True).first).to_be_visible()
    drawer.locator("[data-vr-documentation-close]").press("Enter")
    expect(drawer).to_be_hidden()
    expect(help_toggle).to_be_focused()
    check_widths(page, view)

    number = 314
    body = "".join(f"EDC1,{batch},{number},{digest},{item},accepted\r\n" for item in releases)
    receipt = (edc_header + "\r\n" + body).encode("ascii")
    upload.set_input_files({"name": "receipt.csv", "mimeType": "text/csv", "buffer": receipt})
    dialog.get_by_role("button", name=compare_edc, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    receipt_number = page.get_by_text(receipt_label, exact=True).locator(
        "xpath=following-sibling::dd"
    )
    expect(receipt_number).to_have_text(str(number))
    expect(page.get_by_text(sha256(receipt).hexdigest(), exact=True)).to_be_visible()
    edc_comparison = batch.acknowledgements.get(edc_receipt=number)
    assert edc_comparison.complete and edc_comparison.accepted == len(releases)
    assert batch.events.get().action == State.SENT
    check_widths(page, view)
    assert page.console_errors == []
