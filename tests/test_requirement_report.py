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
