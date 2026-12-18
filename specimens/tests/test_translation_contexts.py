"""Operational labels keep the wording for their own workflow in the combined catalogs."""

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, override, pgettext

from accounts.security_notices import TOPIC
from jobs.models import Notice, NoticeStatus
from results.models import Quality
from specimens import services
from specimens.models import Specimen
from transfers.models import FindingKind, State

from .factories import arrival, manifest

LABELS = {
    "en": {
        "specimen": ("Missing", "Accepted", "Rejected", "On hold"),
        "sponsor": ("Missing", "Accepted", "Rejected"),
        "release_counts": ("Missing", "Accepted", "Rejected"),
        "quality": "On hold",
        "times": ("Recorded", "Recorded by", "Recorded"),
    },
    "es": {
        "specimen": ("Faltante", "Aceptada", "Rechazada", "En retención"),
        "sponsor": ("Sin respuesta", "Aceptado", "Rechazado"),
        "release_counts": ("Sin respuesta", "Aceptadas", "Rechazadas"),
        "quality": "En espera",
        "times": ("Registro", "Registrado por", "Fecha de registro"),
    },
    "de": {
        "specimen": ("Fehlend", "Angenommen", "Abgelehnt", "Gesperrt"),
        "sponsor": ("Fehlende Antwort", "Akzeptiert", "Abgelehnt"),
        "release_counts": ("Fehlende Antworten", "Akzeptiert", "Abgelehnt"),
        "quality": "Zurückgestellt",
        "times": ("Erfasst", "Erfasst von", "Erfasst am"),
    },
    "fr": {
        "specimen": ("Manquant", "Accepté", "Rejeté", "Bloqué"),
        "sponsor": ("Réponse manquante", "Accepté", "Rejeté"),
        "release_counts": ("Sans réponse", "Acceptées", "Rejetées"),
        "quality": "En attente",
        "times": ("Enregistrement", "Enregistré par", "Date d’enregistrement"),
    },
}


@pytest.mark.parametrize("language", LABELS)
def test_specimen_sponsor_and_quality_statuses_have_distinct_translations(language):
    labels = LABELS[language]
    statuses = Specimen.Status
    with override(language):
        assert (
            tuple(
                Specimen(status=status).get_status_display()
                for status in (
                    statuses.MISSING,
                    statuses.ACCEPTED,
                    statuses.REJECTED,
                    statuses.HELD,
                )
            )
            == labels["specimen"]
        )
        assert (
            tuple(
                str(status.label)
                for status in (FindingKind.MISSING, State.ACCEPTED, State.REJECTED)
            )
            == labels["sponsor"]
        )
        assert (
            tuple(pgettext("release count", text) for text in ("Missing", "Accepted", "Rejected"))
            == labels["release_counts"]
        )
        assert str(Quality.HOLD.label) == labels["quality"]
        assert gettext("On hold") == labels["quality"]  # Transfer checklist


@pytest.mark.django_db
@pytest.mark.parametrize("language", LABELS)
def test_staff_and_site_dispatch_timestamps_keep_their_own_labels(
    client, settings, receiver, visit, site_user, account, language
):
    dispatch, recorder, notice = LABELS[language]["times"]
    _, _, rejected, _ = LABELS[language]["specimen"]
    services.dispatch(actor=receiver, **manifest(visit))
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    client.force_login(receiver)

    response = client.get(reverse("reconcile-visit", args=[visit.pk]))
    assert response.status_code == 200
    reconciliation = response.content.decode()
    assert f"<dt>{dispatch}</dt>" in reconciliation
    assert f"<dt>{recorder}</dt>" in reconciliation

    item = visit.specimens.get(requirement__test_code="MX1")
    services.receive(
        actor=receiver,
        **{
            **arrival(item),
            "decision": Specimen.Status.HELD,
            "conditions": ["clotted"],
            "reason": "EX-HOLD",
        },
    )
    issue = item.discrepancies.get()
    services.resolve_query(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="EX-REVIEW",
    )
    response = client.get(reverse("specimen-detail", args=[item.pk]))
    assert response.status_code == 200
    detail = response.content.decode()
    assert detail.count(f"{rejected}</span>") >= 2  # page status and rejection notice
    assert f'<th scope="col">{recorder}</th>' in detail

    client.force_login(site_user)
    response = client.get(reverse("portal-manifest", args=[visit.pk]))
    assert response.status_code == 200
    assert f"<dt>{dispatch}</dt>" in response.content.decode()

    admin = account("i18n-jobs-admin", "admin")
    Notice.objects.create(
        topic=TOPIC,
        recipient=admin,
        object_id=admin.pk,
        reference="EX-NOTICE",
        events=["authenticator_added"],
        next_attempt_at=timezone.now(),
        status=NoticeStatus.WAITING,
        attempts=1,
    )
    client.force_login(admin)
    response = client.get(reverse("jobs:overview"))
    assert response.status_code == 200
    assert f'<th scope="col">{notice}</th>' in response.content.decode()
