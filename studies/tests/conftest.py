from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess
from results import csv_entry
from results import services as results
from results.tests.factories import release_result
from specimens import services as receiving
from specimens.tests.factories import arrival, manifest
from studies.services import add_site, create_study
from studies.tests.factories import make_visit
from transfers import services as transfers
from transfers.layout import DEFAULT_HEADERS


@pytest.fixture
def staff(db):
    def create(username, *roles):
        user = User.objects.create_user(username, f"{username}@example.invalid")
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return create


@pytest.fixture
def manager(staff):
    return staff("lead", "study_manager")


@pytest.fixture
def study(manager):
    return create_study(
        actor=manager,
        code="TEST-73",
        title="Synthetic study",
        sponsor="Example Sponsor",
        label="1.0",
    )


@pytest.fixture
def site(study, manager):
    site = ClientSite.objects.create(
        client=Client.objects.create(name="Example Research Center"), name="East campus"
    )
    add_site(actor=manager, study_id=study.pk, site_id=site.pk, code="E1")
    return site


@pytest.fixture
def closeout_team(manager, staff):
    supervisor = staff("supervisor", "supervisor")
    analyst = staff("analyst", "analyst")
    visit = make_visit(manager, supervisor, analyst)
    study = visit.participant.study
    site = visit.participant.site
    portal = User.objects.create_user("site", "site@example.invalid", client=site.client)
    grant = PortalAccess.objects.create(user=portal, client=site.client)
    grant.sites.add(site)
    return SimpleNamespace(
        study=study,
        visit=visit,
        site=site,
        portal=portal,
        supervisor=supervisor,
        manager=manager,
        analyst=analyst,
        scope=dict(actor=supervisor, study_id=study.pk),
    )


@pytest.fixture
def closeout_received(closeout_team):
    t = closeout_team
    receiving.dispatch(actor=t.portal, **manifest(t.visit))
    first, second = t.visit.specimens.order_by("requirement_id")
    t.line = receiving.receive(actor=t.supervisor, **arrival(first))
    t.issue = receiving.mark_missing(
        actor=t.supervisor, specimen_id=second.pk, expected_revision=1, reason="Absent"
    )
    receiving.answer_query(actor=t.portal, discrepancy_id=t.issue.pk, answer="Checked at site")
    receiving.resolve_query(
        actor=t.supervisor, discrepancy_id=t.issue.pk, expected_revision=2, reason="Final absence"
    )
    t.file = csv_entry.HEADER + f"{t.line.barcode},MX1,AU,64.09,pass,\n".encode()
    _, t.preview = results.preview_import(**t.scope, content=t.file)
    t.release = release_result(t.line, t.analyst, t.supervisor, value="64.0900")
    t.mapping = dict(headers=DEFAULT_HEADERS, test_codes={"MX1": "A", "MX2": "B"}, reason="Agreed")
    transfers.save_specification(**t.scope, expected_version=0, **t.mapping)
    return t
