"""Custody transfers between receipt and storage."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import services
from specimens.models import CustodyEvent
from studies.models import StudyMember
from studies.services import change_member

from .factories import arrival, manifest

pytestmark = pytest.mark.django_db


@pytest.fixture
def declared(visit, receiver):
    services.dispatch(actor=receiver, **manifest(visit))
    return visit.specimens.first()


@pytest.fixture
def received(declared, receiver):
    return services.receive(actor=receiver, **arrival(declared))


def transfer(item):
    return dict(
        specimen_id=item.pk,
        expected_revision=item.revision,
        occurred_at=timezone.now(),
        location="Bench A",
    )


@pytest.mark.requirement("REC-033")
def test_transfer_rechecks_role_and_assignment(client, account, received, receiver, site_user):
    study = received.visit.participant.study
    supervisor = account("supervisor", "supervisor")
    reader = account("reader", "analyst")
    for user in (supervisor, reader):
        StudyMember.objects.create(study=study, user=user)
    entry = transfer(received)
    url = reverse("specimen-custody", args=[received.pk])
    client.force_login(receiver)
    assert client.get(url).status_code == 200
    change_member(
        actor=supervisor,
        study_id=study.pk,
        user_id=receiver.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    assert client.post(url, entry).status_code == 404
    client.force_login(reader)
    assert client.post(url, entry).status_code == 403
    for actor in (receiver, reader, site_user):
        with pytest.raises(PermissionDenied):
            services.record_custody(actor=actor, **entry)
    assert not received.custody_events.filter(kind=CustodyEvent.Kind.TRANSFER).exists()
    movement = services.record_custody(actor=supervisor, **entry)
    assert movement.recorded_by == supervisor


@pytest.mark.requirement("REC-034")
@pytest.mark.parametrize("missing", [False, True], ids=["in-transit", "missing"])
def test_no_transfer_before_receipt(declared, receiver, missing):
    if missing:
        services.mark_missing(
            actor=receiver,
            specimen_id=declared.pk,
            expected_revision=declared.revision,
            reason="Absent at receipt",
        )
        declared.refresh_from_db()
    entry = transfer(declared)
    with pytest.raises(ValidationError, match="held by the laboratory"):
        services.record_custody(actor=receiver, **entry)
    declared.refresh_from_db()
    assert declared.revision == entry["expected_revision"]
    assert declared.custody_events.get().kind == CustodyEvent.Kind.DISPATCH


@pytest.mark.requirement("REC-035")
def test_transfer_time_is_checked_against_the_last_move_and_now(received, receiver):
    first = transfer(received)
    first["occurred_at"] = received.received_at + timedelta(minutes=30)
    moved = services.record_custody(actor=receiver, **first)
    received.refresh_from_db()
    next_move = transfer(received)
    next_move["location"] = "Bench B"
    for instant, error in (
        (moved.occurred_at - timedelta(minutes=1), "precede"),
        (timezone.now() + timedelta(hours=1), "future"),
    ):
        next_move["occurred_at"] = instant
        with pytest.raises(ValidationError, match=error):
            services.record_custody(actor=receiver, **next_move)
    received.refresh_from_db()
    assert received.revision == next_move["expected_revision"]
    assert received.custody_events.last() == moved


@pytest.mark.requirement("REC-040")
def test_transfer_retry_after_audit_failure(received, receiver, monkeypatch):
    entry = transfer(received)
    history = list(received.custody_events.values_list("pk", "location"))
    audits = AuditEvent.objects.filter(action="custody.recorded")
    previous = set(audits.values_list("pk", flat=True))
    record = services.record_event

    def interrupt(**event):
        record(**event)
        if event["action"] == "custody.recorded":
            raise RuntimeError("Custody audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Custody audit failed"):
            services.record_custody(actor=receiver, **entry)
    received.refresh_from_db()
    assert received.revision == entry["expected_revision"]
    assert list(received.custody_events.values_list("pk", "location")) == history
    assert set(audits.values_list("pk", flat=True)) == previous

    services.record_custody(actor=receiver, **entry)
    received.refresh_from_db()
    assert received.revision == entry["expected_revision"] + 1
    moved = received.custody_events.get(kind=CustodyEvent.Kind.TRANSFER)
    assert moved.occurred_at == entry["occurred_at"] and moved.recorded_by == receiver
    assert list(received.custody_events.values_list("pk", "location")) == [
        *history,
        (moved.pk, entry["location"]),
    ]
    audit = audits.exclude(pk__in=previous).get()
    assert audit.actor == receiver and audit.object_id == str(moved.pk)
    assert audit.object_type == "specimens.custodyevent"
    assert audit.after == {"specimen": received.pk, "kind": "transfer"}
