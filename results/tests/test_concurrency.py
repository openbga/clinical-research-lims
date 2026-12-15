"""Two sessions submitting the same work item may commit only one observation or decision."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from core.models import AuditEvent
from results.csv_entry import HEADER
from results.models import Result, ResultReview
from results.services import confirm_import, preview_import, review_result, submit_result
from specimens.tests.factories import make_specimen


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
