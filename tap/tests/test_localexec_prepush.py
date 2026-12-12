"""The pre-push bookkeeping gate (req-dev-localexec-prepush, tap#345).

Asserts the properties that make the hook trustworthy rather than its text: that it exists and is
executable, that it consults the consent gate, that it checks the four bookkeeping surfaces CI
rejects pushes over, and — the two that are easy to regress — that it does NOT run a test lane and
that a missing stack degrades visibly instead of silently.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK = REPO_ROOT / ".githooks" / "pre-push"


def _text() -> str:
    return HOOK.read_text(encoding="utf-8")


def _code() -> str:
    """The hook with comment lines removed.

    The prose in this hook deliberately QUOTES the wrong forms it used to have, so a substring
    search over the whole file cannot tell "does this run" from "does this explain why it must
    not". Asserting against code rather than commentary is the difference between testing the
    behaviour and testing the documentation.
    """
    return "\n".join(line for line in _text().splitlines() if not line.lstrip().startswith("#"))


def test_the_hook_exists_and_is_executable() -> None:
    """
    TAP-IMPLEMENTS: req-dev-localexec-prepush@48a75a137f14/8fea7fc4deda (enforcement) — the
        client-side push gate's existence and executability are asserted here; the hook itself is
        shell, so the requirement's enforcement claim lives with the test that holds it to shape.
    """
    assert HOOK.is_file(), "the pre-push gate is the client-side half of the bookkeeping guards"
    assert HOOK.stat().st_mode & 0o111, "a hook git cannot execute is a hook that silently does nothing"


def test_it_parses_under_a_posix_shell() -> None:
    """It runs on a bare host before any container exists, so `sh` has to accept it."""
    assert subprocess.run(["sh", "-n", str(HOOK)], capture_output=True).returncode == 0


def test_it_consults_the_consent_gate() -> None:
    body = _text()
    assert "_consent_check.sh" in body
    assert "tap_consent_gate" in body


def test_a_consent_mismatch_stops_it_running_repo_code() -> None:
    """The opposite call from `pre-commit`, on purpose. That hook's action is a stdlib-only SCAN of
    staged content, and declining to scan is what a hostile change would want. This hook's action is
    to EXECUTE four repository scripts and a container command, so running it under stale consent
    does not protect the developer — it enlarges the surface req-dev-localexec-reconsent freezes."""
    code = _code()
    assert "tap_consent_gate || true" not in code, "must not carry on past a stale consent hash"
    assert "if ! tap_consent_gate; then" in code
    assert "this gate is OFF" in _text()
    gate = code.split("if ! tap_consent_gate; then", 1)[1].split("fi", 1)[0]
    assert "exit 0" in gate, "turns itself off rather than blocking: no unconsented code, no blocked work"


def test_it_only_attests_to_the_revision_being_pushed() -> None:
    """Every check reads the working tree, which is evidence about the push only when the pushed
    commit IS the working tree. A green verdict about a different revision is worse than none."""
    body = _text()
    assert "HEAD_SHA=" in body
    assert '[ "$_local_sha" = "$HEAD_SHA" ]' in body
    assert "not the checked-out HEAD" in body
    assert "git diff --quiet HEAD" in body
    assert "differs from HEAD" in body


def test_a_missing_checker_is_reported_not_skipped() -> None:
    """In an armed clone those files are present by construction, so an absence is a finding rather
    than a condition to route around — otherwise removing an executable bit buys a green push."""
    body = _text()
    assert "note_unchecked" in body
    assert "did NOT run, so this gate covers less than it looks" in body
    for absent in (
        "no usable host Python",
        "missing or not executable",
        "host_syntax_floor.py missing",
        "scripts/dc missing",
    ):
        assert absent in body, absent


@pytest.mark.parametrize(
    ("needle", "why"),
    [
        ("implements-tag", "a stale implements claim reddened PR# 343 - tap"),
        ("check-dco", "the DCO trailer is checked on both roads to main"),
        ("check-issue-link", "an unlinked range reddens the dco job"),
        ("mypy-static-typing", "the mypy ratchet reddened PR# 818 - tap after a local run went stale"),
        ("test_committed_fragments_are_in_sync", "an unsynced fragment reddened PR# 343 - tap"),
        ("test_spec_map_in_sync", "an unsynced Validation Map row reddened PR# 343 - tap"),
        ("host_syntax_floor", "host code that will not parse on a host interpreter fails before it reports"),
    ],
)
def test_it_checks_each_surface_that_has_reddened_a_push(needle: str, why: str) -> None:
    assert needle in _text(), why


def test_it_does_not_run_a_test_lane() -> None:
    """The lanes stay the promote's job and CI's. A hook long enough to make people reach for
    --no-verify protects nothing, and that cost is observed rather than hypothetical."""
    body = _code()
    assert "scripts/test" not in body
    # Targeted node ids are fine; a bare suite path is not.
    assert "pytest tap/tests/test_guards.py -q" not in body
    assert 'pytest "$_MYPY" "$_FRAGMENTS" "$_SPEC_MAP"' in body, "the three node ids, in one process"


def test_a_missing_stack_degrades_visibly() -> None:
    """A silent skip reads as a pass, which is the failure this whole surface exists to remove."""
    body = _text()
    assert "no running stack" in body
    assert "note_unchecked" in body


def test_it_names_the_fix_for_every_finding() -> None:
    """A gate that reports a failure without its remedy just moves the search."""
    body = _text()
    for command in (
        "scripts/implements-tag --check",
        "guards --sync-accounting",
        "guards --sync-map",
        "mypy .",
    ):
        assert command in body, f"the finding for {command} must name the command that fixes it"


def test_the_bypass_is_gits_own() -> None:
    """Deliberate and visible in a transcript, rather than an env var nobody can see afterwards."""
    assert "--no-verify" in _text()


def test_a_delete_only_push_is_not_gated() -> None:
    """Deleting a ref adds no commits, so there is nothing to check and refusing would be noise."""
    assert "0000000000000000000000000000000000000000" in _text()


def _container_block() -> str:
    """The hook's container-check block, exactly as it ships, from the `scripts/dc` probe to its `fi`."""
    code = _text()
    start = code.index('if [ ! -x "$ROOT/scripts/dc" ]; then')
    end = code.index('if [ -n "$UNCHECKED" ]; then', start)
    return code[start:end]


