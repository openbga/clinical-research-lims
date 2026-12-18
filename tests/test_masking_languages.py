"""Result masking changes what each account can see in every interface language."""

from datetime import date
from html import unescape
from secrets import token_urlsafe

import pytest
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone, translation

from accounts.confirmation import PASSWORD_FIELD
from accounts.models import User
from accounts.roles import CAPABILITIES, MASKING_CAPABILITY
from results.services import submit_result
from specimens.tests.factories import make_specimen
from studies.models import ProtectedTest
from studies.tests.factories import make_visit

LABELS = {
    "es": {
        "masking": "Enmascaramiento de resultados",
        "capability": "Puede gestionar el enmascaramiento de resultados del estudio",
        "protect": "Proteger prueba",
        "grant": "Conceder acceso",
        "revoke": "Revocar acceso",
        "permanent": "Protección permanente",
        "study_wide": "Acceso a nivel de estudio",
        "password": "Su contraseña",
        "required": "Este campo es obligatorio.",
        "saved": "Se guardaron los cambios.",
        "stale": "Decisión sin guardar",
        "review_settings": "Revisar la configuración actual",
        "protected": "1 prueba protegida",
        "two_protected": "2 pruebas protegidas",
        "active": "1 autorización activa",
        "no_grants": "No hay autorizaciones activas",
        "history": "Historial de decisiones",
        "history_protect": "Prueba protegida",
        "history_grant": "Acceso a resultados concedido",
        "history_revoke": "Acceso a resultados revocado",
        "masked": "Enmascarado",
        "masked_notice": "Puede consultar el estado de esta prueba.",
        "deny": "Acceso denegado",
        "missing": "Página no encontrada",
        "instrument_empty": "No hay estudios disponibles para archivos de instrumentos",
        "instrument_ready": "Aún no hay recibos de instrumentos",
        "transfer_empty": "No hay estudios disponibles para la transferencia",
        "transfer_queue": "Configuración de transferencias",
        "review_queue": "Pendiente de revisión independiente",
    },
    "de": {
        "masking": "Ergebnismaskierung",
        "capability": "Darf die Ergebnismaskierung einer Studie verwalten",
        "protect": "Test schützen",
        "grant": "Zugriff gewähren",
        "revoke": "Zugriff widerrufen",
        "permanent": "Dauerhafter Schutz",
        "study_wide": "Studienweiter Zugriff",
        "password": "Ihr Passwort",
        "required": "Dieses Feld ist zwingend erforderlich.",
        "saved": "Die Änderungen wurden gespeichert.",
        "stale": "Entscheidung nicht gespeichert",
        "review_settings": "Aktuelle Einstellungen prüfen",
        "protected": "1 geschützter Test",
        "two_protected": "2 geschützte Tests",
        "active": "1 aktive Zugriffsfreigabe",
        "no_grants": "Keine aktiven Zugriffsfreigaben",
        "history": "Entscheidungsverlauf",
        "history_protect": "Test geschützt",
        "history_grant": "Zugriff auf Ergebnisse gewährt",
        "history_revoke": "Zugriff auf Ergebnisse widerrufen",
        "masked": "Maskiert",
        "masked_notice": "Sie können den Status dieses Tests einsehen.",
        "deny": "Zugriff verweigert",
        "missing": "Seite nicht gefunden",
        "instrument_empty": "Keine Studien für Gerätedateien verfügbar",
        "instrument_ready": "Noch keine Gerätebelege",
        "transfer_empty": "Keine Studien für den Transfer verfügbar",
        "transfer_queue": "Transfer einrichten",
        "review_queue": "Unabhängige Prüfung ausstehend",
    },
    "fr": {
        "masking": "Masquage des résultats",
        "capability": "Peut gérer le masquage des résultats d’une étude",
        "protect": "Protéger l’analyse",
        "grant": "Accorder l’accès",
        "revoke": "Révoquer l’accès",
        "permanent": "Protection permanente",
        "study_wide": "Accès à l’échelle de l’étude",
        "password": "Votre mot de passe",
        "required": "Ce champ est obligatoire.",
        "saved": "Les modifications ont été enregistrées.",
        "stale": "Décision non enregistrée",
        "review_settings": "Vérifier les paramètres actuels",
        "protected": "1 analyse protégée",
        "two_protected": "2 analyses protégées",
        "active": "1 autorisation active",
        "no_grants": "Aucune autorisation active",
        "history": "Historique des décisions",
        "history_protect": "Analyse protégée",
        "history_grant": "Accès aux résultats accordé",
        "history_revoke": "Accès aux résultats révoqué",
        "masked": "Masqué",
        "masked_notice": "Vous pouvez consulter le statut de cette analyse.",
        "deny": "Accès refusé",
        "missing": "Page introuvable",
        "instrument_empty": "Aucune étude disponible pour les fichiers d’instrument",
        "instrument_ready": "Aucun reçu d’instrument pour le moment",
        "transfer_empty": "Aucune étude disponible pour un transfert",
        "transfer_queue": "Configuration des transferts",
        "review_queue": "En attente d’une vérification indépendante",
    },
}


