"""Invented stock and visit kits for the demonstration laboratory."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone

from accounts.models import User
from core.audit import record_event, snapshot
from specimens import services as specimens
from specimens.models import Specimen
from studies.scheduling import register_participant
from studies.services import enable_lab_kits

from . import resupply, services, shipments
from .assembly import assemble, review
from .definitions import approve_definition, create_definition
from .models import (
    AssembledKit,
    BatchLot,
    BatchReview,
    ContainerCode,
    KitBatch,
    Lot,
    Shipment,
    ShipmentItem,
    ShipmentOutcome,
)


def seed_setup(ctx):
    """No configuration needed."""


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    supervisor = User.objects.get(username="demo_supervisor")
    receiver = User.objects.get(username="demo_client_services")
    today = ctx.day or timezone.localdate()
    materials = {}
    lots = {}
    for code, description, unit, number, days, count in (
        ("KM-01", "Collection tube", "tube", "KT-101", 24, "120"),
        ("KM-02", "Secondary container", "container", "KT-202", 180, "40"),
        ("KM-03", "Transport box", "box", "KT-303", None, "25"),
        ("KM-04", "Requisition sheet", "sheet", "KT-404", None, "60"),
    ):
        material = services.save_material(
            actor=supervisor,
            code=code,
            description=description,
            unit=unit,
            storage="Dry",
            expires=days is not None,
        )
        lot = services.receive_lot(
            actor=receiver,
            material_id=material.pk,
            number=number,
            received=today - timedelta(days=7),
            reference=f"REF-{number}",
            expiry=today + timedelta(days=days) if days else None,
            quantity=Decimal(count),
        )
        lots[material.pk] = lot
        materials[code] = lot.material  # The first receipt advances the material revision.
        if code == "KM-02":
            services.change_state(
                actor=supervisor,
                lot_id=lot.pk,
                state=Lot.State.QUARANTINED,
                reason="Packaging damaged on arrival.",
            )

    manager = User.objects.get(username="demo_study_manager")
    study = ctx.created["studies"]["AURORA-01"]
    for protocol in study.protocols.filter(published_at__isnull=False).order_by("number"):
        plan = protocol.plans.get(name="Baseline")
        definition = create_definition(
            actor=manager,
            plan=plan,
            code="AUR-BASE",
            agreement=f"AUR-AGR-{protocol.number}",
            reason=f"Baseline kit for protocol {protocol.label}.",
            containers={
                item.pk: (materials["KM-01"], Decimal(1))
                for item in plan.requirements.filter(container__isnull=True)
            },
            extras=[(materials["KM-04"], Decimal(1)), (materials["KM-03"], Decimal(1))],
        )
        definition = approve_definition(
            actor=supervisor,
            definition=definition,
            expected_revision=definition.revision,
            reason="Checked against the agreed baseline kit list.",
        )

    enable_lab_kits(
        actor=manager, study_id=study.pk, reason="Trace containers supplied under AUR-AGR-2."
    )
    _trace_examples(today, definition, lots, materials["KM-01"], manager, receiver, supervisor)

    def checked_batch(count):
        # The preceding batch advanced the revision of each lot it used.
        for lot in lots.values():
            lot.refresh_from_db()
        batch = assemble(
            receiver,
            definition,
            count=count,
            choices={line.pk: lots[line.material_id] for line in definition.lines.all()},
        )
        review(supervisor, batch, accepted=True)
        return batch

    _site_stock(today, definition, checked_batch(2), manager, receiver)
    checked_batch(5)  # Ready to send when the site requests more.


def _site_stock(today, definition, batch, manager, receiver):
    """Two kits on hand for three upcoming baseline visits."""
    link = definition.study.study_sites.get(code="S01")
    shipment = shipments.dispatch(
        receiver,
        link,
        kits=list(batch.kits.all()),
        reference="AUR-BOX-02",
        dispatched_at=timezone.now(),
        expected_address=shipments.address(link.site),
    )
    shipments.confirm(
        User.objects.get(username="demo_client"),
        shipment,
        received_on=timezone.localdate(shipment.dispatched_at),
        outcomes={item.pk: (ShipmentOutcome.State.RECEIVED, "") for item in shipment.items.all()},
    )
    resupply.set_minimum(
        manager,
        link,
        definition,
        quantity=3,
        expected_id=None,
        reason="Keep three baseline kits at the site.",
    )
    for code, days in [("A-009", 7), ("A-010", 14), ("A-011", 21)]:
        register_participant(
            actor=manager,
            study_id=link.study_id,
            protocol_id=definition.plan.protocol_id,
            site_id=link.site_id,
            code=code,
            reference_on=today + timedelta(days=days),
        )


def _previous_shipment(today, definition, link, lots, receiver, supervisor):
    """Load a historical shipment in the locked, fresh demo only.

    Live assembly and dispatch rightly refuse expired lots. Keep the original dates for
    this fixture on insert, with the normal reservations and audit events. The remaining
    stock and the site's confirmation go through the usual services.
    """
    sent = timezone.make_aware(datetime.combine(today - timedelta(days=5), time(11)))
    lines = list(definition.lines.all())
    batch = KitBatch(
        definition=definition,
        assembler=receiver,
        assembled_at=sent - timedelta(hours=2),
        count=2,
        expiry=min(
            lots[line.material_id].expiry for line in lines if lots[line.material_id].expiry
        ),
    )
    batch.save_base(raw=True, force_insert=True)
    components = []
    for line in lines:
        lot = lots[line.material_id]
        components.append(
            BatchLot.objects.create(
                batch=batch, line=line, lot=lot, number=lot.number, expiry=lot.expiry
            )
        )
        lots[line.material_id] = services.adjust_stock(
            actor=receiver,
            lot_id=lot.pk,
            quantity=lot.quantity - batch.count * line.quantity,
            reason="Stock used by the earlier demonstration shipment.",
        )
    kits = []
    for index in (7, 8):
        kit = AssembledKit.objects.create(batch=batch, code=f"K{index:012d}")
        kits.append(kit)
        for position, line in enumerate(lines, start=1):
            if line.container_id:
                ContainerCode.objects.create(
                    kit=kit, line=line, code=f"C{index:010d}{position:02d}"
                )
    record_event(
        actor=receiver,
        obj=batch,
        action="kit.assembled",
        after={**snapshot(batch), "components": [snapshot(c) for c in components]},
    )
    check = BatchReview(
        batch=batch, reviewer=supervisor, accepted=True, reviewed_at=sent - timedelta(hours=1)
    )
    check.save_base(raw=True, force_insert=True)
    record_event(actor=supervisor, obj=batch, action="kit.checked", after=snapshot(check))
    shipment = Shipment.objects.create(
        sender=receiver,
        study_site=link,
        reference="AUR-BOX-01",
        dispatched_at=sent,
        destination=shipments.address(link.site),
    )
    items = [ShipmentItem.objects.create(shipment=shipment, kit=kit) for kit in kits]
    record_event(
        actor=receiver,
        obj=shipment,
        action="kit.sent",
        after={**snapshot(shipment), "items": [snapshot(item) for item in items]},
    )
    return shipment


def _trace_examples(today, definition, lots, tubes, manager, receiver, supervisor):
    study = definition.study
    link = study.study_sites.get(code="S01")
    site = User.objects.get(username="demo_client")
    previous = services.receive_lot(
        actor=receiver,
        material_id=tubes.pk,
        number="KT-100",
        reference="REF-KT-100",
        received=today - timedelta(days=7),
        expiry=today - timedelta(days=2),
        quantity=Decimal(4),
    )
    shipment = _previous_shipment(
        today, definition, link, {**lots, tubes.pk: previous}, receiver, supervisor
    )
    shipments.confirm(
        site,
        shipment,
        received_on=today - timedelta(days=4),
        outcomes={item.pk: (ShipmentOutcome.State.RECEIVED, "") for item in shipment.items.all()},
    )
    # The same batch was in date on the first visit and expired by the second.
    for item, code, days in zip(shipment.items.all(), ("A-007", "A-008"), (3, 1), strict=True):
        day = today - timedelta(days=days)
        participant = register_participant(
            actor=manager,
            study_id=study.pk,
            protocol_id=definition.plan.protocol_id,
            site_id=link.site_id,
            code=code,
            reference_on=day,
        )
        visit = participant.visits.get()
        collected = timezone.make_aware(datetime.combine(day, time(10)))
        barcodes = {c.line.container_id: c.code for c in item.kit.containers.select_related("line")}
        if code == "A-008":
            barcodes[visit.requirements().get(test_code="MX2").pk] = "AUR-008-LOCAL"
        specimens.dispatch(
            actor=site,
            visit_id=visit.pk,
            reference=f"MAN-{code}",
            collected_at=collected,
            dispatched_at=collected + timedelta(minutes=30),
            barcodes=barcodes,
        )
        for sample in visit.specimens.all():
            specimens.receive(
                actor=receiver,
                specimen_id=sample.pk,
                expected_revision=sample.revision,
                barcode=sample.barcode,
                received_at=collected + timedelta(minutes=90),
                location="Receiving desk",
                decision=Specimen.Status.ACCEPTED,
                temperature="as_required",
            )
    services.change_state(
        actor=supervisor,
        lot_id=previous.pk,
        state=Lot.State.WITHDRAWN,
        reason="Check all containers collected from this demonstration lot.",
    )
