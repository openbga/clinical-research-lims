"""The study index and the legacy ownership lookup must select the same history."""

import pytest
from django.core.exceptions import PermissionDenied

from core.models import AuditEvent
from results import services
from results.tests.factories import make_grouped_team, release_result
from studies.history_events import events, refine
from studies.models import Visit
from studies.tests.factories import make_visit

from .closeout_helpers import deliver, lock, reopen, sheet
from .test_masking import decide, permission
from .test_visit_status import change


def legacy_copy(event):
    # Simulate a writer still on the previous release, without updating history.
    return AuditEvent.objects.create(
        actor_id=event.actor_id,
        action=event.action,
        object_type=event.object_type,
        object_id=event.object_id,
        before=event.before,
        after=event.after,
    )


def test_legacy_and_new_changes_resolve_to_the_same_study(closeout_received, study):
    t = closeout_received
    deliver(t)
    lock(t.manager, t.study)
    reopen(t.supervisor, t.study, sheet(t.supervisor, t.study).token)
    change(t.manager, make_visit(study=t.study), Visit.Status.CANCELLED)
    assert not AuditEvent.objects.filter(study=None).exists()
    new = list(events(t.supervisor, t.study))
    assert {event.kind for event in new} == {
        "visit",
        "specimen",
        "discrepancy",
        "result",
        "review",
        "closeout",
        "transfer",
    }
    before = [legacy_copy(event) for event in new]
    for event in events(t.manager, study):
        legacy_copy(event)
    assert {event.kind for event in events(t.manager, study)} == {"study", "protocol"}
    selected = events(t.supervisor, t.study)
    assert set(selected) == set(new + before)
    assert all(event.study_id in (None, t.study.pk) for event in selected)
    assert refine(selected, t.study, "closeout", "reopenings").count() == 2
    assert refine(selected, t.study, "visit", "reopenings").count() == 0
    assert not refine(selected, t.study, shortcut="unknown").exists()


def test_ordinary_roles_and_current_masking_control_both_eras(closeout_received, staff):
    t = closeout_received
    deliver(t)
    for denied in [t.portal, t.analyst, staff("other", "supervisor")]:
        with pytest.raises(PermissionDenied):
            events(denied, t.study)
    for event in events(t.supervisor, t.study):
        legacy_copy(event)
    protected = ("result", "review", "request", "transfer")
    assert not events(t.manager, t.study).filter(kind__in=protected).exists()
    t.manager.user_permissions.add(permission())
    decide(t)
    assert (
        refine(events(t.manager, t.study), t.study, "masking").get().action
        == "study.test_protected"
    )
    for actor in [t.supervisor, staff("administrator", "admin")]:
        assert not events(actor, t.study).filter(kind__in=(*protected, "masking")).exists()
    decide(t, "grant", user=t.supervisor)
    visible = events(t.supervisor, t.study)
    assert (
        refine(visible, t.study, "result").count()
        == refine(visible, t.study, "review").count()
        == 2
    )
    assert refine(visible, t.study, "transfer").exists()
    assert not refine(visible, t.study, "masking").exists()
    decide(t, "revoke", user=t.supervisor)
    assert not events(t.supervisor, t.study).filter(kind__in=protected).exists()


@pytest.mark.django_db
def test_protection_applies_per_test_on_a_shared_container():
    t = make_grouped_team()
    t.supervisor.user_permissions.add(permission())
    hidden = release_result(t.numeric, t.analyst, t.reviewer)
    visible = release_result(t.coded, t.analyst, t.reviewer, value="007")
    services.request_repeat(
        actor=t.analyst, request_id=t.numeric.pk, expected_revision=1, category="qc"
    )
    decide(t, actor=t.supervisor)
    selected = events(t.supervisor, t.study)
    assert not refine(selected, t.study, "request").exists()
    results = selected.filter(kind__in=["result", "review"])
    assert {event.object_id for event in results} == {str(visible.pk)}
    assert hidden.pk != visible.pk


def test_corrections_exclude_the_first_entry_after_a_repeat(closeout_received):
    t = closeout_received
    request_id = t.line.test_requests.get().pk
    repeat = services.request_repeat(
        actor=t.analyst, request_id=request_id, expected_revision=1, category="qc"
    )
    target = dict(actor=t.analyst, request_id=request_id, reason="Synthetic check")
    services.submit_result(
        **target, value="31", qc="pass", expected_revision=1, repeat_id=repeat.pk
    )
    services.review_result(
        actor=t.supervisor,
        request_id=request_id,
        expected_revision=2,
        decision="return",
        reason="Check entry",
    )
    amendment = services.submit_result(**target, value="32", qc="hold", expected_revision=2)
    selected = events(t.supervisor, t.study)
    assert refine(selected, t.study, "request").get().action == "result.repeat_requested"
    assert refine(selected, t.study, "review", "returns").get().action == "result.returned"
    assert refine(selected, t.study, "result", "corrections").get().object_id == str(amendment.pk)
    assert refine(selected, t.study, shortcut="holds").get().object_id == str(amendment.pk)
