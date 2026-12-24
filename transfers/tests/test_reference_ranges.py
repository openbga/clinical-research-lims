"""Only the requested columns travel, with the limits saved on the released revision."""

import csv
import io
from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from results.tests.factories import make_grouped_team, release_result
from specimens.tests.factories import make_specimen
from studies.ranges import record_range
from transfers.layout import DEFAULT_HEADERS, csv_bytes, edc_bytes
from transfers.models import State
from transfers.selectors import preview
from transfers.services import prepare, record_step

from .conftest import configure


@pytest.mark.requirement("RNG-012")
def test_opt_in_preserves_original_limits_and_archive_across_range_correction(db, client):
    t = make_grouped_team()
    t.scope = dict(actor=t.manager, study_id=t.study.pk)
    codes = {"MX1": "A1", "MX2": "A2", "MX3": "A3", "MX4": "A4"}
    configure(t, codes=codes)
    fields = dict(
        actor=t.supervisor,
        study_id=t.study.pk,
        test_code="MX1",
        unit="AU",
        upper=Decimal("0.000001"),
        effective_on=date(2020, 1, 1),
        source="sponsor",
    )
    limits = record_range(**fields, lower=Decimal("-3.400"), reason="Initial", expected_version=0)
    release_result(t.numeric, t.analyst, t.reviewer, value="-3.5")
    plan = preview(t.manager, t.study)
    assert set(plan.rows[0].cells) == set(DEFAULT_HEADERS)
    first = prepare(**t.scope, token=plan.token)
    original = edc_bytes(first, first.rows.all())
    assert b"RANGE" not in original and b"-3.400" not in original
    record_step(**t.scope, transfer_id=first.pk, action=State.SENT, reference="EX-A")
    record_step(
        **t.scope,
        transfer_id=first.pk,
        action=State.REJECTED,
        reference="EX-B",
        reason="Add limits",
    )
    configure(
        t,
        codes=codes,
        version=1,
        headers=DEFAULT_HEADERS
        | {"range_indicator": "FLAG", "range_lower": "L", "range_upper": "U"},
    )
    corrected = record_range(
        **fields,
        lower=Decimal("-4.00"),
        replaces_id=limits.pk,
        reason="Correct lower limit",
        expected_version=1,
    )
    other = make_specimen(t.visit, requirement=t.visit.requirements().get(test_code="MX4"))
    for request, value in ((t.coded, "007"), (t.text, "Band A"), (other, "0.0")):
        release_result(request, t.analyst, t.reviewer, value=value)
    plan = preview(t.manager, t.study)
    client.force_login(t.manager)
    before = client.get(reverse("transfer-study", args=[t.study.pk]))
    batch = prepare(**t.scope, token=plan.token)
    after = client.get(reverse("transfer-detail", args=[batch.pk]))
    for page in (before, after):
        assert b"Reference range" in page.content
        assert "-3.400 – 0.000001" in page.content.decode() and b"-4.00" not in page.content
    package = edc_bytes(batch, batch.rows.all())
    content = csv_bytes(plan.specification, plan.rows)
    assert package.endswith(content)
    reader = csv.DictReader(io.StringIO(content.decode()))
    assert reader.fieldnames == [*DEFAULT_HEADERS.values(), "L", "U", "FLAG"]
    assert {row["TEST"]: (row["L"], row["U"], row["FLAG"]) for row in reader} == {
        "A1": ("-3.400", "0.000001", "low"),
        "A2": ("", "", ""),
        "A3": ("", "", ""),
        "A4": ("", "", "none"),
    }
    record_range(
        **fields,
        lower=Decimal("-5.00"),
        replaces_id=corrected.pk,
        reason="Update lower limit again",
        expected_version=2,
    )
    batch.refresh_from_db()
    assert edc_bytes(batch, batch.rows.all()) == package
    assert edc_bytes(first, first.rows.all()) == original


def test_subset_of_headings_rejects_invalid_columns_and_expressions(ready):
    for extra in ({"unknown": "EX"}, {"range_lower": "test"}, {"range_upper": "-U"}):
        with pytest.raises(ValidationError):
            configure(ready, version=1, headers=DEFAULT_HEADERS | extra)
    spec = configure(ready, version=1, headers=DEFAULT_HEADERS | {"range_lower": "LOWER"})
    (row,) = preview(ready.manager, ready.study).rows
    assert set(row.cells) == {*DEFAULT_HEADERS, "range_lower"}
    assert row.cells["range_lower"] == ""
    row.cells["range_lower"] = "-3+4"
    with pytest.raises(ValidationError, match="Range lower limit"):
        csv_bytes(spec, [row])
