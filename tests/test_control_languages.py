"""Shared labels use the request language while submitted and displayed values stay literal."""

import json
import re
from datetime import UTC, datetime

import pytest
from django import forms
from django.core.paginator import Paginator
from django.template import Context, Template
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from django.utils.html import escape

from core.templatetags.ui import control_messages
from core.widgets import ListOrOtherField


class ExampleForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=4)
    name = forms.CharField()
    note = forms.CharField()
    location = ListOrOtherField(options=["Example"])
    file = forms.FileField(required=False)


@pytest.mark.parametrize(
    ("code", "summary", "other", "file", "save", "history"),
    [
        ("es", "Revise los campos", "Otro valor", "Elegir archivo", "Guardar cambios", "Historial"),
        (
            "de",
            "Prüfen Sie die unten markierten Felder",
            "Anderer Wert",
            "Datei auswählen",
            "Änderungen speichern",
            "Verlauf",
        ),
        (
            "fr",
            "Vérifiez les champs",
            "Autre valeur",
            "Choisir un fichier",
            "Enregistrer les modifications",
            "Historique",
        ),
    ],
)
def test_translated_form_preserves_exact_input_and_history_anchor(
    code, summary, other, file, save, history
):
    raw = 'Cancel <b>%(marker)s</b> & "Name"'
    with translation.override(code):
        form = ExampleForm({"amount": "1234.5000", "name": raw})
        html = Template(
            '{% load ui %}{% form_page form=form cancel_url="/" %}{% endform_page %}'
            "{% history_panel %}{% endhistory_panel %}"
        ).render(Context({"form": form, "csrf_token": "example"}))
        assert set(form.errors) == {"location", "note"}
    assert summary in html and file in html and save in html
    assert f'aria-label="{other}"' in html
    assert f'value="{escape(raw)}"' in html and 'value="1234.5000"' in html
    assert f'id="history-heading">{history}</h2>' in html
    assert 'data-vr-form-cancel href="/"' in html


@pytest.mark.parametrize(
    ("code", "filters", "active", "page", "error"),
    [
        (
            "es",
            "Filtrar y ordenar",
            "filtros activos",
            "Página 2 de 3",
            "No se pueden aplicar estos filtros",
        ),
        (
            "de",
            "Filtern und sortieren",
            "aktive Filter",
            "Seite 2 von 3",
            "Diese Filter können nicht angewendet werden",
        ),
        (
            "fr",
            "Filtrer et trier",
            "filtres actifs",
            "Page 2 sur 3",
            "Ces filtres ne peuvent pas être appliqués",
        ),
    ],
)
def test_translated_grid_does_not_rewrite_queries(rf, code, filters, active, page, error):
    text = "Save changes <example>"
    request = rf.get("/items/", {"q": text, "page": 2, "sort": "-name"})
    context = {
        "request": request,
        "filter_form": forms.Form(),
        "active_filters": [{"name": "name", "label": "Demo", "value": text, "remove_url": "?"}],
        "q": text,
        "page_obj": Paginator(range(52), 25).page(2),
    }
    with translation.override(code):
        html = Template(
            '{% load ui %}{% grid_toolbar label="Demo" grid="common.items" %}'
            "{% pagination filtered=True %}"
            "{% list_results invalid=True %}{% endlist_results %}"
        ).render(Context(context))
    assert filters in html and active in html and error in html
    assert page in html and "<strong>26–50</strong>" in html
    assert 'data-vr-columns-for="common.items"' in html
    assert 'name="sort" value="-name"' in html
    assert 'href="?q=Save+changes+%3Cexample%3E&amp;page=3&amp;sort=-name"' in html
    assert text not in html and escape(text) in html


