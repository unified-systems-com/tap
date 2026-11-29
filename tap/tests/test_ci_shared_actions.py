"""The shared CI actions under `.github/actions/` (tap#1421, the 0.5 break plan's D9).

Each one replaced a block written out in several workflows. These tests hold two things: the
action's own behaviour, run from its committed step bodies under stub tools, and that every
caller still passes the value it had before the merge. The time limits in particular were left
per caller on purpose; consolidating them is the maintainer's decision, so a test pins each
caller's value and a change to one is a visible, reviewed edit here.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tap.guards.base import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
ACTIONS = REPO_ROOT / ".github" / "actions"


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _action(name: str) -> dict[str, Any]:
    return _load(ACTIONS / name / "action.yml")


def _body(name: str, index: int = 0) -> str:
    return str(_action(name)["runs"]["steps"][index]["run"])


def _calls(action: str) -> list[tuple[str, str, dict[str, Any]]]:
    """(workflow, job id, step) for every step in every workflow that calls the named local action."""
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in (_load(path).get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).endswith(f".github/actions/{action}"):
                    found.append((path.name, job_id, step))
    return found


def _run(body: str, tmp_path: Path, stubs: dict[str, str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, source in stubs.items():
        (bin_dir / name).write_text(source, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    full = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "HOME": str(tmp_path), **env}
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — executing the committed action step's own body under stub tools IS the test; argv list, no shell, PATH leads with a temp stub dir
        ["bash", "-c", body], cwd=tmp_path, env=full, capture_output=True, text=True, check=False
    )


# --------------------------------------------------------------------------- #
# ci-boot-wait
# --------------------------------------------------------------------------- #

# The bound and poll interval of each wait, as (minutes, seconds), in the order the job runs them.
# Changing one is George's call (tap#1421); this table is where that change shows. The from-zero
# lane is product-lines' `migrations` job moved into core-ci.yml with its values (tap#1420); the
# upgrade lane's two boots copy cold-boot's.
BOOT_WAIT_LIMITS = {
    ("core-ci.yml", "line"): [("15", "3")],
    ("core-ci.yml", "cold-boot"): [("15", "3")],
    ("core-ci.yml", "from-zero"): [("30", "3")],
    ("core-ci.yml", "upgrade"): [("15", "3"), ("15", "3")],
    ("api-fuzz.yml", "api-fuzz"): [("10", "3")],
    ("product-health.yml", "boot-and-check"): [("15", "10")],
}


def test_every_boot_wait_caller_keeps_its_own_limit() -> None:
    calls = _calls("ci-boot-wait")
    seen: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for workflow, job, step in calls:
        inputs = step["with"]
        seen.setdefault((workflow, job), []).append((str(inputs["timeout-minutes"]), str(inputs["interval-seconds"])))
    plugin = seen.pop(("plugin-ci.yml", "boot-and-test"))
    # The upgrade road's release boot, then the two waits every road has: all on the job's timeout.
    assert plugin == [("${{ inputs.boot_and_test_timeout_minutes }}", "10")] * 3, "every plugin wait: the job's timeout"
    assert seen == BOOT_WAIT_LIMITS


def test_a_boot_wait_runs_in_the_checkout_it_names() -> None:
    """The upgrade roads boot an older release's tree beside the job's own (tap#1420)."""
    action = _action("ci-boot-wait")
    assert action["inputs"]["working-directory"]["default"] == "."
    assert action["runs"]["steps"][0]["working-directory"] == "${{ inputs.working-directory }}"
    elsewhere = {
        (workflow, job, step["with"]["working-directory"])
        for workflow, job, step in _calls("ci-boot-wait")
        if step["with"].get("working-directory", ".") != "."
    }
    assert elsewhere == {
        ("core-ci.yml", "upgrade", "upgrade-from"),
        ("plugin-ci.yml", "boot-and-test", "_upgrade-from"),
    }


def test_no_workflow_polls_readiness_by_itself() -> None:
    """One loop: a health poll written out again in a workflow is the duplication D9 removed."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in (_load(path).get("jobs") or {}).items():
            for step in job.get("steps") or []:
                assert "health --set readiness" not in str(step.get("run", "")), f"{path.name} job {job_id}"


_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$*" in
  *" up -d") exit 0 ;;
  *" logs web") cat "$STUB_WEB_LOG" 2>/dev/null; exit 0 ;;
  *"health --set readiness"*)
    n=$(( $(cat "$STUB_COUNT" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_COUNT"
    [ "$n" -ge "${STUB_READY_AT:-999999}" ] ;;
  *) echo "unexpected docker call: $*" >&2; exit 2 ;;
esac
"""


def _boot_wait(tmp_path: Path, log: str = "", **inputs: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    (tmp_path / "web.log").write_text(log, encoding="utf-8")
    env = {
        "UP": "true",
        "UNTIL": "readiness",
        "TIMEOUT_MIN": "1",
        "INTERVAL": "3",
        "LOG_LINES": "150",
        "ABORT_HINT": "",
        "TIMEOUT_MESSAGE": "web did not become healthy within the timeout",
        "READY_NOTE": "",
        "STUB_LOG": str(tmp_path / "calls"),
        "STUB_WEB_LOG": str(tmp_path / "web.log"),
        "STUB_COUNT": str(tmp_path / "count"),
        **inputs,
    }
    # `sleep` stubbed: the loop's arithmetic, not the wall clock, is under test.
    done = _run(_body("ci-boot-wait"), tmp_path, {"docker": _DOCKER, "sleep": "#!/bin/sh\nexit 0\n"}, env)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines() if (tmp_path / "calls").exists() else []
    return done, calls


def test_the_wait_brings_the_stack_up_and_returns_once_ready(tmp_path: Path) -> None:
    done, calls = _boot_wait(tmp_path, STUB_READY_AT="3", READY_NOTE="(migrated from zero)")
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls[0] == "docker compose --env-file .env up -d"
    assert "web healthy after ~9s (migrated from zero)" in done.stdout


def test_the_wait_polls_exactly_timeout_over_interval_times_then_fails_with_the_log_tail(tmp_path: Path) -> None:
    done, calls = _boot_wait(tmp_path, UP="false", TIMEOUT_MIN="1", INTERVAL="3", TIMEOUT_MESSAGE="not in time")
    assert done.returncode == 1
    assert "::error::not in time" in done.stdout
    assert sum("health --set readiness" in c for c in calls) == 20
    assert not any(c.endswith("up -d") for c in calls), "up: false only waits"


def test_a_tap_abort_fails_at_once_with_the_whole_log(tmp_path: Path) -> None:
    done, calls = _boot_wait(tmp_path, log="boot\nTAP-ABORT: no\n", ABORT_HINT="a migration no longer applies?")
    assert done.returncode == 1
    assert "boot aborted (TAP-ABORT sentinel in web log): a migration no longer applies?" in done.stdout
    assert "TAP-ABORT: no" in done.stdout
    assert not any("health" in c for c in calls)


def test_migrate_started_returns_on_the_pre_boot_marker(tmp_path: Path) -> None:
    done, calls = _boot_wait(tmp_path, log="==> Running database migrations\n", UP="false", UNTIL="migrate-started")
    assert done.returncode == 0 and "migrate is running" in done.stdout
    assert not any("health" in c for c in calls)


def test_migrate_started_falls_through_to_readiness_for_a_harness_without_the_marker(tmp_path: Path) -> None:
    done, _ = _boot_wait(tmp_path, UP="false", UNTIL="migrate-started", STUB_READY_AT="1")
    assert done.returncode == 0 and "already healthy" in done.stdout


@pytest.mark.parametrize(
    "inputs",
    [
        {"TIMEOUT_MIN": "1", "INTERVAL": "7"},
        {"TIMEOUT_MIN": "0"},
        {"INTERVAL": "three"},
        {"LOG_LINES": ""},
        {"UNTIL": "healthy"},
        {"UP": "yes"},
    ],
)
def test_a_bad_input_fails_before_anything_runs(tmp_path: Path, inputs: dict[str, str]) -> None:
    done, calls = _boot_wait(tmp_path, **inputs)
    assert done.returncode == 1 and "::error::ci-boot-wait:" in done.stdout
    assert calls == []


def test_every_wait_command_is_no_sync() -> None:
    body = _body("ci-boot-wait")
    assert "uv run " not in body.replace("uv run --no-sync ", "")


# --------------------------------------------------------------------------- #
# ci-container-uid and ci-secrets-root
# --------------------------------------------------------------------------- #


def test_every_stack_lane_aligns_the_uid_through_the_one_action() -> None:
    callers = {(workflow, job) for workflow, job, _ in _calls("ci-container-uid")}
    assert callers == {
        ("core-ci.yml", "line"),
        ("core-ci.yml", "cold-boot"),
        ("core-ci.yml", "from-zero"),
        ("core-ci.yml", "upgrade"),
        ("api-fuzz.yml", "api-fuzz"),
        ("plugin-ci.yml", "boot-and-test"),
        ("product-health.yml", "boot-and-check"),
    }
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job in (_load(path).get("jobs") or {}).values():
            for step in job.get("steps") or []:
                assert "TAP_USER=" not in str(step.get("run", "")), f"{path.name}: a copy of the uid block"


@pytest.mark.parametrize(("uid", "code", "written"), [("1001", 0, "TAP_USER=1001:0\n"), ("0", 1, "")])
def test_the_uid_action_exports_the_runner_uid_and_refuses_root(
    tmp_path: Path, uid: str, code: int, written: str
) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("")
    done = _run(_body("ci-container-uid"), tmp_path, {"id": f"#!/bin/sh\necho {uid}\n"}, {"GITHUB_ENV": str(env_file)})
    assert done.returncode == code
    assert env_file.read_text() == written
    if code:
        assert "Refusing" in done.stdout


def _secrets(tmp_path: Path, mode: str, subdir: str = "") -> subprocess.CompletedProcess[str]:
    return _run(_body("ci-secrets-root"), tmp_path, {}, {"MODE": mode, "SUBDIR": subdir})


def test_create_makes_an_empty_root_and_replaces_a_stray_link(tmp_path: Path) -> None:
    (tmp_path / "tap_secrets").symlink_to(tmp_path / "elsewhere")
    done = _secrets(tmp_path, "create", "tap_plugins")
    assert done.returncode == 0, done.stdout + done.stderr
    root = tmp_path / "tap_secrets"
    assert root.is_dir() and not root.is_symlink() and [p.name for p in root.iterdir()] == ["tap_plugins"]


def test_clear_removes_a_stray_file_and_refuses_a_directory(tmp_path: Path) -> None:
    (tmp_path / "tap_secrets").write_text("stray")
    assert _secrets(tmp_path, "clear").returncode == 0
    assert not (tmp_path / "tap_secrets").exists()
    (tmp_path / "tap_secrets").mkdir()
    done = _secrets(tmp_path, "clear")
    assert done.returncode == 1 and "refusing to build with it in the context" in done.stdout


@pytest.mark.parametrize(("mode", "subdir"), [("make", ""), ("create", "../out"), ("create", "/etc"), ("clear", "x")])
def test_a_bad_secrets_root_input_fails(tmp_path: Path, mode: str, subdir: str) -> None:
    done = _secrets(tmp_path, mode, subdir)
    assert done.returncode == 1 and "::error::ci-secrets-root:" in done.stdout
    assert not (tmp_path / "out").exists()


def test_every_secrets_root_caller_states_its_mode() -> None:
    modes = sorted((workflow, job, step["with"]["mode"]) for workflow, job, step in _calls("ci-secrets-root"))
    assert modes == [
        ("api-fuzz.yml", "api-fuzz", "create"),
        ("core-ci.yml", "cold-boot", "create"),
        ("core-ci.yml", "from-zero", "create"),
        ("core-ci.yml", "line", "create"),
        ("core-ci.yml", "upgrade", "create"),
        ("core-ci.yml", "upgrade", "create"),
        ("plugin-ci.yml", "boot-and-test", "clear"),
        ("plugin-ci.yml", "boot-and-test", "create"),
        ("plugin-ci.yml", "boot-and-test", "create"),
    ]


def test_create_makes_the_root_in_the_named_checkout(tmp_path: Path) -> None:
    """The upgrade roads give the release's tree its own empty root (tap#1420)."""
    step = _action("ci-secrets-root")["runs"]["steps"][0]
    assert step["working-directory"] == "${{ inputs.working-directory }}"
    (tmp_path / "upgrade-from").mkdir()
    done = _run(_body("ci-secrets-root"), tmp_path / "upgrade-from", {}, {"MODE": "create", "SUBDIR": ""})
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "upgrade-from" / "tap_secrets").is_dir() and not (tmp_path / "tap_secrets").exists()


# --------------------------------------------------------------------------- #
# ci-release-images
# --------------------------------------------------------------------------- #

_PEELED = "c" * 40


def _release(tmp_path: Path, frm: str, tag: str, refs: str) -> subprocess.CompletedProcess[str]:
    stubs = {
        "gh": f"#!/bin/sh\nprintf '%s\\n' '{tag}'\n",
        "git": f"#!/bin/sh\ncase \"$1\" in describe) printf '%s\\n' '{tag}' ;; ls-remote) printf '{refs}' ;; esac\n",
    }
    (tmp_path / "out").write_text("")
    (tmp_path / "summary").write_text("")
    env = {
        "FROM": frm,
        "GH_TOKEN": "x",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    return _run(_body("ci-release-images"), tmp_path, stubs, env)


@pytest.mark.parametrize("frm", ["latest-release", "previous-release"])
def test_the_release_resolves_to_the_peeled_commit_of_a_semver_tag(tmp_path: Path, frm: str) -> None:
    refs = f"{'a' * 40}\\trefs/tags/v0.6.2\\n{_PEELED}\\trefs/tags/v0.6.2^{{}}\\n"
    done = _release(tmp_path, frm, "v0.6.2", refs)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.2\ncommit={_PEELED}\n"


@pytest.mark.parametrize(
    ("frm", "tag", "says"),
    [
        ("", "v0.6.2", "from must be latest-release or previous-release"),
        ("main", "v0.6.2", "from must be latest-release or previous-release"),
        ("latest-release", "v0.6.2-rc1", "is not vX.Y.Z"),
        ("latest-release", "main", "is not vX.Y.Z"),
    ],
)
def test_the_release_must_be_declared_and_a_semver_tag(tmp_path: Path, frm: str, tag: str, says: str) -> None:
    done = _release(tmp_path, frm, tag, "")
    assert done.returncode == 1 and says in done.stdout
    assert (tmp_path / "out").read_text() == ""


def test_a_tag_naming_no_commit_is_refused(tmp_path: Path) -> None:
    done = _release(tmp_path, "latest-release", "v0.6.2", "")
    assert done.returncode == 1 and "does not name a commit" in done.stdout


def test_release_images_are_pulled_by_verified_digest_only() -> None:
    pull = _body("ci-release-images", 1)
    assert '--source-digest "$COMMIT"' in pull and "--deny-self-hosted-runners" in pull
    assert 'docker pull --quiet "$image@$index"' in pull
    assert "sha256sum" in pull, "the digest is hashed from the served bytes, not read off a field"
    assert "build" not in pull.replace("buildx", ""), "no fallback: a missing release image fails"


# --------------------------------------------------------------------------- #
# ci-test-template
# --------------------------------------------------------------------------- #


def test_every_template_build_goes_through_the_one_action() -> None:
    calls = sorted((workflow, job, step["with"]["background"]) for workflow, job, step in _calls("ci-test-template"))
    assert calls == [
        ("core-ci.yml", "cold-boot", "false"),
        ("core-ci.yml", "line", "false"),
        ("plugin-ci.yml", "boot-and-test", "true"),
    ]
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job in (_load(path).get("jobs") or {}).values():
            for step in job.get("steps") or []:
                run = str(step.get("run", ""))
                assert "tap_test_template scripts/build-test-template" not in run, f"{path.name}: a copy of the build"


_TEMPLATE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_LOG"
"""


@pytest.mark.parametrize("background", ["false", "true"])
def test_the_template_action_runs_the_one_build_command(tmp_path: Path, background: str) -> None:
    log = tmp_path / "calls"
    done = _run(
        _body("ci-test-template"),
        tmp_path,
        {"docker": _TEMPLATE_DOCKER},
        {"BACKGROUND": background, "STUB_LOG": str(log)},
    )
    assert done.returncode == 0, done.stdout + done.stderr
    (call,) = log.read_text(encoding="utf-8").splitlines()
    assert "TAP_TEST_DB_TEMPLATE=tap_test_template scripts/build-test-template" in call
    if background == "true":
        assert call.startswith("compose --env-file .env exec -d -T web sh -c ")
        assert "> .tap-ci/template.log 2>&1; echo $? > .tap-ci/template.rc" in call
        assert (tmp_path / ".tap-ci").is_dir()
    else:
        assert call.startswith("compose --env-file .env exec -T web sh -c ") and "template.rc" not in call


def test_a_bad_background_value_fails(tmp_path: Path) -> None:
    done = _run(
        _body("ci-test-template"),
        tmp_path,
        {"docker": _TEMPLATE_DOCKER},
        {"BACKGROUND": "yes", "STUB_LOG": "/dev/null"},
    )
    assert done.returncode == 1 and "::error::ci-test-template:" in done.stdout


# --------------------------------------------------------------------------- #
# owner-issue.yml (a reusable workflow, not an action: see its header)
# --------------------------------------------------------------------------- #

_OWNER_GH = """#!/bin/sh
case "$1 $2" in
  "api repos/"*) echo false ;;
  "issue list") echo "[]" ;;
  *) echo "$*" >> "$GH_LOG" ;;
