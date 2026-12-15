"""Two sessions submitting the same work item may commit only one observation or decision."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from core.models import AuditEvent
from results import instruments
from results.csv_entry import HEADER
from results.models import InstrumentAttempt, Result, ResultReview
from results.services import confirm_import, preview_import, review_result, submit_result
from results.tests.factories import instrument_file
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
        assert Result.objects.get().entered_by == team.supervisor
    else:
        assert "changed" in refused
        assert Result.objects.filter(entered_by=team.analyst).count() == 2
    assert AuditEvent.objects.filter(action="result.submitted").count() == Result.objects.count()


@pytest.mark.django_db(transaction=True)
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
