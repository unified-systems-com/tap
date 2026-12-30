"""The shared CI actions under `.github/actions/` (tap#1421, the 0.5 break plan's D9).

Each one replaced a block written out in several workflows. These tests hold two things: the
action's own behaviour, run from its committed step bodies under stub tools, and that every
caller still passes the value it had before the merge. The time limits in particular were left
per caller on purpose; consolidating them is the maintainer's decision, so a test pins each
caller's value and a change to one is a visible, reviewed edit here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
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
        ("saml-e2e.yml", "saml-e2e"),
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
        ("saml-e2e.yml", "saml-e2e", "create"),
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
# ci-fixture-plugin (tap#1730)
# --------------------------------------------------------------------------- #

_FIXTURE_PATH = "tap_plugins/tests/fixtures/validation_sample"
_FIXTURE_SOURCE = {"type": "editable", "path": _FIXTURE_PATH}


#: ``declared`` for a core_ci that does not declare validation_sample at all.
_UNDECLARED = "undeclared"


def _fixture_tree(
    tmp_path: Path,
    declared: Any = None,
    staged: list[dict[str, Any]] | None = None,
    enabled: Any = True,
) -> Path:
    """A tree with a core_ci declaring validation_sample as ``declared`` (None: the fixture's own
    in-tree source) with ``enabled``, and a staged profile."""
    if declared is None:
        declared = dict(_FIXTURE_SOURCE)
    (tmp_path / "boot").mkdir()
    (tmp_path / _FIXTURE_PATH).mkdir(parents=True)
    core_ci: list[dict[str, Any]] = [{"slug": "grid_fixtures", "source": {"type": "git"}}]
    if declared != _UNDECLARED:
        entry = {"slug": "validation_sample", "enabled": enabled, "source": declared, "note": "Fixture."}
        if enabled == _UNDECLARED:
            del entry["enabled"]
        core_ci.append(entry)
    (tmp_path / "boot" / "core_ci.boot.json").write_text(json.dumps({"install": {"plugins": core_ci}}))
    profile = {"install": {"plugins": staged if staged is not None else [{"slug": "aws_core", "source": {}}]}}
    (tmp_path / "boot" / "_ext_ci__dev.boot.json").write_text(json.dumps(profile))
    return tmp_path / "boot" / "_ext_ci__dev.boot.json"


def _add_fixture(cwd: Path, plugin: str = "validation_sample", profile: str = "_ext_ci__dev") -> Any:
    return _run(_body("ci-fixture-plugin"), cwd, {}, {"PLUGIN": plugin, "PROFILE": profile})


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
def test_the_fixture_plugin_is_appended_as_the_trees_own_core_ci_declares_it(tmp_path: Path) -> None:
    staged = _fixture_tree(tmp_path)
    done = _add_fixture(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    plugins = json.loads(staged.read_text())["install"]["plugins"]
    assert [p["slug"] for p in plugins] == ["aws_core", "validation_sample"]
    assert plugins[1] == {"slug": "validation_sample", "enabled": True, "source": _FIXTURE_SOURCE, "note": "Fixture."}
    assert "added validation_sample" in done.stdout


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
def test_a_profile_already_declaring_the_same_source_is_left_as_it_is(tmp_path: Path) -> None:
    staged = _fixture_tree(
        tmp_path, staged=[{"slug": "validation_sample", "enabled": True, "source": dict(_FIXTURE_SOURCE)}]
    )
    before = staged.read_text()
    done = _add_fixture(tmp_path)
    assert done.returncode == 0 and "left as it is" in done.stdout
    assert staged.read_text() == before


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
@pytest.mark.parametrize(
    ("declared", "staged", "enabled", "says"),
    [
        (_UNDECLARED, None, True, "declares validation_sample 0 times"),
        ({"type": "git", "url": "https://example.invalid/x"}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable", "path": "../outside"}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable", "path": "/abs"}, None, True, "not an in-tree editable fixture"),
        # An empty, omitted or `.` path would name the checkout root, which is a directory.
        ({"type": "editable", "path": ""}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable"}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable", "path": "."}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable", "path": "./"}, None, True, "not an in-tree editable fixture"),
        ({"type": "editable", "path": "tap_plugins/tests/fixtures/absent"}, None, True, "which this tree does not have"),
        (None, [{"slug": "validation_sample", "enabled": True, "source": {"type": "git"}}], True, "already declares"),
        # Boot installs only `enabled: true` (absent = disabled): a disabled entry never succeeds.
        (None, None, False, "enabled=False"),
        (None, None, _UNDECLARED, "enabled=None"),
        (None, None, "true", "enabled='true'"),
        (None, [{"slug": "validation_sample", "enabled": False, "source": dict(_FIXTURE_SOURCE)}], True, "enabled=False"),
        (None, [{"slug": "validation_sample", "source": dict(_FIXTURE_SOURCE)}], True, "enabled=None"),
    ],
)
def test_the_fixture_plugin_fails_loudly_rather_than_skipping(
    tmp_path: Path, declared: Any, staged: list[dict[str, Any]] | None, enabled: Any, says: str
) -> None:
    profile = _fixture_tree(tmp_path, declared=declared, staged=staged, enabled=enabled)
    before = profile.read_text()
    done = _add_fixture(tmp_path)
    assert done.returncode == 1 and "::error::ci-fixture-plugin:" in done.stdout and says in done.stdout, done.stdout
    assert profile.read_text() == before


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
@pytest.mark.parametrize(
    ("target", "says"),
    [
        ("../../outside", "not strictly inside the checkout"),  # a relative symlink out of the checkout
        ("..", "not strictly inside the checkout"),  # onto the checkout root itself
        ("../../outside/missing", "not strictly inside the checkout"),  # dangling, and outside
    ],
)
def test_a_symlinked_fixture_path_must_resolve_strictly_inside_the_checkout(
    tmp_path: Path, target: str, says: str
) -> None:
    """The path's spelling is in-tree; where it resolves is what boot would install."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tmp_path / "outside").mkdir()
    link = "tap_plugins/link"
    profile = _fixture_tree(tree, declared={"type": "editable", "path": link})
    (tree / link).symlink_to(target)
    before = profile.read_text()
    done = _add_fixture(tree)
    assert done.returncode == 1 and "::error::ci-fixture-plugin:" in done.stdout and says in done.stdout, done.stdout
    assert profile.read_text() == before


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
def test_a_symlinked_fixture_path_inside_the_checkout_is_followed(tmp_path: Path) -> None:
    link = "tap_plugins/link"
    profile = _fixture_tree(tmp_path, declared={"type": "editable", "path": link})
    (tmp_path / link).symlink_to("tests/fixtures/validation_sample")
    done = _add_fixture(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert [p["slug"] for p in json.loads(profile.read_text())["install"]["plugins"]] == ["aws_core", "validation_sample"]


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
@pytest.mark.parametrize(
    ("plugin", "profile"), [("", "_ext_ci__dev"), ("a/b", "_ext_ci__dev"), ("x", "../x"), ("x", "")]
)
def test_a_bad_fixture_plugin_input_fails(tmp_path: Path, plugin: str, profile: str) -> None:
    _fixture_tree(tmp_path)
    done = _add_fixture(tmp_path, plugin, profile)
    assert done.returncode == 1 and "::error::ci-fixture-plugin:" in done.stdout


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
def test_the_fixture_plugin_works_in_the_checkout_it_names() -> None:
    action = _action("ci-fixture-plugin")
    assert action["runs"]["steps"][0]["working-directory"] == "${{ inputs.working-directory }}"
    # Which plugin, and into which profile, are the caller's to declare: no defaults.
    required = {name for name, spec in action["inputs"].items() if spec.get("required")}
    assert required == {"plugin", "profile"}


@pytest.mark.spec("req-tap-plugin-extdev-repo-ci-19")
def test_the_core_ci_entry_the_action_reads_is_an_in_tree_editable_fixture() -> None:
    """The entry the harness side copies exists, in the form the action requires."""
    from tap_boot.upgrade_fixture import FIXTURE_PLUGIN

    record = json.loads((REPO_ROOT / "boot" / "core_ci.boot.json").read_text(encoding="utf-8"))
    (entry,) = [p for p in record["install"]["plugins"] if p["slug"] == FIXTURE_PLUGIN]
    assert entry["enabled"] is True and entry["source"]["type"] == "editable"
    assert (REPO_ROOT / entry["source"]["path"]).is_dir()


# --------------------------------------------------------------------------- #
# ci-release-images
# --------------------------------------------------------------------------- #

_PEELED = "c" * 40
_ACTION_DIR = Path(__file__).resolve().parents[2] / ".github" / "actions" / "ci-release-images"


def _release(tmp_path: Path, frm: str, tag: str, refs: str) -> subprocess.CompletedProcess[str]:
    stubs = {
        "gh": f"#!/bin/sh\nprintf '%s\\n' '{tag}'\n",
        # previous-release lists the tags behind HEAD^ (`git tag --merged`); this history has one.
        "git": f"#!/bin/sh\ncase \"$1\" in tag) printf '%s\\n' '{tag}' ;; ls-remote) printf '{refs}' ;; esac\n",
    }
    (tmp_path / "out").write_text("")
    (tmp_path / "summary").write_text("")
    env = {
        "FROM": frm,
        "COMMIT_IN": "",
        "IMAGES": "tap-web tap-db",
        "GH_TOKEN": "x",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_ACTION_PATH": str(_ACTION_DIR),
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
        ("", "v0.6.2", "from must be latest-release, previous-release, main-tip or commit"),
        ("main", "v0.6.2", "from must be latest-release, previous-release, main-tip or commit"),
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


def test_previous_release_refuses_a_shallow_checkout_by_name(tmp_path: Path) -> None:
    stubs = {"git": '#!/bin/sh\ncase "$1" in rev-parse) echo true ;; describe) echo v0.6.2 ;; esac\n'}
    (tmp_path / "out").write_text("")
    env = {
        "FROM": "previous-release",
        "COMMIT_IN": "",
        "IMAGES": "tap-web tap-db",
        "GH_TOKEN": "x",
        "GITHUB_ACTION_PATH": str(_ACTION_DIR),
    }
    done = _run(_body("ci-release-images"), tmp_path, stubs, {**env, "GITHUB_OUTPUT": str(tmp_path / "out")})
    assert done.returncode == 1 and "this checkout is shallow" in done.stdout
    assert (tmp_path / "out").read_text() == ""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — git on a temp repo the test made; argv list, no shell
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_the_web_image_decision_keeps_a_full_clone_full_for_previous_release(tmp_path: Path) -> None:
    """v0.6.3 (run 46322469553): the release gate checks out a tag with fetch-depth 0, and the tag's
    commit is still main's tip. The decide step's `git fetch origin main --depth 1` then marked that
    commit shallow, HEAD^ stopped existing, and previous-release's `git describe HEAD^` failed. Run
    the committed decide body on that exact shape and require HEAD^ and its tag to survive it."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    for n in ("1", "2"):
        _git(origin, "commit", "-q", "--allow-empty", "-m", n)
    _git(origin, "tag", "v0.0.1", "HEAD~1")
    _git(origin, "tag", "v0.0.2")
    _git(tmp_path, "clone", "-q", "--no-local", str(origin), "harness")
    harness = tmp_path / "harness"
    _git(harness, "checkout", "-q", "refs/tags/v0.0.2")
    decide = next(s for s in _action("ci-web-image")["runs"]["steps"] if s.get("id") == "decide")
    (tmp_path / "out").write_text("")
    env = {"HARNESS_SHA": "", "GITHUB_OUTPUT": str(tmp_path / "out")}
    done = _run(str(decide["run"]), harness, {}, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "skip=origin/main could not be fetched" not in (tmp_path / "out").read_text()
    assert _git(harness, "rev-parse", "--is-shallow-repository") == "false"
    assert _git(harness, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*.[0-9]*.[0-9]*", "HEAD^") == "v0.0.1"


def test_release_images_are_pulled_by_verified_digest_only() -> None:
    pull = _body("ci-release-images", 1)
    assert '--source-digest "$COMMIT"' in pull and "--deny-self-hosted-runners" in pull
    assert 'docker pull --quiet "$image@$index"' in pull
    assert "sha256sum" in pull, "the digest is hashed from the served bytes, not read off a field"
    assert "build" not in pull.replace("buildx", ""), "no fallback: a missing release image fails"


# --------------------------------------------------------------------------- #
# Every tap image a CI stack boots is pulled by verified digest (tap#1424)
# --------------------------------------------------------------------------- #

# The two actions that resolve a tap image's tag, verify the digest's provenance and pull by it.
# Everywhere else a tap image is named, it is named by digest or by the local tag they load.
VERIFIED_PULL_ACTIONS = {"ci-web-image", "ci-release-images"}
# The registry and owner, literal or as the `${REGISTRY}`/`${OWNER}` env the publish workflows use;
# the image, literal `tap-*` or ANY variable (`${IMAGE}`, `${{ matrix.image }}`, `$name`): a variable
# image name is how trivy-nightly's `ghcr.io/unified-systems-com/${IMAGE}:latest` hid from a grep.
_VAR = r"(?:\$\{\{[^}]*\}\}|\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*)"
_TAP_IMAGE = re.compile(
    rf"(?:ghcr\.io|\$\{{REGISTRY\}}|\$\{{\{{\s*env\.REGISTRY\s*\}}\}})"
    rf"/(?:unified-systems-com|\$\{{OWNER\}}|\$\{{\{{\s*env\.OWNER\s*\}}\}})"
    rf"/(?:tap-[a-z0-9-]+|{_VAR})(?P<next>.?)"
)


def _names_by_tag(line: str) -> bool:
    """True when the line names a tap image by tag. The one form let through is a BuildKit layer
    cache (`type=registry,ref=<image>:buildcache-<arch>`): it is not an image anything pulls or
    boots, and its poisoning is the residual req-cicd-supply-chain-provenance-1 names and accepts."""
    return any(
        match.group("next") == ":"
        and not (
            line[: match.start()].endswith("type=registry,ref=")
            and line[match.end() :].startswith("buildcache-")
        )
        for match in _TAP_IMAGE.finditer(line)
    )


@pytest.mark.parametrize(
    ("line", "by_tag"),
    [
        ("    image: ghcr.io/unified-systems-com/tap-db:latest", True),
        ('echo "ref=ghcr.io/unified-systems-com/${IMAGE}:latest" >> "$GITHUB_OUTPUT"', True),
        ('echo "ref=ghcr.io/unified-systems-com/${IMAGE}:${tag#v}"', True),
        ("image-ref: ${{ env.REGISTRY }}/${{ env.OWNER }}/${{ matrix.image }}:sha-${{ steps.meta.outputs.short }}", True),
        ('ref="${REGISTRY}/${OWNER}/$name:latest"', True),
        ("    image: ${TAP_DB_IMAGE:?TAP_DB_IMAGE unset}", False),
        ("image-ref: ${{ steps.images.outputs.pulled }}", False),
        ('image="ghcr.io/unified-systems-com/$name"', False),
        ("tap-web: ghcr.io/unified-systems-com/tap-web@sha256:abc", False),
        ("cache-from: type=registry,ref=${{ env.REGISTRY }}/${{ env.OWNER }}/${{ matrix.image }}:buildcache-amd64", False),
        ("cache-from: ref=${{ env.REGISTRY }}/${{ env.OWNER }}/${{ matrix.image }}:buildcache-amd64", True),
        ("type=registry,ref=ghcr.io/unified-systems-com/tap-db:latest", True),
    ],
)
def test_the_tag_matcher_sees_literal_and_variable_image_names(line: str, by_tag: bool) -> None:
    assert _names_by_tag(line) is by_tag


def _code_lines(path: Path) -> list[tuple[int, str]]:
    """(line number, text) of every line that is not a YAML comment."""
    return [
        (n, line)
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if not line.lstrip().startswith("#")
    ]


def test_no_workflow_or_compose_file_names_a_tap_image_by_tag_outside_the_verified_actions() -> None:
    """A tap image named by tag anywhere but the two verifying actions is a pull nobody checked:
    tap-db:latest in docker-compose.ci.yml and product-health's `:latest` pair were exactly that."""
    files = [
        *sorted(WORKFLOWS.glob("*.yml")),
        *sorted(REPO_ROOT.glob("docker-compose*.yml")),
        *(path for path in sorted(ACTIONS.glob("*/action.yml")) if path.parent.name not in VERIFIED_PULL_ACTIONS),
    ]
    by_tag = [
        f"{path.relative_to(REPO_ROOT)}:{n}: {line.strip()}"
        for path in files
        for n, line in _code_lines(path)
        if _names_by_tag(line)
    ]
    assert by_tag == []


def test_the_ci_overlay_boots_only_the_db_image_the_action_verified() -> None:
    db = _load(REPO_ROOT / "docker-compose.ci.yml")["services"]["db"]
    assert db["image"] == "tap-db:ci"
    assert db["pull_policy"] == "never", "compose must never fetch the db image itself"


def test_every_ci_overlay_lane_loads_its_images_through_the_verifying_action() -> None:
    """A job that boots the CI overlay needs tap-db:ci, which only ci-web-image provides."""
    lanes = 0
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in (_load(path).get("jobs") or {}).items():
            if "docker-compose.ci.yml" not in str((job.get("env") or {}).get("COMPOSE_FILE", "")):
                continue
            lanes += 1
            uses = [str(step.get("uses", "")) for step in job.get("steps") or []]
            assert any(u.endswith(".github/actions/ci-web-image") for u in uses), f"{path.name}:{job_id}"
    assert lanes >= 6, lanes


_DB_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$*" in
  "buildx imagetools inspect --raw "*) [ -n "${STUB_INDEX_BYTES:-}" ] || exit 1; printf '%s' "$STUB_INDEX_BYTES" ;;
  "pull --quiet "*|"tag "*) exit 0 ;;
  *) echo "unexpected docker call: $*" >&2; exit 2 ;;
