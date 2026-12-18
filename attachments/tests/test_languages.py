"""Attachment instructions and errors follow the reader's language while file data stays literal."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.translation import override

from attachments.forms import AttachmentsField, FileSelection
from attachments.inspection import ACCEPT
from attachments.tests.conftest import SAMPLES, upload
from attachments.tests.test_attachments import one_file, render
from core.models import AuditEvent

EXPECTED = {
    "en": (
        "Files",
        "Add photos or files",
        "this is not a PDF file.",
        "Choose the files again",
        "Withdraw file",
        "Reason for withdrawal",
        "Not scanned",
        "This file was already withdrawn.",
    ),
    "es": (
        "Archivos",
        "Añadir fotos o archivos",
        "el archivo no es un PDF.",
        "Vuelva a seleccionar los archivos",
        "Retirar archivo",
        "Motivo de la retirada",
        "Sin análisis antivirus",
        "Este archivo ya se ha retirado.",
    ),
    "de": (
        "Dateien",
        "Fotos oder Dateien hinzufügen",
        "Die Datei ist keine PDF-Datei.",
        "Wählen Sie die Dateien erneut aus",
        "Datei zurücknehmen",
        "Grund für die Rücknahme",
        "Nicht auf Viren geprüft",
        "Diese Datei wurde bereits zurückgenommen.",
    ),
    "fr": (
        "Fichiers",
        "Ajouter des photos ou des fichiers",
        "ce fichier n’est pas au format PDF.",
        "Sélectionnez à nouveau les fichiers",
        "Retirer le fichier",
        "Motif du retrait",
        "Aucune analyse antivirus",
        "Ce fichier a déjà été retiré.",
    ),
}


@pytest.mark.parametrize("language", EXPECTED)
def test_chooser_help_and_invalid_file_follow_the_request_language(language):
    label, add, incorrect_type, rechoose, *_ = EXPECTED[language]
    field = AttachmentsField()
    name = "coded-scan-004.pdf"
    with override(language):
        assert str(field.label) == label
        with pytest.raises(ValidationError) as exc:
            field.clean([upload(name, b"synthetic invalid PDF")])
        assert name in exc.value.messages[0] and incorrect_type in exc.value.messages[0]
        assert exc.value.messages[-1].startswith(rechoose)
        chosen = field.clean([upload(name, SAMPLES["scan.pdf"], "text/html")])[0]
        assert (chosen.name, chosen.extension, chosen.content_type, chosen.data) == (
            name,
            "pdf",
            "application/pdf",
            SAMPLES["scan.pdf"],
        )
        selection = FileSelection([], [name], omit_missing=False)
        with pytest.raises(ValidationError) as missing:
            field.clean(selection)
        assert missing.value.code == "missing_files" and name in missing.value.messages[0]
        widget = field.widget.render("files", [name], {"id": "id_files"})
        assert add in widget and f'accept="{ACCEPT}"' in widget
        assert 'name="files-previous"' in widget and f'value="{name}"' in widget
        assert 'name="files-omit" value="yes"' in widget


@pytest.mark.urls("attachments.tests.withdraw_urls")
@pytest.mark.parametrize("language", EXPECTED)
@override("en")
def test_localized_withdrawal_keeps_roles_and_file_data(
    client, agent, supervisor, clinic, settings, language
):
    label, _, _, _, withdraw, reason_label, not_scanned, already_withdrawn = EXPECTED[language]
    name = "coded-scan-004.png"
    attachment = one_file(clinic, agent, name)
    url = reverse("file-withdraw", args=[attachment.pk])
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    client.force_login(agent)
    assert client.get(url).status_code == 404
    client.force_login(supervisor)
    page = client.get(url)
    assert page.status_code == 200
    assert all(text in page.content.decode() for text in (withdraw, reason_label, name))
    with override(language):
        files = render(clinic, "staff", supervisor, withdraw_route="file-withdraw")
        assert f'aria-label="{label}"' in files
        assert all(text in files for text in (withdraw, not_scanned, name))
    reason = "Synthetic correction CR-014"
    assert client.post(url, {"reason": reason}).status_code == 302
    attachment.refresh_from_db()
    assert attachment.original_name == name and attachment.scan_status == "not_scanned"
    assert attachment.withdrawal_reason == reason
    assert AuditEvent.objects.get(action="attachment.withdrawn").reason == reason
    download = client.get(reverse("attachments:download", args=[attachment.pk]))
    assert download.content == SAMPLES["photo.png"]
    assert (
        download["Content-Disposition"] == f'attachment; filename="attachment-{attachment.pk}.png"'
    )
    response = client.post(url, {"reason": reason})
    assert already_withdrawn in response.content.decode()
