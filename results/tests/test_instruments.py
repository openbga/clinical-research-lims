"""INS1 rejects a whole attempt or records every first result with a durable receipt."""

import time
from hashlib import sha256

import pytest
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils.translation import override

from core.models import AuditEvent
from results import csv_entry, instruments, services
from results.models import InstrumentAttempt, InstrumentLine, Result, ResultReview
from results.selectors import released_results
from results.tests.factories import instrument_file, release_result, worker
from specimens.models import Discrepancy
from specimens.tests.factories import make_specimen
from studies.locking import StudyLocked
from studies.models import StudyActivity, StudyCloseout, StudyMember
from studies.tests.factories import amend_result_formats, make_visit

FIRST = "EX-123,MX1,AU,-00.0000,pass,"
SECOND = "EX-456,MX2,AU,1.234500,hold,  Source check  "
RECEIPT_HEADER = b"source,run,attempt,sha256,line,status,reason_code\r\n"


def check(team, content, *, actor=None):
    return instruments.check_file(
        actor=actor or team.analyst, study_id=team.study.pk, content=content
    )


def confirm(team, preview):
    return instruments.confirm_file(actor=team.analyst, token=preview.token)


def activity(team):
    return StudyActivity.objects.filter(study=team.study).values_list("revision", flat=True).first()


@pytest.mark.requirement("EXC-012")
def test_malformed_files_and_inconsistent_envelopes_consume_no_attempt(team):
    assert instruments.HEADER == (
        b"profile,study,source,run,attempt,barcode,test_code,unit,value,qc,reason\r\n"
    )
    good = instrument_file(FIRST)
    for bad in [
        b"",
        instruments.HEADER,
        csv_entry.HEADER + FIRST.encode(),
        good.replace(b"barcode", b"Barcode"),
        good.replace(b"INS1", b"INS2"),
        good.replace(b"SIM01", b"SIM02"),
        good.replace(b"TRIAL-01", b"trial-01"),
        good + b"\r\n",
        good + b"\xff",
        b"x" * (csv_entry.MAX_BYTES + 1),
        instrument_file(*[FIRST] * 101),
        instrument_file(FIRST[:-1]),
        instrument_file(FIRST + ",extra"),
        instrument_file(FIRST + "\0"),
        instrument_file(FIRST + '"two\nlines"'),
        instrument_file(FIRST + '"unfinished'),
        instrument_file(FIRST + 'stray"quote'),
        instrument_file(FIRST + '"quoted"suffix'),
        *(instrument_file(FIRST, run=n) for n in ("", "0", "+1", "01", "١", "1 ", "1000000000")),
        *(instrument_file(FIRST, attempt=n) for n in ("", "0", "-1", "01", "1.2", "10000")),
        *(
            instrument_file(FIRST, SECOND).replace(before, after, 1)
            for before, after in [
                (b"INS1", b"INS2"),
                (b"SIM01", b"SIM02"),
                (b"17,1", b"17,2"),
                (b"17,1", b"18,1"),
                (b"TRIAL-01", b"OTHER"),
            ]
        ),
    ]:
        with pytest.raises(ValidationError):
            check(team, bad)
    with pytest.raises(ValidationError, match="attempt 1"):
        check(team, instrument_file(FIRST, attempt=2))
    assert isinstance(check(team, good), instruments.Preview)
    assert not InstrumentAttempt.objects.exists() and not Result.objects.exists()
    assert not AuditEvent.objects.exists() and activity(team) is None


