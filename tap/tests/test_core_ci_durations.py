"""The core_ci lane times every test and keeps the times (req-dev-validation-product-line-lanes-14, tap#1677)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from tap.shard_coverage import opaque

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "core-ci.yml"


def _line_steps() -> list[dict[str, Any]]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = data["jobs"]["line"]["steps"]
    return steps


def _plan_step(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    matches = [s for s in data["jobs"]["shard-plan"]["steps"] if s.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r} in core-ci.yml's shard-plan job"
    step: dict[str, Any] = matches[0]
    return step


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
    # A copy that fails, a map with no timings, a shard with no record and an unreadable one are all said.
    assert copy["run"].count("::warning::") == 4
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
    fetch = _plan_step("Fetch the per-test durations to split by, once for every shard")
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
    assert keep["if"] == ("${{ !cancelled() && steps.scan.outcome == 'success' && steps.idscan.outcome == 'success' }}")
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
    assert line["permissions"] == {"contents": "read"}, "only the shard plan reads main's artifacts"
    assert line["needs"] == "shard-plan"


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_runs_its_duration_balanced_share() -> None:
    lane = _step("Test lane — core_ci")
    split = lane["env"]["SPLIT"]
    assert "strategy.job-total > 1" in split, "a one-shard lane runs unsplit, as before"
    assert "--splits {0} --group {1} --splitting-algorithm least_duration" in split
    assert "/tmp/test-durations.json $SPLIT" in lane["run"] and "-e SPLIT" in lane["run"]
    assert "-p tap.shard_record" in split and "-e TAP_SHARD_RECORD" in lane["run"]
    assert _step("Keep the per-test durations")["with"]["name"] == "test-durations-${{ matrix.shard }}"


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_pull_requests_run_four_shards_and_a_dispatch_can_choose() -> None:
    product = _workflow("product-lines.yml")
    dispatch = product[True]["workflow_dispatch"]["inputs"]["core_ci_shards"]
    assert dispatch["default"] == "[1,2,3,4]"
    line = product["jobs"]["line"]
    assert line["with"]["shard_list"] == "${{ inputs.core_ci_shards || '[1,2,3,4]' }}"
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
    requested = _workflow("core-ci.yml")["jobs"]["shard-plan"]["permissions"]
    for name in ("product-lines.yml", "publish-release-tags.yml"):
        for job_id, job in _workflow(name)["jobs"].items():
            if job.get("uses") == "./.github/workflows/core-ci.yml":
                granted = job.get("permissions", {})
                for scope, level in requested.items():
                    # Exactly what is requested, never write (review of PR# 1846 - tap, tap#1855).
                    assert granted.get(scope) == level, (
                        f"{name} {job_id}: grants {granted}, shard-plan requests {requested}"
                    )


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_only_the_shard_plan_reads_actions() -> None:
    """Every caller grants actions: read for the shard plan, so any other core-ci.yml job that asks for
    it would get it silently. A new reader is a new grant to review (review of PR# 1846 - tap, tap#1855)."""
    core = _workflow("core-ci.yml")
    assert "actions" not in core.get("permissions", {})
    readers = sorted(job_id for job_id, job in core["jobs"].items() if "actions" in job.get("permissions", {}))
    assert readers == ["shard-plan"]
    assert core["jobs"]["shard-plan"]["permissions"]["actions"] == "read"
    plan = core["jobs"]["shard-plan"]
    assert not any("actions/checkout" in (s.get("uses") or "") for s in plan["steps"]), (
        "the job that can read other runs' artifacts runs no code from the checkout"
    )


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_one_plan_feeds_every_shard_from_trusted_runs_only() -> None:
    """Review of PR# 1846 - tap: the shard list is 1..N, and every shard splits against one fetched file."""
    check = _plan_step("Check the shard list is 1..N, each once")
    assert "list(range(1, len(shards) + 1))" in check["run"]
    fetch = _plan_step("Fetch the per-test durations to split by, once for every shard")
    assert "head_repository.full_name == env.REPO" in fetch["run"]
    assert '.event == "schedule"' in fetch["run"] and "pull_request" not in fetch["run"]
    assert "gh api --paginate" in fetch["run"] and "| head -n1" in fetch["run"], "page on until a trusted run"
    assert "sha256sum" in fetch["run"]
    verify = _step("Check this shard splits as the plan says")
    assert "needs.shard-plan.outputs.digest" in verify["env"]["DIGEST"]
    assert "sha256sum -c -" in verify["run"] and '"$TOTAL" != "$PLANNED"' in verify["run"]


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_coverage_check_needs_every_shard_record() -> None:
    job = _workflow("core-ci.yml")["jobs"]["shard-check"]
    assert job["needs"] == ["shard-plan", "line"]
    assert "!cancelled()" in job["if"] and "needs.shard-plan.outputs.shards != '1'" in job["if"]
    assert any("tap.shard_coverage --check" in (s.get("run") or "") for s in job["steps"])
    keep = _step("Keep the shard record")
    assert keep["with"]["if-no-files-found"] == "error" and "continue-on-error" not in keep


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_record_is_kept_only_after_the_instance_scan_passed() -> None:
    """Review of PR# 1846 - tap: node ids can carry a value built at run time, which the tree scan never
    saw, so the record leaves the runner only when the instance scan passed, as the durations do."""
    keep = _step("Keep the shard record")
    assert keep["if"] == "${{ !cancelled() && strategy.job-total > 1 && steps.scan.outcome == 'success' }}"
    names = [s.get("name") for s in _line_steps()]
    assert (
        names.index("Copy out the shard record")
        < names.index("Scan the instance's log and database for credentials")
        < names.index("Keep the shard record")
    )


def _run_merge(tmp_path: Path) -> tuple[dict[str, float], str]:
    """Run shard-plan's merge, exactly as the workflow holds it, against tmp_path/durations."""
    run = _plan_step("Fetch the per-test durations to split by, once for every shard")["run"]
    script = textwrap.dedent(run.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0])
    (tmp_path / "plan").mkdir()
    # A literal argv, as the workflow runs it (`python3 - <<'PY'`): the script arrives on stdin, so the
    # static-string rule Codacy applies to subprocess holds, and no argv token is built at run time.
    done = subprocess.run(
        ["python3", "-I", "-"],
        input=script,
        env={"RUNNER_TEMP": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        capture_output=True,
        text=True,
        check=True,
    )
    merged: dict[str, float] = json.loads((tmp_path / "plan" / "split-durations.json").read_text(encoding="utf-8"))
    return merged, done.stdout


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_good_recorded_durations_are_merged(tmp_path: Path) -> None:
    (tmp_path / "durations" / "test-durations-1").mkdir(parents=True)
    (tmp_path / "durations" / "test-durations-1" / "test-durations.json").write_text(
        '{"t.py::a": 1.5}', encoding="utf-8"
    )
    merged, out = _run_merge(tmp_path)
    assert merged == {"t.py::a": 1.5} and "1 test durations to split by" in out


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
@pytest.mark.parametrize(
    "body", ["{not json", '["t.py::a"]', '{"t.py::a": "slow"}'], ids=["malformed", "a list", "not seconds"]
)
def test_unusable_recorded_durations_fall_back_to_count_not_a_red_plan(tmp_path: Path, body: str) -> None:
    """Review of PR# 1846 - tap: one bad file failed the plan, and every later run fetches the same file."""
    (tmp_path / "durations" / "test-durations-1").mkdir(parents=True)
    (tmp_path / "durations" / "test-durations-1" / "test-durations.json").write_text(
        '{"t.py::a": 1.5}', encoding="utf-8"
    )
    (tmp_path / "durations" / "test-durations-2").mkdir()
    (tmp_path / "durations" / "test-durations-2" / "test-durations.json").write_text(body, encoding="utf-8")
    merged, out = _run_merge(tmp_path)
    assert merged == {}
    assert "::warning::the recorded durations are unusable" in out


def _run_keep_fresh(tmp_path: Path, durations: dict[str, float], kept: list[str] | None) -> str:
    """Run the line job's cut of the durations to this shard's own, exactly as the workflow holds it."""
    run = _step("Copy out the per-test durations")["run"]
    script = textwrap.dedent(run.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0])
    (tmp_path / "test-durations.json").write_text(json.dumps(durations), encoding="utf-8")
    if kept is not None:
        (tmp_path / "shard-record").mkdir()
        # As tap.shard_record writes it: each id's sha256, never the id (tap#1855).
        record = {
            "group": 1,
            "collection": "x",
            "collected": sorted(opaque(k) for k in durations),
            "kept": [opaque(k) for k in kept],
        }
        (tmp_path / "shard-record" / "shard-record-1-x.json").write_text(json.dumps(record), encoding="utf-8")
    done = subprocess.run(
        ["python3", "-I", "-"],
        input=script,
        env={"RUNNER_TEMP": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_keeps_only_the_durations_it_measured(tmp_path: Path) -> None:
    """Review of PR# 1846 - tap (tap#1855): every shard's file carries the plan's timing for every test,
    so merged in filename order a later shard's untouched planned value overwrote a fresh one."""
    out = _run_keep_fresh(tmp_path, {"t.py::mine": 2.0, "t.py::theirs": 9.0}, kept=["t.py::mine"])
    kept = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))
    assert kept == {"t.py::mine": 2.0} and "1 of 2 durations" in out


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
def test_a_shard_without_its_record_keeps_no_durations(tmp_path: Path) -> None:
    out = _run_keep_fresh(tmp_path, {"t.py::mine": 2.0}, kept=None)
    assert not (tmp_path / "test-durations.json").exists()
    assert "::warning::this shard has no record" in out


