"""Keep candidate checks comprehensive and the Pages build scoped to published files."""

import re
import subprocess
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load_workflow(filename):
    # BaseLoader leaves the YAML 1.2 key 'on' as a string.
    return yaml.load((WORKFLOWS / filename).read_text(), Loader=yaml.BaseLoader)


def test_candidate_verification_includes_the_whole_application_suite():
    workflow = load_workflow("checks.yml")
    assert any(
        "playwright install" in step.get("run", "") for step in workflow["jobs"]["browser"]["steps"]
    )
    assert any(
        "docker compose" in step.get("run", "")
        for step in workflow["jobs"]["container-smoke"]["steps"]
    )
    # Each suite has its own pytest root. Both must validate requirement IDs at collection.
    for root in (ROOT, ROOT / "e2e"):
        assert 'pytest_plugins = ["tools.requirement_run"]' in (root / "conftest.py").read_text()
    job = workflow["jobs"]["application"]
    assert job["services"]["postgres"]["image"] == "postgres:17"
    steps = {step.get("id"): step for step in job["steps"] if "id" in step}
    run = "test-results/requirements.json"
    assert steps["suite"]["run"] == f"uv run pytest -q --requirement-run={run}"
    assert "continue-on-error" not in steps["suite"]
    assert job["steps"][-1]["run"] == (
        f'uv run python manage.py requirement_report {run} >> "$GITHUB_STEP_SUMMARY"'
    )
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    dirs = config["tool"]["pytest"]["ini_options"]["testpaths"]
    registered = {ROOT / name for name in dirs}
    assert registered == {ROOT / "tests", *ROOT.glob("*/tests")}


def test_pages_responds_only_to_release_website_changes_or_a_manual_run():
    workflow = load_workflow("pages.yml")
    assert workflow["jobs"]["deploy"]["if"] == "github.ref == 'refs/heads/main'"
    events = workflow["on"]
    assert set(events) == {"workflow_dispatch", "push"}
    assert events["push"]["branches"] == ["main"]
    paths = set(events["push"]["paths"])
    assert {"website/**", "tools/website/**", "docs/roadmap.md"} <= paths
    assert all(
        p.startswith(("static/", "website/", "tools/website/"))
        or p in {"docs/roadmap.md", ".github/workflows/pages.yml"}
        for p in paths
    )


def test_actions_are_pinned_and_source_checkout_does_not_persist_credentials():
    for filename in ("checks.yml", "pages.yml", "secrets.yml"):
        workflow = load_workflow(filename)
        assert workflow["permissions"] == {"contents": "read"}
        for job in workflow["jobs"].values():
            for step in job["steps"]:
                if action := step.get("uses"):
                    assert re.fullmatch(r"[\w.-]+/[\w.-]+@[a-f0-9]{40}", action)
                    if action.startswith("actions/checkout@"):
                        assert step["with"]["persist-credentials"] == "false"


def test_only_release_candidates_run_application_checks():
    workflow = load_workflow("checks.yml")
    events = workflow["on"]
    assert set(events) == {"push", "pull_request", "workflow_dispatch"}
    assert events["push"]["branches"] == ["develop"]
    assert events["pull_request"]["branches"] == ["main"]
    assert set(events["pull_request"]["types"]) >= {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
        "converted_to_draft",
        "edited",
    }
    assert "pull_request" in workflow["concurrency"]["cancel-in-progress"]
    jobs = workflow["jobs"]
    # A push to develop skips the candidate, so the jobs that need it are skipped too.
    assert "github.event_name == 'pull_request' &&" in jobs["candidate"]["if"]
    assert "!github.event.pull_request.draft" in jobs["candidate"]["if"]
    assert "github.event.changes.base" in jobs["candidate"]["if"]
    gate = jobs["full-result"]
    assert set(gate["needs"]) == {"candidate", "application", "browser", "container-smoke"}
    assert gate["if"] == "always() && needs.candidate.result != 'skipped'"
    assert "deferred checks" in gate["name"]
    assert gate["steps"][0]["run"] == 'test "$SUCCESS" = true'
    for job in gate["needs"]:
        assert f"needs.{job}.result == 'success'" in gate["steps"][0]["env"]["SUCCESS"]
    for job in ("application", "browser", "container-smoke"):
        assert jobs[job]["needs"] == "candidate"
    for job in ("application", "browser"):
        assert "if" not in jobs[job]


def test_a_push_to_develop_runs_the_deploy_check_on_the_demonstration_path():
    """The demonstration deploys develop once the commit's checks pass, so this job gates it."""
    job = load_workflow("checks.yml")["jobs"]["container-smoke"]
    assert job["name"] == "deploy check"
    assert job["if"] == (
        "always() && (needs.candidate.result == 'success' || github.event_name == 'push')"
    )
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    order = [
        "docker compose --profile app up --build --wait web",
        "makemigrations --check --dry-run",
        "reset_demo --noinput --announce-accounts",
        "/health/",
        "/ready/",
    ]
    positions = [runs.index(command) for command in order]
    assert positions == sorted(positions)
    assert "ALLOW_DEMO_RESET=true" in runs


def test_manual_run_refuses_a_stale_candidate():
    workflow = load_workflow("checks.yml")
    assert workflow["on"]["workflow_dispatch"]["inputs"]["candidate"]["required"] == "true"
    verify = workflow["jobs"]["candidate"]["steps"][0]
    assert verify["if"] == "github.event_name == 'workflow_dispatch'"
    assert verify["env"]["CANDIDATE"] == "${{ inputs.candidate }}"
    for sha, expected in (("a" * 40, 0), ("b" * 40, 1)):
        step = subprocess.run(
            ["sh", "-c", verify["run"]], env={"CANDIDATE": "a" * 40, "GITHUB_SHA": sha}
        )
        assert step.returncode == expected


def test_render_services_keep_the_release_branch_when_the_default_changes():
    for path in ("render.yaml", "render.demo.yaml"):
        services = yaml.safe_load((ROOT / path).read_text())["services"]
        assert services and all(service["branch"] == "main" for service in services)


def test_secret_scan_covers_incoming_commits_and_the_integrated_result():
    workflow = load_workflow("secrets.yml")
    for event in ("push", "pull_request"):
        assert set(workflow["on"][event]["branches"]) == {"develop", "main"}
    job = workflow["jobs"]["secrets"]
    assert job["name"] == "secret scan"
    assert job["steps"][0]["with"]["fetch-depth"] == "0"
    assert "--redact" in job["steps"][-1]["run"]