@pytest.mark.requirement("EXC-013")
def test_all_line_dispositions_are_stable_and_unknown_targets_are_indistinguishable(team):
    for barcode in ("VALUE", "QC", "REASON", "PROTOCOL", "UNAVAILABLE"):
        specimen = make_specimen(make_visit(study=team.study), barcode=barcode)
    Discrepancy.objects.create(
        specimen=specimen, opened_by=team.supervisor, kind="missing", question="Check receipt"
    )
    make_specimen(make_visit(code="OTHER"), barcode="FOREIGN")
    content = instrument_file(
        FIRST,
        FIRST,
        "FOREIGN,MX1,AU,5.73,pass,Unknown code",
        "MISSING,MX1,AU,5.73,pass,",
        "UNAVAILABLE,MX1,AU,5.73,pass,",
        "PROTOCOL,mx1,AU,1.0,pass,",
        "VALUE,MX1,AU,1.1234567890123,pass,",
        "QC,MX1,AU,5.73,PASS,",
        "REASON,MX1,AU,5.73,hold,  ",
    )
    attempt, created = check(team, content)
    assert created and attempt.status == "rejected" and attempt.line_count == 9
    assert attempt.actor == team.analyst and attempt.recorded_at
    assert not Result.objects.exists()
    codes = [
        "",
        "duplicate",
        "unavailable",
        "unavailable",
        "unavailable",
        "protocol",
        "value",
        "qc",
        "reason",
    ]
    expected = [
        (line, "rejected" if code else "withheld", code, None) for line, code in enumerate(codes, 2)
    ]
    assert list(attempt.lines.values_list("line", "status", "reason_code", "result_id")) == expected
    digest = sha256(content).hexdigest()
    assert attempt.checksum == digest
    receipt = (
        RECEIPT_HEADER
        + "".join(
            f"SIM01,17,1,{digest},{line},{status},{code}\r\n"
            for line, status, code, _result in expected
        ).encode()
    )
    for locale in ("en", "es", "de", "fr"):
        with override(locale):
            assert instruments.receipt_bytes(attempt, attempt.lines.all()) == receipt
    event = AuditEvent.objects.get()
    assert event.action == "instrument.recorded" and event.actor == team.analyst
    assert (event.object_type, event.object_id) == ("results.instrumentattempt", str(attempt.pk))
    assert event.after == {"status": "rejected", "lines": 9}
    assert not event.before and not event.reason
    assert activity(team) == 1


@pytest.mark.requirement("EXC-014", "EXC-015")
def test_rejection_correction_acceptance_and_replay_all_use_the_original_bytes(team):
    second = make_specimen(
        team.visit, barcode="EX-456", requirement=team.visit.requirements().last()
    )
    bad = instrument_file(FIRST, SECOND, FIRST)
    rejected, created = check(team, bad)
    assert created and check(team, bad, actor=team.supervisor) == (rejected, False)
    with pytest.raises(ValidationError, match="different file"):
        check(team, bad.replace(b"\r\n", b"\n"))
    with pytest.raises(ValidationError, match="attempt 2"):
        check(team, instrument_file(FIRST, SECOND, attempt=3))
    corrected = b"\xef\xbb\xbf" + instrument_file(FIRST, SECOND, attempt=2)
    preview = check(team, corrected)
    assert [row.display_value for row in preview.rows] == ["0.0000 AU", "1.234500 AU"]
    assert preview.rows[1].reason == "Source check"
    assert preview.file.checksum == sha256(corrected).hexdigest()
    assert activity(team) == 1 and not Result.objects.exists()
    accepted, created = confirm(team, preview)
    assert created and accepted.status == "accepted"
    assert (accepted.profile, accepted.source, accepted.run, accepted.attempt) == (
        "INS1",
        "SIM01",
        17,
        2,
    )
    assert check(team, bad) == (rejected, False)
    assert check(team, corrected) == confirm(team, preview) == (accepted, False)
    for content in (corrected[3:], corrected.replace(b"1.2345", b"2.3345")):
        with pytest.raises(ValidationError, match="different file"):
            check(team, content)
    with pytest.raises(ValidationError, match="run was accepted"):
        check(team, instrument_file(FIRST, attempt=3))
    assert activity(team) == 2 and InstrumentAttempt.objects.count() == 2
    assert AuditEvent.objects.count() == 4
    passed, held = Result.objects.order_by("pk")
    assert passed.specimen == team.specimen and held.specimen == second
    assert (passed.value, held.value, held.reason, held.qc) == (
        "0.0000",
        "1.234500",
        "Source check",
        "hold",
    )
    for line, result in enumerate((passed, held), 2):
        assert result.revision == 1 and result.entered_by == team.analyst
        assert accepted.lines.get(line=line, status="accepted", reason_code="").result == result
        submission = AuditEvent.objects.get(action="result.submitted", object_id=str(result.pk))
        assert submission.after == {
            "revision": 1,
            "qc": result.qc,
            "instrument_attempt": accepted.pk,
            "line": line,
        }
    assert not ResultReview.objects.exists() and not released_results(team.manager).exists()
    with pytest.raises(ValidationError, match="no result"):
        services.review_result(
            actor=team.reviewer, specimen_id=second.pk, expected_revision=1, decision="release"
        )
    services.review_result(
        actor=team.reviewer, specimen_id=passed.specimen_id, expected_revision=1, decision="release"
    )
    assert released_results(team.manager).get() == passed
    release_result(
        team.specimen, team.supervisor, team.reviewer, value="0.0100", reason="Source checked"
    )
    assert accepted.lines.get(line=2).result == passed
    assert check(team, corrected) == (accepted, False)
    assert (
        instruments.receipt_bytes(accepted, accepted.lines.all())
        == RECEIPT_HEADER
        + (
            f"SIM01,17,2,{accepted.checksum},2,accepted,\r\n"
            f"SIM01,17,2,{accepted.checksum},3,accepted,\r\n"
        ).encode()
    )


