from types import SimpleNamespace

import pytest

from results.tests.factories import worker
from specimens.tests.factories import make_specimen
from studies.tests.factories import make_visit


@pytest.fixture
def team(db):
    analyst = worker("analyst")
    reviewer = worker("reviewer")
    manager = worker("data_manager")
    supervisor = worker("supervisor")
    visit = make_visit(analyst, reviewer, manager, supervisor)
    return SimpleNamespace(
        analyst=analyst,
        reviewer=reviewer,
        manager=manager,
        supervisor=supervisor,
        study=visit.participant.study,
        visit=visit,
        specimen=make_specimen(visit, barcode="EX-123"),
    )
