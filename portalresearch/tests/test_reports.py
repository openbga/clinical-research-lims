"""Site reports keep one exact copy per issue, with fresh authorization on every read."""

import csv
import hashlib
import io
from datetime import timedelta
from secrets import token_urlsafe

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import PortalAccess
from core import release_signing
from core.models import AccessKind, AccessRecord, AuditEvent, Lab
from results import site_reports
from results.models import SiteReport, SiteReportLine
from results.services import review_result, submit_result
from results.tests.factories import release_result, worker
from results.tests.test_masking import lock, masking_decisions
from results.tests.test_ranges import limits, main
from specimens.tests.factories import make_specimen
from studies.models import Protocol, StudyActivity
from studies.site_results import set_recipient, set_visibility
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(recipient):
    Lab.objects.create(name="Example Laboratory")
    team = recipient
    team.issue = reverse("portal-visit-report", args=[team.visit.pk])
    team.reports = reverse("portal-reports")
    team.staff = reverse("study-reports", args=[team.study.pk])
    return team


def issue(team):
    return site_reports.issue(actor=team.account, visit_id=team.visit.pk, cumulative=False)


@pytest.mark.requirement("SIT-006")
def test_frozen_report_matches_the_visible_release_and_names_each_superseded_copy(client, team):
    assert client.get(team.issue).status_code == 405
    assert client.post(team.issue).status_code == 404
    limits(team)
    first = release_result(team.numeric, team.analyst, team.reviewer, value="4.0100")
    release_result(team.text, team.analyst, team.reviewer, value="Hidden")
    pending = submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="2.370",
        qc="pass",
        reason="Private correction",
        expected_revision=1,
    )
    response = client.post(team.issue)
    report = SiteReport.objects.get()
    detail = reverse("portal-report", args=[report.pk])
    download = reverse("portal-report-download", args=[report.pk])
    assert response.url == detail
    assert report.recipient == team.account and report.visit == team.visit
    assert report.lines.get().release == first
    event = AuditEvent.objects.get(action="result.site_report_issued")
    assert event.actor == team.account and event.after["releases"] == [first.pk]
    original = client.get(download)
    assert b"2.370" not in original.content and b"Hidden" not in original.content
    assert b"Private" not in original.content and "no-store" in original["Cache-Control"]
    assert AccessRecord.objects.filter(
        account=team.account,
        request_ref=original["X-Request-ID"],
        kind=AccessKind.FILE,
        object_type="results.sitereport",
        object_id=str(report.pk),
    ).exists()
    assert hashlib.sha256(original.content).hexdigest() == report.sha256
    (line,) = csv.DictReader(io.StringIO(original.content.decode()))
    assert line["value"] == "4.0100" and line["unit"] == "AU"
    assert line["indicator"] == "High" and "1.00 – 3.40" in line["range"]
    assert b"Superseded" not in main(client.get(detail))
    cumulative = client.post(reverse("portal-cumulative-report", args=[team.visit.pk]))
    Lab.objects.update(name="New name")
    review_result(
        actor=team.reviewer, request_id=team.numeric.pk, decision="release", expected_revision=2
    )
    correction = main(client.get(team.detail_url))
    assert detail.encode() in correction and cumulative.url.encode() in correction
    for url in (team.reports, detail, cumulative.url):
        assert b"Superseded" in main(client.get(url))
    assert client.get(download).content == original.content
    old = main(client.get(detail))
    assert b"4.0100 AU" in old and b"Example Laboratory" in old and b"2.370" not in old
    new = issue(team)
    assert new.lines.get().release == pending
    assert b"2.370" in new.content and b"New name" in new.content
    client.force_login(team.manager)
    assert [r.superseded for r in client.get(team.staff).context["page_obj"]] == [False, True, True]
    copy = client.get(reverse("study-report-download", args=[team.study.pk, report.pk]))
    assert copy.content == original.content
    assert AccessRecord.objects.get(request_ref=copy["X-Request-ID"]).kind == AccessKind.FILE


@pytest.mark.requirement("SIT-008")
def test_personal_history_and_study_scope(client, team):
    release_result(team.numeric, team.analyst, team.reviewer)
    report = issue(team)
    second = User.objects.create_user(
        "second", email="other@example.invalid", client=team.account.client
    )
    PortalAccess.objects.create(user=second, client=second.client, whole_organization=True)
    set_recipient(
        actor=team.supervisor,
        study_id=team.study.pk,
        study_site_id=team.recipient.study_site_id,
        user_id=second.pk,
        granted=True,
        expected_revision=team.recipient.pk,
        reason="Cover",
    )
    client.force_login(second)
    assert not client.get(team.reports).context["page_obj"]
    assert client.get(reverse("portal-report", args=[report.pk])).status_code == 404
    assert client.get(reverse("portal-report-download", args=[report.pk])).status_code == 404
    # The other recipient can issue and download the same release in their own report.
    own = client.post(team.issue)
    copy = SiteReport.objects.get(recipient=second)
    assert own.url == reverse("portal-report", args=[copy.pk])
    assert copy.lines.get().release_id == report.lines.get().release_id
    assert client.get(reverse("portal-report-download", args=[copy.pk])).content == copy.content
    outsider = make_visit()
    account = User.objects.create_user(
        "elsewhere", email="outside@example.invalid", client=outsider.participant.site.client
    )
    PortalAccess.objects.create(user=account, client=account.client, whole_organization=True)
    client.force_login(account)
    assert client.post(team.issue).status_code == 404
    assert client.get(reverse("portal-report-download", args=[report.pk])).status_code == 404
    assert client.get(team.staff).status_code == 403
    client.force_login(worker("reviewer", "unassigned"))
    assert client.get(team.staff).status_code == 404
    assert client.get(reverse("study-report", args=[team.study.pk, report.pk])).status_code == 404
    assert client.post(team.issue).status_code == 403
    with pytest.raises(PermissionDenied):
        site_reports.issue(actor=team.supervisor, visit_id=team.visit.pk, cumulative=True)


