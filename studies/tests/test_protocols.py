"""Draft integrity, concurrent edits and retention of the plan a visit actually used."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction

from core.audit import snapshot
from core.models import AuditEvent
from studies import protocols
from studies.models import Protocol, Requirement, Study, StudyActivity, Visit, VisitPlan
from studies.tests.factories import make_visit


@pytest.fixture
def setup(study, manager):
    return {"actor": manager, "study_id": study.pk, "protocol_id": study.protocols.get().pk}


@pytest.mark.requirement("STU-001", "STU-036")
def test_publishing_requires_a_complete_schedule_and_review_of_last_change(setup, study):
    with pytest.raises(ValidationError, match="at least one visit"):
        protocols.publish_protocol(**setup, expected_revision=1, reason="Ready")
    with pytest.raises(ValidationError, match="Day 1"):
        protocols.save_plan(**setup, expected_revision=1, day=0, name="Day zero")
    plan = protocols.save_plan(**setup, expected_revision=1, name="Baseline", day=1)
    with pytest.raises(ValidationError, match="already in the version"):
        protocols.save_plan(**setup, expected_revision=2, name="baseline", day=5)
    with pytest.raises(ValidationError, match="every visit"):
        protocols.publish_protocol(**setup, expected_revision=2, reason="Ready")
    item = protocols.save_requirement(
        **setup,
        expected_revision=2,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU",
    )
    with pytest.raises(ValidationError, match="already expects"):
        protocols.save_requirement(
            **setup,
            expected_revision=3,
            plan_id=plan.pk,
            specimen_type="Matrix B",
            storage_condition="ambient",
            test_code="x",
            unit="AU",
        )
    with pytest.raises(ValidationError, match="Reload"):
        protocols.publish_protocol(**setup, expected_revision=2, reason="Old review")
    with pytest.raises(ValidationError, match="reason"):
        protocols.publish_protocol(**setup, expected_revision=3, reason=" ")
    assert study.current_protocol() is None
    current = protocols.publish_protocol(**setup, expected_revision=3, reason="Schedule reviewed")
    assert current.published_by == setup["actor"]
    assert current == study.current_protocol()
    event = AuditEvent.objects.get(action="protocol.published")
    assert event.actor == current.published_by and event.study == study
    assert event.object_id == str(current.pk)
    assert event.reason == "Schedule reviewed"
    assert event.before["published_by"] is None
    assert event.after["published_by"] == current.published_by_id
    assert event.before["published_at"] is None
    assert event.after["published_at"] == snapshot(current)["published_at"]
    assert event.before["revision"] == 3
    assert event.after["revision"] == current.revision == 4
    with pytest.raises(ValidationError, match="unpublished"):
        protocols.remove_requirement(
            **setup,
            expected_revision=4,
            plan_id=plan.pk,
            requirement_id=item.pk,
            reason="Wrong version",
        )


@pytest.fixture
def publication(closeout_team):
    t = closeout_team
    draft = protocols.amend_protocol(
        **t.scope, source_id=t.visit.plan.protocol_id, label="2", reason="Update schedule"
    )
    return dict(study_id=t.study.pk, protocol_id=draft.pk, expected_revision=draft.revision)


@pytest.mark.requirement("STU-035")
def test_publication_requires_a_manager_with_current_study_access(
    closeout_team, staff, publication
):
    t = closeout_team
    for actor in (t.analyst, t.portal, staff("unassigned", "study_manager")):
        with pytest.raises(PermissionDenied):
            protocols.publish_protocol(**publication, actor=actor, reason="Reviewed")

    draft = t.study.protocols.get(published_at=None)
    assert draft.revision == publication["expected_revision"]
    assert t.study.current_protocol() == t.visit.plan.protocol
    assert StudyActivity.objects.get(study=t.study).revision == 1
    assert not AuditEvent.objects.filter(action="protocol.published").exists()
    protocols.publish_protocol(**publication, actor=t.supervisor, reason="Reviewed")
    assert t.study.current_protocol() == draft


@pytest.mark.requirement("STU-037")
@pytest.mark.django_db(transaction=True)
def test_competing_publishers_save_one_decision_and_event(closeout_team, publication):
    t = closeout_team
    start = Barrier(2)

    def attempt(actor):
        try:
            start.wait(timeout=10)
            protocols.publish_protocol(
                **publication, actor=actor, reason=f"Reviewed by {actor.username}"
            )
            return actor
        except ValidationError as error:
            assert "unpublished" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [t.manager, t.supervisor]))

    assert results.count(None) == 1
    winner = next(actor for actor in results if actor is not None)
    current = t.study.current_protocol()
    assert current.pk == publication["protocol_id"]
    assert current.published_by == winner
    assert current.revision == publication["expected_revision"] + 1
    assert StudyActivity.objects.get(study=t.study).revision == 2
    event = AuditEvent.objects.get(action="protocol.published")
    assert event.actor == winner and event.study == t.study
    assert event.object_id == str(current.pk)
    assert event.reason == f"Reviewed by {winner.username}"


@pytest.mark.requirement("STU-038")
def test_failed_publication_audit_keeps_the_previous_schedule_until_retry(
    closeout_team, publication, monkeypatch
):
    t = closeout_team
    request = dict(**publication, actor=t.manager, reason="Reviewed")
    events = AuditEvent.objects.filter(action="protocol.published")
    record_event = protocols.record_event

    def fail_after_recording(**kwargs):
        record_event(**kwargs)
        assert events.get().object_id == str(publication["protocol_id"])
        assert t.study.current_protocol().pk == publication["protocol_id"]
        raise RuntimeError("Audit interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(protocols, "record_event", fail_after_recording)
        with pytest.raises(RuntimeError, match="Audit interrupted"):
            protocols.publish_protocol(**request)

    assert not events.exists()
    assert t.study.current_protocol() == t.visit.plan.protocol
    draft = t.study.protocols.get(published_at=None)
    assert draft.published_by is None and draft.revision == publication["expected_revision"]
    assert StudyActivity.objects.get(study=t.study).revision == 1

    protocols.publish_protocol(**request)
    assert t.study.current_protocol() == draft
    assert StudyActivity.objects.get(study=t.study).revision == 2
    assert events.get().object_id == str(draft.pk)


def test_draft_change_reasons_required_and_only_remove_empty_visits(setup, study):
    plan = protocols.save_plan(**setup, expected_revision=1, name="A", day=-1)
    with pytest.raises(ValidationError, match="reason"):
        protocols.save_plan(**setup, expected_revision=2, plan_id=plan.pk, name="A", day=1)
    with pytest.raises(ValidationError, match="Change at least one"):
        protocols.save_plan(
            **setup, expected_revision=2, plan_id=plan.pk, name="A", day=-1, reason="No change"
        )
    plan = protocols.save_plan(
        **setup, expected_revision=2, plan_id=plan.pk, name="B", day=2, reason="Correct visit"
    )
    item = protocols.save_requirement(
        **setup,
        expected_revision=3,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU",
    )
    item = protocols.save_requirement(
        **setup,
        expected_revision=4,
        plan_id=plan.pk,
        requirement_id=item.pk,
        reason="Correct unit",
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU/L",
    )
    with pytest.raises(ValidationError, match="requirements before"):
        protocols.remove_plan(**setup, expected_revision=5, plan_id=plan.pk, reason="Remove")
    protocols.remove_requirement(
        **setup,
        expected_revision=5,
        plan_id=plan.pk,
        requirement_id=item.pk,
        reason="Dropped requirement",
    )
    protocols.remove_plan(**setup, expected_revision=6, plan_id=plan.pk, reason="Dropped visit")
    protocol = study.protocols.get()
    assert not protocol.plans.exists()
    assert protocol.revision == 7
    change = AuditEvent.objects.get(action="protocol.requirement_edited")
    assert change.before["unit"] == "AU"
    assert change.after["unit"] == "AU/L"
    assert change.after["draft_revision"] == 5


@pytest.mark.requirement("STU-018")
def test_a_draft_is_isolated_from_other_studies_and_published_versions(manager):
    visit = make_visit(manager)
    other = make_visit(manager, code="OTHER-1")
    study = visit.participant.study
    source = visit.plan.protocol
    amend = {
        "actor": manager,
        "study_id": study.pk,
        "source_id": source.pk,
        "reason": "Change schedule",
    }
    with pytest.raises(ValidationError, match="different version"):
        protocols.amend_protocol(**amend, label=source.label.lower())
    draft = protocols.amend_protocol(**amend, label="2.0")
    with pytest.raises(ValidationError, match="existing draft"):
        protocols.amend_protocol(**amend, label="3.0")
    copied = draft.plans.get()
    assert copied.pk != visit.plan_id
    assert list(copied.requirements.values_list("test_code", flat=True)) == ["MX1", "MX2"]
    setup = {
        "actor": manager,
        "study_id": study.pk,
        "protocol_id": draft.pk,
        "expected_revision": 1,
    }
    with pytest.raises(ValidationError, match="no longer in the draft"):
        protocols.remove_plan(**setup, plan_id=other.plan_id, reason="Wrong study")
    with pytest.raises(ValidationError, match="no longer in the visit"):
        protocols.remove_requirement(
            **setup,
            plan_id=copied.pk,
            requirement_id=visit.requirements().first().pk,
            reason="Wrong version",
        )
    protocols.remove_requirement(
        **setup,
        plan_id=copied.pk,
        requirement_id=copied.requirements.first().pk,
        reason="Narrow schedule",
    )
    protocols.publish_protocol(**{**setup, "expected_revision": 2}, reason="Revised")
    assert visit.requirements().count() == 2
    assert study.current_protocol().plans.get().requirements.count() == 1
    with pytest.raises(ValidationError, match="current published version"):
        protocols.amend_protocol(**amend, label="3.0")
    assert not study.protocols.filter(published_at=None).exists()


@pytest.mark.requirement("STU-017")
def test_amendment_requires_a_manager_with_current_study_access(closeout_team, staff):
    t = closeout_team
    amendment = dict(
        study_id=t.study.pk, source_id=t.visit.plan.protocol_id, label="2", reason="New schedule"
    )
    for actor in (t.analyst, t.portal, staff("unassigned", "study_manager")):
        with pytest.raises(PermissionDenied):
            protocols.amend_protocol(actor=actor, **amendment)
    assert not t.study.protocols.filter(published_at=None).exists()
    assert not AuditEvent.objects.filter(action="protocol.amendment_started").exists()
    draft = protocols.amend_protocol(actor=t.supervisor, **amendment)
    assert t.study.protocols.get(published_at=None) == draft


@pytest.mark.requirement("STU-020")
@pytest.mark.django_db(transaction=True)
def test_competing_amendments_save_one_schedule_and_its_source(closeout_team):
    t = closeout_team
    source = t.visit.plan.protocol
    start = Barrier(2)

    def attempt(actor):
        try:
            start.wait(timeout=10)
            return protocols.amend_protocol(
                actor=actor,
                study_id=t.study.pk,
                source_id=source.pk,
                label=f"Draft {actor.username}",
                reason=f"Proposal by {actor.username}",
            )
        except ValidationError as error:
            assert "existing draft" in str(error)
            return None
        finally:
            connections.close_all()

    actors = [t.manager, t.supervisor]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, actors))

    assert results.count(None) == 1
    draft = t.study.protocols.get(published_at=None)
    winner = actors[results.index(draft)]
    assert draft.label == f"Draft {winner.username}"
    assert draft.number == source.number + 1
    copied = draft.plans.get().requirements.values_list("test_code", flat=True)
    assert sorted(copied) == ["MX1", "MX2"]
    assert t.study.current_protocol() == source
    assert StudyActivity.objects.get(study=t.study).revision == 1
    event = AuditEvent.objects.get(action="protocol.amendment_started")
    assert event.actor == winner and event.study == t.study
    assert event.object_id == str(draft.pk) and event.after["source_id"] == source.pk
    assert event.reason == f"Proposal by {winner.username}"


@pytest.mark.requirement("STU-021")
def test_failed_schedule_copy_leaves_no_amendment_until_retry(closeout_team, monkeypatch):
    t = closeout_team
    source = t.visit.plan.protocol
    amendment = dict(**t.scope, source_id=source.pk, label="2", reason="Revise schedule")
    events = AuditEvent.objects.filter(action="protocol.amendment_started")
    bulk_create = Requirement.objects.bulk_create

    def fail_after_copy(items):
        bulk_create(items)
        draft = t.study.protocols.get(published_at=None)
        assert draft.plans.get().requirements.exists()
        assert events.get().object_id == str(draft.pk)
        raise RuntimeError("Copy interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Requirement.objects, "bulk_create", fail_after_copy)
        with pytest.raises(RuntimeError, match="Copy interrupted"):
            protocols.amend_protocol(**amendment)

    assert t.study.protocols.get() == source
    assert not events.exists()
    assert not StudyActivity.objects.filter(study=t.study).exists()
    assert t.visit.requirements().count() == 2

    draft = protocols.amend_protocol(**amendment)
    assert draft.number == source.number + 1
    assert draft.plans.get().requirements.count() == 2
    assert StudyActivity.objects.get(study=t.study).revision == 1
    assert events.get().object_id == str(draft.pk)


@pytest.mark.requirement("STU-002")
def test_database_guards_against_rewriting_published_history_or_scheduling_from_draft(manager):
    visit = make_visit(manager)
    study = visit.participant.study
    source = visit.plan.protocol
    draft = protocols.amend_protocol(
        actor=manager, study_id=study.pk, source_id=source.pk, label="2", reason="Amend schedule"
    )
    other = make_visit(manager, code="OTHER-1")
    for operation in [
        lambda: Study.objects.filter(pk=study.pk).update(sponsor="Replacement sponsor"),
        lambda: study.study_sites.update(code="SECOND"),
        lambda: study.participants.update(code="New"),
        lambda: Protocol.objects.filter(pk=source.pk).update(label="Wrong"),
        lambda: VisitPlan.objects.filter(pk=visit.plan_id).update(day=4),
        lambda: VisitPlan.objects.create(protocol=source, day=2, name="Late addition"),
        lambda: visit.requirements().update(unit="Revised"),
        lambda: visit.requirements().delete(),
        lambda: Requirement.objects.create(
            plan=visit.plan, test_code="THIRD", unit="X", specimen_type="Y"
        ),
        lambda: draft.plans.update(protocol=source),
        lambda: Visit.objects.filter(pk=visit.pk).update(scheduled_on=date(2030, 1, 1)),
        lambda: Visit.objects.filter(pk=visit.pk).delete(),
        lambda: Visit.objects.create(
            participant=visit.participant, plan=draft.plans.get(), scheduled_on=visit.scheduled_on
        ),
        lambda: Visit.objects.create(
            participant=visit.participant, plan=other.plan, scheduled_on=visit.scheduled_on
        ),
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            operation()
    assert visit.requirements().count() == 2


@pytest.mark.parametrize(
    "unsafe", ["=A", " @name", "-30 min", "+X", "＝formula", "X\nY", "X\u200bY", "X\u2028Y"]
)
def test_exported_text_is_validated_before_it_can_be_frozen(setup, unsafe):
    with pytest.raises(ValidationError, match="one line"):
        protocols.save_plan(**setup, expected_revision=1, name="Baseline", day=1, timepoint=unsafe)
    plan = protocols.save_plan(
        **setup, expected_revision=1, name="Baseline", day=1, timepoint="30 min before"
    )
    with pytest.raises(ValidationError, match="one line"):
        protocols.save_requirement(
            **setup,
            expected_revision=2,
            plan_id=plan.pk,
            specimen_type=unsafe,
            test_code="X",
            unit="AU",
        )
    protocols.save_requirement(
        **setup,
        expected_revision=2,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU",
    )
    # A draft stored before the validator was introduced is checked at publication as well.
    plan.requirements.update(unit=unsafe)
    with pytest.raises(ValidationError, match="one line"):
        protocols.publish_protocol(**setup, expected_revision=3, reason="Reviewed")
    assert not Protocol.objects.filter(published_at__isnull=False).exists()


def test_correct_draft_label_preserves_schedule_and_invalidates_old_publication_form(setup, study):
    plan = protocols.save_plan(**setup, expected_revision=1, name="A", day=1)
    protocols.save_requirement(
        **setup,
        expected_revision=2,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU",
    )
    with pytest.raises(ValidationError, match="different label"):
        protocols.rename_draft(**setup, expected_revision=3, label="1.0", reason="Same label")
    with pytest.raises(ValidationError, match="one line"):
        protocols.rename_draft(**setup, expected_revision=3, label="=X", reason="Invalid")
    draft = protocols.rename_draft(
        **setup, expected_revision=3, label="1.1", reason="Correct sponsor label"
    )
    assert draft.plans.get() == plan and draft.number == 1
    event = AuditEvent.objects.get(action="protocol.version_edited")
    assert event.before["label"] == "1.0" and event.after["label"] == "1.1"
    with pytest.raises(ValidationError, match="Reload"):
        protocols.publish_protocol(**setup, expected_revision=3, reason="Before label correction")
    protocols.publish_protocol(**setup, expected_revision=4, reason="Checked")
    assert study.current_protocol().label == "1.1"
    with pytest.raises(ValidationError, match="unpublished"):
        protocols.rename_draft(**setup, expected_revision=5, label="2.0", reason="Too late")
