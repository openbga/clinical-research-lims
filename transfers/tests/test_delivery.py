import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from hashlib import sha256
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, connections, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.audit import record_event
from core.models import AuditEvent
from results.models import Decision, Quality
from results.services import review_result, submit_result
from results.tests.factories import release_result
from specimens.models import Shipment
from specimens.tests.factories import make_specimen
from studies import protocols
from studies.models import StudyActivity, StudyMember
from studies.tests.factories import make_visit
from transfers import selectors, services
from transfers.layout import DEFAULT_HEADERS, csv_bytes
from transfers.models import Event, Specification, State, Transfer, TransferRow
from transfers.selectors import preview, study_queue
from transfers.services import prepare, record_step

from .conftest import configure, staff

pytestmark = pytest.mark.django_db


def step(team, action, *, reference="EX-SEND", reason=""):
    return record_step(
        **team.scope,
        transfer_id=team.batch.pk,
        action=action,
        reference=reference,
        reason=reason,
    )


@pytest.mark.requirement("RES-001", "TRF-001")
def test_only_approved_latest_revisions_are_prepared(ready):
    pending = submit_result(
        actor=ready.analyst,
        specimen_id=ready.second.pk,
        expected_revision=0,
        value="342.00",
        qc=Quality.PASS,
    )
    plan = preview(ready.manager, ready.study)
    assert len(plan.rows) == 1
    content = csv_bytes(plan.specification, plan.rows)
    assert plan.digest == sha256(content).hexdigest()
    assert content.endswith(b"\r\n")
    assert b"342.00" not in content
    (row,) = csv.DictReader(io.StringIO(content.decode()))
    assert row["RESULT"] == "-0.3400" and row["UNIT"] == "AU"
    assert row["STUDY"] == ready.study.code and row["TEST"] == "A1"
    assert row["COLLECTED_AT"] == "" and row["RELEASED_AT"].endswith("Z")
    assert row["VISIT"] == "Baseline" and row["TIMEPOINT"] == "Morning"
    assert row["PARTICIPANT"] == ready.visit.participant.code
    assert row["SITE"] == ready.study.study_sites.get().code
    assert row["SPECIMEN"] == ready.first.barcode and row["CHANGE"] == "NEW"
    assert row["RELEASE"] == str(ready.released.pk)
    review_result(
        actor=ready.reviewer,
        specimen_id=ready.second.pk,
        expected_revision=pending.revision,
        decision=Decision.RELEASE,
    )
    with pytest.raises(ValidationError, match="latest rows"):
        prepare(**ready.scope, token=plan.token)
    assert not Transfer.objects.exists()
    next_plan = preview(ready.manager, ready.study)
    assert len(next_plan.rows) == 2
    batch = prepare(**ready.scope, token=next_plan.token)
    assert csv_bytes(batch.specification, batch.rows.all()) == csv_bytes(
        next_plan.specification, next_plan.rows
    )
    with pytest.raises(ValidationError):
        prepare(**ready.scope, token=next_plan.token)


@pytest.mark.requirement("TRF-003", "TRF-012")
def test_rejection_and_correction_are_linked_to_what_was_sent(prepared):
    t = prepared
    original = t.batch.rows.get()
    assert study_queue(t.manager).get().awaiting_handoff
    assert not study_queue(t.manager).get().awaiting_response
    step(t, State.SENT)
    assert study_queue(t.manager).get().awaiting_response
    assert not study_queue(t.manager).get().awaiting_handoff
    assert not study_queue(t.manager).get().has_results
    assert not preview(t.manager, t.study)
    step(t, State.REJECTED, reason="Use updated test code.")
    assert not study_queue(t.manager).get().awaiting_response
    assert study_queue(t.manager).get().has_results
    spec = configure(t, version=1, codes={"MX1": "NEW1", "MX2": "NEW2"})
    plan = preview(t.manager, t.study)
    assert plan.specification == spec
    (row,) = plan.rows
    assert row.previous == original
    assert row.cells["change"] == "REISSUE"
    assert row.cells["prior_batch"] == str(t.batch)
    assert row.cells["test"] == "NEW1" and original.cells["test"] == "A1"
    t.batch = prepare(**t.scope, token=plan.token)
    step(t, State.SENT)
    step(t, State.ACCEPTED)
    assert not preview(t.manager, t.study)
    release = release_result(t.first, t.analyst, t.reviewer, value="4.60", reason="Correction")
    (revised,) = preview(t.manager, t.study).rows
    assert revised.previous == t.batch.rows.get()
    assert revised.result == release
    assert revised.cells["change"] == "CORRECTION"
    assert revised.cells["prior_release"] == str(t.released.pk)
    assert revised.cells["prior_revision"] == "1"
    assert revised.cells["revision"] == "2" and revised.cells["result"] == "4.60"


