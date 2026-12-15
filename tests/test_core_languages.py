import re
from datetime import date
from html import unescape

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone, translation

from clients.forms import ContactForm
from clients.models import ClientContact
from core.forms import StaffChoiceField
from core.grids import GridRequest, PageSizeForm
from core.management.commands.seed_demo import ACCOUNTS_ANNOUNCEMENT
from core.models import Announcement, AuditEvent, Lab, LabCertificate
from core.security_settings import Fact, duration_text

RELEASE_NOTE = {
    "es": (
        "Revisar cada resultado antes de liberarlo",
        "La importación admite hasta 100 filas",
        "Ir a Resultados",
    ),
    "de": (
        "Jedes Ergebnis vor der Freigabe prüfen",
        "Der Import verarbeitet bis zu 100 Zeilen",
        "Zu „Ergebnisse“",
    ),
    "fr": (
        "Vérifier chaque résultat avant sa libération",
        "L’importation accepte jusqu’à 100 lignes",
        "Aller à « Résultats »",
    ),
}

LANGUAGES = (
    (
        "es",
        "Panel de control",
        "Inicio",
        "Visitas del estudio",
        "Otro…",
        "Describa el valor tras elegir «Otro».",
        "Cuenta de demostración",
        "Supervisor del laboratorio",
        "Configuración de seguridad",
        "1 hora",
        "2 horas",
        "Filas por página",
        "Tamaño de página no válido. Elija 25, 50 o 100.",
    ),
    (
        "de",
        "Übersicht",
        "Startseite",
        "Studienvisiten",
        "Andere…",
        "Beschreiben Sie den Wert, nachdem Sie „Andere“ ausgewählt haben.",
        "Demokonto",
        "Laboraufsicht",
        "Sicherheitseinstellungen",
        "1 Stunde",
        "2 Stunden",
        "Zeilen pro Seite",
        "Ungültige Seitengröße. Wählen Sie 25, 50 oder 100.",
    ),
    (
        "fr",
        "Tableau de bord",
        "Accueil",
        "Visites d’étude",
        "Autre…",
        "Décrivez la valeur après avoir choisi « Autre ».",
        "Compte de démonstration",
        "Responsable de la supervision du laboratoire",
        "Paramètres de sécurité",
        "1 heure",
        "2 heures",
        "Lignes par page",
        "Taille de page invalide. Choisissez 25, 50 ou 100.",
    ),
)


@pytest.mark.django_db
def test_core_text_uses_each_requests_language(client, staff, client_org, portal_user):
    user = staff("example-language-admin", "admin")
    Announcement.objects.create(
        title=ACCOUNTS_ANNOUNCEMENT,
        body="Public demonstration with synthetic data.\n**demo_supervisor**: Synthetic role\n"
        "Password for each: synthetic-example-value",
        show_on_sign_in=True,
        starts_at=timezone.now(),
    )
    add_url = reverse("clients:contact-create", args=[client_org.pk])
    for (
        code,
        dashboard,
        home,
        visits,
        other,
        error,
        picker,
        supervisor,
        security,
        hour,
        hours,
        rows,
        bad_size,
    ) in LANGUAGES:
        client.logout()
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
        login = client.get(reverse("account_login")).content.decode()
        assert picker in login
        assert re.search(rf'value="demo_supervisor"[^>]*>\s*{supervisor}\s*</option>', login)
        assert "Synthetic role" in login

        client.force_login(user)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
        page = client.get(reverse("dashboard")).content.decode()
        assert dashboard in page and security in page
        security_page = client.get(reverse("security-settings")).content.decode()
        assert re.search(rf"<h1[^>]*>\s*{security}\s*</h1>", security_page)
        with translation.override(code):
            assert str(StaffChoiceField().empty_label) != "Not assigned"
            choices = ContactForm(client=client_org).fields["role"].widget.choices
            assert str(choices[-1][1]) == other
            assert str(choices[0][1]) != "Not recorded"
            assert str(PageSizeForm().fields["per_page"].label) == rows
            assert [duration_text(3600), duration_text(7200)] == [hour, hours]
            with pytest.raises(ValueError) as exc:
                GridRequest.parse({"per_page": "26"}, {}, "name")
            assert str(exc.value) == bad_size

        release_notes = unescape(client.get(reverse("whats-new")).content.decode())
        for phrase in RELEASE_NOTE[code]:
            assert phrase in release_notes

        data = {
            "name": f"Synthetic contact {code}",
            "email": f"localized-{code}@example.invalid",
            "role": "__other__",
        }
        invalid = client.post(add_url, data)
        assert invalid.status_code == 200
        assert error in invalid.context["form"].errors["role"]
        custom_role = f"Lab-defined role · {code}"
        saved = client.post(add_url, {**data, "role_other": custom_role})
        assert saved.status_code == 302
        contact = ClientContact.objects.get(email=data["email"])
        assert contact.role == custom_role
        edit_url = reverse("clients:contact-edit", args=[client_org.pk, contact.pk])
        edit = client.get(edit_url).content.decode()
        assert f'value="{custom_role}"' in edit

        client.force_login(portal_user(client_org, name=f"example-portal-{code}"))
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
        portal = client.get(reverse("portal:home")).content.decode()
        assert f">{home}</a>" in portal
        assert f">{visits}</a>" in portal


