"""Compare the same records across a simulated restore without updating protected history."""

import json
from hashlib import sha256
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from portalresearch import withdrawals
from specimens import disposition, services
from specimens.models import Arrival, CustodyEvent, Specimen

from .factories import arrival, make_specimen, manifest

pytestmark = pytest.mark.django_db


DISPOSITION_HISTORY = {
    "retention_rules",
    "withdrawal_notices",
    "withdrawal_resolutions",
    "disposition_instructions",
    "disposition_items",
    "disposition_approvals",
    "disposition_executions",
}


def inventory(*args):
    output = StringIO()
    call_command("specimen_inventory", *args, stdout=output)
    return output.getvalue()


@pytest.fixture
def source(visit, site_user, receiver, tmp_path):
    path = tmp_path / "specimens.json"
    # Reinsert the same rows after rollback, preserving IDs and automatic timestamps.
    with patch("django.utils.timezone.now", return_value=timezone.now()):
        with transaction.atomic():
            shipment = services.dispatch(actor=site_user, **manifest(visit))
            first, second = visit.specimens.order_by("pk")
            parent = services.receive(actor=receiver, **arrival(first))
            services.record_aliquot(
                actor=receiver,
                specimen_id=parent.pk,
                expected_revision=parent.revision,
                occurred_at=timezone.now(),
                barcode="CHILD-01",
                location="Shelf A",
            )
            issue = services.mark_missing(
                actor=receiver, specimen_id=second.pk, expected_revision=1, reason="Absent"
            )
            services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Sent Δ")
            second.refresh_from_db()
            services.receive(actor=receiver, **arrival(second), reason="Arrived separately")
            specimens = list(visit.specimens.order_by("pk"))
            arrivals = list(Arrival.objects.all())
            events = list(CustodyEvent.objects.order_by("pk"))
            issue.refresh_from_db()
            path.write_text(inventory(), encoding="utf-8")
            transaction.set_rollback(True)

        yield path, shipment, specimens, arrivals, events, issue


@pytest.mark.parametrize(
    "group", [None, "manifests", "specimens", "arrivals", "custody_events", "discrepancies"]
)
def test_restore_with_identical_counts_and_ids(source, group):
    path, shipment, specimens, arrivals, events, issue = source
    if group == "manifests":
        shipment.reference = "OTHER-REF"
    elif group == "specimens":
        _, other_parent, aliquot = specimens
        aliquot.parent = other_parent
    elif group == "arrivals":
        arrivals[0].conditions = ["leaked"]
    elif group == "custody_events":
        aliquot_event = next(event for event in events if event.kind == CustodyEvent.Kind.ALIQUOT)
        aliquot_event.location = "Shelf B"
    elif group == "discrepancies":
        issue.answer = "Sent Ω"

    shipment.save(force_insert=True)
    Specimen.objects.bulk_create(specimens)
    Arrival.objects.bulk_create(arrivals)
    CustodyEvent.objects.bulk_create(events)
    issue.save(force_insert=True)

    before = json.loads(path.read_text(encoding="utf-8"))
    after = json.loads(inventory())
    counts = {
        "manifests": 1,
        "specimens": 3,
        "arrivals": 2,
        "custody_events": 5,
        "discrepancies": 1,
        "storage_units": 0,
        "storage_boxes": 0,
        "storage_placements": 0,
        **dict.fromkeys(DISPOSITION_HISTORY, 0),
        "retained_shipments": 0,
        "retained_lines": 0,
        "retained_cancellations": 0,
        "retained_dispatches": 0,
        "retained_receipts": 0,
        "retained_resolutions": 0,
    }
    assert after.keys() == counts.keys()
    for key, count in counts.items():
        digest = after[key]["sha256"]
        assert after[key] == {"count": count, "sha256": bytes.fromhex(digest).hex()}
        assert len(digest) == 64
    if group is None:
        assert inventory("--check", str(path)) == "Specimen inventories match.\n"
        return

    assert before[group].pop("sha256") != after[group].pop("sha256")
    assert before == after
    output = StringIO()
    with pytest.raises(CommandError) as error:
        call_command("specimen_inventory", "--check", str(path), stdout=output, stderr=output)
    assert str(error.value) == "Specimen inventories differ. Check the backup and restore."
    assert not output.getvalue()


def test_empty_history_requires_a_readable_complete_inventory(tmp_path):
    path = tmp_path / "specimens.json"
    with pytest.raises(CommandError, match="Cannot read"):
        inventory("--check", str(path))
    empty = {"count": 0, "sha256": sha256(b"").hexdigest()}
    assert all(summary == empty for summary in json.loads(inventory()).values())
    path.write_text(inventory() + "extra", encoding="utf-8")
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(path))


def test_restore_checks_disposition_and_withdrawal_history(
    visit, account, receiver, site_user, tmp_path
):
    study = visit.participant.study
    manager = account("manager", "study_manager")
    supervisor = account("supervisor", "supervisor")
    study.members.create(user=manager)
    study.members.create(user=supervisor)
    specimen = make_specimen(visit)
    disposition.record_retention(
        actor=manager,
        study_id=study.pk,
        kind="instruction",
        agreement="AGR-1",
        expected_previous=None,
    )
    notice = withdrawals.report_withdrawal(
        actor=site_user,
        visit_id=visit.pk,
        participant_code=visit.participant.code,
        withdrawn_on=timezone.localdate(),
    )
    instruction = withdrawals.instruct_withdrawal(
        actor=manager,
        study_id=study.pk,
        notice_id=notice.pk,
        reference="NOTICE-1",
        action="destroy",
    )
    disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    path = tmp_path / "specimens.json"
    with transaction.atomic():
        execution = disposition.execute_disposition(
            actor=receiver,
            item_id=instruction.items.get().pk,
            expected_revision=specimen.revision,
            occurred_at=timezone.now(),
            witness="W-1",
        )
        specimen.refresh_from_db()
        source = inventory()
        path.write_text(source, encoding="utf-8")
        assert inventory("--check", str(path)) == "Specimen inventories match.\n"
        transaction.set_rollback(True)

    # Restore the same custody row and execution ID with only the witness changed.
    specimen.save(update_fields=["revision"])
    with patch("django.utils.timezone.now", return_value=execution.custody.recorded_at):
        execution.custody.save(force_insert=True)
    execution.witness = "W-2"
    execution.save(force_insert=True)
    before = json.loads(source)
    after = json.loads(inventory())
    for key in DISPOSITION_HISTORY:
        assert before[key]["count"] == after[key]["count"] == 1
    assert {key for key in before if before[key] != after[key]} == {"disposition_executions"}
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(path))