@pytest.mark.requirement("RES-004", "TRF-002", "TRF-024")
def test_pending_correction_suspends_prepared_file_until_void(prepared):
    t = prepared
    entry = submit_result(
        actor=t.analyst,
        specimen_id=t.first.pk,
        expected_revision=1,
        value="9.00",
        qc=Quality.PASS,
        reason="Review correction",
    )
    with pytest.raises(ValidationError, match="Void"):
        step(t, State.SENT)
    for blank in ("", " "):
        with pytest.raises(ValidationError) as missing:
            step(t, State.VOID, reason=blank)
        assert "reason" in missing.value.message_dict
    reason = "Previous value is under review."
    step(t, State.VOID, reference="", reason=reason)
    event = t.batch.events.get()
    assert (event.action, event.actor, event.reason) == (State.VOID, t.manager, reason)
    assert preview(t.manager, t.study) is None
    review_result(
        actor=t.reviewer,
        specimen_id=t.first.pk,
        expected_revision=entry.revision,
        decision=Decision.RELEASE,
    )
    (row,) = preview(t.manager, t.study).rows
    assert row.cells["change"] == "NEW" and not row.previous
    assert row.cells["result"] == "9.00"


@pytest.mark.requirement("TRF-022")
def test_void_rechecks_role_and_study_access(prepared):
    t = prepared
    StudyMember.objects.filter(study=t.study, user=t.manager).update(is_active=False)
    for actor in (t.analyst, t.manager):
        with pytest.raises(PermissionDenied):
            record_step(
                actor=actor,
                study_id=t.study.pk,
                transfer_id=t.batch.pk,
                action=State.VOID,
                reason="Unsent",
            )
    assert not t.batch.events.exists()
    assert not AuditEvent.objects.filter(action="transfer.void").exists()


def fail_after_write(**kwargs):
    record_event(**kwargs)
    raise RuntimeError("audit failure")


@pytest.mark.requirement("TRF-026")
def test_void_can_be_retried_after_audit_failure(prepared, monkeypatch):
    t = prepared
    activity = StudyActivity.objects.get(study=t.study)
    revision = activity.revision
    reason = "Replace unsent file"

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_after_write)
        with pytest.raises(RuntimeError, match="audit failure"):
            step(t, State.VOID, reference="", reason=reason)
    activity.refresh_from_db()
    assert activity.revision == revision
    assert not t.batch.events.exists()
    assert not AuditEvent.objects.filter(action="transfer.void").exists()
    assert study_queue(t.manager).get().awaiting_handoff
    assert preview(t.manager, t.study) is None

    step(t, State.VOID, reference="", reason=reason)
    with pytest.raises(ValidationError, match="no longer at this step"):
        step(t, State.VOID, reference="", reason=reason)
    activity.refresh_from_db()
    assert activity.revision == revision + 1
    event = t.batch.events.get()
    assert (event.action, event.actor, event.reason) == (State.VOID, t.manager, reason)
    audit = AuditEvent.objects.get(action="transfer.void")
    assert audit.actor == t.manager and not audit.reason
    assert audit.study_id == t.study.pk and audit.object_id == str(t.batch.pk)
    assert audit.before == {"state": State.PREPARED}
    assert audit.after == {"state": State.VOID, "event": event.pk}
    assert not study_queue(t.manager).get().awaiting_handoff
    (replacement,) = preview(t.manager, t.study).rows
    assert replacement.result == t.released