@pytest.mark.parametrize(
    ("code", "cancel", "calendar", "restored", "discard"),
    [
        ("es", "Cancelar", "Mes anterior", "Datos restaurados", "Descartar"),
        ("de", "Abbrechen", "Vorheriger Monat", "Eingaben wiederhergestellt", "Verwerfen"),
        ("fr", "Annuler", "Mois précédent", "Saisies restaurées", "Ignorer"),
    ],
)
def test_browser_messages_and_restored_form_use_active_language(
    code, cancel, calendar, restored, discard
):
    kept = {
        "restored": True,
        "changed": "unknown",
        "ended_at": datetime(2026, 11, 3, 15, 4, tzinfo=UTC),
        "discard_url": "/example/",
    }
    with translation.override(code):
        html = render_to_string("includes/kept_notice.html", {"kept": kept})
        data = Template(
            '{% load ui %}{% control_messages as labels %}{{ labels|json_script:"labels" }}'
        ).render(Context())
    assert restored in html and discard in html and "data-vr-kept-discard" in html
    assert '<time datetime="2026-11-03T' in html
    assert data.startswith('<script id="labels" type="application/json">')
    labels = json.loads(data.split(">", 1)[1].removesuffix("</script>"))
    assert labels["cancel"] == cancel
    assert labels["calendar"]["arrowPrev"]["month"] == calendar
    assert "%(format)s" in labels["dateTimeError"]
    assert "Your input was kept" not in labels["formFailed"]


@pytest.mark.parametrize(
    ("code", "prefix"), [("en", "Error:"), ("es", "Error:"), ("de", "Fehler:"), ("fr", "Erreur :")]
)
def test_error_prefix_for_grid_search_and_form_fields(code, prefix):
    class RequiredForm(forms.Form):
        text = forms.CharField()
        confirm = forms.BooleanField()
        choice = forms.MultipleChoiceField(
            choices=[("one", "1")], widget=forms.CheckboxSelectMultiple
        )

    with translation.override(code):
        form = RequiredForm({})
        html = Template(
            '{% load ui %}{% grid_search errors=errors id="directory-search" %}'
            "{% for field in form %}{{ field.as_field_group }}{% endfor %}"
        ).render(Context({"errors": ["<Example>"], "form": form}))
    assert f"<li>{prefix} &lt;Example&gt;</li>" in html
    assert html.count(f'<span class="vr-error-label">{prefix} </span>') == 3
    for field_id in ("directory-search", "id_text", "id_confirm", "id_choice"):
        assert f'aria-describedby="{field_id}_error"' in html
        assert html.count(f'id="{field_id}_error"') == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("code", "nav", "primary", "remove_email", "remove_file"),
    [
        ("en", "Primary", "Primary", "Remove", "Remove"),
        ("es", "Principal", "Principal", "Eliminar", "Quitar"),
        ("de", "Hauptnavigation", "Primär", "Entfernen", "Entfernen"),
        ("fr", "Navigation principale", "Principale", "Enlever", "Retirer"),
    ],
)
def test_shared_control_translations_are_scoped_away_from_email_actions(
    client, staff, code, nav, primary, remove_email, remove_file
):
    from allauth.account.models import EmailAddress

    user = staff("example-mail", "analyst")
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    client.force_login(user)
    page = client.get(reverse("account_email"), HTTP_ACCEPT_LANGUAGE=code)
    assert page.status_code == 200
    html = page.content.decode()
    assert re.search(rf'<nav [^>]*id="vr-nav"[^>]*aria-label="{nav}"', html)
    assert re.search(rf'<span class="vr-status"[^>]*>\s*{primary}\s*</span>', html)
    assert re.search(rf'<button [^>]*name="action_remove"[^>]*>\s*{remove_email}\s*</button>', html)
    with translation.override(code):
        assert control_messages()["remove"] == remove_file


@pytest.mark.django_db
def test_spanish_menu_and_setup_instructions_match_the_account_heading(client, staff):
    user = staff("example-mfa", "analyst")
    client.force_login(user)
    page = client.get(reverse("mfa_index"), HTTP_ACCEPT_LANGUAGE="es")
    assert page.status_code == 200
    html = page.content.decode()
    heading = "Autenticación de doble factor"
    assert re.search(rf"<h1[^>]*>\s*{heading}\s*</h1>", html)
    assert f"{heading}</a>" in html
    with translation.override("es"):
        for state in ("unused", "used up"):
            setup = render_to_string(
                "accounts/second_factor_required.html",
                {"user": user, "codes": state},
                request=page.wsgi_request,
            )
            assert f"«{heading}»" in setup