@pytest.mark.requirement("EXC-016")
def test_same_instrument_run_and_attempt_replay_separately_per_study(team):
    other = make_visit(team.analyst, code="TRIAL-02").participant.study
    original = instrument_file(FIRST)
    accepted, created = confirm(team, check(team, original))
    assert created and accepted.study == team.study and accepted.status == "accepted"

    # The same barcode belongs only to the first study.
    second = dict(
        actor=team.analyst, study_id=other.pk, content=instrument_file(FIRST, study=other.code)
    )
    rejected, created = instruments.check_file(**second)
    assert created and rejected.study == other and rejected.status == "rejected"
    assert (rejected.source, rejected.run, rejected.attempt) == (
        accepted.source,
        accepted.run,
        accepted.attempt,
    )
    assert rejected.lines.get().reason_code == "unavailable"
    assert check(team, original) == (accepted, False)
    assert instruments.check_file(**second) == (rejected, False)
    assert InstrumentAttempt.objects.count() == 2
    assert Result.objects.get() == accepted.lines.get().result
    assert AuditEvent.objects.filter(action="instrument.recorded").count() == 2


def test_mixed_formats_follow_the_original_protocol_and_need_independent_review(team):
    amend_result_formats(team.supervisor, team.study)
    visit = make_visit(study=team.study, site=team.visit.participant.site)
    first, second = visit.requirements()
    make_specimen(visit, requirement=first, barcode="CODE")
    make_specimen(visit, requirement=second, barcode="TEXT")
    coded = "CODE,MX1,,007,pass,"
    text = 'TEXT,MX2,,"  Arc, ""Zéro""  ",hold," Review, source "'
    for run, row, reason in [
        (2, coded.replace("007", "7"), "value"),
        (3, text.replace("Arc", "=Arc"), "value"),
        (4, coded.replace(",,", ",AU,"), "protocol"),
        (5, text.replace("Review, source", "r" * 501), "reason"),
    ]:
        receipt = check(team, instrument_file(row, run=run))
        assert receipt.attempt.lines.get().reason_code == reason
    preview = check(team, instrument_file(FIRST, coded, text), actor=team.supervisor)
    expected = ["0.0000 AU", "007", 'Arc, "Zéro"']
    assert [row.display_value for row in preview.rows] == expected
    with override("fr"):
        accepted, _ = instruments.confirm_file(actor=team.supervisor, token=preview.token)
    assert [line.result.display_value for line in accepted.lines.all()] == expected
    assert Result.objects.get(qc="hold").reason == "Review, source"
    with pytest.raises(PermissionDenied):
        services.review_result(
            actor=team.supervisor,
            specimen_id=team.specimen.pk,
            expected_revision=1,
            decision="release",
        )


@pytest.mark.requirement("EXC-001")
def test_confirmation_requires_a_current_scope_and_unchanged_target(team):
    good = instrument_file(FIRST)
    preview = check(team, good)
    with pytest.raises(PermissionDenied):
        instruments.confirm_file(actor=team.supervisor, token=preview.token)
    team.specimen.revision += 1
    team.specimen.save(update_fields=["revision"])
    with pytest.raises(ValidationError, match="changed"):
        confirm(team, preview)
    preview = check(team, good)
    assert preview.token
    StudyMember.objects.filter(user=team.analyst).update(is_active=False)
    with pytest.raises(PermissionDenied):
        confirm(team, preview)
    with pytest.raises(PermissionDenied):
        check(team, good)
    StudyMember.objects.filter(user=team.analyst).update(is_active=True)
    Discrepancy.objects.create(
        specimen=team.specimen, opened_by=team.supervisor, kind="missing", question="Check receipt"
    )
    with pytest.raises(ValidationError, match="changed"):
        confirm(team, preview)
    assert not InstrumentAttempt.objects.exists() and activity(team) is None
    rejected, created = check(team, good)
    assert created and rejected.lines.get().reason_code == "unavailable"
    assert confirm(team, preview) == (rejected, False)
    team.analyst.groups.clear()
    with pytest.raises(PermissionDenied):
        check(team, good)
    with pytest.raises(PermissionDenied):
        confirm(team, preview)
    assert activity(team) == 1 and not Result.objects.exists()


