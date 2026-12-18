"""The receiving interface localizes decisions without rewriting custody or history."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.urls import reverse

from core.models import AuditEvent
from specimens import services
from specimens.models import CustodyEvent, Discrepancy, Specimen
from studies.models import StudyMember
from studies.tests.closeout_helpers import lock

from .test_views import route, shown

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("language", "ui"),
    [
        (
            "en",
            (
                "Reconcile visit",
                "2 open discrepancies.",
                "1 open discrepancy.",
                "In transit",
                "This barcode does not match",
                "Rejected",
                "Specimen timing reviewed",
                "Follow up with the site",
                "Study locked",
            ),
        ),
        (
            "es",
            (
                "Conciliar visita",
                "2 discrepancias abiertas.",
                "1 discrepancia abierta.",
                "En tránsito",
                "Este código de barras no coincide",
                "Rechazada",
                "Momento de la toma revisado",
                "Hacer seguimiento con el centro",
                "Estudio bloqueado",
            ),
        ),
        (
            "de",
            (
                "Visite abgleichen",
                "2 offene Abweichungen.",
                "1 offene Abweichung.",
                "Unterwegs",
                "Dieser Barcode stimmt nicht",
                "Abgelehnt",
                "Entnahmezeitpunkt der Probe geprüft",
                "Beim Prüfzentrum nachfassen",
                "Studie gesperrt",
            ),
        ),
        (
            "fr",
            (
                "Rapprocher la visite",
                "2 écarts ouverts.",
                "1 écart ouvert.",
                "En cours d’acheminement",
                "Ce code-barres ne correspond pas",
                "Rejeté",
                "Moment du prélèvement vérifié",
                "Faire le suivi auprès du centre",
                "Étude verrouillée",
            ),
        ),
    ],
    ids=("en", "es", "de", "fr"),
)
def test_receiving_keeps_original_manifest_and_audit_data(
    client, account, receiver, visit, language, ui
):
    heading, plural, singular, transit, mismatch, rejected, event, assignment, locked = ui
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    client.force_login(receiver)
    reconcile = route("reconcile-visit", visit)
    shown(client.get(reconcile), heading)
    first, second = visit.requirements()
    declaration = {
        "reference": "REF- 000a",
        "collected_at": "2020-01-02T10:15",
        "dispatched_at": "2020-01-03T10:15",
        f"barcode_{first.pk}": "00-MiXeD-9",
        f"barcode_{second.pk}": "",
        "confirm_omissions": "on",
    }
    assert client.post(route("specimen-dispatch", visit), declaration).url == reconcile

    visit.shipment.refresh_from_db()
    zone = ZoneInfo(settings.TIME_ZONE)
    assert visit.shipment.collected_at == datetime(2020, 1, 2, 10, 15, tzinfo=zone)
    assert visit.shipment.collection_date == date(2020, 1, 2)
    assert visit.shipment.collection_timezone == settings.TIME_ZONE
    assert visit.shipment.reference == "REF- 000a"
    line = visit.specimens.get(requirement=first)
    omitted = visit.specimens.get(requirement=second)
    timing = line.discrepancies.get()
    omission = omitted.discrepancies.get()
    raw_finding = (
        f"Collection on 2020-01-02 ({settings.TIME_ZONE}) falls outside "
        f"{visit.window_from} through {visit.window_to}."
    )
    assert timing.finding == raw_finding
    assert omission.finding == "The dispatch listed no barcode for this item."
    assert timing.question == (
        "Collection was outside the visit window. Can you confirm the collection time and "
        "explain the timing?"
    )
    assert line.barcode == "00-MiXeD-9" and omitted.barcode is None
    shown(client.get(reconcile), plural, "2020-01-02", "00-MiXeD-9", "REF- 000a")
    detail = route("specimen-detail", line)
    response = client.get(detail)
    shown(response, transit, str(visit.window_from), str(visit.window_to), settings.TIME_ZONE)
    assert (raw_finding in response.content.decode()) == (language == "en")

    record_receipt = route("specimen-receive", line)
    receipt = {
        "expected_revision": line.revision,
        "barcode": "00-MiXeD-9",
        "received_at": "2020-01-03T13:00",
        "location": "Dock  09",
        "decision": "accepted",
        "temperature": "unknown",
    }
    shown(client.post(record_receipt, {**receipt, "barcode": "00-MIXED-9"}), mismatch, "Dock  09")
    assert client.post(record_receipt, receipt).url == detail
    line.refresh_from_db()
    assert line.status == Specimen.Status.TIMING
    assert (
        client.post(
            route("specimen-custody", line),
            {
                "expected_revision": line.revision,
                "occurred_at": "2020-01-03T13:15",
                "location": "In transit",
            },
        ).url
        == detail
    )
    assert list(line.custody_events.values_list("kind", "location")) == [
        (CustodyEvent.Kind.DISPATCH, "In transit"),
        (CustodyEvent.Kind.RECEIPT, "Dock  09"),
        (CustodyEvent.Kind.TRANSFER, "In transit"),
    ]
    shown(client.get(detail), "In transit", transit, "Dock  09")

    timing.refresh_from_db()
    assert (
        client.post(
            route("discrepancy-assign", timing),
            {"expected_revision": timing.revision, "assignee": receiver.pk, "reason": "follow_up"},
        ).url
        == detail
    )
    timing.refresh_from_db()
    assert (
        client.post(
            route("discrepancy-resolve", timing),
            {
                "expected_revision": timing.revision,
                "decision": "rejected",
                "reason": "The dispatch listed no barcode for this item.",
            },
        ).url
        == detail
    )
    line.refresh_from_db()
    timing.refresh_from_db()
    assert timing.resolution == "The dispatch listed no barcode for this item."
    assert timing.finding == raw_finding and line.status == Specimen.Status.REJECTED
    page = client.get(detail)
    shown(page, rejected, event, assignment, timing.resolution)
    assert route("specimen-aliquot", line).encode() not in page.content
    shown(client.get(reconcile), singular)
    assert AuditEvent.objects.get(action="discrepancy.assigned").reason == "Follow up with the site"
    judgment = AuditEvent.objects.get(action="specimen.timing_reviewed")
    assert judgment.before == {"status": "timing"} and judgment.after == {"status": "rejected"}
    assert Discrepancy.objects.get(pk=omission.pk).resolved_at is None

    study = visit.participant.study
    outsider = account("outside-team", "client_services")
    analyst = account("assigned-reader", "analyst")
    StudyMember.objects.create(study=study, user=analyst)
    client.force_login(outsider)
    assert client.get(detail).status_code == 404
    assert client.post(record_receipt, receipt).status_code == 404
    client.force_login(analyst)
    shown(client.get(detail), rejected, event)
    assert client.post(record_receipt, receipt).status_code == 403
    client.force_login(account("lang-admin", "admin"))
    shown(client.get(detail), rejected, event)

    supervisor = account("lang-supervisor", "supervisor")
    StudyMember.objects.create(study=study, user=supervisor)
    services.resolve_query(
        actor=receiver,
        discrepancy_id=omission.pk,
        expected_revision=omission.revision,
        reason="M2 never sent",
    )
    lock(supervisor, study, reason="LOCK-01")
    client.force_login(receiver)
    shown(client.get(reconcile), heading, locked)
    shown(
        client.post(
            route("discrepancy-resolve", omission),
            {"expected_revision": omission.revision, "reason": "Kept  004"},
        ),
        locked,
        "Kept  004",
    )
    omission.refresh_from_db()
    assert omission.resolved_at and omission.resolution == "M2 never sent"
    assert (
        AuditEvent.objects.filter(action="discrepancy.resolved", object_id=str(omission.pk)).count()
        == 1
    )
    assert client.get(reverse("research-portal")).status_code == 403
