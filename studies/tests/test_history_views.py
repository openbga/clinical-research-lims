"""Checks for the same study and masking boundary on screen, in CSV and on confirmation."""

import csv
from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AccessKind, AccessRecord, AuditEvent
from results.services import submit_result
from studies import history
from studies.models import StudyHistoryReview, Visit

from .closeout_helpers import lock
from .test_masking import decide, permission
from .test_visit_status import change


def url(t, **params):
    return reverse("study-history", args=[t.study.pk], query=params)


def correction(t):
    return submit_result(
        actor=t.analyst,
        specimen_id=t.line.pk,
        expected_revision=1,
        value="70.0030",
        qc="hold",
        reason="=Synthetic hold",
    )


def decision(response, **changes):
    return {
        "token": response.context["review"]["token"].value(),
        "outcome": "clear",
        "note": "Checked source",
        **changes,
    }


@pytest.mark.requirement("REV-009")
def test_correction_values_links_and_recorded_download(closeout_received, client):
    t = closeout_received
    correction(t)
    client.force_login(t.supervisor)
    params = {
        "kind": "result",
        "action": "result.submitted",
        "shortcut": "corrections",
        "account": t.analyst.pk,
    }
    page = client.get(url(t, **params))
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    (row,) = page.context["changes"]
    assert row.url == reverse("result-request-detail", args=[t.line.test_requests.get().pk])
    assert "64.0900 AU" in row.old and "70.0030 AU" in row.new
    assert row.reason == "=Synthetic hold"
    reads = AccessRecord.objects.filter(
        account=t.supervisor, object_type="studies.study", object_id=str(t.study.pk)
    ).values_list("kind", flat=True)
    assert list(reads) == [AccessKind.HISTORY]
    download = client.get(page.context["download"])
    (item,) = list(csv.DictReader(StringIO(download.content.decode())))
    assert (item["before"], item["after"], item["reason"]) == (row.old, row.new, "'=Synthetic hold")
    assert item["test"] == "MX1"
    assert set(reads.all()) == {AccessKind.HISTORY, AccessKind.FILE}
    assert client.post(page.context["review_url"], decision(page)).status_code == 302
    review = t.study.history_reviews.get()
    assert review.actor == t.supervisor and review.filters == params
    assert review.event_count == 1 and review.outcome == "clear"
    assert client.get(url(t, account=t.manager.pk, kind="result")).context["review"] is None


@pytest.mark.requirement("REV-005")
def test_authorization_on_all_paths(closeout_received, client, staff):
    t = closeout_received
    path = url(t)
    for actor, status in ((t.analyst, 403), (t.portal, 403), (staff("other", "supervisor"), 404)):
        client.force_login(actor)
        assert client.get(path).status_code == status
        assert client.get(path, {"download": 1}).status_code == status
        assert client.post(path, {}).status_code == status
        assert not AccessRecord.objects.filter(account=actor).exists()
        with pytest.raises(PermissionDenied):
            history.record_review(
                actor=actor,
                study_id=t.study.pk,
                selection=None,
                token="",
                outcome="clear",
                reference="",
                note="Checked",
            )
    client.force_login(t.analyst)
    assert path not in client.get(reverse("study-detail", args=[t.study.pk])).content.decode()


@pytest.mark.requirement("REV-006")
def test_masking_applies_to_history_and_downloads(closeout_received, client):
    t = closeout_received
    path = url(t)
    correction(t)
    client.force_login(t.manager)
    assert path in client.get(reverse("study-detail", args=[t.study.pk])).content.decode()
    for params in [{}, {"download": 1}]:
        assert b"70.0030" not in client.get(path, params).content
    t.manager.user_permissions.add(permission())
    client.force_login(t.supervisor)
    page = client.get(path, {"action": "result.submitted"})
    decide(t)
    refused = client.post(page.context["review_url"], decision(page))
    assert refused.context["review"] is None
    assert b"Decision not saved" in refused.content and b"Checked source" in refused.content
    assert not t.study.history_reviews.exists()
    for params in [{}, {"download": 1}]:
        response = client.get(path, params)
        assert b"70.0030" not in response.content and b"Synthetic hold" not in response.content
    decide(t, "grant", user=t.supervisor)
    assert b"70.0030" in client.get(path, {"download": 1}).content
    decide(t, "revoke", user=t.supervisor)
    assert b"70.0030" not in client.get(path, {"download": 1}).content