esac
"""
_DB_GH = """#!/usr/bin/env bash
# The attestation count the release pull reads first (one page); not logged as a call.
[ "$1" = api ] && { echo "${STUB_ATTESTATIONS:-1}"; exit 0; }
echo "gh $*" >> "$STUB_LOG"
[ -n "${STUB_GH_OUT:-}" ] && printf '%s\\n' "$STUB_GH_OUT"
exit "${STUB_GH_RC:-0}"
"""
_INDEX = '{"mediaType":"application/vnd.oci.image.index.v1+json"}'


def _db_step() -> dict[str, Any]:
    steps = _action("ci-web-image")["runs"]["steps"]
    db = next(step for step in steps if step.get("id") == "db")
    assert isinstance(db, dict), "ci-web-image's `db` step is not a mapping"
    return db


def _run_stubbed(body: str, tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], str, list[str]]:
    for name in ("out", "summary"):
        (tmp_path / name).write_text("")
    full = {
        "GH_TOKEN": "x",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "STUB_LOG": str(tmp_path / "calls"),
        "STUB_INDEX_BYTES": _INDEX,
        **env,
    }
    done = _run(body, tmp_path, {"docker": _DB_DOCKER, "gh": _DB_GH}, full)
    log = tmp_path / "calls"
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, (tmp_path / "out").read_text(), calls


def test_the_db_image_is_pulled_by_the_digest_of_the_bytes_served_once_verified(tmp_path: Path) -> None:
    step = _db_step()
    steps = _action("ci-web-image")["runs"]["steps"]
    first_web = next(i for i, s in enumerate(steps) if s.get("id") in {"decide", "prebuilt"})
    assert steps.index(step) < first_web, "the db is checked before any web pull or build"
    assert "continue-on-error" not in step and "if" not in step, "the db step always runs and always counts"
    done, out, calls = _run_stubbed(str(step["run"]), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    image = "ghcr.io/unified-systems-com/tap-db"
    ref = f"{image}@sha256:{hashlib.sha256(_INDEX.encode()).hexdigest()}"
    assert calls[0] == f"docker buildx imagetools inspect --raw {image}:latest"
    verify = calls[1]
    assert verify.startswith(f"gh attestation verify oci://{ref} ")
    for flag in (
        "--repo unified-systems-com/tap",
        "--signer-workflow unified-systems-com/tap/.github/workflows/publish-images.yml",
        "--source-ref refs/heads/main",
        "--predicate-type https://slsa.dev/provenance/v1",
        "--deny-self-hosted-runners",
    ):
        assert flag in verify, flag
    assert calls[2:] == [f"docker pull --quiet {ref}", f"docker tag {ref} tap-db:ci", f"docker tag {ref} {image}:latest"]
    assert out == f"image={ref}\n"


@pytest.mark.parametrize(
    ("env", "says"),
    [({"STUB_INDEX_BYTES": ""}, "could not be read"), ({"STUB_GH_RC": "1"}, "does not verify")],
)
def test_a_db_image_that_does_not_verify_fails_and_pulls_nothing(
    tmp_path: Path, env: dict[str, str], says: str
) -> None:
    done, out, calls = _run_stubbed(str(_db_step()["run"]), tmp_path, **env)
    assert done.returncode == 1 and says in done.stdout
    assert out == ""
    assert not any(c.startswith(("docker pull", "docker tag")) for c in calls), calls


def test_main_tip_takes_its_commit_from_tap_webs_verified_provenance(tmp_path: Path) -> None:
    done, out, calls = _run_stubbed(_body("ci-release-images"), tmp_path, FROM="main-tip", COMMIT_IN="", IMAGES="tap-web tap-db", STUB_GH_OUT=_PEELED)
    assert done.returncode == 0, done.stdout + done.stderr
    assert out == f"tag=latest\ncommit={_PEELED}\n"
    assert calls[0] == "docker buildx imagetools inspect --raw ghcr.io/unified-systems-com/tap-web:latest"
    digest = hashlib.sha256(_INDEX.encode()).hexdigest()
    assert calls[1].startswith(f"gh attestation verify oci://ghcr.io/unified-systems-com/tap-web@sha256:{digest} ")
    assert "--signer-workflow unified-systems-com/tap/.github/workflows/publish-images.yml" in calls[1]
    assert "--deny-self-hosted-runners" in calls[1]


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"STUB_INDEX_BYTES": ""}, "could not be read"),
        ({"STUB_GH_RC": "1", "STUB_GH_OUT": _PEELED}, "does not verify"),
        # More than one commit (or none) on the certificate: the jq filter prints nothing.
        ({"STUB_GH_OUT": ""}, "does not name exactly one main commit"),
    ],
)
def test_main_tip_without_one_verified_commit_fails(tmp_path: Path, env: dict[str, str], says: str) -> None:
    done, out, _calls = _run_stubbed(_body("ci-release-images"), tmp_path, FROM="main-tip", COMMIT_IN="", IMAGES="tap-web tap-db", **env)
    assert done.returncode == 1 and says in done.stdout
    assert out == ""


def test_product_health_boots_main_tips_verified_digests() -> None:
    steps = _load(WORKFLOWS / "product-health.yml")["jobs"]["boot-and-check"]["steps"]
    resolve = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).endswith("/ci-release-images"))
    assert steps[resolve]["with"] == {"from": "main-tip", "images": "tap-web tap-db"} and steps[resolve]["id"] == "images"
    boot = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).endswith("/ci-boot-wait"))
    assert resolve < boot
    assert steps[boot]["env"]["TAP_WEB_IMAGE"] == "${{ steps.images.outputs.web-image }}"
    assert steps[boot]["env"]["TAP_DB_IMAGE"] == "${{ steps.images.outputs.db-image }}"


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
# baseline-owners-nightly.yml: every cited owner issue is open (tap#2070)
# --------------------------------------------------------------------------- #

_NIGHTLY = WORKFLOWS / "baseline-owners-nightly.yml"
# Stands in for `gh api repos/<o>/<r>/issues/<n> --jq ...`: prints the answer the --jq would.
_ISSUES_GH = """#!/bin/sh
echo "$2" >> "$GH_LOG"
case "$2" in
  */issues/1) echo open ;;
  */issues/2) echo "closed 2026-10-26T00:00:00Z" ;;
  */issues/3) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
  */issues/4) echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;
  */issues/5) echo "a pull request, not an issue" ;;
