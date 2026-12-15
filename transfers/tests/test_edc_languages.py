"""The EDC workspace localizes instructions and validation without changing the exchange."""

from hashlib import sha256

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from transfers.models import Acknowledgement, State
from transfers.services import record_step

from .conftest import staff

HEADER = b"profile,transfer,receipt,package_sha256,release,status\r\n"
RECEIPT = "123456789"


@pytest.mark.parametrize(
    "language,download,archive,compare,field,digest_error,receipt_label,receipt_prefix",
    [
        (
            "es",
            "Descargar paquete EDC",
            "Descargar paquete EDC archivado",
            "Comparar acuse de recibo EDC",
            "CSV del acuse de recibo EDC",
            "La suma de verificación de la línea 2 debe coincidir con la del paquete EDC completo.",
            "Número de acuse de recibo EDC",
            "Acuse de recibo EDC",
        ),
        (
            "de",
            "EDC-Paket herunterladen",
            "Archiviertes EDC-Paket herunterladen",
            "EDC-Empfangsbestätigung vergleichen",
            "CSV-Datei der EDC-Empfangsbestätigung",
            "Die Prüfsumme in Zeile 2 muss mit der des gesamten EDC-Pakets übereinstimmen.",
            "EDC-Bestätigungsnummer",
            "EDC-Empfangsbestätigung",
        ),
        (
            "fr",
            "Télécharger le paquet EDC",
            "Télécharger le paquet EDC archivé",
            "Comparer l’accusé de réception EDC",
            "CSV de l’accusé de réception EDC",
            "La somme de contrôle à la ligne 2 doit correspondre à celle du paquet EDC complet.",
            "Numéro d’accusé de réception EDC",
            "Accusé de réception EDC",
        ),
    ],
)
def test_localized_edc_exchange(
    client,
    prepared,
    language,
    download,
    archive,
    compare,
    field,
    digest_error,
    receipt_label,
    receipt_prefix,
):
    batch = prepared.batch
    client.defaults["HTTP_ACCEPT_LANGUAGE"] = language
    client.force_login(prepared.manager)
    detail_url = reverse("transfer-detail", args=[batch.pk])
    download_url = reverse("transfer-edc-download", args=[batch.pk])
    csv_url = reverse("transfer-download", args=[batch.pk])
    compare_url = reverse("transfer-edc-compare", args=[batch.pk])

    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert detail.headers["Content-Language"] == language
    page, help_ = detail.content.decode().split("<template data-vr-documentation-source>", 1)
    assert download in page
    assert f'<span class="vr-help-ui">{download}</span>' in help_
    assert compare_url not in page
    assert client.get(compare_url).status_code == 302

    csv = client.get(csv_url).content
    exported = client.get(download_url)
    assert exported.status_code == 200
    assert f"{batch}.edc" in exported.headers["Content-Disposition"]
    package = exported.content
    metadata, csv_payload = package.split(b"\r\n", 1)
    assert metadata == f"EDC1,{batch},{batch.specification.version},1,{batch.checksum}".encode()
    assert csv_payload == csv
    assert b'"RELEASE"' in csv and b'"-0.3400"' in csv
    package_digest = sha256(package).hexdigest()

    record_step(
        **prepared.scope, transfer_id=batch.pk, action=State.SENT, reference="EX-EDC-DELIVERY"
    )
    detail = client.get(detail_url).content.decode()
    page, help_ = detail.split("<template data-vr-documentation-source>", 1)
    assert f'href="{compare_url}"' in page
    assert archive in page and package_digest in page
    assert f'<span class="vr-help-ui">{archive}</span>' in help_

    opened = client.get(compare_url)
    assert opened.status_code == 200
    assert opened.context["page_documentation"]["id"] == "transfers-edc-compare"
    assert opened.context["page_documentation"]["title"] == compare
    page, help_ = opened.content.decode().split("<template data-vr-documentation-source>", 1)
    assert compare in page and field in page
    assert f'<span class="vr-help-ui">{compare}</span>' in help_
    assert f'<span class="vr-help-ui">{field}</span>' in help_
    assert HEADER.strip().decode() in page
    assert f"{batch}.edc" in page
    assert "accepted" in page and "rejected" in page

    def post_receipt(digest, *, status="rejected"):
        content = (
            HEADER + f"EDC1,{batch},{RECEIPT},{digest},{prepared.released.pk},{status}\r\n".encode()
        )
        return client.post(compare_url, {"file": SimpleUploadedFile("receipt.csv", content)})

    failure = post_receipt(batch.checksum)
    assert failure.status_code == 200
    assert digest_error in failure.content.decode()
    assert not Acknowledgement.objects.exists()

    client.force_login(prepared.reviewer)
    assert client.get(download_url).status_code == 403
    assert post_receipt(package_digest).status_code == 403
    client.force_login(staff("data_manager", "unassigned"))
    assert client.get(download_url).status_code == 404
    assert post_receipt(package_digest).status_code == 404
    assert not Acknowledgement.objects.exists()

    client.force_login(prepared.manager)
    saved = post_receipt(package_digest)
    assert saved.status_code == 302
    comparison = Acknowledgement.objects.get()
    assert comparison.edc_receipt == int(RECEIPT)
    assert comparison.rejected == 1 and comparison.outstanding
    found = client.get(saved.url)
    assert found.status_code == 200
    page = found.content.decode().split("<template data-vr-documentation-source>", 1)[0]
    assert receipt_label in page and RECEIPT in page
    assert comparison.checksum in page
    assert package_digest not in page
    assert f"{receipt_prefix} {RECEIPT}" in client.get(detail_url).content.decode()
    assert client.get(download_url).content == package
