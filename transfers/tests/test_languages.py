"""Transfer text follows the request language while stored and exchanged values stay literal."""

from hashlib import sha256

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from results.tests.factories import release_result
from specimens import services as receiving
from specimens.tests.factories import arrival, manifest
from studies.tests.closeout_helpers import lock, sheet
from studies.tests.factories import make_visit
from transfers.layout import DEFAULT_HEADERS, OPTIONAL_FIELDS, csv_bytes
from transfers.models import Acknowledgement, Specification, State, Transfer
from transfers.selectors import preview
from transfers.services import prepare, record_step

from .conftest import staff

LANGUAGES = {
    "en": (
        "New specification",
        "Sponsor code for MX1",
        "1 row",
        "Use accepted or rejected on line 2.",
        "Transfer archive",
        "No studies assigned",
        "None",
        "Unknown",
        "Study code, title or sponsor",
        "No studies match these filters",
        "Follow-up",
    ),
    "es": (
        "Nueva especificación",
        "Código del patrocinador para MX1",
        "1 fila",
        "Use accepted o rejected en la línea 2.",
        "Archivo de transferencias",
        "No hay estudios asignados",
        "Ninguno",
        "Desconocida",
        "Código, título o patrocinador del estudio",
        "Ningún estudio coincide con estos filtros",
        "Seguimiento",
    ),
    "de": (
        "Neue Spezifikation",
        "Sponsorcode für MX1",
        "1 Zeile",
        "Verwenden Sie in Zeile 2 accepted oder rejected.",
        "Transferarchiv",
        "Keine Studien zugewiesen",
        "Keine",
        "Unbekannt",
        "Studiencode, Titel oder Sponsor",
        "Keine Studien entsprechen diesen Filtern",
        "Klärung",
    ),
    "fr": (
        "Nouvelle spécification",
        "Code du promoteur pour MX1",
        "1 ligne",
        "Utilisez accepted ou rejected à la ligne 2.",
        "Archives des transferts",
        "Aucune étude attribuée",
        "Aucun",
        "Inconnue",
        "Code, titre ou promoteur de l’étude",
        "Aucune étude ne correspond à ces filtres",
        "Suivi",
    ),
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.django_db
def test_localized_forms_and_locked_archive_keep_values_and_scope(language):
    manager, analyst, reviewer, supervisor = (
        staff(role) for role in ("data_manager", "analyst", "reviewer", "supervisor")
    )
    visit = make_visit(manager, analyst, reviewer, supervisor)
    study = visit.participant.study
    dispatch = manifest(visit)
    omitted = visit.requirements().get(test_code="MX2")
    dispatch["barcodes"][omitted.pk] = ""
    receiving.dispatch(actor=supervisor, confirm_omissions=True, **dispatch)
    first = visit.specimens.get(requirement__test_code="MX1")
    first = receiving.receive(actor=supervisor, **arrival(first))
    omission = visit.specimens.get(requirement=omitted).discrepancies.get()
    receiving.resolve_query(
        actor=supervisor,
        discrepancy_id=omission.pk,
        expected_revision=omission.revision,
        reason="EX-OMISSION",
    )
    scope = {"actor": manager, "study_id": study.pk}
    (
        title,
        code_label,
        row_count,
        parser_error,
        archive_title,
        empty,
        no_results,
        unknown,
        search_placeholder,
        no_matching_studies,
        follow_up,
    ) = LANGUAGES[language]
    client = Client(headers={"Accept-Language": language})
    client.force_login(manager)
    mapping_url = reverse("transfer-specification", args=[study.pk])
    mapping = client.get(mapping_url)
    assert mapping.headers["Content-Language"] == language
    assert title in mapping.content.decode() and code_label in mapping.content.decode()
    form = mapping.context["form"]
    data = {field.name: field.value() for field in form}
    assert {source: data[name] for source, name in form.fields_by_key.items()} == (
        DEFAULT_HEADERS | dict.fromkeys(OPTIONAL_FIELDS, "")
    )
    data[form.codes["MX1"]] = "EX-A1"
    data[form.fields_by_key["result"]] = "ORIGINAL_VALUE"
    data["reason"] = "EX-LAYOUT"
    assert client.post(mapping_url, data).status_code == 302
    spec = Specification.objects.get()
    assert spec.columns == [
        [source, "ORIGINAL_VALUE" if source == "result" else heading]
        for source, heading in DEFAULT_HEADERS.items()
    ]
    assert spec.test_codes == {"MX1": "EX-A1", "MX2": "MX2"}

    release = release_result(first, analyst, reviewer, value="-0.3400")
    plan = preview(manager, study)
    batch = prepare(**scope, token=plan.token)
    record_step(**scope, transfer_id=batch.pk, action=State.SENT, reference="EX-DELIVERED")
    detail_url = reverse("transfer-detail", args=[batch.pk])
    compare_url = reverse("transfer-compare", args=[batch.pk])
    download_url = reverse("transfer-download", args=[batch.pk])
    assert row_count in client.get(detail_url).content.decode()
    delivered = client.get(download_url).content
    assert delivered == csv_bytes(plan.specification, plan.rows)
    assert b'"ORIGINAL_VALUE"' in delivered and b'"EX-A1","-0.3400"' in delivered
    assert b'"NEW"' in delivered

    queue_url = reverse("transfer-list")
    queue = client.get(queue_url)
    assert queue.status_code == 200
    assert list(queue.context["page_obj"]) == [study]
    assert queue.content.decode().count(f"<td>{no_results}</td>") == 1
    assert f'placeholder="{search_placeholder}"' in queue.content.decode()
    filtered = client.get(queue_url, {"q": "EX-NO-SUCH-STUDY"})
    assert filtered.status_code == 200 and no_matching_studies in filtered.content.decode()

    unknown_id = "9124718529734821"

    def reply(status, *, include_unknown=False):
        rows = f"{batch},{release.pk},{status}\r\n"
        if include_unknown:
            rows += f"{batch},{unknown_id},accepted\r\n"
        return {
            "file": SimpleUploadedFile(
                "example.csv",
                f"transfer,release,status\r\n{rows}".encode(),
            )
        }

    invalid = client.post(compare_url, reply("invalid"))
    assert parser_error in invalid.content.decode()
    assert "transfer,release,status" in invalid.content.decode()
    assert not Acknowledgement.objects.exists()
    created = client.post(compare_url, reply("rejected", include_unknown=True))
    assert created.status_code == 302
    compared = client.get(created.url)
    assert compared.status_code == 200
    findings_html = compared.content.decode()
    assert findings_html.count(f'<th scope="row">{unknown}</th>') == 1
    assert f'<th scope="col">{follow_up}</th>' in findings_html
    assert unknown_id not in findings_html
    comparison = Acknowledgement.objects.get()
    assert comparison.rejected == comparison.unknown == 1 and comparison.outstanding
    finding = comparison.findings.get(row__isnull=True)
    assert finding.accepted_lines == [3]
    assert unknown_id not in str(list(comparison.findings.values()))
    review_url = reverse("transfer-review", args=[batch.pk, comparison.pk])

    client.force_login(reviewer)
    assert client.get(detail_url).status_code == 403
    assert client.post(review_url, {"reason": "EX-REVIEW"}).status_code == 403
    client.force_login(staff("data_manager", "unassigned"))
    assert empty in client.get(reverse("transfer-list")).content.decode()
    assert client.get(download_url).status_code == 404
    assert client.post(review_url, {"reason": "EX-REVIEW"}).status_code == 404

    client.force_login(manager)
    assert client.post(review_url, {"reason": "EX-REVIEW"}).status_code == 302
    comparison.refresh_from_db()
    assert comparison.review.reason == "EX-REVIEW"
    response_url = reverse("transfer-response", args=[batch.pk])
    response_reference = "EX-ACCEPTED"
    response = client.post(response_url, {"decision": "accepted", "reference": response_reference})
    assert response.status_code == 302
    evidence = list(batch.events.values_list("action", "reference", "reason"))
    assert evidence == [(State.SENT, "EX-DELIVERED", ""), (State.ACCEPTED, response_reference, "")]
    check = sheet(supervisor, study)
    assert check.ready
    assert lock(supervisor, study, check.token, reason="EX-LOCK").locked

    archive = client.get(reverse("transfer-study", args=[study.pk]))
    assert archive_title in archive.content.decode()
    if language == "de":
        closeout = Client(headers={"Accept-Language": language})
        closeout.force_login(supervisor)
        checklist = closeout.get(reverse("study-closeout", args=[study.pk]))
        assert checklist.status_code == 200
        assert '<th scope="col">Folgemaßnahme</th>' in checklist.content.decode()
    assert compare_url not in client.get(detail_url).content.decode()
    assert client.post(compare_url, reply("accepted")).status_code == 302
    assert (
        client.post(response_url, {"decision": "rejected", "reference": "EX-TRY"}).status_code
        == 200
    )
    assert list(batch.events.values_list("action", "reference", "reason")) == evidence
    assert Acknowledgement.objects.values_list("checksum", flat=True).get() == comparison.checksum
    frozen = Transfer.objects.with_state().get()
    assert frozen.state == State.ACCEPTED
    assert frozen.checksum == batch.checksum == sha256(delivered).hexdigest()
    assert client.get(download_url).content == delivered
