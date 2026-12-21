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
from studies.models import Visit
from studies.scheduling import change_visit_status
from studies.services import change_site
from studies.tests.factories import make_visit


def change(actor, visit, status, reason="Confirmed by site"):
    return change_visit_status(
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
    restored = change(worker, stopped, Visit.Status.SCHEDULED, reason="Correction")
    assert restored.status == Visit.Status.SCHEDULED
    assert AuditEvent.objects.get(action="visit.restored").reason == "Correction"
    assert restored.plan_id == visit.plan_id and restored.scheduled_on == visit.scheduled_on
    send(worker, restored)
    with pytest.raises(ValidationError, match="specimen activity"):
        change(worker, restored, Visit.Status.CANCELLED)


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