@pytest.mark.requirement("REV-007")
def test_revocation_invalidates_review_even_when_other_changes_remain(closeout_received, client):
    t = closeout_received
    t.manager.user_permissions.add(permission())
    decide(t)
    decide(t, "grant", user=t.supervisor)
    client.force_login(t.supervisor)
    page = client.get(url(t))
    assert b"64.0900" in page.content
    data = decision(page)

    decide(t, "revoke", user=t.supervisor)
    refused = client.post(page.context["review_url"], data)
    assert refused.context["stale"] and refused.context["review"] is None
    assert refused.context["changes"] and b"64.0900" not in refused.content
    assert not t.study.history_reviews.exists()
    assert not AuditEvent.objects.filter(action="study.history_reviewed").exists()

    current = client.get(url(t))
    assert client.post(current.context["review_url"], decision(current)).status_code == 302
    assert t.study.history_reviews.get().event_count == current.context["changes"].paginator.count


@pytest.mark.requirement("REV-010")
def test_audit_failure_rolls_back_history_review(closeout_received, client):
    t = closeout_received
    client.force_login(t.manager)
    page = client.get(url(t))
    data = decision(page, outcome="findings", reference="EX-23")
    with (
        patch("studies.history.record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(page.context["review_url"], data)
    assert not t.study.history_reviews.exists()
    assert client.post(page.context["review_url"], data).status_code == 302


@pytest.mark.requirement("REV-003", "REV-011", "REV-012")
def test_review_validation_replay_audit_and_append_only(closeout_received, client):
    t = closeout_received
    client.force_login(t.manager)
    page = client.get(url(t))
    path = page.context["review_url"]
    data = decision(page, outcome="findings")
    invalid = client.post(path, data)
    assert "reference" in invalid.context["review"].errors
    assert invalid.context["review"]["note"].value() == data["note"]
    assert "reference" in client.post(path, decision(page, reference="X")).context["review"].errors
    data.update(reference="EX-23")
    assert client.post(url(t, kind="specimen"), data).status_code == 200
    assert not t.study.history_reviews.exists()
    assert client.post(path, data).status_code == 302
    assert client.post(path, data).status_code == 200
    review = t.study.history_reviews.get()
    assert review.note == data["note"] and review.reference == "EX-23" and not review.filters
    assert review.event_count == page.context["changes"].paginator.count
    event = AuditEvent.objects.get(action="study.history_reviewed")
    assert event.study == t.study and event.actor == t.manager and event.object_id == str(review.pk)
    assert event.after == {"events": review.event_count, "outcome": "findings"}
    assert b"EX-23" in client.get(path).content
    with pytest.raises(DatabaseError), transaction.atomic():
        StudyHistoryReview.objects.update(note="changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        StudyHistoryReview.objects.all().delete()


@pytest.mark.requirement("REV-004")
def test_new_changes_and_closeout_invalidate_review(closeout_team, client):
    t = closeout_team
    client.force_login(t.manager)
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    page = client.get(url(t))
    path = page.context["review_url"]
    change(t.manager, Visit.objects.get(pk=t.visit.pk), Visit.Status.SCHEDULED)
    assert client.post(path, decision(page)).context["stale"]
    change(t.manager, Visit.objects.get(pk=t.visit.pk), Visit.Status.CANCELLED)
    latest = client.get(path)
    lock(t.manager, t.study)
    refused = client.post(path, decision(latest))
    assert refused.context["review"] is None
    assert b"Decision not saved" in refused.content and b"Checked source" in refused.content
    assert not t.study.history_reviews.exists()
    assert client.get(url(t, download=1))["Content-Type"].startswith("text/csv")


def test_invalid_filters_no_download_and_local_shift_boundaries(closeout_team, client):
    t = closeout_team
    client.force_login(t.manager)
    now = timezone.make_aware(datetime(2026, 7, 15, 8, 0))
    with patch("django.utils.timezone.now", return_value=now):
        change(t.manager, t.visit, Visit.Status.CANCELLED)
    day = now.date()
    period = dict(date_from=day, date_to=day)
    for params in [
        {"hours": "08:00-08:00"},
        {"hours": "no"},
        {"kind": "wrong"},
        {"action": "unknown"},
        {"date_to": day - timedelta(days=1)},
    ]:
        page = client.get(url(t, **(period | params), download=1))
        assert page.context["filters"].errors and "changes" not in page.context
    for hours, count in [
        ("08:00-16:00", 0),
        ("22:00-08:00", 1),
        ("09:00-17:00", 1),
        ("23:00-09:00", 0),
    ]:
        page = client.get(url(t, **period, hours=hours))
        assert len(page.context["changes"]) == count


@pytest.mark.requirement("REV-008")
def test_page_and_export_cover_the_same_selection(
    study, manager, client, django_assert_max_num_queries
):
    reasons = [f"Change {i}" for i in range(28)]
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                study=study,
                actor=manager,
                object_type="studies.study",
                object_id=str(study.pk),
                action="study.created",
                reason=reason,
            )
            for reason in reasons
        ]
    )
    client.force_login(manager)
    path = reverse("study-history", args=[study.pk])
    filters = {"action": "study.created"}
    with django_assert_max_num_queries(40):
        page = client.get(path, {**filters, "page": 2})
    rows = page.context["changes"]
    assert rows.number == 2
    download = client.get(page.context["download"])
    exported = list(csv.DictReader(StringIO(download.content.decode())))
    # The fixture also records the original study creation without a reason.
    assert len(exported) == rows.paginator.count == len(reasons) + 1
    assert {item["reason"] for item in exported} == {"", *reasons}
    assert {item["action"] for item in exported} == {"study.created"}
    snapshot = page.wsgi_request.GET["snapshot"]
    assert f"snapshot={snapshot}" in page.content.decode()
    first = client.get(path, {**filters, "page": 1, "snapshot": snapshot})
    assert first.context["review"]
    assert [item["reason"] for item in exported] == [
        row.reason for row in [*first.context["changes"], *rows]
    ]
    AuditEvent.objects.create(
        study=study,
        actor=manager,
        object_type="studies.study",
        object_id=str(study.pk),
        action="study.created",
    )
    stale = client.get(path, {**filters, "page": 1, "snapshot": snapshot})
    assert stale.context["stale"] and stale.context["review"] is None
    assert client.get(path, filters).context["review"]


