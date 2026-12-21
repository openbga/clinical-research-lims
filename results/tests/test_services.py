from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from core.models import AuditEvent
from results.models import Result, ResultReview
from results.selectors import released_results, result_worklist
from results.services import review_result, submit_result
from results.tests.factories import release_result, worker
from specimens.models import Discrepancy
from studies.models import StudyMember


def submit(team, **kwargs):
    fields = {
        "actor": team.analyst,
        "specimen_id": team.specimen.pk,
        "value": "1.20",
        "qc": "pass",
        "expected_revision": 0,
    }
    return submit_result(**(fields | kwargs))


def review(team, **kwargs):
    fields = {
        "actor": team.reviewer,
        "specimen_id": team.specimen.pk,
        "decision": "release",
        "expected_revision": 1,
    }
    return review_result(**(fields | kwargs))


def state(team):
    return result_worklist(team.analyst).get().result_state


@pytest.mark.requirement("RES-001")
def test_release_is_a_separate_decision_and_preserves_precision(team):
    assert state(team) == "new"
    entry = submit(team, value="-0.012300", reason="Example source note")
    assert state(team) == "review"
    assert not released_results(team.manager).exists()
    saved = Result.objects.get(pk=entry.pk)
    assert (saved.number, saved.value) == (Decimal("-0.0123"), "-0.012300")
    assert (saved.unit, saved.test_code) == ("AU", "MX1")
    assert saved.released_at is None
    approval = review(team)
    assert state(team) == "released"
    released = released_results(team.manager, team.study).get()
    assert released.released_at == approval.reviewed_at
    assert released.review.reviewer == team.reviewer
    assert released.entered_by == team.analyst
    assert released.pk == entry.pk
    events = AuditEvent.objects.filter(object_type="results.result", object_id=str(entry.pk))
    assert list(events.values_list("action", "actor_id")) == [
        ("result.submitted", team.analyst.pk),
        ("result.released", team.reviewer.pk),
    ]
    for event in events:
        assert event.before == {} and event.reason == ""
        assert set(event.after) <= {"revision", "review", "qc"}


@pytest.mark.requirement("RES-004")
def test_only_latest_release_after_amendment_and_return(team):
    original = release_result(team.specimen, team.analyst, team.reviewer)
    with pytest.raises(ValidationError, match="reason"):
        submit(team, expected_revision=1)
    with pytest.raises(ValidationError, match="must change"):
        submit(team, expected_revision=1, value=original.value, reason="Duplicate")
    submit(team, expected_revision=1, reason="Correct a transcription error")
    assert not released_results(team.manager).exists()
    with pytest.raises(ValidationError, match="reason"):
        review(team, expected_revision=2, decision="return", reason="  ")
    review(team, expected_revision=2, decision="return", reason="Check precision")
    assert state(team) == "returned"
    assert not released_results(team.manager).exists()
    final = submit(team, expected_revision=2, value="1.200", reason="Confirmed precision")
    review(team, expected_revision=3)
    assert released_results(team.manager).get() == final
    assert list(Result.objects.order_by("revision").values_list("reason", flat=True)) == [
        "",
        "Correct a transcription error",
        "Confirmed precision",
    ]
    original.refresh_from_db()
    assert original.value == "3.40" and original.released_at is not None


@pytest.mark.requirement("RES-003")
def test_qc_hold_cannot_be_released(team):
    with pytest.raises(ValidationError, match="reason"):
        submit(team, qc="hold")
    submit(team, qc="hold", reason="QC record unavailable")
    assert state(team) == "hold"
    with pytest.raises(ValidationError, match="no result"):
        review(team)
    assert not released_results(team.manager).exists()
    submit(team, expected_revision=1, reason="QC confirmed")
    assert state(team) == "review"
    review(team, expected_revision=2)
    assert released_results(team.manager).get().revision == 2


def test_stale_entry_and_decision_do_not_change_history(team):
    submit(team)
    with pytest.raises(ValidationError, match="changed"):
        submit(team)
    with pytest.raises(ValidationError, match="independent reviewer"):
        submit(team, expected_revision=1, reason="Attempt to bypass a return")
    review(team, decision="return", reason="Check source")
    submit(team, expected_revision=1, reason="Compared with source")
    with pytest.raises(ValidationError, match="changed"):
        review(team)
    review(team, expected_revision=2)
    with pytest.raises(ValidationError, match="no result"):
        review(team, expected_revision=2)
    assert ResultReview.objects.count() == 2


@pytest.mark.requirement("RES-002")
def test_no_entrant_can_review_even_as_admin_or_after_resubmission(team):
    admin = worker("admin")
    submit(team, actor=admin)
    with pytest.raises(PermissionDenied):
        review(team, actor=admin)
    review(team, decision="return", reason="Check value")
    submit(team, actor=team.supervisor, reason="Compared with source", expected_revision=1)
    for entrant in (admin, team.supervisor):
        with pytest.raises(PermissionDenied):
            review(team, actor=entrant, expected_revision=2)
    review(team, expected_revision=2)


def test_study_and_role_are_both_required_at_read_and_save(team):
    outsider = worker("analyst", "other-study")
    assert not result_worklist(outsider).exists()
    for actor in (outsider, team.reviewer, team.manager):
        with pytest.raises(PermissionDenied):
            submit(team, actor=actor)
    with pytest.raises(PermissionDenied):
        released_results(team.analyst)
    with pytest.raises(PermissionDenied):
        result_worklist(team.manager)
    submit(team)
    with pytest.raises(PermissionDenied):
        review(team, actor=team.manager)
    StudyMember.objects.filter(user=team.reviewer).update(is_active=False)
    assert not result_worklist(team.reviewer).exists()
    with pytest.raises(PermissionDenied):
        review(team)
    review(team, actor=team.supervisor)
    StudyMember.objects.filter(user=team.manager).update(is_active=False)
    assert not released_results(team.manager).exists()


def test_unresolved_discrepancy_blocks_result_and_new_transfer(team):
    release_result(team.specimen, team.analyst, team.reviewer)
    Discrepancy.objects.create(
        specimen=team.specimen, kind="missing", question="Example", opened_by=team.supervisor
    )
    assert not result_worklist(team.analyst).exists()
    assert not released_results(team.manager).exists()
    with pytest.raises(PermissionDenied):
        submit(team, expected_revision=1, reason="Correction")


@pytest.mark.parametrize(
    "value", ["1e9", "NaN", "inf", "5,10", "", 0.25, "1.0000000000001", "1234567890123", "=1"]
)
def test_rejects_inexact_or_unsupported_values_without_saving(team, value):
    with pytest.raises(ValidationError, match="number"):
        submit(team, value=value)
    assert not Result.objects.exists()


@pytest.mark.requirement("RES-005")
def test_commit_requires_audit_event(team, monkeypatch):
    def failed(**kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("results.services.record_event", failed)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            submit(team)
    assert not Result.objects.exists()
    submit(team)
    monkeypatch.setattr("results.services.record_event", failed)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        review(team)
    assert not ResultReview.objects.exists()


def test_database_refuses_to_rewrite_entry_or_decision(team):
    original = release_result(team.specimen, team.analyst, team.reviewer)
    for rows in (Result.objects.all(), ResultReview.objects.all()):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            rows.update(reason="Replace history")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        ResultReview.objects.all().delete()
    assert released_results(team.manager).get() == original
