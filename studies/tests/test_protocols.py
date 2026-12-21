"""Draft integrity, concurrent edits and retention of the plan a visit actually used."""

from datetime import date

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction

from core.models import AuditEvent
from studies import protocols
from studies.models import Protocol, Requirement, Study, Visit, VisitPlan
from studies.tests.factories import make_visit


@pytest.fixture
def setup(study, manager):
    return {"actor": manager, "study_id": study.pk, "protocol_id": study.protocols.get().pk}


@pytest.mark.requirement("STU-001")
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
    assert event.reason == "Schedule reviewed"
    assert event.before["published_at"] is None
    assert event.after["published_at"]
    with pytest.raises(ValidationError, match="unpublished"):
        protocols.remove_requirement(
            **setup,
            expected_revision=4,
            plan_id=plan.pk,
            requirement_id=item.pk,
            reason="Wrong version",
        )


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
