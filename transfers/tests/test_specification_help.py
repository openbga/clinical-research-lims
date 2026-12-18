"""Keep the sponsor specification help aligned with its localized controls."""

import json
import re

import pytest
from django.utils.translation import gettext, override

from core.page_docs import CONTENT_ROOT, LABEL, read_translation
from transfers.forms import SpecificationForm

MEANINGS = {
    "en": {
        "release": ("identifier of this released result",),
        "revision": ("revision of this test request’s released result",),
        "released_at": ("time the reviewer released the result, in UTC",),
        "change": ("first handoff for this test request", "whole delivered file"),
        "prior_batch": ("recorded handoff for this same test request", "Blank for a first"),
    },
    "de": {
        "release": ("Kennung des freigegebenen Ergebnisses",),
        "revision": ("Revision des freigegebenen Ergebnisses für diesen Testauftrag",),
        "released_at": ("Freigabe durch die prüfende Person, in UTC",),
        "change": ("erste Übergabe zu diesem Testauftrag", "gesamte gelieferte Datei"),
        "prior_batch": ("erfasster Übergabe für denselben Testauftrag", "Feld leer"),
    },
    "es": {
        "release": ("identificador de este resultado liberado",),
        "revision": ("Revisión del resultado liberado de esta solicitud de prueba",),
        "released_at": ("fecha y hora en que el revisor liberó el resultado, en UTC",),
        "change": ("primera entrega de esta solicitud de prueba", "todo el archivo entregado"),
        "prior_batch": ("entrega registrada para esta misma solicitud de prueba", "en blanco"),
    },
    "fr": {
        "release": ("Identifiant de la libération de ce résultat",),
        "revision": ("Révision du résultat libéré pour cette demande d’analyse",),
        "released_at": ("Date et heure auxquelles le résultat a été libéré après vérification",),
        "change": ("première remise pour cette demande d’analyse", "rejet du fichier entier"),
        "prior_batch": ("remise enregistrée pour cette même demande d’analyse", "champ est vide"),
    },
}


@pytest.mark.parametrize("language", MEANINGS)
def test_specification_help_matches_fields_and_delivery_lineage(language):
    path = CONTENT_ROOT / "transfers" / "specification.json"
    guide = json.loads(path.read_text(encoding="utf-8"))
    if language != "en":
        overlay = CONTENT_ROOT.with_name(f"pages-{language}") / path.relative_to(CONTENT_ROOT)
        guide = read_translation(overlay, guide)

    with override(language):
        form = SpecificationForm(None, current=None, codes=["MX1"])
        (test_codes, _), required, optional, _ = form.groups
        items = []
        for title, fields in (required, optional):
            section = next(section for section in guide["sections"] if section["title"] == title)
            assert [item["label"] for item in section["items"]] == [
                str(form[name].label) for name, _ in fields
            ]
            items.extend(section["items"])
        assert all(form.fields[name].required for name, _ in required[1])
        assert all(not form.fields[name].required for name, _ in optional[1])
        labels = [
            str(test_codes),
            str(required[0]),
            str(form["reason"].label),
            gettext("Save specification"),
        ]
        assert [
            chip
            for task in guide["tasks"]
            for step in task["steps"]
            for chip in LABEL.findall(step)
        ] == [
            *labels,
            str(optional[0]),
            *labels[-2:],
        ]

        descriptions = {item["label"]: item["description"] for item in items}
        for key, fragments in MEANINGS[language].items():
            label = str(form[form.fields_by_key[key]].label)
            for fragment in fragments:
                assert fragment in descriptions[label], label

        delivery_codes = re.compile(r"\b(?:NEW|REISSUE|CORRECTION)\b")
        delivery_type = str(form[form.fields_by_key["change"]].label)
        assert {
            label: delivery_codes.findall(description)
            for label, description in descriptions.items()
            if delivery_codes.search(description)
        } == {delivery_type: ["NEW", "REISSUE", "CORRECTION"]}
