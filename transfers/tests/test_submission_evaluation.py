"""Evaluate synthetic rows from the authorized release and transfer services."""

from copy import deepcopy
from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.roles import MASKING_CAPABILITY
from core.concurrency import one_reading
from core.models import AccessKind, AccessRecord, AuditEvent
from results.models import Decision, Disposition, Quality
from results.services import decide_request, review_result, submit_result
from results.tests.factories import release_result
from specimens.models import Specimen
from specimens.services import dispatch, receive
from studies import masking, protocols
from studies.models import ResultFormat
from studies.services import add_member, create_study
from studies.tests.factories import make_visit
from tools.submission_evaluation import evaluate, load_example
from transfers import layout
from transfers.models import State, Transfer, TransferRow
from transfers.selectors import frozen_rows, preview, transfer_files
from transfers.services import (
    compare_acknowledgement,
    prepare,
    record_step,
    review_acknowledgement,
)

from .conftest import configure, staff
from .test_edc import receipt, url

TEXT = 'Signal  "Z", café'
CODES = {f"MX{i}": f"EX{i}" for i in range(1, 8)}
CLOSED_REASON = "Example request ended without an observation"


def _receive(supervisor, visit, *, barcode, collected_at=None):
    first, absent = visit.requirements()
    now = timezone.now()
    dispatch(
        actor=supervisor,
        visit_id=visit.pk,
        reference="EX-MANIFEST",
        dispatched_at=now - timedelta(minutes=1),
        barcodes={first.pk: barcode, absent.pk: ""},
        confirm_omissions=True,
        collected_at=collected_at,
    )
    specimen = visit.specimens.get(requirement=first)
    omitted = visit.specimens.get(requirement=absent)
    assert omitted.status == Specimen.Status.NOT_SENT
    assert omitted.discrepancies.filter(resolved_at__isnull=True).exists()
    return receive(
        actor=supervisor,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        barcode=barcode,
        received_at=now,
        decision=Specimen.Status.ACCEPTED,
        location="Example receiving",
    )


@pytest.fixture
def grouped(team):
    supervisor = staff("supervisor")
    study = create_study(
        actor=supervisor,
        code="MAP-EXAMPLE",
        title="Example mapping study",
        sponsor="Example sponsor",
        label="Version 1",
    )
    for member in (team.manager, team.analyst, team.reviewer):
        add_member(actor=supervisor, study_id=study.pk, user_id=member.pk)
    draft = study.protocols.get()
    scope = dict(actor=supervisor, study_id=study.pk, protocol_id=draft.pk)
    plan = protocols.save_plan(**scope, expected_revision=1, name="Baseline", day=1)
    first = protocols.save_requirement(
        **scope,
        plan_id=plan.pk,
        expected_revision=2,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="MX1",
        unit="AU",
    )
    for revision, (code, fields) in enumerate(
        [
            ("MX2", {"result_format": ResultFormat.CODED, "allowed_codes": ["007", "A-2"]}),
            ("MX3", {"result_format": ResultFormat.QUALITATIVE}),
            ("MX4", {"unit": "AU"}),
            ("MX5", {"unit": "AU"}),
            ("MX6", {"unit": "AU"}),
        ],
        3,
    ):
        protocols.save_requirement(
            **scope,
            plan_id=plan.pk,
            expected_revision=revision,
            container_id=first.pk,
            test_code=code,
            reason="Share the example container",
            **fields,
        )
    protocols.save_requirement(
        **scope,
        plan_id=plan.pk,
        expected_revision=8,
        test_code="MX7",
        specimen_type="Matrix A",
        storage_condition="ambient",
        unit="AU",
    )
    protocols.publish_protocol(**scope, expected_revision=9, reason="Review synthetic plan")

    visit = make_visit(study=study, site=team.visit.participant.site)
    specimen = _receive(supervisor, visit, barcode="EX-SHARED")
    numeric, coded, text, closed, holding, awaiting = specimen.test_requests.order_by(
        "requirement__test_code"
    )
    t = SimpleNamespace(
        manager=team.manager,
        analyst=team.analyst,
        reviewer=team.reviewer,
        supervisor=supervisor,
        scope=dict(actor=team.manager, study_id=study.pk),
        study=study,
        visit=visit,
        numeric=numeric,
    )
    t.releases = [
        release_result(request, t.analyst, t.reviewer, value=value)
        for request, value in zip((numeric, coded, text), ("-0.3400", "007", TEXT), strict=True)
    ]
    disposition = decide_request(
        actor=t.reviewer,
        request_id=closed.pk,
        expected_revision=0,
        expected_sequence=0,
        action=Disposition.CLOSE,
        reason=CLOSED_REASON,
    )
    assert disposition.result_id is None and disposition.actor == t.reviewer
    assert not closed.results().exists()
    submit_result(
        actor=t.analyst,
        request_id=holding.pk,
        expected_revision=0,
        value="41.000",
        qc=Quality.HOLD,
        reason="Example hold",
    )
    submit_result(
        actor=t.analyst,
        request_id=awaiting.pk,
        expected_revision=0,
        value="52.000",
        qc=Quality.PASS,
    )
    configure(t, codes=CODES)
    return t


