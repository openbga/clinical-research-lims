"""Receiving through HTTP, including the role and study boundary."""

import pytest
from django.urls import reverse

from specimens import services
from specimens.models import ASSIGNMENT_REASONS, Discrepancy, Specimen
from studies.models import StudyMember
from studies.tests.factories import make_visit

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db


def route(name, obj):
    return reverse(name, args=[obj.pk])


def shown(response, *labels):
    assert response.status_code == 200
    for label in labels:
        assert label in response.content.decode(), label


def test_record_dispatch_receipt_and_custody(client, receiver, visit):
    client.force_login(receiver)
    reconcile = route("reconcile-visit", visit)
    shown(client.get(reconcile), "Awaiting dispatch", "Record dispatch")
    url = route("specimen-dispatch", visit)
    shown(client.get(url), "Dispatch time", "Manifest reference")
    first, second = visit.requirements()
    response = client.post(
        url,
        {
            "reference": "R10",
            "dispatched_at": "2020-02-01T09:00",
            f"barcode_{first.pk}": "ABC1",
            f"barcode_{second.pk}": "ABC2",
        },
    )
    assert response.status_code == 302 and response.url == reconcile
    shown(client.get(reconcile), "R10", "Awaiting receipt", "ABC1", "ABC2")
    shown(client.get(reverse("specimen-list"), {"q": "r10"}), "ABC1", "ABC2")
    line = visit.specimens.get(barcode="ABC1")
    detail = route("specimen-detail", line)
    shown(client.get(detail), "Record receipt", "Mark missing", "In transit")
    receipt = route("specimen-receive", line)
    shown(client.get(receipt), "Receipt location", "Hold as unsuitable")
    data = {
        "expected_revision": 1,
        "barcode": "ABC1",
        "received_at": "2020-02-01T10:00",
        "location": "Dock",
        "decision": "accepted",
        "temperature": "unknown",
    }
    shown(client.post(receipt, {**data, "barcode": "ABC2"}), "does not match")
    assert client.post(receipt, data).url == detail
    shown(client.get(detail), "Accepted", "Dock", "Record custody transfer", "Record aliquot")
    assert b"ABC1" not in client.get(reverse("specimen-list"), {"status": "declared"}).content
    custody = route("specimen-custody", line)
    shown(client.get(custody), "Transfer time")
    data = {"expected_revision": 2, "occurred_at": "2020-02-01T10:15", "location": "New location"}
    assert client.post(custody, data).url == detail
    shown(client.post(custody, data), "This record changed")
    aliquot = route("specimen-aliquot", line)
    shown(client.get(aliquot), "Aliquot barcode")
    response = client.post(aliquot, {**data, "expected_revision": 3, "barcode": "ABC1Q"})
    assert response.url == route("specimen-detail", line.aliquots.get())
    shown(client.get(response.url), "ABC1Q", "Parent specimen", "ABC1")
    shown(client.get(detail), "New location", "Aliquots", "ABC1Q")


def test_follow_up_and_resolve_site_reply(client, receiver, visit, site_user):
    services.dispatch(actor=site_user, **manifest(visit))
    client.force_login(receiver)
    line = visit.specimens.first()
    detail = route("specimen-detail", line)
    missing = route("specimen-missing", line)
    shown(client.get(missing), "Mark missing")
    assert client.post(missing, {"expected_revision": 1, "reason": "No container"}).url == detail
    issue = line.discrepancies.get()
    shown(client.get(detail), "No container", "Assign discrepancy", "Record receipt")
    queue = reverse("discrepancy-list")
    shown(client.get(queue, {"state": "unassigned"}), line.barcode)
    assign = route("discrepancy-assign", issue)
    shown(client.get(assign), "Assign to", "Assignment reason")
    assert (
        client.post(
            assign,
            {
                "expected_revision": 1,
                "assignee": receiver.pk,
                "reason": next(iter(ASSIGNMENT_REASONS)),
            },
        ).url
        == detail
    )
    shown(client.get(queue, {"state": "mine"}), line.barcode)
    assert line.barcode.encode() not in client.get(queue, {"state": "unassigned"}).content
    resolution = route("discrepancy-resolve", issue)
    shown(client.get(resolution), "No receipt")
    services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Site confirmed")
    shown(client.get(queue, {"state": "answered", "kind": "missing"}), line.barcode)
    shown(client.get(resolution), "Site confirmed")
    shown(
        client.post(resolution, {"expected_revision": 2, "reason": "Old view"}),
        "This record changed",
    )
    assert (
        client.post(resolution, {"expected_revision": 3, "reason": "Final finding"}).url == detail
    )
    page = client.get(detail)
    shown(
        page,
        "Final finding",
        "Site confirmed",
        "Resolved without receipt",
        "Missing on arrival · Assigned to receiving",
        "Awaiting receipt to Missing",
    )
    assert route("specimen-receive", line).encode() not in page.content
    assert line.barcode.encode() not in client.get(queue, {"state": "open"}).content
    shown(client.get(queue, {"state": "resolved"}), line.barcode)


def test_unexpected_arrival_never_fills_an_expected_line(client, receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    client.force_login(receiver)
    extra = route("specimen-unexpected", visit)
    shown(client.get(extra), "Reason for hold")
    data = {
        "barcode": "ABC-X",
        "specimen_type": "Other",
        "received_at": visit.shipment.dispatched_at.isoformat(),
        "location": "Dock",
        "reason": "Missing from manifest",
    }
    response = client.post(extra, data)
    item = visit.specimens.get(barcode="ABC-X")
    assert response.url == route("specimen-detail", item)
    shown(
        client.get(route("reconcile-visit", visit)),
        "Additional arrivals",
        "ABC-X",
        "Open discrepancies",
    )
    shown(client.get(response.url), "On hold", "Missing from manifest")
    assert visit.specimens.filter(status=Specimen.Status.DECLARED).count() == 2
    issue = Discrepancy.objects.get()
    shown(client.get(route("discrepancy-resolve", issue)), "Reject container")


def test_staff_roles_and_study_scopes_on_read_and_write(client, receiver, visit, account):
    services.dispatch(actor=receiver, **manifest(visit))
    line = services.receive(actor=receiver, **arrival(visit.specimens.first()))
    detail = route("specimen-detail", line)
    reader = account("viewer", "analyst")
    StudyMember.objects.create(study=visit.participant.study, user=reader)
    client.force_login(reader)
    page = client.get(detail)
    shown(page, route("result-detail", line))
    assert route("specimen-aliquot", line).encode() not in page.content
    assert client.post(route("specimen-aliquot", line), {}).status_code == 403
    outsider = account("other", "client_services")
    client.force_login(outsider)
    assert line.barcode.encode() not in client.get(reverse("specimen-list")).content
    assert client.get(detail).status_code == 404
    assert client.post(route("specimen-aliquot", line), {}).status_code == 404
    assert client.get(route("reconcile-visit", visit)).status_code == 404


def test_receiving_queues_have_bounded_query_counts(
    receiver, client, django_assert_max_num_queries
):
    for _ in range(13):
        visit = make_visit(receiver)
        values = manifest(visit)
        values["barcodes"] = dict.fromkeys(values["barcodes"], "")
        services.dispatch(actor=receiver, **values, confirm_omissions=True)
    client.force_login(receiver)
    for name in ("specimen-list", "discrepancy-list"):
        with django_assert_max_num_queries(42):
            response = client.get(reverse(name))
        page = response.context["page_obj"]
        assert len(page) == 25
        assert page.paginator.count == 26
