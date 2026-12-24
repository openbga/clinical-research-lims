"""Reservations, irreversible dispatch and the recipient's reply share the study lock."""

import csv
import json
from datetime import timedelta
from hashlib import sha256
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AccessRecord, AuditEvent
from specimens import disposition, outbound, services, storage
from specimens.models import (
    DispositionExecution,
    RetainedDispatch,
    RetainedReceipt,
    RetainedShipment,
    StorageBox,
    StorageUnit,
)
from studies.models import StudyCloseout
from studies.tests.factories import make_visit

from .factories import make_specimen
from .test_concurrency import _race
from .test_disposition import execute, instruct, movement
from .test_specimen_inventory import inventory

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(visit, receiver, account):
    study = visit.participant.study
    lead = account("lead", "study_manager")
    supervisor = account("supervisor", "supervisor")
    for user in (lead, supervisor):
        study.members.create(user=user)
    parent = make_specimen(visit, barcode="P-01")
    child = services.record_aliquot(
        actor=receiver, **movement(parent), barcode="CH-01", location="Archive"
    )
    unit = StorageUnit.objects.create(code="U1", name="Archive", condition="ambient")
    box = StorageBox.objects.create(unit=unit, code="B1", rows=1, columns=3)
    for n, specimen in enumerate((parent, child), 1):
        specimen.refresh_from_db()
        storage.store(
            actor=receiver, **movement(specimen), unit_id=unit.pk, box_id=box.pk, row=1, column=n
        )
        specimen.refresh_from_db()
    return SimpleNamespace(
        study=study,
        supervisor=supervisor,
        lead=lead,
        parent=parent,
        child=child,
        box=box,
        receiver=receiver,
    )


@pytest.fixture
def shipping(team):
    instruction = instruct(team.lead, team.study, action="ship", destination="DEPOT")
    return dict(
        actor=team.receiver,
        study_id=team.study.pk,
        instruction_id=instruction.pk,
        barcodes=["P-01", "CH-01"],
        condition="ambient",
    )


@pytest.fixture
def approved(team, shipping):
    disposition.approve_instruction(
        actor=team.supervisor, instruction_id=shipping["instruction_id"]
    )
    return shipping


def address(shipment):
    return dict(
        actor=shipment.packed_by, study_id=shipment.instruction.study_id, shipment_id=shipment.pk
    )


def send(shipment, when=None):
    return outbound.dispatch(
        **address(shipment), courier_reference="EX-1", occurred_at=when or timezone.now()
    )


@pytest.mark.requirement("RET-028", "RET-029")
def test_approved_return_is_limited_to_one_study_site_and_exact_barcodes(team):
    site_code = team.study.study_sites.get().code
    second = make_specimen(make_visit(study=team.study))
    foreign = make_specimen(make_visit(code="OTHER"))
    instruction = instruct(team.lead, team.study, action="return")
    data = dict(
        actor=team.receiver,
        study_id=team.study.pk,
        instruction_id=instruction.pk,
        barcodes=["P-01"],
        condition="ambient",
        site_code=site_code,
    )
    with pytest.raises(ValidationError, match="approved"):
        outbound.pack(**data)
    disposition.approve_instruction(actor=team.supervisor, instruction_id=instruction.pk)
    for change in (
        dict(site_code=""),
        dict(condition="bad"),
        dict(barcodes=[]),
        dict(barcodes=["P-01", "P-01"]),
        dict(barcodes=[second.barcode]),
        dict(barcodes=["P-01", second.barcode]),
        dict(barcodes=["P-01", foreign.barcode]),
    ):
        with pytest.raises(ValidationError):
            outbound.pack(**(data | change))
    assert not RetainedShipment.objects.exists()
    shipment = outbound.pack(**data)
    assert shipment.destination == site_code
    assert shipment.lines.get().item.specimen == team.parent
    with pytest.raises(ValidationError, match="already on"):
        outbound.pack(**data)
    with pytest.raises(ValidationError, match="shipment"):
        execute(team.receiver, shipment.lines.get().item)
    send(shipment)
    assert team.parent.custody_events.last().display_location == "Returned to site"
    assert team.box.placements.get().specimen == team.child
    with pytest.raises(ValidationError):
        outbound.pack(**data)


