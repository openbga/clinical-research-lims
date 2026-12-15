"""Small synthetic schedules with two results and a separate data manager."""

from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from results.tests.factories import release_result
from specimens.tests.factories import make_specimen
from studies.tests.factories import make_visit
from transfers.layout import DEFAULT_HEADERS
from transfers.selectors import preview
from transfers.services import prepare, save_specification


def staff(role, name=None):
    user = User.objects.create_user(name or role, f"{name or role}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def team(db):
    manager, analyst, reviewer = staff("data_manager"), staff("analyst"), staff("reviewer")
    visit = make_visit(manager, analyst, reviewer)
    study = visit.participant.study
    first, second = (
        make_specimen(visit, requirement=item, barcode=f"EX-{item.test_code}")
        for item in visit.requirements()
    )
    return SimpleNamespace(
        manager=manager,
        analyst=analyst,
        reviewer=reviewer,
        visit=visit,
        study=study,
        first=first,
        second=second,
        scope=dict(actor=manager, study_id=study.pk),
    )


def configure(team, *, version=0, headers=DEFAULT_HEADERS, codes=None, reason="Agreed layout"):
    return save_specification(
        **team.scope,
        expected_version=version,
        headers=headers,
        test_codes={"MX1": "A1", "MX2": "A2"} if codes is None else codes,
        reason=reason,
    )


@pytest.fixture
def ready(team):
    team.spec = configure(team)
    team.released = release_result(team.first, team.analyst, team.reviewer, value="-0.3400")
    return team


@pytest.fixture
def prepared(ready):
    plan = preview(ready.manager, ready.study)
    ready.batch = prepare(**ready.scope, token=plan.token)
    return ready
