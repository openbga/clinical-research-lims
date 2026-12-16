"""Keep candidate checks comprehensive and the Pages build scoped to published files."""

import re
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
    assert set(workflow["on"]) == {"workflow_dispatch", "schedule", "pull_request"}
    assert any(
        "playwright install" in step.get("run", "") for step in workflow["jobs"]["browser"]["steps"]
    )
    assert any(
        "docker compose" in step.get("run", "")
        for step in workflow["jobs"]["container-smoke"]["steps"]
    )
    job = workflow["jobs"]["application"]
    assert job["services"]["postgres"]["image"] == "postgres:17"
    assert "uv run pytest -q" in [step.get("run") for step in job["steps"]]
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    dirs = config["tool"]["pytest"]["ini_options"]["testpaths"]
    registered = {ROOT / name for name in dirs}
    assert registered == {ROOT / "tests", *ROOT.glob("*/tests")}


def test_pages_responds_only_to_release_website_changes_or_a_manual_run():
    events = load_workflow("pages.yml")["on"]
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
    for filename in ("checks.yml", "pages.yml"):
        workflow = load_workflow(filename)
        assert workflow["permissions"] == {"contents": "read"}
        for job in workflow["jobs"].values():
            for step in job["steps"]:
                if action := step.get("uses"):
                    assert re.fullmatch(r"[\w.-]+/[\w.-]+@[a-f0-9]{40}", action)
                    if action.startswith("actions/checkout@"):
                        assert step["with"]["persist-credentials"] == "false"