esac
"""


def _resolve_owners(tmp_path: Path, rows: list[str]) -> tuple[subprocess.CompletedProcess[str], str, list[str]]:
    (step,) = [s for s in _load(_NIGHTLY)["jobs"]["owners-open"]["steps"] if s.get("id") == "resolve"]
    citations, output, log = tmp_path / "citations.tsv", tmp_path / "output", tmp_path / "gh.log"
    citations.write_text("".join(f"{row}\n" for row in rows))
    env = {"CITATIONS": str(citations), "GITHUB_OUTPUT": str(output), "GH_LOG": str(log)}
    done = _run(step["run"], tmp_path, {"gh": _ISSUES_GH}, env)
    return done, output.read_text(), log.read_text().splitlines() if log.exists() else []


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_the_nightly_is_green_when_every_cited_issue_is_open(tmp_path: Path) -> None:
    done, output, asked = _resolve_owners(tmp_path, ["o/r#1\ta.txt (Baseline-owner)", "o/r#1\tt.py:3"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert output == "failed=\n"
    assert asked == ["repos/o/r/issues/1"], "each distinct issue is asked once"


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_the_nightly_reds_on_a_closed_missing_or_unreadable_issue_and_names_each_citer(tmp_path: Path) -> None:
    rows = ["o/r#1\tok.txt (Baseline-owner)", "o/r#2\tb.txt (Baseline-owner)", "o/r#2\tt.py:7"]
    rows += ["o/r#3\tc.py:9", "o/r#4\td.py:1", "o/r#5\te.py:2"]
    done, output, asked = _resolve_owners(tmp_path, rows)
    assert done.returncode == 1
    errors = [line for line in done.stdout.splitlines() if line.startswith("::error::")]
    assert errors == [
        "::error::b.txt (Baseline-owner) cites o/r#2, which is closed 2026-10-26T00:00:00Z",
        "::error::t.py:7 cites o/r#2, which is closed 2026-10-26T00:00:00Z",
        "::error::c.py:9 cites o/r#3, which could not be looked up: gh: Not Found (HTTP 404)",
        "::error::d.py:1 cites o/r#4, which could not be looked up: gh: Server Error (HTTP 502)",
        "::error::e.py:2 cites o/r#5, which is a pull request, not an issue",
    ]
    assert output == "failed=o/r#2 o/r#3 o/r#4 o/r#5\n"
    assert len(asked) == 5


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
@pytest.mark.parametrize("tool", ["sort", "cut", "wc"])
def test_the_nightly_reds_when_it_cannot_enumerate_the_citations(tmp_path: Path, tool: str) -> None:
    (step,) = [s for s in _load(_NIGHTLY)["jobs"]["owners-open"]["steps"] if s.get("id") == "resolve"]
    citations, output, log = tmp_path / "citations.tsv", tmp_path / "output", tmp_path / "gh.log"
    citations.write_text("o/r#1\ta.txt (Baseline-owner)\n")
    env = {"CITATIONS": str(citations), "GITHUB_OUTPUT": str(output), "GH_LOG": str(log)}
    done = _run(step["run"], tmp_path, {"gh": _ISSUES_GH, tool: "#!/bin/sh\nexit 3\n"}, env)
    assert done.returncode != 0, f"a failing `{tool}` went green: {done.stdout}"
    assert not output.exists() or "failed=" not in output.read_text()


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_a_red_scheduled_night_files_one_owner_issue() -> None:
    job = _load(_NIGHTLY)["jobs"]["owner-issue"]
    assert job["uses"] == "./.github/workflows/owner-issue.yml"
    assert job["needs"] == ["owners-open"]
    assert job["if"] == "always() && github.event_name == 'schedule'"
    assert job["with"]["result"] == "${{ needs.owners-open.result }}"
    assert job["with"]["marker"].startswith("<!--")


@pytest.mark.spec("req-dev-validation-baseline-owner-6")
def test_the_nightly_holds_least_privilege_and_no_new_limits() -> None:
    workflow = _load(_NIGHTLY)
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["owners-open"]["permissions"] == {"contents": "read", "issues": "read"}
    assert workflow["jobs"]["owner-issue"]["permissions"] == {"issues": "write"}
    raw = _NIGHTLY.read_text(encoding="utf-8")
    for limit in ("timeout-minutes", "continue-on-error", "retry", "--limit"):
        assert limit not in raw, f"{limit}: a new cap or retry needs the maintainer's approval first"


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
        # tap.baseline_owners, the nightly harvest of owner citations (tap#2070).
        ("baseline-owners-nightly.yml", "owners-open"),
        ("plugin-ci.yml", "boot-and-test"),
        # tap.ci_triggers, the migration jobs' triggers (tap#1420).
        ("plugin-nightly.yml", "migration-triggers"),
        ("product-lines.yml", "pins"),
        ("product-lines.yml", "pr-title"),
        # scripts/release_cve_gate.py on the release PR's candidate images (tap#1683).
        ("product-lines.yml", "release-pr-cve"),
        ("product-lines.yml", "rids"),
        ("product-lines.yml", "setup"),
        # scripts/release_candidate.py, the release commit's version and notes (tap#1683).
        ("publish-release-tags.yml", "release-commit"),
    ]


def test_a_named_commit_resolves_to_its_sha_manifest(tmp_path: Path) -> None:
    sha = "d" * 40
    done, out, calls = _run_stubbed(_body("ci-release-images"), tmp_path, FROM="commit", COMMIT_IN=sha, IMAGES="tap-db")
    assert done.returncode == 0, done.stdout + done.stderr
    assert out == f"tag=sha-{sha[:7]}\ncommit={sha}\n"
    assert calls == [], "the commit is the caller's; nothing is looked up to find it"


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"FROM": "commit", "COMMIT_IN": "main", "IMAGES": "tap-db"}, "needs a full 40-hex commit SHA"),
        ({"FROM": "commit", "COMMIT_IN": "", "IMAGES": "tap-db"}, "needs a full 40-hex commit SHA"),
        ({"FROM": "main-tip", "COMMIT_IN": "d" * 40, "IMAGES": "tap-db"}, "commit is read only with from: commit"),
        ({"FROM": "main-tip", "COMMIT_IN": "", "IMAGES": ""}, "images must be"),
        ({"FROM": "main-tip", "COMMIT_IN": "", "IMAGES": "tap-web; rm -rf /"}, "images must be"),
    ],
)
def test_the_commit_and_images_inputs_are_declared_never_inferred(
    tmp_path: Path, env: dict[str, str], says: str
) -> None:
    done, out, calls = _run_stubbed(_body("ci-release-images"), tmp_path, **env)
    assert done.returncode == 1 and says in done.stdout
    assert out == "" and calls == []


def test_one_requested_image_is_the_only_one_pulled(tmp_path: Path) -> None:
    sha = "d" * 40
    done, out, calls = _run_stubbed(
        _body("ci-release-images", 1), tmp_path, TAG=f"sha-{sha[:7]}", COMMIT=sha, IMAGES="tap-db"
    )
    assert done.returncode == 0, done.stdout + done.stderr
    ref = f"ghcr.io/unified-systems-com/tap-db@sha256:{hashlib.sha256(_INDEX.encode()).hexdigest()}"
    assert calls[0] == f"docker buildx imagetools inspect --raw ghcr.io/unified-systems-com/tap-db:sha-{sha[:7]}"
    assert f"--source-digest {sha}" in calls[1]
    assert calls[2:] == [f"docker pull --quiet {ref}"]
    assert out == f"db={ref}\npulled={ref}\n"


def test_a_scanned_image_that_does_not_verify_fails_with_nothing_to_scan(tmp_path: Path) -> None:
    done, out, calls = _run_stubbed(
        _body("ci-release-images", 1), tmp_path, TAG="sha-ddddddd", COMMIT="d" * 40, IMAGES="tap-web", STUB_GH_RC="1"
    )
    assert done.returncode == 1 and "does not verify" in done.stdout
    assert out == "" and not any(c.startswith("docker pull") for c in calls)


# (workflow, job): the scan jobs, each of which must scan only what ci-release-images verified.
SCANS = {
    ("trivy-nightly.yml", "scan"): "${{ matrix.target == 'latest' && 'main-tip' || 'latest-release' }}",
    ("publish-images.yml", "scan"): "commit",
    ("publish-release-tags.yml", "release-cve-scan"): "commit",
}


#: The one scan of an image nobody published: the release PR's candidate, built in the job from the
#: PR's own tree and loaded locally (tap#1683). Nothing is pulled, so there is no digest to verify;
#: the scan reads exactly the tag the build step loaded.
LOCAL_BUILD_SCANS = {("product-lines.yml", "release-pr-cve")}


def test_every_image_scan_reads_the_digest_the_action_verified() -> None:
    found = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in (_load(path).get("jobs") or {}).items():
            steps = job.get("steps") or []
            scans = [i for i, s in enumerate(steps) if str(s.get("uses", "")).endswith(".github/actions/trivy-image-scan")]
            if not scans:
                continue
            if (path.name, job_id) in LOCAL_BUILD_SCANS:
                build = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
                assert build["with"]["load"] is True and build["with"]["push"] is False
                assert all(steps[i]["with"]["image-ref"] == build["with"]["tags"] for i in scans)
                assert not any(str(s.get("uses", "")).endswith("/ci-release-images") for s in steps)
                continue
            found.add((path.name, job_id))
            resolve = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).endswith("/ci-release-images"))
            assert steps[resolve]["id"] == "images"
            assert steps[resolve]["with"]["from"] == SCANS[(path.name, job_id)]
            assert steps[resolve]["with"]["images"] == "${{ matrix.image }}"
            assert "continue-on-error" not in steps[resolve], "a failed verify must fail the job"
            for i in scans:
                assert resolve < i
                ref = str(steps[i]["with"]["image-ref"])
                assert ref in {"${{ steps.images.outputs.pulled }}", "${{ steps.target.outputs.ref }}"}, ref
    assert found == set(SCANS)
    target = next(
        s for s in _load(WORKFLOWS / "trivy-nightly.yml")["jobs"]["scan"]["steps"] if s.get("id") == "target"
    )
    assert target["env"]["PULLED"] == "${{ steps.images.outputs.pulled }}"
    assert 'echo "ref=${PULLED}"' in target["run"]
    commits = {
        "publish-images.yml": "${{ env.BUILD_SHA }}",
        "publish-release-tags.yml": "${{ needs.candidate.outputs.commit }}",
    }
    for (workflow, job_id), frm in SCANS.items():
        if frm == "commit":
            steps = _load(WORKFLOWS / workflow)["jobs"][job_id]["steps"]
            resolve = next(s for s in steps if s.get("id") == "images")
            assert resolve["with"]["commit"] == commits[workflow]


# --------------------------------------------------------------------------- #
# ci-release-images: releases tagged but never published (req-boot-upgrade-parity-10)
# --------------------------------------------------------------------------- #

_REFS_V064 = f"{'a' * 40}\\trefs/tags/v0.6.4\\n{_PEELED}\\trefs/tags/v0.6.4^{{}}\\n"
# The registry as a listed tag must find it: both images answer "not found".
_DOCKER_ABSENT = '#!/bin/sh\necho "ERROR: $5: not found" >&2\nexit 1\n'
# Every listed reference absent, except those named in $STUB_PRESENT, which exist.
_DOCKER_SOME = (
    '#!/bin/sh\nfor p in $STUB_PRESENT; do [ "$5" = "$p" ] && { echo "{}"; exit 0; }; done\n'
    'echo "ERROR: $5: not found" >&2\nexit 1\n'
)


def _skip_env(tmp_path: Path, frm: str, action_dir: Path) -> dict[str, str]:
    for name in ("out", "summary"):
        (tmp_path / name).write_text("")
    return {
        "FROM": frm,
        "COMMIT_IN": "",
        "IMAGES": "tap-web tap-db",
        "GH_TOKEN": "x",
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_ACTION_PATH": str(action_dir),
    }


def _listing(tmp_path: Path, text: str) -> Path:
    action_dir = tmp_path / "action"
    action_dir.mkdir()
    (action_dir / "never-published").write_text(text)
    return action_dir


_LATEST_GH = (
    "#!/bin/sh\n"
    'case "$*" in *releases/latest*) echo v0.6.6 ;; '
    # v0.7.0 is unlisted but NEWER than the listed latest, and the API order is not version order.
    "*--paginate*) printf 'v0.7.0\\nv0.6.6\\nv0.6.5\\nv0.6.3\\nv0.6.4\\n' ;; esac\n"
)
_LS_REMOTE_GIT = f"#!/bin/sh\ncase \"$1\" in ls-remote) printf '{_REFS_V064}' ;; esac\n"


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_the_committed_list_names_the_unpublishable_releases_with_their_issue() -> None:
    entries = [
        line.split()
        for line in (_ACTION_DIR / "never-published").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert entries == [["v0.6.5", "unified-systems-com/tap#1636"], ["v0.6.6", "unified-systems-com/tap#1636"]]


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_latest_release_steps_over_listed_releases_to_the_newest_older_by_version(tmp_path: Path) -> None:
    action_dir = _listing(tmp_path, "# why\nv0.6.5 x/y#1\nv0.6.6 x/y#1\n")
    stubs = {"gh": _LATEST_GH, "git": _LS_REMOTE_GIT, "docker": _DOCKER_ABSENT}
    done = _run(_body("ci-release-images"), tmp_path, stubs, _skip_env(tmp_path, "latest-release", action_dir))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    for skipped in ("v0.6.6", "v0.6.5"):
        assert f"stepped over {skipped}, listed as never published; using v0.6.4" in done.stdout


@pytest.mark.spec("req-boot-upgrade-parity-10")
@pytest.mark.parametrize(
    ("docker", "says"),
    [
        ("#!/bin/sh\necho '{}'\n", "v0.6.5 is listed as never published, but tap-web:0.6.5 exists"),
        ("#!/bin/sh\necho 'ERROR: 403 Forbidden' >&2\nexit 1\n", "could not confirm tap-web:0.6.5 is unpublished"),
        # An unrelated "not found" line ahead of the real error is not the registry's answer.
        (
            "#!/bin/sh\nprintf 'ERROR: helper: not found\\nERROR: 403 Forbidden\\n' >&2\nexit 1\n",
            "could not confirm tap-web:0.6.5 is unpublished",
        ),
        ("#!/bin/sh\necho 'ERROR: helper: not found' >&2\nexit 1\n", "could not confirm tap-web:0.6.5 is unpublished"),
    ],
)
def test_a_listed_release_is_stepped_over_only_while_the_registry_confirms_it_absent(
    tmp_path: Path, docker: str, says: str
) -> None:
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\nv0.6.6 x/y#1\n")
    stubs = {"gh": _LATEST_GH, "git": _LS_REMOTE_GIT, "docker": docker}
    done = _run(_body("ci-release-images"), tmp_path, stubs, _skip_env(tmp_path, "latest-release", action_dir))
    assert done.returncode == 1 and says in done.stdout
    assert (tmp_path / "out").read_text() == ""


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_an_unlisted_latest_release_is_used_without_listing_releases(tmp_path: Path) -> None:
    gh = '#!/bin/sh\ncase "$*" in *releases/latest*) echo v0.6.4 ;; *) echo CALLED >> "$HOME/gh-calls" ;; esac\n'
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\n")
    stubs = {"gh": gh, "git": _LS_REMOTE_GIT}
    done = _run(_body("ci-release-images"), tmp_path, stubs, _skip_env(tmp_path, "latest-release", action_dir))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    assert not (tmp_path / "gh-calls").exists()


def _tagged_history(tmp_path: Path, tags: list[str]) -> Path:
    """A real repository: one commit per tag in this order, then an untagged HEAD."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for tag in tags:
        _git(repo, "commit", "-q", "--allow-empty", "-m", tag)
        _git(repo, "tag", tag)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "head")
    return repo