def _prepare(t):
    return prepare(**t.scope, token=preview(t.manager, t.study).token)


def _step(t, batch, action, reason=""):
    return record_step(
        **t.scope, transfer_id=batch.pk, action=action, reference="EX-STEP", reason=reason
    )


def _utc(instant):
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _previous(row, batch):
    return {
        "batch": str(batch),
        "state": batch.state,
        "specimen": row.result.specimen.barcode,
        "test_code": row.result.test_code,
        "release": str(row.result_id),
        "revision": str(row.result.revision),
        "value": row.result.value,
        "unit": row.result.unit,
    }


def _snapshot(t, batch, amended_visit=None):
    """Build an evaluator fixture from one authorized, checksum-checked batch."""
    example = load_example()
    with one_reading():
        batch = transfer_files(t.manager).select_related("specification").get(pk=batch.pk)
        frozen = list(
            frozen_rows(t.manager, batch).select_related(
                "result__specimen__visit", "result__review"
            )
        )
        layout.verified_csv(batch, frozen)
        rows = []
        for row in frozen:
            result = row.result
            request = result.specimen.test_requests.select_related(
                "requirement__plan__protocol"
            ).get(requirement__test_code=result.test_code)
            requirement = request.requirement
            plan = requirement.plan
            assert plan.pk == result.specimen.visit.plan_id and plan.protocol.published_at
            assert result.entered_by_id == t.analyst.pk
            assert result.review.reviewer_id == t.reviewer.pk
            assert (result.value, result.unit) == (row.cells["result"], row.cells["unit"])
            previous = None
            if row.previous_id is not None:
                prior_batch = transfer_files(t.manager).get(rows__pk=row.previous_id)
                prior_rows = list(frozen_rows(t.manager, prior_batch))
                layout.verified_csv(prior_batch, prior_rows)
                previous = _previous(
                    next(prior for prior in prior_rows if prior.pk == row.previous_id), prior_batch
                )
            rows.append(
                {
                    "ordinal": row.ordinal,
                    "cells": row.cells,
                    "requirement": {
                        "protocol": plan.protocol.label,
                        "visit": plan.name,
                        "timepoint": plan.timepoint,
                        "test_code": requirement.test_code,
                        "material": requirement.specimen_type,
                        "format": requirement.result_format,
                        "unit": requirement.unit,
                        "allowed_codes": requirement.allowed_codes,
                    },
                    "result": {
                        "specimen": result.specimen.barcode,
                        "test_code": result.test_code,
                        "release": str(result.pk),
                        "revision": str(result.revision),
                        "released_at": _utc(result.released_at),
                        "number": format(result.number, "f") if result.number is not None else None,
                        "decimal_places": result.decimal_places,
                        "qualitative": result.qualitative,
                        "code": result.code,
                        "unit": result.unit,
                        "qc": result.qc,
                        "decision": result.review.decision,
                    },
                    "previous": previous,
                }
            )
        example["manifest"] = {
            "batch": str(batch),
            "specification": batch.specification.version,
            "columns": batch.specification.columns,
            "test_codes": batch.specification.test_codes,
            "csv_sha256": batch.checksum,
            "rows": rows,
        }
        site = t.study.study_sites.get(site_id=t.visit.participant.site_id).code

    mapping = example["mapping"]
    mapping["study"] = t.study.code
    mapping["visits"] = []
    visits = [(t.visit, "P-SIM-01", "V-SIM-A")]
    if amended_visit is not None:
        visits.append((amended_visit, "P-SIM-02", "V-SIM-B"))
        mapping["tests"].append(
            {
                "protocol": "Version 2",
                "visit": "Baseline",
                "timepoint": "",
                "test_code": "MX1",
                "format": "qualitative",
                "unit": "",
                "target": "T-SIM-03",
            }
        )
    for visit, subject_id, visit_id in visits:
        mapping["visits"].append(
            {
                "site": site,
                "participant": visit.participant.code,
                "protocol": visit.plan.protocol.label,
                "visit": visit.plan.name,
                "timepoint": visit.plan.timepoint,
                "subject_id": subject_id,
                "visit_id": visit_id,
            }
        )
    return example


