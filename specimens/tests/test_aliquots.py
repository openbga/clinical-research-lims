"""Access, parent eligibility and atomic registration of aliquots."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from kits.models import CodeReservation
from specimens import services
from specimens.models import CustodyEvent, Specimen
from studies.locking import StudyLocked
from studies.models import StudyCloseout, StudyMember
from studies.services import change_member

from .factories import make_specimen

pytestmark = pytest.mark.django_db


@pytest.fixture
def parent(visit):
    return make_specimen(visit)


@pytest.fixture
def supervisor(account, visit):
    user = account("supervisor", "supervisor")
    StudyMember.objects.create(study=visit.participant.study, user=user)
    return user


def _entry(parent, barcode="AL-1"):
    return dict(
        specimen_id=parent.pk,
        expected_revision=parent.revision,
        occurred_at=timezone.now(),
        barcode=barcode,
        location="Shelf A",
    )


@pytest.mark.requirement("REC-027")
def test_aliquot_rechecks_role_and_assignment(
    client, parent, account, receiver, supervisor, site_user
):
    study = parent.visit.participant.study
    reader = account("reader", "analyst")
    StudyMember.objects.create(study=study, user=reader)
    client.force_login(receiver)
    url = reverse("specimen-aliquot", args=[parent.pk])
    assert client.get(url).status_code == 200
    entry = _entry(parent)
    change_member(
        actor=supervisor,
        study_id=study.pk,
        user_id=receiver.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    assert client.post(url, entry).status_code == 404
    for actor in (receiver, reader, site_user):
        with pytest.raises(PermissionDenied):
            services.record_aliquot(actor=actor, **entry)
    parent.refresh_from_db()
    assert parent.revision == entry["expected_revision"] and not parent.aliquots.exists()
    assert not CustodyEvent.objects.exists()
    assert not AuditEvent.objects.filter(object_type__startswith="specimens.").exists()
    child = services.record_aliquot(actor=supervisor, **entry)
    assert child.custody_events.get().recorded_by == supervisor


@pytest.mark.requirement("REC-028")
def test_lock_blocks_a_pending_aliquot_entry(parent, receiver, supervisor):
    entry = _entry(parent)
    StudyCloseout.objects.create(
        study=parent.visit.participant.study,
        actor=supervisor,
        revision=1,
        reason="Study complete",
        locked=True,
        checklist={},
    )
    with pytest.raises(StudyLocked):
        services.record_aliquot(actor=receiver, **entry)
    parent.refresh_from_db()
    assert parent.revision == entry["expected_revision"] and not parent.aliquots.exists()


@pytest.mark.requirement("REC-029")
def test_aliquot_cannot_be_a_parent(parent, receiver):
    child = services.record_aliquot(actor=receiver, **_entry(parent))
    with pytest.raises(ValidationError, match="accepted primary"):
        services.record_aliquot(actor=receiver, **_entry(child, "AL-2"))
    assert not child.aliquots.exists()


@pytest.mark.requirement("REC-032")
def test_aliquot_retry_after_custody_audit_failure(parent, receiver, monkeypatch):
    # A barcode in the shared kit namespace also exercises the reservation trigger.
    entry = _entry(parent, "C000000000127")
    reservation = CodeReservation.objects.filter(barcode=entry["barcode"])
    audits = AuditEvent.objects.filter(object_type__startswith="specimens.")
    record = services.record_event

    def interrupt(**event):
        record(**event)
        if event["action"] == "custody.recorded":
            raise RuntimeError("Custody audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", interrupt)
        with pytest.raises(RuntimeError, match="Custody audit failed"):
            services.record_aliquot(actor=receiver, **entry)
    parent.refresh_from_db()
    assert parent.revision == entry["expected_revision"] and not parent.aliquots.exists()
    assert not reservation.exists() and not CustodyEvent.objects.exists() and not audits.exists()

    services.record_aliquot(actor=receiver, **entry)
    parent.refresh_from_db()
    assert parent.revision == entry["expected_revision"] + 1
    child = parent.aliquots.get()
    assert child.barcode == entry["barcode"] and reservation.exists()
    assert child.status == Specimen.Status.ALIQUOT
    movement = CustodyEvent.objects.get()
    assert movement.specimen == child and movement.recorded_by == receiver
    assert movement.kind == CustodyEvent.Kind.ALIQUOT
    assert movement.location == entry["location"] and movement.occurred_at == entry["occurred_at"]
    assert audits.count() == 2
    registration = audits.get(action="specimen.registered")
    custody = audits.get(action="custody.recorded")
    assert registration.actor == custody.actor == receiver
    assert registration.object_id == str(child.pk)
    assert registration.after == {
        "visit": parent.visit_id,
        "status": "aliquot",
        "parent": parent.pk,
    }
    assert custody.object_id == str(movement.pk)
    assert custody.after == {"specimen": child.pk, "kind": "aliquot"}