def _real_git_but_ls_remote() -> str:
    real = shutil.which("git")
    assert real
    return f"#!/bin/sh\ncase \"$1\" in ls-remote) printf '{_REFS_V064}' ;; *) exec {real} \"$@\" ;; esac\n"


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_previous_release_steps_over_a_listed_tag_by_version_not_ancestry(tmp_path: Path) -> None:
    """v0.6.3 cut after v0.6.4 in history: ancestry alone would choose v0.6.3."""
    repo = _tagged_history(tmp_path, ["v0.6.4", "v0.6.3", "v0.6.5", "v0.6.6"])
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\nv0.6.6 x/y#1\n")
    stubs = {"git": _real_git_but_ls_remote(), "docker": _DOCKER_ABSENT}
    env = _skip_env(tmp_path, "previous-release", action_dir)
    env["GITHUB_OUTPUT"] = str(tmp_path / "out")
    done = _run(_body("ci-release-images"), repo, stubs, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    for skipped in ("v0.6.5", "v0.6.6"):
        assert f"stepped over {skipped}, listed as never published; using v0.6.4" in done.stdout


def test_previous_release_with_no_listed_tag_nearby_is_the_nearest_tag(tmp_path: Path) -> None:
    repo = _tagged_history(tmp_path, ["v0.6.3", "v0.6.4"])
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\n")
    env = _skip_env(tmp_path, "previous-release", action_dir)
    done = _run(_body("ci-release-images"), repo, {"git": _real_git_but_ls_remote()}, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    assert "stepped over" not in done.stdout


@pytest.mark.spec("req-boot-release-tagged-last-6")
@pytest.mark.parametrize(
    ("tags", "gating"),
    [
        # The gate of rc.2: rc.1 is the nearest tag by ancestry, and it is not a release.
        (["v0.6.3", "v0.6.4", "v0.7.0-rc.1"], "0.7.0-rc.2"),
        # The gate of the release itself, after two candidates of it.
        (["v0.6.3", "v0.6.4", "v0.7.0-rc.1", "v0.7.0-rc.2"], "0.7.0"),
        # A candidate cut before a later patch of the line before it changes nothing either.
        (["v0.6.3", "v0.7.0-rc.1", "v0.6.4"], "0.7.0-rc.2"),
    ],
)
def test_previous_release_steps_over_release_candidate_tags(tmp_path: Path, tags: list[str], gating: str) -> None:
    """A candidate's tag (tap#2202) is in the history of the next candidate and of the release, and it
    is never the supported release: the gate of each still starts from the release before them. Until
    tap#2202 the lookup was `git describe --match 'v[0-9]*.[0-9]*.[0-9]*'`, whose glob matches
    `v0.7.0-rc.1`; the whole-string check then refused it and the gate failed."""
    repo = _tagged_history(tmp_path, tags)
    _git(repo, "checkout", "-q", "-b", "release-please--branches--main--components--tap")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"chore(main): release {gating}")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", "-m", f"Merge pull request #1 (chore(main): release {gating})", "-")
    nearest = _git(repo, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*.[0-9]*.[0-9]*", "HEAD^")
    action_dir = _listing(tmp_path, "v0.6.0 x/y#1\n")
    env = _skip_env(tmp_path, "previous-release", action_dir)
    done = _run(_body("ci-release-images"), repo, {"git": _real_git_but_ls_remote()}, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    assert nearest != "v0.6.4" or tags[-1] == "v0.6.4", "the old lookup's answer, kept here to show what changed"


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_previous_release_with_only_candidate_tags_behind_it_names_no_release(tmp_path: Path) -> None:
    repo = _tagged_history(tmp_path, ["v0.7.0-rc.1", "v0.7.0-rc.2"])
    env = _skip_env(tmp_path, "previous-release", _listing(tmp_path, "v0.6.0 x/y#1\n"))
    done = _run(_body("ci-release-images"), repo, {"git": _real_git_but_ls_remote()}, env)
    assert done.returncode == 1 and "no vX.Y.Z tag behind HEAD" in done.stdout
    assert (tmp_path / "out").read_text() == ""


@pytest.mark.spec("req-boot-release-tagged-last-4")
def test_previous_release_from_an_untagged_release_merge_is_the_release_before_it(tmp_path: Path) -> None:
    """Tagged last (tap#1683): the release gate checks out the release-please merge, which has no tag
    while it is gated. The lookup reads HEAD^'s history, so it needs nothing the release creates."""
    repo = _tagged_history(tmp_path, ["v0.6.3", "v0.6.4"])
    _git(repo, "checkout", "-q", "-b", "release-please--branches--main--components--tap")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "chore(main): release 0.6.5")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #1 (chore(main): release 0.6.5)", "-")
    assert _git(repo, "tag", "--points-at", "HEAD") == "", "the candidate must be untagged, as it is while gated"
    action_dir = _listing(tmp_path, "v0.6.0 x/y#1\n")
    env = _skip_env(tmp_path, "previous-release", action_dir)
    done = _run(_body("ci-release-images"), repo, {"git": _real_git_but_ls_remote()}, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"


@pytest.mark.spec("req-boot-upgrade-parity-10")
@pytest.mark.parametrize(
    ("listing", "says"),
    [
        (None, "the never-published list could not be read"),
        ("DIRECTORY", "the never-published list could not be read"),
        ("v0.6 x/y#1\n", "never-published lists 'v0.6', which is not vX.Y.Z"),
        ("v0.6.5\n", "never-published entry 'v0.6.5' must name one issue"),
        ("v0.6.5 because\n", "never-published entry 'v0.6.5' must name one issue"),
        ("v0.6.5 x/y#1 x/y#2\n", "never-published entry 'v0.6.5' must name one issue"),
        ("v0.6.6 x/y#1\nv0.6", "never-published lists 'v0.6', which is not vX.Y.Z"),
    ],
)
def test_a_missing_or_malformed_list_fails_rather_than_skipping_nothing(
    tmp_path: Path, listing: str | None, says: str
) -> None:
    action_dir = tmp_path / "action"
    action_dir.mkdir()
    if listing == "DIRECTORY":
        (action_dir / "never-published").mkdir()
    elif listing is not None:
        (action_dir / "never-published").write_text(listing)
    gh = "#!/bin/sh\necho v0.6.4\n"
    done = _run(_body("ci-release-images"), tmp_path, {"gh": gh}, _skip_env(tmp_path, "latest-release", action_dir))
    assert done.returncode == 1 and says in done.stdout
    assert (tmp_path / "out").read_text() == ""


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_every_older_release_listed_fails_by_name(tmp_path: Path) -> None:
    gh = '#!/bin/sh\ncase "$*" in *releases/latest*) echo v0.6.6 ;; *--paginate*) printf "v0.7.0\\nv0.6.6\\n" ;; esac\n'
    action_dir = _listing(tmp_path, "v0.6.6 x/y#1\n")
    done = _run(_body("ci-release-images"), tmp_path, {"gh": gh}, _skip_env(tmp_path, "latest-release", action_dir))
    assert done.returncode == 1 and "no unlisted release is older than v0.6.6" in done.stdout


# --------------------------------------------------------------------------- #
# ci-release-images: provenance against every attestation on the digest
# --------------------------------------------------------------------------- #

# Each `gh api` call pops the next count from $STUB_COUNTS_FILE (a publish landing between calls);
# verify passes only at exactly --limit $STUB_NEEDS_LIMIT.
_RELEASE_GH = """#!/usr/bin/env bash
echo "gh $*" >> "$STUB_LOG"
case "$1" in
  api) head -n1 "$STUB_COUNTS_FILE"; sed -i 1d "$STUB_COUNTS_FILE" ;;
  attestation) case " $* " in *" --limit $STUB_NEEDS_LIMIT "*) exit 0 ;; *) exit 1 ;; esac ;;
esac
"""


def _release_pull(tmp_path: Path, counts: list[int], needs: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    for name in ("out", "summary"):
        (tmp_path / name).write_text("")
    (tmp_path / "counts").write_text("".join(f"{c}\n" for c in counts))
    env = {
        "TAG": "v0.6.4",
        "COMMIT": _PEELED,
        "IMAGES": "tap-db",
        "GH_TOKEN": "x",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "STUB_LOG": str(tmp_path / "calls"),
        "STUB_INDEX_BYTES": _INDEX,
        "STUB_COUNTS_FILE": str(tmp_path / "counts"),
        "STUB_NEEDS_LIMIT": needs,
    }
    done = _run(_body("ci-release-images", 1), tmp_path, {"docker": _DB_DOCKER, "gh": _RELEASE_GH}, env)
    log = tmp_path / "calls"
    return done, log.read_text().splitlines() if log.exists() else []


@pytest.mark.spec("req-boot-upgrade-parity-7")
def test_a_release_image_is_verified_against_every_attestation_on_its_digest(tmp_path: Path) -> None:
    """tap-db:0.6.4 (2026-12-05): 39 attestations, and gh's default 30 dropped the release's own."""
    done, calls = _release_pull(tmp_path, [39], "39")
    assert done.returncode == 0, done.stdout + done.stderr
    verify = next(c for c in calls if c.startswith("gh attestation verify"))
    assert f"--source-digest {_PEELED} --limit 39 " in verify
    assert any(c.startswith("docker pull --quiet ") for c in calls)


@pytest.mark.spec("req-boot-upgrade-parity-7")
def test_a_publish_between_count_and_verify_is_recounted(tmp_path: Path) -> None:
    done, calls = _release_pull(tmp_path, [38, 39], "39")
    assert done.returncode == 0, done.stdout + done.stderr
    verifies = [c for c in calls if c.startswith("gh attestation verify")]
    assert [" --limit 38 " in v for v in verifies] == [True, False] and " --limit 39 " in verifies[1]


def test_a_miss_at_a_count_that_did_not_move_fails_and_pulls_nothing(tmp_path: Path) -> None:
    done, calls = _release_pull(tmp_path, [39, 39], "40")
    assert done.returncode == 1 and "does not verify as publish-images on main" in done.stdout
    assert not any(c.startswith("docker pull") for c in calls)


def test_a_release_image_with_no_attestations_fails_and_pulls_nothing(tmp_path: Path) -> None:
    done, calls = _release_pull(tmp_path, [0], "0")
    assert done.returncode == 1 and "carries no attestations" in done.stdout
    assert not any(c.startswith(("gh attestation", "docker pull")) for c in calls)


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_a_listed_release_whose_nginx_image_exists_is_not_stepped_over(tmp_path: Path) -> None:
    action_dir = _listing(tmp_path, "v0.6.6 x/y#1\n")
    stubs = {"gh": _LATEST_GH, "git": _LS_REMOTE_GIT, "docker": _DOCKER_SOME}
    env = {**_skip_env(tmp_path, "latest-release", action_dir), "IMAGES": "tap-nginx"}
    env["STUB_PRESENT"] = "ghcr.io/unified-systems-com/tap-nginx:0.6.6"
    done = _run(_body("ci-release-images"), tmp_path, stubs, env)
    assert done.returncode == 1 and "v0.6.6 is listed as never published, but tap-nginx:0.6.6 exists" in done.stdout


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_a_listed_tag_outside_the_lookups_history_is_neither_probed_nor_named(tmp_path: Path) -> None:
    """v0.6.5 is listed but not in HEAD^'s history, and the registry says it exists."""
    repo = _tagged_history(tmp_path, ["v0.6.4", "v0.6.6"])
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\nv0.6.6 x/y#1\n")
    stubs = {"git": _real_git_but_ls_remote(), "docker": _DOCKER_SOME}
    env = {**_skip_env(tmp_path, "previous-release", action_dir)}
    env["STUB_PRESENT"] = "ghcr.io/unified-systems-com/tap-web:0.6.5"
    done = _run(_body("ci-release-images"), repo, stubs, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out").read_text() == f"tag=v0.6.4\ncommit={_PEELED}\n"
    assert "stepped over v0.6.6" in done.stdout and "v0.6.5" not in done.stdout


def test_a_miss_at_a_count_that_fell_stops_rather_than_retrying(tmp_path: Path) -> None:
    done, calls = _release_pull(tmp_path, [40, 39, 40], "41")
    assert done.returncode == 1 and "does not verify as publish-images on main" in done.stdout
    assert len([c for c in calls if c.startswith("gh attestation verify")]) == 2


@pytest.mark.spec("req-boot-upgrade-parity-10")
def test_the_listed_latest_is_probed_even_when_the_release_list_omits_it(tmp_path: Path) -> None:
    """The two API reads disagree: /releases/latest says v0.6.6, the list no longer has it."""
    gh = (
        "#!/bin/sh\n"
        'case "$*" in *releases/latest*) echo v0.6.6 ;; '
        "*--paginate*) printf 'v0.6.5\\nv0.6.4\\n' ;; esac\n"
    )
    action_dir = _listing(tmp_path, "v0.6.5 x/y#1\nv0.6.6 x/y#1\n")
    stubs = {"gh": gh, "git": _LS_REMOTE_GIT, "docker": _DOCKER_SOME}
    env = {**_skip_env(tmp_path, "latest-release", action_dir)}
    env["STUB_PRESENT"] = "ghcr.io/unified-systems-com/tap-web:0.6.6"
    done = _run(_body("ci-release-images"), tmp_path, stubs, env)
    assert done.returncode == 1 and "v0.6.6 is listed as never published, but tap-web:0.6.6 exists" in done.stdout
