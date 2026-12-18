"""The offline command has no study inputs or application dependency."""

import csv
import io
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from tools import submission_evaluation as evaluation

SCRIPT = Path(evaluation.__file__)
REPORT = "52021fec444879f308e4c0fa0c020f31826ec541e7f23a23f860f3f42e1d7099"
EXPORT = "1b1011fe232513bf90113d254057b2bb0257c30e6033305337cde2ef68865073"


def _run(folder, *options, locale="C", zone="UTC"):
    # Isolated Python with no site packages, running outside the project.
    return subprocess.run(
        [sys.executable, "-I", "-S", SCRIPT, "--output-dir", folder, *options],
        cwd=folder.parent,
        capture_output=True,
        env={"LC_ALL": locale, "TZ": zone},
    )


def test_replay_with_and_without_export(tmp_path):
    first, second, report_only = (tmp_path / name for name in ("first", "second", "summary"))
    assert _run(first, "--export").returncode == 0
    assert _run(second, "--export", locale="de_DE.UTF-8", zone="Pacific/Auckland").returncode == 0
    assert _run(report_only).returncode == 0
    report = (first / "evaluation.json").read_bytes()
    candidate = (first / "fixture-export.json").read_bytes()
    assert sha256(report).hexdigest() == REPORT
    assert sha256(candidate).hexdigest() == EXPORT
    assert (second / "fixture-export.json").read_bytes() == candidate
    assert (second / "evaluation.json").read_bytes() == report
    assert list(report_only.iterdir()) == [report_only / "evaluation.json"]
    assert (report_only / "evaluation.json").read_bytes() == report
    for content in (report, candidate):
        assert content.endswith(b"}\n") and b"\r" not in content
    assert "café".encode() in candidate
    assert _run(first, "--export").returncode == 2
    assert (first / "evaluation.json").read_bytes() == report
    assert (first / "fixture-export.json").read_bytes() == candidate


def test_no_arbitrary_inputs_or_existing_paths(tmp_path):
    target = tmp_path / "evidence"
    for option in ("--input", "--guide", "--exp"):
        error = _run(target, option, "unused-content")
        assert error.returncode == 2 and not target.exists()
        assert b"unused-content" not in error.stderr
    target.write_text("earlier evidence")
    assert _run(target).returncode == 2
    assert target.read_text() == "earlier evidence"
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    assert _run(link).returncode == 2 and not (tmp_path / "evaluation.json").exists()


def test_publish_failure_leaves_no_partial_candidate(tmp_path, monkeypatch):
    link = os.link

    def interrupted(source, path):
        if path.name == "fixture-export.json":
            raise OSError
        link(source, path)

    monkeypatch.setattr(os, "link", interrupted)
    output = tmp_path / "run"
    assert evaluation.main(["--output-dir", str(output), "--export"]) == 2
    assert list(output.iterdir()) == [output / "evaluation.json"]


@pytest.mark.parametrize(
    ("bad", "code", "rule"),
    [
        (b"\xff", "unreadable", "fixtures"),
        (b"unreadable content", "unreadable", "fixtures"),
        (b"NaN", "invalid", "example"),
        (None, "duplicate", "json_key"),
    ],
)
def test_unreadable_fixtures_fail_closed(tmp_path, monkeypatch, capsys, bad, code, rule):
    fixtures = tmp_path / "fixtures"
    shutil.copytree(evaluation.FIXTURES, fixtures)
    monkeypatch.setattr(evaluation, "FIXTURES", fixtures)
    assert evaluation.evaluate(evaluation.load_example())[0]["passed"]
    guide = fixtures / "guide.json"
    if bad is None:
        bad = guide.read_bytes().replace(b'"version": 1', b'"version": 1, "version": 1')
    guide.write_bytes(bad)
    output = tmp_path / "run"
    assert evaluation.main(["--output-dir", str(output), "--export"]) == 1
    assert list(output.iterdir()) == [output / "evaluation.json"]
    report = json.loads((output / "evaluation.json").read_bytes())
    assert not report["passed"]
    assert report["diagnostics"] == [{"code": code, "rule": rule, "ordinal": None}]
    assert capsys.readouterr() == ("", "")


