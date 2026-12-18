from django.urls import reverse

from accounts.models import User
from core.models import AccessKind, AccessRecord
from results.models import Result, ResultReview
from results.selectors import released_results
from results.services import submit_result
from results.tests.factories import release_result, worker
from specimens.tests.factories import make_specimen
from studies.models import StudyMember
from studies.tests.factories import make_visit


def url(team, action):
    return reverse(f"result-{action}", args=[team.specimen.pk])


def test_worklist_is_scoped_filterable_and_does_not_show_observations(team, client):
    release_result(team.specimen, team.analyst, team.reviewer, value="485.0033")
    make_specimen(make_visit(code="OTHER"), barcode="OTHER-001")
    second = make_specimen(
        team.visit, barcode="EX-456", requirement=team.visit.requirements().last()
    )
    client.force_login(team.analyst)
    response = client.get(reverse("result-list"))
    assert response.status_code == 200
    assert b"485.0033" not in response.content
    assert b"OTHER-001" not in response.content
    assert b"EX-123" in response.content and b"EX-456" in response.content
    assert not AccessRecord.objects.exists()
    for filters in ({"state": "released"}, {"q": "mx1"}, {"q": "x-123"}):
        page = client.get(reverse("result-list"), filters)
        assert b"EX-123" in page.content and b"EX-456" not in page.content
    page = client.get(reverse("result-list"), {"state": "new", "q": "trial-01"})
    [row] = page.context["page_obj"]
    assert row.specimen == second and row.requirement == second.requirement
    assert not client.get(reverse("result-list"), {"state": "unknown"}).context["page_obj"]


def test_views_check_roles_and_study_boundaries_before_disclosure(team, client):
    release_result(team.specimen, team.analyst, team.reviewer)
    outsider = worker("supervisor", "other")
    portal = User.objects.create_user(
        "site", "site@example.invalid", client=team.visit.participant.site.client
    )
    for user, expected in ((portal, 403), (team.manager, 403), (outsider, 404)):
        client.force_login(user)
        for action in ("detail", "entry", "review"):
            response = client.get(url(team, action))
            assert response.status_code == expected
            assert b"EX-123" not in response.content
    assert not AccessRecord.objects.exists()


def test_worklist_paginates_with_bounded_queries(team, client, django_assert_max_num_queries):
    for _ in range(27):
        make_specimen(make_visit(study=team.study))
    client.force_login(team.supervisor)
    with django_assert_max_num_queries(42):
        response = client.get(reverse("result-list"), {"sort": "-state"})
    assert len(response.context["page_obj"]) == 25
    assert response.context["page_obj"].paginator.count == 28


def test_result_action_entry_and_review_with_visible_history(team, client):
    client.force_login(team.analyst)
    page = client.get(url(team, "detail"), {"list": "state=new&dummy=99"})
    assert page.context["list_url"] == reverse("result-list", query={"state": "new"})
    assert url(team, "entry").encode() in page.content
    assert url(team, "review").encode() not in page.content
    entry_url = url(team, "entry")
    response = client.get(entry_url, HTTP_X_VR_FORM="1")
    assert response.status_code == 200 and b"EX-123" in response.content
    assert b"data-vr-keep" not in response.content
    values = {"expected_revision": 0, "value": "7.500", "qc": "hold"}
    page = client.post(entry_url, values)
    assert "reason" in page.context["form"].errors
    assert b"7.500" in page.content
    assert not Result.objects.exists()
    # Ignore changes to protocol facts from a crafted form.
    response = client.post(entry_url, {**values, "qc": "pass", "unit": "X", "test_code": "CHANGED"})
    assert response.url == url(team, "detail")
    assert client.get(url(team, "review")).status_code == 403
    client.force_login(team.reviewer)
    assert client.post(entry_url, values).status_code == 403
    response = client.get(url(team, "detail"))
    assert url(team, "review").encode() in response.content and b"7.500 AU" in response.content
    assert "no-store" in response["Cache-Control"]
    result = Result.objects.get()
    assert AccessRecord.objects.filter(
        account=team.reviewer,
        kind=AccessKind.RECORD,
        object_type="results.result",
        object_id=str(result.pk),
    ).exists()
    review_url = url(team, "review")
    response = client.post(review_url, {"decision": "return", "expected_revision": 1})
    assert "reason" in response.context["form"].errors
    assert not ResultReview.objects.exists()
    response = client.post(
        review_url, {"decision": "release", "expected_revision": 1}, HTTP_X_VR_FORM="1"
    )
    assert response.status_code == 204 and response["HX-Redirect"] == url(team, "detail")
    client.force_login(team.analyst)
    assert b">Amend result</a>" in client.get(url(team, "detail")).content
    response = client.post(
        entry_url,
        {"qc": "pass", "value": "7.501", "reason": "Checked source", "expected_revision": 1},
    )
    assert response.url == url(team, "detail")
    detail = client.get(response.url)
    assert b"Amendment pending" in detail.content
    assert b"7.500 AU" in detail.content and b"7.501 AU" in detail.content
    assert not released_results(team.manager).exists()
    client.force_login(team.reviewer)
    stale = client.post(review_url, {"decision": "release", "expected_revision": 1})
    assert b"This result changed" in stale.content
    assert ResultReview.objects.count() == 1
    StudyMember.objects.filter(user=team.reviewer).update(is_active=False)
    assert (
        client.post(review_url, {"decision": "release", "expected_revision": 2}).status_code == 404
    )


def test_supervisor_is_shown_why_self_review_is_unavailable(team, client):
    client.force_login(team.supervisor)
    submit_result(
        actor=team.supervisor,
        specimen_id=team.specimen.pk,
        value="3.1",
        qc="pass",
        expected_revision=0,
    )
    page = client.get(url(team, "detail"))
    assert b"Another person must review" in page.content
    assert url(team, "review").encode() not in page.content
    assert (
        client.post(
            url(team, "review"), {"decision": "release", "expected_revision": 1}
        ).status_code
        == 403
    )
    assert not ResultReview.objects.exists()


def test_oversized_manual_entry_and_review_show_the_entire_input(team, client):
    client.force_login(team.analyst)
    values = {
        "value": "-123456789012.1234567890123",
        "expected_revision": 0,
        "qc": "pass",
    }
    form = client.post(url(team, "entry"), values).context["form"]
    assert form.has_error("value", "max_length")
    assert values["value"] in str(form["value"])
    assert not Result.objects.exists()
    # A 13th fractional digit can also fit inside the overall character limit.
    values["value"] = "3.1234567890123"
    form = client.post(url(team, "entry"), values).context["form"]
    assert "12 after the decimal" in form.errors["value"][0]
    assert values["value"] in str(form["value"])
    assert not Result.objects.exists()

    client.post(url(team, "entry"), {**values, "value": "3.123456789012"})
    client.force_login(team.reviewer)
    decision = {"decision": "return", "expected_revision": 1, "reason": "q" * 501}
    form = client.post(url(team, "review"), decision).context["form"]
    assert form.has_error("reason", "max_length")
    assert "maxlength=" not in str(form["reason"]) and decision["reason"] in str(form["reason"])
    assert not ResultReview.objects.exists()
