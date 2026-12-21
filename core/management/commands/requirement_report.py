"""Render a single pytest run without importing pytest or consulting study records."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.requirements import REQUIREMENTS

OUTCOMES = ("passed", "failed", "error", "skipped", "xfailed", "xpassed", "not run")

CATEGORIES = {
    "passed": "All passed",
    "failed": "Failure or error",
    "incomplete": "Incomplete",
    "missing": "No tests collected",
}


def requirement_category(cases):
    outcomes = {outcome for outcome, _ in cases}
    if not outcomes:
        return "missing"
    if outcomes & {"failed", "error"}:
        return "failed"
    if outcomes == {"passed"}:
        return "passed"
    return "incomplete"


def check_coverage(status, categories):
    problems = []
    if status:
        problems.append(f"pytest exit code {status}")
    grouped = defaultdict(list)
    for code, category in categories.items():
        if category != "passed":
            grouped[category].append(code)
    for category, label in CATEGORIES.items():
        if category in grouped:
            problems.append(f"{label}: {', '.join(grouped[category])}")
    if problems:
        raise CommandError("Requirement check failed.\n" + "\n".join(problems))


def workflow_summary(categories):
    counts = defaultdict(Counter)
    for code, (workflow, _) in REQUIREMENTS.items():
        counts[workflow][categories[code]] += 1
    yield "| Workflow | " + " | ".join(CATEGORIES.values()) + " |"
    yield "| --- | ---: | ---: | ---: | ---: |"
    for workflow, row in counts.items():
        yield f"| {workflow} | " + " | ".join(str(row[key]) for key in CATEGORIES) + " |"


@dataclass
class Run:
    revision: str
    started: datetime
    status: int
    links: dict[str, list[tuple[str, str]]]

    def pairs(self):
        return {(code, node) for code, cases in self.links.items() for _, node in cases}


def parse_run(run):
    if run["catalog"] != {code: list(fields) for code, fields in REQUIREMENTS.items()}:
        raise CommandError("Requirements differ. Use the checkout that produced this run.")
    revision = run["revision"]
    started = datetime.fromisoformat(run["started"])
    status = run["exit_code"]
    if not re.fullmatch(r"[a-f0-9]{40}( \(local changes\))?", revision):
        raise ValueError
    if type(status) is not int or status not in (0, 1) or not started.tzinfo:
        raise ValueError

    links = {code: [] for code in REQUIREMENTS}
    for node, test in sorted(run["tests"].items()):
        outcome = test["outcome"]
        ids = test["requirements"]
        if not node.isprintable() or not node or outcome not in OUTCOMES:
            raise ValueError
        if not isinstance(ids, list) or not ids or (not status and outcome in ("error", "failed")):
            raise ValueError
        for code in ids:
            links[code].append((outcome, node))

    return Run(revision, started, status, links)


def read_run(path):
    try:
        return parse_run(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise CommandError("Cannot read a valid requirement run.") from error


def check_revision(run, expected):
    if expected is not None and run.revision != expected.lower():
        raise CommandError(f"Expected a clean run at {expected}, recorded {run.revision}.")


def check_links(run, path, expect_revision):
    try:
        reference = read_run(path)
        check_revision(reference, expect_revision)
    except CommandError as error:
        raise CommandError(f"--expect-links: {error}") from error
    expected = reference.pairs()
    actual = run.pairs()
    if expected != actual:
        differences = [
            *(f"Missing {code} {node}" for code, node in sorted(expected - actual)),
            *(f"Unexpected {code} {node}" for code, node in sorted(actual - expected)),
        ]
        raise CommandError("Requirement links differ.\n" + "\n".join(differences))


def render(run):
    links = run.links
    categories = {code: requirement_category(cases) for code, cases in links.items()}
    lines = [
        "## OpenBGA Clinical Research LIMS requirement report",
        "",
        f"Revision `{run.revision}`  ",
        f"Run started {run.started.isoformat()}  ",
        f"pytest exit code {run.status}",
        "",
        "This report lists project tests collected in this run. "
        "Each laboratory validates its own deployment.",
        "",
        "Each requirement counts once. Any failure or error takes precedence. "
        "Otherwise, evidence is incomplete if a linked test was skipped, marked xfailed or "
        "xpassed, or collected without running.",
        "",
        *workflow_summary(categories),
    ]
    section = None
    for code, (workflow, statement) in REQUIREMENTS.items():
        if section != workflow:
            lines.extend(["", f"### {workflow}"])
            section = workflow
        lines.extend(["", f"**{code}** {statement}", ""])
        if links[code]:
            lines.extend(f"    {outcome:<8} {node}" for outcome, node in links[code])
        else:
            lines.append("**No linked test collected**")
    return "\n".join(lines), categories


class Command(BaseCommand):
    help = "Write a Markdown report from a pytest --requirement-run file."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("run", type=Path)
        parser.add_argument(
            "--check",
            action="store_true",
            help="After printing, fail unless pytest succeeded and every requirement passed.",
        )
        parser.add_argument(
            "--expect-revision",
            metavar="SHA",
            help="Require each input to record this full commit SHA without local changes.",
        )
        parser.add_argument(
            "--expect-links",
            type=Path,
            metavar="FILE",
            help="Require the same requirement IDs per test case as in this reference run.",
        )

    def handle(self, *args, run, check, expect_revision, expect_links, **options):
        if expect_revision is not None and not re.fullmatch(r"[a-fA-F0-9]{40}", expect_revision):
            raise CommandError("--expect-revision requires a full 40-digit hexadecimal commit SHA.")
        evidence = read_run(run)
        report, categories = render(evidence)
        try:
            check_revision(evidence, expect_revision)
            if expect_links is not None:
                check_links(evidence, expect_links, expect_revision)
            if check:
                check_coverage(evidence.status, categories)
        except CommandError:
            self.stdout.write(report)
            raise
        return report
