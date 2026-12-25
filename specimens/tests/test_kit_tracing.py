"""One immutable kit code per container, independent site questions and hold decisions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from kits.tests.test_shipments import send, shipment_team
from specimens import services
from specimens.models import Discrepancy, Specimen
from specimens.selectors import eligible_specimens, portal_discrepancies
from studies.models import StudyMember, Visit
from studies.services import enable_lab_kits
from studies.tests.factories import make_visit

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db
Kind = Discrepancy.Kind


@pytest.fixture
def team():
    t = shipment_team()
    t.visit = Visit.objects.get()
    t.codes = {c.line.container_id: c.code.lower() for c in t.kits[0].containers.all()}
    return t


def declare(team, **changes):
    fields = dict(
        actor=team.portal,
        visit_id=team.visit.pk,
        reference="Manifest",
        dispatched_at=timezone.now(),
        barcodes=team.codes,
    )
    return services.dispatch(**(fields | changes))


def receive(team, specimen, **changes):
    return services.receive(
        actor=team.receiver, **(arrival(specimen) | {"received_at": timezone.now()} | changes)
    )


def resolve(team, issue, **changes):
    fields = dict(
        actor=team.receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="Verified",
        decision="accepted",
    )
    return services.resolve_query(**(fields | changes))


@pytest.mark.requirement("KIT-068")
def test_site_dispatch_links_both_lines_and_preserves_receiving_scope(team, client, account):
    send(team)
    declare(team)
    assert team.kits[0].status == "Used"
    assert team.visit.specimens.count() == len(team.codes) == 2
    client.force_login(team.receiver)
    assert (
        team.kits[0].code
        in client.get(reverse("reconcile-visit", args=[team.visit.pk])).content.decode()
    )
    for item in team.visit.specimens.all():
        assert item.kit_container.line.container_id == item.requirement_id
        assert item.kit_container.code == item.barcode.upper()
        event = AuditEvent.objects.get(action="specimen.registered", object_id=str(item.pk))
        assert event.actor == team.portal and event.after["kit_container"] == item.kit_container_id
        for route in ["specimen-receive", "specimen-detail"]:
            page = client.get(reverse(route, args=[item.pk])).content.decode()
            assert team.kits[0].code in page and "CAP-1" in page
        assert receive(team, item).status == "accepted"
        with pytest.raises(DatabaseError), transaction.atomic():
            Specimen.objects.filter(pk=item.pk).update(kit_container=None)
    assert not Discrepancy.objects.exists()
    analyst = account("analyst", "analyst")
    StudyMember.objects.create(user=analyst, study=team.link.study)
    client.force_login(analyst)
    for route, pk in [("specimen-detail", item.pk), ("reconcile-visit", team.visit.pk)]:
        page = client.get(reverse(route, args=[pk])).content.decode()
        assert team.kits[0].code not in page and "CAP-1" not in page
    client.force_login(team.portal)
    page = client.get(reverse("portal-visit", args=[team.visit.pk])).content.decode()
    assert "CAP-1" not in page and team.kits[0].code not in page


@pytest.mark.requirement("KIT-008")
def test_reserved_codes_cannot_cross_study_or_be_reused_for_aliquots(team):
    other = make_visit(team.receiver, code="OTHER")
    fields = manifest(other)
    first = next(iter(team.codes.values()))
    fields["barcodes"][other.requirements().first().pk] = first
    with pytest.raises(ValidationError, match="unavailable"):
        services.dispatch(actor=team.receiver, **fields)
    send(team)
    declare(team)
    item = receive(team, team.visit.specimens.first())
    with pytest.raises(ValidationError, match="unavailable"):
        services.record_aliquot(
            actor=team.receiver,
            specimen_id=item.pk,
            expected_revision=item.revision,
            barcode=team.kits[1].containers.first().code,
            occurred_at=timezone.now(),
            location="Desk",
        )
    another = make_visit(team.receiver, study=team.link.study)
    with pytest.raises(ValidationError, match="unavailable"):
        declare(team, actor=team.receiver, visit_id=another.pk)
    assert not another.specimens.exists()


@pytest.mark.requirement("KIT-071", "KIT-073", "KIT-075")
def test_mismatch_and_unsent_kit_need_separate_reviews_and_reject_is_final(team, client):
    declare(team, barcodes=dict(zip(team.codes, reversed(team.codes.values()), strict=True)))
    item = receive(team, team.visit.specimens.first())
    issues = portal_discrepancies(team.portal)
    assert item.status == "kit" and set(issues.values_list("kind", flat=True)) == {
        Kind.KIT_SITE,
        Kind.KIT_MISMATCH,
    }
    mismatch = issues.get(kind=Kind.KIT_MISMATCH)
    site = issues.get(kind=Kind.KIT_SITE)
    client.force_login(team.portal)
    assert (
        site.display_question
        in client.get(reverse("portal-visit", args=[team.visit.pk])).content.decode()
    )
    services.answer_query(actor=team.portal, discrepancy_id=site.pk, answer="Checking")
    with pytest.raises(ValidationError, match="changed"):
        resolve(team, site)
    site.refresh_from_db()
    assert site.answer == "Checking" and site.resolved_at is None
    with pytest.raises(ValidationError, match="reason"):
        resolve(team, mismatch, reason=" ")
    with pytest.raises(ValidationError, match="decision"):
        resolve(team, mismatch, decision=None)
    with pytest.raises(PermissionDenied):
        resolve(team, mismatch, actor=team.portal)
    resolve(team, mismatch, decision="rejected")
    site.refresh_from_db()
    with pytest.raises(ValidationError):
        resolve(team, site)
    resolve(team, site, decision=None)
    item.refresh_from_db()
    assert item.status == "rejected" and not eligible_specimens().exists()


@pytest.mark.requirement("KIT-072")
@pytest.mark.parametrize("kit_first", [True, False])
def test_setting_at_receipt_and_timing_hold_both_gate_acceptance(team, client, kit_first):
    declare(
        team,
        barcodes=manifest(team.visit)["barcodes"],
        collected_at=timezone.now() - timedelta(days=2),
    )
    enable_lab_kits(actor=team.supervisor, study_id=team.link.study_id, reason="Agreement")
    item = receive(team, team.visit.specimens.first())
    client.force_login(team.receiver)
    page = client.get(reverse("discrepancy-list"), {"kind": "kit", "state": "open"})
    assert [i.kind for i in page.context["page_obj"]] == [Kind.KIT_UNKNOWN]
    kit = item.discrepancies.get(kind=Kind.KIT_UNKNOWN)
    window = item.discrepancies.get(kind=Kind.WINDOW)
    first, second = (kit, window) if kit_first else (window, kit)
    resolve(team, first)
    item.refresh_from_db()
    assert not eligible_specimens().exists() and not item.can_store
    assert item.status == ("timing" if kit_first else "kit")
    with pytest.raises(ValidationError, match="changed"):
        resolve(team, second)
    second.refresh_from_db()
    resolve(team, second)
    assert eligible_specimens().get() == item
    assert (
        AuditEvent.objects.get(action="discrepancy.resolved", object_id=str(kit.pk)).after[
            "kit_decision"
        ]
        == "accepted"
    )


@pytest.mark.requirement("KIT-072")
def test_accepting_a_mismatch_leaves_the_site_question_on_hold(team):
    declare(team, barcodes=dict(zip(team.codes, reversed(team.codes.values()), strict=True)))
    item = receive(team, team.visit.specimens.first())
    mismatch = item.discrepancies.get(kind=Kind.KIT_MISMATCH)
    site = item.discrepancies.get(kind=Kind.KIT_SITE)
    resolve(team, mismatch)
    item.refresh_from_db()
    assert item.status == "kit" and not eligible_specimens().exists()
    with pytest.raises(ValidationError, match="changed"):
        resolve(team, site)
    site.refresh_from_db()
    assert site.resolved_at is None
    resolve(team, site)
    assert eligible_specimens().get() == item


@pytest.mark.requirement("KIT-070")
@pytest.mark.parametrize("collected", [False, True])
@pytest.mark.parametrize("days_after_expiry", [0, 1])
def test_expiry_uses_collection_through_printed_day_or_dispatch(
    team, monkeypatch, collected, days_after_expiry
):
    send(team)
    day = team.batch.expiry + timedelta(days=days_after_expiry)
    when = datetime.combine(day, time(12), tzinfo=timezone.get_current_timezone())
    dispatch = when + timedelta(days=1) if collected else when
    receipt = dispatch + timedelta(days=1)
    monkeypatch.setattr(timezone, "now", lambda: receipt)
    declare(team, collected_at=when if collected else None, dispatched_at=dispatch)
    item = receive(team, team.visit.specimens.first())
    assert item.discrepancies.filter(kind=Kind.KIT_EXPIRED).exists() is (days_after_expiry > 0)


def test_unsuitable_and_extra_arrivals_cannot_be_released_by_kit_review(team):
    declare(team)
    held = receive(
        team, team.visit.specimens.first(), decision="held", conditions=["clotted"], reason="Review"
    )
    extra = services.record_unexpected(
        actor=team.receiver,
        visit_id=team.visit.pk,
        barcode=team.kits[1].containers.first().code,
        specimen_type="Extra",
        received_at=timezone.now(),
        location="Desk",
        reason="Extra",
    )
    for item in (held, extra):
        issue = item.discrepancies.get(kind=Kind.KIT_SITE)
        with pytest.raises(ValidationError):
            resolve(team, issue)
        resolve(team, issue, decision=None)
        item.refresh_from_db()
        assert item.status == "held"


@pytest.mark.requirement("KIT-069")
@pytest.mark.django_db(transaction=True)
def test_simultaneous_declarations_use_each_code_once(team):
    other = make_visit(team.supervisor, study=team.link.study)
    barrier = Barrier(2, timeout=10)

    def submit(args):
        actor, visit = args
        try:
            barrier.wait()
            declare(team, actor=actor, visit_id=visit.pk)
            return True
        except ValidationError as exc:
            assert "unavailable" in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(
            pool.map(submit, [(team.receiver, team.visit), (team.supervisor, other)], timeout=30)
        )
    assert sum(outcomes) == 1
    winner = [team.visit, other][outcomes.index(True)]
    links = list(Specimen.objects.values_list("visit_id", "kit_container_id"))
    assert len(links) == 2
    assert set(links) == {(winner.pk, code.pk) for code in team.kits[0].containers.all()}


@pytest.mark.requirement("KIT-071")
def test_other_site_and_prior_protocol_are_separate_problems(team):
    from studies.tests.factories import amend_result_formats

    send(team)
    amend_result_formats(team.supervisor, team.link.study)
    visit = make_visit(team.receiver, study=team.link.study)
    assert visit.participant.site_id != team.link.site_id and visit.plan_id != team.visit.plan_id
    codes = {c.line.container.specimen_type: c.code for c in team.kits[0].containers.all()}
    declare(
        team,
        actor=team.receiver,
        visit_id=visit.pk,
        barcodes={r.pk: codes[r.specimen_type] for r in visit.requirements()},
    )
    item = receive(team, visit.specimens.first())
    assert set(item.discrepancies.values_list("kind", flat=True)) == {
        Kind.KIT_SITE,
        Kind.KIT_MISMATCH,
    }
    assert not portal_discrepancies(team.portal).exists()


def test_failed_audit_rolls_back_link_and_hold(team, monkeypatch):
    original = services.record_event

    def fail(**kwargs):
        if kwargs["action"] in {"specimen.registered", "discrepancy.opened"}:
            raise RuntimeError("Audit failed")
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit failed"):
            declare(team)
    assert not Specimen.objects.exists() and team.kits[0].status == "In stock"
    declare(team)
    item = team.visit.specimens.first()
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failed"):
        receive(team, item)
    item.refresh_from_db()
    assert item.status == "declared" and not item.discrepancies.exists()


@pytest.fixture
def kit_hold(team):
    declare(team)
    item = receive(team, team.visit.specimens.first())
    issue = item.discrepancies.get()
    assert item.status == "kit" and issue.kind == Kind.KIT_SITE
    return item, issue


def assert_kit_decision(item, issue, actor, decision):
    item.refresh_from_db()
    issue.refresh_from_db()
    assert item.status == decision
    assert issue.resolved_at and issue.resolved_by == actor and issue.resolution == "Verified"
    resolved = AuditEvent.objects.get(action="discrepancy.resolved")
    reviewed = AuditEvent.objects.get(action="specimen.kit_reviewed")
    assert resolved.actor == reviewed.actor == actor
    assert resolved.object_id == str(issue.pk) and resolved.after["kit_decision"] == decision
    assert reviewed.object_id == str(item.pk) and reviewed.before["status"] == "kit"
    assert reviewed.after["status"] == decision


@pytest.mark.requirement("KIT-074")
def test_kit_decision_rechecks_role_and_study_assignment(team, kit_hold, account):
    item, issue = kit_hold
    analyst = account("analyst", "analyst")
    study = team.link.study
    study.members.create(user=analyst)
    study.members.filter(user=team.receiver).update(is_active=False)
    for actor in (team.portal, analyst, team.receiver):
        with pytest.raises(PermissionDenied):
            resolve(team, issue, actor=actor)
    resolve(team, issue, actor=team.supervisor)
    assert_kit_decision(item, issue, team.supervisor, "accepted")


@pytest.mark.requirement("KIT-076")
@pytest.mark.django_db(transaction=True)
def test_competing_kit_decisions_record_one_outcome(team, kit_hold):
    item, issue = kit_hold
    ready = Barrier(2, timeout=10)

    def decide(actor, decision):
        try:
            ready.wait()
            resolve(team, issue, actor=actor, decision=decision)
            return True
        except ValidationError as error:
            assert "changed" in str(error)
            return False
        finally:
            connections.close_all()

    actors = [team.receiver, team.supervisor]
    decisions = ["accepted", "rejected"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(decide, actors, decisions, timeout=30))
    assert outcomes.count(True) == 1
    winner = outcomes.index(True)
    assert_kit_decision(item, issue, actors[winner], decisions[winner])


@pytest.mark.requirement("KIT-077")
@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_kit_decision_rolls_back_with_its_audit_and_can_be_retried(
    team, kit_hold, monkeypatch, decision
):
    item, issue = kit_hold
    revisions = item.revision, issue.revision
    record = services.record_event

    def fail(**kwargs):
        event = record(**kwargs)
        if event.action == "specimen.kit_reviewed":
            raise RuntimeError("Audit failed")
        return event

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit failed"):
            resolve(team, issue, decision=decision)
    item.refresh_from_db()
    issue.refresh_from_db()
    assert (item.revision, issue.revision) == revisions
    assert item.status == "kit" and issue.resolved_at is None
    assert not AuditEvent.objects.filter(
        action__in=["discrepancy.resolved", "specimen.kit_reviewed"]
    ).exists()

    resolve(team, issue, decision=decision)
    assert_kit_decision(item, issue, team.receiver, decision)
