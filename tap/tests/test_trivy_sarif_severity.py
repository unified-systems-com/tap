"""A severity-scoped Trivy step that writes SARIF must say so twice (req-cicd-base-image-lifecycle-2).

The pinned `aquasecurity/trivy-action` (v0.36.0, `ed142fd0`) ignores its `severity` input for
SARIF output. Its `entrypoint.sh` runs, before invoking Trivy::

    if [ "${TRIVY_FORMAT:-}" = "sarif" ]; then
      if [ "${INPUT_LIMIT_SEVERITIES_FOR_SARIF:-false,,}" != "true" ]; then
        echo "Building SARIF report with all severities"
        unset TRIVY_SEVERITY

so `severity: HIGH,CRITICAL` with `format: sarif` scans at EVERY severity, and `exit-code: "1"`
fires on a fixable LOW. The release CVE gate reads that SARIF with `scripts/release_cve_gate.py`,
which counts every result as blocking, so the ruling "block a release on a fixable High/Critical"
silently became "block on anything fixable" (tap#824; run 36062129201 logs the line above).

The check is DERIVED over every workflow rather than pinned to one job, so the next
severity-scoped SARIF step cannot reintroduce it. Report-only scans that set no `severity` are
deliberately untouched: all severities is what the Security tab should show.

The file also holds the scanner binaries named on every Trivy and Grype step (tap#1008's float
audit): the action pin does not fix the binary, its default input does, and that moves with the pin.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from tap.guards.workflow_least_privilege import expand_local_actions

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
ACTIONS = WORKFLOWS.parent / "actions"
TRIVY_ACTION = "aquasecurity/trivy-action@"


def _job_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    """A job's steps with each local composite action read through (the trivy pin lives in one, tap#1421)."""
    steps, missing = expand_local_actions(job.get("steps") or [])
    assert not missing, f"unreadable local actions: {missing}"
    return steps