def _run_container_block(
    tmp_path: Path,
    pytest_output: str,
    rc: int,
    touched: str = "",
    audit_output: str = "",
    audit_rc: int = 0,
    refuse: str = "",
    stack: bool = True,
) -> list[str]:
    """Run the real block against a stub `scripts/dc` that reports a running stack and replays a pytest result.

    The audit call (its command names spec_read_audit) gets its own reply, and every call is logged.
    """
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    out = tmp_path / "pytest-output.txt"
    out.write_text(pytest_output, encoding="utf-8")
    audit = tmp_path / "audit-output.txt"
    audit.write_text(audit_output, encoding="utf-8")
    calls = tmp_path / "dc-calls.txt"
    dc = scripts / "dc"
    dc.write_text(
        f'#!/bin/sh\nif [ "$1" = ps ]; then {"echo tap_x-web-1 running" if stack else ":"}; exit 0; fi\n'
        f'echo "$*" >> {shlex.quote(str(calls))}\n'
        f'case "$*" in *spec_read_audit*) cat {shlex.quote(str(audit))}; exit {audit_rc} ;; esac\n'
        f"cat {shlex.quote(str(out))}; exit {rc}\n",
        encoding="utf-8",
    )
    dc.chmod(0o755)
    script = (
        f'ROOT={shlex.quote(str(tmp_path))}\nFAILED=""\nUNCHECKED=""\n_SPEC_TOUCHED={shlex.quote(touched)}\n'
        f"_SPEC_REFUSE={shlex.quote(refuse)}\n"
        'note_fail() { echo "FAIL: $1"; }\nnote_unchecked() { echo "UNCHECKED: $1"; }\n' + _container_block()
    )
    # The script is this repository's own hook block plus fixed test scaffolding; nothing comes from outside.
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)  # nosec B603 B607  # nosemgrep
    return [line for line in done.stdout.splitlines() if line.startswith(("FAIL:", "UNCHECKED:"))]


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_one_process_still_names_each_failed_check(tmp_path: Path) -> None:
    """Running the three checks as one pytest process must not blur which one failed."""
    output = (
        "FAILED tap/tests/test_requirement_dispositions.py::test_committed_fragments_are_in_sync - assert ...\n"
        "1 failed, 2 passed\n"
    )
    findings = _run_container_block(tmp_path, output, rc=1)
    assert len(findings) == 1 and "traceability fragments out of sync" in findings[0], findings


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_every_failed_check_is_named(tmp_path: Path) -> None:
    output = (
        "FAILED tap/tests/test_guards.py::test_guard_holds[mypy-static-typing] - tap.ratchet.RatchetError\n"
        "FAILED tap/tests/test_guards.py::test_spec_map_in_sync - AssertionError\n"
        "2 failed, 1 passed\n"
    )
    findings = _run_container_block(tmp_path, output, rc=1)
    assert len(findings) == 2, findings
    assert "mypy ratchet" in findings[0] and "Validation Map out of sync" in findings[1]


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_a_red_that_names_no_check_is_still_a_refusal(tmp_path: Path) -> None:
    """A collection error or a refused exec reports no FAILED line; it must refuse, never pass."""
    findings = _run_container_block(tmp_path, "ERROR collecting tap/tests/test_guards.py\n1 error\n", rc=2)
    assert len(findings) == 1 and "errored before reporting a result" in findings[0], findings


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_a_green_run_reports_nothing(tmp_path: Path) -> None:
    assert _run_container_block(tmp_path, "3 passed\n", rc=0) == []


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_an_errored_check_beside_a_failed_one_is_not_hidden(tmp_path: Path) -> None:
    """One check failing must not hide another that errored in setup."""
    output = (
        "FAILED tap/tests/test_requirement_dispositions.py::test_committed_fragments_are_in_sync - assert ...\n"
        "ERROR tap/tests/test_guards.py::test_spec_map_in_sync - RuntimeError: setup\n"
        "1 failed, 1 passed, 1 error\n"
    )
    findings = _run_container_block(tmp_path, output, rc=1)
    assert any("traceability fragments out of sync" in f for f in findings), findings
    assert any("Validation Map out of sync" in f for f in findings), findings


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_the_container_checks_never_sync_the_stack() -> None:
    """A plain `uv run` would prune the stack's boot-installed plugins on every push (tap#1753)."""
    hook = (Path(__file__).resolve().parents[2] / ".githooks" / "pre-push").read_text(encoding="utf-8")
    code = "\n".join(line for line in hook.splitlines() if not line.lstrip().startswith("#"))
    runs = re.findall(r"\buv run(?: --no-sync)?", code)
    assert len(runs) >= 3, "the hook runs no container command"
    assert all(r == "uv run --no-sync" for r in runs), runs  # every uv run, inside `sh -c` too (review of PR# 1852)


