"""Validate links at collection and optionally capture just the evidence needed for a report."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.requirements import REQUIREMENTS


def pytest_addoption(parser):
    parser.addoption(
        "--requirement-run", type=Path, metavar="FILE", help="Save linked test outcomes as JSON."
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "requirement(*ids): product requirements checked by a test")
    config.pluginmanager.register(RequirementRun(config.getoption("requirement_run")))


def revision():
    root = Path(__file__).resolve().parents[1]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=root)
    return commit + (" (local changes)" if dirty else "")


class RequirementRun:
    def __init__(self, path):
        self.path = path
        self.tests = {}
        if path:
            if path.exists():
                raise pytest.UsageError(f"Choose a new file for --requirement-run: {path}")
            self.started = datetime.now(UTC).isoformat()
            try:
                self.revision = revision()
            except (OSError, subprocess.CalledProcessError) as error:
                raise pytest.UsageError("--requirement-run needs a Git checkout.") from error

    def pytest_itemcollected(self, item):
        # Before -m/-k deselection, so an unexecuted test is distinct from a missing link.
        ids = set()
        for mark in item.iter_markers("requirement"):
            if not mark.args or mark.kwargs:
                raise pytest.UsageError(f"{item.nodeid}: expected requirement IDs")
            for code in mark.args:
                if not isinstance(code, str) or code not in REQUIREMENTS:
                    raise pytest.UsageError(f"{item.nodeid}: unknown requirement {code!r}")
                ids.add(code)
        if ids and self.path:
            self.tests[item.nodeid] = {"requirements": sorted(ids), "outcome": "not run"}

    def pytest_runtest_logreport(self, report):
        test = self.tests.get(report.nodeid)
        if not test:
            return
        # A teardown failure must override even a successful call.
        if report.failed:
            test["outcome"] = "failed" if report.when == "call" else "error"
        elif test["outcome"] not in ("failed", "error"):
            if hasattr(report, "wasxfail"):
                test["outcome"] = "xfailed" if report.skipped else "xpassed"
            elif report.skipped or report.when == "call":
                test["outcome"] = report.outcome

    def pytest_sessionfinish(self, exitstatus):
        if not self.path or exitstatus not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
            return
        run = {
            "revision": self.revision,
            "started": self.started,
            "exit_code": int(exitstatus),
            "catalog": REQUIREMENTS,
            "tests": self.tests,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("x", encoding="utf-8") as output:
            json.dump(run, output, indent=2, sort_keys=True)
            output.write("\n")
