"""The tour keeps each baseline visit on its own approved kit after amendment."""

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.models import User
from core import seeding
from kits import shipments, stock
from kits.definitions import current_kit
from kits.models import KitDefinition, Lot, Shipment
from specimens.models import Discrepancy, Specimen
from studies.models import Visit


@pytest.mark.requirement("KIT-067")
@pytest.mark.django_db
def test_baseline_kits_follow_the_published_plan(monkeypatch, client):
    monkeypatch.setenv("DEMO_PASSWORD", "example-demo-test-only")
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "kits"))
    call_command("seed_demo", verbosity=0)
    call_command("seed_demo", verbosity=0)
    assert KitDefinition.objects.count() == 2

    for participant, version, other_version in [("A-004", 1, 2), ("A-005", 2, 1)]:
        visit = Visit.objects.get(participant__code=participant, plan__day=1)
        kit = current_kit(visit.plan)
        assert kit.code == "AUR-BASE" and kit.version == version
        assert kit.lines.count() == 4
        assert set(
            kit.lines.filter(container__isnull=False).values_list("container_id", flat=True)
        ) == set(visit.requirements().values_list("pk", flat=True))
        assert set(
            kit.lines.filter(container__isnull=True).values_list("description", flat=True)
        ) == {"Requisition sheet", "Transport box"}

        url = reverse("portal-visit", args=[visit.pk])
        client.force_login(User.objects.get(username="demo_client_site"))
        response = client.get(url)
        assert response.status_code == 200
        page = strip_tags(response.content.decode())
        assert f"AUR-BASE · Version {version}" in page
        assert f"AUR-BASE · Version {other_version}" not in page
        assert kit.agreement not in page and "Requisition sheet" not in page
        client.force_login(User.objects.get(username="demo_client"))
        assert client.get(url).status_code == 404

    follow_up = Visit.objects.get(participant__code="A-001", plan__day=2)
    response = client.get(reverse("portal-visit", args=[follow_up.pk]))
    assert response.status_code == 200 and b"AUR-BASE" not in response.content


@pytest.mark.requirement("KIT-070")
@pytest.mark.django_db
def test_kit_receipts_before_and_after_expiry(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "example-demo-test-only")
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "kits"))
    call_command("seed_demo", verbosity=0)
    shipment = Shipment.objects.get(reference="AUR-BOX-01")
    assert shipment.study_site.study.uses_lab_kits
    assert shipment.receipt.confirmed_by.username == "demo_client"
    lot = Lot.objects.get(number="KT-100")
    assert lot.state == Lot.State.WITHDRAWN and lot.quantity == 0
    first = Visit.objects.get(participant__code="A-007")
    second = Visit.objects.get(participant__code="A-008")
    assert first.shipment.collection_date < lot.expiry < second.shipment.collection_date
    assert first.specimens.filter(status=Specimen.Status.ACCEPTED).count() == 2
    assert second.specimens.filter(status=Specimen.Status.KIT).count() == 2
    expired = second.specimens.get(kit_container__isnull=False)
    assert expired.discrepancies.get().kind == Discrepancy.Kind.KIT_EXPIRED
    unknown = second.specimens.get(barcode="AUR-008-LOCAL")
    assert unknown.kit_container_id is None
    assert unknown.discrepancies.get().kind == Discrepancy.Kind.KIT_UNKNOWN
    kit = expired.kit_container.kit
    assert kit.shipment_item.shipment == shipment
    assert kit.batch.expiry == lot.expiry
    assert kit.batch.assembled_at < kit.batch.review.reviewed_at < shipment.dispatched_at
    assert kit.batch.review.accepted and kit.batch.review.reviewer != kit.batch.assembler
    assert kit.batch.components.get(line=expired.kit_container.line).lot == lot


@pytest.mark.django_db
def test_site_shortage_and_five_kits_ready_for_resupply(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "example-demo-test-only")
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "kits"))
    call_command("seed_demo", verbosity=0)
    call_command("seed_demo", verbosity=0)
    definition = KitDefinition.objects.get(code="AUR-BASE", version=2)
    staff = User.objects.get(username="demo_client_services")
    site = User.objects.get(username="demo_client")
    for rows in (stock.rows(staff), stock.rows(site, portal=True)):
        row = rows.get(code="S01", definition_id=definition.pk)
        assert row.shortage
        assert (row.usable, row.minimum, row.coming) == (2, 3, 3)
        assert (row.expiring, row.used, row.discarded) == (2, 2, 0)
    assert shipments.available_kits(staff).filter(batch__definition=definition).count() == 5
