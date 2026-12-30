"""Draft grouping, audit, publication and the identity of every earlier visit."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from core.models import AuditEvent
from studies import protocols, scheduling, services
from studies.locking import StudyLocked
from studies.models import StudyActivity, Visit
from studies.tests.closeout_helpers import lock
from studies.tests.factories import make_visit


@pytest.fixture
def draft(study, manager):
    protocol = study.protocols.get()
    plan = protocol.plans.create(name="Visit A", day=1)
    for code, matrix in [("MX1", "Matrix A"), ("MX2", "Matrix A"), ("MX3", "Matrix B")]:
        plan.requirements.create(
            test_code=code, storage_condition="ambient", specimen_type=matrix, unit="AU"
        )
    return dict(actor=manager, study_id=study.pk, protocol_id=protocol.pk), plan


def test_explicit_grouping_keeps_the_tests_distinct_and_records_each_change(draft):
    scope, plan = draft
    first, second, _ = plan.requirements.all()
    edit = dict(**scope, plan_id=plan.pk)
    separate = protocols.save_requirement(
        **edit,
        expected_revision=1,
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        test_code="MX4",
        unit="AU",
    )
    assert separate.container_id is None
    item = protocols.save_requirement(
        **edit,
        expected_revision=2,
        container_id=first.pk,
        test_code="Mx5",
        result_format="coded",
        allowed_codes=["007", "A-2"],
        reason="  Share a container  ",
    )
    assert item.container == first and item.specimen_type == first.specimen_type
    event = AuditEvent.objects.get(action="protocol.test_added")
    assert event.actor == scope["actor"] and event.reason == "Share a container"
    assert event.after["id"] == item.pk and event.after["container"] == first.pk
    assert event.after["draft_revision"] == 3 and event.after["allowed_codes"] == ["007", "A-2"]
    target = dict(**edit, requirement_id=item.pk)
    moved = protocols.move_test(
        **target, expected_revision=3, container_id=second.pk, reason="Correct the container"
    )
    assert moved.container == second and moved.allowed_codes == ["007", "A-2"]
    event = AuditEvent.objects.get(action="protocol.test_moved")
    assert (event.before["container"], event.after["container"]) == (first.pk, second.pk)
    assert (event.before["container_code"], event.after["container_code"]) == ("MX1", "MX2")
    assert event.reason == "Correct the container" and event.after["draft_revision"] == 4
    with pytest.raises(ValidationError, match="Reload"):
        protocols.publish_protocol(**scope, expected_revision=3, reason="Earlier review")
    with pytest.raises(ValidationError, match="Reload"):
        protocols.move_test(**target, expected_revision=3, container_id=None, reason="Old form")
    moved = protocols.move_test(
        **target, expected_revision=4, container_id=None, reason="Expect a separate container"
    )
    assert moved.container_id is None and moved.test_code == "Mx5"
    separated = AuditEvent.objects.filter(action="protocol.test_moved").last()
    assert separated.before["container_code"] == "MX2"
    assert separated.after["container_code"] == "Mx5" and separated.after["container"] is None
    assert plan.requirements.filter(container=None).count() == 5
    assert StudyActivity.objects.get(study_id=scope["study_id"]).revision == 4
    assert plan.protocol.study.protocols.get().revision == 5


def test_only_first_test_sets_shared_type_and_dependents_must_move_or_be_removed(
    draft, monkeypatch
):
    scope, plan = draft
    first, other, _ = plan.requirements.all()
    first.additional_tests.create(
        plan=plan, test_code="MX4", storage_condition="ambient", specimen_type="Matrix A", unit="Q"
    )
    first.additional_tests.create(
        plan=plan, test_code="MX5", storage_condition="ambient", specimen_type="Matrix A", unit="R"
    )
    child, last = first.additional_tests.all()
    edit = dict(**scope, plan_id=plan.pk, expected_revision=1, reason="Correct the schedule")
    change = dict(**edit, requirement_id=first.pk)
    with pytest.raises(ValidationError, match="Move or remove"):
        protocols.remove_requirement(**change)
    with pytest.raises(ValidationError, match="Move or remove"):
        protocols.move_test(**change, container_id=other.pk)
    with pytest.raises(ValidationError, match="first test"):
        protocols.save_requirement(
            **edit, requirement_id=child.pk, specimen_type="Matrix B", test_code="MX4", unit="Q"
        )
    update = dict(**change, specimen_type="Matrix C", test_code="MX1", unit="AU")

    def failed_audit(**kwargs):
        raise RuntimeError("No audit")

    with monkeypatch.context() as patch:
        patch.setattr(protocols, "record_event", failed_audit)
        with pytest.raises(RuntimeError, match="No audit"):
            protocols.save_requirement(**update)
    assert not plan.requirements.filter(specimen_type="Matrix C").exists()
    assert not StudyActivity.objects.filter(study_id=scope["study_id"]).exists()

    protocols.save_requirement(**update)
    connection.check_constraints()
    assert list(plan.requirements.values_list("specimen_type", "unit")) == [
        ("Matrix C", "AU"),
        ("Matrix A", "AU"),
        ("Matrix B", "AU"),
        ("Matrix C", "Q"),
        ("Matrix C", "R"),
    ]
    event = AuditEvent.objects.get(action="protocol.requirement_edited")
    assert (
        event.before["specimen_type"] == "Matrix A" and event.after["specimen_type"] == "Matrix C"
    )
    assert event.after["additional_test_ids"] == [child.pk, last.pk]
    assert event.after["draft_revision"] == 2
    assert StudyActivity.objects.get(study_id=scope["study_id"]).revision == 1
    for revision, item in enumerate([child, last, first], 2):
        protocols.remove_requirement(
            **scope,
            plan_id=plan.pk,
            requirement_id=item.pk,
            expected_revision=revision,
            reason="Retire test",
        )
    events = AuditEvent.objects.filter(action="protocol.requirement_removed")
    assert [event.before["container"] for event in events] == [first.pk, first.pk, None]


def test_no_self_nested_cross_plan_same_or_wrong_type_destination_or_ordinary_move(draft, manager):
    scope, plan = draft
    first, other, different = plan.requirements.all()
    member = first.additional_tests.create(
        plan=plan,
        test_code="MX4",
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        unit="Q",
    )
    later = plan.protocol.plans.create(name="Visit B", day=2)
    foreign = later.requirements.create(
        test_code="MX1", storage_condition="ambient", specimen_type="Matrix A", unit="AU"
    )
    elsewhere = make_visit(manager).requirements().first()
    edit = dict(**scope, plan_id=plan.pk, expected_revision=1, reason="Correct the container")
    for destination in (first, member, different, foreign, elsewhere):
        with pytest.raises(ValidationError, match="container"):
            protocols.move_test(**edit, requirement_id=member.pk, container_id=destination.pk)
    with pytest.raises(ValidationError, match="already has"):
        protocols.move_test(**edit, requirement_id=other.pk, container_id=None)
    with pytest.raises(ValidationError, match="Move test"):
        protocols.save_requirement(
            **edit, requirement_id=other.pk, container_id=first.pk, test_code="MX2", unit="Q"
        )
    add = dict(**edit, container_id=first.pk, test_code="MX5", unit="AU")
    for invalid in [
        {"container_id": member.pk},
        {"container_id": foreign.pk},
        {"container_id": elsewhere.pk},
        {"specimen_type": "Matrix B"},
        {"test_code": "mx4"},
        {"test_code": "mx2"},
        {"test_code": 7},
        {"unit": " "},
        {"result_format": "coded", "allowed_codes": ["X", "x"]},
    ]:
        with pytest.raises(ValidationError):
            protocols.save_requirement(**{**add, **invalid})
    for bad in ("", "\u00a0", "x" * 501, "invalid\0", None):
        with pytest.raises(ValidationError, match="reason"):
            protocols.save_requirement(**{**add, "reason": bad})
        with pytest.raises(ValidationError, match="reason"):
            protocols.move_test(
                **{**edit, "reason": bad}, requirement_id=member.pk, container_id=None
            )
    member.refresh_from_db()
    assert member.container == first and plan.requirements.count() == 4
    assert plan.protocol.study.protocols.get().revision == 1
    assert not AuditEvent.objects.filter(
        action__in=["protocol.test_moved", "protocol.test_added"]
    ).exists()


def test_publication_checks_every_group_and_every_members_format_before_commit(draft):
    scope, plan = draft
    first, second, other = plan.requirements.all()
    child = first.additional_tests.create(
        plan=plan,
        test_code="MX4",
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        unit="Q",
    )
    later = plan.protocol.plans.create(name="Visit B", day=2)
    foreign = later.requirements.create(
        test_code="MX1", storage_condition="ambient", specimen_type="Matrix A", unit="AU"
    )
    publish = dict(**scope, expected_revision=1, reason="Schedule checked")
    # Deliberately validate before the deferred database check in each savepoint.
    for target, changes, field in [
        (first, {"container": second}, "container"),
        (first, {"container": child}, "container"),
        (child, {"container": child}, "container"),
        (child, {"container": other}, "container"),
        (child, {"container": foreign}, "container"),
        (child, {"container_id": foreign.pk + 1}, "container"),
        (
            child,
            {"result_format": "coded", "unit": "", "allowed_codes": ["A", "a"]},
            "allowed_codes",
        ),
        (child, {"unit": "=invalid"}, "unit"),
    ]:
        with transaction.atomic():
            plan.requirements.filter(pk=target.pk).update(**changes)
            with pytest.raises(ValidationError) as failed:
                protocols.publish_protocol(**publish)
            assert field in failed.value.message_dict
            transaction.set_rollback(True)
    assert plan.protocol.study.current_protocol() is None
    assert not AuditEvent.objects.filter(action="protocol.published").exists()
    protocols.publish_protocol(**publish)
    with pytest.raises(ValidationError, match="unpublished"):
        protocols.move_test(
            **scope,
            plan_id=plan.pk,
            requirement_id=child.pk,
            container_id=second.pk,
            expected_revision=2,
            reason="Too late",
        )


@pytest.mark.requirement("STU-003", "STU-019")
def test_amendment_remaps_every_plan_and_keeps_earlier_visits_and_exact_codes(draft, site):
    scope, plan = draft
    first, second, third = plan.requirements.all()
    # The additional test predates its first test. A one-pass copy cannot resolve it.
    protocols.move_test(
        **scope,
        plan_id=plan.pk,
        requirement_id=first.pk,
        container_id=second.pk,
        expected_revision=1,
        reason="Expect one container",
    )
    protocols.save_requirement(
        **scope,
        plan_id=plan.pk,
        container_id=third.pk,
        expected_revision=2,
        test_code="Mx4",
        result_format="coded",
        allowed_codes=["007", "A-2"],
        reason="Add code",
    )
    later = plan.protocol.plans.create(name="Visit B", day=2)
    root = later.requirements.create(
        test_code="MX2", storage_condition="ambient", specimen_type="Matrix A", unit="AU"
    )
    root.additional_tests.create(
        plan=later,
        test_code="MX1",
        storage_condition="ambient",
        specimen_type="Matrix A",
        result_format="qualitative",
    )
    published = protocols.publish_protocol(**scope, expected_revision=3, reason="Schedule checked")
    old = make_visit(study=published.study, site=site)
    who = dict(actor=scope["actor"], study_id=scope["study_id"])
    scheduling.change_visit_status(
        **who,
        visit_id=old.pk,
        expected_revision=1,
        status=Visit.Status.CANCELLED,
        reason="Cancelled",
    )
    amendment = protocols.amend_protocol(
        **who, source_id=published.pk, label="2", reason="Revisit grouping"
    )
    new_plan, new_later = amendment.plans.all()
    assert new_plan.pk != old.plan_id and new_later.pk != later.pk
    for original, copied in [(plan, new_plan), (later, new_later)]:
        for item in original.requirements.all():
            copy = copied.requirements.get(test_code=item.test_code)
            assert copy.pk != item.pk
            assert (copy.result_format, copy.unit, copy.allowed_codes) == (
                item.result_format,
                item.unit,
                item.allowed_codes,
            )
            if item.container_id is None:
                assert copy.container_id is None
            else:
                assert copy.container.plan == copied and copy.container_id != item.container_id
                assert copy.container.test_code == item.container.test_code
    moved = new_plan.requirements.get(test_code="MX1")
    protocols.move_test(
        **who,
        protocol_id=amendment.pk,
        plan_id=new_plan.pk,
        requirement_id=moved.pk,
        container_id=None,
        expected_revision=1,
        reason="Separate the test",
    )
    protocols.publish_protocol(
        **who, protocol_id=amendment.pk, expected_revision=2, reason="Reviewed"
    )
    new = make_visit(study=published.study, site=site)
    old.refresh_from_db()
    assert old.plan == plan and old.status == Visit.Status.CANCELLED
    assert old.requirements().count() == 2 and old.plan.requirements.count() == 4
    assert new.plan == new_plan and new.requirements().count() == 3
    assert old.plan.requirements.get(test_code="MX1").container_id == second.pk


def test_both_group_actions_require_current_manager_scope_and_open_study(
    draft, staff, study, manager
):
    scope, plan = draft
    first, second, _ = plan.requirements.all()
    reader = staff("reader", "analyst")
    peer = staff("peer", "supervisor")
    services.add_member(actor=manager, study_id=study.pk, user_id=reader.pk)
    services.add_member(actor=manager, study_id=study.pk, user_id=peer.pk)
    services.change_member(
        actor=manager,
        study_id=study.pk,
        user_id=peer.pk,
        expected_revision=1,
        reason="End assignment",
    )
    for actor in [reader, peer, manager]:
        error = PermissionDenied
        if actor == manager:
            lock(manager, study)
            error = StudyLocked
        edit = dict(
            **{**scope, "actor": actor}, plan_id=plan.pk, expected_revision=1, reason="Group"
        )
        with pytest.raises(error):
            protocols.move_test(**edit, requirement_id=second.pk, container_id=first.pk)
        with pytest.raises(error):
            protocols.save_requirement(**edit, container_id=first.pk, test_code="MX4", unit="Q")
    assert study.protocols.get().revision == 1 and plan.requirements.count() == 3


@pytest.mark.django_db(transaction=True)
def test_a_move_and_publication_of_the_same_revision_cannot_both_commit(draft, staff, manager):
    scope, plan = draft
    first, second, _ = plan.requirements.all()
    supervisor = staff("second", "supervisor")
    services.add_member(actor=manager, study_id=scope["study_id"], user_id=supervisor.pk)
    ready = Barrier(2, timeout=15)

    def compete(actor):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait()
                if actor == manager:
                    protocols.publish_protocol(**scope, expected_revision=1, reason="Checked")
                else:
                    protocols.move_test(
                        **{**scope, "actor": actor},
                        plan_id=plan.pk,
                        expected_revision=1,
                        requirement_id=first.pk,
                        container_id=second.pk,
                        reason="Combine tests",
                    )
        except ValidationError as error:
            return error.messages[0]
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, [manager, supervisor], timeout=30))
    assert outcomes.count("saved") == 1
    assert "changed" in str(outcomes) or "unpublished" in str(outcomes)
    first.refresh_from_db()
    plan.protocol.refresh_from_db()
    assert plan.protocol.revision == 2
    assert (first.container == second) == (plan.protocol.published_at is None)
    assert (
        AuditEvent.objects.filter(action__in=["protocol.test_moved", "protocol.published"]).count()
        == 1
    )
