"""Job counts, notices, and operator help use the request's language."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from core.page_docs import CONTENT_ROOT, LABEL, read_translation
from jobs.models import JobState, NoticeStatus
from jobs.registry import JOBS
from kits import shipment_notices
from results.correction_notices import EVENT

from .test_pages import OVERVIEW, main, notice, page_text, state

pytestmark = pytest.mark.django_db

COMMAND = "python manage.py run_scheduled_jobs"

EXPECTED = {
    "en": (
        "Scheduled jobs",
        "The scheduled jobs have never run",
        "Nothing needs attention",
        "Send email notices",
        "No scheduled job has run in the last 30 minutes",
        "1 notice sent, 2 notices to retry",
        "2 runs in a row",
        "Notices that need attention",
        "Authenticator added",
        "Waiting to retry",
    ),
    "es": (
        "Tareas programadas",
        "Las tareas programadas nunca se han ejecutado",
        "No hay avisos que revisar",
        "Enviar avisos por correo electrónico",
        "No se ha ejecutado ninguna tarea programada en los últimos 30 minutos",
        "1 aviso enviado, 2 avisos por reintentar",
        "2 ejecuciones consecutivas",
        "Avisos que requieren atención",
        "Autenticador añadido",
        "Pendiente de reintento",
    ),
    "de": (
        "Geplante Aufgaben",
        "Die geplanten Aufgaben wurden in dieser Installation noch nie ausgeführt",
        "Keine Benachrichtigungen zu prüfen",
        "E-Mail-Benachrichtigungen versenden",
        "In den letzten 30 Minuten wurde keine geplante Aufgabe ausgeführt",
        "1 Benachrichtigung gesendet, 2 Benachrichtigungen erneut zu senden",
        "2 Läufe in Folge",
        "Zu prüfende Benachrichtigungen",
        "Authenticator hinzugefügt",
        "Wartet auf erneuten Versuch",
    ),
    "fr": (
        "Tâches planifiées",
        "Les tâches planifiées n’ont jamais été exécutées",
        "Aucun avis à examiner",
        "Envoyer les avis par e-mail",
        "Aucune tâche planifiée n’a été exécutée au cours des 30 dernières minutes",
        "1 avis envoyé, 2 avis à réessayer",
        "2 exécutions consécutives",
        "Avis à examiner",
        "Authentificateur ajouté",
        "En attente d’un nouvel essai",
    ),
}


@pytest.mark.parametrize("language", EXPECTED)
@override("en")
def test_overview_translates_each_state(
    client, make_user, settings, clinic, clinic_portal, language
):
    title, never, empty, job, stale, counts, failures, attention, event, retry = EXPECTED[language]
    client.force_login(make_user(f"i18n_admin_{language}", "admin"))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    url = reverse(OVERVIEW)
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Language"] == language
    assert title in main(response)
    assert f"<code>{COMMAND}</code>" in main(response)
    assert all(label in page_text(response) for label in (never, empty, job))
    assert response.content.decode().count(title) >= 3  # includes navigation and help
    if language != "en":
        assert EXPECTED["en"][1] not in main(response)

    started = timezone.now() - timedelta(hours=1)
    completed = state(
        "send_notices", started, last_outcome="succeeded", last_counts={"sent": 1, "retrying": 2}
    )
    state(
        "remove_kept_typing",
        started,
        last_outcome="failed",
        last_error="OperationalError",
        consecutive_failures=2,
    )
    waiting = notice(
        clinic,
        clinic_portal,
        status=NoticeStatus.WAITING,
        events=["authenticator_added"],
        attempts=2,
        last_error="SMTPRecipientsRefused",
    )
    correction = notice(
        clinic,
        clinic_portal,
        topic="results.correction",
        status=NoticeStatus.FAILED,
        events=[EVENT],
    )
    notice(
        clinic,
        clinic_portal,
        topic=shipment_notices.TOPIC,
        status=NoticeStatus.FAILED,
        events=[shipment_notices.EVENT],
    )
    response = client.get(url)
    assert {
        "en": "Kit shipment sent",
        "es": "Kits enviados",
        "de": "Kits versandt",
        "fr": "Kits expédiés",
    }[language] in main(response)
    assert {
        "en": "Result corrected",
        "es": "Resultado corregido",
        "de": "Ergebnis korrigiert",
        "fr": "Résultat corrigé",
    }[language] in main(response)
    assert correction.reference not in main(response)
    assert f'aria-label="{attention}"' in main(response)
    assert f"<code>{COMMAND}</code>" in main(response)
    assert all(label in page_text(response) for label in (stale, counts, failures, event, retry))
    assert 'datetime="' in main(response)
    assert "OperationalError" in main(response) and "SMTPRecipientsRefused" in main(response)
    assert waiting.reference not in main(response) and clinic_portal.username not in main(response)
    completed.refresh_from_db()
    waiting.refresh_from_db()
    assert [job.name for job in JOBS] == ["send_notices", "remove_kept_typing"]
    assert set(JobState.objects.values_list("last_outcome", flat=True)) == {"succeeded", "failed"}
    assert completed.last_counts == {"sent": 1, "retrying": 2}
    assert waiting.status == "waiting" and waiting.events == ["authenticator_added"]

    source = json.loads((CONTENT_ROOT / "jobs/overview.json").read_text(encoding="utf-8"))
    if language != "en":
        overlay = CONTENT_ROOT.with_name(f"pages-{language}") / "jobs/overview.json"
        source = read_translation(overlay, source)
    assert source["title"] == title
    for task in source["tasks"]:
        for step in task["steps"]:
            for label in LABEL.findall(step):
                assert label in page_text(response)


@pytest.mark.parametrize("language", EXPECTED)
@override("en")
def test_translated_jobs_route_still_requires_an_administrator(
    client, make_user, settings, language
):
    client.force_login(make_user(f"i18n_analyst_{language}", "analyst"))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    assert client.get(reverse(OVERVIEW)).status_code == 403