esac
"""
_OWNER_JQ = """#!/bin/sh
cat >/dev/null
for a; do [ "$a" = length ] && { echo 0; exit 0; }; done
exit 0
"""


@pytest.mark.parametrize(
    ("result", "code", "files"),
    [("failure", 0, True), ("success", 0, False), ("cancelled", 0, False), ("skipped", 0, False)],
)
def test_core_mains_reporter_files_on_failure_without_failing_itself(
    tmp_path: Path, result: str, code: int, files: bool
) -> None:
    """product-lines passes no second row and fail_on_red: false, which is what its own copy did."""
    caller = _load(WORKFLOWS / "product-lines.yml")["jobs"]["owner-issue"]["with"]
    script = _load(WORKFLOWS / "owner-issue.yml")["jobs"]["owner-issue"]["steps"][0]["run"]
    log = tmp_path / "gh.log"
    env = {
        "GH_LOG": str(log),
        "GITHUB_SERVER_URL": "https://github.example",
        "GITHUB_REPOSITORY": "unified-systems-com/tap",
        "GITHUB_RUN_ID": "1",
        "RESULT": result,
        "SECONDARY_RESULT": "",
        "SECONDARY_NAME": "",
        "TITLE": caller["title"],
        "MARKER": caller["marker"],
        "ASSIGNEE": caller["assignee"],
        "SUBJECT": caller["subject"],
        "HEADLINE": caller["headline"],
        "EXPLANATION": caller["explanation"],
        "DETAIL": "",
        "FAIL_ON_RED": str(caller["fail_on_red"]).lower(),
        "LIMIT": "1000",
    }
    done = _run(script, tmp_path, {"gh": _OWNER_GH, "jq": _OWNER_JQ}, env)
    assert done.returncode == code, done.stdout + done.stderr
    writes = log.read_text() if log.exists() else ""
    assert ("issue create" in writes) is files
    if files:
        assert "--assignee notgeorge" in writes and caller["marker"] in writes


def test_the_reporter_refuses_a_marker_that_is_not_an_html_comment(tmp_path: Path) -> None:
    script = _load(WORKFLOWS / "owner-issue.yml")["jobs"]["owner-issue"]["steps"][0]["run"]
    done = _run(
        script,
        tmp_path,
        {"gh": _OWNER_GH, "jq": _OWNER_JQ},
        {
            "MARKER": "visible",
            "GH_LOG": "/dev/null",
            "GITHUB_SERVER_URL": "x",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "1",
        },
    )
    assert done.returncode == 1 and "must be an HTML comment" in done.stdout


# --------------------------------------------------------------------------- #
# Small repeats: the PR-author identity and setup-repo-python
# --------------------------------------------------------------------------- #


def test_product_lines_sets_the_pr_author_identity_once() -> None:
    workflow = _load(WORKFLOWS / "product-lines.yml")
    assert workflow["env"] == {
        "PR_AUTHOR": "${{ github.event.pull_request.user.login }}",
        "PR_AUTHOR_ID": "${{ github.event.pull_request.user.id }}",
        "PR_AUTHOR_TYPE": "${{ github.event.pull_request.user.type }}",
    }
    raw = (WORKFLOWS / "product-lines.yml").read_text(encoding="utf-8")
    assert raw.count("github.event.pull_request.user.id") == 1, "a second copy of the identity triple"


def test_setup_repo_python_derives_the_version_from_pyproject() -> None:
    (step,) = _action("setup-repo-python")["runs"]["steps"]
    assert str(step["uses"]).startswith("actions/setup-python@")
    assert step["with"] == {"python-version-file": "pyproject.toml"}
    callers = sorted((workflow, job) for workflow, job, _ in _calls("setup-repo-python"))
    assert callers == [
        ("plugin-ci.yml", "boot-and-test"),
        # tap.ci_triggers, the migration jobs' triggers (tap#1420).
        ("plugin-nightly.yml", "migration-triggers"),
        ("product-lines.yml", "pins"),
        ("product-lines.yml", "pr-title"),
        ("product-lines.yml", "rids"),
        ("product-lines.yml", "setup"),
    ]