def test_signature_is_bound_to_this_profile_data_and_time(team, monkeypatch):
    preview = check(team, instrument_file(FIRST))
    with pytest.raises(ValidationError, match="expired"):
        services.confirm_import(actor=team.analyst, token=preview.token)
    _, legacy = services.preview_import(
        actor=team.analyst, study_id=team.study.pk, content=csv_entry.HEADER + FIRST.encode()
    )
    for token in (legacy, preview.token + "x", "x" * (csv_entry.MAX_TOKEN + 1), None):
        with pytest.raises(ValidationError, match="expired"):
            instruments.confirm_file(actor=team.analyst, token=token)
    # Even a signed row is revalidated against the published test before append.
    payload = signing.loads(preview.token, salt=instruments.SALT)
    payload[3][0][3] = "NaN"
    with pytest.raises(ValidationError, match="changed"):
        instruments.confirm_file(
            actor=team.analyst, token=signing.dumps(payload, salt=instruments.SALT)
        )
    future = time.time() + 901
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(ValidationError, match="expired"):
        confirm(team, preview)
    assert not InstrumentAttempt.objects.exists() and activity(team) is None


@pytest.mark.requirement("EXC-019")
@pytest.mark.parametrize("status", ["accepted", "rejected"])
def test_instrument_retry_after_failed_audit_saves_one_receipt(team, monkeypatch, status):
    def fail(**kwargs):
        assert kwargs["action"] == "instrument.recorded"
        raise RuntimeError("Audit unavailable")

    make_specimen(team.visit, barcode="EX-456", requirement=team.visit.requirements().last())
    content = instrument_file(FIRST, SECOND if status == "accepted" else FIRST)
    preview = check(team, content) if status == "accepted" else None

    def save():
        return confirm(team, preview) if preview else check(team, content)

    with monkeypatch.context() as patch:
        patch.setattr(instruments, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            save()
    for model in (InstrumentAttempt, InstrumentLine, Result, AuditEvent, StudyActivity):
        assert not model.objects.exists()

    attempt, created = save()
    assert created and attempt.status == status and attempt.checksum == sha256(content).hexdigest()
    assert save() == (attempt, False)
    assert InstrumentAttempt.objects.get() == attempt and activity(team) == 1
    event = AuditEvent.objects.get(action="instrument.recorded")
    assert event.actor == team.analyst and event.object_id == str(attempt.pk)
    assert event.after == {"status": status, "lines": 2}
    if status == "accepted":
        assert list(attempt.lines.values_list("result__value", flat=True)) == [
            "0.0000",
            "1.234500",
        ]
        assert Result.objects.count() == 2
        assert AuditEvent.objects.filter(action="result.submitted").count() == 2
    else:
        assert list(attempt.lines.values_list("status", flat=True)) == ["withheld", "rejected"]
        assert not Result.objects.exists()
        assert not AuditEvent.objects.filter(action="result.submitted").exists()


@pytest.mark.requirement("EXC-022")
def test_database_guards_complete_receipts_and_first_result_links(team):
    attempt = confirm(team, check(team, instrument_file(FIRST))).attempt
    for records in (InstrumentAttempt.objects.all(), InstrumentLine.objects.all()):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            records.update(status="accepted")
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            records._raw_delete(records.db)
    with pytest.raises(DatabaseError), transaction.atomic():
        attempt.lines.create(line=3, status="withheld")
    other = make_specimen(make_visit(team.analyst, team.reviewer, code="SYN-02"))
    foreign = release_result(other, team.analyst, team.reviewer)
    replacement = release_result(
        other, team.analyst, team.reviewer, value="2.010", reason="Checked record"
    )
    fields = {
        "study": team.study,
        "actor": team.analyst,
        "profile": "INS1",
        "source": "SIM01",
        "run": 19,
        "attempt": 1,
        "checksum": "1" * 64,
        "line_count": 1,
        "status": "accepted",
    }
    for changes in (
        {"run": 17},
        {"run": 17, "attempt": 2},
        {"attempt": 0},
        {"attempt": 10000},
        {"run": 1000000000},
        {"checksum": "INVALID"},
        {"status": "withheld"},
        {"line_count": 101},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            InstrumentAttempt.objects.create(**(fields | changes))
    for changes, result in (
        ({}, foreign),
        ({"study": other.visit.participant.study, "actor": team.supervisor}, foreign),
        ({"study": other.visit.participant.study}, replacement),
    ):
        with pytest.raises(DatabaseError, match="does not belong"), transaction.atomic():
            receipt = InstrumentAttempt.objects.create(**(fields | changes))
            receipt.lines.create(line=2, status="accepted", result=result)
    for invalid in (
        {"status": "accepted", "reason_code": ""},
        {"status": "rejected", "reason_code": ""},
        {"status": "rejected", "reason_code": "sensitive"},
        {"status": "withheld", "reason_code": "value"},
        {"status": "rejected", "reason_code": "value", "result": foreign},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            receipt = InstrumentAttempt.objects.create(**(fields | {"status": "rejected"}))
            receipt.lines.create(line=2, **invalid)
    for status in ("withheld", None):
        with pytest.raises(DatabaseError, match="Incomplete instrument"), transaction.atomic():
            receipt = InstrumentAttempt.objects.create(**(fields | {"status": "rejected"}))
            if status:
                receipt.lines.create(line=2, status=status)
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS instrument_attempt_complete IMMEDIATE")
    assert attempt.lines.get().result.specimen == team.specimen


def test_maximum_attempt_number_never_suggests_an_impossible_retry(team, client):
    # Set up only the previous receipt to exercise the final attempt without 9,998 uploads.
    prior = InstrumentAttempt.objects.create(
        actor=team.analyst,
        study=team.study,
        source="SIM01",
        profile="INS1",
        run=999999999,
        attempt=9998,
        checksum="b" * 64,
        line_count=1,
        status="rejected",
    )
    prior.lines.create(line=2, status="rejected", reason_code="protocol")
    data = instrument_file(FIRST, FIRST, run=999999999, attempt=9999)
    final = check(team, data)
    assert final.created and final.attempt.attempt == 9999
    assert check(team, data) == (final.attempt, False)
    client.force_login(team.analyst)
    receipt = client.get(reverse("instrument-receipt", args=[final.attempt.pk]))
    assert b"new run number" in receipt.content and b"attempt 10000" not in receipt.content
    with pytest.raises(ValidationError, match="new run number"):
        check(team, instrument_file(FIRST, run=999999999, attempt=1))
    assert activity(team) == 1


def test_locked_study_and_access_removal_prevent_new_work_and_retries(team):
    content = instrument_file(FIRST, FIRST)
    check(team, content)
    preview = check(team, instrument_file(FIRST, attempt=2))
    for actor in (team.reviewer, team.manager, worker("analyst", "elsewhere")):
        with pytest.raises(PermissionDenied):
            check(team, content, actor=actor)
    StudyCloseout.objects.create(
        study=team.study,
        actor=team.supervisor,
        revision=1,
        checklist={},
        locked=True,
        reason="Complete",
    )
    with pytest.raises(StudyLocked):
        confirm(team, preview)
    for data in (content, instrument_file(FIRST, run=19)):
        with pytest.raises(StudyLocked):
            check(team, data)
    assert activity(team) == 1 and InstrumentAttempt.objects.count() == 1
    assert not Result.objects.exists()


def test_hundred_results_have_bounded_reads_and_no_rounding(team, django_assert_max_num_queries):
    rows = []
    for _ in range(100):
        specimen = make_specimen(make_visit(study=team.study, site=team.visit.participant.site))
        rows.append(f"{specimen.barcode},MX1,AU,-123456789012.300000000001,pass,")
    content = instrument_file(*reversed(rows), run=999999999)
    with django_assert_max_num_queries(24):
        preview = check(team, content)
    with django_assert_max_num_queries(2 * len(rows) + 28):
        attempt, created = confirm(team, preview)
    assert created and attempt.lines.count() == 100
    assert {r.value for r in Result.objects.all()} == {"-123456789012.300000000001"}
    with django_assert_max_num_queries(1):
        assert len(instruments.receipt_bytes(attempt, attempt.lines.all()).splitlines()) == 101