@pytest.fixture
def example():
    return evaluation.load_example()


def test_evidence_binds_frozen_rows_and_invented_rules(example):
    report, candidate = evaluation.evaluate(example)
    assert report["passed"] and not report["diagnostics"]
    assert report["candidate_sha256"] == EXPORT
    assert report["checked_rows"] == 3 and report["failed_rows"] == 0
    assert (
        report["excluded_count"] == 3
        and report["excluded_fields"] == example["guide"]["excluded_fields"]
    )
    assert report["versions"] == {"guide": 1, "mapping": 1, "terms": 1}
    assert report["sha256"] == {
        path.stem: sha256(path.read_bytes()).hexdigest()
        for path in evaluation.FIXTURES.glob("*.json")
    }
    assert report["csv_sha256"] == example["manifest"]["csv_sha256"]
    assert report["batch"] == candidate["batch"] == "TR-000042" and report["specification"] == 2
    rows = example["manifest"]["rows"]
    assert report["inventory"] == [
        {"ordinal": row["ordinal"], "sha256": evaluation.digest(row)} for row in rows
    ]
    projected = candidate["rows"]
    assert [r["source"] for r in projected] == [r["cells"] for r in rows]
    assert [r["key"] for r in projected] == [
        ["S-SIM-07", "P-SIM-01", "V-SIM-A", f"T-SIM-0{i}"] for i in (1, 2, 3)
    ]
    assert [r["value"] for r in projected] == ["-0.3400", "C-SIM-X", 'Band  "Z", café']
    assert projected[1]["source"]["result"] == "007"
    assert [r["unit"] for r in projected] == ["U-SIM-A", "", ""]
    assert all(r["collected_at"] == "" and r["material"] == "M-SIM-A" for r in projected)


def test_new_version_does_not_change_original_evidence(example):
    before, first = evaluation.evaluate(example)
    revised = deepcopy(example)
    revised["terms"].update(version=2, outcomes=["C-SIM-Z", "C-SIM-Y"])
    revised["mapping"].update(version=2, terms_version=2)
    revised["mapping"]["outcomes"][0]["target"] = "C-SIM-Z"
    after, candidate = evaluation.evaluate(revised)
    assert after["passed"] and candidate["rows"][1]["value"] == "C-SIM-Z"
    assert first["rows"][1]["source"] == candidate["rows"][1]["source"]
    assert after["candidate_sha256"] != before["candidate_sha256"]
    assert {k for k, v in after["sha256"].items() if v != before["sha256"][k]} == {
        "terms",
        "mapping",
    }
    assert evaluation.evaluate(example) == (before, first)


def _refresh_csv(manifest):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(heading for _, heading in manifest["columns"])
    for row in manifest["rows"]:
        writer.writerow(row["cells"][field] for field, _ in manifest["columns"])
    manifest["csv_sha256"] = sha256(stream.getvalue().encode()).hexdigest()


def test_optional_utc_time_and_frozen_layout(example):
    manifest = example["manifest"]
    manifest["columns"][0][1] = "ORIGINAL_STUDY"
    for row in manifest["rows"]:
        row["cells"]["collected_at"] = "2025-03-31T05:00:00.123456Z"
    _refresh_csv(manifest)
    report, candidate = evaluation.evaluate(example)
    assert report["passed"]
    assert all(r["collected_at"] == "2025-03-31T05:00:00.123456Z" for r in candidate["rows"])


def _failed(example, code, rule, ordinal=None):
    report, candidate = evaluation.evaluate(example)
    assert candidate is None and report["candidate_sha256"] is None and not report["passed"]
    assert {"code": code, "rule": rule, "ordinal": ordinal} in report["diagnostics"]
    assert evaluation.evaluate(example) == (report, None)