def test_amendment_compares_with_reported_observation(closeout_received, client):
    from results import services

    t = closeout_received
    request_id = t.line.test_requests.get().pk
    repeat = services.request_repeat(
        actor=t.analyst, request_id=request_id, expected_revision=1, category="qc"
    )
    target = dict(actor=t.analyst, request_id=request_id, reason="Synthetic check", qc="pass")
    services.submit_result(**target, value="31", expected_revision=1, repeat_id=repeat.pk)
    services.review_result(
        actor=t.supervisor,
        request_id=request_id,
        expected_revision=2,
        decision="release",
        reported_id=t.release.pk,
        reason="Use first measurement",
    )
    services.submit_result(**target, value="31", expected_revision=2)
    client.force_login(t.supervisor)
    (row,) = client.get(url(t, shortcut="corrections")).context["changes"]
    assert "64.0900 AU" in row.old and "31 AU" in row.new


def test_linked_corrections_show_exact_history(closeout_received, client):
    from specimens.services import correct_arrival
    from studies.ranges import record_range

    from .test_ranges import limits

    t = closeout_received
    first = record_range(**limits(t))
    record_range(
        **limits(t, expected_version=1, replaces_id=first.pk, upper=None, reason="Check limits")
    )
    current = correct_arrival(
        actor=t.supervisor,
        specimen_id=t.line.pk,
        expected_revision=t.line.revision,
        temperature="outside",
        reason="Check transport",
    )
    client.force_login(t.manager)
    arrival, comparison = client.get(url(t, shortcut="corrections")).context["changes"]
    assert arrival.reason == "Check transport" and arrival.old != arrival.new
    assert "999999999999.000000000001" in comparison.old
    assert "999999999999.000000000001" not in comparison.new
    assert comparison.reason == "Check limits"

    correct_arrival(
        actor=t.supervisor,
        specimen_id=t.line.pk,
        expected_revision=current.revision,
        temperature="outside",
        logger_reference="LOG-07",
        reason="Correct logger",
    )
    page = client.get(url(t, shortcut="corrections"))
    latest = page.context["changes"][0]
    assert "LOG-07" in latest.new and "LOG-07" not in latest.old
    exported = next(csv.DictReader(StringIO(client.get(page.context["download"]).content.decode())))
    assert exported["after"] == latest.new and exported["before"] == latest.old
