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
from kits import definitions, resupply, shipments
from kits.models import KitDiscard, KitMinimum, ResupplyEvent, ResupplyRequest, Shipment
from kits.tests.test_assembly import ready_kit
from kits.tests.test_inventory import staff
from kits.tests.test_shipments import receive, send, shipment_team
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
    with pytest.raises(ValidationError, match="no longer open"):
        resupply.cancel(team.portal, order)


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


def test_acceptance_time_limits_dispatch_and_preserves_minute_precision(team, monkeypatch):
    order = request_kits(team)
    earlier = timezone.now()
    later = earlier + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: later)
    resupply.accept(team.receiver, order)
    with pytest.raises(ValidationError, match="acceptance"):
        fulfill(team, order, dispatched_at=earlier)
    assert not Shipment.objects.exists()
    minute = later.replace(second=0, microsecond=0)
    assert fulfill(team, order, dispatched_at=minute).dispatched_at == minute


def test_discard_needs_receipt_and_excludes_used_or_already_discarded_kits(team):
    shipment = send(team)
    first, second, third = shipment.items.all()

    def discard(item, kind="damaged", reason="Split cover"):
        return resupply.discard(team.portal, item, kind=kind, reason=reason)

    with pytest.raises(ValidationError):
        discard(first)
    receive(
        team,
        shipment,
        outcomes={
            first.pk: ("received", ""),
            second.pk: ("received", ""),
            third.pk: ("missing", "Box short"),
        },
    )
    with pytest.raises(ValidationError):
        discard(third)
    with pytest.raises(ValidationError, match="reason"):
        discard(first, reason=" ")
    with pytest.raises(ValidationError):
        discard(first, kind="unknown")
    discard(first)
    with pytest.raises(ValidationError):
        discard(first)

    def use(item):
        a, b = item.kit.containers.select_related("line")
        dispatch(
            actor=team.portal,
            visit_id=team.visit.pk,
            reference="VISIT-1",
            dispatched_at=timezone.now(),
            barcodes={a.line.container_id: a.code, b.line.container_id: ""},
            confirm_omissions=True,
        )

    with pytest.raises(ValidationError, match="unavailable"):
        use(first)
    use(second)
    with pytest.raises(ValidationError):
        discard(second)
    assert KitDiscard.objects.get().item == first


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
    with pytest.raises(ValidationError, match="no longer open"):
        fulfill(team, order)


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
    with pytest.raises(StudyLocked):
        resupply.cancel(team.portal, order)
    with pytest.raises(StudyLocked):
        resupply.decline(team.receiver, order, reason="No kits")
    with pytest.raises(StudyLocked):
        fulfill(team, order)
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"


def test_audit_failure_rolls_back_shipment_and_request_event(team, monkeypatch):
    order = request_kits(team)
    resupply.accept(team.receiver, order)

    def fail(**kwargs):
        raise RuntimeError("No audit")

    monkeypatch.setattr(resupply, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        fulfill(team, order)
    assert not Shipment.objects.exists()
    assert not AuditEvent.objects.filter(action="kit.sent").exists()
    assert resupply.orders(team.portal, portal=True).get().state == "accepted"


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
    assert resupply.orders(team.portal, portal=True).get().state in results
