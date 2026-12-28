"""Staff may stop a scheduled visit up to the first actual specimen activity."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens.models import Shipment
from specimens.services import dispatch
from studies import protocols, scheduling
from studies.models import StudyActivity, Visit
from studies.services import change_member, change_site
from studies.tests.factories import make_visit
from studies.tests.test_scheduling import scheduled_plan


def change(actor, visit, status, reason="Confirmed by site"):
    return scheduling.change_visit_status(
        actor=actor,
        study_id=visit.participant.study_id,
        visit_id=visit.pk,
        status=status,
        expected_revision=visit.revision,
        reason=reason,
    )


def send(actor, visit):
    return dispatch(
        actor=actor,
        visit_id=visit.pk,
        reference="EXAMPLE",
        dispatched_at=timezone.now(),
        barcodes={r.pk: f"T-{r.pk}" for r in visit.requirements()},
    )


@pytest.mark.parametrize("status", [Visit.Status.MISSED, Visit.Status.CANCELLED])
@pytest.mark.requirement("STU-006", "STU-008")
def test_stopping_a_visit_prevents_dispatch_and_requires_accountable_restoration(staff, status):
    worker = staff("staff", "client_services")
    analyst = staff("read-only", "analyst")
    visit = make_visit(worker, analyst)
    with pytest.raises(PermissionDenied):
        change(analyst, visit, status)
    with pytest.raises(ValidationError, match="reason"):
        change(worker, visit, status, reason=" ")
    with pytest.raises(ValidationError, match="Choose Missed"):
        change(worker, visit, "other")
    stopped = change(worker, visit, status)
    with pytest.raises(ValidationError, match="Reload"):
        change(worker, visit, status)
    with pytest.raises(ValidationError, match="Restore"):
        change(worker, stopped, Visit.Status.MISSED)
    with pytest.raises(ValidationError, match="no longer scheduled"):
        send(worker, stopped)
    event = AuditEvent.objects.get(action=f"visit.{status}")
    assert event.actor == worker and event.occurred_at and event.reason == "Confirmed by site"
    assert event.before == {"status": "scheduled", "revision": 1}
    assert event.after == {"status": status, "revision": 2}
    with pytest.raises(ValidationError, match="reason"):
        change(worker, stopped, Visit.Status.SCHEDULED, reason=" ")
    restored = change(worker, stopped, Visit.Status.SCHEDULED, reason="Correction")
    assert restored.status == Visit.Status.SCHEDULED
    correction = AuditEvent.objects.get(action="visit.restored")
    assert correction.actor == worker and correction.reason == "Correction"
    assert correction.before == event.after
    assert correction.after == {"status": "scheduled", "revision": 3}
    assert restored.plan_id == visit.plan_id and restored.scheduled_on == visit.scheduled_on
    send(worker, restored)
    with pytest.raises(ValidationError, match="specimen activity"):
        change(worker, restored, Visit.Status.CANCELLED)


@pytest.mark.requirement("STU-006")
@pytest.mark.parametrize("status", Visit.Status.values)
def test_visit_status_rechecks_role_and_assignment(closeout_team, status):
    team = closeout_team
    visit = team.visit
    if status == Visit.Status.SCHEDULED:
        visit = change(team.supervisor, visit, Visit.Status.CANCELLED)
    change_member(
        actor=team.manager,
        study_id=team.study.pk,
        user_id=team.supervisor.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    events = AuditEvent.objects.filter(object_type="studies.visit")
    count = events.count()
    for actor in (team.supervisor, team.analyst, team.portal):
        with pytest.raises(PermissionDenied):
            change(actor, visit, status)
    assert events.count() == count
    assert change(team.manager, visit, status).status == status


@pytest.mark.requirement("STU-007")
def test_missed_visit_allowed_from_first_day_of_early_window(manager, study, site, monkeypatch):
    draft = study.protocols.get()
    scheduled_plan(manager, draft, day=2, name="Follow-up")
    scope = dict(actor=manager, study_id=study.pk, protocol_id=draft.pk)
    protocols.publish_protocol(**scope, expected_revision=draft.revision, reason="Approved")
    today = timezone.localdate()
    participant = scheduling.register_participant(
        **scope, site_id=site.pk, code="P-001", reference_on=today
    )
    visit = participant.visits.get()
    assert visit.window_from == today < visit.scheduled_on
    monkeypatch.setattr(timezone, "localdate", lambda: today - timedelta(days=1))
    with pytest.raises(ValidationError, match="window opens"):
        change(manager, visit, Visit.Status.MISSED)
    monkeypatch.setattr(timezone, "localdate", lambda: today)
    assert change(manager, visit, Visit.Status.MISSED).status == Visit.Status.MISSED


@pytest.mark.requirement("STU-007", "STU-009")
def test_can_cancel_before_window_opens_but_cannot_miss_or_restore_at_inactive_site(manager):
    visit = make_visit(manager, scheduled_on=timezone.localdate() + timedelta(days=3))
    with pytest.raises(ValidationError, match="window opens"):
        change(manager, visit, Visit.Status.MISSED)
    stopped = change(manager, visit, Visit.Status.CANCELLED)
    change_site(
        actor=manager,
        study_id=visit.participant.study_id,
        site_id=visit.participant.site_id,
        expected_revision=1,
        reason="Site closed",
    )
    with pytest.raises(ValidationError, match="active site"):
        change(manager, stopped, Visit.Status.SCHEDULED)
    stopped.refresh_from_db()
    assert stopped.status == Visit.Status.CANCELLED


@pytest.mark.requirement("STU-006")
def test_queue_filters_history_and_status_controls_use_the_same_scope(manager, client, staff):
    worker = staff("review", "reviewer")
    other = staff("other", "supervisor")
    stopped = make_visit(manager, worker)
    queued = make_visit(manager)
    dispatched = make_visit(manager, other, code="DISPATCHED-01")
    send(other, dispatched)
    detail = reverse("visit-detail", args=[stopped.pk])
    form = reverse("visit-status", args=[stopped.pk])
    queue = reverse("visit-list")
    client.force_login(other)
    assert client.get(form).status_code == 404
    client.force_login(worker)
    assert form not in client.get(detail).content.decode()
    assert client.get(form).status_code == 403
    client.force_login(manager)
    assert form in client.get(detail).content.decode()
    assert client.get(form).status_code == 200
    result = client.post(
        form,
        {"reason": "Site confirmed cancellation", "expected_revision": 1, "status": "cancelled"},
    )
    assert result.status_code == 302 and result.url == detail
    html = client.get(detail).content.decode()
    assert "Restore visit" in html and "Site confirmed cancellation" in html
    reconcile = reverse("reconcile-visit", args=[stopped.pk])
    assert reconcile not in html
    assert client.get(reverse("visit-status", args=[dispatched.pk])).status_code == 404
    for filters, visit in [
        ({"status": "cancelled"}, stopped),
        ({"status": "scheduled", "dispatch": "pending"}, queued),
        ({"dispatch": "declared"}, dispatched),
        ({"study": queued.participant.study_id, "status": "scheduled"}, queued),
    ]:
        assert list(client.get(queue, filters).context["page_obj"]) == [visit]
    result = client.post(
        form, {"reason": "Reinstated", "expected_revision": 2, "status": "scheduled"}
    )
    assert result.status_code == 302
    assert reconcile in client.get(detail).content.decode()


@pytest.mark.requirement("STU-012")
@pytest.mark.parametrize("status", Visit.Status.values)
def test_visit_status_can_be_retried_after_audit_failure(manager, status, monkeypatch):
    visit = make_visit(manager)
    if status == Visit.Status.SCHEDULED:
        visit = change(manager, visit, Visit.Status.MISSED)
    activity = StudyActivity.objects.filter(study_id=visit.participant.study_id)
    revision = activity.values_list("revision", flat=True).first()
    action = "visit.restored" if status == Visit.Status.SCHEDULED else f"visit.{status}"
    events = AuditEvent.objects.filter(action=action, object_id=str(visit.pk))
    record = scheduling.record_event

    def fail_after_insert(**kwargs):
        record(**kwargs)
        raise RuntimeError("Audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(scheduling, "record_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="Audit failed"):
            change(manager, visit, status)
    saved = Visit.objects.get(pk=visit.pk)
    assert (saved.status, saved.revision) == (visit.status, visit.revision)
    assert activity.values_list("revision", flat=True).first() == revision
    assert not events.exists()

    change(manager, visit, status)
    saved.refresh_from_db()
    assert (saved.status, saved.revision) == (status, visit.revision + 1)
    assert activity.get().revision == (revision or 0) + 1
    assert events.get().after == {"status": status, "revision": saved.revision}


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("STU-011")
def test_missed_and_cancelled_compete_for_one_visit_revision(manager, staff):
    supervisor = staff("supervisor", "supervisor")
    visit = make_visit(manager, supervisor)
    start = Barrier(2, timeout=10)

    def attempt(actor, status):
        try:
            start.wait()
            change(actor, visit, status)
        except ValidationError as error:
            assert "Reload" in str(error)
            return None
        else:
            return actor, status
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as threads:
        missed = threads.submit(attempt, manager, Visit.Status.MISSED)
        cancelled = threads.submit(attempt, supervisor, Visit.Status.CANCELLED)
    winners = [result for result in (missed.result(), cancelled.result()) if result]
    assert len(winners) == 1
    actor, status = winners[0]
    visit.refresh_from_db()
    assert (visit.status, visit.revision) == (status, 2)
    event = AuditEvent.objects.get(object_type="studies.visit", object_id=str(visit.pk))
    assert event.actor == actor and event.action == f"visit.{status}"
    assert event.after == {"status": status, "revision": 2}
    assert StudyActivity.objects.get(study_id=visit.participant.study_id).revision == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("STU-005")
def test_dispatch_and_cancellation_cannot_both_commit(staff):
    actor = staff("coordinator", "client_services")
    visit = make_visit(actor)
    start = Barrier(2, timeout=10)

    def attempt(operation):
        try:
            start.wait()
            operation(actor, visit)
        except ValidationError:
            return False
        else:
            return True
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as threads:
        dispatched, cancelled = threads.map(
            attempt, [send, lambda actor, visit: change(actor, visit, Visit.Status.CANCELLED)]
        )
    visit.refresh_from_db()
    assert dispatched != cancelled
    assert Shipment.objects.filter(visit=visit).exists() == dispatched
    assert (visit.status == Visit.Status.CANCELLED) == cancelled
