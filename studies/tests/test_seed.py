from datetime import timedelta

import pytest
from django.core.management import call_command

from accounts.grant_ends import later_today
from accounts.models import User
from core import seeding
from studies.models import Participant, Study, Visit
from studies.permissions import portal_visits, staff_studies
from studies.selectors import visit_queue


@pytest.mark.django_db
def test_synthetic_schedules_are_only_seeded_once_on_a_fresh_lab(
    monkeypatch, django_assert_num_queries
):
    monkeypatch.setenv("DEMO_PASSWORD", "example-demo-test-only")
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "studies", "specimens"))
    start_day = later_today()
    call_command("seed_demo", verbosity=0)
    assert list(Study.objects.values_list("code", flat=True)) == [
        "AURORA-01",
        "ORBIT-02",
        "ZENITH-03",
    ]
    assert Participant.objects.count() == 7
    follow_up = Visit.objects.get(participant__code="O-001", plan__day=2)
    assert start_day <= follow_up.scheduled_on <= later_today()
    assert follow_up.window_from <= follow_up.scheduled_on
    assert follow_up.window_to >= follow_up.scheduled_on + timedelta(days=1)
    assert not hasattr(follow_up, "shipment")
    assert Visit.objects.count() == 12
    assert set(Visit.objects.values_list("plan__protocol__number", flat=True)) == {1, 2}
    assert Study.objects.get(code="ORBIT-02").protocols.filter(published_at=None).count() == 1
    assert portal_visits(User.objects.get(username="demo_client")).count() == 8
    assert portal_visits(User.objects.get(username="demo_client_site")).count() == 3
    visible = staff_studies(User.objects.get(username="demo_study_manager"))
    with django_assert_num_queries(1):
        rows = list(visit_queue(visible))
        assert len(rows) == 12
        assert sum(row.expected for row in rows) == 24
        assert sum(row.received for row in rows) == 15
        assert sum(row.accepted for row in rows) == 14
        assert sum(row.open_count for row in rows) == 3
        assert sum(bool(row.open_count) for row in rows) == 2
        assert sum(row.dispatched and row.received < row.expected for row in rows) == 3
        assert sum(not row.dispatched for row in rows) == 2
        assert all(row.label and row.participant.site.client.name for row in rows)
    for role in [
        "study_manager",
        "analyst",
        "reviewer",
        "client_services",
        "supervisor",
        "data_manager",
        "admin",
    ]:
        assert staff_studies(User.objects.get(username=f"demo_{role}")).count() == 3
    assert not staff_studies(User.objects.get(username="demo_billing")).exists()
    call_command("seed_demo", verbosity=0)
    assert Visit.objects.count() == 12
