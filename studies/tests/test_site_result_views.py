"""Only scoped managers see or change site result settings and their history."""

from datetime import timedelta
from secrets import token_urlsafe

import pytest
from django.urls import reverse

from accounts import grant_ends
from core.models import AccessKind, AccessRecord
from studies.models import SiteRecipientDecision, SiteTestDecision, Visit
from studies.tests.closeout_helpers import lock
from studies.tests.factories import make_visit
from studies.tests.test_visit_status import change


@pytest.fixture
def setup(closeout_team, client):
    t = closeout_team
    t.path = reverse("study-site-results", args=[t.study.pk])
    t.detail = reverse("study-detail", args=[t.study.pk])
    t.link = t.study.study_sites.get()
    t.show = reverse(
        "study-site-results-show", args=[t.study.pk, t.visit.requirements().first().pk]
    )
    t.add = reverse("study-site-results-add", args=[t.study.pk, t.link.pk, t.portal.pk])
    t.remove = reverse("study-site-results-remove", args=[t.study.pk, t.link.pk, t.portal.pk])
    client.force_login(t.manager)
    return t


def proposed(client, path):
    response = client.get(path, headers={"X-VR-Form": "1"})
    assert response.status_code == 200 and b"data-vr-form-page" in response.content
    return {"token": response.context["form"]["token"].value(), "reason": "Schedule approved"}


@pytest.mark.requirement("SIT-026")
def test_manage_results_keep_history_and_restrict_after_closeout(setup, client):
    t = setup
    assert t.path in client.get(t.detail).content.decode()
    first = client.get(t.path)
    assert t.show in first.content.decode() and t.add in first.content.decode()
    assert t.remove not in first.content.decode()
    assert set(
        AccessRecord.objects.filter(request_ref=first["X-Request-ID"]).values_list(
            "kind", flat=True
        )
    ) == {AccessKind.RECORD, AccessKind.HISTORY}
    assert client.post(t.show, proposed(client, t.show)).url == t.path
    hide = reverse("study-site-results-hide", args=[t.study.pk, SiteTestDecision.objects.get().pk])
    last_day = grant_ends.later_today() + timedelta(days=1)
    details = proposed(client, t.add)
    invalid = client.post(t.add, {**details, "last_day": grant_ends.today() - timedelta(days=1)})
    assert "last_day" in invalid.context["form"].errors
    assert details["reason"] in invalid.content.decode()
    assert client.post(t.add, {**details, "last_day": last_day}).url == t.path
    assert SiteRecipientDecision.objects.get().last_day == last_day
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    lock(t.manager, t.study)
    client.force_login(t.supervisor)
    page = client.get(t.path)
    assert t.remove in page.content.decode() and hide in page.content.decode()
    assert t.add not in page.content.decode() and t.show not in page.content.decode()
    assert page.context["published"] is page.context["eligible"] is None
    assert client.post(hide, proposed(client, hide)).url == t.path
    assert client.post(t.remove, proposed(client, t.remove)).url == t.path
    last = client.get(t.path)
    assert not last.context["visible"] and not last.context["recipients"]
    assert len(last.context["history"]) == 4
    assert last.content.count(b"Schedule approved") == 4
    assert last_day.isoformat() in last.content.decode()
    assert b"Schedule approved" not in client.get(t.detail).content


@pytest.mark.requirement("SIT-023")
def test_settings_require_study_scope_management_role_and_matching_site(setup, staff, client):
    t = setup
    other = make_visit(t.manager, code="DISTINCT")
    foreign = other.participant.study
    for route, target in [
        ("show", [other.requirements().first().pk]),
        ("add", [foreign.study_sites.get().pk, t.portal.pk]),
        ("add", [t.link.pk, t.analyst.pk]),
    ]:
        path = reverse(f"study-site-results-{route}", args=[t.study.pk, *target])
        assert client.get(path).status_code == 404
    approved = proposed(client, t.add)
    for user, status in [
        (t.portal, 403),
        (t.analyst, 403),
        (staff("unassigned", "supervisor"), 404),
    ]:
        client.force_login(user)
        assert t.path not in client.get(t.detail).content.decode()
        for path in (t.path, t.add, t.remove, t.show):
            assert client.get(path).status_code == status
        assert client.post(t.add, approved).status_code == status
    assert not SiteRecipientDecision.objects.exists()


@pytest.mark.requirement("SIT-025")
def test_target_and_settings_bound_to_confirmation(setup, client):
    t = setup
    proposal = proposed(client, t.add)
    assert "reason" in client.post(t.add, {**proposal, "reason": " "}).context["form"].errors
    assert b"Decision not saved" in client.post(t.show, proposal).content
    assert client.post(t.show, proposed(client, t.show)).url == t.path
    stale = client.post(t.add, proposal)
    assert b"Decision not saved" in stale.content and b'name="token"' not in stale.content
    assert proposal["reason"] in stale.content.decode()
    assert not SiteRecipientDecision.objects.exists()


@pytest.mark.confirmation
def test_confirm_before_granting_access(setup, client):
    t = setup
    password = token_urlsafe(30)
    t.manager.set_password(password)
    t.manager.save(update_fields=["password"])
    client.force_login(t.manager)
    proposal = proposed(client, t.add)
    denied = client.post(t.add, proposal)
    assert denied.context["form"].errors and not SiteRecipientDecision.objects.exists()
    assert client.post(t.add, {**proposal, "confirm_password": password}).url == t.path


def test_protection_hides_without_revealing_the_masking_explanation(setup, client):
    from studies.tests.test_masking import decide, permission

    t = setup
    assert client.post(t.show, proposed(client, t.show)).url == t.path
    t.supervisor.user_permissions.add(permission())
    decide(t, actor=t.supervisor)
    page = client.get(t.path)
    assert b"Test protected" in page.content and b"Review completed" not in page.content
    assert not page.context["visible"] and t.show not in page.content.decode()
    assert client.get(t.show).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_decisions_page_independently_without_per_row_queries(
    setup, client, django_assert_max_num_queries
):
    from accounts.models import User
    from clients.models import PortalAccess

    t = setup
    for n in range(12):
        actor = User.objects.create_user(
            f"observer{n}", f"observer{n}@example.invalid", client=t.site.client
        )
        PortalAccess.objects.create(user=actor, client=t.site.client, whole_organization=True)
        SiteRecipientDecision.objects.create(
            study_site=t.link,
            user=actor,
            actor=t.manager,
            revision=1,
            granted=True,
            reason="Study access",
        )
    with django_assert_max_num_queries(45):
        page = client.get(t.path, {"history": 2})
    assert page.context["history"].number == 2 and len(page.context["history"]) == 2
    assert len(page.context["recipients"]) == 10
    assert b"history=2&amp;recipients=2#recipients-heading" in page.content