@pytest.mark.requirement("RET-028")
def test_shipping_instruction_requires_approval_before_packing(team, shipping):
    with pytest.raises(ValidationError, match="approved"):
        outbound.pack(**shipping)
    assert not RetainedShipment.objects.exists()
    assert not AuditEvent.objects.filter(action="retained.packed").exists()
    disposition.approve_instruction(
        actor=team.supervisor, instruction_id=shipping["instruction_id"]
    )
    shipment = outbound.pack(**shipping)
    assert shipment.destination == "DEPOT"
    assert shipment.lines.count() == 2


@pytest.mark.requirement("RET-028")
def test_destroy_instruction_cannot_be_shipped(team):
    instruction = instruct(team.lead, team.study)
    disposition.approve_instruction(actor=team.supervisor, instruction_id=instruction.pk)
    with pytest.raises(ValidationError, match="shipping"):
        outbound.pack(
            actor=team.receiver,
            study_id=team.study.pk,
            instruction_id=instruction.pk,
            barcodes=["P-01"],
            condition="ambient",
        )


@pytest.mark.requirement("RET-006", "RET-030")
def test_stale_pick_list_needs_cancellation_and_repacking(team, approved, client):
    shipment = outbound.pack(**approved)
    with pytest.raises(ValidationError, match="precede packing"):
        send(shipment, shipment.packed_at - timedelta(minutes=2))
    with pytest.raises(ValidationError, match="future"):
        send(shipment, timezone.now() + timedelta(minutes=1))
    storage.store(
        actor=team.receiver,
        **movement(team.child),
        unit_id=team.box.unit_id,
        box_id=team.box.pk,
        row=1,
        column=3,
    )
    with pytest.raises(ValidationError, match="pick list"):
        send(shipment)
    client.force_login(team.receiver)
    path = reverse("retained-shipment", args=[team.study.pk, shipment.pk])
    assert b"pick list has changed" in client.get(path).content
    assert team.box.placements.count() == 2
    with pytest.raises(ValidationError):
        outbound.cancel(**address(shipment), reason=" ")
    cancelled = outbound.cancel(**address(shipment), reason="Repack")
    event = AuditEvent.objects.get(action="retained.cancelled")
    assert event.reason == cancelled.reason == "Repack"
    with pytest.raises(ValidationError):
        send(shipment)
    replacement = outbound.pack(**approved)
    assert replacement.pk != shipment.pk
    assert shipment.lines.get(item__specimen=team.child).location.endswith("1,2")
    assert replacement.lines.get(item__specimen=team.child).location.endswith("1,3")
    send(replacement)
    assert not team.box.placements.exists()


@pytest.mark.requirement("RET-007")
def test_audit_failure_rolls_back_the_entire_dispatch(team, approved, monkeypatch):
    shipment = outbound.pack(**approved)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(outbound, "record_event", fail)
    with pytest.raises(RuntimeError):
        send(shipment)
    assert not RetainedDispatch.objects.exists()
    assert not DispositionExecution.objects.exists()
    assert team.box.placements.count() == 2
    assert not AuditEvent.objects.filter(action="disposition.executed").exists()