@pytest.mark.parametrize(
    ("path", "value", "code", "rule"),
    [
        ("guide.version", True, "version", "guide"),
        ("mapping.version", -1, "version", "mapping"),
        ("terms.version", 0, "version", "terms"),
        ("mapping.terms_version", 2, "version", "terms_version"),
        ("mapping.guide_version", 1.0, "version", "guide_version"),
        ("guide.numeric", "multiply", "conversion", "numeric"),
        ("guide.optional", ["result"], "unsupported", "guide"),
        ("mapping.units.0.target", "u-sim-a", "term", "units"),
        ("mapping.materials.0.target", "T-SIM-01", "term", "materials"),
        ("mapping.outcomes.0.target", "C-SIM-x", "term", "outcomes"),
        ("mapping.tests.0.target", "t-sim-01", "unmapped", "test_terms"),
        ("mapping.tests.0.target", "T-SIM-03", "format", "tests"),
        ("mapping.tests.0.unit", "", "unit", "tests"),
        ("mapping.units", [], "unmapped", "units"),
        ("terms.materials", ["M-SIM-A", "M-SIM-A"], "duplicate", "materials"),
        ("manifest.test_codes.MX4", "=formula", "alias", "test_codes"),
        ("manifest.test_codes.MX4", "A" * 41, "alias", "test_codes"),
        ("manifest.specification", True, "batch", "manifest"),
        ("manifest.columns.0.1", "SITE", "duplicate", "columns"),
        ("manifest.csv_sha256", "0" * 64, "csv_checksum", "manifest"),
        ("manifest.rows", [], "count", "rows"),
    ],
)
def test_invalid_contract(example, path, value, code, rule):
    obj = example
    *parents, field = path.split(".")
    for key in parents:
        obj = obj[int(key) if key.isdigit() else key]
    obj[int(field) if field.isdigit() else field] = value
    _failed(example, code, rule)


@pytest.mark.parametrize("table", ["tests", "materials", "units", "outcomes", "visits"])
def test_ambiguous_mapping(example, table):
    rules = example["mapping"][table]
    rules.append(rules[0])
    _failed(example, "duplicate", table)


@pytest.mark.parametrize(
    ("field", "value", "ordinal"),
    [
        ("tests", "mx1", 1),
        ("materials", "matrix a", 1),
        ("outcomes", "missing", 2),
        ("visits", "unscheduled", 1),
    ],
)
def test_missing_coverage_including_unused_allowed_code(example, field, value, ordinal):
    key = {"tests": "test_code", "visits": "visit"}.get(field, "source")
    example["mapping"][field][-1 if field == "outcomes" else 0][key] = value
    _failed(example, "unmapped", field, ordinal)


@pytest.mark.parametrize(
    ("ordinal", "part", "field", "value", "code", "rule"),
    [
        (1, "result", "number", "-0.340000000001", "precision", "result"),
        (1, "result", "decimal_places", 2, "precision", "result"),
        (1, "result", "decimal_places", True, "number", "result"),
        (1, "result", "number", -0.34, "number", "result"),
        (1, "result", "decision", "return", "unreleased", "result"),
        (1, "result", "qc", "hold", "unreleased", "result"),
        (1, "result", "test_code", "MX3", "mismatch", "test_code"),
        (1, "requirement", "protocol", "Version 2", "mismatch", "requirement"),
        (1, "requirement", "unit", "other", "mismatch", "requirement"),
        (1, "cells", "collected_at", "2025-02-31T04:00:00Z", "time", "collected_at"),
        (1, "cells", "participant", "", "text", "participant"),
        (1, "previous", "state", "accepted", "lineage", "reissue"),
        (1, "previous", "value", "-0.34", "lineage", "reissue"),
        (2, "previous", "state", "accepted", "lineage", "batch_state"),
        (2, "previous", "value", "7", "lineage", "previous"),
        (2, "previous", "state", "void", "lineage", "previous"),
        (2, "previous", "test_code", "MX1", "lineage", "previous"),
        (2, "previous", "specimen", "OTHER", "lineage", "previous"),
        (2, "previous", "release", "103", "lineage", "previous"),
        (2, "result", "code", "7", "code", "result"),
        (2, "requirement", "allowed_codes", ["7"], "code", "allowed_codes"),
        (3, "cells", "prior_batch", "TR-000001", "lineage", "new"),
        (3, "result", "qualitative", "changed", "text", "result"),
        (3, "result", "code", "007", "code", "result"),
    ],
)
def test_mismatched_frozen_facts(example, ordinal, part, field, value, code, rule):
    example["manifest"]["rows"][ordinal - 1][part][field] = value
    _failed(example, code, rule, ordinal)


