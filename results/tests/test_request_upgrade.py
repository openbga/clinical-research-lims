"""Exercise the actual deployment boundaries against PostgreSQL historical models."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from hashlib import sha256
from queue import Queue
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from results.models import RepeatRequest, RequestDisposition, Result
from results.models import TestRequest as Request
from results.services import request_repeat
from results.tests.factories import make_grouped_visit, release_result
from specimens.tests.factories import make_specimen

LEGACY = [("studies", "0007_result_masking"), ("results", "0004_instrument_receipts")]
GROUPING = ("studies", "0008_requirement_container")
EXPANDED = ("results", "0005_test_requests")
FILLED = ("results", "0006_backfill_requests")
SWITCHED = ("results", "0007_request_revisions")


def migrate(*targets):
    return MigrationExecutor(connection).migrate(list(targets)).apps


@pytest.fixture
def restore_schema(transactional_db):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        yield
    finally:
        migrate(*leaves)


def old_schedule(apps):
    users = apps.get_model("accounts.User").objects
    analyst = users.create_user("entry", "entry@example.invalid")
    reviewer = users.create_user("review", "review@example.invalid")
    client = apps.get_model("clients.Client").objects.create(name="Example")
    site = apps.get_model("clients.ClientSite").objects.create(client=client, name="One", code="A")
    study = apps.get_model("studies.Study").objects.create(
        code="TRIAL-01", title="Synthetic study", sponsor="Example sponsor"
    )
    protocol = study.protocols.create(label="Version 1", number=1)
    plan = protocol.plans.create(name="Baseline", day=1)
    numeric = plan.requirements.create(specimen_type="Matrix A", test_code="Mx1", unit="AU")
    coded = plan.requirements.create(
        specimen_type="Matrix A", test_code="MX2", result_format="coded", allowed_codes=["007"]
    )
    protocol.published_at = timezone.now()
    protocol.published_by = reviewer
    protocol.save()
    return SimpleNamespace(
        apps=apps,
        analyst=analyst,
        reviewer=reviewer,
        study=study,
        site=site,
        plan=plan,
        numeric=numeric,
        coded=coded,
    )


def old_line(old, label, *, specimen_type="Matrix A"):
    today = timezone.localdate()
    participant = old.study.participants.create(code=label, site=old.site, reference_on=today)
    visit = participant.visits.create(plan=old.plan, scheduled_on=today)
    return visit.specimens.create(
        requirement=old.numeric,
        barcode=label,
        specimen_type=specimen_type,
        received_at=timezone.now(),
        status="accepted",
    )


def old_entry(old, line, *, revision=1, unit="AU"):
    return old.apps.get_model("results.Result").objects.create(
        specimen=line,
        test_code=old.numeric.test_code,
        number=Decimal("0.012300"),
        unit=unit,
        decimal_places=6,
        entered_by=old.analyst,
        revision=revision,
        qc="pass",
        reason="Corrected" if revision > 1 else "",
    )


def old_history(old):
    line = old_line(old, "FIRST")
    release = old_entry(old, line)
    old.apps.get_model("results.ResultReview").objects.create(
        result=release, reviewer=old.reviewer, decision="release"
    )
    old_entry(old, line, revision=2)
    old.apps.get_model("core.AuditEvent").objects.create(
        actor=old.reviewer,
        action="result.released",
        object_type="results.result",
        object_id=str(release.pk),
        after={"revision": 1},
    )
    with transaction.atomic():
        attempt = old.apps.get_model("results.InstrumentAttempt").objects.create(
            actor=old.analyst,
            study=old.study,
            status="accepted",
            line_count=1,
            profile="INS1",
            source="SIM01",
            run=1,
            attempt=1,
            checksum=sha256(b"example").hexdigest(),
        )
        attempt.lines.create(line=2, result=release, status="accepted")
    specification = old.apps.get_model("transfers.Specification").objects.create(
        study=old.study,
        version=1,
        columns=[["value", "Value"]],
        test_codes={"Mx1": "A"},
        reason="Example layout",
        created_by=old.reviewer,
    )
    transfer = old.apps.get_model("transfers.Transfer").objects.create(
        specification=specification,
        prepared_by=old.reviewer,
        checksum=sha256(b"Value\r\n0.012300\r\n").hexdigest(),
    )
    transfer.rows.create(result=release, ordinal=1, cells={"value": "0.012300"})
    coded = line.visit.specimens.create(
        requirement=old.coded,
        barcode="CODED",
        specimen_type="Matrix A",
        received_at=timezone.now(),
        status="accepted",
    )
    coded.results.create(test_code="MX2", revision=1, code="007", entered_by=old.analyst, qc="pass")
    context = dict(specimen_type="Matrix A", received_at=timezone.now())
    line.visit.specimens.create(barcode="EXTRA", status="held", **context)
    line.visit.specimens.create(barcode="CHILD", status="aliquot", parent=line, **context)
    return release


def records(apps):
    # Use the same pre-upgrade fields throughout, including original PKs and timestamps.
    return {
        name: list(apps.get_model(name).objects.order_by("pk").values())
        for name in (
            "studies.Requirement",
            "studies.Visit",
            "specimens.Specimen",
            "results.Result",
            "results.ResultReview",
            "results.InstrumentAttempt",
            "results.InstrumentLine",
            "transfers.Transfer",
            "transfers.TransferRow",
            "core.AuditEvent",
        )
    }


def assert_pairs(apps):
    expected = apps.get_model("specimens.Specimen").objects.filter(requirement__isnull=False)
    assert list(
        Request.objects.order_by("specimen_id").values_list("specimen_id", "requirement_id")
    ) == list(expected.order_by("pk").values_list("pk", "requirement_id"))


def assert_constraint(*, paired):
    with connection.cursor() as cursor:
        names = connection.introspection.get_constraints(cursor, "results_result")
    assert ("result_test_revision" in names) is paired
    assert ("result_revision" in names) is not paired


def test_old_writers_backfill_singleton_reversal_and_reapplication(restore_schema):
    old = old_schedule(migrate(*LEGACY))
    original = old_history(old)
    migrate(GROUPING)
    line = old_line(old, "GROUPING")
    old_entry(old, line)
    line.visit.specimens.create(requirement=old.coded, specimen_type="Matrix A", status="not_sent")
    expanded = migrate(EXPANDED)
    incoming = old_line(old, "EXPANDED")
    old_entry(old, incoming)
    requests = expanded.get_model("results.TestRequest").objects
    early = requests.get()
    assert (early.specimen_id, early.requirement_id) == (incoming.pk, old.numeric.pk)
    old_entry(old, line, revision=2)  # This old line has no request until 0006.
    before = records(old.apps)
    migrate(FILLED)
    assert records(old.apps) == before
    assert_pairs(old.apps)
    assert requests.get(specimen_id=incoming.pk).pk == early.pk
    assert_constraint(paired=False)
    old_entry(old, old_line(old, "FILLED"))
    before = records(old.apps)
    migrate(SWITCHED)
    assert_constraint(paired=True)
    assert records(old.apps) == before
    old_entry(old, old_line(old, "SWITCHED"))
    assert_pairs(old.apps)
    assert requests.get(specimen_id=incoming.pk).pk == early.pk
    # Exercise an old writer after the additive range and repeat upgrades.
    migrate(("results", "0009_repeat_analysis"))
    overlap = old_entry(old, old_line(old, "RANGES"))
    migrate(("results", "0011_alert_notifications"))
    after = old_entry(old, old_line(old, "ALERTS"))
    entry = Result.objects.get(pk=overlap.pk)
    assert not entry.is_alert and entry.alert_limit_id is None
    legacy = Result.objects.get(pk=after.pk)
    assert not legacy.is_alert and legacy.alert_limit_id is None
    assert entry.range_on is None
    assert (entry.observation, entry.repeat_count) == (1, 0)
    assert Result.objects.get(pk=original.pk).value == "0.012300"
    assert Result.objects.get(test_code="MX2").value == "007"

    before = records(old.apps)
    migrate(FILLED)
    assert_constraint(paired=False)
    migrate(EXPANDED)
    assert_pairs(old.apps)  # Reversing the fill must not discard rows from either writer.
    migrate(*LEGACY)
    assert records(old.apps) == before
    assert "results_testrequest" not in connection.introspection.table_names()
    line = old_line(old, "REVERSED")
    with pytest.raises(DatabaseError, match="original requirement"), transaction.atomic():
        old_entry(old, line, unit="Other")
    old_entry(old, line)
    before = records(old.apps)
    migrate(SWITCHED)
    assert records(old.apps) == before
    assert_pairs(old.apps)
    assert_constraint(paired=True)


@pytest.mark.parametrize("anomaly", ["container", "result"])
def test_inconsistent_history_aborts_the_fill_without_rewrites(restore_schema, anomaly):
    # Roll back this synthetic anomaly so the fixture can always restore the leaves.
    with transaction.atomic():
        apps = migrate(*LEGACY)
        if anomaly == "result":
            # A mismatched unit could have been saved before the first format trigger.
            apps = migrate(("results", "0002_append_only"))
        old = old_schedule(apps)
        if anomaly == "container":
            old_line(old, "MISMATCH", specimen_type="Other")
        else:
            old_entry(old, old_line(old, "MISMATCH"), unit="Other")
            connection.check_constraints()
            migrate(*LEGACY)
        connection.check_constraints()
        before = records(migrate(EXPANDED))
        with pytest.raises(RuntimeError, match=f"every (expected )?{anomaly}") as failure:
            migrate(FILLED)
        assert "MISMATCH" not in str(failure.value) and "Other" not in str(failure.value)
        assert FILLED not in MigrationExecutor(connection).loader.applied_migrations
        assert not Request.objects.exists()
        assert records(migrate(EXPANDED)) == before
        assert_constraint(paired=False)
        transaction.set_rollback(True)


@pytest.mark.parametrize("used", ["group", "decision"])
@pytest.mark.django_db(transaction=True)
def test_reverse_stops_before_changing_guards_or_history(restore_schema, team, used):
    if used == "group":
        line = make_specimen(make_grouped_visit(team.analyst))
    else:
        line = team.specimen
        RequestDisposition.objects.create(
            request=line.test_requests.get(),
            sequence=1,
            action="close",
            actor=team.reviewer,
            reason="Checked",
        )
    requests = list(Request.objects.order_by("pk").values())
    decisions = list(RequestDisposition.objects.values())
    # Check each independent rollback guard. Either app can be migrated first.
    with pytest.raises(DatabaseError, match="recorded storage conditions"):
        migrate(("studies", "0009_reference_range"))
    line.requirement.refresh_from_db()
    assert line.requirement.storage_condition == "ambient"
    with pytest.raises(DatabaseError, match="request-aware release"):
        migrate(FILLED)
    assert SWITCHED in MigrationExecutor(connection).loader.applied_migrations
    assert_constraint(paired=True)
    assert list(Request.objects.order_by("pk").values()) == requests
    assert list(RequestDisposition.objects.values()) == decisions
    # The failed reverse stops at 0007, after later columns have been removed.
    historical = migrate(SWITCHED).get_model("results.Result")
    values = dict(specimen_id=line.pk, entered_by_id=team.analyst.pk, qc="pass", revision=1)
    numeric = dict(test_code="MX1", unit="AU", number=1, decimal_places=0)
    if used == "group":
        historical.objects.create(**values, **numeric)
        historical.objects.create(**values, test_code="MX2", code="007")
        assert line.results.count() == 2
    else:
        with pytest.raises(DatabaseError, match="Reopen"):
            historical.objects.create(**values, **numeric)


@pytest.mark.django_db(transaction=True)
def test_range_snapshot_blocks_reverse(restore_schema, team):
    started = Queue()

    def reverse():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
            migrate(SWITCHED)
        finally:
            connections.close_all()

    # The first snapshot is still uncommitted as the reverse migration starts.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            result = release_result(team.specimen, team.analyst, team.reviewer)
            rollback = pool.submit(reverse)
            pid = started.get(timeout=10)
            deadline = monotonic() + 10
            while monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.01)
            else:
                pytest.fail("The reverse migration did not wait for the first result")
        with pytest.raises(DatabaseError, match="recorded result ranges"):
            rollback.result(timeout=15)
    # The failed reverse stops at 0008, before the repeat columns exist.
    result.refresh_from_db(fields=["range_on", "range_indicator"])
    assert result.range_indicator == "none" and result.range_on


@pytest.mark.django_db(transaction=True)
def test_repeat_blocks_reverse_even_before_measurement(restore_schema, team):
    first = release_result(team.specimen, team.analyst, team.reviewer)
    repeat = request_repeat(
        actor=team.analyst,
        request_id=team.specimen.test_requests.get().pk,
        expected_revision=1,
        category="qc",
    )
    with pytest.raises(DatabaseError, match="Cannot discard repeat requests"):
        migrate(("results", "0008_result_range"))
    assert RepeatRequest.objects.get() == repeat
    # The failed reverse stops at 0009, after removal of alert columns.
    assert Result.objects.values_list("pk", flat=True).get() == first.pk


@pytest.mark.django_db(transaction=True)
def test_alert_snapshot_prevents_loss_of_history_on_reverse(restore_schema, team):
    from results.tests.test_alerts import limits

    version = limits(team)
    first = release_result(team.specimen, team.analyst, team.reviewer, value="4.10")
    with pytest.raises(DatabaseError, match="Cannot discard alert history"):
        migrate(("results", "0010_correction_acknowledgement"))
    first.refresh_from_db()
    assert first.is_alert and first.alert_limit == version
