"""Small domain fixtures shared by downstream app tests."""

from uuid import uuid4

from django.utils import timezone

from specimens.models import Specimen


def make_specimen(visit, *, barcode=None, requirement=None):
    requirement = requirement or visit.requirements().first()
    return Specimen.objects.create(
        visit=visit,
        requirement=requirement,
        barcode=barcode or f"DEMO-{uuid4().hex}",
        specimen_type=requirement.specimen_type,
        status=Specimen.Status.ACCEPTED,
        received_at=timezone.now(),
    )


def manifest(visit, prefix="CODE"):
    from datetime import timedelta

    return {
        "visit_id": visit.pk,
        "reference": f"REF-{prefix}",
        "dispatched_at": timezone.now() - timedelta(days=1),
        "barcodes": {req.pk: f"{prefix}-{index}" for index, req in enumerate(visit.requirements())},
    }


def arrival(specimen):
    from datetime import timedelta

    return {
        "specimen_id": specimen.pk,
        "barcode": specimen.barcode,
        "expected_revision": specimen.revision,
        "received_at": timezone.now() - timedelta(hours=1),
        "decision": "accepted",
        "location": "Receiving",
    }