@pytest.mark.parametrize("loss", ["grant", "recipient", "test", "signatures", "mask"])
def test_current_access_applies_to_old_files_and_new_issues(client, team, loss):
    release_result(team.numeric, team.analyst, team.reviewer)
    report = issue(team)
    if loss == "grant":
        team.grant.ends_at = timezone.now() - timedelta(days=1)
        team.grant.save()
    elif loss == "recipient":
        set_recipient(
            actor=team.supervisor,
            study_id=team.study.pk,
            study_site_id=team.recipient.study_site_id,
            user_id=team.account.pk,
            granted=False,
            expected_revision=team.recipient.pk,
            reason="End",
        )
    elif loss == "test":
        set_visibility(
            actor=team.supervisor,
            study_id=team.study.pk,
            test_code="MX1",
            shown=False,
            expected_revision=team.visibility.pk,
            reason="End",
        )
    elif loss == "mask":
        decide = masking_decisions(team)
        decide()
    else:
        release_signing.save_rule(
            actor=worker("admin"), enabled=True, expected_revision=0, reason="Signed only"
        )
    assert client.post(team.issue).status_code == 404
    assert client.get(reverse("portal-report", args=[report.pk])).status_code == 404
    assert client.get(reverse("portal-report-download", args=[report.pk])).status_code == 404
    assert not AccessRecord.objects.filter(object_type="results.sitereport").exists()
    client.force_login(team.analyst)
    url = reverse("study-report-download", args=[team.study.pk, report.pk])
    if loss == "mask":
        assert client.get(url).status_code == 404
        assert not client.get(team.staff).context["page_obj"]
        decide("grant")
    assert client.get(url).content == report.content


@pytest.mark.requirement("SIT-011")
def test_locked_read_only_and_immutable_history(client, team):
    release_result(team.numeric, team.analyst, team.reviewer)
    report = issue(team)
    lock(team)
    assert team.issue.encode() not in main(client.get(team.visit_url))
    assert client.post(team.issue).url == team.visit_url
    assert SiteReport.objects.count() == 1
    assert client.get(reverse("portal-report-download", args=[report.pk])).content == report.content
    with pytest.raises(DatabaseError), transaction.atomic():
        SiteReport.objects.update(sha256="x" * 64)
    with pytest.raises(DatabaseError), transaction.atomic():
        SiteReportLine.objects.all().delete()


