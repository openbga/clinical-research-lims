"""Restore drills compare every frozen CSV without disclosing its contents."""

import json
from hashlib import sha256
from io import StringIO
from unittest.mock import patch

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


@pytest.mark.parametrize("change", [{"action": State.ACCEPTED}, {"reason": "Recheck\nΔ"}])
def test_event_inventory_detects_changed_reply_with_same_id_and_time(prepared, tmp_path, change):
    scope = {**prepared.scope, "transfer_id": prepared.batch.pk}
    record_step(**scope, action=State.SENT, reference="Private handoff")
    source = tmp_path / "source.json"
    with transaction.atomic():
        reply = record_step(
            **scope, action=State.REJECTED, reference="Private reply", reason="Review requested"
        )
        files = inventory()
        history = inventory("--include-events")
        source.write_text(history, encoding="utf-8")
        assert (
            inventory("--include-events", "--check", str(source)) == "Transfer inventories match.\n"
        )
        transaction.set_rollback(True)

    # Recreate the restored row without ever updating an append-only record.
    for field, value in change.items():
        setattr(reply, field, value)
    with patch("django.utils.timezone.now", return_value=reply.recorded_at):
        reply.save(force_insert=True)
    assert inventory() == files
    current = json.loads(inventory("--include-events"))
    original = json.loads(history)
    assert current["events"] == original["events"] == 2
    assert current["events_sha256"] != original["events_sha256"]
    assert len(bytes.fromhex(original.pop("events_sha256"))) == 32
    assert original == {**json.loads(files), "events": 2}
    with pytest.raises(CommandError, match="inventories differ") as error:
        inventory("--include-events", "--check", str(source))
    assert "Private" not in str(error.value)


def test_event_inventory_requires_the_same_option_even_without_events(prepared, tmp_path):
    source = tmp_path / "source.json"
    source.write_text(inventory(), encoding="utf-8")
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--include-events", "--check", str(source))
    source.write_text(inventory("--include-events"), encoding="utf-8")
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))
    record_step(
        **prepared.scope, transfer_id=prepared.batch.pk, action=State.VOID, reason="Reissue"
    )
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--include-events", "--check", str(source))


@pytest.mark.parametrize("field", ["result_id", "previous_id", "ordinal", "pk"])
def test_row_links_detect_changes_with_identical_files_and_events(prepared, tmp_path, field):
    t = prepared
    record_step(**t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="First delivery")
    release_result(t.first, t.analyst, t.reviewer, reason="Correction")
    source = tmp_path / "source.json"
    options = ("--include-events", "--include-row-links")
    with transaction.atomic():
        correction = prepare(**t.scope, token=preview(t.manager, t.study).token)
        row = correction.rows.get()
        assert row.previous_id == t.batch.rows.get().pk
        original = inventory("--include-events")
        source.write_text(inventory(*options), encoding="utf-8")
        assert inventory(*options, "--check", str(source)) == "Transfer inventories match.\n"
        transaction.set_rollback(True)

    # Reinsert the same frozen cells with just one different database field.
    correction.save(force_insert=True)
    changes = {"result_id": t.released.pk, "previous_id": None, "ordinal": 2, "pk": None}
    setattr(row, field, changes[field])
    row.save(force_insert=True)
    assert inventory("--include-events") == original
    before = json.loads(source.read_text(encoding="utf-8"))
    after = json.loads(inventory(*options))
    assert before["rows"] == after["rows"] == 2
    assert before["row_links_sha256"] != after["row_links_sha256"]
    assert len(bytes.fromhex(before.pop("row_links_sha256"))) == 32
    assert before == {**json.loads(original), "rows": 2}
    with pytest.raises(CommandError, match="inventories differ"):
        inventory(*options, "--check", str(source))


def test_row_links_option_is_independent_and_required_for_empty_baseline(tmp_path):
    source = tmp_path / "source.json"
    source.write_text(inventory("--include-row-links"), encoding="utf-8")
    assert json.loads(source.read_text(encoding="utf-8")) == {
        **json.loads(inventory()),
        "rows": 0,
        "row_links_sha256": sha256(b"").hexdigest(),
    }
    assert (
        inventory("--include-row-links", "--check", str(source)) == "Transfer inventories match.\n"
    )
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))


@pytest.mark.parametrize("with_file", [False, True])
def test_changed_mapping_with_or_without_a_frozen_file(team, tmp_path, with_file):
    release_result(team.first, team.analyst, team.reviewer)
    source = tmp_path / "source.json"
    with transaction.atomic():
        spec = configure(team, reason="Private reason\nΔ")
        if with_file:
            batch = prepare(**team.scope, token=preview(team.manager, team.study).token)
            row = batch.rows.get()
        files = inventory()
        baseline = inventory("--include-specifications")
        source.write_text(baseline, encoding="utf-8")
        before = json.loads(baseline)
        assert "Private" not in baseline
        assert before["specifications"] == 1
        assert before["transfers"] == int(with_file)
        transaction.set_rollback(True)

    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--include-specifications", "--check", str(source))
    spec.test_codes["MX1"] = "NEW1"
    with patch("django.utils.timezone.now", return_value=spec.created_at):
        spec.save(force_insert=True)
    if with_file:
        with patch("django.utils.timezone.now", return_value=batch.prepared_at):
            batch.save(force_insert=True)
        row.save(force_insert=True)
    assert inventory() == files
    after = json.loads(inventory("--include-specifications"))
    assert after["specifications_sha256"] != before["specifications_sha256"]
    assert after["preparations_sha256"] == before["preparations_sha256"]
    with pytest.raises(CommandError, match="inventories differ") as error:
        inventory("--include-specifications", "--check", str(source))
    assert "NEW1" not in str(error.value)


@pytest.mark.parametrize("field", ["specification", "prepared_by", "prepared_at"])
def test_preparation_comparison_with_identical_csv_and_row_links(ready, tmp_path, field):
    t = ready
    configure(t, version=1, codes={"MX1": "A1", "MX2": "B2"})
    source = tmp_path / "source.json"
    legacy = ("--include-events", "--include-row-links")
    options = (*legacy, "--include-specifications")
    with transaction.atomic():
        batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
        row = batch.rows.get()
        original = inventory(*legacy)
        source.write_text(inventory(*options), encoding="utf-8")
        assert inventory(*options, "--check", str(source)) == "Transfer inventories match.\n"
        transaction.set_rollback(True)

    # Both versions have the same headings and map the exported test identically.
    changes = {"specification": t.spec, "prepared_by": t.analyst, "prepared_at": t.spec.created_at}
    setattr(batch, field, changes[field])
    with patch("django.utils.timezone.now", return_value=batch.prepared_at):
        batch.save(force_insert=True)
    row.save(force_insert=True)
    assert inventory(*legacy) == original
    before = json.loads(source.read_text(encoding="utf-8"))
    after = json.loads(inventory(*options))
    assert before["preparations_sha256"] != after["preparations_sha256"]
    assert before["specifications_sha256"] == after["specifications_sha256"]
    assert before["specifications"] == 2
    with pytest.raises(CommandError, match="inventories differ"):
        inventory(*options, "--check", str(source))