@pytest.mark.spec("req-dev-localexec-prepush-8")
def test_the_container_run_asks_pytest_to_report_errors() -> None:
    """`-rf` lists failures only; without `E` pytest never prints the ERROR line the hook maps.

    Found in review of PR# 1801 - tap: the mixed-result test fed hand-written output, so it
    could not see that real pytest, given `-rf`, omits the errored node.
    """
    hook = (Path(__file__).resolve().parents[2] / ".githooks" / "pre-push").read_text(encoding="utf-8")
    run = next(line for line in hook.splitlines() if "uv run --no-sync pytest" in line and "_OUT=" in line)
    assert " -rfE " in run, run


_GREEN_GUARDS = "3 passed\n"


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_an_unlisted_spec_reader_is_refused_with_its_line(tmp_path: Path) -> None:
    """The audit's missing file reaches the developer as the line to add (tap#1805)."""
    audit = (
        "These test files read the specs but are not in tap/spec_reader_tests.txt, so a specs-tier PR\n"
        "would skip them:\n  tap/tests/test_new_reader.py\nAdd them (or regenerate: ...).\n"
    )
    findings = _run_container_block(
        tmp_path, _GREEN_GUARDS, rc=0, touched=" tap/tests/test_new_reader.py", audit_output=audit, audit_rc=1
    )
    assert len(findings) == 1, findings
    assert "spec_reader_tests.txt" in findings[0] and "tap/tests/test_new_reader.py" in findings[0]
    assert "--write" not in findings[0], "regenerating from a partial recording would truncate the list"


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_a_listed_or_absent_reader_passes_and_nothing_touched_runs_nothing(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    ok = _run_container_block(
        tmp_path / "a",
        _GREEN_GUARDS,
        rc=0,
        touched=" tap/tests/test_x.py",
        audit_output="spec readers: 0 observed, all listed\n",
    )
    assert ok == [], ok
    none = _run_container_block(tmp_path / "b", _GREEN_GUARDS, rc=0, touched="")
    assert none == []
    assert "spec_read_audit" not in (tmp_path / "b" / "dc-calls.txt").read_text(encoding="utf-8")


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_an_audit_that_never_recorded_is_still_a_refusal(tmp_path: Path) -> None:
    """A touched file that fails to collect leaves no recording; --check says so, and that refuses."""
    findings = _run_container_block(
        tmp_path,
        _GREEN_GUARDS,
        rc=0,
        touched=" tap/tests/test_broken.py",
        audit_output="no spec-readers-*.json under /tmp/tap-prepush-spec-readers: the audit did not run\n",
        audit_rc=1,
    )
    assert len(findings) == 1 and "spec_read_audit refused" in findings[0], findings


def _host_spec_block() -> str:
    code = _text()
    start = code.index('_SPEC_TOUCHED=""')
    end = code.index("# Container checks", start)
    return code[start:end]


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_only_touched_unlisted_core_test_files_are_audited(tmp_path: Path) -> None:
    """Selection runs on real git: added and modified core test files, minus the listed ones."""
    git = shutil.which("git")
    assert git
    repo = tmp_path / "repo"

    def run(*args: str) -> None:
        subprocess.run(  # nosec B603  # nosemgrep - fixed argv on a temp repo
            [git, "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
            check=True,
            capture_output=True,
        )

    repo.mkdir()
    run("init", "-q", "-b", "main")
    (repo / "tap" / "tests").mkdir(parents=True)
    (repo / "tap_grid" / "tests").mkdir(parents=True)
    (repo / "tap" / "spec_reader_tests.txt").write_text("# header\ntap/tests/test_listed.py\n", encoding="utf-8")
    (repo / "tap" / "tests" / "test_listed.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tap" / "tests" / "test_changed.py").write_text("x = 1\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    run("update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "tap" / "tests" / "test_listed.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "tap" / "tests" / "test_changed.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "tap_grid" / "tests" / "test_new.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tap" / "tests" / "conftest.py").write_text("x = 1\n", encoding="utf-8")
    run("mv", "tap/tests/test_listed.py", "tap/tests/test_renamed.py")  # a rename must not escape
    (repo / "tap" / "module.py").write_text("x = 1\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "change")
    script = (
        f"cd {shlex.quote(str(repo))}\nROOT={shlex.quote(str(repo))}\n"
        'note_unchecked() { echo "UNCHECKED: $1"; }\n' + _host_spec_block() + 'echo "TOUCHED:$_SPEC_TOUCHED"\n'
    )
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)  # nosec B603 B607  # nosemgrep
    touched = done.stdout.split("TOUCHED:", 1)[1].split()
    assert sorted(touched) == [
        "tap/tests/test_changed.py",
        "tap/tests/test_renamed.py",
        "tap_grid/tests/test_new.py",
    ], done.stdout


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_each_audit_records_into_its_own_directory() -> None:
    """Review of PR# 1852 - tap: two pushes at once must not delete or reuse each other's evidence."""
    block = _container_block()
    assert 'd="$(mktemp -d)"' in block and "/tmp/tap-prepush-spec-readers" not in block


def _touched_repo(tmp_path: Path, names: list[str]) -> Path:
    """A real repo whose branch adds ``names`` (core test files) on top of origin/main."""
    git = shutil.which("git")
    assert git
    repo = tmp_path / "repo"

    def run(*args: str) -> None:
        subprocess.run(  # nosec B603  # nosemgrep - fixed argv on a temp repo
            [git, "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
            check=True,
            capture_output=True,
        )

    (repo / "tap" / "tests").mkdir(parents=True)
    run("init", "-q", "-b", "main")
    (repo / "tap" / "spec_reader_tests.txt").write_text("# header\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    run("update-ref", "refs/remotes/origin/main", "HEAD")
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x = 1\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "change")
    return repo


def _select(repo: Path, prelude: str = "") -> str:
    script = (
        f"cd {shlex.quote(str(repo))}\nROOT={shlex.quote(str(repo))}\n"
        'note_unchecked() { echo "UNCHECKED: $1"; }\nnote_fail() { echo "FAIL: $1"; }\n'
        + prelude
        + _host_spec_block()
        + 'echo "REFUSE:$_SPEC_REFUSE"\necho "TOUCHED:$_SPEC_TOUCHED"\n'
    )
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout  # nosec B603 B607  # nosemgrep


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_a_non_ascii_test_name_is_audited_and_a_spaced_one_refused(tmp_path: Path) -> None:
    """Review of PR# 1852 - tap: no touched test file may fall out of the audit silently, whether git
    would have quoted its name past the pattern or the shell would split it into two arguments."""
    out = _select(_touched_repo(tmp_path / "a", ["tap/tests/test_caf\u00e9.py"]))
    assert out.split("TOUCHED:", 1)[1].split() == ["tap/tests/test_caf\u00e9.py"], out
    out = _select(_touched_repo(tmp_path / "b", ["tap/tests/test_spec reader.py"]))
    assert "REFUSE:spec_read_audit: a touched test file's name contains whitespace" in out, out
    out = _select(_touched_repo(tmp_path / "c", ["tap/tests/test_spec\treader.py"]))
    assert "REFUSE:spec_read_audit: a touched file under tests/ has a name git must quote" in out, out
    out = _select(_touched_repo(tmp_path / "d", ["tap/tests/sub/deeper/thing_test.py", "tap/tests/test_.py"]))
    assert sorted(out.split("TOUCHED:", 1)[1].split()) == [
        "tap/tests/sub/deeper/thing_test.py",
        "tap/tests/test_.py",
    ], out


@pytest.mark.spec("req-dev-localexec-prepush-3")
def test_a_name_the_audit_cannot_pass_refuses_only_where_the_audit_runs(tmp_path: Path) -> None:
    """Review of PR# 1852/1883 - tap, run as it ships: with a stack the refusal is raised; with none
    the audit is reported as not run and nothing refuses, so the push proceeds (-3)."""
    refuse = "spec_read_audit: a touched test file's name contains whitespace"
    (tmp_path / "up").mkdir()
    (tmp_path / "down").mkdir()
    running = _run_container_block(tmp_path / "up", "3 passed\n", rc=0, refuse=refuse)
    stopped = _run_container_block(tmp_path / "down", "3 passed\n", rc=0, refuse=refuse, stack=False)
    assert f"FAIL: {refuse}" in running, running
    assert not [line for line in stopped if line.startswith("FAIL:")], stopped
    assert any(line.startswith("UNCHECKED: no running stack") for line in stopped), stopped


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_a_failed_listing_is_said_not_read_as_no_files(tmp_path: Path) -> None:
    repo = _touched_repo(tmp_path, ["tap/tests/test_new.py"])
    out = _select(repo, 'git() { case "$1" in -c) return 128 ;; esac; command git "$@"; }\n')
    assert "UNCHECKED: git diff failed" in out, out
    assert out.split("TOUCHED:", 1)[1].split() == [], out


@pytest.mark.spec("req-dev-localexec-prepush-9")
def test_a_touched_file_pytest_cannot_run_is_a_refusal() -> None:
    """Review of PR# 1852 - tap, checked against the real audit in the stack: a file with a collection
    error records nothing, and --check alone then reports "all listed". Only exit 0 or 1 counts."""
    block = _container_block()
    assert 'prc=$?; if [ "$prc" -gt 1 ]' in block and "exit 3" in block
    assert "unset PYTEST_ADDOPTS;" in block  # an inherited -k could deselect a touched file