@pytest.mark.requirement("SIT-012")
def test_report_rollback_and_unconfigured_laboratory(team, client, monkeypatch):
    release_result(team.numeric, team.analyst, team.reviewer)
    Lab.objects.update(name="")
    assert client.post(team.issue).url == team.visit_url
    assert not SiteReport.objects.exists()
    Lab.objects.update(name="=SUM(1,2)")

    activity = StudyActivity.objects.get(study=team.study)
    revision = activity.revision

    def fail(**kwargs):
        assert kwargs["action"] == "result.site_report_issued"
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(site_reports, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            issue(team)
    activity.refresh_from_db()
    assert activity.revision == revision
    assert not SiteReport.objects.exists() and not SiteReportLine.objects.exists()
    report = issue(team)
    assert b"\x27=SUM" in report.content
    assert site_reports.printable_rows(report.content)[0]["laboratory"] == "=SUM(1,2)"


@pytest.mark.parametrize(
    "scope",
    [
        pytest.param("cumulative", marks=pytest.mark.requirement("SIT-009")),
        pytest.param("visit", marks=pytest.mark.requirement("SIT-010")),
    ],
)
def test_report_scope_across_visits_and_participants(client, team, scope):
    participant = team.visit.participant
    first = release_result(team.numeric, team.analyst, team.reviewer, value="3.400")
    release_result(team.text, team.analyst, team.reviewer, value="Hidden")
    other = make_visit(study=team.study, site=participant.site)
    request = make_specimen(other).test_requests.get(requirement__test_code="MX1")
    release_result(request, team.analyst, team.reviewer, value="91.33")

    amendment = Protocol.objects.create(study=team.study, number=2, label="Version 2")
    plan = amendment.plans.create(day=2, name="Follow-up")
    plan.requirements.create(
        storage_condition="ambient", specimen_type="Matrix A", test_code="MX1", unit="AU"
    )
    amendment.published_at = timezone.now()
    amendment.published_by = team.supervisor
    amendment.save()
    follow_up = participant.visits.create(
        plan=plan, scheduled_on=plan.target_on(participant.reference_on)
    )
    second = release_result(make_specimen(follow_up), team.analyst, team.reviewer, value="5.10")

    target = follow_up if scope == "cumulative" else team.visit
    response = client.post(reverse(f"portal-{scope}-report", args=[target.pk]))
    report = SiteReport.objects.get()
    assert response.url == reverse("portal-report", args=[report.pk])
    assert report.participant == participant
    assert report.visit == (None if scope == "cumulative" else team.visit)
    expected_ids = [first.pk]
    expected_rows = [(scope, participant.code, "Baseline", "MX1", "3.400")]
    if scope == "cumulative":
        expected_ids.append(second.pk)
        expected_rows.append((scope, participant.code, "Follow-up", "MX1", "5.10"))
    assert sorted(report.lines.values_list("release_id", flat=True)) == expected_ids
    download = client.get(reverse("portal-report-download", args=[report.pk]))
    assert download.status_code == 200
    assert b"91.33" not in download.content and b"Hidden" not in download.content
    rows = csv.DictReader(io.StringIO(download.content.decode()))
    assert [
        (r["scope"], r["participant"], r["visit"], r["test"], r["value"]) for r in rows
    ] == expected_rows


def test_report_list_pages_without_row_queries(client, team, django_assert_max_num_queries):
    release_result(team.numeric, team.analyst, team.reviewer)
    site_reports.issue(actor=team.account, visit_id=team.visit.pk, cumulative=True)
    for _ in range(25):
        issue(team)
    with django_assert_max_num_queries(30):
        page = client.get(team.reports).context["page_obj"]
    assert len(page) == 25 and page.paginator.count == 26
    assert not client.get(team.reports, {"q": "unrelated"}).context["page_obj"]


@pytest.mark.requirement("SIT-014")
def test_later_signature_does_not_restore_access_to_an_unsigned_report(client, team, monkeypatch):
    release_result(team.numeric, team.analyst, team.reviewer)
    original = issue(team)
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Signed only"
    )
    password = token_urlsafe(20)
    team.reviewer.set_password(password)
    team.reviewer.save()
    submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="5.100",
        qc="pass",
        expected_revision=1,
        reason="Source check",
    )
    review_result(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        decision="release",
        expected_revision=2,
        confirm_password=password,
    )
    current = issue(team)
    assert list(client.get(team.reports).context["page_obj"]) == [current]
    assert b"Superseded reports" not in main(client.get(team.detail_url))
    assert client.get(reverse("portal-report", args=[original.pk])).status_code == 404
    assert client.get(reverse("portal-report", args=[current.pk])).status_code == 200
    monkeypatch.setattr("results.signatures.matches", lambda *args: False)
    assert not client.get(team.reports).context["page_obj"]
    assert client.get(reverse("portal-report-download", args=[current.pk])).status_code == 404


@pytest.mark.requirement("SIT-013")
@pytest.mark.django_db(transaction=True)
def test_issue_rechecks_visibility_after_waiting_for_a_study_change(team):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connection, connections

    release_result(team.numeric, team.analyst, team.reviewer)
    waiting = Event()

    def signal_lock(execute, sql, params, many, context):
        if 'FROM "studies_study"' in sql and "FOR UPDATE" in sql:
            waiting.set()
        return execute(sql, params, many, context)

    def attempt():
        try:
            with connection.execute_wrapper(signal_lock):
                issue(team)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            set_visibility(
                actor=team.supervisor,
                study_id=team.study.pk,
                test_code="MX1",
                shown=False,
                expected_revision=team.visibility.pk,
                reason="Withdraw sharing",
            )
            future = pool.submit(attempt)
            assert waiting.wait(timeout=10)
        with pytest.raises(PermissionDenied):
            future.result(timeout=10)
    assert not SiteReport.objects.exists()
    assert not AuditEvent.objects.filter(action="result.site_report_issued").exists()


@pytest.mark.requirement("SIT-007")
def test_hiding_one_test_blocks_the_entire_file_but_allows_a_new_copy(client, team):
    release_result(team.numeric, team.analyst, team.reviewer)
    release_result(team.coded, team.analyst, team.reviewer, value="007")
    visible = set_visibility(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX2",
        shown=True,
        expected_revision=team.visibility.pk,
        reason="Share both",
    )
    both = issue(team)
    assert both.lines.count() == 2 and b"007" in both.content
    set_visibility(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX2",
        shown=False,
        expected_revision=visible.pk,
        reason="Only numeric",
    )
    assert client.get(reverse("portal-report-download", args=[both.pk])).status_code == 404
    current = issue(team)
    assert current.lines.count() == 1 and b"MX2" not in current.content
    assert list(client.get(team.reports).context["page_obj"]) == [current]