def _body(response, language, status=200):
    assert response.status_code == status
    assert response["Content-Language"] == language
    assert "no-store" in response["Cache-Control"]
    return unescape(response.content.decode())


def _csrf(client):
    return {"csrfmiddlewaretoken": client.cookies[settings.CSRF_COOKIE_NAME].value}


def _choose_language(browser, language, destination):
    browser.get(destination, HTTP_ACCEPT_LANGUAGE="en")
    choose = reverse("set-language")
    data = {"language": language, "next": destination}
    assert browser.get(choose).status_code == 405
    assert browser.post(choose, data).status_code == 403
    assert settings.LANGUAGE_COOKIE_NAME not in browser.cookies
    response = browser.post(choose, {**data, **_csrf(browser)})
    assert response.status_code == 302 and response.url == destination
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME]["httponly"]
    assert "no-store" in response["Cache-Control"]
    return _body(browser.get(destination, HTTP_ACCEPT_LANGUAGE="en"), language)


def _post_decision(browser, change, form_page, **data):
    return browser.post(
        change,
        {"token": form_page.context["form"]["token"].value(), **_csrf(browser), **data},
    )


@pytest.mark.django_db
@pytest.mark.confirmation
@pytest.mark.parametrize("language", LABELS)
def test_study_masking_controls_and_visibility_in_each_language(language, staff):
    labels = LABELS[language]
    manager_secret = token_urlsafe(24)
    manager = User.objects.create_user(
        "mask-language-manager", "mask-language-manager@example.invalid", manager_secret
    )
    manager.groups.add(Group.objects.get_or_create(name="study_manager")[0])
    manager.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=MASKING_CAPABILITY)
    )
    reader = staff("mask-language-reader", "supervisor")
    entrant = staff("mask-language-entrant", "analyst")
    visit = make_visit(manager, reader, entrant, code="TRIAL-007", scheduled_on=date(2026, 3, 4))
    study = visit.participant.study
    first, second = visit.requirements().order_by("test_code")
    specimen = make_specimen(visit, requirement=first, barcode="MX-0007")
    reason = "Synthetic masking check."
    result = submit_result(
        actor=entrant,
        specimen_id=specimen.pk,
        value="18.50070",
        qc="pass",
        expected_revision=0,
    )

    management = reverse("study-masking", args=[study.pk])
    protect = reverse("study-masking-protect", args=[study.pk, first.pk])
    grant = reverse("study-masking-grant", args=[study.pk, reader.pk])
    revoke = reverse("study-masking-revoke", args=[study.pk, reader.pk])
    manager_browser = Client(enforce_csrf_checks=True)
    manager_browser.force_login(manager)
    page = _choose_language(manager_browser, language, management)
    for key in ("masking", "protect", "grant", "history"):
        assert labels[key] in page
    assert study.code in page and first.test_code in page and reader.username in page
    with translation.override(language):
        assert translation.gettext(CAPABILITIES[MASKING_CAPABILITY]) == labels["capability"]

    proposal = manager_browser.get(protect)
    page = _body(proposal, language)
    for key in ("protect", "permanent", "password"):
        assert labels[key] in page
    assert study.code in page and first.test_code in page
    invalid = _post_decision(manager_browser, protect, proposal, **{PASSWORD_FIELD: manager_secret})
    assert labels["required"] in _body(invalid, language)
    assert not ProtectedTest.objects.filter(study=study).exists()
    change = _post_decision(manager_browser, protect, proposal, reason=reason)
    assert change.status_code == 302 and change.url == management
    overview = _body(manager_browser.get(management), language)
    for key in ("saved", "protected", "no_grants", "history_protect"):
        assert labels[key] in overview
    saved = ProtectedTest.objects.get(study=study)
    assert saved.test_code == first.test_code and saved.reason == reason
    timestamp = timezone.localtime(saved.recorded_at).strftime("%Y-%m-%d %H:%M")
    assert f">{timestamp}</time>" in overview

    reader_browser = Client(enforce_csrf_checks=True)
    reader_browser.force_login(reader)
    status_url = reverse("result-detail", args=[specimen.pk])
    masked = _choose_language(reader_browser, language, status_url)
    assert labels["masked"] in masked and labels["masked_notice"] in masked
    assert all(value in masked for value in (study.code, first.test_code, specimen.barcode))
    assert result.value not in masked
    worklist = _body(reader_browser.get(reverse("result-list")), language)
    assert labels["masked"] in worklist and specimen.barcode in worklist
    assert result.value not in worklist
    for path in (reverse("result-review", args=[specimen.pk]), management):
        refusal = _body(reader_browser.get(path), language, status=403)
        assert labels["deny"] in refusal and result.value not in refusal
    files = _body(reader_browser.get(reverse("instrument-list")), language)
    assert labels["instrument_empty"] in files
    transfer = reverse("transfer-study", args=[study.pk])
    assert labels["transfer_empty"] in _body(reader_browser.get(reverse("transfer-list")), language)
    assert labels["missing"] in _body(reader_browser.get(transfer), language, status=404)
    _check_dashboard(reader_browser, language, transfers=0)

    proposal = manager_browser.get(grant)
    page = _body(proposal, language)
    assert labels["study_wide"] in page and reader.username in page and study.code in page
    change = _post_decision(manager_browser, grant, proposal, reason=reason)
    assert change.status_code == 302 and change.url == management
    stale = _post_decision(manager_browser, grant, proposal, reason=reason)
    page = _body(stale, language)
    assert labels["stale"] in page and labels["review_settings"] in page
    assert "form" not in stale.context
    overview = _body(manager_browser.get(management), language)
    for key in ("active", "history_grant", "revoke"):
        assert labels[key] in overview

    unmasked = _body(reader_browser.get(status_url), language)
    assert result.value in unmasked and labels["masked_notice"] not in unmasked
    assert labels["instrument_ready"] in _body(
        reader_browser.get(reverse("instrument-list")), language
    )
    assert study.code in _body(reader_browser.get(transfer), language)
    _check_dashboard(reader_browser, language, transfers=1)

    protect_second = reverse("study-masking-protect", args=[study.pk, second.pk])
    change = _post_decision(
        manager_browser, protect_second, manager_browser.get(protect_second), reason=reason
    )
    assert change.status_code == 302 and change.url == management
    page = _body(manager_browser.get(management), language)
    assert labels["two_protected"] in page and second.test_code in page

    change = _post_decision(manager_browser, revoke, manager_browser.get(revoke), reason=reason)
    assert change.status_code == 302 and change.url == management
    overview = _body(manager_browser.get(management), language)
    assert labels["history_revoke"] in overview and labels["no_grants"] in overview
    masked = _body(reader_browser.get(status_url), language)
    assert labels["masked"] in masked and result.value not in masked
    _check_dashboard(reader_browser, language, transfers=0)


def _check_dashboard(browser, language, *, transfers):
    response = browser.get(reverse("dashboard"))
    html = _body(response, language)
    queues = {queue["label"]: queue for queue in response.context["queues"]}
    labels = LABELS[language]
    assert queues[labels["review_queue"]]["count"] == 1
    assert queues[labels["transfer_queue"]]["count"] == transfers
    assert labels["review_queue"] in html and labels["transfer_queue"] in html
    assert '<time datetime="2026-03-04">2026-03-04</time>' in html
