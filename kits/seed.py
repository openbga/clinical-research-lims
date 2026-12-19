"""Invented stock for the demonstration laboratory."""

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from accounts.models import User

from . import services
from .models import Lot


def seed_setup(ctx):
    """No configuration needed."""


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    supervisor = User.objects.get(username="demo_supervisor")
    receiver = User.objects.get(username="demo_client_services")
    today = ctx.day or timezone.localdate()
    for code, description, unit, number, days, count in (
        ("KM-01", "Collection tube", "tube", "KT-101", 24, "120"),
        ("KM-02", "Secondary container", "container", "KT-202", 180, "40"),
        ("KM-03", "Transport box", "box", "KT-303", None, "25"),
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
        if code == "KM-02":
            services.change_state(
                actor=supervisor,
                lot_id=lot.pk,
                state=Lot.State.QUARANTINED,
                reason="Packaging damaged on arrival.",
            )
