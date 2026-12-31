"""Assigning open discrepancies and keeping their ownership history."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import services
from studies.models import StudyMember
from studies.services import change_member

from .factories import manifest

pytestmark = pytest.mark.django_db


@pytest.fixture
def issue(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    item = visit.specimens.first()
    return services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, reason="Missing"
    )


@pytest.mark.requirement("REC-021")
def test_assignment_rechecks_receiving_role_and_study_access(
    client, issue, visit, receiver, account, site_user
):
    study = visit.participant.study
    supervisor = account("supervisor", "supervisor")
    reader = account("reader", "analyst")
    for member in (reader, supervisor):
        StudyMember.objects.create(study=study, user=member)
    url = reverse("discrepancy-assign", args=[issue.pk])
    client.force_login(receiver)
    assert client.get(url).status_code == 200
    values = dict(expected_revision=issue.revision, reason="handover")
    change_member(
        actor=supervisor,
        study_id=study.pk,
        user_id=receiver.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    assert client.post(url, {**values, "assignee": supervisor.pk}).status_code == 404
    for actor in (receiver, reader, site_user):
        with pytest.raises(PermissionDenied):
            services.assign_query(
                actor=actor, discrepancy_id=issue.pk, assignee=supervisor, **values
            )
    issue.refresh_from_db()
    assert issue.assigned_to is None and issue.revision == values["expected_revision"]
    assert not AuditEvent.objects.filter(action="discrepancy.assigned").exists()
    assigned = services.assign_query(
        actor=supervisor, discrepancy_id=issue.pk, assignee=supervisor, **values
    )
    assert assigned.assigned_to == supervisor


@pytest.mark.requirement("REC-023")
def test_assignment_requires_a_listed_reason_and_a_different_owner(issue, receiver):
    values = dict(actor=receiver, discrepancy_id=issue.pk, assignee=receiver)
    for invalid in ("", "other"):
        with pytest.raises(ValidationError, match="assignment reason"):
            services.assign_query(**values, expected_revision=issue.revision, reason=invalid)
    assigned = services.assign_query(**values, expected_revision=issue.revision, reason="follow_up")
    with pytest.raises(ValidationError, match="already assigned"):
        services.assign_query(**values, expected_revision=assigned.revision, reason="reassign")
    issue.refresh_from_db()
    assert issue.assigned_to == receiver and issue.revision == assigned.revision
    assert AuditEvent.objects.get(action="discrepancy.assigned").reason == "Follow up with the site"


@pytest.mark.requirement("REC-024")
@pytest.mark.parametrize("loss", ["assignment", "role", "account"])
def test_ineligible_owner_needs_reassignment_with_history(
    client, receiver, visit, account, issue, loss
):
    owner = account("former-owner", "supervisor")
    member = StudyMember.objects.create(study=visit.participant.study, user=owner)
    item = issue.specimen
    assigned = services.assign_query(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        assignee=owner,
        reason="follow_up",
    )
    client.force_login(receiver)
    queue = reverse("discrepancy-list", query={"state": "unassigned"})
    detail = reverse("specimen-detail", args=[item.pk])
    assert item.barcode.encode() not in client.get(queue).content

    if loss == "assignment":
        member.is_active = False
        member.save(update_fields=["is_active"])
    elif loss == "role":
        owner.groups.clear()
    else:
        owner.is_active = False
        owner.save(update_fields=["is_active"])

    for url in (queue, detail):
        page = client.get(url)
        assert page.status_code == 200
        assert item.barcode.encode() in page.content and b"former-owner" in page.content
        assert b"Needs reassignment" in page.content
    issue.refresh_from_db()
    assert issue.assigned_to == owner and issue.revision == assigned.revision
    form = client.get(reverse("discrepancy-assign", args=[issue.pk])).context["form"]
    assert not form.fields["assignee"].queryset.filter(pk=owner.pk).exists()
    services.assign_query(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        assignee=receiver,
        reason="reassign",
    )
    assert item.barcode.encode() not in client.get(queue).content
    page = client.get(detail)
    assert b"former-owner" in page.content
    assert b"Assigned to receiving" in page.content


@pytest.mark.requirement("REC-026")
def test_reassignment_can_be_retried_after_audit_failure(
    issue, visit, receiver, account, monkeypatch
):
    owner = account("first-owner", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=owner)
    assigned = services.assign_query(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        assignee=owner,
        reason="follow_up",
    )
    item = assigned.specimen
    item.refresh_from_db()
    revision = item.revision
    events = AuditEvent.objects.filter(action="discrepancy.assigned")
    original = events.get()
    change = dict(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=assigned.revision,
        assignee=receiver,
        reason="handover",
    )
    record = services.record_event

    def interrupt(**event):
        record(**event)
        if event["action"] == "discrepancy.assigned":
            raise RuntimeError("Assignment audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Assignment audit failed"):
            services.assign_query(**change)
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.assigned_to == owner and issue.revision == assigned.revision
    assert item.revision == revision and events.get() == original

    services.assign_query(**change)
    issue.refresh_from_db()
    item.refresh_from_db()
    assert issue.assigned_to == receiver and issue.revision == assigned.revision + 1
    assert item.revision == revision + 1
    assert events.count() == 2
    event = events.exclude(pk=original.pk).get()
    assert event.actor == receiver and event.object_id == str(issue.pk)
    assert event.before == original.after == {"assigned_to": owner.pk}
    assert (
        event.after == {"assigned_to": receiver.pk} and event.reason == "Hand over responsibility"
    )
