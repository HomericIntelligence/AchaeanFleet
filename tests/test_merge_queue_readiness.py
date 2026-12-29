"""Regression guards for the required-check merge-queue contract."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

# Live ``homeric-main-baseline`` required contexts inspected for issue #722.
REQUIRED_CONTEXTS = {
    "build",
    "deps/version-sync",
    "install",
    "integration-tests",
    "lint",
    "package",
    "release",
    "schema-validation",
    "security/dependency-scan",
    "security/secrets-scan",
    "test",
    "unit-tests",
}

REQUIRED_GATE_JOB_ID = "required-checks-gate"
REQUIRED_GATE_CONTEXT = "required-checks-gate"
REQUIRED_GATING_JOB_IDS = frozenset(
    {
        "forbid-suppressions",
        "deps-version-sync",
        "schema-validation",
        "markdownlint",
        "pixi-check",
        "justfile-check",
        "symlink-check",
        "lint",
        "unit-tests",
        "integration-tests",
        "security-dependency-scan",
        "security-secrets-scan",
        "build",
        "test",
        "package",
        "install",
        "release",
    }
)
INFORMATIONAL_JOB_IDS: frozenset[str] = frozenset()
FULL_REQUIRED_EVENTS = frozenset({"merge_group", "pull_request", "push"})
FULL_REQUIRED_WORKFLOW = WORKFLOWS_DIR / "_required.yml"
MERGE_QUEUE_SMOKE_WORKFLOW = WORKFLOWS_DIR / "merge-queue-smoke.yml"

EVENT_NAME_COMPARISON = re.compile(
    r"\A\s*github\.event_name\s*(?P<operator>==|!=)\s*(['\"])(?P<event>[^'\"]+)\2\s*\Z"
)


def _load_workflows() -> dict[Path, dict]:
    """Load workflows without YAML 1.1 coercing the GitHub ``on`` key."""
    workflows: dict[Path, dict] = {}
    for path in sorted(WORKFLOWS_DIR.glob("*.yml")):
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        assert isinstance(data, dict), f"Expected a mapping in {path}"
        workflows[path] = data
    return workflows


def _context_producers(
    workflows: dict[Path, dict], contexts: frozenset[str]
) -> dict[str, list[tuple[Path, str, dict]]]:
    """Map each of ``contexts`` to its workflow path, job ID, and definition."""
    producers: defaultdict[str, list[tuple[Path, str, dict]]] = defaultdict(list)
    for path, workflow in workflows.items():
        jobs = workflow.get("jobs", {})
        assert isinstance(jobs, dict), f"Expected jobs mapping in {path}"
        for job_id, job in jobs.items():
            assert isinstance(job, dict), f"Expected mapping for job {job_id} in {path}"
            context = job.get("name", job_id)
            if context in contexts:
                producers[context].append((path, job_id, job))
    return producers


def _required_context_producers(
    workflows: dict[Path, dict],
) -> dict[str, list[tuple[Path, str, dict]]]:
    """Map every required context to its workflow path, job ID, and definition."""
    return _context_producers(workflows, frozenset(REQUIRED_CONTEXTS))


def _job_condition_allows_full_required_events(condition: str) -> bool:
    """Return whether a condition is safe for every full-matrix event.

    This intentionally accepts only a standalone direct comparison. GitHub
    expressions involving any other context, function, output, or boolean
    combination are not statically proven safe and must fail closed.
    """
    comparison = EVENT_NAME_COMPARISON.fullmatch(condition)
    if comparison is None:
        return False

    if comparison["operator"] == "==":
        return FULL_REQUIRED_EVENTS <= {comparison["event"]}
    return comparison["event"] not in FULL_REQUIRED_EVENTS


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        pytest.param(
            "github.event_name == 'merge_group'",
            False,
            id="direct-merge-group-equality",
        ),
        pytest.param(
            "github.event_name == 'push'",
            False,
            id="direct-push-equality",
        ),
        pytest.param(
            'github.event_name != "pull_request"',
            False,
            id="direct-pull-request-exclusion",
        ),
        pytest.param(
            "github.event_name == 'pull_request'",
            False,
            id="direct-pull-request-equality",
        ),
        pytest.param(
            "github.event_name != 'merge_group'",
            False,
            id="direct-merge-group-exclusion",
        ),
        pytest.param(
            "github.event_name != 'push'",
            False,
            id="direct-push-exclusion",
        ),
        pytest.param(
            "github.event_name != 'workflow_dispatch'",
            True,
            id="direct-unrelated-event-exclusion",
        ),
        pytest.param(
            "github.ref == 'refs/heads/main'",
            False,
            id="ref-expression",
        ),
        pytest.param(
            "github.event.pull_request.draft == false",
            False,
            id="pull-request-payload-expression",
        ),
        pytest.param("always()", False, id="helper-expression"),
        pytest.param(
            "needs.reusable-check.outputs.safe == 'true'",
            False,
            id="reusable-workflow-expression",
        ),
    ],
)
def test_job_condition_allows_full_required_events_is_fail_closed(
    condition: str,
    expected: bool,
) -> None:
    """Only direct event checks proven safe for PR, queue, and push may pass."""
    assert _job_condition_allows_full_required_events(condition) is expected


def test_every_required_context_has_a_workflow_producer() -> None:
    """The repository must continue emitting every live required context."""
    producers = _required_context_producers(_load_workflows())

    missing = REQUIRED_CONTEXTS - producers.keys()
    assert not missing, (
        f"Required contexts have no workflow producer: {sorted(missing)}"
    )


def test_security_events_write_is_scoped_to_security_secrets_scan() -> None:
    """Only the secrets scan may write Security-events during required runs."""
    workflow = _load_workflows()[WORKFLOWS_DIR / "_required.yml"]

    assert workflow["permissions"] == {"contents": "read"}

    jobs = workflow["jobs"]
    assert jobs["security-secrets-scan"]["permissions"] == {
        "contents": "read",
        "security-events": "write",
    }
    assert all(
        "security-events" not in job.get("permissions", {})
        for job_id, job in jobs.items()
        if job_id != "security-secrets-scan"
    )


def test_merge_group_runs_gitleaks_without_publishing_sarif() -> None:
    """Queue commits must scan secrets without the unsupported SARIF side effect."""
    workflow = _load_workflows()[FULL_REQUIRED_WORKFLOW]
    job = workflow["jobs"]["security-secrets-scan"]
    assert "if" not in job

    steps = {
        step["name"]: step
        for step in job["steps"]
        if "name" in step
    }
    assert "if" not in steps["Run Gitleaks"]
    assert steps["Upload Gitleaks SARIF"]["if"] == (
        "always() && github.event_name != 'merge_group' "
        "&& hashFiles('gitleaks.sarif') != ''"
    )


def test_required_context_producer_discovery_retains_job_conditions() -> None:
    """Producer discovery must preserve the job definition used for gating checks."""
    path = Path("conditioned-required-check.yml")
    job = {
        "name": "lint",
        "if": "github.event_name == 'pull_request'",
        "runs-on": "ubuntu-latest",
    }
    workflows = {path: {"jobs": {"lint-job": job}}}

    producers = _required_context_producers(workflows)

    assert producers["lint"] == [(path, "lint-job", job)]


@pytest.mark.parametrize(
    "condition",
    sorted(
        {
            "github.event_name == 'pull_request'",
            "github.event_name == 'push'",
            "github.event_name == 'merge_group'",
            "github.event_name != 'merge_group'",
            "github.event_name != 'pull_request'",
            "github.event_name != 'push'",
        }
    ),
)
def test_required_job_condition_cannot_exclude_full_required_events(
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    """A trigger cannot compensate for a condition that skips a required event."""
    path = Path("conditioned-required-check.yml")
    workflows = {
        path: {
            "on": {
                "pull_request": {"branches": ["main"]},
                "push": {"branches": ["main"]},
                "merge_group": {"types": ["checks_requested"]},
            },
            "jobs": {
                "lint-job": {
                    "name": "lint",
                    "if": condition,
                }
            },
        }
    }
    monkeypatch.setitem(globals(), "_load_workflows", lambda: workflows)

    with pytest.raises(AssertionError):
        test_required_context_workflow_has_event_parity_without_smoke_carrier()


def test_required_context_workflow_graph_rejects_duplicate_integration_tests_producer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second valid producer must fail the executable workflow-graph guard."""
    workflows = _load_workflows()
    # Inject only into the in-memory graph; do not write a workflow file.
    duplicate_workflows = {
        **{
            path: workflow
            for path, workflow in workflows.items()
            if path != MERGE_QUEUE_SMOKE_WORKFLOW
        },
        Path("duplicate-required-check.yml"): {
            "on": {
                "pull_request": {"branches": ["main"]},
                "push": {"branches": ["main"]},
                "merge_group": {"types": ["checks_requested"]},
            },
            "jobs": {
                "integration-tests-copy": {
                    "name": "integration-tests",
                    "runs-on": "ubuntu-latest",
                }
            },
        },
    }
    monkeypatch.setitem(globals(), "_load_workflows", lambda: duplicate_workflows)

    with pytest.raises(AssertionError, match="duplicate.*integration-tests"):
        test_required_context_workflow_has_event_parity_without_smoke_carrier()