@pytest.mark.requirement("TRF-027", "TRF-028")
def test_void_preserves_history_and_the_last_actual_delivery(prepared, client):
    t = prepared
    original = t.batch.rows.get()
    step(t, State.SENT)
    step(t, State.REJECTED, reason="Check headings")
    t.batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
    row = t.batch.rows.get()
    client.force_login(t.manager)
    downloads = [
        reverse(route, args=[t.batch.pk])
        for route in ("transfer-download", "transfer-edc-download")
    ]
    for path in downloads:
        assert client.get(path).status_code == 200
    step(t, State.VOID, reference="", reason="Replace unsent reissue")
    for path in downloads:
        assert client.get(path).status_code == 404
    with pytest.raises(ValidationError, match="no longer at this step"):
        step(t, State.SENT)
    archived = selectors.delivery_history(t.manager, t.study).get(pk=t.batch.pk)
    assert archived.state == State.VOID
    frozen = selectors.frozen_rows(t.manager, archived).get()
    assert frozen == row and frozen.cells == row.cells
    (replacement,) = preview(t.manager, t.study).rows
    assert replacement.previous == original
    assert replacement.cells["prior_batch"] == str(original.transfer)
    assert replacement.cells["change"] == "REISSUE"


@pytest.mark.requirement("TRF-005", "TRF-009")
def test_cannot_acknowledge_an_unsent_or_already_decided_batch(prepared):
    t = prepared
    for invalid in (State.ACCEPTED, State.REJECTED, State.PREPARED, "unknown"):
        with pytest.raises(ValidationError):
            step(t, invalid)
    with pytest.raises(ValidationError):
        step(t, State.SENT, reference=" ")
    step(t, State.SENT, reference="DELIVERY-99")
    for action in (State.ACCEPTED, State.REJECTED):
        with pytest.raises(ValidationError) as missing:
            step(t, action, reference=" ", reason="Check mapping")
        assert "reference" in missing.value.message_dict
    with pytest.raises(ValidationError) as missing:
        step(t, State.REJECTED, reason=" ")
    assert "reason" in missing.value.message_dict
    step(t, State.ACCEPTED, reference="RECEIPT-4")
    for closed in State.values:
        with pytest.raises(ValidationError):
            step(t, closed)
    assert list(t.batch.events.values_list("action", flat=True)) == [State.SENT, State.ACCEPTED]
    events = list(AuditEvent.objects.filter(action__startswith="transfer."))
    assert [event.action for event in events] == [
        "transfer.specification",
        "transfer.prepared",
        "transfer.sent",
        "transfer.accepted",
    ]
    for event in events:
        assert event.actor == t.manager
        for private in ["DELIVERY-99", "RECEIPT-4", t.first.barcode, "-0.3400", "Agreed layout"]:
            assert private not in str((event.before, event.after, event.reason))


def response_audits():
    return AuditEvent.objects.filter(action__in=["transfer.accepted", "transfer.rejected"])


def assert_response(team, actor, action, reference, reason):
    sent, response = team.batch.events.all()
    assert sent.action == State.SENT
    assert (response.actor, response.action) == (actor, action)
    assert (response.reference, response.reason) == (reference, reason)
    audit = response_audits().get()
    assert audit.actor == actor and audit.action == f"transfer.{action}"
    assert audit.study_id == team.study.pk and audit.object_id == str(team.batch.pk)
    assert audit.before == {"state": State.SENT}
    assert audit.after == {"state": action, "event": response.pk}
    assert not audit.reason


@pytest.mark.requirement("TRF-007")
@pytest.mark.parametrize("action", [State.ACCEPTED, State.REJECTED])
def test_final_response_rechecks_role_and_study_access(prepared, action):
    t = prepared
    sent = step(t, State.SENT)
    StudyMember.objects.filter(study=t.study, user=t.manager).update(is_active=False)
    for actor in (t.analyst, t.manager):
        with pytest.raises(PermissionDenied):
            record_step(
                actor=actor,
                study_id=t.study.pk,
                transfer_id=t.batch.pk,
                action=action,
                reference="EX-REPLY",
                reason="Check mapping",
            )
    assert list(t.batch.events.all()) == [sent]
    assert not response_audits().exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("TRF-010")
