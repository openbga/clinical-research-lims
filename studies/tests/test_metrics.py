"""Metrics use the laboratory calendar, existing event history and study scope."""

import csv
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AccessKind, AccessRecord
from results.services import request_repeat, submit_result
from results.tests.factories import make_grouped_team, make_grouped_visit, release_result
from specimens import services as receiving
from specimens.tests.factories import arrival, manifest
from studies.metrics import Metrics
from studies.models import Visit
from studies.tests.factories import make_visit

from .closeout_helpers import deliver, lock
from .test_masking import decide, permission
from .test_visit_status import change


def url(study, **params):
    today = timezone.localdate()
    return reverse(
        "study-metrics",
        args=[study.pk],
        query={"date_from": today - timedelta(days=29), "date_to": today, **params},
    )


def metric_cells(response):
    return {
        (row["site"], cell["key"]): cell
        for table in response.context["tables"]
        for row in table["rows"]
        for cell in row["cells"]
    }


def check_counts(client, study, **expected):
    """Follow each total to its exact events and check the corresponding CSV row."""
    response = client.get(url(study))
    cells = metric_cells(response)
    download = client.get(response.context["download"])
    exported = list(csv.DictReader(StringIO(download.content.decode())))
    for key, events in expected.items():
        cell = cells["Total", key]
        assert cell["value"] == len(events)
        records = client.get(cell["url"]).context["records"]
        assert Counter((r["target"], r["happened"]) for r in records) == Counter(events)
        values = [r["value"] for r in exported if not r["site"] and r["metric"] == key]
        assert values == [str(len(events))]


@pytest.mark.requirement("REV-013")
def test_receipts_count_shared_and_unexpected_containers_but_exclude_aliquots(staff, client):
    supervisor = staff("supervisor", "supervisor")
    visit = make_grouped_visit(supervisor)
    receiving.dispatch(actor=supervisor, **manifest(visit))
    line = visit.specimens.get(requirement__test_code="MX1")
    shared = receiving.receive(actor=supervisor, **arrival(line))
    assert shared.test_requests.count() == 3
    receiving.record_aliquot(
        actor=supervisor,
        specimen_id=shared.pk,
        expected_revision=shared.revision,
        barcode="CHILD",
        occurred_at=timezone.now(),
        location="Storage",
    )
    extra = receiving.record_unexpected(
        actor=supervisor,
        visit_id=visit.pk,
        barcode="EXTRA",
        specimen_type="Matrix A",
        received_at=timezone.now(),
        location="Receiving",
        reason="Additional container",
    )
    client.force_login(supervisor)
    check_counts(
        client,
        visit.participant.study,
        received=[(shared.pk, shared.received_at), (extra.pk, extra.received_at)],
        unexpected=[(extra.pk, extra.received_at)],
    )


@pytest.mark.django_db
@pytest.mark.requirement("REV-014")
def test_repeat_and_corrections_on_a_shared_container(client):
    t = make_grouped_team()
    release_result(t.numeric, t.analyst, t.reviewer)
    release_result(t.coded, t.analyst, t.reviewer, value="007")
    repeat = request_repeat(
        actor=t.analyst, request_id=t.numeric.pk, expected_revision=1, category="qc"
    )
    sibling = release_result(t.coded, t.analyst, t.reviewer, value="A-2", reason="Correct code")
    client.force_login(t.supervisor)
    check_counts(client, t.study, repeated=[], corrected=[(t.specimen.pk, sibling.entered_at)])

    target = dict(actor=t.analyst, request_id=t.numeric.pk)
    repeated = submit_result(
        **target, expected_revision=1, repeat_id=repeat.pk, value="3.50", qc="hold", reason="Check"
    )
    corrected = submit_result(
        **target, expected_revision=2, value="3.51", qc="pass", reason="Correct entry"
    )
    check_counts(
        client,
        t.study,
        repeated=[(t.specimen.pk, repeated.entered_at)],
        corrected=[(t.specimen.pk, r.entered_at) for r in (sibling, corrected)],
        qc_hold=[(t.specimen.pk, repeated.entered_at)],
    )


