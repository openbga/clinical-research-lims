"""Resolve first entries and frozen receipts by the original (barcode, test) pair."""

import pytest
from django.contrib.auth.models import Group
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from core.models import AuditEvent
from results import csv_entry, instruments, services
from results.models import InstrumentAttempt, Result
from results.tests.factories import instrument_file, make_grouped_team, release_result, worker
from specimens.tests.factories import make_specimen
from studies import services as study_services
from studies.models import StudyActivity
from studies.tests.factories import make_visit

NUMERIC = "EX-123,MX1,AU,-0.00200,pass,"
CODED = "EX-123,MX2,,007,pass,"
TEXT = 'EX-123,MX3,," Arc, ""Zéro"" ",hold,Check source'


@pytest.fixture
def group(db):
    return make_grouped_team()


def preview(group, *rows, instrument):
    scope = dict(actor=group.analyst, study_id=group.study.pk)
    if instrument:
        checked = instruments.check_file(**scope, content=instrument_file(*rows))
        return checked.rows, checked.token
    return services.preview_import(
        **scope, content=csv_entry.HEADER + "\r\n".join(rows).encode(), as_results=True
    )


def confirm(group, token, instrument):
    save = instruments.confirm_file if instrument else services.confirm_import
    return save(actor=group.analyst, token=token)


def decide(group, target, action="close", sequence=0):
    return services.decide_request(
        actor=group.reviewer,
        request_id=target.pk,
        action=action,
        expected_revision=0,
        expected_sequence=sequence,
        reason="Source checked",
    )


@pytest.mark.parametrize("instrument", [False, True])
def test_same_barcode_on_mixed_rows_preserves_each_format_precision_and_target(group, instrument):
    entries, token = preview(group, TEXT, NUMERIC, CODED, instrument=instrument)
    assert [item.test_request for item in entries] == [group.text, group.numeric, group.coded]
    assert [item.test_request.requirement.result_format for item in entries] == [
        "qualitative",
        "numeric",
        "coded",
    ]
    expected = [
        ("MX3", 'Arc, "Zéro"', "hold"),
        ("MX1", "-0.00200 AU", "pass"),
        ("MX2", "007", "pass"),
    ]
    assert [(r.test_code, r.display_value, r.qc) for r in entries] == expected
    assert not Result.objects.exists()
    receipt = confirm(group, token, instrument)
    saved = list(Result.objects.order_by("pk"))
    assert [(r.test_code, r.display_value, r.qc) for r in saved] == expected
    assert all(r.specimen == group.specimen and r.revision == 1 for r in saved)
    assert StudyActivity.objects.get().revision == 1
    assert AuditEvent.objects.filter(action="result.submitted").count() == 3
    if instrument:
        assert [line.result for line in receipt.attempt.lines.all()] == saved
    else:
        assert receipt == 3 and not InstrumentAttempt.objects.exists()


@pytest.mark.requirement("RES-022")
def test_protocol_errors_and_duplicates_have_stable_pair_specific_line_codes(group):
    rows = [
        NUMERIC,
        CODED,
        TEXT,
        CODED.replace("007", "A-2"),
        NUMERIC.replace("MX1", "mx1"),
        TEXT.replace("MX3,,", "MX4,AU,"),
        NUMERIC.replace("EX-123", "ex-123"),
    ]
    with pytest.raises(services.FirstEntryErrors) as exc:
        preview(group, *rows, instrument=False)
    expected = {5: "duplicate", 6: "protocol", 7: "protocol", 8: "unavailable"}
    assert exc.value.codes_by_line == expected
    scope = dict(actor=group.analyst, study_id=group.study.pk)
    bad = instrument_file(*rows)
    attempt, created = instruments.check_file(**scope, content=bad)
    assert created and attempt.status == "rejected"
    assert {
        line.line: line.reason_code for line in attempt.lines.all() if line.reason_code
    } == expected
    assert attempt.lines.filter(status="withheld", result=None).count() == 3
    assert not Result.objects.exists()
    rejected = instruments.receipt_bytes(attempt, attempt.lines.all())
    corrected = instrument_file(CODED, NUMERIC, TEXT, attempt=2)
    checked = instruments.check_file(**scope, content=corrected)
    accepted, created = instruments.confirm_file(actor=group.analyst, token=checked.token)
    assert created
    original = list(accepted.lines.values_list("result_id", flat=True))
    receipt = instruments.receipt_bytes(accepted, accepted.lines.all())
    services.review_result(
        actor=group.reviewer,
        request_id=group.coded.pk,
        expected_revision=1,
        decision="release",
    )
    amended = release_result(
        group.coded, group.analyst, group.reviewer, value="A-2", reason="Code corrected"
    )
    assert amended.pk not in original
    assert instruments.check_file(**scope, content=bad) == (attempt, False)
    assert instruments.check_file(**scope, content=corrected) == (accepted, False)
    assert instruments.confirm_file(actor=group.analyst, token=checked.token) == (accepted, False)
    assert list(accepted.lines.values_list("result_id", flat=True)) == original
    assert instruments.receipt_bytes(attempt, attempt.lines.all()) == rejected
    assert instruments.receipt_bytes(accepted, accepted.lines.all()) == receipt