def _projection(example):
    report, candidate = evaluate(example)
    assert report["passed"], report["diagnostics"]
    assert report["checked_rows"] == len(example["manifest"]["rows"])
    assert report["failed_rows"] == 0 and report["candidate_sha256"]
    assert [row["source"] for row in candidate["rows"]] == [
        row["cells"] for row in example["manifest"]["rows"]
    ]
    return candidate["rows"]


def _downloads(client, batch):
    csv = client.get(url("download", batch))
    edc = client.get(url("edc-download", batch))
    assert csv.status_code == edc.status_code == 200
    assert layout.checksum(csv.content) == batch.checksum
    header = f"EDC1,{batch},{batch.specification.version},{batch.rows.count()},{batch.checksum}\r\n"
    assert edc.content == header.encode("ascii") + csv.content
    return csv.content, edc.content


def _amend(t):
    draft = protocols.amend_protocol(
        actor=t.supervisor,
        study_id=t.study.pk,
        source_id=t.visit.plan.protocol_id,
        label="Version 2",
        reason="Change the format for future visits",
    )
    scope = dict(actor=t.supervisor, study_id=t.study.pk, protocol_id=draft.pk)
    item = draft.plans.get().requirements.get(test_code="MX1")
    protocols.save_requirement(
        **scope,
        expected_revision=draft.revision,
        plan_id=item.plan_id,
        requirement_id=item.pk,
        test_code=item.test_code,
        specimen_type=item.specimen_type,
        result_format=ResultFormat.QUALITATIVE,
        reason="Use a different observation format",
    )
    protocols.publish_protocol(
        **scope, expected_revision=draft.revision + 1, reason="Review the new version"
    )
    collected_at = timezone.now() - timedelta(minutes=2)
    visit = make_visit(
        study=t.study, site=t.visit.participant.site, scheduled_on=timezone.localdate(collected_at)
    )
    specimen = _receive(t.supervisor, visit, barcode="EX-AMENDED", collected_at=collected_at)
    request = specimen.test_requests.get(requirement__test_code="MX1")
    return visit, release_result(request, t.analyst, t.reviewer, value="Signal ñ"), collected_at


