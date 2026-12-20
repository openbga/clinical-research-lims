"""A named recipient at one site, with one visible test on a shared container."""

import pytest
from django.urls import reverse

from accounts.models import User
from clients.models import PortalAccess
from results.tests.factories import make_grouped_team
from studies.site_results import set_recipient, set_visibility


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
