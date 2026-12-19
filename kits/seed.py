"""Invented stock and visit kits for the demonstration laboratory."""

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from accounts.models import User

from . import services
from .assembly import assemble, review
from .definitions import approve_definition, create_definition
from .models import Lot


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

    # Use the latest published baseline. Repeated lines can share the same lot.
    batch = assemble(
        receiver,
        definition,
        count=5,
        choices={line.pk: lots[line.material_id] for line in definition.lines.all()},
    )
    review(supervisor, batch, accepted=True)
