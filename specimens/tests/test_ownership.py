"""Unresolved work does not disappear when a member leaves the study team."""

import pytest
from django.urls import reverse

from specimens import services
from specimens.models import ASSIGNMENT_REASONS
from studies.models import StudyMember

from .factories import manifest


@pytest.mark.django_db
@pytest.mark.parametrize("loss", ["assignment", "role", "account"])
def test_ineligible_owner_needs_reassignment_with_history(client, receiver, visit, account, loss):
    owner = account("former-owner", "supervisor")
    member = StudyMember.objects.create(study=visit.participant.study, user=owner)
    services.dispatch(actor=receiver, **manifest(visit))
    item = visit.specimens.first()
    issue = services.mark_missing(
        actor=receiver, specimen_id=item.pk, expected_revision=item.revision, reason="Missing"
    )
    assigned = services.assign_query(
        actor=receiver,
        discrepancy_id=issue.pk,
        expected_revision=issue.revision,
        assignee=owner,
        reason=next(iter(ASSIGNMENT_REASONS)),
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
        reason=next(iter(ASSIGNMENT_REASONS)),
    )
    assert item.barcode.encode() not in client.get(queue).content
    page = client.get(detail)
    assert b"former-owner" in page.content
    assert b"Assigned to receiving" in page.content
