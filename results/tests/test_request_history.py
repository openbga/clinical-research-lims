"""PostgreSQL owns request creation, paired evidence and immutable history."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from queue import Queue
from secrets import token_urlsafe
from time import monotonic, sleep

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction
from django.utils import timezone

from accounts.models import User
from results.models import Decision, Disposition, Quality, RequestDisposition, Result, ResultReview
from results.models import TestRequest as Request
from results.tests.factories import make_grouped_visit
from specimens.models import Discrepancy, Specimen
from specimens.selectors import eligible_specimens
from specimens.tests.factories import make_specimen


@pytest.fixture
def grouped(team):
    visit = make_grouped_visit(team.analyst, team.reviewer)
    return make_specimen(visit)


def enter(specimen, actor, test_code="MX1", *, revision=1, qc=Quality.PASS, **value):
    if not value:
        value = dict(number=Decimal("1.0200"), decimal_places=4, unit="AU")
    return Result.objects.create(
        specimen=specimen,
        test_code=test_code,
        revision=revision,
        qc=qc,
        entered_by=actor,
        reason="Check source" if revision > 1 or qc == Quality.HOLD else "",
        **value,
    )


def decide(item, actor, sequence=1, action=Disposition.CLOSE, result=None, reason="Checked"):
    return RequestDisposition.objects.create(
        request=item, sequence=sequence, action=action, actor=actor, result=result, reason=reason
    )


def test_each_expected_line_including_omissions_gets_its_own_frozen_tests(team):
    visit = make_grouped_visit(team.analyst)
    first, separate = visit.requirements()
    assert first.specimen_type == separate.specimen_type
    assert list(visit.plan.requirements.values_list("test_code", flat=True)) == [
        "MX1",
        "MX2",
        "MX3",
        "MX4",
    ]
    omitted, sent = Specimen.objects.bulk_create(
        [
            Specimen(
                visit=visit,
                requirement=first,
                specimen_type=first.specimen_type,
                status=Specimen.Status.NOT_SENT,
            ),
            Specimen(
                visit=visit,
                requirement=separate,
                specimen_type=separate.specimen_type,
                status=Specimen.Status.DECLARED,
                barcode="SENT-01",
            ),
        ]
    )
    assert set(omitted.test_requests.values_list("requirement_id", flat=True)) == {
        first.pk,
        *first.additional_tests.values_list("pk", flat=True),
    }
    original = sent.test_requests.get()
    assert original.requirement == separate
    assert separate.test_requests.get() == original
    sent.status = Specimen.Status.ACCEPTED
    sent.received_at = timezone.now()
    sent.save()
    assert sent.test_requests.get() == original
    with pytest.raises(DatabaseError, match="eligible specimen"), transaction.atomic():
        decide(omitted.test_requests.first(), team.reviewer)
    extra = visit.specimens.create(
        barcode="EXTRA", specimen_type="Matrix A", status="held", received_at=timezone.now()
    )
    child = visit.specimens.create(
        barcode="CHILD",
        parent=sent,
        specimen_type="Matrix A",
        status="aliquot",
        received_at=timezone.now(),
    )
    for specimen in [extra, child]:
        assert not specimen.test_requests.exists()
        with pytest.raises(DatabaseError, match="expected container"), transaction.atomic():
            Request.objects.create(specimen=specimen, requirement=first)


def test_an_expected_line_and_its_requests_cannot_change_plan_type_or_group(team):
    visit = make_grouped_visit(team.analyst)
    first, separate = visit.requirements()
    sibling = first.additional_tests.first()
    foreign = team.visit.requirements().last()
    for invalid, matrix in [
        (sibling, sibling.specimen_type),
        (foreign, foreign.specimen_type),
        (first, "Different"),
    ]:
        with pytest.raises(DatabaseError, match="expected container"), transaction.atomic():
            visit.specimens.create(
                requirement=invalid, specimen_type=matrix, status=Specimen.Status.NOT_SENT
            )
    assert not visit.specimens.exists()
    line = make_specimen(visit)
    for invalid in (foreign, separate):
        with pytest.raises(DatabaseError, match="expected container"), transaction.atomic():
            line.test_requests.create(requirement=invalid)
    with pytest.raises(DatabaseError, match="result_test_request"), transaction.atomic():
        line.test_requests.create(requirement=first)
    with pytest.raises(DatabaseError), transaction.atomic():
        line.test_requests.update(requirement=separate)
    with pytest.raises(DatabaseError), transaction.atomic():
        line.test_requests.all().delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        first.additional_tests.update(container=separate)
    assert line.test_requests.count() == 3


def test_exact_code_unit_format_and_revision_key_are_per_request(grouped, team):
    for code, value in [
        ("MX4", {}),
        ("mx1", {}),
        ("MX1", dict(number=1, decimal_places=0, unit="au")),
        ("MX1", dict(qualitative="Text")),
        ("MX2", {}),
        ("MX2", dict(code="7")),
        ("MX2", dict(code="a-2")),
        ("MX2", dict(qualitative="007")),
        ("MX3", dict(qualitative=" \t")),
        ("MX3", dict(code="007")),
    ]:
        with pytest.raises(DatabaseError, match="original requirement"), transaction.atomic():
            enter(grouped, team.analyst, code, **value)
    numeric = enter(grouped, team.analyst)
    coded = enter(grouped, team.analyst, "MX2", code="007")
    text = enter(grouped, team.analyst, "MX3", qualitative="Group A")
    assert numeric.value == "1.0200" and coded.value == "007" and text.value == "Group A"
    assert numeric.revision == coded.revision == text.revision == 1
    with pytest.raises(DatabaseError, match="result_test_revision"), transaction.atomic():
        enter(grouped, team.analyst, "MX2", code="A-2")
    second = enter(grouped, team.reviewer, "MX2", code="A-2", revision=2)
    request = grouped.test_requests.get(requirement__test_code="MX2")
    assert list(request.results().order_by("revision")) == [coded, second]
    assert team.specimen.test_requests.get().results().count() == 0


def test_a_physical_line_cannot_be_replaced_under_its_requests(grouped, team):
    item = grouped.test_requests.get(requirement__test_code="MX2")
    entered = enter(grouped, team.analyst, "MX2", code="007")
    for statement in [
        "UPDATE specimens_specimen SET id = -id WHERE id = %s",
        "DELETE FROM specimens_specimen WHERE id = %s",
    ]:
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(statement, [grouped.pk])
                # A replacement with no expected tests could otherwise take over
                # the original's ID before the deferred foreign keys are checked.
                cursor.execute(
                    """INSERT INTO specimens_specimen
                    (id, visit_id, barcode, specimen_type, status, received_at, revision)
                    VALUES (%s, %s, 'REPLACEMENT', 'Other', 'held', now(), 1)""",
                    [grouped.pk, team.visit.pk],
                )
    original = grouped.visit_id, grouped.requirement_id, grouped.barcode
    grouped.refresh_from_db()
    assert (grouped.visit_id, grouped.requirement_id, grouped.barcode) == original
    assert item.results().get() == entered
    sibling = enter(grouped, team.analyst)
    assert grouped.test_requests.get(requirement__test_code="MX1").results().get() == sibling
    with pytest.raises(DatabaseError, match="original requirement"), transaction.atomic():
        enter(grouped, team.analyst, "MX2", revision=2)
    assert item.results().get() == entered


@pytest.mark.requirement("RES-034")
def test_dispositions_alternate_and_reopening_keeps_closed_history(grouped, team):
    item = grouped.test_requests.get(requirement__test_code="MX1")
    for invalid in [
        {"action": Disposition.REOPEN},
        {"action": "other"},
        {"sequence": 0},
        {"sequence": 2},
        {"reason": ""},
        {"reason": " \t\n"},
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            decide(item, team.reviewer, **invalid)
    Discrepancy.objects.create(
        specimen=grouped, kind="unsuitable", finding="Check", opened_by=team.supervisor
    )
    with pytest.raises(DatabaseError, match="eligible specimen"), transaction.atomic():
        decide(item, team.reviewer)
    grouped.discrepancies.update(
        resolved_at=timezone.now(), resolved_by=team.supervisor, resolution="Checked"
    )
    closed = decide(item, team.reviewer)
    assert closed.result_id is None
    with pytest.raises(DatabaseError, match="Reopen"), transaction.atomic():
        enter(grouped, team.analyst)
    # A different test is still independent, even for the same reviewer.
    sibling = enter(grouped, team.reviewer, "MX2", code="007")
    for invalid in [
        {"sequence": 1},
        {"sequence": 2},
        {"sequence": 3, "action": Disposition.REOPEN},
        {"sequence": 2, "action": Disposition.REOPEN, "result": sibling},
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            decide(item, team.reviewer, **invalid)
    reopened = decide(item, team.reviewer, 2, Disposition.REOPEN)
    for decision in (closed, reopened):
        row = item.dispositions.filter(pk=decision.pk)
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            row.update(reason="Other")
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            row.delete()
    assert list(item.dispositions.all()) == [closed, reopened]
    assert enter(grouped, team.reviewer) == item.results().get()


def test_decision_evidence_is_the_latest_held_or_returned_revision_of_this_pair(grouped, team):
    item = grouped.test_requests.get(requirement__test_code="MX1")
    sibling = enter(grouped, team.reviewer, "MX2", code="007", qc=Quality.HOLD)
    held = enter(grouped, team.analyst, qc=Quality.HOLD)
    for result, actor in [(None, team.reviewer), (sibling, team.reviewer), (held, team.analyst)]:
        with pytest.raises(DatabaseError, match="independent reviewer"), transaction.atomic():
            decide(item, actor, result=result)
    first = decide(item, team.reviewer, result=held)
    with pytest.raises(DatabaseError), transaction.atomic():
        decide(item, team.reviewer, 2, Disposition.REOPEN)
    second = decide(item, team.reviewer, 2, Disposition.REOPEN, held)
    pending = enter(grouped, team.supervisor, revision=2)
    with pytest.raises(DatabaseError, match="pending"), transaction.atomic():
        decide(item, team.reviewer, 3, result=pending)
    ResultReview.objects.create(
        result=pending, reviewer=team.reviewer, decision=Decision.RETURN, reason="Check"
    )
    for result, actor in [(held, team.reviewer), (pending, team.analyst)]:
        with pytest.raises(DatabaseError, match="independent reviewer"), transaction.atomic():
            decide(item, actor, 3, result=result)
    third = decide(item, team.reviewer, 3, result=pending)
    assert list(item.dispositions.all()) == [first, second, third]
    assert list(held.dispositions.all()) == [first, second]


def test_a_later_hold_never_hides_a_release_or_prevents_a_sibling_closure(grouped, team):
    original = enter(grouped, team.analyst)
    ResultReview.objects.create(result=original, reviewer=team.reviewer, decision=Decision.RELEASE)
    item = grouped.test_requests.get(requirement__test_code="MX1")
    with pytest.raises(DatabaseError, match="released"), transaction.atomic():
        decide(item, team.reviewer, result=original)
    amended = enter(grouped, team.analyst, revision=2, qc=Quality.HOLD)
    with pytest.raises(DatabaseError, match="released"), transaction.atomic():
        decide(item, team.reviewer, result=amended)
    sibling = grouped.test_requests.get(requirement__test_code="MX2")
    assert decide(sibling, team.analyst) == sibling.dispositions.get()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("close_first", [True, False])
def test_waiting_entry_or_closure_rechecks_history_after_the_other_commits(team, close_first):
    item = team.specimen.test_requests.get()
    started = Queue()

    def close():
        decide(item, team.reviewer)

    def entry():
        enter(team.specimen, team.analyst)

    first, second = (close, entry) if close_first else (entry, close)

    def waiting_writer():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
                second()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            first()
            writer = pool.submit(waiting_writer)
            pid = started.get(timeout=10)
            deadline = monotonic() + 10
            while monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.01)
            else:
                pytest.fail("The second writer did not wait for the first")
        with pytest.raises(DatabaseError, match="Reopen" if close_first else "pending"):
            writer.result(timeout=15)
    assert item.dispositions.exists() is close_first
    assert item.results().exists() is not close_first


@pytest.mark.django_db
def test_demo_seed_preserves_singletons_and_reset_regenerates_only_the_seed(monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    monkeypatch.setenv("DEMO_PASSWORD", token_urlsafe(32))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", token_urlsafe(32))

    def pairs():
        expected = Specimen.objects.filter(requirement__isnull=False)
        requests = Request.objects.order_by("specimen_id")
        assert requests.count() == expected.count() == 24
        assert list(requests.values_list("specimen_id", "requirement_id")) == list(
            expected.order_by("pk").values_list("pk", "requirement_id")
        )
        assert requests.filter(specimen__status=Specimen.Status.NOT_SENT).count() == 1
        return list(requests.values_list("specimen__barcode", "requirement__test_code"))

    call_command("seed_demo", verbosity=0)
    seeded = pairs()
    ids = list(Request.objects.order_by("pk").values_list("pk", flat=True))
    call_command("seed_demo", verbosity=0)
    assert pairs() == seeded
    assert list(Request.objects.order_by("pk").values_list("pk", flat=True)) == ids
    item = Request.objects.filter(
        specimen__in=eligible_specimens(), specimen__results__isnull=True
    ).first()
    decide(item, User.objects.get(username="demo_reviewer"))
    call_command("reset_demo", interactive=False, verbosity=0)
    assert not RequestDisposition.objects.exists()
    assert pairs() == seeded
