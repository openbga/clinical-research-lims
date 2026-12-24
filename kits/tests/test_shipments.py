"""A kit leaves stock only once. Site evidence and staff follow-up stay separate."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from core.audit import record_event
from core.models import AuditEvent
from kits import assembly, definitions, services, shipments
from kits.models import (
    Lot,
    Material,
    Shipment,
    ShipmentItem,
    ShipmentOutcome,
    ShipmentReceipt,
    ShipmentResolution,
)
from kits.tests.test_assembly import choices, ready_kit
from kits.tests.test_inventory import staff
from specimens.services import dispatch as dispatch_specimens
from studies.locking import StudyLocked
from studies.models import StudyCloseout, StudySite
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


def shipment_team(*, checked=True, expires=True):
    receiver = staff("client_services")
    supervisor = staff("supervisor")
    visit = make_visit(receiver, supervisor)
    link = visit.participant.study.study_sites.get()
    link.site.address_line1 = "5 Example Avenue"
    link.site.city = "Sample City"
    link.site.save()
    portal = User.objects.create_user("portal", "portal@example.invalid", client=link.site.client)
    grant = PortalAccess.objects.create(user=portal, client=portal.client)
    grant.sites.add(link.site)
    material = Material.objects.create(
        code="B1", description="Blue cap", unit="each", storage="Dry", expires=expires
    )
    lot = services.receive_lot(
        actor=receiver,
        material_id=material.pk,
        number="CAP-1",
        quantity=Decimal("7.500"),
        received=timezone.localdate(),
        expiry=timezone.localdate() + timedelta(days=30) if expires else None,
        reference="REF-1",
    )
    definition = ready_kit(supervisor, visit, lot.material)
    batch = assembly.assemble(receiver, definition, count=3, choices=choices(definition, lot))
    if checked:
        assembly.review(supervisor, batch, accepted=True)
    return SimpleNamespace(
        visit=visit,
        receiver=receiver,
        supervisor=supervisor,
        portal=portal,
        grant=grant,
        link=link,
        batch=batch,
        kits=list(batch.kits.all()),
        lot=lot,
    )


@pytest.fixture
def team():
    return shipment_team()


def send(team, actor=None, **changes):
    fields = dict(
        kits=team.kits,
        reference="BOX-1",
        dispatched_at=timezone.now(),
        expected_address=shipments.address(team.link.site),
    )
    return shipments.dispatch(actor or team.receiver, team.link, **(fields | changes))


def receive(team, shipment, actor=None, **changes):
    fields = dict(
        received_on=timezone.localdate(),
        outcomes={item.pk: ("received", "") for item in shipment.items.all()},
    )
    return shipments.confirm(actor or team.portal, shipment, **(fields | changes))


@pytest.mark.requirement("KIT-023")
def test_dispatch_receipt_and_resolution_keep_the_original_evidence(team):
    assert list(shipments.destinations(team.receiver)) == [team.link]
    assert list(shipments.available_kits(team.supervisor)) == team.kits
    assert Lot.objects.get().quantity == 0  # Assembly already consumed the last of this lot.
    shipment = send(team)
    ClientSite.objects.filter(pk=team.link.site_id).update(city="Changed")
    shipment.refresh_from_db()
    assert shipment.destination == "5 Example Avenue, Sample City"
    assert not shipments.available_kits(team.receiver).exists()
    with pytest.raises(ValidationError, match="available"):
        send(team, expected_address="5 Example Avenue, Changed")
    assert list(shipments.staff_shipments(team.supervisor)) == [shipment]
    assert list(shipments.portal_shipments(team.portal)) == [shipment]
    first, second, third = shipment.items.all()
    with pytest.raises(ValidationError, match="no open"):
        shipments.resolve(team.receiver, second, reason="Early")
    receipt = receive(
        team,
        shipment,
        outcomes={
            first.pk: ("received", ""),
            second.pk: ("missing", "Box short"),
            third.pk: ("damaged", "Broken cover"),
        },
    )
    assert receipt.confirmed_by == team.portal
    with pytest.raises(ValidationError, match="already"):
        receive(team, shipment)
    with pytest.raises(ValidationError, match="no open"):
        shipments.resolve(team.supervisor, first, reason="Unneeded")
    with pytest.raises(ValidationError, match="reason"):
        shipments.resolve(team.supervisor, second, reason=" ")
    resolution = shipments.resolve(team.supervisor, second, reason="Replaced")
    with pytest.raises(ValidationError, match="no open"):
        shipments.resolve(team.receiver, second, reason="Again")
    assert resolution.reason == "Replaced" and second.outcome.state == "missing"
    assert third.outcome.note == "Broken cover" and not hasattr(third, "resolution")
    assert not shipments.available_kits(team.receiver).exists()
    sent, confirmed, resolved = AuditEvent.objects.filter(
        object_type="kits.shipment", object_id=str(shipment.pk)
    )
    assert (sent.action, sent.actor) == ("kit.sent", team.receiver)
    assert [row["kit"] for row in sent.after["items"]] == [kit.pk for kit in team.kits]
    assert (confirmed.action, confirmed.actor) == ("kit.confirmed", team.portal)
    assert confirmed.after["outcomes"][2]["state"] == "damaged"
    assert (resolved.action, resolved.actor, resolved.reason) == (
        "kit.resolved",
        team.supervisor,
        "Replaced",
    )
    for model in [Shipment, ShipmentItem, ShipmentReceipt, ShipmentOutcome, ShipmentResolution]:
        with pytest.raises(DatabaseError), transaction.atomic():
            # No-op updates must also be refused.
            pk = model.objects.first().pk
            model.objects.filter(pk=pk).update(id=pk)


def test_linking_one_container_removes_the_whole_kit_from_stock_and_labels(client, team):
    used, *remaining = team.kits
    first, second = used.containers.select_related("line")
    dispatch_specimens(
        actor=team.portal,
        visit_id=team.visit.pk,
        reference="VISIT-1",
        dispatched_at=timezone.now(),
        barcodes={first.line.container_id: first.code, second.line.container_id: ""},
        confirm_omissions=True,
    )
    assert used.status == "Used"
    assert list(shipments.available_kits(team.receiver)) == remaining
    with pytest.raises(ValidationError, match="available"):
        send(team)
    assert not Shipment.objects.exists()

    client.force_login(team.receiver)
    detail = reverse("kit-batch", args=[team.batch.pk])
    assert "Checked · kits used".encode() in client.get(reverse("kit-batches")).content
    assert b">Used<" in client.get(detail).content
    sheet = client.post(detail + "?action=labels")
    for item in (used, first, second):
        assert item.code.encode() not in sheet.content
    assert all(kit.code.encode() in sheet.content for kit in remaining)
    event = assembly.history(team.batch).get(action="kit.labels")
    assert event.after["kits"] == [kit.pk for kit in remaining]


@pytest.mark.requirement("KIT-005")
def test_only_checked_kits_may_be_sent():
    team = shipment_team(checked=False)
    with pytest.raises(ValidationError, match="available"):
        send(team)
    assembly.review(team.supervisor, team.batch, accepted=False, reason="Replace")
    assert not shipments.available_kits(team.receiver).exists()
    with pytest.raises(ValidationError, match="available"):
        send(team)
    assert not Shipment.objects.exists()


def test_kits_without_expiry_dates_remain_available():
    team = shipment_team(expires=False)
    assert list(shipments.available_kits(team.receiver)) == team.kits
    assert send(team).items.count() == 3


def test_expiry_today_removes_stock_even_if_checked_earlier(team, monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda: team.lot.expiry)
    assert not shipments.available_kits(team.receiver).exists()
    with pytest.raises(ValidationError, match="available"):
        send(team)


@pytest.mark.parametrize("change", ["withdrawn", "quarantined", "number", "expiry", "retired"])
def test_lot_and_definition_changes_rechecked(team, change):
    if change in {"withdrawn", "quarantined"}:
        services.change_state(
            actor=team.supervisor, lot_id=team.lot.pk, state=change, reason="Hold"
        )
    elif change == "retired":
        definitions.retire_definition(
            team.supervisor, team.batch.definition, expected_revision=2, reason="New version"
        )
    elif change == "number":
        Lot.objects.update(number="Replacement")
    else:
        Lot.objects.update(expiry=team.lot.expiry + timedelta(days=1))
    assert not shipments.available_kits(team.receiver).exists()
    with pytest.raises(ValidationError, match="available"):
        send(team)


@pytest.mark.parametrize("target", ["link", "site", "client", "address", "other study"])
def test_dispatch_uses_current_study_and_directory(team, target):
    if target == "other study":
        other = make_visit(team.receiver, site=team.link.site, code="TRIAL-02")
        team.link = other.participant.study.study_sites.get()
    elif target == "address":
        ClientSite.objects.update(address_line1="3 Other Street")
    else:
        model = {"link": StudySite, "site": ClientSite, "client": Client}[target]
        model.objects.update(is_active=False)
        assert not shipments.destinations(team.receiver).exists()
    with pytest.raises(ValidationError):
        send(team)
    assert not Shipment.objects.exists()


@pytest.mark.requirement("KIT-022")
def test_date_selection_and_receipt_validation(team, settings):
    now = timezone.now()
    for choice in [
        {"kits": []},
        {"kits": team.kits[:1] * 2},
        {"dispatched_at": now + timedelta(hours=1)},
        {"dispatched_at": now - timedelta(hours=1)},
        {"reference": " "},
    ]:
        with pytest.raises(ValidationError):
            send(team, **choice)
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 7
    with pytest.raises(ValidationError, match="at most 2"):
        send(team)
    shipment = send(team, kits=team.kits[:2])
    assert list(shipments.available_kits(team.receiver)) == team.kits[2:]
    first, second = shipment.items.all()
    received = ("received", "")
    for bad in [
        {},
        {second.pk: received},
        {second.pk: received, 0: received},
        {first.pk: ("unknown", ""), second.pk: received},
        {first.pk: ("missing", " "), second.pk: received},
        {first.pk: ("damaged", ""), second.pk: received},
        {first.pk: ("damaged", "x" * 501), second.pk: received},
    ]:
        with pytest.raises(ValidationError):
            receive(team, shipment, outcomes=bad)
    assert not ShipmentReceipt.objects.exists()
    assert not ShipmentOutcome.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.confirmed").exists()


@pytest.mark.requirement("KIT-021")
@pytest.mark.parametrize("offset", [0, 1, 2], ids=["dispatch", "between", "today"])
def test_receipt_dates_from_dispatch_through_today(team, monkeypatch, offset):
    shipment = send(team)
    dispatched = timezone.localdate(shipment.dispatched_at)
    now = timezone.localtime(shipment.dispatched_at) + timedelta(days=2)
    monkeypatch.setattr(timezone, "now", lambda: now)
    for day in (dispatched - timedelta(days=1), timezone.localdate() + timedelta(days=1)):
        with pytest.raises(ValidationError, match="receipt date"):
            receive(team, shipment, received_on=day)
    day = dispatched + timedelta(days=offset)
    assert receive(team, shipment, received_on=day).received_on == day


@pytest.mark.parametrize(
    "change", ["organization", "site", "expired", "link", "client", "inactive"]
)
@pytest.mark.requirement("KIT-006")
def test_portal_needs_a_current_grant_and_active_link(team, change):
    shipment = send(team)
    if change == "organization":
        other = Client.objects.create(name="Other")
        team.portal = User.objects.create_user("other", "other@example.invalid", client=other)
        PortalAccess.objects.create(user=team.portal, client=other, whole_organization=True)
    elif change == "site":
        other = ClientSite.objects.create(client=team.portal.client, name="Other")
        team.grant.sites.set([other])
    elif change == "expired":
        PortalAccess.objects.update(ends_at=timezone.now() - timedelta(days=1))
    else:
        model = {"link": StudySite, "client": Client, "inactive": ClientSite}[change]
        model.objects.update(is_active=False)
    assert not shipments.portal_shipments(team.portal).exists()
    with pytest.raises(PermissionDenied):
        receive(team, shipment)
    assert not ShipmentReceipt.objects.exists()


@pytest.mark.requirement("KIT-024", "KIT-025")
def test_all_changes_require_current_scope_and_open_study(team):
    shipment = send(team, kits=team.kits[:1])
    problem = shipment.items.get()
    receive(team, shipment, outcomes={problem.pk: ("damaged", "Split")})
    pending = send(team, kits=team.kits[1:2])
    manager = staff("study_manager")
    study = team.link.study
    study.members.create(user=manager)
    study.members.filter(user=team.receiver).update(is_active=False)
    for user in (manager, team.receiver, team.portal):
        with pytest.raises(PermissionDenied):
            send(team, user, kits=team.kits[2:])
        with pytest.raises(PermissionDenied):
            shipments.resolve(user, problem, reason="Replaced")
    with pytest.raises(PermissionDenied):
        receive(team, pending, team.supervisor)
    assert not shipments.staff_shipments(team.receiver).exists()
    StudyCloseout.objects.create(
        study=study, actor=manager, revision=1, locked=True, checklist={}, reason="Done"
    )
    assert not shipments.destinations(team.supervisor).exists()
    assert not shipments.available_kits(team.supervisor).exists()
    with pytest.raises(StudyLocked):
        send(team, team.supervisor, kits=team.kits[2:])
    with pytest.raises(StudyLocked):
        receive(team, pending)
    with pytest.raises(StudyLocked):
        shipments.resolve(team.supervisor, problem, reason="Replaced")


def test_audit_failure_leaves_kits_in_stock(team, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("No audit")

    monkeypatch.setattr(shipments, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        send(team)
    assert not Shipment.objects.exists()
    assert list(shipments.available_kits(team.receiver)) == team.kits


@pytest.mark.django_db(transaction=True)
def test_concurrent_dispatches_do_not_split_or_duplicate_stock(team):
    ready = Barrier(2, timeout=10)

    def compete(actor):
        try:
            ready.wait()
            send(team, actor)
            return True
        except ValidationError as exc:
            assert "available" in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, [team.receiver, team.supervisor], timeout=30))
    assert results.count(True) == 1
    assert Shipment.objects.get().items.count() == 3
    assert AuditEvent.objects.filter(action="kit.sent").count() == 1


def assert_receipt(shipment, actor, outcomes):
    receipt = ShipmentReceipt.objects.get(shipment=shipment)
    assert receipt.confirmed_by == actor
    assert {row.item_id: (row.state, row.note) for row in ShipmentOutcome.objects.all()} == outcomes
    event = AuditEvent.objects.get(action="kit.confirmed")
    assert (event.object_type, event.object_id, event.actor) == (
        "kits.shipment",
        str(shipment.pk),
        actor,
    )
    assert event.after["confirmed_by"] == actor.pk
    assert event.after["received_on"] == receipt.received_on.isoformat()
    rows = event.after["outcomes"]
    assert len(rows) == len(outcomes)
    assert {row["item"]: (row["state"], row["note"]) for row in rows} == outcomes


@pytest.mark.requirement("KIT-028")
@pytest.mark.django_db(transaction=True)
def test_concurrent_confirmations_keep_one_complete_site_submission(team):
    shipment = send(team)
    other = User.objects.create_user("second", "second@example.invalid", client=team.portal.client)
    grant = PortalAccess.objects.create(user=other, client=other.client)
    grant.sites.add(team.link.site)
    first, second, third = shipment.items.all()
    submissions = {
        team.portal: {
            first.pk: ("missing", "Box short"),
            second.pk: ("received", ""),
            third.pk: ("damaged", "Split cap"),
        },
        other: {
            first.pk: ("received", ""),
            second.pk: ("damaged", "Broken lid"),
            third.pk: ("missing", "Not in box"),
        },
    }
    ready = Barrier(2, timeout=10)

    def compete(actor):
        try:
            ready.wait()
            receive(team, shipment, actor, outcomes=submissions[actor])
            return actor
        except ValidationError as exc:
            assert "already been confirmed" in str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, submissions, timeout=30))
    assert results.count(None) == 1
    winner = next(actor for actor in results if actor is not None)
    assert_receipt(shipment, winner, submissions[winner])


def fail_after_audit(**kwargs):
    record_event(**kwargs)
    raise RuntimeError("Audit interrupted")


@pytest.mark.requirement("KIT-029")
def test_receipt_audit_failure_rolls_back_all_outcomes_before_retry(team, monkeypatch):
    shipment = send(team)
    first, second, third = shipment.items.all()
    outcomes = {
        first.pk: ("received", ""),
        second.pk: ("missing", "Box short"),
        third.pk: ("damaged", "Broken cover"),
    }
    with monkeypatch.context() as patch:
        patch.setattr(shipments, "record_event", fail_after_audit)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            receive(team, shipment, outcomes=outcomes)
    assert not ShipmentReceipt.objects.exists()
    assert not ShipmentOutcome.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.confirmed").exists()

    receive(team, shipment, outcomes=outcomes)
    assert_receipt(shipment, team.portal, outcomes)


@pytest.mark.requirement("KIT-030")
def test_resolution_audit_failure_leaves_the_site_evidence_intact_for_retry(team, monkeypatch):
    shipment = send(team, kits=team.kits[:1])
    item = shipment.items.get()
    outcomes = {item.pk: ("damaged", "Split cap")}
    receive(team, shipment, outcomes=outcomes)
    with monkeypatch.context() as patch:
        patch.setattr(shipments, "record_event", fail_after_audit)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            shipments.resolve(team.receiver, item, reason="Replacement pending")
    assert not ShipmentResolution.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.resolved").exists()
    assert_receipt(shipment, team.portal, outcomes)

    shipments.resolve(team.supervisor, item, reason="Replacement sent")
    resolution = ShipmentResolution.objects.get()
    assert (resolution.item, resolution.actor, resolution.reason) == (
        item,
        team.supervisor,
        "Replacement sent",
    )
    event = AuditEvent.objects.get(action="kit.resolved")
    assert (event.object_type, event.object_id, event.actor, event.reason) == (
        "kits.shipment",
        str(shipment.pk),
        team.supervisor,
        resolution.reason,
    )
    assert event.after["item"] == item.pk
    assert_receipt(shipment, team.portal, outcomes)