def test_required_context_workflow_has_event_parity_without_smoke_carrier() -> None:
    """Run one full required workflow for PR, queue, and main commits."""
    workflows = _load_workflows()
    assert MERGE_QUEUE_SMOKE_WORKFLOW not in workflows

    producers = _required_context_producers(workflows)

    duplicate_producers = {
        context: [
            (path, job_id)
            for path, job_id, _job in context_producers
        ]
        for context, context_producers in producers.items()
        if len(context_producers) > 1
    }
    assert not duplicate_producers, (
        "Required contexts must have exactly one workflow producer; "
        f"duplicates: {duplicate_producers}"
    )

    for context, context_producers in sorted(producers.items()):
        for path, job_id, job in context_producers:
            condition = job.get("if")
            if condition is None:
                continue
            assert isinstance(condition, str), (
                f"Expected string condition for {job_id} in {path}"
            )
            assert _job_condition_allows_full_required_events(condition), (
                f"{path} job {job_id} ({context}) condition {condition!r} "
                "must allow pull_request, merge_group, and push events"
            )

    producer_paths = {
        path
        for context_producers in producers.values()
        for path, _job_id, _job in context_producers
    }
    assert producer_paths == {FULL_REQUIRED_WORKFLOW}

    contexts_by_event: dict[str, frozenset[str]] = {}
    for path in sorted(producer_paths):
        triggers = workflows[path].get("on")
        assert isinstance(triggers, dict), f"Expected event mapping in {path}"

        assert triggers.get("pull_request", {}).get("branches") == ["main"], (
            f"{path} must preserve pull_request coverage for main"
        )
        assert triggers.get("push", {}).get("branches") == ["main"], (
            f"{path} must preserve push coverage for main"
        )
        assert triggers.get("merge_group", {}).get("types") == ["checks_requested"], (
            f"{path} must run for merge_group/checks_requested"
        )

        emitted_contexts = frozenset(producers)
        contexts_by_event["pull_request"] = emitted_contexts
        contexts_by_event["merge_group"] = emitted_contexts

        concurrency = workflows[path].get("concurrency")
        assert isinstance(concurrency, dict), f"Expected concurrency mapping in {path}"
        group = concurrency.get("group")
        assert isinstance(group, str), f"Expected concurrency group string in {path}"
        assert "github.event_name" in group, (
            f"{path} concurrency must separate pull_request and merge_group runs"
        )
        assert "github.sha" in group, (
            f"{path} concurrency must identify the exact event commit"
        )

    assert contexts_by_event == {
        "pull_request": frozenset(REQUIRED_CONTEXTS),
        "merge_group": frozenset(REQUIRED_CONTEXTS),
    }

    required_gate_producers = [
        (path, job_id)
        for path, workflow in workflows.items()
        for job_id, job in workflow.get("jobs", {}).items()
        if job.get("name", job_id) == REQUIRED_GATE_CONTEXT
    ]
    assert required_gate_producers == [
        (FULL_REQUIRED_WORKFLOW, REQUIRED_GATE_JOB_ID),
    ], "The real required workflow must be the only required-checks-gate producer"

    full_gate = workflows[FULL_REQUIRED_WORKFLOW]["jobs"][REQUIRED_GATE_JOB_ID]
    assert full_gate.get("if") == "${{ always() }}"


