"""Render a single pytest run without importing pytest or consulting study records."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.requirements import REQUIREMENTS

OUTCOMES = ("passed", "failed", "error", "skipped", "xfailed", "xpassed", "not run")


def workflow_counts(links):
    counts = defaultdict(Counter)
    for code, (workflow, _) in REQUIREMENTS.items():
        outcomes = {outcome for outcome, _ in links[code]}
        if not outcomes:
            category = "missing"
        elif outcomes & {"failed", "error"}:
            category = "failed"
        elif outcomes == {"passed"}:
            category = "passed"
        else:
            category = "incomplete"
        counts[workflow][category] += 1
    return counts


def workflow_summary(counts):
    yield "| Workflow | All passed | Failure or error | Incomplete | No tests collected |"
    yield "| --- | ---: | ---: | ---: | ---: |"
    for workflow, row in counts.items():
        yield (
            f"| {workflow} | {row['passed']} | {row['failed']} | "
            f"{row['incomplete']} | {row['missing']} |"
        )


def render(run):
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

    counts = workflow_counts(links)
    lines = [
        "## OpenBGA Clinical Research LIMS requirement report",
        "",
        f"Revision `{revision}`  ",
        f"Run started {started.isoformat()}  ",
        f"pytest exit code {status}",
        "",
        "This report lists project tests collected in this run. "
        "Each laboratory validates its own deployment.",
        "",
        "Each requirement counts once. Any failure or error takes precedence. "
        "Otherwise, evidence is incomplete if a linked test was skipped, marked xfailed or "
        "xpassed, or collected without running.",
        "",
        *workflow_summary(counts),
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
    passed = status == 0 and sum(row["passed"] for row in counts.values()) == len(REQUIREMENTS)
    return "\n".join(lines), passed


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
            help="Require a run recorded at this full commit SHA without local changes.",
        )

    def handle(self, *args, run, check, expect_revision, **options):
        if expect_revision is not None and not re.fullmatch(r"[a-fA-F0-9]{40}", expect_revision):
            raise CommandError("--expect-revision requires a full 40-digit hexadecimal commit SHA.")
        try:
            evidence = json.loads(run.read_text(encoding="utf-8"))
            report, passed = render(evidence)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise CommandError("Cannot read a valid requirement run.") from error
        if expect_revision is not None and evidence["revision"] != expect_revision.lower():
            self.stdout.write(report)
            raise CommandError(
                f"Expected a clean run at {expect_revision}, recorded {evidence['revision']}."
            )
        if check and not passed:
            self.stdout.write(report)
            raise CommandError(
                "Requirement check failed. Check the pytest exit code and workflow summary."
            )
        return report
