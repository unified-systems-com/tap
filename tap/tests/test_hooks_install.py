"""scripts/hooks-install: the install prompt defaults to yes; everything else about consent holds.

Owner ruling 2026-12-05 (specs/spec-dev-local-execution.md, "Why the default flipped"): the install
question reads `[Y/n]` and a blank answer at a terminal installs. The hooks are still described before
the question, `n` still declines, a run with no TTY still installs nothing, and the re-approval
prompt after the hooks change stays `[y/N]`. Each runs the committed script in a throwaway clone.
"""

from __future__ import annotations

import os
import pty
import shutil
import subprocess  # nosec B404 - runs the repository's own installer against a throwaway clone
from pathlib import Path

import pytest

from tap.guards.base import REPO_ROOT

pytestmark = pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None, reason="needs git, bash")


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    root = tmp_path / "clone"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "scripts" / "hooks-install", root / "scripts" / "hooks-install")
    (root / ".githooks").mkdir()
    (root / ".githooks" / "pre-commit").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)  # nosec B603 B607 - fixed argv
    return root


def _git_config(root: Path, key: str) -> str:
    out = subprocess.run(  # nosec B603 B607 - fixed argv
        ["git", "-C", str(root), "config", "--get", key], capture_output=True, text=True, check=False
    )
    return out.stdout.strip()


def _install(root: Path, answer: str | None) -> str:
    """Run the installer with `answer` typed at a terminal, or with no TTY when `answer` is None."""
    env = {**os.environ, "HOME": str(root.parent), "GIT_CONFIG_NOSYSTEM": "1"}
    argv = ["bash", str(root / "scripts" / "hooks-install")]
    if answer is None:
        done = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the installer under test, a fixed path in a temp repo
            argv, cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
        )
        return done.stdout + done.stderr
    primary, secondary = pty.openpty()
    try:
        os.write(primary, answer.encode() + b"\n")
        done = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the installer under test, a fixed path in a temp repo
            argv, cwd=root, env=env, stdin=secondary, capture_output=True, text=True, check=False
        )
    finally:
        os.close(primary)
        os.close(secondary)
    return done.stdout + done.stderr


@pytest.mark.spec("req-dev-localexec-consent-1", "req-dev-localexec-consent-2")
def test_a_blank_answer_installs_after_the_disclosure(clone: Path) -> None:
    out = _install(clone, "")
    assert "Install these hooks for this clone? [Y/n]" in out
    assert out.index("What .githooks/ would run on your machine") < out.index("[Y/n]"), "asked before disclosing"
    assert _git_config(clone, "core.hooksPath") == ".githooks"
    assert _git_config(clone, "tap.hooksConsentHash")


@pytest.mark.spec("req-dev-localexec-consent-1")
@pytest.mark.parametrize("answer", ["y", "Yes"])
def test_yes_installs(clone: Path, answer: str) -> None:
    _install(clone, answer)
    assert _git_config(clone, "core.hooksPath") == ".githooks"


@pytest.mark.spec("req-dev-localexec-consent-1")
@pytest.mark.parametrize("answer", ["n", "no", "N", "later"])
def test_any_other_answer_declines(clone: Path, answer: str) -> None:
    out = _install(clone, answer)
    assert "Declined. Nothing was changed." in out
    assert _git_config(clone, "core.hooksPath") == ""


@pytest.mark.spec("req-dev-localexec-consent-1")
def test_without_a_terminal_nothing_is_installed(clone: Path) -> None:
    out = _install(clone, None)
    assert "not installing hooks" in out
    assert _git_config(clone, "core.hooksPath") == ""


def test_re_approval_after_a_change_still_defaults_to_no(clone: Path) -> None:
    _install(clone, "")
    approved = _git_config(clone, "tap.hooksConsentHash")
    (clone / ".githooks" / "pre-commit").write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
    out = _install(clone, "")
    assert "Re-approve the hooks as they now stand? [y/N]" in out
    assert "Not re-approved." in out
    assert _git_config(clone, "tap.hooksConsentHash") == approved, "Enter re-approved changed code"