def _required_gate_step(workflow: dict) -> dict:
    gate = workflow["jobs"][REQUIRED_GATE_JOB_ID]
    assert len(gate["steps"]) == 1
    return gate["steps"][0]


def _gate_results(override: tuple[str, object] | None = None) -> dict:
    results = {
        job_id: {"result": "success"}
        for job_id in REQUIRED_GATING_JOB_IDS
    }
    if override is None:
        return results

    job_id, result = override
    if result is None:
        del results[job_id]
    elif result == {}:
        results[job_id] = {}
    else:
        results[job_id] = {"result": result}
    return results


def _assert_required_checks_gate_contract(workflow: dict) -> None:
    """Require the aggregate to cover the complete gating graph without CI side effects."""
    jobs = workflow["jobs"]

    gate_producers = [
        (job_id, job.get("name", job_id))
        for job_id, job in jobs.items()
        if job_id == REQUIRED_GATE_JOB_ID
        or job.get("name", job_id) == REQUIRED_GATE_CONTEXT
    ]
    assert gate_producers == [
        (REQUIRED_GATE_JOB_ID, REQUIRED_GATE_CONTEXT),
    ], "Exactly one job id and name required-checks-gate may exist"
    assert set(jobs) == (
        REQUIRED_GATING_JOB_IDS | INFORMATIONAL_JOB_IDS | {REQUIRED_GATE_JOB_ID}
    ), "Every workflow job must be classified as gating, informational, or the gate"

    gate = jobs[REQUIRED_GATE_JOB_ID]
    assert gate["if"] == "${{ always() }}"
    assert gate["permissions"] == {"contents": "read"}
    assert gate["runs-on"] == "ubuntu-latest"
    assert 0 < int(gate["timeout-minutes"]) <= 10

    needs = gate["needs"]
    assert isinstance(needs, list)
    assert len(needs) == len(set(needs)), "Gate needs must not contain duplicates"
    assert set(needs) == REQUIRED_GATING_JOB_IDS
    assert set(needs).isdisjoint(INFORMATIONAL_JOB_IDS)

    assert set(gate) == {
        "name",
        "runs-on",
        "permissions",
        "timeout-minutes",
        "if",
        "needs",
        "steps",
    }, "The aggregate may not declare actions, caches, secrets, or caller inputs"

    step = _required_gate_step(workflow)
    assert set(step) == {"name", "env", "run"}
    assert step["env"]["RESULTS"] == "${{ toJson(needs) }}"
    expected_jobs = json.loads(step["env"]["EXPECTED_JOBS"])
    assert len(expected_jobs) == len(set(expected_jobs))
    assert set(expected_jobs) == REQUIRED_GATING_JOB_IDS
    assert set(step["env"]) == {"RESULTS", "EXPECTED_JOBS"}

    run = step["run"]
    assert run.lstrip().startswith("set -euo pipefail\n")
    assert "jq -e --argjson expected \"$EXPECTED_JOBS\"" in run
    assert "<<< \"$RESULTS\"" in run
    for forbidden in (
        "actions/checkout",
        "actions/cache",
        "upload-artifact",
        "download-artifact",
        "pip install",
        "npm install",
        "apt-get",
        "curl ",
        "wget ",
        "http://",
        "https://",
        "git clone",
        "scripts/",
        "secrets.",
    ):
        assert forbidden not in run.lower(), (
            f"Aggregate gate must not directly run {forbidden!r}"
        )


