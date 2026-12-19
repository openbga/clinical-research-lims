"""The tour keeps each baseline visit on its own approved kit after amendment."""

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.models import User
from core import seeding
from kits.definitions import current_kit
from kits.models import KitDefinition
from studies.models import Visit


@pytest.mark.django_db
def test_baseline_kits_follow_the_published_plan(monkeypatch, client):
    monkeypatch.setenv("DEMO_PASSWORD", "example-demo-test-only")
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "kits"))
    call_command("seed_demo", verbosity=0)
    call_command("seed_demo", verbosity=0)
    assert KitDefinition.objects.count() == 2

    for participant, version in [("A-004", 1), ("A-005", 2)]:
        visit = Visit.objects.get(participant__code=participant, plan__day=1)
        kit = current_kit(visit.plan)
        assert kit.code == "AUR-BASE" and kit.version == version
        assert kit.lines.count() == 4
        assert set(
            kit.lines.filter(container__isnull=False).values_list("container_id", flat=True)
        ) == set(visit.requirements().values_list("pk", flat=True))
        assert set(
            kit.lines.filter(container__isnull=True).values_list("description", flat=True)
        ) == {"Requisition sheet", "Transport box"}

        url = reverse("portal-visit", args=[visit.pk])
        client.force_login(User.objects.get(username="demo_client_site"))
        response = client.get(url)
        assert response.status_code == 200
        page = strip_tags(response.content.decode())
        assert f"AUR-BASE · Version {version}" in page
        assert kit.agreement not in page and "Requisition sheet" not in page
        client.force_login(User.objects.get(username="demo_client"))
        assert client.get(url).status_code == 404

    follow_up = Visit.objects.get(participant__code="A-001", plan__day=2)
    response = client.get(reverse("portal-visit", args=[follow_up.pk]))
    assert response.status_code == 200 and b"AUR-BASE" not in response.content