@pytest.mark.requirement("REV-015", "REV-016", "REV-017")
def test_scoped_counts_lists_csv_and_protected_history(closeout_received, client):
    t = closeout_received
    deliver(t)
    submit_result(
        actor=t.analyst,
        specimen_id=t.line.pk,
        expected_revision=1,
        value="71.9876",
        qc="hold",
        reason="Synthetic hold",
    )
    t.manager.user_permissions.add(permission())
    decide(t)
    other = make_visit(study=t.study)
    change(t.manager, other, Visit.Status.MISSED)
    change(t.manager, make_visit(study=t.study, site=t.site), Visit.Status.CANCELLED)
    make_visit(t.manager, site=t.site, code="OTHER")
    client.force_login(t.manager)
    response = client.get(reverse("study-metrics", args=[t.study.pk]))
    assert response.status_code == 200
    protected = (b"71.9876", b"64.0900", b"Synthetic hold")
    assert all(value not in response.content for value in protected)
    cells = metric_cells(response)
    first = t.study.study_sites.get(site=t.site).code
    assert cells[first, "due"]["value"] == 2
    assert cells[first, "missed"]["value"] == 0
    assert cells["Total", "due"]["value"] == 3
    for key in (
        "missed",
        "cancelled",
        "dispatched",
        "received",
        "missing",
        "opened_missing",
        "qc_hold",
        "corrected",
    ):
        assert cells["Total", key]["value"] == 1
    assert cells[first, "open"]["value"] == 0
    assert cells[first, "days_missing"]["value"] == Decimal("0.00")
    assert cells[first, "collection_receipt"]["value"] is None
    assert cells[first, "receipt_release"]["value"] == Decimal("1.00")
    assert cells[first, "release_handoff"]["value"] == Decimal("0.00")
    for site, key in [
        (first, "due"),
        (first, "received"),
        ("Total", "opened_missing"),
        ("Total", "corrected"),
        (first, "qc_hold"),
        (first, "missed"),
    ]:
        cell = cells[site, key]
        page = client.get(cell["url"])
        assert page.context["records"].paginator.count == cell["value"]
        assert all(value not in page.content for value in protected)
        if key == "due":
            assert "Baseline · Morning" in page.content.decode()
        if key == "opened_missing":
            assert f"#issue-{t.issue.pk}" in page.content.decode()
        if key == "corrected":
            assert b"MX1" not in page.content and b"Revision 2" not in page.content
    download = client.get(response.context["download"])
    assert download["Content-Type"].startswith("text/csv")
    assert all(value not in download.content for value in protected)
    exported = list(csv.DictReader(StringIO(download.content.decode())))
    assert len(exported) == len(cells)
    hours = {"collection_receipt", "receipt_release", "release_handoff"}
    assert {(r["site"], r["metric"]): r["value"] for r in exported} == {
        ("" if site == "Total" else site, key + "_hours" if key in hours else key): (
            "" if cell["value"] is None else str(cell["value"])
        )
        for (site, key), cell in cells.items()
    }
    files = AccessRecord.objects.filter(
        account=t.manager,
        kind=AccessKind.FILE,
        object_type="studies.study",
        object_id=str(t.study.pk),
    )
    assert files.get().request_ref == download["X-Request-ID"]


@pytest.mark.requirement("REV-001")
def test_role_and_study_required_for_every_read(closeout_team, staff, client):
    t = closeout_team
    reviewer = staff("reviewer", "reviewer")
    t.study.members.create(user=reviewer)
    path = reverse("study-metrics", args=[t.study.pk])
    for actor, status in [(reviewer, 403), (t.portal, 403), (staff("outside", "supervisor"), 404)]:
        client.force_login(actor)
        for target in [path, url(t.study, metric="due"), url(t.study, download=1)]:
            assert client.get(target).status_code == status
        assert not AccessRecord.objects.filter(account=actor).exists()
    client.force_login(reviewer)
    assert path not in client.get(reverse("study-detail", args=[t.study.pk])).content.decode()
    client.force_login(t.supervisor)
    assert path in client.get(reverse("study-detail", args=[t.study.pk])).content.decode()
    assert client.get(url(t.study, metric="due", site=0)).status_code == 404
    assert client.get(url(t.study, metric="number")).status_code == 404
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    lock(t.manager, t.study)
    assert client.get(path).status_code == 200


