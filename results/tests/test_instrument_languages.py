"""Localized instrument controls, receipts and help share language-neutral file bytes."""

import json
from hashlib import sha256

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils.html import escape

from core.page_docs import CONTENT_ROOT, read_translation
from results.models import InstrumentAttempt, Result
from specimens.tests.factories import make_specimen
from studies.models import StudyCloseout, StudyMember

INPUT_HEADER = b"profile,study,source,run,attempt,barcode,test_code,unit,value,qc,reason\r\n"
RECEIPT_HEADER = b"source,run,attempt,sha256,line,status,reason_code\r\n"

LABELS = {
    "es": {
        "list": "Archivos de instrumentos",
        "check": "Comprobar archivo de instrumento",
        "submit": "Comprobar archivo",
        "receipt": "Recibo del instrumento",
        "receipt_lines": "Líneas del recibo",
        "download": "Descargar recibo",
        "status": "Estado",
        "accepted": "Aceptado",
        "rejected": "Rechazado",
        "withheld": "Retenido",
        "bad_value": "Compruebe el valor del resultado",
        "study": "Estudio",
        "file": "Archivo CSV",
        "template": "Descargar plantilla CSV",
        "confirm": "Confirmar importación",
        "counts": ("2 resultados", "1 en espera"),
        "next": "Intento siguiente",
        "locked": "Estudio bloqueado",
        "missing_access": "Para comprobar un archivo, debe tener acceso a un estudio abierto.",
    },
    "de": {
        "list": "Gerätedateien",
        "check": "Gerätedatei prüfen",
        "submit": "Datei prüfen",
        "receipt": "Gerätebeleg",
        "receipt_lines": "Belegzeilen",
        "download": "Beleg herunterladen",
        "status": "Status",
        "accepted": "Angenommen",
        "rejected": "Abgelehnt",
        "withheld": "Zurückgehalten",
        "bad_value": "Ergebniswert prüfen",
        "study": "Studie",
        "file": "CSV-Datei",
        "template": "CSV-Vorlage herunterladen",
        "confirm": "Import bestätigen",
        "counts": ("2 Ergebnisse", "1 zurückgestellt"),
        "next": "Nächster Versuch",
        "locked": "Studie gesperrt",
        "missing_access": "Zum Prüfen einer Datei benötigen Sie Zugriff auf eine offene Studie.",
    },
    "fr": {
        "list": "Fichiers d’instrument",
        "check": "Vérifier le fichier d’instrument",
        "submit": "Vérifier le fichier",
        "receipt": "Reçu d’instrument",
        "receipt_lines": "Lignes du reçu",
        "download": "Télécharger le reçu",
        "status": "Statut",
        "accepted": "Accepté",
        "rejected": "Rejeté",
        "withheld": "Mis de côté",
        "bad_value": "Vérifiez la valeur du résultat",
        "study": "Étude",
        "file": "Fichier CSV",
        "template": "Télécharger le modèle CSV",
        "confirm": "Confirmer l’importation",
        "counts": ("2 résultats", "1 en attente"),
        "next": "Tentative suivante",
        "locked": "Étude verrouillée",
        "missing_access": "Pour vérifier un fichier, vous devez avoir accès à une étude ouverte.",
    },
}


@pytest.fixture(params=LABELS)
def labels(request, client, settings):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = request.param
    return LABELS[request.param]


def _upload(client, study, content, *, follow=False):
    return client.post(
        reverse("instrument-check"),
        {"study": study.pk, "file": SimpleUploadedFile("local-source.csv", content)},
        follow=follow,
    )


def _input(study, attempt, number):
    prefix = f"INS1,{study.code},SIM01,81,{attempt},".encode()
    return (
        b"\xef\xbb\xbf"
        + INPUT_HEADER
        + prefix
        + f"EX-123,MX1,AU,{number},pass,\r\n".encode()
        + prefix
        + b"EX-456,MX2,AU,-00.0040,hold,Check source\r\n"
    )


def _main(response):
    assert response.status_code == 200
    return response.content.decode().split("<main", 1)[1].split("</main>", 1)[0]


def _assert_help_chips(response, document, *labels):
    html = response.content.decode()
    assert f'data-vr-documentation-id="{document}"' in html
    main = _main(response)
    for label in labels:
        escaped = escape(label)
        assert f'<span class="vr-help-ui">{escaped}</span>' in html
        assert escaped in main


@pytest.mark.parametrize("language", LABELS)
def test_instrument_help_translations_load_directly(language):
    for page in ("worklist", "import", "instrument-list", "instrument-check", "instrument-receipt"):
        name = f"results/{page}.json"
        english = json.loads((CONTENT_ROOT / name).read_text())
        localized = read_translation(CONTENT_ROOT.with_name(f"pages-{language}") / name, english)
        assert localized["summary"] != english["summary"]
        assert localized["routes"] == english["routes"]


