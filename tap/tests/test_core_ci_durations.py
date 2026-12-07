"""The core_ci lane times every test and keeps the times (req-dev-validation-product-line-lanes-14, tap#1677)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "core-ci.yml"


def _line_steps() -> list[dict[str, Any]]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = data["jobs"]["line"]["steps"]
    return steps


def _step(name: str) -> dict[str, Any]:
    matches = [s for s in _line_steps() if s.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r} in core-ci.yml's line job"
    return matches[0]


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_lane_stores_every_tests_duration() -> None:
    run = _step("Test lane — core_ci")["run"]
    assert "--store-durations --durations-path /tmp/test-durations.json" in run
    # Never PYTEST_ADDOPTS: a pytest a test starts itself would inherit it (PR# 1809 - tap).
    assert "export PYTEST_ADDOPTS" not in run
    # tap.lane_run refuses a path argument that does not exist, so the file is created first.
    assert run.index("/tmp/test-durations.json") < run.index("tap.lane_run") < run.index("--store-durations")


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_durations_are_kept_as_an_artifact_red_or_green() -> None:
    copy = _step("Copy out the per-test durations")
    keep = _step("Keep the per-test durations")
    assert copy["if"] == "${{ !cancelled() }}", "a red lane's times are evidence too"
    assert "/tmp/test-durations.json" in copy["run"]
    # A copy that fails and a map with no timings are both said, never silent.
    assert copy["run"].count("::warning::") == 2
    assert keep["uses"].startswith("actions/upload-artifact@")
    assert keep["with"]["name"].startswith("test-durations")
    names = [s.get("name") for s in _line_steps()]
    assert (
        names.index("Test lane — core_ci")
        < names.index("Copy out the per-test durations")
        < names.index("Scan the instance's log and database for credentials")
        < names.index("Keep the per-test durations")
    )


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_durations_stay_out_of_the_tree_and_the_scan_and_never_fail_the_lane() -> None:
    """Test ids carry synthetic secret-shaped fixture values, so the durations never sit where a secret
    scan reads them out of context: not in the workspace (the secret-pattern guard scans /app) and not
    in the instance scan's directory. The first sharded trial failed both ways (2026-12-07)."""
    fetch = _step("Fetch the per-test durations to split by")
    lane = _step("Test lane — core_ci")
    copy = _step("Copy out the per-test durations")
    scan = _step("Scan the instance's log and database for credentials")
    keep = _step("Keep the per-test durations")
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert ".tap-ci" not in workflow
    assert '"$RUNNER_TEMP/durations"' in fetch["run"]
    assert 'tee /tmp/test-durations.json > /dev/null < "$RUNNER_TEMP/split-durations.json"' in lane["run"]
    assert 'out="$RUNNER_TEMP/test-durations.json"' in copy["run"]
    assert "runtime-output/test-durations" not in copy["run"] and "runtime-output" not in keep["with"]["path"]
    assert keep["with"]["path"] == "${{ runner.temp }}/test-durations.json"
    assert scan["id"] == "scan"
    assert keep["if"] == "${{ !cancelled() && steps.scan.outcome == 'success' }}"
    assert keep["continue-on-error"] is True


def _workflow(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOW.parent / name).read_text(encoding="utf-8"))
    return data


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_the_line_runs_one_shard_per_entry_and_defaults_to_one() -> None:
    core = _workflow("core-ci.yml")
    # PyYAML reads the bare key `on` as True.
    inputs = core[True]["workflow_call"]["inputs"]
    assert inputs["shard_list"]["default"] == "[1]"
    line = core["jobs"]["line"]
    assert line["strategy"]["matrix"]["shard"] == "${{ fromJSON(inputs.shard_list) }}"
    assert line["strategy"]["fail-fast"] is False, "one red shard must not cancel the others' evidence"
    assert line["permissions"] == {"contents": "read", "actions": "read"}


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_runs_its_duration_balanced_share() -> None:
    lane = _step("Test lane — core_ci")
    split = lane["env"]["SPLIT"]
    assert "strategy.job-total > 1" in split, "a one-shard lane runs unsplit, as before"
    assert "--splits {0} --group {1} --splitting-algorithm least_duration" in split
    assert "/tmp/test-durations.json $SPLIT" in lane["run"] and "-e SPLIT" in lane["run"]
    fetch = _step("Fetch the per-test durations to split by")
    assert fetch["if"] == "${{ strategy.job-total > 1 }}"
    assert "--branch main --status success" in fetch["run"] and "test-durations*" in fetch["run"]
    assert _step("Keep the per-test durations")["with"]["name"] == "test-durations-${{ matrix.shard }}"


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_pull_requests_run_three_shards_and_a_dispatch_can_choose() -> None:
    product = _workflow("product-lines.yml")
    dispatch = product[True]["workflow_dispatch"]["inputs"]["core_ci_shards"]
    assert dispatch["default"] == "[1,2,3]"
    line = product["jobs"]["line"]
    assert line["with"]["shard_list"] == "${{ inputs.core_ci_shards || '[1,2,3]' }}"
    assert line["permissions"]["actions"] == "read"


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_no_quote_breaks_a_container_script() -> None:
    """A single quote inside `sh -c '...'` closes the quote early and runs the rest on the runner.

    That happened on PR# 1809 - tap: a comment's apostrophe ("test's") ended the container script,
    and `uv` then ran on the host and failed with exit 127.
    """
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for job_id, job in data["jobs"].items():
        for step in job.get("steps", []):
            for body in re.findall(r"sh -c '(.*?)\n\s*'", step.get("run") or "", re.S):
                assert "'" not in body, f"{job_id} / {step.get('name')}: a quote inside its sh -c script"


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_every_caller_grants_what_the_line_job_requests() -> None:
    """GitHub validates every job of a reusable workflow against each caller's grant, even a job the
    caller's lane skips. The line job requests actions: read, so a caller granting only contents: read
    fails at startup (seen on the first sharding dispatch: startup_failure, zero jobs)."""
    requested = _workflow("core-ci.yml")["jobs"]["line"]["permissions"]
    for name in ("product-lines.yml", "publish-release-tags.yml"):
        for job_id, job in _workflow(name)["jobs"].items():
            if job.get("uses") == "./.github/workflows/core-ci.yml":
                granted = job.get("permissions", {})
                for scope, level in requested.items():
                    assert granted.get(scope) in (level, "write"), (
                        f"{name} {job_id}: grants {granted}, line requests {requested}"
                    )