@pytest.mark.parametrize("instrument", [False, True])
def test_completion_or_closing_blocks_only_that_test(group, instrument):
    release_result(group.numeric, group.analyst, group.reviewer)
    decide(group, group.text)
    rows = (NUMERIC, CODED, TEXT)
    if instrument:
        rejected, _ = instruments.check_file(
            actor=group.analyst, study_id=group.study.pk, content=instrument_file(*rows, run=2)
        )
        assert list(rejected.lines.values_list("status", "reason_code")) == [
            ("rejected", "unavailable"),
            ("withheld", ""),
            ("rejected", "unavailable"),
        ]
    else:
        with pytest.raises(services.FirstEntryErrors) as exc:
            preview(group, *rows, instrument=False)
        assert exc.value.codes_by_line == {2: "unavailable", 4: "unavailable"}
    entries, token = preview(group, CODED, instrument=instrument)
    assert len(entries) == 1 and entries[0].test_request == group.coded
    decide(group, group.text, "reopen", 1)
    confirm(group, token, instrument)
    assert group.coded.results().get().value == "007" and not group.text.results().exists()


@pytest.mark.parametrize("instrument", [False, True])
def test_reopen_and_reassigned_entry_role_invalidate_previews_at_equal_revision(group, instrument):
    _, token = preview(group, NUMERIC, CODED, instrument=instrument)
    decide(group, group.coded)
    decide(group, group.coded, "reopen", 1)
    with pytest.raises(ValidationError, match="changed"):
        confirm(group, token, instrument)
    _, renewed = preview(group, NUMERIC, CODED, instrument=instrument)
    role = Group.objects.get(name="analyst")
    group.analyst.groups.remove(role)
    group.analyst.groups.add(role)
    with pytest.raises(ValidationError, match="changed"):
        confirm(group, renewed, instrument)
    assert not Result.objects.exists() and not InstrumentAttempt.objects.exists()
    assert StudyActivity.objects.get().revision == 2
    _, fresh = preview(group, NUMERIC, CODED, instrument=instrument)
    confirm(group, fresh, instrument)
    assert Result.objects.count() == 2


@pytest.mark.parametrize("instrument", [False, True])
def test_pair_targets_are_signed_and_legacy_salts_are_rejected(group, instrument):
    _, token = preview(group, NUMERIC, CODED, instrument=instrument)
    salt = instruments.SALT if instrument else csv_entry.SALT
    old_salt = "results.instrument.INS1" if instrument else "results.csv-entry.v1"
    payload = signing.loads(token, salt=salt)
    targets = [csv_entry.Target(*values) for values in payload[-1]]
    assert [t.request_id for t in targets] == [group.numeric.pk, group.coded.pk]
    assert [t.requirement_id for t in targets] == [
        group.numeric.requirement_id,
        group.coded.requirement_id,
    ]
    assert {t.pk for t in targets} == {group.specimen.pk}
    assert {t.disposition_sequence for t in targets} == {0}
    with pytest.raises(ValidationError, match="expired"):
        confirm(group, signing.dumps(payload, salt=old_salt), instrument)
    payload[-1][0] = targets[0]._replace(request_id=group.coded.pk)
    with pytest.raises(ValidationError, match="changed"):
        confirm(group, signing.dumps(payload, salt=salt), instrument)
    assert not Result.objects.exists() and not InstrumentAttempt.objects.exists()