def test_missing_and_extra_facts_are_never_echoed_or_exported(example, monkeypatch, tmp_path):
    rows = example["manifest"]["rows"]
    del rows[0]["cells"]["unit"]
    rows[1]["previous"] = None
    rows[2]["result"]["reason"] = "unwanted explanation"
    monkeypatch.setattr(evaluation, "load_example", lambda: example)
    output = tmp_path / "new"
    assert evaluation.main(["--output-dir", str(output), "--export"]) == 1
    assert list(output.iterdir()) == [output / "evaluation.json"]
    data = (output / "evaluation.json").read_bytes()
    report = json.loads(data)
    assert report["checked_rows"] == report["failed_rows"] == 3
    assert [issue["ordinal"] for issue in report["diagnostics"]] == [None, 1, 2, 3]
    assert b"unwanted explanation" not in data and b"Band" not in data and b"-0.3400" not in data


@pytest.mark.parametrize(
    ("change", "code", "rule"),
    [
        ("ordinal", "order", "ordinal"),
        ("release", "duplicate", "release"),
        ("request", "duplicate", "request"),
        ("key", "collision", "key"),
    ],
)
def test_distinct_sources_and_targets_even_with_matching_checksum(example, change, code, rule):
    manifest = example["manifest"]
    extra = deepcopy(manifest["rows"][-1])
    manifest["rows"].append(extra)
    if change != "ordinal":
        extra["ordinal"] = 4
    if change in ("request", "key"):
        extra["cells"]["release"] = extra["result"]["release"] = "105"
    if change == "key":
        extra["cells"]["specimen"] = extra["result"]["specimen"] = "ANOTHER"
    _refresh_csv(manifest)
    _failed(example, code, rule, 4)


@pytest.mark.parametrize("text", ["two\nlines", "x" * 101, "＝unexpected"])
def test_invalid_qualitative_even_if_the_cells_and_result_agree(example, text):
    manifest = example["manifest"]
    row = manifest["rows"][2]
    row["cells"]["result"] = row["result"]["qualitative"] = text
    _refresh_csv(manifest)
    _failed(example, "text", "result", 3)


@pytest.mark.parametrize("release,ordinal", [("101", 2), ("104", 3)])
def test_predecessor_release_cannot_belong_to_a_sibling(example, release, ordinal):
    manifest = example["manifest"]
    row = manifest["rows"][1]
    row["cells"]["prior_release"] = row["previous"]["release"] = release
    _refresh_csv(manifest)
    _failed(example, "lineage", "release", ordinal)