def test_required_checks_gate_has_fail_closed_structural_contract() -> None:
    """The aggregate must cover the complete gating graph with no CI side effects."""
    _assert_required_checks_gate_contract(_load_workflows()[FULL_REQUIRED_WORKFLOW])


@pytest.mark.parametrize(
    ("override", "expected_success"),
    [
        pytest.param(None, True, id="all-success"),
        pytest.param(("lint", "failure"), False, id="failed"),
        pytest.param(("lint", "cancelled"), False, id="cancelled"),
        pytest.param(("lint", "skipped"), False, id="skipped"),
        pytest.param(("lint", {}), False, id="missing-result-field"),
        pytest.param(("lint", None), False, id="missing-job-result"),
        pytest.param(("lint", "unknown"), False, id="unknown-result"),
    ],
)
def test_required_checks_gate_result_table_fails_closed(
    override: tuple[str, object] | None,
    expected_success: bool,
) -> None:
    """Only the all-success result row may make the aggregate green."""
    workflow = _load_workflows()[FULL_REQUIRED_WORKFLOW]
    step = _required_gate_step(workflow)
    env = {
        **os.environ,
        "RESULTS": json.dumps(_gate_results(override)),
        "EXPECTED_JOBS": step["env"]["EXPECTED_JOBS"],
    }

    completed = subprocess.run(
        ["bash", "-c", step["run"]],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert (completed.returncode == 0) is expected_success, completed.stderr
