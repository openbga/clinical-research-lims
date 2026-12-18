"""The laboratory queue reports physical receipt separately from acceptance."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from specimens import services
from specimens.models import Specimen
from studies.models import Visit
from studies.permissions import staff_studies
from studies.scheduling import change_visit_status
from studies.selectors import visit_queue
from studies.tests.factories import make_visit


def declare(staff, visit, *, outside=False):
    sent = timezone.now() - timedelta(minutes=15)
    services.dispatch(
        actor=staff,
        visit_id=visit.pk,
        reference="SHIP",
        dispatched_at=sent,
        collected_at=sent - timedelta(days=3) if outside else None,
        barcodes={r.pk: f"RECEIPT-{visit.pk}-{r.pk}" for r in visit.requirements()},
    )


def receive(staff, line, *, hold=False):
    return services.receive(
        actor=staff,
        specimen_id=line.pk,
        expected_revision=line.revision,
        barcode=line.barcode,
        received_at=timezone.now(),
        location="Receiving",
        decision=Specimen.Status.HELD if hold else Specimen.Status.ACCEPTED,
        conditions=["clotted"] if hold else [],
        reason="Container needs review" if hold else "",
    )


def test_progress_ignores_extra_containers_and_aliquots_and_counts_open_questions(staff, client):
    actor = staff("supervisor", "supervisor")
    visit = make_visit(actor)
    declare(actor, visit)
    first, second = visit.specimens.order_by("pk")
    accepted = receive(actor, first)
    services.record_aliquot(
        actor=actor,
        specimen_id=accepted.pk,
        expected_revision=accepted.revision,
        barcode="CHILD",
        occurred_at=timezone.now(),
        location="Storage",
    )
    services.record_unexpected(
        actor=actor,
        visit_id=visit.pk,
        barcode="EXTRA",
        specimen_type="Extra",
        received_at=timezone.now(),
        location="Receiving",
        reason="Extra arrival",
    )
    rows = visit_queue(staff_studies(actor))
    row = rows.get()
    assert (row.expected, row.received, row.accepted, row.open_count) == (2, 1, 1, 1)
    held = receive(actor, second, hold=True)
    row = rows.get()
    assert (row.received, row.accepted, row.open_count) == (2, 1, 2)
    issue = held.discrepancies.get()
    services.resolve_query(
        actor=actor,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="Rejected after review",
    )
    row = rows.get()
    assert (row.received, row.accepted, row.open_count) == (2, 1, 1)
    client.force_login(actor)
    queue = reverse("visit-list")
    assert list(client.get(queue, {"attention": "incomplete"}).context["page_obj"]) == []
    assert list(client.get(queue, {"attention": "open"}).context["page_obj"]) == [visit]


def test_attention_filters_omit_pending_stopped_and_unassigned_visits(staff, client):
    actor = staff("supervisor", "supervisor")
    other = staff("other", "client_services")
    first = make_visit(actor)
    declare(actor, first, outside=True)
    receive(actor, first.specimens.first(), hold=True)
    second = make_visit(actor)
    declare(actor, second)
    pending = make_visit(actor)
    cancelled = make_visit(actor)
    change_visit_status(
        actor=actor,
        study_id=cancelled.participant.study_id,
        visit_id=cancelled.pk,
        status=Visit.Status.CANCELLED,
        expected_revision=cancelled.revision,
        reason="Withdrawn",
    )
    hidden = make_visit(other, code="NOT-ASSIGNED")
    declare(other, hidden, outside=True)
    client.force_login(actor)
    queue = reverse("visit-list")
    result = client.get(queue, {"attention": "open"})
    (row,) = result.context["page_obj"]
    # The same held line has two questions. The other line has a timing question as well.
    assert row.pk == first.pk and row.open_count == 3
    assert (row.expected, row.received, row.accepted) == (2, 1, 0)
    html = result.content.decode()
    assert reverse("reconcile-visit", args=[first.pk]) in html
    assert "NOT-ASSIGNED" not in html
    assert set(client.get(queue, {"attention": "incomplete"}).context["page_obj"]) == {
        first,
        second,
    }
    assert list(client.get(queue, {"dispatch": "pending"}).context["page_obj"]) == [pending]
    for filters in [
        {"dispatch": "pending", "attention": "incomplete"},
        {"status": "cancelled", "attention": "open"},
        {"attention": "unknown"},
        {"study": hidden.participant.study_id},
        {"date_from": "2026-02-01", "date_to": "2026-01-01"},
    ]:
        assert not list(client.get(queue, filters).context["page_obj"])
