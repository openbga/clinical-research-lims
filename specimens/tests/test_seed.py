"""The synthetic tour presents a mix of staff and portal decisions."""

import pytest
from django.core.management import call_command

from accounts.models import User
from core import seeding
from specimens.models import Discrepancy, RetainedShipment, Specimen
from specimens.selectors import eligible_specimens, portal_discrepancies, portal_specimens


@pytest.mark.django_db
def test_fresh_seed_includes_scoped_records_and_rerun_is_idempotent(monkeypatch):
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "specimens"))
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    assert eligible_specimens().count() == 14
    assert eligible_specimens().filter(visit__participant__study__code="ORBIT-02").count() == 2
    assert Specimen.objects.filter(status="declared").count() == 3
    assert Discrepancy.objects.filter(resolved_at__isnull=True).count() == 3
    hospital = User.objects.get(username="demo_client_site")
    site = User.objects.get(username="demo_client")
    assert portal_discrepancies(hospital).get().kind == "not_sent"
    assert portal_discrepancies(site).filter(answered_at__isnull=False).count() == 1
    assert not portal_specimens(site).filter(parent__isnull=False).exists()
    held = portal_specimens(site).get(barcode="AUR-006-B")
    assert held.requirement.storage_condition == "frozen" and held.status == "held"
    assert "Outside the requirement" in held.discrepancies.get().display_question
    assert eligible_specimens().get(barcode="AUR-001-A").arrival.conditions == ["haemolysed"]
    stored = Specimen.objects.get(barcode="AUR-001-B")
    assert stored.placement.location == "FZ-01 · BOX-2 · 1,1"
    assert list(
        stored.custody_events.filter(unit__isnull=False).values_list("kind", "location")
    ) == [
        ("store", "FZ-01 · BOX-1 · 1,1"),
        ("move", "FZ-01 · BOX-2 · 1,1"),
    ]
    count = Specimen.objects.count()
    call_command("seed_demo", verbosity=0)
    assert Specimen.objects.count() == count


@pytest.mark.django_db
def test_demo_maintains_one_packed_shipment_in_storage(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    shipment = RetainedShipment.objects.get()
    assert shipment.instruction.study.code == "AURORA-01"
    assert shipment.instruction.reference == "SHIP-01"
    assert shipment.instruction.approval.approved_by.username == "demo_supervisor"
    assert shipment.packed_by.username == "demo_client_services"
    assert shipment.destination == "DEPOT-01" and shipment.condition == "ambient"
    assert shipment.packing
    lines = shipment.lines.select_related(
        "item__specimen__placement__box", "item__specimen__placement__unit"
    ).order_by("item__specimen__barcode")
    assert [line.item.specimen.barcode for line in lines] == [
        "AUR-001-A",
        "AUR-001-A-01",
        "AUR-002-A",
    ]
    for column, line in enumerate(lines, 1):
        specimen = line.item.specimen
        assert specimen.revision == line.revision
        assert specimen.placement.location == line.location == f"AM-01 · BOX-4 · 1,{column}"
    call_command("seed_demo", verbosity=0)
    assert RetainedShipment.objects.get() == shipment