def test_numeric_correction_needs_a_numeric_predecessor(example):
    manifest = example["manifest"]
    row = manifest["rows"][0]
    row["cells"].update(change="CORRECTION", prior_release="100", revision="2")
    row["result"]["revision"] = "2"
    row["previous"].update(release="100", value="-0.339")
    _refresh_csv(manifest)
    assert evaluation.evaluate(example)[0]["passed"]
    row["previous"]["value"] = "a string"
    _failed(example, "lineage", "previous", 1)


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        ("participant", "specimen"),
        ("material", "specimen"),
        ("barcode_case", "specimen"),
        ("time", "collected_at"),
        ("other_container_time", "collected_at"),
    ],
)
def test_one_visit_per_barcode_and_one_collection_time_per_visit(example, change, rule):
    mapping, manifest = example["mapping"], example["manifest"]
    row = manifest["rows"][2]
    cells = row["cells"]
    if change == "participant":
        cells["participant"] = "LOCAL-09"
        mapping["visits"].append(
            dict(mapping["visits"][0], participant="LOCAL-09", subject_id="P-SIM-02")
        )
    elif change == "material":
        cells["material"] = row["requirement"]["material"] = "Matrix B"
        mapping["materials"].append({"source": "Matrix B", "target": "M-SIM-A"})
    elif change == "barcode_case":
        cells["specimen"] = row["result"]["specimen"] = cells["specimen"].lower()
    else:
        if change == "other_container_time":
            cells["specimen"] = row["result"]["specimen"] = "SIM-BOX-9"
        cells["collected_at"] = "2025-03-31T05:00:00Z"
    _refresh_csv(manifest)
    _failed(example, "mismatch", rule, 3)


@pytest.mark.parametrize(
    ("second", "rule"),
    [
        ({"site": "OTHER", "subject_id": "P-SIM-02"}, "participant"),
        ({"site": "site-sim-03", "participant": "LOCAL-09", "subject_id": "P-SIM-02"}, "site"),
        ({"participant": "local-08", "subject_id": "P-SIM-02"}, "participant"),
        ({"participant": "LOCAL-09", "visit_id": "V-SIM-B"}, "subject_id"),
        ({"visit": "Later", "subject_id": "P-SIM-02"}, "participant"),
        ({"visit": "Later"}, "visit_id"),
    ],
)
def test_crosswalk_cannot_split_or_merge_sources(example, second, rule):
    visits = example["mapping"]["visits"]
    visits.append(visits[0] | second)
    _failed(example, "collision", rule)


def test_one_subject_can_have_distinct_visits_and_collection_times(example):
    mapping, manifest = example["mapping"], example["manifest"]
    mapping["visits"].append(dict(mapping["visits"][0], visit="Later", visit_id="V-SIM-B"))
    mapping["tests"].append(dict(mapping["tests"][2], visit="Later"))
    row = manifest["rows"][2]
    row["cells"]["visit"] = row["requirement"]["visit"] = "Later"
    row["cells"]["specimen"] = row["result"]["specimen"] = "SIM-BOX-9"
    row["cells"]["collected_at"] = "2025-04-03T05:00:00Z"
    _refresh_csv(manifest)
    report, candidate = evaluation.evaluate(example)
    assert report["passed"]
    assert [r["key"][1:3] for r in candidate["rows"]] == [
        ["P-SIM-01", "V-SIM-A"],
        ["P-SIM-01", "V-SIM-A"],
        ["P-SIM-01", "V-SIM-B"],
    ]


@pytest.mark.parametrize("field", ["allowed_codes", "material"])
def test_one_original_requirement_across_participants(example, field):
    mapping, manifest = example["mapping"], example["manifest"]
    mapping["visits"].append(
        dict(mapping["visits"][0], participant="LOCAL-09", subject_id="P-SIM-02")
    )
    other = deepcopy(manifest["rows"][1])
    other.update(ordinal=4, previous=None)
    other["result"].update(release="105", revision="1", specimen="SIM-BOX-9")
    other["cells"].update(
        release="105",
        revision="1",
        specimen="SIM-BOX-9",
        participant="LOCAL-09",
        change="NEW",
        prior_batch="",
        prior_release="",
        prior_revision="",
    )
    manifest["rows"].append(other)
    _refresh_csv(manifest)
    assert evaluation.evaluate(example)[0]["passed"]
    if field == "allowed_codes":
        other["requirement"][field] = ["007"]
    else:
        other["requirement"][field] = other["cells"][field] = "Matrix B"
        mapping["materials"].append({"source": "Matrix B", "target": "M-SIM-A"})
        _refresh_csv(manifest)
    _failed(example, "mismatch", "requirement", 4)
