"""Sponsor files carry the released observation in its original format and frozen layout."""

import csv
import io
from hashlib import sha256

from django.urls import reverse

from results.services import review_result, submit_result
from results.tests.factories import release_result, worker
from specimens.tests.factories import make_specimen
from studies.tests.factories import amend_result_formats, make_visit
from transfers.layout import DEFAULT_HEADERS, csv_bytes
from transfers.models import State
from transfers.selectors import preview
from transfers.services import prepare, record_step

from .conftest import configure


def test_mixed_formats_preserve_original_csv_bytes_and_correction_links(prepared, client):
    t = prepared
    client.force_login(t.manager)

    def download(batch, language="en"):
        response = client.get(
            reverse("transfer-download", args=[batch.pk]), headers={"Accept-Language": language}
        )
        assert response.headers["Content-Language"] == language
        assert (
            response.status_code == 200 and sha256(response.content).hexdigest() == batch.checksum
        )
        package = client.get(
            reverse("transfer-edc-download", args=[batch.pk]), headers={"Accept-Language": language}
        )
        count = len(response.content.splitlines()) - 1
        header = f"EDC1,{batch},{batch.specification.version},{count},{batch.checksum}\r\n"
        assert package.status_code == 200 and package.content == header.encode() + response.content
        return response.content

    old = download(t.batch)
    assert b'"-0.3400","AU"' in old
    record_step(**t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="Example 1")
    amend_result_formats(worker("admin"), t.study)
    new_visit = make_visit(study=t.study, site=t.visit.participant.site)
    coded, text = (
        make_specimen(new_visit, requirement=item, barcode=f"NEW-{item.test_code}")
        for item in new_visit.requirements()
    )
    note = 'Band  "Z", ' + "é" * 89
    release_result(t.second, t.analyst, t.reviewer, value="9.500")
    original = release_result(coded, t.analyst, t.reviewer, value="007")
    release_result(text, t.analyst, t.reviewer, value=note)
    plan = preview(t.manager, t.study)
    before = client.get(reverse("transfer-study", args=[t.study.pk]))
    batch = prepare(**t.scope, token=plan.token)
    frozen = client.get(reverse("transfer-detail", args=[batch.pk]))
    for page in [before, frozen]:
        assert '<span class="vr-verbatim">Band  &quot;Z&quot;, ' in page.content.decode()
        assert "é" * 89 in page.content.decode()
        assert b'<span class="vr-verbatim">007</span>' in page.content
    saved = download(batch)
    assert saved == csv_bytes(plan.specification, plan.rows)
    for language in ("es", "de", "fr"):
        assert download(batch, language) == saved
        assert download(t.batch, language) == old
    reader = csv.DictReader(io.StringIO(saved.decode()))
    assert reader.fieldnames == list(DEFAULT_HEADERS.values())
    assert {row["SPECIMEN"]: (row["RESULT"], row["UNIT"]) for row in reader} == {
        t.second.barcode: ("9.500", "AU"),
        coded.barcode: ("007", ""),
        text.barcode: (note, ""),
    }
    record_step(**t.scope, transfer_id=batch.pk, action=State.SENT, reference="Example 2")
    submit_result(
        actor=t.analyst,
        specimen_id=coded.pk,
        expected_revision=1,
        value="010",
        qc="pass",
        reason="Correct code",
    )
    assert preview(t.manager, t.study) is None
    review_result(actor=t.reviewer, specimen_id=coded.pk, expected_revision=2, decision="release")
    (corrected,) = preview(t.manager, t.study).rows
    assert corrected.cells["change"] == "CORRECTION"
    assert corrected.cells["prior_release"] == str(original.pk)
    assert corrected.cells["result"] == "010"
    assert download(t.batch) == old and download(batch) == saved


def test_repeat_count_excludes_corrections_and_preserves_prior_layout(prepared, client):
    t = prepared
    original = csv_bytes(t.batch.specification, t.batch.rows.all())
    record_step(**t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="EX-FIRST")
    configure(t, version=1, headers=DEFAULT_HEADERS | {"repeat_count": "REPEATS"})
    release_result(t.first, t.analyst, t.reviewer, value="-0.3410", reason="Correct last digit")
    plan = preview(t.manager, t.study)
    client.force_login(t.manager)
    before = client.get(reverse("transfer-study", args=[t.study.pk]))
    batch = prepare(**t.scope, token=plan.token)
    after = client.get(reverse("transfer-detail", args=[batch.pk]))
    for page in (before, after):
        assert "Repeat count · 0" in page.content.decode()
    content = csv_bytes(batch.specification, batch.rows.all())
    (row,) = csv.DictReader(io.StringIO(content.decode()))
    assert (row["REVISION"], row["CHANGE"], row["REPEATS"]) == ("2", "CORRECTION", "0")
    assert b"REPEATS" not in original
    assert csv_bytes(t.batch.specification, t.batch.rows.all()) == original
