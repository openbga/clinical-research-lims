"""An arrival belongs to the physical container, with a private, immutable history."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from core.models import AuditEvent
from specimens import services
from specimens.models import Arrival, Specimen
from specimens.selectors import eligible_specimens
from studies.locking import StudyLocked
from studies.models import StudyCloseout, StudyMember

from .factories import arrival, manifest
from .test_views import route, shown

pytestmark = pytest.mark.django_db


@pytest.fixture
def declared(receiver, visit):
    services.dispatch(actor=receiver, **manifest(visit))
    return visit.specimens.first()


def test_receipt_checks_apply_to_the_whole_transaction(receiver, declared):
    before = AuditEvent.objects.count()
    for invalid in (
        {"decision": "held", "reason": "EX-HOLD"},
        {"decision": "held", "reason": "EX-HOLD", "temperature": "as_required"},
        {"temperature": "unlisted"},
        {"conditions": ["unlisted"]},
        {"conditions": ["other"], "note": " "},
        {"conditions": ["clotted"], "note": "EX-1"},
        {"logger_reference": "A" * 81},
    ):
        with pytest.raises(ValidationError):
            services.receive(actor=receiver, **{**arrival(declared), **invalid})
    declared.refresh_from_db()
    assert declared.can_receive and not declared.arrivals.exists()
    assert not declared.discrepancies.exists() and declared.custody_events.count() == 1
    assert AuditEvent.objects.count() == before
    with (
        pytest.raises(DatabaseError, match="specimens_arrival_condition_codes"),
        transaction.atomic(),
    ):
        Arrival.objects.create(
            specimen=declared, temperature="unknown", recorded_by=receiver, conditions=["unlisted"]
        )


def test_held_arrival_and_correction_in_site_scope(
    client, declared, receiver, site_user, visit, account
):
    line = services.receive(
        actor=receiver,
        **{**arrival(declared), "decision": "held"},
        temperature="outside",
        reason="EX-PRIVATE",
        logger_reference="EX-LOG",
    )
    original = line.arrival
    issue = line.discrepancies.get()
    reply = route("portal-answer", issue)
    portal = route("portal-visit", visit)
    client.force_login(site_user)
    shown(client.get(portal), "Outside the requirement")
    response = client.get(reply)
    shown(response, "Outside the requirement")
    data = {
        "expected_arrival": response.context["form"]["expected_arrival"].value(),
        "answer": "EX-REPLY",
    }
    assert data["expected_arrival"] == original.pk
    change = route("specimen-correct-arrival", line)
    assert client.get(change).status_code == 403
    client.force_login(receiver)
    form = client.get(change)
    shown(form, "EX-LOG", "Ambient")
    assert b"data-vr-keep" not in form.content
    correction = {
        "expected_revision": line.revision,
        "temperature": "as_required",
        "reason": "EX-CHECK",
    }
    shown(client.post(change, correction), "A hold needs a condition")
    correction.update(conditions=["other", "leaked"], note="EX-NOTE")
    assert client.post(change, correction).url == route("specimen-detail", line)
    current = line.arrival
    assert current.conditions == ["leaked", "other"] and current.recorded_by == receiver
    assert line.arrivals.last() == original
    event = AuditEvent.objects.get(action="specimen.arrival_corrected")
    assert event.after == {"arrival": current.pk} and event.actor == receiver
    assert not event.reason
    shown(
        client.get(route("specimen-detail", line)),
        "EX-CHECK",
        "EX-NOTE",
        "EX-LOG",
        "Outside the requirement",
        "As required · Leaked · Other",
    )
    shown(client.get(route("reconcile-visit", visit)), "Ambient", "As required · Leaked · Other")
    with pytest.raises(ValidationError, match="changed"):
        services.resolve_query(
            actor=receiver,
            discrepancy_id=issue.pk,
            expected_revision=issue.revision,
            reason="EX-RESOLVE",
        )
    client.force_login(site_user)
    shown(client.post(reply, data), "This record changed")
    for url in (reply, portal):
        response = client.get(url)
        shown(response, "As required · Leaked · Other")
        for private in (
            b"EX-LOG",
            b"EX-NOTE",
            b"EX-CHECK",
            b"EX-PRIVATE",
            b"Outside the requirement",
        ):
            assert private not in response.content
    assert client.post(reply, {**data, "expected_arrival": current.pk}).url == portal
    assert b"Leaked" not in client.get(route("portal-manifest", visit)).content
    client.force_login(account("other-site", client=site_user.client))
    for url in (reply, portal):
        assert client.get(url).status_code == 404


@pytest.mark.requirement("REC-006")
def test_accepted_with_condition_and_append_only_corrections(client, declared, receiver, account):
    line = services.receive(actor=receiver, **arrival(declared), conditions=["haemolysed"])
    assert eligible_specimens().get() == line
    change = route("specimen-correct-arrival", line)
    values = dict(
        specimen_id=line.pk,
        expected_revision=line.revision,
        reason="EX-CHANGE",
        temperature="unknown",
    )
    for actor in (account("unassigned", "supervisor"), account("reader", "analyst")):
        if actor.username == "reader":
            StudyMember.objects.create(study=line.visit.participant.study, user=actor)
        with pytest.raises(PermissionDenied):
            services.correct_arrival(actor=actor, **values)
        client.force_login(actor)
        assert client.post(change, values).status_code in (403, 404)
    with pytest.raises(ValidationError, match="reason"):
        services.correct_arrival(actor=receiver, **{**values, "reason": " "})
    with pytest.raises(ValidationError, match="Change at least"):
        services.correct_arrival(actor=receiver, **values, conditions=["haemolysed"])
    services.correct_arrival(actor=receiver, **values)
    with pytest.raises(ValidationError, match="changed"):
        services.correct_arrival(actor=receiver, **values, conditions=["leaked"])
    assert line.arrivals.count() == 2 and not line.arrival.conditions
    for mutation in (
        lambda: Arrival.objects.update(note=""),
        lambda: Arrival.objects.all().delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            mutation()
    line.refresh_from_db()
    assert line.status == Specimen.Status.ACCEPTED
    StudyCloseout.objects.create(
        study=line.visit.participant.study,
        actor=receiver,
        revision=1,
        reason="EX-LOCK",
        locked=True,
        checklist={},
    )
    with pytest.raises(StudyLocked):
        services.correct_arrival(actor=receiver, **values)
    client.force_login(receiver)
    shown(client.post(change, {**values, "conditions": ["leaked", "clotted"]}), "Leaked, Clotted")
    assert line.arrivals.count() == 2