def test_localized_instrument_check_rejection_and_confirmation(team, client, labels):
    make_specimen(team.visit, barcode="EX-456", requirement=team.visit.requirements().last())
    client.force_login(team.analyst)
    worklist = client.get(reverse("result-list"))
    _assert_help_chips(worklist, "results-worklist", labels["list"])
    listing = client.get(reverse("instrument-list"))
    _assert_help_chips(listing, "results-instrument-list", labels["check"], labels["status"])
    check = client.get(reverse("instrument-check"))
    _assert_help_chips(
        check,
        "results-instrument-check",
        labels["study"],
        labels["file"],
        labels["template"],
        labels["submit"],
    )
    assert client.get(reverse("instrument-template")).content == INPUT_HEADER

    failed_source = _input(team.study, 1, "synthetic-bad-value")
    rejection = _upload(client, team.study, failed_source, follow=True)
    rejected = InstrumentAttempt.objects.get()
    assert rejection.redirect_chain == [(reverse("instrument-receipt", args=[rejected.pk]), 302)]
    _assert_help_chips(
        rejection,
        "results-instrument-receipt",
        labels["rejected"],
        labels["receipt_lines"],
        labels["download"],
        labels["check"],
    )
    main = _main(rejection)
    assert labels["receipt"] in main
    assert labels["withheld"] in main and labels["bad_value"] in main
    assert "synthetic-bad-value" not in main
    assert "local-source.csv" not in main
    assert "EX-123" not in main and "EX-456" not in main
    assert "Check source" not in main
    assert not Result.objects.exists()
    failed_digest = sha256(failed_source).hexdigest().encode()
    failed_bytes = (
        RECEIPT_HEADER
        + b"SIM01,81,1,"
        + failed_digest
        + b",2,rejected,value\r\n"
        + b"SIM01,81,1,"
        + failed_digest
        + b",3,withheld,\r\n"
    )
    failed_download = reverse("instrument-download", args=[rejected.pk])
    assert client.get(failed_download).content == failed_bytes

    corrected_source = _input(team.study, 2, "12.0300")
    preview = _upload(client, team.study, corrected_source)
    _assert_help_chips(preview, "results-instrument-check", labels["confirm"])
    main = _main(preview)
    assert all(count in main for count in labels["counts"])
    assert "12.0300 AU" in main and "-0.0040 AU" in main
    assert not Result.objects.exists()
    assert InstrumentAttempt.objects.count() == 1

    token = preview.context["form"]["preview"].value()
    accepted_page = client.post(reverse("instrument-check"), {"preview": token}, follow=True)
    accepted = InstrumentAttempt.objects.get(status="accepted")
    assert accepted_page.redirect_chain == [
        (reverse("instrument-receipt", args=[accepted.pk]), 302)
    ]
    _assert_help_chips(
        accepted_page, "results-instrument-receipt", labels["accepted"], labels["download"]
    )
    assert reverse("result-detail", args=[team.specimen.pk]) in _main(accepted_page)
    assert {(entry.value, entry.qc) for entry in Result.objects.all()} == {
        ("12.0300", "pass"),
        ("-0.0040", "hold"),
    }
    accepted_digest = sha256(corrected_source).hexdigest().encode()
    assert client.get(reverse("instrument-download", args=[accepted.pk])).content == (
        RECEIPT_HEADER
        + b"SIM01,81,2,"
        + accepted_digest
        + b",2,accepted,\r\n"
        + b"SIM01,81,2,"
        + accepted_digest
        + b",3,accepted,\r\n"
    )

    replay = _upload(client, team.study, failed_source, follow=True)
    assert replay.redirect_chain == rejection.redirect_chain
    assert labels["next"] in _main(replay)
    assert client.get(failed_download).content == failed_bytes
    assert InstrumentAttempt.objects.count() == 2


def test_localized_historical_receipt_access_after_closeout(team, client, labels):
    client.force_login(team.analyst)
    content = (
        INPUT_HEADER + f"INS1,{team.study.code},SIM01,97,1,EX-123,MX1,AU,NaN,pass,\r\n".encode()
    )
    assert _upload(client, team.study, content).status_code == 302
    receipt = InstrumentAttempt.objects.get()
    receipt_url = reverse("instrument-receipt", args=[receipt.pk])
    download_url = reverse("instrument-download", args=[receipt.pk])
    check_url = reverse("instrument-check")
    list_url = reverse("instrument-list")

    StudyCloseout.objects.create(
        study=team.study,
        revision=1,
        actor=team.supervisor,
        locked=True,
        checklist={},
        reason="Synthetic closeout",
    )
    locked = client.get(receipt_url)
    assert labels["locked"] in _main(locked)
    assert check_url not in _main(locked)
    assert client.get(download_url).status_code == 200
    assert client.get(check_url).url == list_url
    assert labels["missing_access"] in _main(client.get(list_url))
    assert _upload(client, team.study, content).status_code == 200
    assert InstrumentAttempt.objects.count() == 1

    client.force_login(team.reviewer)
    for url in (list_url, check_url, receipt_url, download_url):
        assert client.get(url).status_code == 403

    StudyMember.objects.filter(user=team.analyst, study=team.study).update(is_active=False)
    client.force_login(team.analyst)
    assert receipt_url not in _main(client.get(list_url))
    assert client.get(receipt_url).status_code == 404
    assert client.get(download_url).status_code == 404