@pytest.mark.requirement("RET-033", "RET-034", "RET-037", "RET-040")
def test_after_lock_manifest_custody_receipt_and_follow_up_are_permanent(team, approved):
    StudyCloseout.objects.create(
        study=team.study, actor=team.supervisor, revision=1, reason="END", locked=True, checklist={}
    )
    shipment = outbound.pack(**approved)
    target = address(shipment)
    with pytest.raises(ValidationError):
        outbound.receive(**target, reference="EARLY", missing=[], damaged=[])
    sent = send(shipment, shipment.packed_at.replace(second=0, microsecond=0))
    assert sent.occurred_at == shipment.packed_at
    assert not team.box.placements.exists()
    for specimen in (team.parent, team.child):
        last = specimen.custody_events.last()
        assert last.kind == "dispose" and last.occurred_at == sent.occurred_at
        assert last.recorded_by == team.receiver
    assert sha256(sent.manifest).hexdigest() == sent.checksum
    restored = RetainedDispatch.objects.get(pk=sent.pk)
    restored.manifest = b"changed"
    with pytest.raises(PermissionDenied):
        outbound.verified_manifest(restored)
    rows = list(csv.DictReader(StringIO(sent.manifest.decode())))
    common = dict(
        study=team.study.code,
        site=team.study.study_sites.get().code,
        participant=team.parent.visit.participant.code,
        visit="Baseline",
        time_point="Morning",
        specimen_type="Matrix A",
        condition="ambient",
    )
    assert rows == [
        dict(common, barcode="P-01", parent_barcode=""),
        dict(common, barcode="CH-01", parent_barcode="P-01"),
    ]
    with pytest.raises(ValidationError):
        outbound.cancel(**target, reason="Late")
    for missing, damaged in [
        (["BAD"], []),
        (["P-01"], ["P-01"]),
        (["P-01", "P-01"], []),
        ([], ["CH-01", "CH-01"]),
    ]:
        with pytest.raises(ValidationError, match="only barcodes"):
            outbound.receive(**target, reference="EX", missing=missing, damaged=damaged)
    receipt = outbound.receive(**target, reference="R1", missing=["P-01"], damaged=["CH-01"])
    assert receipt.needs_follow_up
    with pytest.raises(ValidationError):
        outbound.receive(**target, reference="R2", missing=[], damaged=[])
    with pytest.raises(ValidationError):
        outbound.resolve(**target, reason="")
    resolution = outbound.resolve(**target, reason="Reply R3")
    with pytest.raises(ValidationError):
        outbound.resolve(**target, reason="R4")
    receipt.refresh_from_db()
    assert receipt.reference == "R1" and receipt.recorded_by == team.receiver
    assert (
        receipt.missing == ["P-01"] and receipt.damaged == ["CH-01"] and not receipt.needs_follow_up
    )
    assert outbound.verified_manifest(RetainedDispatch.objects.get(pk=sent.pk)) == sent.manifest
    events = AuditEvent.objects.filter(action__startswith="retained.")
    assert sorted(e.action for e in events) == [
        "retained.dispatched",
        "retained.packed",
        "retained.received",
        "retained.resolved",
    ]
    assert all(e.actor == team.receiver and e.after["shipment"] == shipment.pk for e in events)
    assert events.get(action="retained.resolved").reason == resolution.reason == "Reply R3"
    summary = inventory()
    assert summary == inventory() and "P-01" not in summary
    assert json.loads(summary)["retained_dispatches"]["count"] == 1
    for record in (shipment, shipment.lines.first(), sent, receipt, resolution):
        with pytest.raises(DatabaseError), transaction.atomic():
            type(record).objects.filter(pk=record.pk).update(id=record.pk)


@pytest.mark.requirement("RET-035", "RET-036")
def test_manifest_downloads_check_current_access_and_record_each_read(
    team, approved, client, site_user
):
    shipment = outbound.pack(**approved)
    sent = send(shipment)
    url = reverse("retained-manifest", args=[team.study.pk, shipment.pk])
    other = make_visit(team.receiver, code="OTHER").participant.study
    wrong_study = reverse("retained-manifest", args=[other.pk, shipment.pk])
    reads = AccessRecord.objects.filter(kind="file", object_type="specimens.retaineddispatch")
    for user in (team.lead, site_user):
        client.force_login(user)
        assert client.get(url).status_code == 403
    client.force_login(team.receiver)
    assert client.get(wrong_study).status_code == 404
    assert not reads.exists()
    for count in (1, 2):
        response = client.get(url)
        assert response.status_code == 200 and response.content == sent.manifest
        assert reads.filter(account=team.receiver, object_id=str(sent.pk)).count() == count
    team.study.members.filter(user=team.receiver).update(is_active=False)
    assert client.get(url).status_code == 404
    assert reads.count() == 2


@pytest.mark.requirement("RET-037")
def test_receipt_excludes_other_shipments_under_the_same_instruction(team, approved):
    shipment = outbound.pack(**(approved | {"barcodes": ["P-01"]}))
    other = outbound.pack(**(approved | {"barcodes": ["CH-01"]}))
    send(shipment)
    send(other)
    with pytest.raises(ValidationError, match="only barcodes"):
        outbound.receive(**address(shipment), reference="EX", missing=[], damaged=["CH-01"])
    assert not RetainedReceipt.objects.exists()
    assert not AuditEvent.objects.filter(action="retained.received").exists()
    receipt = outbound.receive(**address(other), reference="EX", missing=[], damaged=["CH-01"])
    assert receipt.dispatch.shipment == other and receipt.damaged == [team.child.barcode]


