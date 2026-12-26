"""The physical container is shared. Entries, reviewer eligibility and decisions are per test."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count

from core.models import AuditEvent
from results import services
from results.models import RequestDisposition, Result, ResultReview
from results.selectors import (
    State,
    current_release_ids,
    released_results,
    result_worklist,
    with_result_state,
)
from results.tests.factories import make_grouped_team, release_result, worker
from specimens.models import Discrepancy
from specimens.selectors import eligible_specimens
from studies.locking import StudyLocked
from studies.models import StudyActivity, StudyCloseout, StudyMember


@pytest.fixture
def group(db):
    return make_grouped_team()


def decide(actor, target, action="close", revision=0, sequence=0, reason="No reading", **kwargs):
    return services.decide_request(
        actor=actor,
        request_id=target.pk,
        expected_revision=revision,
        expected_sequence=sequence,
        action=action,
        reason=reason,
        **kwargs,
    )


def states(group):
    return {
        row.requirement.test_code: (row.result_state, row.disposition_sequence)
        for row in result_worklist(group.reviewer)
    }


def proof(actor, target, intent):
    return services.confirmation_token(actor=actor, request_id=target.pk, intent=intent)


@pytest.mark.requirement("RES-006")
def test_entrant_review_and_current_releases_are_independent_across_tests(
    group, django_assert_max_num_queries
):
    with django_assert_max_num_queries(3):
        rows = list(result_worklist(group.analyst).order_by("requirement__test_code"))
        assert rows == [group.numeric, group.coded, group.text]
        assert all(row.specimen == group.specimen and not row.is_masked for row in rows)
        assert all(row.specimen.visit.participant.study == group.study for row in rows)
        assert all(row.specimen.visit.plan == group.visit.plan for row in rows)
        assert [row.requirement.test_code for row in rows] == ["MX1", "MX2", "MX3"]

    numeric = release_result(group.numeric, group.supervisor, group.reviewer, value="-1.200")
    coded = release_result(group.coded, group.analyst, group.supervisor, value="007")
    closed = decide(group.supervisor, group.text)
    assert closed.result is None
    assert states(group) == {"MX1": ("released", 0), "MX2": ("released", 0), "MX3": ("closed", 1)}
    counts = (
        with_result_state(group.specimen.test_requests.all())
        .values("result_state")
        .annotate(total=Count("pk"))
        .values_list("result_state", "total")
    )
    assert dict(counts) == {State.RELEASED: 2, State.CLOSED: 1}
    assert set(released_results(group.manager)) == {numeric, coded}
    assert set(current_release_ids(eligible_specimens()).values_list("pk", flat=True)) == {
        numeric.pk,
        coded.pk,
    }
    assert (numeric.value, numeric.revision, coded.value, coded.revision) == ("-1.200", 1, "007", 1)

    amendment = services.submit_result(
        actor=group.analyst,
        request_id=group.numeric.pk,
        expected_revision=1,
        value="-1.20",
        qc="pass",
        reason="Precision checked",
    )
    assert amendment.revision == 2 and amendment.value == "-1.20"
    assert released_results(group.manager).get() == coded
    assert current_release_ids(eligible_specimens()).get() == {"pk": coded.pk}
    review = dict(request_id=group.numeric.pk, expected_revision=2, decision="release")
    with pytest.raises(PermissionDenied):
        services.review_result(actor=group.supervisor, **review)
    services.review_result(actor=group.reviewer, **review)
    assert set(released_results(group.manager)) == {amendment, coded}
    assert list(group.numeric.results().order_by("revision")) == [numeric, amendment]
    assert group.coded.results().get() == coded and not group.text.results().exists()


def test_ambiguous_specimen_alias_never_selects_the_first_or_only_remaining_test(group):
    release_result(group.numeric, group.analyst, group.reviewer)
    decide(group.reviewer, group.text)
    entry = dict(actor=group.analyst, value="007", expected_revision=0, qc="pass")
    for target in (
        {},
        {"specimen_id": group.specimen.pk},
        {"specimen_id": group.specimen.pk, "request_id": group.coded.pk},
    ):
        with pytest.raises(ValidationError, match="one test request"):
            services.submit_result(**target, **entry)
    services.submit_result(request_id=group.coded.pk, **entry)
    with pytest.raises(ValidationError, match="one test request"):
        services.review_result(
            actor=group.reviewer,
            specimen_id=group.specimen.pk,
            expected_revision=1,
            decision="release",
        )
    assert ResultReview.objects.count() == 1 and Result.objects.count() == 2


@pytest.mark.requirement("RES-031", "RES-033")
@pytest.mark.parametrize("underlying", [State.NEW, State.HOLD, State.RETURNED])
def test_dispositions_restore_the_underlying_revision_and_preserve_evidence(group, underlying):
    target = group.coded
    previous = None
    if underlying != State.NEW:
        previous = services.submit_result(
            actor=group.analyst,
            request_id=target.pk,
            value="007",
            expected_revision=0,
            qc="hold" if underlying == State.HOLD else "pass",
            reason="Check source",
        )
    if underlying == State.RETURNED:
        services.review_result(
            actor=group.reviewer,
            request_id=target.pk,
            expected_revision=1,
            decision="return",
            reason="Transcription unclear",
        )
    revision = previous.revision if previous else 0
    with pytest.raises(ValidationError, match="reason"):
        decide(group.reviewer, target, revision=revision, reason=" ")
    close = decide(
        group.reviewer,
        target,
        revision=revision,
        reason="  No reading  ",
        token=proof(group.reviewer, target, "close"),
    )
    assert (close.result, close.reason, close.sequence) == (previous, "No reading", 1)
    assert result_worklist(group.analyst).get(result_state=State.CLOSED) == target
    entry = dict(
        actor=group.analyst,
        request_id=target.pk,
        value="A-2",
        expected_revision=revision,
        qc="pass",
        reason="Rechecked",
    )
    with pytest.raises(ValidationError, match="closed"):
        services.submit_result(**entry, expected_sequence=1)
    with pytest.raises(ValidationError, match="closed"):
        decide(group.reviewer, target, revision=revision, sequence=1)
    with pytest.raises(ValidationError, match="reason"):
        decide(group.reviewer, target, "reopen", revision, 1, "\u00a0")
    reopen = decide(
        group.supervisor,
        target,
        "reopen",
        revision,
        1,
        "Reading found",
        token=proof(group.supervisor, target, "reopen"),
    )
    assert (reopen.result, reopen.reason, reopen.sequence) == (previous, "Reading found", 2)
    assert states(group)["MX2"] == (underlying, 2)
    with pytest.raises(ValidationError, match="open"):
        decide(group.reviewer, target, "reopen", revision, 2)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(**entry)
    with pytest.raises(ValidationError, match="changed"):
        decide(group.supervisor, target, revision=revision, sequence=1)
    assert list(target.dispositions.all()) == [close, reopen]
    for decision, action in ((close, "result.request_closed"), (reopen, "result.request_reopened")):
        event = AuditEvent.objects.get(action=action)
        assert (event.actor, event.object_type, event.object_id) == (
            decision.actor,
            "results.testrequest",
            str(target.pk),
        )
        assert event.after == {"disposition": decision.pk} and not event.before and not event.reason
    # Neither disposition made its author an entrant.
    final = release_result(target, group.analyst, group.supervisor, value="A-2", reason="Rechecked")
    assert (final.value, final.revision) == ("A-2", revision + 1)
    assert states(group)["MX2"] == (State.RELEASED, 2)


@pytest.mark.requirement("RES-032")
def test_decision_needs_a_reason_and_cannot_hide_any_prior_release_or_pending_pass(group):
    for reason in ("", "   ", "\u00a0", "\u2003", "\x00", "x" * 501):
        with pytest.raises(ValidationError, match="reason"):
            decide(group.reviewer, group.numeric, reason=reason)
    with pytest.raises(ValidationError, match="close or reopen"):
        decide(group.reviewer, group.numeric, action="release")
    original = release_result(group.numeric, group.analyst, group.reviewer)
    with pytest.raises(ValidationError, match="previous release"):
        decide(group.supervisor, group.numeric, revision=1)
    services.submit_result(
        actor=group.analyst,
        request_id=group.numeric.pk,
        value="5.00",
        expected_revision=1,
        qc="pass",
        reason="Source checked",
    )
    with pytest.raises(ValidationError, match="independent reviewer"):
        decide(group.reviewer, group.numeric, revision=2)
    services.review_result(
        actor=group.supervisor,
        request_id=group.numeric.pk,
        expected_revision=2,
        decision="return",
        reason="Check again",
    )
    with pytest.raises(ValidationError, match="previous release"):
        decide(group.reviewer, group.numeric, revision=2)
    services.submit_result(
        actor=group.analyst,
        request_id=group.numeric.pk,
        value="5.00",
        expected_revision=2,
        qc="hold",
        reason="Source missing",
    )
    with pytest.raises(ValidationError, match="previous release"):
        decide(group.reviewer, group.numeric, revision=3)
    assert original.released_at is not None and not RequestDisposition.objects.exists()


@pytest.mark.requirement("RES-030")
@pytest.mark.parametrize("action", ["close", "reopen"])
def test_decisions_require_a_review_role_and_study_access_before_first_entry(group, action):
    target = group.text
    history = [decide(group.reviewer, target)] if action == "reopen" else []
    for actor in (group.analyst, group.manager, worker("reviewer", "outside")):
        with pytest.raises(PermissionDenied):
            decide(actor, target, action, sequence=len(history))
        with pytest.raises(PermissionDenied):
            proof(actor, target, action)
    assert list(target.dispositions.all()) == history


@pytest.mark.requirement("RES-030")
@pytest.mark.parametrize("action", ["close", "reopen"])
def test_decisions_recheck_scope_eligibility_and_independence(group, action):
    target = group.text
    admin = worker("admin")
    for revision, entrant in enumerate((admin, group.supervisor)):
        services.submit_result(
            actor=entrant,
            request_id=target.pk,
            expected_revision=revision,
            value="Band",
            qc="hold",
            reason="Pending source",
        )
    history = [decide(group.reviewer, target, revision=2)] if action == "reopen" else []
    args = dict(action=action, revision=2, sequence=len(history))
    for actor in (admin, group.supervisor):
        with pytest.raises(PermissionDenied):
            decide(actor, target, **args)
        with pytest.raises(PermissionDenied):
            proof(actor, target, action)
    token = proof(group.reviewer, target, action)
    member = StudyMember.objects.filter(user=group.reviewer, study=group.study)
    member.update(is_active=False)
    with pytest.raises(PermissionDenied):
        decide(group.reviewer, target, token=token, **args)
    member.update(is_active=True)
    Discrepancy.objects.create(
        specimen=group.specimen, kind="missing", question="Check file", opened_by=group.supervisor
    )
    assert not result_worklist(group.reviewer).exists()
    with pytest.raises(PermissionDenied):
        decide(group.reviewer, target, token=token, **args)
    assert list(RequestDisposition.objects.all()) == history
    assert StudyActivity.objects.get(study=group.study).revision == 2 + len(history)


@pytest.mark.requirement("RES-040")
@pytest.mark.parametrize("action", ["close", "reopen"])
def test_audit_failure_allows_retry_of_the_same_request_decision(group, monkeypatch, action):
    target = group.numeric
    history = [decide(group.reviewer, target)] if action == "reopen" else []
    token = proof(group.supervisor, target, action)
    reason = "Source unavailable" if action == "close" else "Source found"
    record_event = services.record_event

    def save():
        return decide(
            group.supervisor, target, action, sequence=len(history), reason=reason, token=token
        )

    def fail(**kwargs):
        record_event(**kwargs)
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            save()
    assert list(target.dispositions.all()) == history
    assert AuditEvent.objects.count() == len(history)
    if history:
        assert StudyActivity.objects.get(study=group.study).revision == 1
    else:
        assert not StudyActivity.objects.exists()

    decision = save()
    with pytest.raises(ValidationError, match="changed"):
        save()
    assert list(target.dispositions.all()) == [*history, decision]
    assert decision.sequence == len(history) + 1
    assert (decision.action, decision.reason) == (action, reason)
    assert AuditEvent.objects.count() == len(history) + 1
    event = AuditEvent.objects.get(actor=group.supervisor)
    assert decision.actor == event.actor and event.object_id == str(target.pk)
    assert event.after == {"disposition": decision.pk}
    assert StudyActivity.objects.get(study=group.study).revision == len(history) + 1


@pytest.mark.requirement("RES-036")
def test_locked_study_keeps_the_last_request_decision(group):
    target = group.numeric
    closed = decide(group.reviewer, target)
    token = proof(group.reviewer, target, "reopen")
    StudyCloseout.objects.create(
        study=group.study,
        actor=group.supervisor,
        revision=1,
        locked=True,
        checklist={},
        reason="Study complete",
    )
    with pytest.raises(StudyLocked):
        decide(group.reviewer, target, "reopen", sequence=1, token=token)
    with pytest.raises(StudyLocked):
        decide(group.reviewer, group.coded)
    assert RequestDisposition.objects.get() == closed
    assert AuditEvent.objects.get().after == {"disposition": closed.pk}
    assert StudyActivity.objects.get(study=group.study).revision == 1


def test_confirmation_binds_the_actor_role_action_request_and_effective_review(group):
    actor, target = group.supervisor, group.text
    token = proof(actor, target, "close")
    assert "MX3" not in token and group.specimen.barcode not in token
    for stale in (
        token + "x",
        "",
        proof(actor, target, "entry"),
        proof(actor, group.coded, "close"),
        proof(group.reviewer, target, "close"),
    ):
        with pytest.raises(ValidationError, match="changed"):
            decide(actor, target, token=stale)
    role = Group.objects.get(name="supervisor")
    actor.groups.remove(role)
    actor.groups.add(role)
    with pytest.raises(ValidationError, match="changed"):
        decide(actor, target, token=token)
    assert not StudyActivity.objects.exists() and not AuditEvent.objects.exists()
    services.submit_result(
        actor=group.analyst,
        request_id=target.pk,
        value="Example",
        qc="pass",
        expected_revision=0,
        token=proof(group.analyst, target, "entry"),
    )
    # A return changes the action even when revision and disposition sequence stay fixed.
    pending = proof(actor, target, "close")
    services.review_result(
        actor=actor,
        request_id=target.pk,
        expected_revision=1,
        decision="return",
        reason="Check reading",
        token=proof(actor, target, "review"),
    )
    with pytest.raises(ValidationError, match="changed"):
        decide(actor, target, revision=1, token=pending)
    decide(actor, target, revision=1, token=proof(actor, target, "close"))
    assert RequestDisposition.objects.count() == 1


@pytest.mark.requirement("RES-037")
def test_reopening_at_revision_zero_invalidates_old_forms_and_legacy_writes(team):
    target = team.specimen.test_requests.get()
    entry_token = proof(team.analyst, target, "entry")
    close_token = proof(team.reviewer, target, "close")
    decide(team.reviewer, target, token=close_token)
    decide(team.reviewer, target, "reopen", sequence=1)
    args = dict(actor=team.analyst, value="2.50", qc="pass", expected_revision=0)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(specimen_id=team.specimen.pk, **args)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(request_id=target.pk, expected_sequence=2, token=entry_token, **args)
    with pytest.raises(ValidationError, match="changed"):
        decide(team.reviewer, target, sequence=2, token=close_token)
    assert not Result.objects.exists()
    services.submit_result(
        specimen_id=team.specimen.pk,
        expected_sequence=2,
        token=proof(team.analyst, target, "entry"),
        **args,
    )
    review = dict(
        actor=team.reviewer, specimen_id=team.specimen.pk, expected_revision=1, decision="release"
    )
    with pytest.raises(ValidationError, match="changed"):
        services.review_result(**review)
    services.review_result(
        **review, expected_sequence=2, token=proof(team.reviewer, target, "review")
    )
    assert released_results(team.manager).get().value == "2.50"


def test_non_integer_counters_cannot_match_revision_or_sequence_zero(group):
    for revision, sequence in ((False, 0), (0, False), (0, None), (0.0, 0), (0, "0")):
        with pytest.raises(ValidationError, match="changed"):
            decide(group.reviewer, group.text, revision=revision, sequence=sequence)
    assert not RequestDisposition.objects.exists() and not StudyActivity.objects.exists()
