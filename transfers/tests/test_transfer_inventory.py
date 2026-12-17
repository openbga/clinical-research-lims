"""Restore drills compare every frozen CSV without disclosing its contents."""

import json
from hashlib import sha256
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from results.tests.factories import release_result
from transfers.layout import DEFAULT_HEADERS, csv_bytes
from transfers.models import State, Transfer, TransferRow
from transfers.selectors import preview
from transfers.services import prepare, record_step

from .conftest import configure

pytestmark = pytest.mark.django_db


def inventory(*args):
    output = StringIO()
    call_command("transfer_inventory", *args, stdout=output)
    return output.getvalue()


def test_original_columns_and_rows_across_void_and_replacement(ready, tmp_path):
    t = ready
    release_result(t.second, t.analyst, t.reviewer, value="5.600")
    first = prepare(**t.scope, token=preview(t.manager, t.study).token)
    record_step(**t.scope, transfer_id=first.pk, action=State.VOID, reason="New headings")
    configure(t, version=1, headers={**DEFAULT_HEADERS, "result": "VALUE"})
    second = prepare(**t.scope, token=preview(t.manager, t.study).token)
    assert first.checksum != second.checksum
    expected = f"{first.pk}:{first.checksum}\n{second.pk}:{second.checksum}\n"
    source = tmp_path / "source.json"
    source.write_text(inventory(), encoding="utf-8")
    assert json.loads(source.read_text(encoding="utf-8")) == {
        "transfers": 2,
        "sha256": sha256(expected.encode()).hexdigest(),
    }
    assert inventory("--check", str(source)) == "Transfer inventories match.\n"


@pytest.mark.parametrize("replace", [False, True], ids=["missing", "changed-with-new-checksum"])
def test_source_comparison_detects_changes_to_an_internally_valid_archive(ready, tmp_path, replace):
    source = tmp_path / "source.json"
    with transaction.atomic():
        original = prepare(**ready.scope, token=preview(ready.manager, ready.study).token)
        row = original.rows.get()
        source.write_text(inventory(), encoding="utf-8")
        transaction.set_rollback(True)
    if replace:
        # Same transfer ID and row count, with a matching checksum for the changed file.
        row.cells["result"] = "-0.34"
        original.checksum = sha256(csv_bytes(ready.spec, [row])).hexdigest()
        original.save(force_insert=True)
        row.save(force_insert=True)
    assert json.loads(inventory())["transfers"] == int(replace)
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"result": "-0.34"}, "differs from its saved checksum"),
        ({"result": "=PRIVATE"}, "Cannot reproduce"),
        ({"participant": None}, "Cannot reproduce"),
    ],
)
def test_damaged_frozen_rows_cannot_produce_a_baseline(prepared, change, message):
    original = prepared.batch.rows.get()
    damaged = Transfer.objects.create(
        specification=prepared.spec, prepared_by=prepared.manager, checksum=prepared.batch.checksum
    )
    TransferRow.objects.create(
        transfer=damaged, ordinal=1, result=original.result, cells={**original.cells, **change}
    )
    output = StringIO()
    with pytest.raises(CommandError, match=message) as error:
        call_command("transfer_inventory", stdout=output, stderr=output)
    assert not output.getvalue()
    for private in ("PRIVATE", "-0.34", prepared.first.barcode, prepared.study.code):
        assert private not in str(error.value)


def test_empty_archive_requires_a_valid_baseline(tmp_path):
    source = tmp_path / "source.json"
    with pytest.raises(CommandError, match="Cannot read"):
        inventory("--check", str(source))
    source.touch()
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))
    source.write_text(inventory(), encoding="utf-8")
    assert inventory("--check", str(source)) == "Transfer inventories match.\n"
