"""Physical reconciliation and per-test decisions on the same closeout checklist."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import MASKING_CAPABILITY
from results import services as results
from results.models import RequestDisposition
from results.tests.factories import make_grouped_visit, release_result
from specimens import services as receiving
from specimens.tests.factories import arrival, make_specimen, manifest
from studies import masking
from studies.models import StudyCloseout
from studies.permissions import staff_studies
from studies.selectors import visit_queue
from transfers import services as transfers
from transfers.layout import DEFAULT_HEADERS
from transfers.models import State

from .closeout_helpers import deliver, lock, prepare, reopen, sheet


@pytest.fixture
def grouped(manager, staff):
    t = SimpleNamespace(
        manager=manager,
        supervisor=staff("supervisor", "supervisor"),
        analyst=staff("analyst", "analyst"),
        reviewer=staff("reviewer", "reviewer"),
    )
    t.visit = make_grouped_visit(t.manager, t.supervisor, t.analyst, t.reviewer)
    t.study = t.visit.participant.study
    t.scope = dict(actor=t.supervisor, study_id=t.study.pk)
    return t


def outstanding(t, *, released=0, closed=0, **expected):
    current = sheet(t.manager, t.study)
    assert (current.released, current.closed) == (released, closed)
    assert "released" not in current.counts and "closed" not in current.counts
    assert {key: n for key, n in current.counts.items() if n} == expected
    assert current.ready == (not expected)
    return current


def resolve(t, line, **kwargs):
    issue = line.discrepancies.get(resolved_at=None)
    receiving.resolve_query(
        actor=t.supervisor,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        reason="Physical exception reviewed",
        **kwargs,
    )


@pytest.mark.parametrize("exception", ["omitted", "held", "timing"])
def test_physical_absence_or_rejection_settles_every_test_on_that_container(grouped, exception):
    t = grouped
    data = manifest(t.visit)
    first, second = t.visit.requirements().order_by("test_code")
    data["barcodes"][second.pk] = ""
    if exception == "omitted":
        data["barcodes"][first.pk] = ""
    elif exception == "timing":
        data["collected_at"] = data["dispatched_at"] - timedelta(days=5)
    receiving.dispatch(actor=t.supervisor, **data, confirm_omissions=True)
    shared, separate = t.visit.specimens.order_by("requirement__test_code")
    assert shared.test_requests.count() == 3 and separate.test_requests.count() == 1
    resolve(t, separate)
    if exception != "omitted":
        acceptance = arrival(shared)
        if exception == "held":
            acceptance.update(decision="held", conditions=["clotted"], reason="Check container")
        receiving.receive(actor=t.supervisor, **acceptance)
        outstanding(t, visits=1, queries=1)
    else:
        outstanding(t, queries=1)
    resolve(t, shared, decision="rejected" if exception == "timing" else None)
    assert outstanding(t).ready
    assert not RequestDisposition.objects.exists()
    assert lock(t.manager, t.study).checklist["closed"] == 0


@pytest.fixture
def late(grouped):
    """A late arrival on a visit whose separate container was omitted."""
    t = grouped
    data = manifest(t.visit)
    data["barcodes"][t.visit.requirements().get(test_code="MX4").pk] = ""
    receiving.dispatch(actor=t.supervisor, **data, confirm_omissions=True)
    shared, separate = t.visit.specimens.order_by("requirement__test_code")
    receiving.mark_missing(
        actor=t.supervisor,
        specimen_id=shared.pk,
        expected_revision=shared.revision,
        reason="No matching container",
    )
    shared.refresh_from_db()
    t.line = receiving.receive(
        actor=t.supervisor, **arrival(shared), reason="Late arrival confirmed"
    )
    resolve(t, separate)
    t.numeric, t.coded, t.text = t.line.test_requests.order_by("requirement__test_code")
    return t


def decide(t, request, action, sequence, revision=0):
    return results.decide_request(
        actor=t.reviewer,
        request_id=request.pk,
        expected_revision=revision,
        expected_sequence=sequence,
        action=action,
        reason="Private disposition explanation",
    )


def test_late_arrival_needs_an_accepted_current_release_per_test_or_a_closure(late):
    t = late
    row = visit_queue(staff_studies(t.manager)).get()
    assert (row.expected, row.received, row.accepted, row.open_count) == (2, 1, 1, 0)
    outstanding(t, new=3)
    transfers.save_specification(
        **t.scope,
        expected_version=0,
        headers=DEFAULT_HEADERS,
        test_codes={"MX1": "A", "MX2": "B", "MX3": "C", "MX4": "D"},
        reason="Mapping confirmed",
    )
    t.release = release_result(t.numeric, t.analyst, t.reviewer)
    outstanding(t, released=1, new=2, unaccepted=1)
    deliver(t)
    assert t.batch.rows.get().result == t.release
    outstanding(t, released=1, new=2)
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study)

    results.submit_result(
        actor=t.analyst, request_id=t.coded.pk, expected_revision=0, value="007", qc="pass"
    )
    results.review_result(
        actor=t.reviewer,
        request_id=t.coded.pk,
        expected_revision=1,
        decision="return",
        reason="Check code",
    )
    outstanding(t, released=1, new=1, returned=1)
    decide(t, t.coded, "close", 0, revision=1)
    t.release = release_result(t.text, t.analyst, t.reviewer, value="First example")
    outstanding(t, released=2, closed=1, unaccepted=1)
    prepare(t)
    assert t.batch.rows.get().result == t.release
    transfers.record_step(**t.target, action=State.SENT, reference="EX-FILE")
    outstanding(t, released=2, closed=1, sent=1, unaccepted=1)
    transfers.record_step(**t.target, action=State.REJECTED, reference="EX-NO", reason="Reissue")
    outstanding(t, released=2, closed=1, unaccepted=1)
    deliver(t)
    assert t.batch.rows.get().result == t.release
    outstanding(t, released=2, closed=1)

    # Both original deliveries were accepted. Each correction needs fresh acceptance.
    t.release = release_result(t.numeric, t.analyst, t.reviewer, value="3.50", reason="Corrected")
    outstanding(t, released=2, closed=1, unaccepted=1)
    correction = results.submit_result(
        actor=t.analyst,
        request_id=t.text.pk,
        expected_revision=1,
        value="Second example",
        qc="pass",
        reason="Corrected",
    )
    outstanding(t, released=1, closed=1, review=1, unaccepted=1)
    deliver(t)
    assert t.batch.rows.get().result == t.release
    outstanding(t, released=1, closed=1, review=1)
    results.review_result(
        actor=t.reviewer, request_id=t.text.pk, expected_revision=2, decision="release"
    )
    outstanding(t, released=2, closed=1, unaccepted=1)
    t.release = correction
    deliver(t)
    assert t.batch.rows.get().result == correction
    ready = outstanding(t, released=2, closed=1)
    event = lock(t.manager, t.study, ready.token)
    assert event.checklist == {
        "outstanding": ready.counts,
        "released": 2,
        "closed": 1,
        "unused_draft": False,
    }


def test_only_fresh_confirmations_can_relock_after_reopening_a_closed_request(late, client):
    t = late
    for request in (t.numeric, t.coded, t.text):
        decide(t, request, "close", 0)
    initial = outstanding(t, closed=3)
    first = lock(t.manager, t.study, initial.token)
    assert first.checklist["closed"] == 3
    with pytest.raises(ValidationError, match="locked"):
        decide(t, t.numeric, "reopen", 1)
    assert t.numeric.dispositions.count() == 1

    client.force_login(t.supervisor)
    path = reverse("study-closeout", args=[t.study.pk])
    locked = client.get(path)
    assert locked.content.count(b"3 requests closed without a result") == 2
    assert b"Private disposition explanation" not in locked.content
    reopened = reopen(t.supervisor, t.study, locked.context["sheet"].token)
    assert reopened.checklist == first.checklist
    ready = client.get(path).context["sheet"]
    decide(t, t.numeric, "reopen", 1)
    outstanding(t, closed=2, new=1)
    decide(t, t.numeric, "close", 2)
    current = client.get(path).context["sheet"]
    assert ready.counts == current.counts and ready.closed == current.closed == 3
    assert current.revision == ready.revision + 2 and current.token != ready.token
    data = {"intent": "lock", "reason": "Checked a fresh closure", "token": ready.token}
    stale = client.post(path, data)
    assert b"Decision not saved" in stale.content and b"Checked a fresh closure" in stale.content
    assert stale.context["form"] is None and b'name="token"' not in stale.content
    assert list(t.study.closeouts.all()) == [first, reopened]
    data["token"] = current.token
    assert client.post(path, data).url == path
    assert list(t.study.closeouts.values_list("locked", flat=True)) == [True, False, True]
    assert client.get(path).content.count(b"3 requests closed without a result") == 4


def test_earlier_checklist_is_read_and_reopened_without_inventing_a_closed_count(
    closeout_received, client
):
    t = closeout_received
    deliver(t)
    current = sheet(t.supervisor, t.study)
    evidence = {"outstanding": current.counts, "released": 1, "unused_draft": False}
    # Simulate the protected row from a release that only recorded the release count.
    earlier = StudyCloseout.objects.create(
        study=t.study,
        revision=current.revision,
        actor=t.manager,
        locked=True,
        reason="Earlier laboratory check",
        checklist=evidence,
    )
    client.force_login(t.supervisor)
    path = reverse("study-closeout", args=[t.study.pk])
    response = client.get(path)
    assert response.context["sheet"].locked
    assert response.content.count(b"1 current release") == 2
    assert response.content.count(b"0 requests closed without a result") == 1
    assert b"Earlier laboratory check" in response.content
    reopen(t.supervisor, t.study, response.context["sheet"].token)
    lock(t.manager, t.study)
    earlier.refresh_from_db()
    assert earlier.checklist == evidence
    history = client.get(path)
    assert history.content.count(b"1 current release") == 4
    assert history.content.count(b"0 requests closed without a result") == 3


def test_protected_request_blocks_closeout_without_exposing_observations_or_reasons(late, client):
    t = late
    results.submit_result(
        actor=t.analyst,
        request_id=t.text.pk,
        expected_revision=0,
        value="Private observation",
        qc="hold",
        reason="Private hold explanation",
    )
    t.manager.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    for target in (
        dict(intent="protect", test_code="MX3"),
        dict(intent="grant", user_id=t.reviewer.pk),
    ):
        change = dict(actor=t.manager, study_id=t.study.pk, **target)
        masking.decide(**change, token=masking.confirmation_token(**change), reason="Review")
    for request in (t.numeric, t.coded):
        decide(t, request, "close", 0)
    outstanding(t, closed=2, hold=1)
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.manager, t.study)
    path = reverse("study-closeout", args=[t.study.pk])
    client.force_login(t.supervisor)
    with CaptureQueriesContext(connection) as queries:
        page = client.get(path)
        dashboard = client.get(reverse("dashboard"))
    result_queries = [q["sql"] for q in queries if 'FROM "results_' in q["sql"]]
    assert result_queries
    for column in ("number", "qualitative", "code", "decimal_places", "reason"):
        assert all(f'."{column}"' not in sql for sql in result_queries)
    (hold,) = [row for row in page.context["checks"] if row.count]
    assert hold.title == "QC hold" and hold.count == 1
    assert hold.url == reverse("result-list", query={"study": t.study.pk, "state": "hold"})
    queue = next(q for q in dashboard.context["queues"] if q["label"] == "Quality holds")
    assert queue["count"] == 1 and queue["count_label"] == "1 test request"
    for target in (queue["url"], hold.url):
        (row,) = client.get(target).context["page_obj"]
        assert row == t.text and row.is_masked
    assert b'name="token"' not in page.content
    assert b"2 requests closed without a result" in page.content
    for response in (page, dashboard):
        assert b"Private observation" not in response.content
        assert b"Private hold explanation" not in response.content
        assert b"Private disposition explanation" not in response.content
        assert t.line.barcode.encode() not in response.content
    decide(t, t.text, "close", 0, revision=1)
    closed = outstanding(t, closed=3)
    assert not any(
        q["count"]
        for q in client.get(reverse("dashboard")).context["queues"]
        if q["unit"] == "test_request"
    )
    lock(t.manager, t.study, closed.token)
    assert b"Private disposition explanation" not in client.get(path).content


def test_dashboard_and_closeout_links_count_their_own_requests_and_studies(late, client):
    t = late
    other = make_grouped_visit(t.supervisor, code="SECOND")
    hidden = make_grouped_visit(t.analyst, code="UNASSIGNED")
    make_specimen(hidden)
    data = manifest(other, prefix="SECOND")
    data["barcodes"][other.requirements().get(test_code="MX4").pk] = ""
    receiving.dispatch(actor=t.supervisor, **data, confirm_omissions=True)
    client.force_login(t.supervisor)

    def queues():
        response = client.get(reverse("dashboard"))
        assert b"UNASSIGNED" not in response.content
        return {q["label"]: q for q in response.context["queues"]}

    initial = queues()
    for name, label in (
        ("Awaiting receipt", "1 specimen"),
        ("Open discrepancies", "1 discrepancy"),
        ("Awaiting result entry", "3 test requests"),
    ):
        queue = initial[name]
        assert queue["count_label"] == label
        assert client.get(queue["url"]).context["page_obj"].paginator.count == queue["count"]

    second = other.specimens.get(requirement__test_code="MX1")
    receiving.receive(actor=t.supervisor, **arrival(second))
    results.submit_result(
        actor=t.analyst, request_id=t.numeric.pk, expected_revision=0, value="1.2", qc="pass"
    )
    results.submit_result(
        actor=t.analyst, request_id=t.coded.pk, expected_revision=0, value="007", qc="pass"
    )
    results.review_result(
        actor=t.reviewer,
        request_id=t.coded.pk,
        expected_revision=1,
        decision="return",
        reason="Check the requested test",
    )
    path = reverse("study-closeout", args=[t.study.pk])
    checks = {c.title: c for c in client.get(path).context["checks"] if c.count}
    current = queues()
    assert current["Awaiting receipt"]["count"] == 0
    assert current["Open discrepancies"]["count"] == 1
    for state, label, title, target in (
        ("new", "Awaiting result entry", "Awaiting entry", t.text),
        ("review", "Awaiting independent review", "Awaiting review", t.numeric),
        ("returned", "Returned for correction", "Returned for correction", t.coded),
    ):
        check = checks[title]
        assert check.count == 1
        assert check.url == reverse("result-list", query={"study": t.study.pk, "state": state})
        assert list(client.get(check.url).context["page_obj"]) == [target]
        expected = {target}
        if state == "new":
            expected.update(second.test_requests.all())
        queue = current[label]
        assert queue["url"] == reverse("result-list", query={"state": state})
        assert queue["count"] == len(expected)
        assert set(client.get(queue["url"]).context["page_obj"]) == expected

    decide(t, t.coded, "close", 0, revision=1)
    assert queues()["Returned for correction"]["count_label"] == "0 test requests"
    assert b"1 request closed without a result" in client.get(path).content
    decide(t, t.coded, "reopen", 1, revision=1)
    assert queues()["Returned for correction"]["count_label"] == "1 test request"
    outstanding(t, new=1, review=1, returned=1)
