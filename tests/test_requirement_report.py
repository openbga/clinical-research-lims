"""Exercise real pytest collection, phase outcomes and the offline report together."""

import json
import os
import subprocess
import sys
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core.requirements import REQUIREMENTS


def run_pytest(tmp_path, settings, source, *options):
    (tmp_path / "test_example.py").write_text("import pytest\n" + source)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tools.requirement_run", "-q", *options],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(settings.BASE_DIR),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_ADDOPTS": "",
        },
        capture_output=True,
        text=True,
    )


def report(path):
    output = StringIO()
    call_command("requirement_report", str(path), stdout=output)
    return output.getvalue()


def test_release_collection_rejects_unknown_ids_even_before_deselection(tmp_path, settings):
    result = run_pytest(
        tmp_path,
        settings,
        """
@pytest.mark.requirement("RES-001", "UNKNOWN")
def test_typo():
    pass
""",
        "-k",
        "other",
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "test_example.py::test_typo: unknown requirement 'UNKNOWN'" in result.stderr


def test_each_collected_case_and_gap_is_visible_even_in_a_failed_run(tmp_path, settings):
    path = tmp_path / "run.json"
    result = run_pytest(
        tmp_path,
        settings,
        """
@pytest.mark.requirement("REC-001", "TRF-001")
@pytest.mark.parametrize("case", [1, 2])
def test_receipt(case):
    assert case == 1, "private failure detail"

@pytest.fixture
def broken():
    yield
    raise RuntimeError("private error detail")

@pytest.mark.requirement("RES-001")
def test_error(broken):
    pass

@pytest.mark.requirement("RES-001")
def test_skip():
    pytest.skip("private skip reason")

@pytest.mark.requirement("RES-001")
@pytest.mark.xfail
def test_expected_failure():
    assert False

@pytest.mark.requirement("RES-002")
def test_omitted():
    pass

def test_unlinked():
    pass
""",
        "--requirement-run",
        str(path),
        "-k",
        "not omitted",
    )
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
    saved = path.read_text()
    assert "private" not in saved and "test_unlinked" not in saved
    text = report(path)
    assert json.loads(saved)["revision"] in text and "pytest exit code 1" in text
    assert "Each laboratory validates its own deployment" in text
    headings = [line for line in text.splitlines() if line.startswith("### ")]
    assert headings == list(
        dict.fromkeys(f"### {workflow}" for workflow, _ in REQUIREMENTS.values())
    )
    for code, (_, statement) in REQUIREMENTS.items():
        assert f"**{code}** {statement}" in text
    assert text.count("passed   test_example.py::test_receipt[1]") == 2
    assert text.count("failed   test_example.py::test_receipt[2]") == 2
    assert "error    test_example.py::test_error" in text
    assert "skipped  test_example.py::test_skip" in text
    assert "xfailed  test_example.py::test_expected_failure" in text
    assert "not run  test_example.py::test_omitted" in text
    assert text.count("No linked test collected") == len(REQUIREMENTS) - 4

    contradictory = json.loads(saved)
    contradictory["exit_code"] = 0
    path.write_text(json.dumps(contradictory))
    with pytest.raises(CommandError, match="valid requirement run"):
        report(path)


def test_report_refuses_missing_damaged_or_incompatible_evidence(tmp_path):
    path = tmp_path / "run.json"
    with pytest.raises(CommandError, match="valid requirement run"):
        report(path)
    path.write_text("{")
    with pytest.raises(CommandError, match="valid requirement run"):
        report(path)
    path.write_text('{"catalog": {}}')
    with pytest.raises(CommandError, match="Requirements differ"):
        report(path)


def test_summary_counts_requirements_once_per_workflow(tmp_path, monkeypatch):
    catalog = {
        "A1": ("First", "All cases pass."),
        "A2": ("First", "A failure takes precedence over a skip."),
        "A3": ("First", "An error takes precedence over a pass."),
        "A4": ("First", "One case was skipped."),
        "B1": ("Second", "No test was collected."),
        "B2": ("Second", "The test was deselected."),
        "B3": ("Second", "The test failed as expected."),
        "B4": ("Second", "The test passed unexpectedly."),
    }
    monkeypatch.setattr("core.management.commands.requirement_report.REQUIREMENTS", catalog)
    run = {
        "catalog": catalog,
        "revision": "a" * 40,
        "started": "2026-12-21T10:00:00+00:00",
        "exit_code": 1,
        "tests": {
            "test_shared[1]": {"requirements": ["A1", "A3", "A4"], "outcome": "passed"},
            "test_shared[2]": {"requirements": ["A1"], "outcome": "passed"},
            "test_skip": {"requirements": ["A2", "A4"], "outcome": "skipped"},
            "test_failure": {"requirements": ["A2"], "outcome": "failed"},
            "test_error": {"requirements": ["A3"], "outcome": "error"},
            "test_omitted": {"requirements": ["B2"], "outcome": "not run"},
            "test_expected": {"requirements": ["B3"], "outcome": "xfailed"},
            "test_unexpected": {"requirements": ["B4"], "outcome": "xpassed"},
        },
    }
    path = tmp_path / "run.json"
    path.write_text(json.dumps(run))
    text = report(path)
    summary, details = text.split("### First")
    assert [line for line in summary.splitlines() if line.startswith("|")] == [
        "| Workflow | All passed | Failure or error | Incomplete | No tests collected |",
        "| --- | ---: | ---: | ---: | ---: |",
        "| First | 1 | 2 | 1 | 0 |",
        "| Second | 0 | 0 | 3 | 1 |",
    ]
    assert details.count("passed   test_shared[1]") == 3
    assert "**B1** No test was collected.\n\n**No linked test collected**" in details

    output = StringIO()
    with pytest.raises(CommandError) as error:
        call_command("requirement_report", str(path), "--check", stdout=output)
    assert output.getvalue() == text
    assert str(error.value).splitlines() == [
        "Requirement check failed.",
        "pytest exit code 1",
        "Failure or error: A2, A3",
        "Incomplete: A4, B2, B3, B4",
        "No tests collected: B1",
    ]


def save_run(tmp_path, tests, exit_code, revision="a" * 40):
    run = {
        "catalog": REQUIREMENTS,
        "revision": revision,
        "started": "2026-12-21T10:00:00+00:00",
        "exit_code": exit_code,
        "tests": tests,
    }
    path = tmp_path / "run.json"
    path.write_text(json.dumps(run))
    return path


@pytest.mark.parametrize(
    ("outcome", "exit_code"),
    [
        ("passed", 0),
        ("passed", 1),  # A failure outside the linked tests still fails the run.
        ("failed", 1),
        ("error", 1),
        ("skipped", 0),
        ("xfailed", 0),
        ("xpassed", 0),
        ("not run", 0),
        (None, 0),  # No test collected for the last requirement.
    ],
)
def test_check_requires_a_successful_run_and_complete_coverage(tmp_path, outcome, exit_code):
    *others, last = REQUIREMENTS
    tests = {
        "test_shared": {
            "requirements": list(REQUIREMENTS) if outcome else others,
            "outcome": "passed",
        }
    }
    if outcome:
        tests["test_last"] = {"requirements": [last], "outcome": outcome}
    path = save_run(tmp_path, tests, exit_code)
    expected = report(path)
    output = StringIO()
    if outcome == "passed" and exit_code == 0:
        call_command("requirement_report", str(path), "--check", stdout=output)
    else:
        with pytest.raises(CommandError, match="Requirement check failed") as error:
            call_command("requirement_report", str(path), "--check", stdout=output)
        message = str(error.value)
        assert ("pytest exit code 1" in message) == bool(exit_code)
        if outcome == "passed":
            assert message.splitlines() == ["Requirement check failed.", "pytest exit code 1"]
        else:
            assert message.endswith(last)
    assert output.getvalue() == expected


@pytest.mark.parametrize("options", [(), ("--check",)])
@pytest.mark.parametrize("revision", ["a" * 40, "b" * 40, "a" * 40 + " (local changes)"])
def test_expected_revision_requires_a_clean_match(tmp_path, revision, options):
    tests = {"test_all": {"requirements": list(REQUIREMENTS), "outcome": "passed"}}
    path = save_run(tmp_path, tests, 0, revision)
    expected = report(path)
    output = StringIO()
    args = ("requirement_report", str(path), *options, "--expect-revision", "A" * 40)
    if revision == "a" * 40:
        call_command(*args, stdout=output)
    else:
        with pytest.raises(CommandError, match="Expected a clean run") as error:
            call_command(*args, stdout=output)
        assert revision in str(error.value)
    assert output.getvalue() == expected


def test_revision_check_is_independent_of_test_outcomes(tmp_path):
    path = save_run(tmp_path, {}, 1)
    expected = report(path)
    args = ("requirement_report", str(path), "--expect-revision", "a" * 40)
    output = StringIO()
    call_command(*args, stdout=output)
    assert output.getvalue() == expected
    with pytest.raises(CommandError, match="Requirement check failed"):
        call_command(*args, "--check", stdout=StringIO())


@pytest.mark.parametrize("sha", ["", "abcdef0", "g" * 40, "a" * 40 + " (local changes)"])
def test_expected_revision_must_be_a_full_sha(tmp_path, sha):
    with pytest.raises(CommandError, match="--expect-revision requires"):
        call_command("requirement_report", str(tmp_path / "run.json"), "--expect-revision", sha)


def test_expected_links_detect_a_case_excluded_by_path_even_when_check_passes(tmp_path, settings):
    reference = tmp_path / "collection.json"
    run = tmp_path / "run.json"
    source = f"""
@pytest.mark.requirement(*{list(REQUIREMENTS)!r})
@pytest.mark.parametrize("case", [1, 2])
def test_shared(case):
    pass
"""
    collected = run_pytest(
        tmp_path, settings, source, "--collect-only", "--requirement-run", str(reference)
    )
    assert collected.returncode == 0, collected.stdout
    filtered = run_pytest(
        tmp_path, settings, source, "test_example.py::test_shared[1]", "--requirement-run", str(run)
    )
    assert filtered.returncode == 0, filtered.stdout
    args = ("requirement_report", str(run), "--check")
    output = StringIO()
    call_command(*args, stdout=output)
    checked = StringIO()
    with pytest.raises(CommandError, match="Missing") as error:
        call_command(*args, "--expect-links", str(reference), stdout=checked)
    assert "RES-004 test_example.py::test_shared[2]" in str(error.value)
    assert "test_shared[1]" not in str(error.value)
    assert checked.getvalue() == output.getvalue()

    complete = tmp_path / "complete.json"
    result = run_pytest(tmp_path, settings, source, "--requirement-run", str(complete))
    assert result.returncode == 0, result.stdout
    output = StringIO()
    call_command(
        "requirement_report",
        str(complete),
        "--expect-links",
        str(reference),
        "--check",
        stdout=output,
    )
    assert output.getvalue() == report(complete)


def test_expected_links_compare_each_requirement_even_with_the_same_cases(tmp_path):
    tests = {
        "test_one": {"requirements": ["REC-001", "REC-002"], "outcome": "passed"},
        "test_two": {"requirements": ["REC-001"], "outcome": "passed"},
    }
    reference = save_run(tmp_path, tests, 0).rename(tmp_path / "reference.json")
    tests["test_one"], tests["test_two"] = tests["test_two"], tests["test_one"]
    run = save_run(tmp_path, tests, 0)
    with pytest.raises(CommandError) as error:
        call_command(
            "requirement_report", str(run), "--expect-links", str(reference), stdout=StringIO()
        )
    assert "Missing REC-002 test_one" in str(error.value)
    assert "Unexpected REC-002 test_two" in str(error.value)
    assert "REC-001" not in str(error.value)


def test_reference_run_must_be_valid_and_match_any_expected_revision(tmp_path):
    tests = {"test_one": {"requirements": ["REC-001"], "outcome": "not run"}}
    reference = save_run(tmp_path, tests, 0, "b" * 40).rename(tmp_path / "reference.json")
    run = save_run(tmp_path, tests, 0)
    args = ("requirement_report", str(run), "--expect-links", str(reference))
    call_command(*args, stdout=StringIO())
    with pytest.raises(CommandError, match="--expect-links.*Expected a clean run"):
        call_command(*args, "--expect-revision", "a" * 40, stdout=StringIO())
    reference.write_text("{")
    with pytest.raises(CommandError, match="--expect-links.*valid requirement run"):
        call_command(*args, stdout=StringIO())
