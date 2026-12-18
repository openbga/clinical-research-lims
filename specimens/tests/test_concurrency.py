"""Simultaneous users must not overwrite a declaration or an unseen site reply."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connections

from specimens import services
from specimens.models import CustodyEvent, Shipment, Specimen
from studies.tests.factories import make_visit

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db(transaction=True)


def _race(first, second):
    ready = Barrier(2, timeout=10)

    def attempt(operation):
        try:
            ready.wait()
            operation()
        except ValidationError as error:
            return str(error)
        else:
            return ""
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        return tuple(pool.map(attempt, (first, second)))


def test_overlapping_barcodes_on_two_studies_save_one_complete_manifest(receiver, visit):
    other = make_visit(receiver, code="OTHER-STUDY")
    first = manifest(visit)
    second = manifest(other)
    # The reservation order must not depend on which requirement appears first on the form.
    second["barcodes"] = dict(
        zip(second["barcodes"], reversed(second["barcodes"].values()), strict=True)
    )
    outcomes = _race(
        lambda: services.dispatch(actor=receiver, **first),
        lambda: services.dispatch(actor=receiver, **second),
    )
    assert outcomes.count("") == 1
    assert "unavailable" in "".join(outcomes)
    saved = Shipment.objects.get()
    assert saved.visit.specimens.count() == Specimen.objects.count() == 2
    assert CustodyEvent.objects.count() == 2


def test_late_arrival_cannot_close_a_missing_question_with_an_unseen_reply(
    receiver, visit, site_user
):
    services.dispatch(actor=site_user, **manifest(visit))
    specimen = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        reason="Absent",
    )
    specimen.refresh_from_db()
    values = arrival(specimen)
    reply_error, receipt_error = _race(
        lambda: services.answer_query(
            actor=site_user, discrepancy_id=issue.pk, answer="Site check"
        ),
        lambda: services.receive(actor=receiver, **values, reason="Late arrival"),
    )
    assert bool(reply_error) != bool(receipt_error)
    assert "changed" in (reply_error or receipt_error)
    issue.refresh_from_db()
    specimen.refresh_from_db()
    if reply_error:
        assert specimen.status == Specimen.Status.ACCEPTED
        assert issue.resolved_by == receiver and not issue.answered_at
    else:
        assert specimen.status == Specimen.Status.MISSING
        assert issue.answered_by == site_user and not issue.resolved_at


def test_studies_competing_for_one_position(receiver, visit):
    from django.utils import timezone

    from specimens import storage
    from specimens.models import StorageBox, StoragePlacement, StorageUnit

    from .factories import make_specimen

    unit = StorageUnit.objects.create(code="U", name="North", condition="ambient")
    box = StorageBox.objects.create(unit=unit, code="B", rows=1, columns=1)
    first = make_specimen(visit)
    second = make_specimen(make_visit(receiver, code="SECOND"))

    def place(specimen):
        storage.store(
            actor=receiver,
            specimen_id=specimen.pk,
            expected_revision=1,
            occurred_at=timezone.now(),
            unit_id=unit.pk,
            box_id=box.pk,
            row=1,
            column=1,
        )

    outcomes = _race(lambda: place(first), lambda: place(second))
    assert outcomes.count("") == 1 and "occupied" in "".join(outcomes)
    assert StoragePlacement.objects.get().specimen == CustodyEvent.objects.get().specimen
    assert sorted(Specimen.objects.values_list("revision", flat=True)) == [1, 2]