def test_competing_final_responses_save_one_decision_and_matching_audit(prepared):
    t = prepared
    step(t, State.SENT)
    other = staff("supervisor")
    StudyMember.objects.create(user=other, study=t.study)
    replies = [
        (t.manager, State.ACCEPTED, "EX-ACCEPT", ""),
        (other, State.REJECTED, "EX-REJECT", "Check mapping"),
    ]
    start = Barrier(2, timeout=10)

    def respond(reply):
        actor, action, reference, reason = reply
        try:
            start.wait()
            record_step(
                actor=actor,
                study_id=t.study.pk,
                transfer_id=t.batch.pk,
                action=action,
                reference=reference,
                reason=reason,
            )
            return reply
        except ValidationError as error:
            assert "no longer at this step" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(respond, replies))
    (winner,) = [reply for reply in outcomes if reply is not None]
    assert_response(t, *winner)


@pytest.mark.requirement("TRF-011")
@pytest.mark.parametrize("action", [State.ACCEPTED, State.REJECTED])
def test_final_response_can_be_retried_after_audit_failure(prepared, monkeypatch, action):
    t = prepared
    sent = step(t, State.SENT)
    activity = StudyActivity.objects.get(study=t.study)
    revision = activity.revision
    reason = "Check mapping" if action == State.REJECTED else ""

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_after_write)
        with pytest.raises(RuntimeError, match="audit failure"):
            step(t, action, reference="EX-REPLY", reason=reason)
    activity.refresh_from_db()
    assert activity.revision == revision
    assert list(t.batch.events.all()) == [sent]
    assert not response_audits().exists()
    assert study_queue(t.manager).get().awaiting_response
    assert not preview(t.manager, t.study)

    step(t, action, reference="EX-REPLY", reason=reason)
    activity.refresh_from_db()
    assert activity.revision == revision + 1
    assert_response(t, t.manager, action, "EX-REPLY", reason)
    assert not study_queue(t.manager).get().awaiting_response
    assert bool(preview(t.manager, t.study)) == (action == State.REJECTED)


def test_approval_in_another_study_is_never_issued(ready):
    other = make_visit(ready.manager, code="OTHER-02")
    different = other.participant.study
    assert study_queue(ready.manager).count() == 2
    with pytest.raises(ValidationError):
        prepare(
            actor=ready.manager,
            study_id=different.pk,
            token=preview(ready.manager, ready.study).token,
        )
    StudyMember.objects.filter(study=ready.study, user=ready.manager).update(is_active=False)
    assert list(study_queue(ready.manager)) == [different]
    with pytest.raises(PermissionDenied):
        preview(ready.manager, ready.study)
    with pytest.raises(PermissionDenied):
        configure(ready)
    with pytest.raises(PermissionDenied):
        prepare(**ready.scope, token="ignored")
    admin = staff("admin")
    assert preview(admin, ready.study)
    assert not preview(admin, different)