@pytest.mark.requirement("EXC-003")
def test_projection_preserves_original_group_and_delivery_lineage(
    grouped, client, django_assert_num_queries
):
    t = grouped
    client.force_login(t.manager)
    original = _prepare(t)
    _step(t, original, State.SENT)
    _step(t, original, State.ACCEPTED)
    original_bytes = _downloads(client, original)
    original_example = _snapshot(t, original)
    with django_assert_num_queries(0):
        number, coded, text = _projection(original_example)
    assert [r["ordinal"] for r in (number, coded, text)] == [1, 2, 3]
    assert [r["test_code"] for r in (number, coded, text)] == ["MX1", "MX2", "MX3"]
    assert [r["format"] for r in (number, coded, text)] == ["numeric", "coded", "qualitative"]
    for row, release, literal in zip(
        (number, coded, text), t.releases, ("-0.3400", "007", TEXT), strict=True
    ):
        assert row["source"]["specimen"] == "EX-SHARED"
        assert row["source"]["result"] == literal
        assert row["source"]["release"] == str(release.pk) and row["source"]["revision"] == "1"
        assert row["source"]["change"] == "NEW" and row["collected_at"] == ""
    assert [r["value"] for r in (number, coded, text)] == ["-0.3400", "C-SIM-X", TEXT]
    assert number["source"]["unit"] == "AU" and number["unit"] == "U-SIM-A"
    assert number["key"] == ["S-SIM-07", "P-SIM-01", "V-SIM-A", "T-SIM-01"]
    for content in original_bytes:
        assert all(value not in content for value in (b"EX4", b"EX5", b"EX6", b"EX7"))
        assert CLOSED_REASON.encode() not in content

    pending = submit_result(
        actor=t.analyst,
        request_id=t.numeric.pk,
        expected_revision=1,
        value="-0.41000",
        qc=Quality.PASS,
        reason="Correct the original numeric observation",
    )
    assert preview(t.manager, t.study) is None
    assert list(frozen_rows(t.manager, original).values_list("release_changed", flat=True)) == [
        True,
        False,
        False,
    ]
    t.analyst.groups.add(Group.objects.get(name="reviewer"))
    with pytest.raises(PermissionDenied, match="Another person"):
        review_result(
            actor=t.analyst, request_id=t.numeric.pk, expected_revision=2, decision=Decision.RELEASE
        )

    amended_visit, amended, collected_at = _amend(t)
    assert amended_visit.plan.protocol.label == "Version 2"
    configure(
        t,
        version=1,
        codes=CODES | {"MX1": "REVISED1"},
        headers=layout.DEFAULT_HEADERS | {"result": "EXACT_OBSERVATION"},
    )
    voided = _prepare(t)
    assert list(frozen_rows(t.manager, voided).values_list("result_id", flat=True)) == [amended.pk]
    _step(t, voided, State.VOID, "Unsent example preparation")
    assert client.get(url("download", voided)).status_code == 404
    assert client.get(url("edc-download", voided)).status_code == 404

    review_result(
        actor=t.reviewer,
        request_id=t.numeric.pk,
        expected_revision=pending.revision,
        decision=Decision.RELEASE,
    )
    mixed = _prepare(t)
    new_row, corrected_row = frozen_rows(t.manager, mixed)
    assert new_row.result_id == amended.pk and new_row.previous_id is None
    assert corrected_row.result_id == pending.pk
    assert corrected_row.previous == frozen_rows(t.manager, original).get(ordinal=1)
    mixed_example = _snapshot(t, mixed, amended_visit)
    new, corrected = _projection(mixed_example)
    assert new["test_code"] == corrected["test_code"] == "MX1"
    assert new["source"]["protocol"] == "Version 2" and new["format"] == "qualitative"
    assert new["source"]["change"] == "NEW" and new["source"]["prior_batch"] == ""
    assert new["source"]["revision"] == "1" and new["collected_at"] == _utc(collected_at)
    assert new["key"] == ["S-SIM-07", "P-SIM-02", "V-SIM-B", "T-SIM-03"]
    assert corrected["source"]["protocol"] == "Version 1" and corrected["format"] == "numeric"
    assert corrected["source"]["change"] == "CORRECTION" and corrected["value"] == "-0.41000"
    assert corrected["key"] == number["key"] and corrected["source"]["revision"] == "2"
    assert corrected["source"]["prior_batch"] == str(original)
    assert corrected["source"]["prior_release"] == number["source"]["release"]
    assert corrected["source"]["prior_revision"] == number["source"]["revision"]
    assert corrected["source"]["test"] == "REVISED1" and number["source"]["test"] == "EX1"
    assert mixed_example["manifest"]["specification"] == 2

    _step(t, mixed, State.SENT)
    archive = _downloads(client, mixed)
    target = dict(**t.scope, transfer_id=mixed.pk)
    reply = receipt(mixed, rows=[(str(amended.pk), "accepted"), (str(pending.pk), "rejected")])
    issue, created = compare_acknowledgement(**target, content=reply, edc=True)
    assert created and issue.edc_receipt == 1 and issue.outstanding
    review = review_acknowledgement(**target, acknowledgement_id=issue.pk, reason="Example review")
    clean, created = compare_acknowledgement(**target, content=receipt(mixed, 2), edc=True)
    assert created and clean.edc_receipt == 2 and not clean.outstanding
    _step(t, mixed, State.REJECTED, "Example file rejected")
    replacement = _prepare(t)
    replacement_example = _snapshot(t, replacement, amended_visit)
    replacement_rows = _projection(replacement_example)
    for reissued, prior in zip(replacement_rows, (new, corrected), strict=True):
        cells = reissued["source"]
        assert reissued["key"] == prior["key"] and reissued["value"] == prior["value"]
        assert cells["change"] == "REISSUE" and cells["prior_batch"] == str(mixed)
        assert cells["release"] == cells["prior_release"] == prior["source"]["release"]
        assert cells["revision"] == cells["prior_revision"] == prior["source"]["revision"]
    _step(t, replacement, State.SENT)

    # Supply a matching checksum so the evaluator must check the predecessor's identity.
    wrong_sibling = deepcopy(mixed_example)
    bad_row = wrong_sibling["manifest"]["rows"][1]
    sibling = frozen_rows(t.manager, original).get(ordinal=2)
    bad_row["previous"] = _previous(sibling, transfer_files(t.manager).get(pk=original.pk))
    bad_row["cells"].update(
        prior_release=str(sibling.result_id), prior_revision=sibling.cells["revision"]
    )
    altered = [
        TransferRow(ordinal=row["ordinal"], cells=row["cells"])
        for row in wrong_sibling["manifest"]["rows"]
    ]
    wrong_sibling["manifest"]["csv_sha256"] = layout.checksum(
        layout.csv_bytes(mixed.specification, altered)
    )
    audit = list(AuditEvent.objects.values())
    access = list(AccessRecord.objects.order_by("pk").values())
    with django_assert_num_queries(0):
        report, candidate = evaluate(wrong_sibling)
    assert not report["passed"] and candidate is None
    assert ("lineage", corrected_row.ordinal) in {
        (item["code"], item["ordinal"]) for item in report["diagnostics"]
    }
    replayed, created = compare_acknowledgement(**target, content=reply, edc=True)
    assert replayed == issue and not created
    assert replayed.review == review and review.actor == t.manager
    assert list(AuditEvent.objects.values()) == audit
    assert list(AccessRecord.objects.order_by("pk").values()) == access
    assert _snapshot(t, original) == original_example
    assert _projection(_snapshot(t, original)) == [number, coded, text]
    assert _downloads(client, original) == original_bytes
    assert _downloads(client, mixed) == archive


