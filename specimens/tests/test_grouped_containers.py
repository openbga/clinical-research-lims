"""Dispatch and custody belong to the container, even with several requested tests."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.roles import MASKING_CAPABILITY
from core.models import AuditEvent
from results.models import RequestDisposition
from results.models import TestRequest as Request
from results.tests.factories import make_grouped_visit
from specimens import services
from specimens.models import CustodyEvent, Discrepancy, Shipment, Specimen
from specimens.selectors import eligible_specimens, portal_specimens
from studies import masking
from studies.models import StudyMember

from .factories import arrival, manifest
from .test_views import route, shown

pytestmark = pytest.mark.django_db

CODES = "MX1, MX2, MX3"


@pytest.fixture
def visit(receiver):
    return make_grouped_visit(receiver)


@pytest.mark.requirement("REC-016")
def test_one_barcode_per_container_even_with_the_same_type(client, visit, receiver):
    client.force_login(receiver)
    first, other = visit.requirements()
    sibling = first.additional_tests.first()
    reconcile = route("reconcile-visit", visit)
    page = client.get(reconcile)
    shown(page, CODES, "MX4")
    assert page.context["required"] == [(first, None), (other, None)]
    action = route("specimen-dispatch", visit)
    form = client.get(action)
    shown(form, f"Matrix A · {CODES} barcode", "Matrix A · MX4 barcode")
    assert form.content.count(b'name="barcode_') == 2
    data = {
        "reference": "GROUPED",
        "dispatched_at": "2020-01-01T09:00",
        f"barcode_{first.pk}": "",
        f"barcode_{other.pk}": "GROUP-4",
        "confirm_omissions": "on",
    }
    for invalid in (
        {f"barcode_{sibling.pk}": "GROUP-2"},
        {f"barcode_{first.pk}": ["GROUP-1", "GROUP-2"]},
    ):
        shown(client.post(action, {**data, **invalid}), "Reload the visit", "GROUP-4", CODES)
    values = manifest(visit)
    values["barcodes"][sibling.pk] = "GROUP-2"
    with pytest.raises(ValidationError, match="requirements"):
        services.dispatch(actor=receiver, **values)
    assert not Shipment.objects.exists()
    assert client.post(action, data).url == reconcile
    omitted, sent = visit.specimens.order_by("requirement_id")
    assert omitted.requirement == first and sent.requirement == other
    assert omitted.test_requests.count() == 3 and sent.test_requests.count() == 1
    assert not omitted.custody_events.exists() and sent.custody_events.count() == 1
    issue = Discrepancy.objects.get()
    assert issue.specimen == omitted and issue.kind == Discrepancy.Kind.NOT_SENT
    page = client.get(reconcile)
    assert page.context["required"] == [(first, omitted), (other, sent)]
    assert page.context["sent"] == page.context["open_queries"] == 1
    assert page.context["received"] == 0 and not page.context["incomplete_manifest"]
    for url in (
        reverse("specimen-list"),
        reverse("discrepancy-list"),
        route("specimen-detail", omitted),
        route("discrepancy-assign", issue),
        route("discrepancy-resolve", issue),
    ):
        shown(client.get(url), CODES)
    services.resolve_query(
        actor=receiver, discrepancy_id=issue.pk, expected_revision=1, reason="Omission confirmed"
    )
    shown(client.get(route("specimen-detail", omitted)), "Resolved without receipt", CODES)
    assert not eligible_specimens().exists() and not RequestDisposition.objects.exists()


@pytest.mark.requirement("REC-030")
def test_late_receipt_and_custody_do_not_multiply_containers(client, receiver, site_user, visit):
    services.dispatch(actor=site_user, **manifest(visit))
    item = visit.specimens.get(requirement__test_code="MX1")
    original = list(item.test_requests.order_by("pk"))
    issue = services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=1, reason="Missing at receipt"
    )
    item.refresh_from_db()
    stale = arrival(item)
    services.answer_query(actor=site_user, discrepancy_id=issue.pk, answer="Sent separately")
    with pytest.raises(ValidationError, match="changed"):
        services.receive(actor=receiver, **stale, reason="Delayed")
    assert not eligible_specimens().exists()
    item.refresh_from_db()
    item = services.receive(actor=receiver, **arrival(item), reason="Arrived separately")
    issue.refresh_from_db()
    assert issue.resolved_by == receiver and issue.answer == "Sent separately"
    movement = dict(
        actor=receiver, specimen_id=item.pk, location="Bench", occurred_at=timezone.now()
    )
    services.record_custody(**movement, expected_revision=item.revision)
    item.refresh_from_db()
    child = services.record_aliquot(**movement, expected_revision=item.revision, barcode="CHILD")
    assert child.parent == item and child.visit == visit
    assert child.specimen_type == item.specimen_type
    extra = services.record_unexpected(
        actor=receiver,
        visit_id=visit.pk,
        barcode="EXTRA",
        specimen_type=item.specimen_type,
        received_at=timezone.now(),
        location="Dock",
        reason="Not declared",
    )
    assert not child.test_requests.exists() and not extra.test_requests.exists()
    assert child not in portal_specimens(site_user)
    assert eligible_specimens().get() == item
    assert list(item.test_requests.order_by("pk")) == original and len(original) == 3
    assert list(item.custody_events.values_list("kind", flat=True)) == [
        "dispatch",
        "receipt",
        "transfer",
    ]
    client.force_login(receiver)
    page = client.get(route("reconcile-visit", visit))
    assert len(page.context["required"]) == page.context["sent"] == 2
    assert page.context["received"] == 1 and page.context["additional"] == [extra]
    assert child.barcode.encode() not in page.content
    detail = client.get(route("specimen-detail", item))
    shown(detail, CODES, "Sent separately", "Arrived separately", "CHILD", "Bench")
    assert not detail.context["result_requests"]
    for action in ("specimen-aliquot", "specimen-custody"):
        shown(client.get(route(action, item)), CODES)


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "held"])
def test_one_timing_decision_governs_every_test(visit, receiver, site_user, client, outcome):
    values = manifest(visit)
    services.dispatch(
        actor=site_user, **values, collected_at=values["dispatched_at"] - timedelta(days=2)
    )
    assert Discrepancy.objects.filter(kind="window").count() == 2
    item = visit.specimens.get(requirement__test_code="MX1")
    client.force_login(receiver)
    shown(client.get(route("specimen-receive", item)), CODES, "Timing hold")
    receipt = arrival(item)
    if outcome == "held":
        receipt.update(decision="held", conditions=["clotted"], reason="Receipt hold")
    item = services.receive(actor=receiver, **receipt)
    assert item.status == ("held" if outcome == "held" else "timing")
    assert not eligible_specimens().exists()
    timing = item.discrepancies.get(kind="window")
    services.resolve_query(
        actor=receiver,
        discrepancy_id=timing.pk,
        expected_revision=timing.revision,
        decision=None if outcome == "held" else outcome,
        reason="Timing reviewed",
    )
    if outcome == "held":
        assert not eligible_specimens().exists()
        hold = item.discrepancies.get(kind="unsuitable")
        services.resolve_query(
            actor=receiver,
            discrepancy_id=hold.pk,
            expected_revision=hold.revision,
            reason="Receipt issue confirmed",
        )
    item.refresh_from_db()
    accepted = outcome == "accepted"
    assert item.status == ("accepted" if accepted else "rejected")
    assert eligible_specimens().filter(pk=item.pk).exists() is accepted
    assert item.test_requests.count() == 3 and not RequestDisposition.objects.exists()
    assert AuditEvent.objects.filter(action="specimen.received").count() == 1


def test_dispatch_audit_failure_rolls_back_created_requests(receiver, visit, monkeypatch):
    audit = services.record_event

    def fail_after_registration(**event):
        if event["action"] == "specimen.registered":
            assert event["obj"].test_requests.count() == 3
            raise RuntimeError("Audit failed")
        audit(**event)

    monkeypatch.setattr(services, "record_event", fail_after_registration)
    with pytest.raises(RuntimeError, match="Audit failed"):
        services.dispatch(actor=receiver, **manifest(visit))
    assert not Shipment.objects.exists() and not Specimen.objects.exists()
    assert not Request.objects.exists() and not CustodyEvent.objects.exists()
    assert not AuditEvent.objects.filter(action="shipment.declared").exists()


@pytest.mark.requirement("REC-020")
def test_site_can_retry_dispatch_after_custody_audit_failure(visit, site_user, monkeypatch):
    shared, single = visit.requirements()
    values = manifest(visit)
    values["barcodes"][shared.pk] = ""
    audit = services.record_event
    events = AuditEvent.objects.filter(object_type__startswith="specimens.")

    def fail_on_custody(**event):
        if event["action"] == "custody.recorded":
            assert Request.objects.count() == 4
            assert Discrepancy.objects.filter(kind="not_sent").exists()
            raise RuntimeError("Custody audit failed")
        audit(**event)

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_on_custody)
        with pytest.raises(RuntimeError, match="Custody audit failed"):
            services.dispatch(actor=site_user, **values, confirm_omissions=True)
    assert not Shipment.objects.exists() and not Specimen.objects.exists()
    assert not Request.objects.exists() and not CustodyEvent.objects.exists()
    assert not Discrepancy.objects.exists() and not events.exists()

    services.dispatch(actor=site_user, **values, confirm_omissions=True)
    shipment = Shipment.objects.get(visit=visit)
    assert shipment.declared_by == site_user
    assert visit.specimens.count() == 2
    omitted = visit.specimens.get(requirement=shared)
    sent = visit.specimens.get(requirement=single)
    assert omitted.status == Specimen.Status.NOT_SENT and omitted.barcode is None
    assert sent.status == Specimen.Status.DECLARED and sent.barcode == values["barcodes"][single.pk]
    assert omitted.test_requests.count() == 3 and sent.test_requests.count() == 1
    issue = Discrepancy.objects.get()
    assert issue.specimen == omitted and issue.kind == Discrepancy.Kind.NOT_SENT
    movement = CustodyEvent.objects.get()
    assert movement.specimen == sent and movement.kind == CustodyEvent.Kind.DISPATCH
    assert events.count() == 5
    for action, record in (
        ("shipment.declared", shipment),
        ("specimen.registered", omitted),
        ("specimen.registered", sent),
        ("discrepancy.opened", issue),
        ("custody.recorded", movement),
    ):
        assert events.get(action=action, object_id=str(record.pk)).actor == site_user


def test_result_links_use_each_request_even_when_a_sibling_is_masked(
    account, client, receiver, visit
):
    reader = account("reader", "supervisor")
    manager = account("manager", "study_manager")
    study = visit.participant.study
    member = StudyMember.objects.create(study=study, user=reader)
    StudyMember.objects.create(study=study, user=manager)
    manager.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    target = dict(actor=manager, study_id=study.pk, intent="protect", test_code="MX2")
    masking.decide(**target, token=masking.confirmation_token(**target), reason="Private rule")
    services.dispatch(actor=receiver, **manifest(visit))
    item = visit.specimens.get(requirement__test_code="MX1")
    detail = route("specimen-detail", item)
    client.force_login(reader)
    assert not client.get(detail).context["result_requests"]
    item = services.receive(actor=receiver, **arrival(item))
    client.force_login(receiver)
    assert not client.get(detail).context["result_requests"]
    client.force_login(reader)
    member.is_active = False
    member.save()
    assert client.get(detail).status_code == 404
    with pytest.raises(PermissionDenied):
        services.record_custody(
            actor=reader,
            specimen_id=item.pk,
            expected_revision=item.revision,
            occurred_at=timezone.now(),
            location="Bay",
        )
    member.is_active = True
    member.save()
    page = client.get(detail)
    shown(page, "Laboratory results")
    assert route("result-detail", item).encode() not in page.content
    assert b"Private rule" not in page.content
    assert len(page.context["result_requests"]) == 3
    for row in item.test_requests.select_related("requirement"):
        url = route("result-request-detail", row)
        assert page.content.count(f'href="{url}"'.encode()) == 1
        link = page.content.decode().split(f'href="{url}"', 1)[1].split("</a>", 1)[0]
        assert f"{item.barcode} · {row.requirement.test_code}" in link
