"""A lock covers one laboratory study and changes no earlier evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.utils import timezone

from core.models import AuditEvent
from results import services as results
from results.tests.factories import release_result
from specimens import services as receiving
from specimens.models import Discrepancy, Shipment, Specimen
from specimens.tests.factories import arrival, manifest
from studies import closeout, protocols, scheduling, services
from studies.locking import is_locked
from studies.models import Study, StudyCloseout, Visit
from studies.tests.factories import make_visit
from transfers import services as transfers
from transfers.models import State
from transfers.selectors import preview

from .closeout_helpers import deliver, lock, prepare, reopen, sheet
from .test_visit_status import change


@pytest.mark.requirement("CLS-007", "CLS-008", "CLS-010")
def test_drafts_are_advisory_and_closure_never_overwrites_an_earlier_decision(
    study, manager, staff
):
    supervisor = staff("supervisor", "supervisor")
    services.add_member(actor=manager, study_id=study.pk, user_id=supervisor.pk)
    initial = sheet(manager, study)
    assert initial.ready and initial.draft_id == study.protocols.get().pk
    with pytest.raises(ValidationError, match="changed"):
        lock(supervisor, study, initial.token)
    for bad in ("  ", "x" * 501, "N\0", None):
        with pytest.raises(ValidationError, match="reason"):
            lock(manager, study, initial.token, reason=bad)
    first = lock(manager, study, initial.token)
    assert first.actor == manager and first.locked and first.recorded_at
    assert first.checklist == {
        "outstanding": initial.counts,
        "unused_draft": True,
        "released": 0,
        "closed": 0,
    }
    assert is_locked(study.pk)
    with pytest.raises(ValidationError, match="changed"):
        lock(manager, study, initial.token)
    with pytest.raises(PermissionDenied):
        reopen(manager, study, sheet(manager, study).token)
    frozen = sheet(supervisor, study)
    assert frozen.locked and not frozen.ready
    for bad in (" ", "x" * 121, "N\0", None):
        with pytest.raises(ValidationError, match="approval_reference"):
            reopen(supervisor, study, frozen.token, bad)
    with pytest.raises(ValidationError, match="reason"):
        reopen(supervisor, study, frozen.token, reason=" ")
    restored = reopen(supervisor, study, frozen.token)
    assert restored.actor == supervisor and restored.approval_reference == "EX-71"
    assert not restored.locked and not is_locked(study.pk)
    with pytest.raises(ValidationError, match="changed"):
        lock(manager, study, initial.token)
    last = lock(supervisor, study)
    assert list(study.closeouts.all()) == [first, restored, last]
    assert first.revision < restored.revision < last.revision
    with pytest.raises(ValidationError, match="changed"):
        reopen(supervisor, study, frozen.token)
    events = list(AuditEvent.objects.filter(action__in=("study.locked", "study.reopened")))
    assert [e.actor for e in events] == [manager, supervisor, supervisor]
    assert [e.after["closeout"] for e in events] == [first.pk, restored.pk, last.pk]
    for event in events:
        assert event.object_type == "studies.study" and event.object_id == str(study.pk)
        assert event.before["locked"] != event.after["locked"]
        assert not event.reason and restored.approval_reference not in str(event.after)
    rows = StudyCloseout.objects.filter(pk=first.pk)
    for attempt in (
        lambda: rows.update(locked=False),
        lambda: rows.update(reason="New"),
        rows.delete,
    ):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            attempt()


@pytest.mark.requirement("CLS-005")
def test_checklist_and_lock_require_current_authority(study, manager, staff):
    outsider = staff("outsider", "supervisor")
    viewer = staff("reader", "analyst")
    services.add_member(actor=manager, study_id=study.pk, user_id=viewer.pk)
    with pytest.raises(Study.DoesNotExist):
        sheet(outsider, study)
    with pytest.raises(PermissionDenied):
        sheet(viewer, study)
    before = sheet(manager, study)
    for actor in (outsider, viewer):
        with pytest.raises(PermissionDenied):
            lock(actor, study, before.token)
    admin = staff("admin", "admin")
    scope = dict(actor=admin, study_id=study.pk, user_id=manager.pk)
    services.change_member(**scope, expected_revision=1, reason="Access ended")
    with pytest.raises(PermissionDenied):
        lock(manager, study, before.token)
    assert not study.closeouts.exists()
    assert not AuditEvent.objects.filter(action="study.locked").exists()
    assert lock(admin, study).locked


@pytest.mark.requirement("CLS-006")
def test_draft_edit_invalidates_lock_even_with_equal_counts(study, manager):
    before = sheet(manager, study)
    draft = study.protocols.get()
    protocols.rename_draft(
        actor=manager,
        study_id=study.pk,
        protocol_id=draft.pk,
        expected_revision=1,
        label="Revised",
        reason="Sponsor label corrected",
    )
    after = sheet(manager, study)
    assert after.ready and before.counts == after.counts
    with pytest.raises(ValidationError, match="changed"):
        lock(manager, study, before.token)
    assert not study.closeouts.exists()
    assert not AuditEvent.objects.filter(action="study.locked").exists()
    lock(manager, study, after.token)


@pytest.mark.requirement("CLS-007")
def test_ending_supervisor_assignment_blocks_pending_reopening(study, manager, staff):
    supervisor = staff("supervisor", "supervisor")
    member = services.add_member(actor=manager, study_id=study.pk, user_id=supervisor.pk)
    first = lock(manager, study)
    pending = sheet(supervisor, study)
    services.change_member(
        actor=manager,
        study_id=study.pk,
        user_id=supervisor.pk,
        expected_revision=member.revision,
        reason="Assignment ended",
    )
    with pytest.raises(PermissionDenied):
        reopen(supervisor, study, pending.token)
    assert list(study.closeouts.all()) == [first]
    assert not AuditEvent.objects.filter(action="study.reopened").exists()
    admin = staff("admin", "admin")
    reopen(admin, study, sheet(admin, study).token)
    assert not is_locked(study.pk)


@pytest.mark.requirement("CLS-009")
@pytest.mark.parametrize("decision", [lock, reopen])
def test_failed_audit_preserves_decisions_and_checklist(study, staff, decision, monkeypatch):
    admin = staff("admin", "admin")
    if decision is reopen:
        lock(admin, study)
    before = sheet(admin, study)
    history = list(study.closeouts.all())
    events = AuditEvent.objects.filter(action__in=("study.locked", "study.reopened"))
    recorded = list(events)
    record_event = closeout.record_event

    def fail(**kwargs):
        record_event(**kwargs)
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(closeout, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit"):
            decision(admin, study, before.token)
    assert list(study.closeouts.all()) == history
    assert list(events.all()) == recorded
    assert sheet(admin, study).revision == before.revision
    assert is_locked(study.pk) == before.locked
    saved = decision(admin, study, before.token)
    assert saved.revision == before.revision + 1
    assert saved.locked != before.locked
    assert events.get(after__closeout=saved.pk).actor == admin


def test_visit_and_query_counts_distinguish_terminal_and_incomplete_activity(closeout_team):
    t = closeout_team
    for status in (Visit.Status.MISSED, Visit.Status.CANCELLED):
        change(t.manager, make_visit(study=t.study, site=t.site), status)
    assert sheet(t.manager, t.study).counts["visits"] == 1
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study)
    data = manifest(t.visit)
    data["barcodes"][next(iter(data["barcodes"]))] = ""
    receiving.dispatch(actor=t.portal, **data, confirm_omissions=True)
    omitted = Discrepancy.objects.get()
    receiving.answer_query(actor=t.portal, discrepancy_id=omitted.pk, answer="Omitted")
    current = sheet(t.manager, t.study)
    assert current.counts["visits"] == current.counts["queries"] == 1
    receiving.resolve_query(
        actor=t.supervisor, discrepancy_id=omitted.pk, expected_revision=2, reason="Confirmed"
    )
    assert sheet(t.manager, t.study).counts["visits"] == 1
    pending = t.visit.specimens.get(status="declared")
    receiving.receive(
        actor=t.supervisor,
        **{**arrival(pending), "decision": "held", "conditions": ["clotted"]},
        reason="Check receipt",
    )
    held = sheet(t.manager, t.study)
    assert held.counts["visits"] == held.counts["queries"] == 1
    receiving.resolve_query(
        actor=t.supervisor,
        discrepancy_id=pending.discrepancies.get().pk,
        expected_revision=1,
        reason="Rejected",
    )
    assert sheet(t.manager, t.study).ready
    lock(t.manager, t.study)


def test_timing_holds_and_manifest_without_expected_lines_block_closeout(closeout_team):
    t = closeout_team
    data = manifest(t.visit)
    receiving.dispatch(
        actor=t.portal, **data, collected_at=data["dispatched_at"] - timedelta(days=5)
    )
    for line in t.visit.specimens.all():
        receiving.receive(actor=t.supervisor, **arrival(line))
    current = sheet(t.manager, t.study)
    assert current.counts["visits"] == 1 and current.counts["queries"] == 2
    for issue in Discrepancy.objects.all():
        receiving.resolve_query(
            actor=t.supervisor,
            discrepancy_id=issue.pk,
            expected_revision=issue.revision,
            decision="rejected",
            reason="Timing decision",
        )
    assert sheet(t.manager, t.study).ready
    incomplete = make_visit(study=t.study, site=t.site)
    Shipment.objects.create(
        visit=incomplete,
        reference="Incomplete",
        dispatched_at=timezone.now(),
        declared_by=t.supervisor,
    )
    assert sheet(t.manager, t.study).counts["visits"] == 1


@pytest.mark.parametrize("status", [Specimen.Status.HELD, Specimen.Status.TIMING])
def test_unresolved_hold_without_a_query_blocks_closeout(closeout_team, status):
    t = closeout_team
    Shipment.objects.create(
        visit=t.visit,
        reference="Earlier manifest",
        dispatched_at=timezone.now(),
        declared_by=t.supervisor,
    )
    for index, requirement in enumerate(t.visit.requirements()):
        Specimen.objects.create(
            visit=t.visit,
            requirement=requirement,
            barcode=f"PRIMARY-{index}",
            specimen_type=requirement.specimen_type,
            received_at=timezone.now(),
            status=status
            if index == 0 and status == Specimen.Status.TIMING
            else Specimen.Status.REJECTED,
        )
    if status == Specimen.Status.HELD:
        assert sheet(t.manager, t.study).ready
        Specimen.objects.create(
            visit=t.visit,
            barcode="EXTRA",
            specimen_type="Other",
            received_at=timezone.now(),
            status=status,
        )
    current = sheet(t.manager, t.study)
    assert current.counts["queries"] == 0 and current.counts["visits"] == 1
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study, current.token)


@pytest.mark.requirement("CLS-012")
def test_pending_repeat_blocks_closeout_after_sponsor_acceptance(closeout_received):
    t = closeout_received
    deliver(t)
    assert sheet(t.manager, t.study).ready
    results.request_repeat(
        actor=t.analyst,
        request_id=t.line.test_requests.get().pk,
        expected_revision=t.release.revision,
        category="qc",
    )
    pending = sheet(t.manager, t.study)
    assert {key: n for key, n in pending.counts.items() if n} == {"repeat": 1}
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study, pending.token)
    assert not is_locked(t.study.pk)


@pytest.mark.requirement("CLS-001")
def test_current_result_and_sponsor_checks_are_independent(closeout_received):
    t = closeout_received

    def outstanding(**expected):
        current = sheet(t.manager, t.study)
        assert {key: n for key, n in current.counts.items() if n} == expected
        assert current.ready == (not expected)

    outstanding(unaccepted=1)
    prepare(t)
    outstanding(prepared=1, unaccepted=1)
    transfers.record_step(**t.target, action=State.VOID, reason="Unsent")
    outstanding(unaccepted=1)
    prepare(t)
    transfers.record_step(**t.target, action=State.SENT, reference="EX-1")
    outstanding(sent=1, unaccepted=1)
    transfers.record_step(**t.target, action=State.REJECTED, reference="EX-2", reason="Reissue")
    original = t.target
    review, _ = transfers.compare_acknowledgement(
        **original, content=t.reply.replace(b"accepted", b"rejected")
    )
    outstanding(comparisons=1, unaccepted=1)
    deliver(t)
    outstanding(comparisons=1)
    transfers.review_acknowledgement(
        **original, acknowledgement_id=review.pk, reason="Replacement accepted"
    )
    outstanding()
    token = sheet(t.manager, t.study).token
    assert transfers.compare_acknowledgement(**t.target, content=t.reply)[1]
    with pytest.raises(ValidationError, match="changed"):
        lock(t.manager, t.study, token)
    same = sheet(t.manager, t.study).token
    assert not transfers.compare_acknowledgement(**t.target, content=t.reply)[1]
    lock(t.manager, t.study, same)
    reopen(t.supervisor, t.study, sheet(t.supervisor, t.study).token)
    for rev, qc, state in [(1, "hold", "hold"), (2, "pass", "review")]:
        results.submit_result(
            actor=t.analyst,
            specimen_id=t.line.pk,
            expected_revision=rev,
            value="81.02",
            qc=qc,
            reason="Correct earlier value",
        )
        outstanding(**{state: 1})
    results.review_result(
        actor=t.supervisor,
        specimen_id=t.line.pk,
        expected_revision=3,
        decision="return",
        reason="Check revision",
    )
    outstanding(returned=1)
    t.release = release_result(t.line, t.analyst, t.supervisor, value="88.2", reason="Corrected")
    outstanding(unaccepted=1)
    deliver(t)
    outstanding()
    lock(t.manager, t.study)


@pytest.mark.requirement("STU-009", "STU-025", "STU-032")
def test_locked_study_preserves_access_revocation_and_other_studies(closeout_team, staff):
    t = closeout_team
    stopped = change(t.manager, t.visit, Visit.Status.CANCELLED)
    current = t.study.current_protocol()
    draft = protocols.amend_protocol(
        **t.scope, source_id=current.pk, label="Unused", reason="Proposed version"
    )
    lock(t.manager, t.study)
    target = staff("peer", "reviewer")
    other = make_visit(t.supervisor, code="OPEN")
    operations = [
        lambda: services.add_member(**t.scope, user_id=target.pk),
        lambda: services.add_site(**t.scope, site_id=other.participant.site_id, code="S2"),
        lambda: protocols.amend_protocol(**t.scope, source_id=current.pk, label="X", reason="New"),
        lambda: protocols.publish_protocol(
            **t.scope, protocol_id=draft.pk, expected_revision=1, reason="Proposed"
        ),
        lambda: protocols.save_plan(
            **t.scope, protocol_id=draft.pk, expected_revision=1, name="Later", day=9
        ),
        lambda: scheduling.register_participant(
            **t.scope,
            protocol_id=current.pk,
            site_id=t.site.pk,
            code="P2",
            reference_on=timezone.localdate(),
        ),
        lambda: scheduling.add_visit(
            **t.scope,
            participant_id=t.visit.participant_id,
            protocol_id=current.pk,
            plan_id=t.visit.plan_id,
        ),
        lambda: change(t.manager, stopped, Visit.Status.SCHEDULED),
        lambda: receiving.dispatch(actor=t.portal, **manifest(t.visit)),
    ]
    for operation in operations:
        with pytest.raises(ValidationError, match="locked"):
            operation()
    assert t.study.participants.count() == 1 and not Shipment.objects.exists()
    change(t.supervisor, other, Visit.Status.MISSED)
    services.add_member(actor=t.supervisor, study_id=other.participant.study_id, user_id=target.pk)
    before = sheet(t.supervisor, t.study)
    for operation, link in [
        (services.change_site, {"site_id": t.site.pk}),
        (services.change_member, {"user_id": t.analyst.pk}),
    ]:
        operation(**t.scope, **link, expected_revision=1, reason="Assignment ended")
        with pytest.raises(ValidationError, match="locked"):
            operation(**t.scope, **link, expected_revision=2, reason="Attempted restoration")
    with pytest.raises(PermissionDenied):
        receiving.dispatch(actor=t.portal, **manifest(t.visit))
    with pytest.raises(ValidationError, match="changed"):
        reopen(t.supervisor, t.study, before.token)
    assert is_locked(t.study.pk) and not t.study.members.get(user=t.analyst).is_active
    assert not t.study.study_sites.get().is_active


@pytest.mark.requirement("CLS-003", "REC-038")
def test_locked_study_blocks_receiving_results_and_transfer_writes(closeout_received):
    t = closeout_received
    deliver(t)
    comparison, _ = transfers.compare_acknowledgement(**t.target, content=t.reply)
    lock(t.manager, t.study)
    audit_count = AuditEvent.objects.count()
    specimen = dict(actor=t.supervisor, specimen_id=t.line.pk, expected_revision=t.line.revision)
    issue = dict(actor=t.supervisor, discrepancy_id=t.issue.pk, expected_revision=3)
    move = dict(occurred_at=timezone.now(), location="Storage")
    operations = [
        lambda: receiving.dispatch(actor=t.supervisor, **manifest(t.visit)),
        lambda: receiving.answer_query(actor=t.portal, discrepancy_id=t.issue.pk, answer="Reply"),
        lambda: receiving.receive(actor=t.supervisor, **arrival(t.line)),
        lambda: receiving.mark_missing(**specimen, reason="Missing"),
        lambda: receiving.record_unexpected(
            actor=t.supervisor,
            visit_id=t.visit.pk,
            barcode="OTHER",
            specimen_type="Extra",
            received_at=timezone.now(),
            location="Receiving",
            reason="Unexpected",
        ),
        lambda: receiving.assign_query(**issue, assignee=t.supervisor, reason="review"),
        lambda: receiving.resolve_query(**issue, reason="Resolved"),
        lambda: receiving.record_custody(**specimen, **move),
        lambda: receiving.record_aliquot(**specimen, barcode="CHILD", **move),
        lambda: results.submit_result(
            actor=t.analyst,
            specimen_id=t.line.pk,
            value="42",
            expected_revision=1,
            qc="pass",
            reason="Correction",
        ),
        lambda: results.review_result(
            actor=t.supervisor, specimen_id=t.line.pk, expected_revision=1, decision="release"
        ),
        lambda: results.preview_import(**t.scope, content=t.file),
        lambda: results.confirm_import(actor=t.supervisor, token=t.preview),
        lambda: transfers.save_specification(**t.scope, expected_version=1, **t.mapping),
        lambda: transfers.prepare(**t.scope, token="old"),
        lambda: transfers.record_step(**t.target, action=State.SENT, reference="EX"),
        lambda: transfers.record_step(**t.target, action=State.REJECTED, reference="EX"),
        lambda: transfers.record_prior_delivery(
            **t.target, confirmed=True, occurred_at=timezone.now(), reference="EX", reason="Earlier"
        ),
        lambda: transfers.compare_acknowledgement(**t.target, content=t.reply),
        lambda: transfers.review_acknowledgement(
            **t.target, acknowledgement_id=comparison.pk, reason="Resolved"
        ),
    ]
    for operation in operations:
        with pytest.raises(ValidationError, match="locked"):
            operation()
    assert AuditEvent.objects.count() == audit_count
    assert not t.line.aliquots.exists() and t.line.results.get() == t.release
    assert preview(t.supervisor, t.study) is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("CLS-011")
@pytest.mark.parametrize("competitor", ["lock", "edit"])
def test_parallel_locks_or_equal_count_edit_cannot_both_commit(study, manager, staff, competitor):
    second = staff("second", "supervisor")
    services.add_member(actor=manager, study_id=study.pk, user_id=second.pk)
    draft = study.protocols.get()
    tokens = {actor.pk: sheet(actor, study).token for actor in [manager, second]}
    ready = Barrier(2, timeout=15)

    def compete(actor):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait()
                if actor == second and competitor == "edit":
                    protocols.rename_draft(
                        actor=actor,
                        study_id=study.pk,
                        protocol_id=draft.pk,
                        expected_revision=1,
                        label="2.0",
                        reason="Correction",
                    )
                else:
                    lock(actor, study, tokens[actor.pk])
        except ValidationError as error:
            return error.messages[0]
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, [manager, second], timeout=30))
    assert outcomes.count("saved") == 1
    assert "changed" in str(outcomes) or "locked" in str(outcomes)
    draft.refresh_from_db()
    assert study.closeouts.count() + (draft.revision - 1) == 1
    assert AuditEvent.objects.filter(action="study.locked").count() == study.closeouts.count()


@pytest.mark.requirement("CLS-002")
def test_only_outstanding_alert_stops_lock_even_after_protection(closeout_received):
    from decimal import Decimal

    from results.tests.test_masking import masking_decisions
    from studies.ranges import record_alert_limit

    t = closeout_received
    record_alert_limit(
        **t.scope,
        test_code="MX1",
        unit="AU",
        lower=None,
        upper=Decimal("70"),
        source="laboratory",
        expected_version=0,
        reason="Example alert limit",
        effective_on=timezone.localdate(t.line.received_at) - timedelta(days=30),
    )
    t.release = release_result(t.line, t.analyst, t.supervisor, value="70.1", reason="Correction")
    deliver(t)
    visible = sheet(t.manager, t.study)
    assert visible.counts["alerts"] == 1 and not visible.ready
    masking_decisions(t)()
    hidden = sheet(t.manager, t.study)
    assert {key for key, n in hidden.counts.items() if n} == {"restricted"}
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study)
    assert not is_locked(t.study.pk)