def test_protected_snapshot_needs_current_named_grant_and_verified_bytes(
    grouped, client, monkeypatch, django_assert_num_queries
):
    t = grouped
    batch = _prepare(t)
    _step(t, batch, State.SENT)
    paths = [url("download", batch), url("edc-download", batch)]
    outsider = staff("data_manager", "outside-example")
    client.force_login(outsider)
    assert not frozen_rows(outsider, batch).exists()
    assert [client.get(path).status_code for path in paths] == [404, 404]
    with pytest.raises(PermissionDenied):
        frozen_rows(t.analyst, batch).exists()
    client.force_login(t.manager)
    archive = _downloads(client, batch)
    original_example = _snapshot(t, batch)
    file_reads = AccessRecord.objects.filter(kind=AccessKind.FILE).order_by("pk")
    assert list(file_reads.values_list("account_id", "object_id")) == [
        (t.manager.pk, str(batch.pk)),
        (t.manager.pk, str(batch.pk)),
    ]

    release_result(t.numeric, t.analyst, t.reviewer, value="-0.4300", reason="Example correction")
    unprotected_token = preview(t.manager, t.study).token
    t.supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))

    def decide(intent, **target):
        action = dict(actor=t.supervisor, study_id=t.study.pk, intent=intent, **target)
        return masking.decide(
            **action, token=masking.confirmation_token(**action), reason="Example scope decision"
        )

    decide("protect", test_code="MX4")
    assert [client.get(path).status_code for path in paths] == [404, 404]
    assert not frozen_rows(t.manager, batch).exists()
    with pytest.raises(Transfer.DoesNotExist):
        _snapshot(t, batch)
    with pytest.raises(PermissionDenied):
        prepare(**t.scope, token=unprotected_token)
    assert file_reads.count() == 2

    grant = decide("grant", user_id=t.manager.pk)
    assert grant.granted and grant.user_id == t.manager.pk
    with pytest.raises(ValidationError, match="latest rows"):
        prepare(**t.scope, token=unprotected_token)
    assert _downloads(client, batch) == archive
    assert file_reads.count() == 4
    example = _snapshot(t, batch)
    assert example == original_example

    corrupted = deepcopy(example)
    corrupted["manifest"]["csv_sha256"] = "0" * 64
    audit = list(AuditEvent.objects.values())
    access = list(AccessRecord.objects.order_by("pk").values())
    with django_assert_num_queries(0):
        expected = _projection(example)
        report, candidate = evaluate(corrupted)
    assert len(expected) == 3
    assert not report["passed"] and candidate is None and report["candidate_sha256"] is None
    assert "csv_checksum" in {diagnostic["code"] for diagnostic in report["diagnostics"]}

    with monkeypatch.context() as patch:
        patch.setattr(layout, "csv_bytes", lambda *_: archive[0] + b"corrupted")
        with pytest.raises(layout.FrozenFileMismatch):
            _snapshot(t, batch)
        assert [client.get(path).status_code for path in paths] == [403, 403]
    assert list(AuditEvent.objects.values()) == audit
    assert list(AccessRecord.objects.order_by("pk").values()) == access
    assert _snapshot(t, batch) == original_example
    assert _downloads(client, batch) == archive

    decide("revoke", user_id=t.manager.pk)
    assert not frozen_rows(t.manager, batch).exists()
    assert [client.get(path).status_code for path in paths] == [404, 404]
    assert file_reads.count() == 6