@pytest.mark.requirement("RET-039")
def test_receipt_can_be_retried_after_an_audit_failure(approved, monkeypatch):
    shipment = outbound.pack(**approved)
    sent = send(shipment)
    reply = dict(**address(shipment), reference="R1", missing=["P-01"], damaged=["CH-01"])
    record_event = outbound.record_event

    def fail_after_insert(**kwargs):
        event = record_event(**kwargs)
        assert event.action == "retained.received"
        assert RetainedReceipt.objects.get().dispatch == sent
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(outbound, "record_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            outbound.receive(**reply)
    events = AuditEvent.objects.filter(action="retained.received")
    assert not RetainedReceipt.objects.exists()
    assert not events.exists()

    receipt = outbound.receive(**reply)
    assert RetainedReceipt.objects.get() == receipt
    assert receipt.dispatch == sent and receipt.needs_follow_up
    event = events.get()
    assert event.actor == shipment.packed_by and event.object_id == str(receipt.pk)
    assert event.after == {
        "study": shipment.instruction.study_id,
        "shipment": shipment.pk,
        "missing": 1,
        "damaged": 1,
    }


@pytest.mark.requirement("RET-035", "RET-036")
def test_forms_protect_study_and_manifest_and_keep_input(
    team, approved, account, client, site_user
):
    study = team.study
    pack = reverse("retained-pack", args=[study.pk, approved["instruction_id"]])
    client.force_login(team.receiver)
    fields = dict(condition="ambient", barcodes="P-01\nCH-01")
    invalid = client.post(pack, fields | {"barcodes": "P-01\nP-01"})
    assert invalid.context["form"].has_error("barcodes")
    assert b"P-01\nP-01" in invalid.content
    malformed = client.post(pack, fields | {"barcodes": "P-01\x00"})
    assert malformed.context["form"].has_error("barcodes")
    response = client.post(pack, fields)
    shipment = RetainedShipment.objects.get()

    def url(action):
        return reverse("retained-" + action, args=[study.pk, shipment.pk])

    assert response.url == url("shipment")
    assert client.get(url("manifest")).status_code == 404
    assert client.get(url("receipt")).status_code == 404
    assert (
        client.get(
            reverse("disposition-execute", args=[study.pk, shipment.lines.first().item_id])
        ).status_code
        == 404
    )
    outsider = account("outside", "supervisor")
    for person, code in [(team.lead, 403), (site_user, 403), (outsider, 404)]:
        client.force_login(person)
        for path in [
            pack,
            url("shipment"),
            url("dispatch"),
            url("cancel"),
            url("manifest"),
            url("receipt"),
            url("resolve"),
        ]:
            assert client.get(path).status_code == code
        with pytest.raises(PermissionDenied):
            outbound.pack(**(approved | {"actor": person}))
        with pytest.raises(PermissionDenied):
            outbound.cancel(**(address(shipment) | {"actor": person}), reason="X")
    client.force_login(team.supervisor)
    data = dict(courier_reference="EX", occurred_at=timezone.now().isoformat())
    assert client.post(url("dispatch"), data).context["form"].has_error("confirm")
    data["confirm"] = "on"
    assert client.post(url("dispatch"), data).url == response.url
    assert client.post(url("dispatch"), data).context["form"].non_field_errors()
    sent = RetainedDispatch.objects.get()
    assert client.get(url("manifest")).content == bytes(sent.manifest)
    assert (
        AccessRecord.objects.filter(
            kind="file",
            object_type="specimens.retaineddispatch",
            object_id=str(sent.pk),
            account=team.supervisor,
        ).count()
        == 1
    )
    intact = dict(reference="R", confirm="on", missing="", damaged="")
    assert client.post(url("receipt"), intact).url == response.url
    assert b"Receipt confirmed" in client.get(response.url).content
    with pytest.raises(ValidationError):
        outbound.resolve(**address(shipment), reason="None")
    study.members.filter(user=team.supervisor).update(is_active=False)
    assert client.get(url("manifest")).status_code == 404
    assert client.post(url("receipt"), intact).status_code == 404
    with pytest.raises(PermissionDenied):
        outbound.receive(
            actor=team.supervisor,
            study_id=study.pk,
            shipment_id=shipment.pk,
            reference="X",
            missing=[],
            damaged=[],
        )


@pytest.mark.requirement("RET-031", "RET-032")
@pytest.mark.django_db(transaction=True)
def test_pack_and_dispatch_races_have_one_winner(approved, team):
    outcomes = _race(
        lambda: outbound.pack(**approved),
        lambda: outbound.pack(**(approved | {"actor": team.supervisor})),
    )
    assert outcomes.count("") == 1 and "already on" in "".join(outcomes)
    shipment = RetainedShipment.objects.select_related("instruction", "packed_by").get()
    assert shipment.packed_by == (team.receiver, team.supervisor)[outcomes.index("")]
    assert set(shipment.lines.values_list("item__specimen_id", flat=True)) == {
        team.parent.pk,
        team.child.pk,
    }
    assert AuditEvent.objects.get(action="retained.packed").actor == shipment.packed_by
    other = team.supervisor if shipment.packed_by == team.receiver else team.receiver
    outcomes = _race(
        lambda: send(shipment),
        lambda: outbound.cancel(**(address(shipment) | {"actor": other}), reason="Repack"),
    )
    assert outcomes.count("") == 1 and "changed" in "".join(outcomes)
    shipment.refresh_from_db()
    dispatched = outcomes[0] == ""
    assert hasattr(shipment, "dispatch") == dispatched
    assert hasattr(shipment, "cancellation") != dispatched
    assert DispositionExecution.objects.count() == (2 if dispatched else 0)
    assert team.box.placements.count() == (0 if dispatched else 2)
    event = AuditEvent.objects.get(action__in=["retained.dispatched", "retained.cancelled"])
    assert event.action == ("retained.dispatched" if dispatched else "retained.cancelled")
    assert event.actor == (shipment.packed_by if dispatched else other)
    assert event.after["shipment"] == shipment.pk


@pytest.mark.requirement("RET-038")
@pytest.mark.django_db(transaction=True)
def test_competing_replies_keep_one_complete_receipt_and_its_audit(approved, team):
    shipment = outbound.pack(**approved)
    sent = send(shipment)
    replies = [
        dict(actor=team.receiver, reference="R1", missing=["P-01"], damaged=[]),
        dict(actor=team.supervisor, reference="R2", missing=[], damaged=["CH-01"]),
    ]

    def receive(reply):
        outbound.receive(study_id=team.study.pk, shipment_id=shipment.pk, **reply)

    outcomes = _race(lambda: receive(replies[0]), lambda: receive(replies[1]))
    assert outcomes.count("") == 1 and "changed" in "".join(outcomes)
    winner = replies[outcomes.index("")]
    receipt = RetainedReceipt.objects.get()
    assert receipt.dispatch == sent and receipt.recorded_by == winner["actor"]
    assert receipt.reference == winner["reference"]
    assert receipt.missing == winner["missing"] and receipt.damaged == winner["damaged"]
    event = AuditEvent.objects.get(action="retained.received")
    assert event.actor == receipt.recorded_by and event.object_id == str(receipt.pk)
    assert event.after["shipment"] == shipment.pk
    assert event.after["missing"] == len(receipt.missing)
    assert event.after["damaged"] == len(receipt.damaged)


def test_shipment_history_is_paged_without_per_row_reads(
    approved, team, client, django_assert_max_num_queries
):
    for _ in range(25):
        earlier = outbound.pack(**approved)
        outbound.cancel(**address(earlier), reason="Repack")
    current = outbound.pack(**approved)
    send(current)
    outbound.receive(**address(current), reference="R1", missing=["P-01"], damaged=[])
    client.force_login(team.receiver)
    url = reverse("disposition", args=[team.study.pk])
    with django_assert_max_num_queries(32):
        response = client.get(url)
    assert response.context["shipments"].paginator.count == 26
    assert b"Follow-up required" in response.content
    last = client.get(url, {"shipments": 2}).context["shipments"]
    assert len(last) == 1 and last[0].status == "Cancelled"