def test_stale_actor_or_incorrect_role_cannot_record_handoff(prepared):
    t = prepared
    for outsider in (t.analyst, t.reviewer, staff("supervisor"), None):
        with pytest.raises(PermissionDenied):
            record_step(
                actor=outsider,
                study_id=t.study.pk,
                transfer_id=t.batch.pk,
                action=State.SENT,
                reference="EX-OFF",
            )
    User.objects.filter(pk=t.manager.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        step(t, State.SENT)
    assert not Event.objects.exists()


@pytest.mark.requirement("TRF-018")
def test_specification_changes_are_versioned_and_old_confirmations_expire(ready):
    plan = preview(ready.manager, ready.study)
    changed = {**DEFAULT_HEADERS, "test": "ASSAY"}
    with pytest.raises(ValidationError, match="Reload"):
        configure(ready, headers=changed)
    with pytest.raises(ValidationError, match="Change a column"):
        configure(ready, version=1)
    with pytest.raises(ValidationError, match="required"):
        configure(ready, version=1, headers=changed, reason="")
    configure(ready, version=1, headers=changed)
    with pytest.raises(ValidationError):
        prepare(**ready.scope, token=plan.token)
    current = preview(ready.manager, ready.study)
    assert b'"ASSAY"' in csv_bytes(current.specification, current.rows)
    batch = prepare(**ready.scope, token=current.token)
    with pytest.raises(ValidationError, match="void"):
        configure(ready, version=2)
    record_step(**ready.scope, transfer_id=batch.pk, action=State.VOID, reason="Never sent.")
    with pytest.raises(ValidationError):
        prepare(**ready.scope, token=current.token)
    assert list(Specification.objects.order_by("pk").values_list("version", flat=True)) == [1, 2]
    assert configure(ready, version=2).version == 3


@pytest.mark.requirement("TRF-016")
def test_mapping_requires_exact_coverage_and_distinct_safe_codes(team):
    for codes in (
        {"MX1": "MISS"},
        {"MX1": "A1", "MX2": "A2", "MX3": "A3"},
        {"MX1": "A", "MX2": "a"},
        {"MX1": "-A", "MX2": "B"},
    ):
        with pytest.raises(ValidationError):
            configure(team, codes=codes)
    for heading in ("@STUDY", "test", "1subject", "x\nheader", "x" * 41):
        with pytest.raises(ValidationError):
            configure(team, headers={**DEFAULT_HEADERS, "study": heading})
    with pytest.raises(ValidationError):
        configure(team, headers={})
    assert not Specification.objects.exists()


def test_invalid_source_is_rejected_without_altering_the_value(ready):
    plan = preview(ready.manager, ready.study)
    (row,) = plan.rows
    for unsafe in ("@text", "\tname", "\n9", " +entry", "\ufeffname", "＝1", "-1+2"):
        row.cells["visit"] = unsafe
        with pytest.raises(ValidationError, match="Row 1: Visit"):
            csv_bytes(ready.spec, [row])
    row.cells["visit"] = 'A, B "label"'
    (parsed,) = csv.DictReader(io.StringIO(csv_bytes(ready.spec, [row]).decode()))
    assert parsed["VISIT"] == row.cells["visit"]


def test_batches_are_bounded_and_skip_already_issued_rows(ready, monkeypatch):
    monkeypatch.setattr(selectors, "BATCH_SIZE", 1)
    other = release_result(ready.second, ready.analyst, ready.reviewer)
    first = preview(ready.manager, ready.study)
    assert first.more and len(first.rows) == 1
    ready.batch = prepare(**ready.scope, token=first.token)
    assert preview(ready.manager, ready.study) is None
    step(ready, State.SENT)
    second = preview(ready.manager, ready.study)
    assert not second.more and second.rows[0].result == other


def test_preparation_rolls_back_when_audit_fails(ready, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("audit failure")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError):
        prepare(**ready.scope, token=preview(ready.manager, ready.study).token)
    assert not Transfer.objects.exists() and not TransferRow.objects.exists()


def test_postgres_preserves_spec_rows_and_decisions(prepared):
    step(prepared, State.SENT)
    for model in (Transfer, TransferRow, Specification, Event):
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            model.objects.update(id=F("id"))
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        Event.objects.all().delete()


def test_fresh_seed_shows_three_studies_and_no_duplicate_issues(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-laboratory-example")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    manager = User.objects.get(username="demo_data_manager")
    aurora, orbit, zenith = study_queue(manager)
    assert zenith.code == "ZENITH-03" and not zenith.has_results
    assert aurora.code == "AURORA-01" and aurora.has_results
    assert orbit.code == "ORBIT-02" and orbit.awaiting_response
    plan = preview(manager, aurora)
    assert len(plan.rows) == 6
    assert all(row.cells["change"] == "REISSUE" for row in plan.rows)
    assert b'"ASSAY"' in csv_bytes(plan.specification, plan.rows)
    assert not preview(manager, orbit)
    call_command("seed_demo", verbosity=0)
    assert Transfer.objects.count() == 2


def test_collection_time_is_the_actual_visit_timestamp_and_changes_the_digest(ready, settings):
    t = ready
    configure(t, version=1, headers={**DEFAULT_HEADERS, "collected_at": "COLLECTED_UTC"})
    absent = preview(t.manager, t.study)
    now = timezone.now().replace(microsecond=0)
    actual = now - timedelta(hours=2)
    Shipment.objects.create(
        visit=t.visit,
        reference="EX-SHIP",
        dispatched_at=now,
        collected_at=actual,
        collection_timezone=settings.TIME_ZONE,
        declared_by=t.manager,
    )
    plan = preview(t.manager, t.study)
    assert plan.digest != absent.digest
    with pytest.raises(ValidationError):
        prepare(**t.scope, token=absent.token)
    transfer = prepare(**t.scope, token=plan.token)
    content = csv_bytes(transfer.specification, transfer.rows.all())
    (row,) = csv.DictReader(io.StringIO(content.decode()))
    assert row["COLLECTED_UTC"] == actual.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert row["COLLECTED_UTC"] != row["RELEASED_AT"]
    assert sha256(content).hexdigest() == transfer.checksum


@pytest.mark.django_db(transaction=True)
def test_two_managers_confirming_one_preview_create_one_file(ready):
    other = staff("data_manager", "second-manager")
    StudyMember.objects.create(user=other, study=ready.study)
    token = preview(ready.manager, ready.study).token
    start = Barrier(2, timeout=10)

    def confirm(actor):
        try:
            start.wait()
            return prepare(actor=actor, study_id=ready.study.pk, token=token).pk
        except ValidationError:
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(confirm, [ready.manager, other]))
    assert outcomes.count(None) == 1
    assert Transfer.objects.get().pk in outcomes
    assert TransferRow.objects.count() == 1


@pytest.mark.requirement("TRF-016", "TRF-018")
def test_an_amended_protocol_cannot_relabel_an_earlier_release_or_file(prepared):
    t = prepared
    actor = staff("study_manager")
    StudyMember.objects.create(user=actor, study=t.study)
    archive = csv_bytes(t.batch.specification, t.batch.rows.all())
    step(t, State.SENT)
    amendment = protocols.amend_protocol(
        actor=actor,
        study_id=t.study.pk,
        source_id=t.visit.plan.protocol_id,
        label="Version 2",
        reason="Change the time point and add a test.",
    )
    plan = amendment.plans.get()
    draft = dict(actor=actor, study_id=t.study.pk, protocol_id=amendment.pk)
    protocols.save_plan(
        **draft,
        expected_revision=1,
        plan_id=plan.pk,
        name="Follow-up",
        timepoint="30 min before",
        day=2,
        reason="Updated schedule",
    )
    protocols.save_requirement(
        **draft,
        expected_revision=2,
        plan_id=plan.pk,
        specimen_type="Matrix C",
        storage_condition="ambient",
        test_code="MX3",
        unit="AU",
    )
    protocols.publish_protocol(**draft, expected_revision=3, reason="Approved schedule")
    fresh = make_visit(study=t.study)
    specimen = make_specimen(
        fresh, requirement=fresh.requirements().get(test_code="MX3"), barcode="EX-MX3"
    )
    release_result(specimen, t.analyst, t.reviewer)
    with pytest.raises(ValidationError, match="Revise the specification"):
        preview(t.manager, t.study)
    configure(t, version=1, codes={"MX1": "A1", "MX2": "A2", "MX3": "A3"})
    release_result(t.first, t.analyst, t.reviewer, value="3.20", reason="Replace earlier revision")
    current = preview(t.manager, t.study)
    later, earlier = current.rows
    assert later.cells["protocol"] == "Version 2" and later.cells["test"] == "A3"
    assert later.cells["visit"] == "Follow-up" and later.cells["timepoint"] == "30 min before"
    assert earlier.cells["protocol"] == "Version 1" and earlier.cells["change"] == "CORRECTION"
    assert earlier.cells["visit"] == "Baseline" and earlier.cells["timepoint"] == "Morning"
    assert earlier.previous == t.batch.rows.get()
    assert csv_bytes(t.batch.specification, t.batch.rows.all()) == archive