def _trivy_steps() -> list[tuple[str, str, dict[str, Any]]]:
    """Every trivy-action step every workflow job runs, as (workflow file, job id, step `with:`)."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, job in (workflow.get("jobs") or {}).items():
            for step in _job_steps(job):
                if str(step.get("uses", "")).startswith(TRIVY_ACTION):
                    found.append((path.name, job_id, step.get("with") or {}))
    return found


def _release_gate_inputs(release: list[dict[str, Any]]) -> dict[str, Any]:
    """The release-cve-scan's trivy inputs: the shared action's release-gate step, which its mode selects."""
    gated = [inputs for inputs in release if inputs.get("severity")]
    assert len(gated) == 1, "the shared Trivy action must carry exactly one severity-scoped (gate) step"
    return gated[0]


def _severity_scoped_sarif(inputs: dict[str, Any]) -> bool:
    return str(inputs.get("format", "")).lower() == "sarif" and bool(inputs.get("severity"))


def _limits_sarif(inputs: dict[str, Any]) -> bool:
    # The entrypoint compares the literal string "true"; Actions renders a YAML boolean as that too.
    value = inputs.get("limit-severities-for-sarif")
    return value is True or value == "true"


@pytest.mark.spec("req-cicd-base-image-lifecycle-2")
def test_every_severity_scoped_sarif_scan_limits_the_sarif() -> None:
    offenders = sorted(
        f"{name} job {job}"
        for name, job, inputs in _trivy_steps()
        if _severity_scoped_sarif(inputs) and not _limits_sarif(inputs)
    )
    assert not offenders, (
        f'{offenders} set `severity:` with `format: sarif` but not `limit-severities-for-sarif: "true"`'
        " — the pinned trivy-action then scans and exits at EVERY severity, so the severity scope is"
        " decoration and a gate reading that SARIF blocks on a fixable LOW (tap#824)."
    )


@pytest.mark.spec("req-cicd-base-image-lifecycle-2")
def test_the_release_gate_is_one_of_the_steps_checked() -> None:
    """Non-vacuity: the blocking release scan must stay severity-scoped, or the test above says nothing."""
    release = [
        inputs
        for name, job, inputs in _trivy_steps()
        if name == "publish-release-tags.yml" and job == "release-cve-scan"
    ]
    assert release, "publish-release-tags.yml release-cve-scan must run a Trivy scan"
    workflow = yaml.safe_load((WORKFLOWS / "publish-release-tags.yml").read_text(encoding="utf-8"))
    (call,) = [s for s in workflow["jobs"]["release-cve-scan"]["steps"] if s.get("id") == "trivy"]
    assert call["uses"] == "./.github/actions/trivy-image-scan" and call["with"]["mode"] == "release-gate"
    assert call["continue-on-error"] is True, "the classifier, not Trivy's exit code, decides"
    inputs = _release_gate_inputs(release)
    assert _severity_scoped_sarif(inputs), "the release gate must scope its SARIF to the gated severities"
    assert {s.strip() for s in str(inputs["severity"]).split(",")} == {"HIGH", "CRITICAL"}
    assert _limits_sarif(inputs)


# The scanner BINARY is a separate input from the action pin. Left unset, it is whatever the
# pinned action defaults to, so a Renovate bump of the action SHA silently swaps the scanner and
# changes what a gate can see. Every step names it, and every Trivy step names the same one.
GRYPE_ACTION = "anchore/scan-action@"
SCANNER_VERSION_INPUT = {TRIVY_ACTION: "version", GRYPE_ACTION: "grype-version"}


def scanner_version_problems(name: str, workflow: dict[str, Any]) -> tuple[list[str], set[str]]:
    """(steps that leave the scanner binary to the action's default, the Trivy versions named)."""
    unnamed: list[str] = []
    trivy_versions: set[str] = set()
    jobs = workflow.get("jobs") or {}
    if "runs" in workflow:  # a composite action: its own steps, as one job
        jobs = {"(action)": {"steps": workflow["runs"].get("steps") or []}}
    for job_id, job in jobs.items():
        for index, step in enumerate(job.get("steps") or []):
            uses = str(step.get("uses", ""))
            for action, key in SCANNER_VERSION_INPUT.items():
                if not uses.startswith(action):
                    continue
                version = (step.get("with") or {}).get(key)
                if not version:
                    unnamed.append(f"{name} job {job_id} step {step.get('name', index)}: no `{key}`")
                elif action == TRIVY_ACTION:
                    trivy_versions.add(str(version))
    return unnamed, trivy_versions


def test_every_scanner_step_names_its_binary_and_trivy_is_one_version() -> None:
    unnamed: list[str] = []
    trivy_versions: set[str] = set()
    files = sorted(WORKFLOWS.glob("*.y*ml")) + sorted(ACTIONS.glob("*/action.y*ml"))
    for path in files:
        found, versions = scanner_version_problems(path.name, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        unnamed += found
        trivy_versions |= versions
    assert not unnamed, unnamed
    assert len(trivy_versions) == 1, f"every Trivy step must run the same binary, found {sorted(trivy_versions)}"


def test_a_scanner_step_left_on_the_action_default_fails_the_check() -> None:
    """Non-vacuity: a step as every scanner step stood before the versions were named."""
    before = {
        "jobs": {
            "scan": {
                "steps": [
                    {"uses": TRIVY_ACTION + "ed142fd0673e97e23eac54620cfb913e5ce36c25", "with": {"format": "sarif"}},
                    {"uses": GRYPE_ACTION + "27805bf3b4e84b4a5c980df22ed233c00390a439", "with": {"sbom": "x"}},
                    {"uses": TRIVY_ACTION + "ed142fd0673e97e23eac54620cfb913e5ce36c25", "with": {"version": "v0.1.0"}},
                ]
            }
        }
    }
    unnamed, versions = scanner_version_problems("before.yml", before)
    assert unnamed == ["before.yml job scan step 0: no `version`", "before.yml job scan step 1: no `grype-version`"]
    assert versions == {"v0.1.0"}


def test_every_image_scan_runs_the_shared_action() -> None:
    """D9: the three workflow copies of the image scan are one action (plugin-ci's closure gate is its own)."""
    direct = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, job in (workflow.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).startswith(TRIVY_ACTION):
                    direct.append((path.name, job_id))
    assert set(direct) <= {("plugin-ci.yml", "scan-dependencies")}, direct
    runs = {(name, job) for name, job, _ in _trivy_steps()}
    assert {
        ("publish-images.yml", "scan"),
        ("trivy-nightly.yml", "scan"),
        ("publish-release-tags.yml", "release-cve-scan"),
    } <= runs


def test_the_nightly_rescans_the_supported_release_with_its_own_waivers() -> None:
    """SECURITY.md supports the latest tagged release line; the nightly rescans it, not only `:latest`."""
    job = yaml.safe_load((WORKFLOWS / "trivy-nightly.yml").read_text(encoding="utf-8"))["jobs"]["scan"]
    assert job["strategy"]["matrix"]["target"] == ["latest", "release"]
    # The release is resolved, verified and pulled by ci-release-images (`latest-release`, which
    # reads GitHub's latest release; tap#1424), and its tag reaches this step as env.
    images = next(s for s in job["steps"] if s.get("id") == "images")
    assert str(images["uses"]).endswith("/ci-release-images")
    assert "'latest-release'" in images["with"]["from"]
    resolve = next(s for s in job["steps"] if s.get("id") == "target")
    run = resolve["run"]
    assert resolve["env"]["TAG"] == "${{ steps.images.outputs.tag }}" and "${{" not in run
    assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in run, "only vX.Y.Z may become a ref"
    assert 'git show "${TAG}:.trivyignore" > .trivyignore' in run, "the release's waivers, not main's"
    assert "trivy-supported-" in run, "its own SARIF category"
    upload = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("github/codeql-action/upload-sarif@"))
    assert upload["with"]["category"] == "${{ steps.target.outputs.category }}"