@pytest.mark.requirement("REV-017")
def test_invalid_and_empty_periods(closeout_team, client):
    t = closeout_team
    client.force_login(t.manager)
    future = timezone.localdate() + timedelta(days=1)
    invalid = client.get(url(t.study, date_from=future, download=1))
    assert "date_to" in invalid.context["form"].errors
    assert "tables" not in invalid.context
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    page = client.get(url(t.study, date_from=future, date_to=future))
    for table in page.context["tables"]:
        for row in table["rows"]:
            for cell in row["cells"]:
                assert cell["value"] == (0 if cell["url"] else None)


@pytest.mark.requirement("REV-018")
def test_period_paging_and_site_boundaries(closeout_team, client, django_assert_max_num_queries):
    t = closeout_team
    today = timezone.localdate()
    visits = [t.visit] + [make_visit(study=t.study, site=t.site) for _ in range(26)]
    make_visit(study=t.study, site=t.site, scheduled_on=today - timedelta(days=1))
    make_visit(study=t.study, site=t.site, scheduled_on=today + timedelta(days=1))
    make_visit(study=t.study)
    client.force_login(t.manager)
    cells = metric_cells(client.get(url(t.study, date_from=today)))
    site = t.study.study_sites.get(site=t.site).code
    assert cells[site, "due"]["value"] == 27
    assert cells["Total", "due"]["value"] == 28
    target = cells[site, "due"]["url"]
    first = client.get(target).context["records"]
    with django_assert_max_num_queries(35):
        second = client.get(f"{target}&page=2").context["records"]
        assert len(second) == 2
    assert first.paginator.count == cells[site, "due"]["value"]
    assert {row["target"] for row in [*first, *second]} == {visit.pk for visit in visits}


@pytest.mark.requirement("REV-002", "REV-019")
def test_receipt_day_in_lab_zone_and_pooled_median(closeout_team, django_assert_max_num_queries):
    from datetime import UTC, datetime

    from specimens.models import Shipment, Specimen

    t = closeout_team
    day = timezone.localdate() - timedelta(days=10)
    # 01:00 UTC the next day is still the chosen day at both UTC-04 and UTC-05.
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), UTC) + timedelta(hours=1)
    second = make_visit(study=t.study)
    for visit, hours in [(t.visit, [1, 3]), (second, [10])]:
        Shipment.objects.create(
            visit=visit,
            reference="SYN",
            declared_by=t.supervisor,
            collected_at=end - timedelta(hours=10),
            collection_timezone="UTC",
            dispatched_at=end - timedelta(hours=10),
        )
        for req, elapsed in zip(visit.requirements(), hours, strict=False):
            Specimen.objects.create(
                visit=visit,
                requirement=req,
                barcode=f"C-{elapsed}",
                specimen_type=req.specimen_type,
                status=Specimen.Status.ACCEPTED,
                received_at=end - timedelta(hours=10 - elapsed),
            )
    with timezone.override("America/New_York"), django_assert_max_num_queries(15):
        figures = Metrics(t.study, day, day, day).figures()
    assert figures["received"][None] == 3
    assert figures["due"][None] == 0
    assert figures["collection_receipt"] == {
        t.site.pk: Decimal("2.00"),
        second.participant.site_id: Decimal("10.00"),
        None: Decimal("3.00"),
    }
    with timezone.override("UTC"):
        assert Metrics(t.study, day, day, day).figures()["received"][None] == 2


@pytest.mark.requirement("REV-020")
def test_prior_delivery_uses_the_actual_handoff_not_its_later_entry(closeout_received, monkeypatch):
    from transfers.services import record_prior_delivery

    from .closeout_helpers import prepare

    t = closeout_received
    prepare(t)
    submit_result(
        actor=t.analyst,
        specimen_id=t.line.pk,
        expected_revision=1,
        value="23.41",
        qc="hold",
        reason="Recheck",
    )
    released = t.release.review.reviewed_at
    sent = released + timedelta(hours=2)
    recorded = sent + timedelta(days=3)
    monkeypatch.setattr(timezone, "now", lambda: recorded)
    record_prior_delivery(
        **t.target, confirmed=True, occurred_at=sent, reference="SIM-7", reason="Late record"
    )
    day = timezone.localdate(sent)
    later = timezone.localdate(recorded)
    assert Metrics(t.study, day, day, later).figures()["release_handoff"][None] == Decimal("2.00")
    assert Metrics(t.study, later, later, later).figures()["release_handoff"][None] is None