def test_the_cut_runs_on_a_sharded_lane_only() -> None:
    run = _step("Copy out the per-test durations")["run"]
    assert '[ "${{ strategy.job-total }}" != "1" ]' in run


_SENTINEL = "harmless-sentinel-7f3a"


@pytest.mark.spec("req-dev-validation-product-line-lanes-15")
@pytest.mark.parametrize(
    ("durations", "kept"),
    [
        (b"[]", ["t.py::mine"]),
        (b"{not json", ["t.py::mine"]),
        (b'{"t.py::mine": 2.0}', None),
        (b"[" * 200_000 + b"]" * 200_000, ["t.py::mine"]),
        (b'{"t.py::' + _SENTINEL.encode() + b'": 1.0, "\xff": 2.0}', ["t.py::mine"]),
    ],
    ids=["durations a list", "durations malformed", "record without kept", "nested too deep", "not utf-8"],
)
def test_unusable_shard_durations_warn_and_never_fail_the_lane(
    tmp_path: Path, durations: bytes, kept: list[str] | None
) -> None:
    """Review of PR# 1911 - tap: the timings are advisory, so the cut must not turn a bad file into a red
    lane, and its warning names the failure, never the input (a decode error's repr carries the bytes)."""
    run = _step("Copy out the per-test durations")["run"]
    script = textwrap.dedent(run.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0])
    (tmp_path / "test-durations.json").write_bytes(durations)
    (tmp_path / "shard-record").mkdir()
    record = {"group": 1} if kept is None else {"group": 1, "kept": kept}
    (tmp_path / "shard-record" / "shard-record-1-x.json").write_text(json.dumps(record), encoding="utf-8")
    done = subprocess.run(
        ["python3", "-I", "-"],
        input=script,
        env={"RUNNER_TEMP": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "::warning::this shard's durations or record are unusable" in done.stdout
    assert _SENTINEL not in done.stdout + done.stderr
    assert not (tmp_path / "test-durations.json").exists()


def _run_id_list(tmp_path: Path, body: str) -> tuple[str, Path]:
    """Run the id-scan step's listing, as the workflow holds it, from the repository root."""
    run = _step("Scan the per-test durations' test ids")["run"]
    script = textwrap.dedent(run.split("python3 -I - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0])
    (tmp_path / "test-durations.json").write_text(body, encoding="utf-8")
    (tmp_path / "durations-scan").mkdir()
    done = subprocess.run(
        ["python3", "-I", "-"],
        input=script,
        cwd=WORKFLOW.parents[2],
        env={"RUNNER_TEMP": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout, tmp_path / "durations-scan" / "test-ids.txt"


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_durations_test_ids_are_scanned_before_they_leave_the_runner() -> None:
    """George, 2026-12-13 (tap#1855): the durations keep real ids for pytest-split, so gitleaks scans them;
    a finding or a scan that cannot run drops the upload, and the lane's verdict stays the instance scan's."""
    idscan = _step("Scan the per-test durations' test ids")
    assert idscan["id"] == "idscan" and idscan["continue-on-error"] is True
    run = idscan["run"]
    assert 'gitleaks dir "$RUNNER_TEMP/durations-scan" --config .gitleaks.toml --no-banner --redact --verbose' in run
    assert 'rm -f "$RUNNER_TEMP/test-durations.json"' in run
    names = [s.get("name") for s in _line_steps()]
    assert (
        names.index("Copy out the per-test durations")
        < names.index("Scan the per-test durations' test ids")
        < names.index("Keep the per-test durations")
    )
    assert "steps.idscan.outcome == 'success'" in _step("Keep the per-test durations")["if"]


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
def test_the_id_scan_skips_only_files_the_tree_scan_allowlists(tmp_path: Path) -> None:
    ids = {
        "tap/tests/test_credential_patterns.py::test_shape[x]": 1.0,
        "tap/tests/test_credential_patterns_extra.py::test_other": 1.0,
        "t.py::a": 2.0,
    }
    out, listed = _run_id_list(tmp_path, json.dumps(ids))
    scanned = ["t.py::a", "tap/tests/test_credential_patterns_extra.py::test_other"]
    assert listed.read_text(encoding="utf-8").splitlines() == scanned
    # Review of PR# 1915 - tap: what is not scanned is not uploaded either.
    assert sorted(json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))) == scanned
    assert "2 of 3 test ids to scan and keep; 1 left out" in out


@pytest.mark.spec("req-dev-validation-product-line-lanes-14")
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("{not json", "JSONDecodeError"),
        ('{"t.py::a": "a string"}', "ValueError"),
        ('{"t.py::a": {"x": 1}}', "ValueError"),
        ('{"t.py::a": NaN}', "ValueError"),
        ('{"t.py::a": Infinity}', "ValueError"),
        ('{"t.py::a": -1.0}', "ValueError"),
        ('{"t.py::a\\nsecond line": 1.0}', "ValueError"),
    ],
    ids=["malformed", "a string value", "a nested value", "not a number", "infinite", "negative", "a line break"],
)
def test_unlistable_durations_are_dropped_and_said(tmp_path: Path, body: str, error: str) -> None:
    """Review of PR# 1915 - tap: a value the scan never reads must not ride out beside the scanned ids."""
    out, listed = _run_id_list(tmp_path, body)
    assert not listed.exists() and not (tmp_path / "test-durations.json").exists()
    assert f"::warning::the durations' test ids could not be listed ({error})" in out
