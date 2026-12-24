"""Site kit counts have no editable balance. Holds, requests and changes keep evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from core.models import AuditEvent
from kits import definitions, resupply, shipments, stock
from kits.models import KitDiscard, KitMinimum, ResupplyEvent, ResupplyRequest, Shipment
from kits.tests.test_assembly import ready_kit
from kits.tests.test_inventory import staff
from kits.tests.test_shipments import receive, send, shipment_team
from specimens.models import Shipment as Manifest
from specimens.services import dispatch
from studies.locking import StudyLocked
from studies.models import StudyCloseout, StudySite
from studies.tests.factories import amend_result_formats, make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return shipment_team()


def minimum(team, actor, quantity, expected_id=None, reason="Revised schedule"):
    return resupply.set_minimum(
        actor,
        team.link,
        team.batch.definition,
        quantity=quantity,
        expected_id=expected_id,
        reason=reason,
    )


def request_kits(team, **values):
    fields = dict(quantity=2, needed_by=timezone.localdate(), note="Morning delivery")
    return resupply.request_kits(team.portal, team.link, team.batch.definition, **(fields | values))


def fulfill(team, order, **values):
    fields = dict(
        kits=team.kits[:2],
        reference="BOX-2",
        dispatched_at=timezone.now(),
        expected_address=shipments.address(team.link.site),
    )
    return resupply.send(team.receiver, order, **(fields | values))


def assert_request_outcome(order, state, actor, shipment):
    event = order.events.exclude(state__in=["requested", "accepted"]).get()
    assert (event.state, event.actor, event.shipment) == (state, actor, shipment)
    audit = (
        AuditEvent.objects.filter(object_type="kits.resupplyrequest", object_id=str(order.pk))
        .exclude(action__in=["kit.resupply_requested", "kit.resupply_accepted"])
        .get()
    )
    assert (audit.action, audit.actor) == (f"kit.resupply_{state}", actor)
    assert audit.after["event"]["id"] == event.pk
    assert audit.after["event"]["state"] == state
    assert audit.after["event"]["shipment"] == event.shipment_id


def test_minimum_keeps_history_and_rechecks_previous_entry(team):
    manager = staff("study_manager")
    team.link.study.members.create(user=manager)
    for actor in (team.receiver, team.portal):
        with pytest.raises(PermissionDenied):
            minimum(team, actor, 3)
    for quantity in [-1, True, 2**31]:
        with pytest.raises(ValidationError):
            minimum(team, manager, quantity)
    first = minimum(team, manager, 3)
    with pytest.raises(ValidationError, match="minimum changed"):
        minimum(team, manager, 1)
    with pytest.raises(ValidationError, match="different"):
        minimum(team, manager, 3, first.pk)
    with pytest.raises(ValidationError, match="reason"):
        minimum(team, manager, 1, first.pk, " ")
    last = minimum(team, team.supervisor, 0, first.pk)
    with pytest.raises(ValidationError, match="minimum changed"):
        minimum(team, manager, 2, first.pk)
    assert list(KitMinimum.objects.order_by("pk")) == [first, last]
    change = AuditEvent.objects.filter(action="kit.minimum").last()
    assert change.actor == team.supervisor
    assert (change.before["quantity"], change.after["quantity"], change.reason) == (
        3,
        0,
        "Revised schedule",
    )


@pytest.mark.requirement("KIT-011", "KIT-013")
def test_request_validation_and_approved_version(team, settings):
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 6
    for changes in [
        {"quantity": 0},
        {"quantity": True},
        {"quantity": 3},
        {"note": "x" * 501},
        {"needed_by": timezone.localdate() - timedelta(days=1)},
        {"needed_by": timezone.now()},
    ]:
        with pytest.raises(ValidationError):
            request_kits(team, **changes)
    other = make_visit(team.supervisor, site=team.link.site, code="OTHER")
    other_kit = ready_kit(team.supervisor, other, team.lot.material)
    with pytest.raises(ValidationError, match="approved"):
        resupply.request_kits(
            team.portal, team.link, other_kit, quantity=1, needed_by=timezone.localdate(), note=""
        )
    order = request_kits(team)
    definitions.retire_definition(
        team.supervisor, team.batch.definition, expected_revision=2, reason="Replaced"
    )
    with pytest.raises(ValidationError, match="approved"):
        request_kits(team)
    with pytest.raises(ValidationError, match="approved"):
        resupply.accept(team.receiver, order)
    with pytest.raises(ValidationError, match="approved"):
        minimum(team, team.supervisor, 5)
    with pytest.raises(ValidationError, match="reason"):
        resupply.decline(team.receiver, order, reason="  ")
    resupply.decline(team.receiver, order, reason="Use a new version")
    declined = resupply.orders(team.portal, portal=True).get()
    assert (declined.state, declined.reason) == ("declined", "Use a new version")
    assert_request_outcome(order, "declined", team.receiver, None)
    with pytest.raises(ValidationError, match="no longer open"):
        resupply.cancel(team.portal, order)


@pytest.mark.requirement("KIT-014")
def test_one_request_is_fulfilled_with_one_matching_shipment(team):
    order = request_kits(team)
    assert resupply.orders(team.receiver, portal=False).get().state == "requested"
    with pytest.raises(ValidationError, match="Accept"):
        fulfill(team, order)
    resupply.accept(team.supervisor, order)
    with pytest.raises(ValidationError, match="already"):
        resupply.accept(team.receiver, order)
    for kits in [team.kits, team.kits[:1] * 2, team.kits[:1]]:
        with pytest.raises(ValidationError, match="requested number"):
            fulfill(team, order, kits=kits)
    with pytest.raises(ValidationError, match="address"):
        fulfill(team, order, expected_address="Another address")
    assert not Shipment.objects.exists()
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"
    shipment = fulfill(team, order)
    sent = resupply.orders(team.portal, portal=True).get()
    assert shipment.study_site == team.link
    assert shipment.items.count() == order.quantity
    assert set(shipment.items.values_list("kit_id", flat=True)) == {k.pk for k in team.kits[:2]}
    assert (sent.state, sent.shipment_id) == ("sent", shipment.pk)
    assert list(order.events.order_by("pk").values_list("state", flat=True)) == [
        "requested",
        "accepted",
        "sent",
    ]
    with pytest.raises(ValidationError, match="no longer open"):
        fulfill(team, order)
    with pytest.raises(ValidationError, match="no longer open"):
        resupply.cancel(team.portal, order)
    receive(team, shipment)
    item = shipment.items.first()
    resupply.discard(team.portal, item, kind="other", reason="Packaging open")
    assert shipment.items.first().status == "Discarded"
    minimum(team, team.supervisor, 1)
    requested, accepted, sent = AuditEvent.objects.filter(object_type="kits.resupplyrequest")
    assert requested.after["quantity"] == 2 and requested.actor == team.portal
    assert accepted.actor == team.supervisor and accepted.action == "kit.resupply_accepted"
    assert sent.actor == team.receiver and sent.after["event"]["shipment"] == shipment.pk
    assert AuditEvent.objects.get(action="kit.discarded").reason == "Packaging open"
    for model in (KitMinimum, KitDiscard, ResupplyRequest, ResupplyEvent):
        pk = model.objects.first().pk
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.filter(pk=pk).update(id=pk)


@pytest.mark.requirement("KIT-007")
def test_same_study_and_count_cannot_substitute_another_kit_version(team):
    amend_result_formats(team.supervisor, team.link.study)
    visit = make_visit(study=team.link.study, site=team.link.site)
    latest = ready_kit(team.supervisor, visit, team.lot.material)
    order = resupply.request_kits(
        team.portal, team.link, latest, quantity=2, needed_by=timezone.localdate(), note=""
    )
    resupply.accept(team.receiver, order)
    assert list(shipments.available_kits(team.receiver)) == team.kits
    with pytest.raises(ValidationError, match="version"):
        fulfill(team, order)
    assert not Shipment.objects.exists()


@pytest.mark.requirement("KIT-015")
def test_acceptance_time_limits_dispatch_and_preserves_minute_precision(team, monkeypatch):
    order = request_kits(team)
    later = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: later)
    resupply.accept(team.receiver, order)
    minute = later.replace(second=0, microsecond=0)
    with pytest.raises(ValidationError, match="acceptance"):
        fulfill(team, order, dispatched_at=minute - timedelta(seconds=1))
    assert not Shipment.objects.exists()
    assert fulfill(team, order, dispatched_at=minute).dispatched_at == minute


@pytest.mark.requirement("KIT-017")
def test_acceptance_does_not_reserve_stock_and_dispatch_rechecks_selected_kits(team):
    order = request_kits(team)
    resupply.accept(team.receiver, order)
    first, second, third = team.kits
    other = send(team, kits=[first])
    with pytest.raises(ValidationError, match="no longer available"):
        fulfill(team, order, kits=[first, second])
    assert Shipment.objects.get() == other
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"
    shipment = fulfill(team, order, kits=[second, third])
    assert set(shipment.items.values_list("kit_id", flat=True)) == {second.pk, third.pk}
    assert_request_outcome(order, "sent", team.receiver, shipment)


def use_kit(team, item, actor):
    first, second = item.kit.containers.select_related("line")
    dispatch(
        actor=actor,
        visit_id=team.visit.pk,
        reference="VISIT-1",
        dispatched_at=timezone.now(),
        barcodes={first.line.container_id: first.code, second.line.container_id: ""},
        confirm_omissions=True,
    )


def assert_first_use(team, item, actor):
    manifest = Manifest.objects.get(visit=team.visit)
    audit = AuditEvent.objects.get(action="shipment.declared")
    assert (manifest.declared_by, audit.actor, audit.object_id) == (actor, actor, str(manifest.pk))
    linked = team.visit.specimens.get(kit_container__isnull=False)
    assert linked.kit_container == item.kit.containers.first()
    audit = AuditEvent.objects.get(action="specimen.registered", object_id=str(linked.pk))
    assert (audit.actor, audit.after["kit_container"]) == (actor, linked.kit_container_id)


@pytest.mark.requirement("KIT-033", "KIT-034", "KIT-036")
@pytest.mark.parametrize("problem", ["missing", "damaged"])
def test_discard_needs_receipt_and_excludes_used_or_already_discarded_kits(team, problem):
    shipment = send(team)
    first, second, third = shipment.items.all()

    def discard(item, kind="damaged", reason="Split cover"):
        return resupply.discard(team.portal, item, kind=kind, reason=reason)

    with pytest.raises(ValidationError, match="unused kit"):
        discard(first)
    receive(
        team,
        shipment,
        outcomes={
            first.pk: ("received", ""),
            second.pk: ("received", ""),
            third.pk: (problem, "Check shipment"),
        },
    )
    with pytest.raises(ValidationError, match="unused kit"):
        discard(third)
    with pytest.raises(ValidationError, match="reason"):
        discard(first, reason=" ")
    with pytest.raises(ValidationError, match="Choose why"):
        discard(first, kind="unknown")
    discard(first)
    with pytest.raises(ValidationError, match="unused kit"):
        discard(first)

    with pytest.raises(ValidationError, match="unavailable"):
        use_kit(team, first, team.portal)
    use_kit(team, second, team.portal)
    with pytest.raises(ValidationError, match="unused kit"):
        discard(second)
    assert KitDiscard.objects.get().item == first
    assert_first_use(team, second, team.portal)


def assert_discard(team, item):
    discard = KitDiscard.objects.get()
    assert (discard.item, discard.actor, discard.kind, discard.reason) == (
        item,
        team.portal,
        "damaged",
        "Split cover",
    )
    audit = AuditEvent.objects.get(action="kit.discarded")
    assert (audit.object_type, audit.object_id) == ("kits.kitdiscard", str(discard.pk))
    assert (audit.actor, audit.reason) == (discard.actor, discard.reason)
    assert (audit.after["item"], audit.after["kind"]) == (item.pk, discard.kind)


@pytest.mark.requirement("KIT-037")
def test_discard_and_audit_roll_back_together_before_retry(team, monkeypatch):
    shipment = send(team, kits=team.kits[:1])
    receive(team, shipment)
    item = shipment.items.get()
    record = resupply.record_event

    def fail(**kwargs):
        record(**kwargs)
        raise RuntimeError("Audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(resupply, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit failed"):
            resupply.discard(team.portal, item, kind="damaged", reason="Split cover")
    assert not KitDiscard.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.discarded").exists()
    assert stock.rows(team.portal, portal=True).get().usable == 1

    resupply.discard(team.portal, item, kind="damaged", reason="Split cover")
    assert_discard(team, item)
    assert shipment.items.get().outcome.state == "received"
    row = stock.rows(team.portal, portal=True).get()
    assert (row.usable, row.discarded) == (0, 1)


@pytest.mark.requirement("KIT-036")
@pytest.mark.django_db(transaction=True)
def test_concurrent_discard_and_first_use_commit_only_the_winner(team):
    shipment = send(team, kits=team.kits[:1])
    receive(team, shipment)
    item = shipment.items.get()
    barrier = Barrier(2, timeout=10)

    def compete(action):
        try:
            barrier.wait()
            if action == "discard":
                resupply.discard(team.portal, item, kind="damaged", reason="Split cover")
            else:
                use_kit(team, item, team.receiver)
            return action
        except ValidationError as exc:
            assert ("unused kit" if action == "discard" else "unavailable") in str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, ["discard", "use"], timeout=30))
    assert results.count(None) == 1
    row = stock.rows(team.portal, portal=True).get()
    if "discard" in results:
        assert (row.usable, row.discarded, row.used) == (0, 1, 0)
        assert_discard(team, item)
        assert not Manifest.objects.exists()
        assert not team.visit.specimens.exists()
        assert not AuditEvent.objects.filter(
            action__in=["shipment.declared", "specimen.registered"]
        ).exists()
    else:
        assert (row.usable, row.discarded, row.used) == (0, 0, 1)
        assert not KitDiscard.objects.exists()
        assert not AuditEvent.objects.filter(action="kit.discarded").exists()
        assert_first_use(team, item, team.receiver)


@pytest.mark.requirement("KIT-010")
def test_another_site_account_cannot_see_or_cancel_a_request(team):
    order = request_kits(team)
    colleague = User.objects.create_user(
        "other", "other@example.invalid", client=team.portal.client
    )
    PortalAccess.objects.create(user=colleague, client=colleague.client, whole_organization=True)
    assert list(resupply.sites(colleague, portal=True)) == [team.link]
    assert not resupply.orders(colleague, portal=True).exists()
    with pytest.raises(PermissionDenied):
        resupply.cancel(colleague, order)
    resupply.accept(team.supervisor, order)
    resupply.cancel(team.portal, order)
    assert resupply.orders(team.supervisor, portal=False).get().state == "cancelled"
    assert_request_outcome(order, "cancelled", team.portal, None)
    with pytest.raises(ValidationError, match="no longer open"):
        fulfill(team, order)


@pytest.mark.requirement("KIT-009", "KIT-031")
@pytest.mark.parametrize(
    "change", ["organization", "site", "expired", "link", "client", "inactive"]
)
def test_current_site_grant_required_for_all_portal_writes(team, change):
    order = request_kits(team)
    shipment = send(team)
    receive(team, shipment)
    if change == "organization":
        other = Client.objects.create(name="Other")
        team.portal = User.objects.create_user("other", "other@example.invalid", client=other)
        PortalAccess.objects.create(user=team.portal, client=other, whole_organization=True)
    elif change == "site":
        team.grant.sites.set([ClientSite.objects.create(client=team.portal.client, name="Depot")])
    elif change == "expired":
        PortalAccess.objects.update(ends_at=timezone.now() - timedelta(days=1))
    else:
        model = {"link": StudySite, "client": Client, "inactive": ClientSite}[change]
        model.objects.update(is_active=False)
    assert not resupply.orders(team.portal, portal=True).exists()
    with pytest.raises(PermissionDenied):
        request_kits(team)
    with pytest.raises(PermissionDenied):
        resupply.cancel(team.portal, order)
    with pytest.raises(PermissionDenied):
        resupply.discard(team.portal, shipment.items.first(), kind="damaged", reason="Split")
    assert not KitDiscard.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.discarded").exists()
    assert ResupplyRequest.objects.get() == order
    assert order.events.get().state == "requested"


@pytest.mark.requirement("KIT-012", "KIT-018", "KIT-032")
def test_roles_assignments_and_study_lock(team):
    order = request_kits(team)
    manager = staff("study_manager")
    study = team.link.study
    study.members.create(user=manager)
    study.members.filter(user=team.receiver).update(is_active=False)
    assert not resupply.orders(team.receiver, portal=False).exists()
    for actor in (manager, team.receiver, team.portal):
        with pytest.raises(PermissionDenied):
            resupply.accept(actor, order)
        with pytest.raises(PermissionDenied):
            resupply.decline(actor, order, reason="No kits")
    resupply.accept(team.supervisor, order)
    with pytest.raises(PermissionDenied):
        fulfill(team, order)
    study.members.filter(user=team.receiver).update(is_active=True)
    shipment = send(team, kits=team.kits[2:])
    receive(team, shipment)
    StudyCloseout.objects.create(
        study=study, actor=manager, revision=1, locked=True, checklist={}, reason="Done"
    )
    with pytest.raises(StudyLocked):
        request_kits(team)
    with pytest.raises(StudyLocked):
        minimum(team, manager, 3)
    with pytest.raises(StudyLocked):
        resupply.discard(team.portal, shipment.items.get(), kind="other", reason="Box open")
    assert not KitDiscard.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.discarded").exists()
    with pytest.raises(StudyLocked):
        resupply.cancel(team.portal, order)
    with pytest.raises(StudyLocked):
        resupply.decline(team.receiver, order, reason="No kits")
    with pytest.raises(StudyLocked):
        fulfill(team, order)
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"


@pytest.mark.requirement("KIT-019")
def test_audit_failure_rolls_back_shipment_and_request_event_before_retry(team, monkeypatch):
    order = request_kits(team)
    resupply.accept(team.receiver, order)

    def fail(**kwargs):
        raise RuntimeError("No audit")

    with monkeypatch.context() as patch:
        patch.setattr(resupply, "record_event", fail)
        with pytest.raises(RuntimeError, match="No audit"):
            fulfill(team, order)
    assert not Shipment.objects.exists()
    assert not AuditEvent.objects.filter(action__in=["kit.sent", "kit.resupply_sent"]).exists()
    assert list(shipments.available_kits(team.receiver)) == team.kits
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"

    shipment = fulfill(team, order)
    assert Shipment.objects.get() == shipment
    assert_request_outcome(order, "sent", team.receiver, shipment)
    audit = AuditEvent.objects.get(action="kit.sent")
    assert (audit.actor, audit.object_id) == (team.receiver, str(shipment.pk))


@pytest.mark.requirement("KIT-020")
@pytest.mark.django_db(transaction=True)
def test_concurrent_cancel_and_dispatch_cannot_both_commit(team):
    order = request_kits(team)
    resupply.accept(team.receiver, order)
    barrier = Barrier(2, timeout=10)

    def compete(cancel):
        try:
            barrier.wait()
            if cancel:
                resupply.cancel(team.portal, order)
                return "cancelled"
            fulfill(team, order)
            return "sent"
        except ValidationError as exc:
            assert "no longer open" in str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, [False, True], timeout=30))
    assert results.count(None) == 1
    assert Shipment.objects.count() == results.count("sent")
    current = resupply.orders(team.portal, portal=True).get()
    assert current.state in results
    if "sent" in results:
        shipment = Shipment.objects.get()
        assert current.shipment_id == shipment.pk
        assert_request_outcome(order, "sent", team.receiver, shipment)
    else:
        assert current.shipment_id is None
        assert_request_outcome(order, "cancelled", team.portal, None)