@pytest.mark.django_db
def test_configuration_record_constraints_use_current_locale():
    now = timezone.now()
    announcement = Announcement(starts_at=now, ends_at=now)
    certificate = LabCertificate(valid_from=date(2026, 12, 16), valid_until=date(2026, 12, 15))
    messages = {
        "es": (
            "Elija al menos un lugar donde mostrar el anuncio.",
            "La fecha de fin debe ser posterior a la de inicio.",
            "La fecha de fin de validez no puede ser anterior a la de inicio.",
        ),
        "de": (
            "Wählen Sie mindestens einen Ort für die Mitteilung aus.",
            "Das Anzeigeende muss nach dem Anzeigebeginn liegen.",
            "Das Ende der Gültigkeit darf nicht vor ihrem Beginn liegen.",
        ),
        "fr": (
            "Choisissez au moins un emplacement pour cette annonce.",
            "La fin d’affichage doit être postérieure au début d’affichage.",
            "La date de fin de validité ne peut pas précéder la date de début.",
        ),
    }
    for code, (audience_error, time_error, date_error) in messages.items():
        with translation.override(code):
            with pytest.raises(ValidationError) as announcement_errors:
                announcement.validate_constraints()
            assert announcement_errors.value.messages == [audience_error, time_error]
            with pytest.raises(ValidationError) as certificate_errors:
                certificate.validate_constraints()
            assert certificate_errors.value.messages == [date_error]


def test_settings_fact_source_label_returns_text_in_the_active_language():
    fact = Fact(
        key="second-factor", label="Second sign-in factor", value="Optional", source="second-factor"
    )
    labels = {
        "en": "Second sign-in factor, above",
        "es": "Segundo factor de inicio de sesión, arriba",
        "de": "Zweiter Anmeldefaktor, siehe oben",
        "fr": "Second facteur de connexion, ci-dessus",
    }
    for code, expected in labels.items():
        with translation.override(code):
            label = fact.source_label
            assert label in f"({expected})"
            assert " ".join([label, "—"]) == f"{expected} —"


@pytest.mark.django_db
def test_security_dialog_headings_success_and_history_are_localized(client, staff):
    Lab.objects.create(name="Example Reference Laboratory")
    client.force_login(staff("example-dialog-admin", "admin"))
    routes = (
        ("lab-contact-edit", "security"),
        ("lab-contact-edit", "privacy"),
        ("lab-contact-edit", "director"),
        ("session-limits-edit", "staff"),
        ("session-limits-edit", "portal"),
    )
    languages = {
        "es": (
            (
                "Editar contacto de seguridad",
                "Editar contacto de privacidad",
                "Editar dirección del laboratorio",
                "Editar límites de sesión del personal",
                "Editar límites de sesión del portal de clientes",
            ),
            "Se guardó el contacto: Contacto de seguridad.",
            "Example Security Office, borrado",
        ),
        "de": (
            (
                "Sicherheitskontakt bearbeiten",
                "Datenschutzkontakt bearbeiten",
                "Laborleitung bearbeiten",
                "Sitzungsgrenzen für Mitarbeitende bearbeiten",
                "Sitzungsgrenzen für das Kundenportal bearbeiten",
            ),
            "Sicherheitskontakt wurde gespeichert.",
            "Example Security Office, gelöscht",
        ),
        "fr": (
            (
                "Modifier le contact de sécurité",
                "Modifier le contact de confidentialité",
                "Modifier la direction du laboratoire",
                "Modifier les limites de session du personnel",
                "Modifier les limites de session du portail client",
            ),
            "Contact enregistré : Contact de sécurité.",
            "Example Security Office, effacé",
        ),
    }
    for index, (code, (headings, success, cleared)) in enumerate(languages.items()):
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = code
        for (route, argument), expected in zip(routes, headings, strict=True):
            dialog = client.get(reverse(route, args=[argument]), HTTP_X_VR_FORM="1")
            assert dialog.status_code == 200
            assert expected in dialog.content.decode()

        url = reverse("lab-contact-edit", args=["security"]) + "?from=security"
        entered_name = "Example Security Office"
        reason = "Synthetic history reason."
        saved = client.post(
            url,
            {"name": entered_name, "reason": reason, "expected_revision": index * 2},
            follow=True,
        )
        assert success in saved.content.decode()
        cleared_response = client.post(
            url, {"name": "", "reason": reason, "expected_revision": index * 2 + 1}, follow=True
        )
        assert cleared in cleared_response.content.decode()
        history = AuditEvent.objects.filter(action="lab.contact_changed").latest("occurred_at")
        assert history.reason == reason
        assert history.before["name"] == entered_name
        assert history.after["kind"] == "security"