def test_wrong_units_codes_and_nonbreaking_space_reasons_are_not_coerced(group):
    rows = (
        CODED.replace("007", "7"),
        NUMERIC.replace("AU", "au"),
        TEXT.replace("Check source", "\u00a0"),
    )
    with pytest.raises(services.FirstEntryErrors) as exc:
        preview(group, *rows, instrument=False)
    assert exc.value.codes_by_line == {2: "value", 3: "protocol", 4: "reason"}
    assert not Result.objects.exists()


@pytest.mark.parametrize("instrument", [False, True])
def test_hundred_rows_share_authorization_and_ordered_locks(
    group, instrument, django_assert_max_num_queries
):
    rows = [NUMERIC]
    for _ in range(33):
        other = make_specimen(make_visit(study=group.study, site=group.visit.participant.site))
        rows.extend(row.replace("EX-123", other.barcode) for row in (NUMERIC, CODED, TEXT))
    rows.reverse()
    assert len(rows) == csv_entry.MAX_ROWS
    with pytest.raises(ValidationError, match="100 result rows"):
        preview(group, *rows, CODED, instrument=instrument)
    with django_assert_max_num_queries(24 if instrument else 7):
        entries, token = preview(group, *rows, instrument=instrument)
        assert len(entries) == 100 and entries[0].test_request.requirement.test_code == "MX3"
    with django_assert_max_num_queries(2 * len(rows) + (28 if instrument else 22)):
        confirm(group, token, instrument)
    assert Result.objects.filter(code="007").count() == 33
    assert Result.objects.filter(qualitative='Arc, "Zéro"', qc="hold").count() == 33
    numbers = Result.objects.filter(test_code="MX1")
    assert len(numbers) == 34 and all(entry.value == "-0.00200" for entry in numbers)


@pytest.mark.parametrize("lost", ["assignment", "account"])
def test_ordinary_study_needs_new_confirmations_after_access_is_restored(group, lost):
    actor = group.analyst
    target = dict(actor=actor, request_id=group.numeric.pk)

    def proofs():
        manual = services.confirmation_token(**target, intent="entry")
        _, ordinary = preview(group, CODED, instrument=False)
        _, instrument = preview(group, TEXT, instrument=True)
        return manual, ordinary, instrument

    def toggle(active):
        if lost == "assignment":
            study_services.change_member(
                actor=group.supervisor,
                study_id=group.study.pk,
                user_id=actor.pk,
                expected_revision=2 if active else 1,
                reason="Study team changed",
            )
        else:
            account = User.objects.get(pk=actor.pk)
            account.is_active = active
            account.save(update_fields=["is_active"])

    def enter(token):
        return services.submit_result(
            **target, expected_revision=0, token=token, value="3.00", qc="pass"
        )

    manual, ordinary, instrument = proofs()
    toggle(False)
    with pytest.raises(PermissionDenied):
        services.confirmation_token(**target, intent="entry")
    with pytest.raises(PermissionDenied):
        enter(manual)
    for token, whole_file in ((ordinary, False), (instrument, True)):
        with pytest.raises(PermissionDenied):
            confirm(group, token, whole_file)
    toggle(True)
    with pytest.raises(ValidationError, match="changed"):
        enter(manual)
    for token, whole_file in ((ordinary, False), (instrument, True)):
        with pytest.raises(ValidationError, match="changed"):
            confirm(group, token, whole_file)
    assert not Result.objects.exists() and not InstrumentAttempt.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    manual, ordinary, instrument = proofs()
    enter(manual)
    confirm(group, ordinary, False)
    confirm(group, instrument, True)
    assert Result.objects.count() == 3


def test_admin_without_a_study_assignment_can_confirm_unprotected_work(group):
    group.analyst = worker("admin")
    target = dict(actor=group.analyst, request_id=group.numeric.pk)
    token = services.confirmation_token(**target, intent="entry")
    services.submit_result(**target, expected_revision=0, token=token, value="3.00", qc="pass")
    _, ordinary = preview(group, CODED, instrument=False)
    _, instrument = preview(group, TEXT, instrument=True)
    confirm(group, ordinary, False)
    confirm(group, instrument, True)
    assert Result.objects.filter(entered_by=group.analyst).count() == 3
    assert not group.study.members.filter(user=group.analyst).exists()
