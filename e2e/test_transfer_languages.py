"""Compare and review a sponsor CSV through localized transfer controls."""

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
    release = batch.rows.first().cells["release"]
    page.goto(reverse("transfer-detail", args=[batch.pk]))
    check_widths(page, view)
    with page.expect_download() as archived:
        page.get_by_role("link", name=download, exact=True).first.press("Enter")
    assert archived.value.suggested_filename == f"{batch}.csv"
    assert sha256(archived.value.path().read_bytes()).hexdigest() == batch.checksum

    compare_link = page.get_by_role("link", name=compare, exact=True).first
    compare_link.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    upload = dialog.locator('input[type="file"]')
    expect(upload).to_be_attached()
    expect(dialog).to_contain_text("transfer,release,status")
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
    assert page.console_errors == []
