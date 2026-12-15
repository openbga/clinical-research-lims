"""Shared labels use the request language while submitted and displayed values stay literal."""

import json
from datetime import UTC, datetime

import pytest
from django import forms
from django.core.paginator import Paginator
from django.template import Context, Template
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.html import escape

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
