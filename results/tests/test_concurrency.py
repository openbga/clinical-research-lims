"""Two sessions submitting the same work item may commit only one observation or decision."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from core.models import AuditEvent
from results import instruments, services
from results.csv_entry import HEADER
from results.models import InstrumentAttempt, RequestDisposition, Result, ResultReview
from results.services import confirm_import, preview_import, review_result, submit_result
from results.tests.factories import instrument_file, make_grouped_team
from specimens.tests.factories import make_specimen
from studies.models import StudyActivity


def _race(first, second):
    ready = Barrier(2)

    def attempt(save):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                ready.wait(timeout=10)
                save()
        except ValidationError as exc:
            return str(exc)
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        return sorted(pool.map(attempt, (first, second), timeout=30))


@pytest.mark.django_db(transaction=True)
def test_simultaneous_entries_and_reviews_are_serialized(team):
    def entry(value):
        return submit_result(
            actor=team.analyst,
            specimen_id=team.specimen.pk,
            value=value,
            qc="pass",
            expected_revision=0,
        )

    refused, saved = _race(lambda: entry("1.23"), lambda: entry("1.32"))
    assert "changed" in refused and saved == "saved"
    assert Result.objects.count() == 1

    def review(actor, decision):
        return review_result(
            actor=actor,
            specimen_id=team.specimen.pk,
            expected_revision=1,
            decision=decision,
            reason="Independent check",
        )

    refused, saved = _race(
        lambda: review(team.reviewer, "release"), lambda: review(team.supervisor, "return")
    )
    assert "no result awaiting review" in refused and saved == "saved"
    assert ResultReview.objects.count() == 1
    assert AuditEvent.objects.filter(object_type="results.result").count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-028")
def test_import_and_manual_entry_cannot_both_record_the_same_specimen(team):
    second = make_specimen(
        team.visit, barcode="EX-456", requirement=team.visit.requirements().last()
    )
    _, token = preview_import(
        actor=team.analyst,
        study_id=team.study.pk,
        content=HEADER + b"EX-123,MX1,AU,1.50,pass,\nEX-456,MX2,AU,2.50,pass,\n",
    )

    def manual_entry():
        submit_result(
            actor=team.supervisor,
            specimen_id=second.pk,
            value="3.50",
            qc="pass",
            expected_revision=0,
        )

    refused, saved = _race(manual_entry, lambda: confirm_import(actor=team.analyst, token=token))
    assert saved == "saved"
    if "Line 3" in refused:
        manual = Result.objects.get()
        assert (manual.entered_by, manual.specimen, manual.value) == (
            team.supervisor,
            second,
            "3.50",
        )
    else:
        assert "changed" in refused
        first, last = Result.objects.order_by("pk")
        assert first.entered_by == last.entered_by == team.analyst
        assert (first.specimen, first.value) == (team.specimen, "1.50")
        assert (last.specimen, last.value) == (second, "2.50")
    assert AuditEvent.objects.filter(action="result.submitted").count() == Result.objects.count()
    assert StudyActivity.objects.get(study=team.study).revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-029")
def test_overlapping_csv_imports_save_only_the_winning_file():
    team = make_grouped_team()
    # Each file starts with a different test. Only the last row competes for the same request.
    _, analyst_token = preview_import(
        actor=team.analyst,
        study_id=team.study.pk,
        content=HEADER + b"EX-123,MX2,,007,pass,\nEX-123,MX1,AU,1.50,pass,\n",
    )
    _, supervisor_token = preview_import(
        actor=team.supervisor,
        study_id=team.study.pk,
        content=HEADER + b"EX-123,MX3,,Band A,pass,\nEX-123,MX1,AU,2.50,pass,\n",
    )

    refused, saved = _race(
        lambda: confirm_import(actor=team.analyst, token=analyst_token),
        lambda: confirm_import(actor=team.supervisor, token=supervisor_token),
    )
    assert "Line 3" in refused and saved == "saved"
    first, shared = Result.objects.order_by("pk")
    expected = {
        team.analyst.pk: ("MX2", "007", "1.50"),
        team.supervisor.pk: ("MX3", "Band A", "2.50"),
    }
    assert first.entered_by_id == shared.entered_by_id and shared.test_code == "MX1"
    assert (first.test_code, first.value, shared.value) == expected[shared.entered_by_id]
    events = AuditEvent.objects.filter(action="result.submitted")
    assert len(events) == 2
    assert all(event.actor_id == shared.entered_by_id for event in events)
    assert {(event.object_id, event.after["line"]) for event in events} == {
        (str(first.pk), 2),
        (str(shared.pk), 3),
    }
    assert len({event.after["csv_batch"] for event in events}) == 1
    assert StudyActivity.objects.get(study=team.study).revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("EXC-017")
def test_same_instrument_confirmation_and_rejection_replay_the_first_receipt(team):
    content = instrument_file("EX-123,MX1,AU,2.070,pass,")
    invalid = content.replace(b"2.070", b"2e3")

    def reject():
        return instruments.check_file(actor=team.analyst, study_id=team.study.pk, content=invalid)

    assert _race(reject, reject) == ["saved", "saved"]
    assert InstrumentAttempt.objects.get().status == "rejected"
    corrected = content.replace(b",17,1,", b",17,2,")
    preview = instruments.check_file(actor=team.analyst, study_id=team.study.pk, content=corrected)

    def confirm():
        return instruments.confirm_file(actor=team.analyst, token=preview.token)

    assert _race(confirm, confirm) == ["saved", "saved"]
    assert InstrumentAttempt.objects.count() == 2 and Result.objects.get().value == "2.070"
    assert AuditEvent.objects.filter(action="instrument.recorded").count() == 2
    assert AuditEvent.objects.filter(action="result.submitted").count() == 1
    assert StudyActivity.objects.get().revision == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("EXC-018")
def test_manual_entry_and_instrument_confirmation_cannot_partially_accept(team):
    second = make_specimen(
        team.visit, barcode="EX-456", requirement=team.visit.requirements().last()
    )
    content = instrument_file("EX-123,MX1,AU,2.070,pass,", "EX-456,MX2,AU,3.050,pass,")
    preview = instruments.check_file(actor=team.analyst, study_id=team.study.pk, content=content)

    def manual():
        submit_result(
            actor=team.supervisor,
            specimen_id=second.pk,
            expected_revision=0,
            value="1.50",
            qc="pass",
        )

    refused, saved = _race(
        manual, lambda: instruments.confirm_file(actor=team.analyst, token=preview.token)
    )
    assert saved == "saved" and "changed" in refused
    if InstrumentAttempt.objects.exists():
        assert InstrumentAttempt.objects.get().lines.count() == 2
        assert Result.objects.filter(entered_by=team.analyst).count() == 2
    else:
        assert Result.objects.get().entered_by == team.supervisor
    assert AuditEvent.objects.filter(action="result.submitted").count() == Result.objects.count()
    assert StudyActivity.objects.get().revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("EXC-015")
def test_changed_instrument_files_competing_for_one_attempt_cannot_both_win(team):
    def preview(actor, value):
        data = instrument_file(f"EX-123,MX1,AU,{value},pass,")
        checked = instruments.check_file(actor=actor, study_id=team.study.pk, content=data)
        return lambda: instruments.confirm_file(actor=actor, token=checked.token)

    refused, saved = _race(preview(team.analyst, "3.10"), preview(team.supervisor, "3.100"))
    assert saved == "saved" and "different file" in refused
    attempt = InstrumentAttempt.objects.get()
    result = Result.objects.get()
    assert attempt.actor == result.entered_by and attempt.lines.get().result == result
    assert result.value == ("3.10" if result.entered_by == team.analyst else "3.100")
    assert StudyActivity.objects.get().revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-038")
@pytest.mark.parametrize("method", ["entry", "csv", "instrument"])
def test_a_close_and_first_entry_cannot_both_commit(method):
    group = make_grouped_team()
    scope = dict(actor=group.analyst, study_id=group.study.pk)
    rows = ["EX-123,MX1,AU,2.00,pass,", "EX-123,MX2,,007,pass,"]
    if method == "csv":
        _, token = preview_import(**scope, content=HEADER + "\n".join(rows).encode())
    if method == "instrument":
        token = instruments.check_file(**scope, content=instrument_file(*rows)).token

    def enter():
        if method == "csv":
            return confirm_import(actor=group.analyst, token=token)
        if method == "instrument":
            return instruments.confirm_file(actor=group.analyst, token=token)
        return submit_result(
            actor=group.analyst,
            request_id=group.coded.pk,
            expected_revision=0,
            expected_sequence=0,
            qc="pass",
            value="007",
        )

    def close():
        return services.decide_request(
            actor=group.reviewer,
            request_id=group.coded.pk,
            expected_revision=0,
            expected_sequence=0,
            action="close",
            reason="Source unavailable",
        )

    refused, saved = _race(close, enter)
    assert saved == "saved" and ("changed" in refused or "Line 3" in refused)
    if RequestDisposition.objects.exists():
        assert RequestDisposition.objects.get().request == group.coded
        assert not Result.objects.exists() and not InstrumentAttempt.objects.exists()
    else:
        assert group.coded.results().get().value == "007"
        assert Result.objects.count() == (1 if method == "entry" else 2)
        assert InstrumentAttempt.objects.exists() == (method == "instrument")
    assert StudyActivity.objects.get().revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-039")
@pytest.mark.parametrize("action", ["close", "reopen"])
def test_competing_request_decisions_save_only_the_winning_reason_and_audit(action):
    group = make_grouped_team()
    target = group.coded
    scope = dict(request_id=target.pk, expected_revision=0)
    history = []
    if action == "reopen":
        history.append(
            services.decide_request(
                actor=group.reviewer,
                action="close",
                reason="Source missing",
                expected_sequence=0,
                **scope,
            )
        )

    def decide(actor, reason):
        services.decide_request(
            actor=actor, action=action, reason=reason, expected_sequence=len(history), **scope
        )

    refused, saved = _race(
        lambda: decide(group.reviewer, "Source checked"),
        lambda: decide(group.supervisor, "Record checked"),
    )
    assert "changed" in refused and saved == "saved"
    decision = target.dispositions.get(action=action)
    assert list(target.dispositions.all()) == [*history, decision]
    assert decision.sequence == len(history) + 1
    assert (decision.actor, decision.reason) in (
        (group.reviewer, "Source checked"),
        (group.supervisor, "Record checked"),
    )
    audit_action = "result.request_closed" if action == "close" else "result.request_reopened"
    event = AuditEvent.objects.get(action=audit_action)
    assert (event.actor, event.object_type, event.object_id) == (
        decision.actor,
        "results.testrequest",
        str(target.pk),
    )
    assert event.after == {"disposition": decision.pk}
    assert AuditEvent.objects.count() == StudyActivity.objects.get().revision == len(history) + 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-032")
@pytest.mark.parametrize("decision", ["return", "release"])
def test_a_close_cannot_bypass_a_concurrent_independent_review(decision):
    group = make_grouped_team()
    target = dict(request_id=group.text.pk)
    result = submit_result(
        actor=group.analyst,
        expected_revision=0,
        qc="pass",
        value="Band",
        **target,
    )
    token = services.confirmation_token(actor=group.supervisor, intent="close", **target)

    def review():
        review_result(
            actor=group.reviewer,
            expected_revision=1,
            decision=decision,
            reason="Source check",
            **target,
        )

    def close():
        services.decide_request(
            actor=group.supervisor,
            expected_revision=1,
            expected_sequence=0,
            action="close",
            reason="No reading",
            token=token,
            **target,
        )

    refused, saved = _race(close, review)
    assert saved == "saved" and ("independent reviewer" in refused or "changed" in refused)
    assert ResultReview.objects.get(result=result).decision == decision
    assert not RequestDisposition.objects.exists()
    assert StudyActivity.objects.get().revision == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-013")
def test_repeat_and_review_cannot_both_act_on_the_same_snapshot(team):
    target = team.specimen.test_requests.get()
    submit_result(
        actor=team.analyst, request_id=target.pk, expected_revision=0, value="1.00", qc="pass"
    )

    def proof(actor, intent):
        scope = dict(actor=actor, request_id=target.pk)
        return dict(
            **scope, expected_revision=1, token=services.confirmation_token(**scope, intent=intent)
        )

    repeat = proof(team.analyst, "repeat")
    review = proof(team.reviewer, "review")
    refused, saved = _race(
        lambda: services.request_repeat(**repeat, category="qc"),
        lambda: review_result(**review, decision="release"),
    )
    assert "changed" in refused and saved == "saved"
    assert ResultReview.objects.count() + services.RepeatRequest.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("RES-014")
def test_competing_entries_for_one_repeat_save_one_observation(team):
    target = team.specimen.test_requests.get()
    first = submit_result(
        actor=team.analyst, request_id=target.pk, expected_revision=0, value="1.00", qc="pass"
    )
    repeat = services.request_repeat(
        actor=team.analyst, request_id=target.pk, expected_revision=first.revision, category="qc"
    )
    before = StudyActivity.objects.get().revision

    def enter(actor, value):
        submit_result(
            actor=actor,
            request_id=target.pk,
            expected_revision=first.revision,
            repeat_id=repeat.pk,
            value=value,
            qc="pass",
            reason="Repeat measurement",
        )

    refused, saved = _race(
        lambda: enter(team.analyst, "1.20"), lambda: enter(team.supervisor, "1.30")
    )
    assert "changed" in refused and saved == "saved"
    second = target.results().exclude(pk=first.pk).get()
    assert (second.revision, second.observation, second.repeat_count) == (2, 2, 1)
    assert (second.entered_by, second.value) in ((team.analyst, "1.20"), (team.supervisor, "1.30"))
    events = AuditEvent.objects.filter(action="result.submitted")
    assert events.count() == 2
    assert events.get(object_id=first.pk).actor == team.analyst
    assert events.get(object_id=second.pk).actor == second.entered_by
    assert StudyActivity.objects.get().revision == before + 1
