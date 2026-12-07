"""The core_ci lane times every test and keeps the times (req-dev-validation-product-line-lanes-14, tap#1677)."""

from __future__ import annotations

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
    assert "--store-durations" in run and "--durations-path /tmp/test-durations.json" in run
    # tap.lane_run refuses a path argument that does not exist, so the file is created first.
    assert run.index('echo "{}" > /tmp/test-durations.json') < run.index("tap.lane_run")


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_durations_are_kept_as_an_artifact_red_or_green() -> None:
    copy = _step("Copy out the per-test durations")
    keep = _step("Keep the per-test durations")
    for step in (copy, keep):
        assert step["if"] == "${{ !cancelled() }}", "a red lane's times are evidence too"
    assert "/tmp/test-durations.json" in copy["run"]
    assert keep["uses"].startswith("actions/upload-artifact@")
    assert keep["with"]["name"] == "test-durations"
    names = [s.get("name") for s in _line_steps()]
    assert (
        names.index("Test lane — core_ci")
        < names.index("Copy out the per-test durations")
        < names.index("Keep the per-test durations")
    )
