"""An investigator reads only the releases assigned to this account and site."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from secrets import token_urlsafe
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import ClientSite, PortalAccess
from core import release_signing
from core.models import AccessCapacity, AccessRecord, AuditEvent, Lab
from results.acknowledgements import mark_seen
from results.alerts import record_notification
from results.models import CorrectionAcknowledgement
from results.services import decide_request, request_repeat, review_result, submit_result
from results.site_reports import issue
from results.site_results import outstanding_corrections, unseen_corrections
from results.tests.factories import release_result, worker
from results.tests.test_masking import masking_decisions
from results.tests.test_ranges import limits, main
from specimens.tests.factories import make_specimen
from studies.models import StudyActivity, StudyCloseout
from studies.ranges import record_alert_limit
from studies.site_results import set_recipient, set_visibility
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


def test_signed_release_on_all_three_pages_and_access_records(client, recipient):
    team = recipient
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Require signatures"
    )
    password = token_urlsafe(20)
    team.reviewer.first_name = "Example Reader"
    team.reviewer.set_password(password)
    team.reviewer.save()
    limits(team)
    result = submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="4.0100",
        qc="pass",
        reason="Private note",
        expected_revision=0,
    )
    review_result(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        decision="release",
        expected_revision=1,
        confirm_password=password,
    )
    assert team.list_url in client.get(reverse("portal:home")).content.decode()
    for url, target in (
        (team.list_url, team.grant),
        (team.visit_url, team.visit),
        (team.detail_url, team.numeric),
    ):
        page = client.get(url)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        text = main(page).decode()
        for expected in (
            "4.0100 AU",
            "High",
            "1.00 – 3.40",
            "Example Reader",
            "Approved",
            "Revision",
        ):
            assert expected in text
        assert "Private" not in text and password not in text
        records = AccessRecord.objects.filter(
            request_ref=page["X-Request-ID"], account=team.account, capacity=AccessCapacity.CLIENT
        )
        assert records.filter(
            object_type=target._meta.label_lower, object_id=str(target.pk)
        ).exists()
    assert records.filter(object_type="results.result", object_id=str(result.pk)).exists()


@pytest.mark.requirement("SIT-001")
def test_recipient_sees_only_named_site_and_selected_test_on_shared_container(client, recipient):
    team = recipient
    release_result(team.numeric, team.analyst, team.reviewer)
    release_result(team.text, team.analyst, team.reviewer, value="Other test")
    another_site = ClientSite.objects.create(client=team.account.client, name="Other site")
    other = make_visit(site=another_site, study=team.study)
    row = make_specimen(other).test_requests.get(requirement__test_code="MX1")
    release_result(row, team.analyst, team.reviewer, value="77.007")
    for url in (team.list_url, team.visit_url, team.detail_url):
        page = client.get(url)
        assert b"3.40 AU" in main(page) and b"Other test" not in page.content
        assert b"77.007" not in page.content and other.participant.code.encode() not in main(page)
    assert b"77.007" not in main(client.get(reverse("portal-visit", args=[other.pk])))
    assert not client.get(team.list_url, {"participant": other.participant.pk}).context["page_obj"]
    reads = AccessRecord.objects.count()
    for request in (row, team.text):
        assert client.get(reverse("portal-result", args=[request.pk])).status_code == 404
    assert AccessRecord.objects.count() == reads
    set_recipient(
        actor=team.supervisor,
        study_id=team.study.pk,
        user_id=team.account.pk,
        study_site_id=team.recipient.study_site_id,
        granted=False,
        expected_revision=team.recipient.pk,
        reason="End access",
    )
    visit = client.get(team.visit_url)
    assert team.list_url not in visit.content.decode() and b"3.40 AU" not in visit.content
    assert client.get(team.list_url).status_code == client.get(team.detail_url).status_code == 404
    client.force_login(team.supervisor)
    assert client.get(team.list_url).status_code == client.get(team.detail_url).status_code == 403


def test_filtered_list_links_and_closed_request(client, recipient):
    team = recipient
    release = release_result(team.numeric, team.analyst, team.reviewer)
    set_visibility(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX2",
        shown=True,
        reason="Release selected codes",
        expected_revision=team.visibility.pk,
    )
    decide_request(
        actor=team.reviewer,
        request_id=team.coded.pk,
        expected_revision=0,
        expected_sequence=0,
        action="close",
        reason="Private decision",
    )
    closed = reverse("portal-result", args=[team.coded.pk])
    for url in (team.list_url, team.visit_url, closed):
        page = client.get(url)
        assert b"No result reported" in main(page) and b"Private" not in page.content
    day = timezone.localdate(release.released_at)
    filters = {
        "participant": team.visit.participant_id,
        "visit": team.visit.plan_id,
        "released_from": day,
        "released_to": day,
    }
    page = client.get(team.list_url, filters)
    assert list(page.context["page_obj"]) == [team.numeric]
    assert team.detail_url in main(page).decode()
    assert all(
        team.visit.participant.code not in link
        for link in re.findall('href="([^"]+)"', main(page).decode())
    )
    assert not client.get(team.list_url, {"released_from": day + timedelta(days=1)}).context[
        "page_obj"
    ]
    invalid = client.get(team.list_url, filters | {"released_to": day - timedelta(days=1)})
    assert not invalid.context["page_obj"] and b"These filters cannot be applied" in main(invalid)
    detail = client.get(team.detail_url, {"list": "q=MX1&unknown=discard"})
    assert detail.context["list_url"] == f"{team.list_url}?q=MX1"


def test_result_page_batches_details_and_choices(recipient, client, django_assert_max_num_queries):
    team = recipient
    for _ in range(26):
        visit = make_visit(study=team.study, site=team.visit.participant.site)
        row = make_specimen(visit).test_requests.get(requirement__test_code="MX1")
        release_result(row, team.analyst, team.reviewer)
    with django_assert_max_num_queries(36):
        rows = client.get(team.list_url).context["page_obj"]
    assert len(rows) == 25 and rows.paginator.count == 26


@pytest.mark.parametrize("loss", ["grant", "link"])
def test_site_scope_is_rechecked_before_opening_any_result(client, recipient, loss):
    team = recipient
    release_result(team.numeric, team.analyst, team.reviewer)
    if loss == "grant":
        team.grant.ends_at = timezone.now() - timedelta(days=1)
        team.grant.save()
    else:
        team.study.study_sites.update(is_active=False)
    assert team.list_url not in client.get(reverse("portal:home")).content.decode()
    for url in (team.list_url, team.visit_url, team.detail_url):
        assert client.get(url).status_code == 404
    assert not AccessRecord.objects.exists()


@pytest.mark.parametrize("state", ["hold", "pending", "return"])
@pytest.mark.requirement("SIT-002")
def test_no_unreleased_value_or_reason_reaches_the_site(client, recipient, state):
    team = recipient
    submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="92.100",
        expected_revision=0,
        qc="hold" if state == "hold" else "pass",
        reason="Private evidence",
    )
    if state == "return":
        review_result(
            actor=team.reviewer,
            request_id=team.numeric.pk,
            decision="return",
            expected_revision=1,
            reason="Private concern",
        )
    assert b"No results to show" in main(client.get(team.list_url))
    assert client.get(team.detail_url).status_code == 404
    for url in (team.list_url, team.visit_url):
        page = client.get(url)
        assert b"92.100" not in page.content and b"Private" not in page.content
        assert team.detail_url not in page.content.decode()


@pytest.mark.requirement("ALT-007")
@pytest.mark.parametrize("report_alert", [True, False])
def test_alert_follows_only_the_reported_observation(client, recipient, report_alert):
    team = recipient
    record_alert_limit(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        unit="AU",
        effective_on=timezone.localdate(team.specimen.received_at),
        source="laboratory",
        lower=None,
        upper=Decimal("4.00"),
        expected_version=0,
        reason="Private limits",
    )
    entry = dict(actor=team.analyst, request_id=team.numeric.pk)
    alert = submit_result(**entry, value="4.01", qc="pass", expected_revision=0)
    notification = dict(actor=team.reviewer, result_id=alert.pk)
    when = timezone.now()
    record_notification(
        **notification,
        expected_version=0,
        notified=True,
        contact_role="Private role",
        channel="telephone",
        notified_at=when,
        read_back=True,
        note="Private details",
    )
    for url in (team.list_url, team.visit_url):
        text = main(client.get(url))
        assert b"Alert value" not in text and b"Telephone" not in text and b"4.01 AU" not in text
    assert client.get(team.detail_url).status_code == 404

    repeat = request_repeat(**entry, expected_revision=1, category="qc")
    second = submit_result(
        **entry, repeat_id=repeat.pk, value="3.40", qc="pass", expected_revision=1, reason="Repeat"
    )
    review_result(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        decision="release",
        expected_revision=2,
        reported_id=alert.pk if report_alert else second.pk,
        reason="Private decision",
    )
    for url in (team.list_url, team.detail_url, team.visit_url):
        text = main(client.get(url))
        assert (b"4.01 AU" in text) == report_alert
        assert (b"Alert value" in text) == report_alert
        assert b"Private" not in text
        if url == team.visit_url:
            assert (b"Telephone" in text) == report_alert
            assert (b"Site notified" in text) == report_alert
            if report_alert:
                assert timezone.localtime(when).strftime("%Y-%m-%d %H:%M %Z").encode() in text
    Lab.objects.create(name="Example Laboratory")
    report = issue(actor=team.account, visit_id=team.visit.pk, cumulative=False)
    assert (b"Alert value" in report.content) == report_alert
    assert (b"4.01" in report.content) == report_alert
    assert b"Private" not in report.content and b"Telephone" not in report.content
    if not report_alert:
        return

    record_notification(
        **notification,
        expected_version=1,
        notified=False,
        reason="Private reason",
        correction_reason="Private correction",
    )
    visit = main(client.get(team.visit_url))
    assert b"Alert value" in visit and b"Private" not in visit
    assert b"Site notified" not in visit and b"Telephone" not in visit

    masking_decisions(team)()
    assert client.get(team.detail_url).status_code == 404
    for url in (team.list_url, team.visit_url):
        text = main(client.get(url))
        assert b"Alert value" not in text and b"4.01 AU" not in text


def corrected(team):
    release_result(team.numeric, team.analyst, team.reviewer)
    return release_result(
        team.numeric, team.analyst, team.reviewer, value="1.1100", reason="Private source"
    )


def seen_url(team, release):
    return reverse("portal-correction-seen", args=[team.numeric.pk, release.pk])


@pytest.mark.requirement("SIT-015")
def test_each_release_stays_until_seen_and_records_exact_history(client, recipient):
    team = recipient
    changed = corrected(team)
    latest = release_result(
        team.numeric, team.analyst, team.reviewer, value="4.200", reason="Private source"
    )
    home = reverse("portal:home")
    pending = client.get(home)
    assert [r.release_id for r in pending.context["corrections"]] == [latest.pk, changed.pk]
    assert AccessRecord.objects.filter(
        request_ref=pending["X-Request-ID"], account=team.account
    ).exists()
    assert b"4.200" not in pending.content
    assert client.get(seen_url(team, changed)).status_code == 405
    for url in (team.detail_url, team.visit_url, team.list_url):
        response = client.get(url)
        text = main(response)
        for expected in (b"Corrected", b"1.1100 AU", b"4.200 AU", b"Previous release"):
            assert expected in text
        assert b"Private" not in response.content
    assert b"3.40 AU" in main(client.get(team.detail_url))
    assert client.post(seen_url(team, changed)).status_code == 302
    seen = CorrectionAcknowledgement.objects.get()
    assert seen.release == changed and seen.user == team.account and seen.seen_at
    event = AuditEvent.objects.get(action="result.correction_seen")
    assert event.object_id == str(seen.pk) and event.actor == team.account
    assert event.after == {"release": changed.pk}
    assert client.post(seen_url(team, changed)).status_code == 404
    assert b"3.40 AU" not in main(client.get(team.detail_url))
    assert [r.release_id for r in unseen_corrections(team.account)] == [latest.pk]
    with pytest.raises(DatabaseError), transaction.atomic():
        CorrectionAcknowledgement.objects.update(release=latest)
    with pytest.raises(DatabaseError), transaction.atomic():
        seen.delete()
    assert client.post(seen_url(team, latest)).status_code == 302
    assert b"corrections-heading" not in main(client.get(home))
    assert b"Mark as seen" not in main(client.get(team.detail_url))
    assert not outstanding_corrections(team.supervisor, team.study.pk).exists()


def test_pending_and_returned_values_never_replace_the_previous_release(client, recipient):
    team = recipient
    first = release_result(team.numeric, team.analyst, team.reviewer)
    submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="92.100",
        qc="pass",
        expected_revision=1,
        reason="Private evidence",
    )
    assert client.post(seen_url(team, first)).status_code == 404
    for url in (team.list_url, team.visit_url, team.detail_url):
        page = client.get(url)
        assert b"Correction in progress" in main(page) and b"3.40 AU" in main(page)
        assert b"92.100" not in page.content and b"Private" not in page.content
    review_result(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        decision="return",
        expected_revision=2,
        reason="Private concern",
    )
    assert not unseen_corrections(team.account).exists()
    release_result(team.numeric, team.analyst, team.reviewer, value="2.003", reason="Rechecked")
    detail = main(client.get(team.detail_url))
    assert b"3.40 AU" in detail and b"2.003 AU" in detail and b"92.100" not in detail
    assert b"Correction in progress" not in detail


@pytest.mark.requirement("SIT-004")
def test_acknowledgement_is_personal_and_limited_to_current_recipients(client, recipient):
    team = recipient
    second = User.objects.create_user(
        "another", email="two@example.invalid", client=team.account.client
    )
    grant = PortalAccess.objects.create(user=second, client=team.account.client)
    grant.sites.add(team.visit.participant.site)
    set_recipient(
        actor=team.supervisor,
        study_id=team.study.pk,
        study_site_id=team.recipient.study_site_id,
        user_id=second.pk,
        granted=True,
        expected_revision=team.recipient.pk,
        reason="Cover",
    )
    changed = corrected(team)
    url = seen_url(team, changed)
    staff = reverse("study-site-results", args=[team.study.pk])
    client.force_login(team.supervisor)
    response = client.get(staff)
    assert {row.recipient_id for row in response.context["corrections"]} == {
        team.account.pk,
        second.pk,
    }
    assert b"1.1100" not in response.content
    assert client.post(url).status_code == 403
    client.force_login(team.analyst)
    assert client.get(staff).status_code == 403
    client.force_login(team.account)
    assert client.post(url).status_code == 302
    assert [r.recipient_id for r in outstanding_corrections(team.supervisor, team.study.pk)] == [
        second.pk
    ]
    client.force_login(second)
    assert b"corrections-heading" in main(client.get(reverse("portal:home")))
    grant.sites.clear()
    assert client.post(url).status_code == 404
    assert not outstanding_corrections(team.supervisor, team.study.pk).exists()
    assert CorrectionAcknowledgement.objects.count() == 1


@pytest.mark.requirement("SIT-016")
@pytest.mark.parametrize("loss", ["locked", "hidden", "different_client", "recipient", "link"])
def test_correction_rechecks_authorization_after_the_page_opens(client, recipient, loss):
    team = recipient
    changed = corrected(team)
    assert b"Mark as seen" in main(client.get(team.detail_url))
    if loss == "locked":
        StudyCloseout.objects.create(
            study=team.study,
            actor=team.supervisor,
            revision=1,
            locked=True,
            checklist={},
            reason="Close study",
        )
    elif loss == "hidden":
        set_visibility(
            actor=team.supervisor,
            study_id=team.study.pk,
            test_code="MX1",
            shown=False,
            expected_revision=team.visibility.pk,
            reason="Restrict",
        )
    elif loss == "different_client":
        other = make_visit(code="OTHER")
        account = User.objects.create_user(
            "elsewhere", email="other@example.invalid", client=other.participant.site.client
        )
        PortalAccess.objects.create(user=account, client=account.client, whole_organization=True)
        client.force_login(account)
    elif loss == "recipient":
        set_recipient(
            actor=team.supervisor,
            study_id=team.study.pk,
            user_id=team.account.pk,
            study_site_id=team.recipient.study_site_id,
            granted=False,
            expected_revision=team.recipient.pk,
            reason="End assignment",
        )
    else:
        team.study.study_sites.update(is_active=False)
    response = client.post(seen_url(team, changed))
    if loss == "locked":
        assert response.status_code == 302
        detail = main(client.get(team.detail_url))
        assert b"Study locked" in detail and b"Mark as seen" not in detail
    else:
        assert response.status_code == 404 and client.get(team.detail_url).status_code == 404
        assert b"corrections-heading" not in main(client.get(reverse("portal:home")))
    assert not CorrectionAcknowledgement.objects.exists()
    assert not AuditEvent.objects.filter(action="result.correction_seen").exists()


@pytest.mark.requirement("SIT-017")
def test_earlier_unsigned_value_stays_hidden_under_signing_rule(client, recipient):
    team = recipient
    release_result(team.numeric, team.analyst, team.reviewer)
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Require signatures"
    )
    password = token_urlsafe(20)
    team.reviewer.set_password(password)
    team.reviewer.save()
    changed = submit_result(
        actor=team.analyst,
        request_id=team.numeric.pk,
        value="8.000",
        qc="pass",
        reason="Corrected",
        expected_revision=1,
    )
    review_result(
        actor=team.reviewer,
        request_id=team.numeric.pk,
        decision="release",
        expected_revision=2,
        confirm_password=password,
    )
    for url in (team.detail_url, team.list_url, team.visit_url):
        page = main(client.get(url))
        assert b"8.000 AU" in page and b"3.40 AU" not in page
    assert not unseen_corrections(team.account).exists()
    assert client.post(seen_url(team, changed)).status_code == 404


@pytest.mark.requirement("SIT-019")
@pytest.mark.django_db(transaction=True)
def test_concurrent_tabs_record_one_acknowledgement(recipient):
    team = recipient
    release = corrected(team)
    start = Barrier(2)

    def attempt():
        try:
            start.wait(timeout=10)
            mark_seen(actor=team.account, request_id=team.numeric.pk, release_id=release.pk)
            return True
        except PermissionDenied:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        assert sum(f.result(timeout=20) for f in futures) == 1
    assert CorrectionAcknowledgement.objects.count() == 1
    assert AuditEvent.objects.filter(action="result.correction_seen").count() == 1


@pytest.mark.requirement("SIT-018")
def test_invalid_current_signature_also_blocks_earlier_notices(client, recipient, monkeypatch):
    from results import signatures

    team = recipient
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Require signatures"
    )
    password = token_urlsafe(20)
    team.reviewer.set_password(password)
    team.reviewer.save()
    releases = []
    for revision, value in enumerate(("1.00", "2.00", "3.00"), 1):
        releases.append(
            submit_result(
                actor=team.analyst,
                request_id=team.numeric.pk,
                value=value,
                qc="pass",
                expected_revision=revision - 1,
                reason="Rechecked",
            )
        )
        review_result(
            actor=team.reviewer,
            request_id=team.numeric.pk,
            decision="release",
            expected_revision=revision,
            confirm_password=password,
        )
    home = reverse("portal:home")
    assert len(client.get(home).context["corrections"]) == 2
    matches = signatures.matches
    monkeypatch.setattr(
        signatures,
        "matches",
        lambda row, review, signature: (
            review.result_id != releases[-1].pk and matches(row, review, signature)
        ),
    )
    assert client.get(team.detail_url).status_code == 404
    assert client.get(home).context["corrections"].paginator.count == 0
    assert client.post(seen_url(team, releases[1])).status_code == 404
    client.force_login(team.supervisor)
    assert not client.get(reverse("study-site-results", args=[team.study.pk])).context[
        "corrections"
    ]


@pytest.mark.requirement("SIT-020")
def test_seen_and_audit_commit_together(recipient, monkeypatch):
    team = recipient
    release = corrected(team)
    activity = StudyActivity.objects.get(study=team.study)
    revision = activity.revision

    def fail(**kwargs):
        assert kwargs["action"] == "result.correction_seen"
        raise RuntimeError("Audit failed")

    monkeypatch.setattr("results.acknowledgements.record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failed"):
        mark_seen(actor=team.account, request_id=team.numeric.pk, release_id=release.pk)
    activity.refresh_from_db()
    assert activity.revision == revision
    assert not CorrectionAcknowledgement.objects.exists()
    assert [row.release_id for row in unseen_corrections(team.account)] == [release.pk]


@pytest.mark.django_db(transaction=True)
def test_correction_queues_batch_each_page(client, recipient, django_assert_max_num_queries):
    team = recipient
    for _ in range(11):
        visit = make_visit(study=team.study, site=team.visit.participant.site)
        row = make_specimen(visit).test_requests.get(requirement__test_code="MX1")
        release_result(row, team.analyst, team.reviewer)
        release_result(row, team.analyst, team.reviewer, value="8.00", reason="Correction")
    home = reverse("portal:home")
    staff = reverse("study-site-results", args=[team.study.pk])
    # Include the first staff visit's preference write, both decision histories
    # and the fixed cost of loading correction releases and signatures.
    for user, url, limit in ((team.account, home, 35), (team.supervisor, staff, 51)):
        client.force_login(user)
        with django_assert_max_num_queries(limit):
            page = client.get(url).context["corrections"]
        assert len(page) == 10 and page.paginator.count == 11
        last = client.get(url, {"corrections": 2}).context["corrections"]
        assert len(last) == 1 and last[0].release_id not in {r.release_id for r in page}


def test_signature_drift_does_not_move_corrections_between_pages(
    client, recipient, monkeypatch, settings
):
    from results import signatures

    team = recipient
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Require signatures"
    )
    password = token_urlsafe(20)
    team.reviewer.set_password(password)
    team.reviewer.save()
    for revision in range(1, 15):
        submit_result(
            actor=team.analyst,
            request_id=team.numeric.pk,
            value=str(revision),
            qc="pass",
            expected_revision=revision - 1,
            reason="Rechecked",
        )
        review_result(
            actor=team.reviewer,
            request_id=team.numeric.pk,
            decision="release",
            expected_revision=revision,
            confirm_password=password,
        )
    matches = signatures.matches
    monkeypatch.setattr(
        signatures,
        "matches",
        lambda row, review, signature: (
            review.result.revision != 10 and matches(row, review, signature)
        ),
    )
    for user, url in (
        (team.account, reverse("portal:home")),
        (team.supervisor, reverse("study-site-results", args=[team.study.pk])),
    ):
        client.force_login(user)
        pages = [client.get(url, {"corrections": n}).context["corrections"] for n in (1, 2)]
        assert [page.paginator.count for page in pages] == [11, 11]
        assert [row.release_revision for page in pages for row in page] == [
            n for n in range(14, 1, -1) if n not in (11, 10)
        ]
