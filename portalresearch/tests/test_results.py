"""An investigator reads only the releases assigned to this account and site."""

import re
from datetime import timedelta
from secrets import token_urlsafe

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import ClientSite, PortalAccess
from core import release_signing
from core.models import AccessCapacity, AccessRecord
from results.services import decide_request, review_result, submit_result
from results.tests.factories import make_grouped_team, release_result, worker
from results.tests.test_ranges import limits, main
from specimens.tests.factories import make_specimen
from studies.site_results import set_recipient, set_visibility
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def recipient(client):
    team = make_grouped_team()
    site = team.visit.participant.site
    user = User.objects.create_user("reader", email="reader@example.invalid", client=site.client)
    team.account = user
    team.grant = PortalAccess.objects.create(user=user, client=site.client, whole_organization=True)
    team.recipient = set_recipient(
        actor=team.supervisor,
        study_id=team.study.pk,
        study_site_id=team.study.study_sites.get().pk,
        user_id=user.pk,
        granted=True,
        expected_revision=0,
        reason="Private assignment",
    )
    team.visibility = set_visibility(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        shown=True,
        reason="Private agreement",
        expected_revision=0,
    )
    client.force_login(user)
    team.list_url = reverse("portal-results")
    team.visit_url = reverse("portal-visit", args=[team.visit.pk])
    team.detail_url = reverse("portal-result", args=[team.numeric.pk])
    return team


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
        team.grant.ends_at = timezone.now() - timedelta(seconds=1)
        team.grant.save()
    else:
        team.study.study_sites.update(is_active=False)
    assert team.list_url not in client.get(reverse("portal:home")).content.decode()
    for url in (team.list_url, team.visit_url, team.detail_url):
        assert client.get(url).status_code == 404
    assert not AccessRecord.objects.exists()


@pytest.mark.parametrize("state", ["hold", "pending", "return"])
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
