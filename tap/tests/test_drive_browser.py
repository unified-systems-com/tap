"""The drive-browser boundary: the wrapper's writes and installs, and drive.py's origin policy.

`tap_web/skills/drive-browser/SKILL.md` pre-approves four subcommands of `scripts/drive-browser`
(owner ruling 2026-12-04, Q58c), so the script is the boundary. These checks run hermetically: a
throwaway git checkout holding a copy of the script, no stack, no network, no browser. Every refusal
under test happens before the script reaches the container or the network.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own wrapper against a throwaway checkout
from pathlib import Path
from types import ModuleType

import pytest

from tap.guards.base import REPO_ROOT

WRAPPER = REPO_ROOT / "scripts" / "drive-browser"
DRIVE = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "drive.py"
REQUIREMENTS = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "requirements.txt"


def _drive_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("drive_browser_drive", DRIVE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout with the wrapper, a .env.local and no venv."""
    root = tmp_path / "wt"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "scripts" / "drive-browser")
    (root / ".env.local").write_text("WEB_PORT=8999\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)  # nosec B603 B607 - fixed argv
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "TAP_PLAYWRIGHT_VENV": str(root / "no-venv"), "HOME": str(root)}
    return subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(root / "scripts" / "drive-browser"), *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("name", ["../escape.html", "/etc/escape", "a/b.html", ".hidden", "x..y"])
def test_fetch_writes_only_a_plain_name_inside_its_directory(checkout: Path, name: str) -> None:
    result = _run(checkout, "fetch", "/page", name)
    assert result.returncode != 0
    assert "plain file name" in result.stderr
    assert not (checkout.parent / "escape.html").exists()


def test_fetch_refuses_an_existing_file_and_a_symlinked_directory(checkout: Path, tmp_path: Path) -> None:
    out = checkout / ".drive-browser"
    out.mkdir()
    (out / "kept.html").write_text("mine", encoding="utf-8")
    result = _run(checkout, "fetch", "/page", "kept.html")
    assert result.returncode != 0 and "exists" in result.stderr
    assert (out / "kept.html").read_text(encoding="utf-8") == "mine"

    (out / "kept.html").unlink()
    out.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out.symlink_to(elsewhere)
    result = _run(checkout, "fetch", "/page", "new.html")
    assert result.returncode != 0 and "symlink" in result.stderr
    assert list(elsewhere.iterdir()) == []


def test_drive_refuses_without_the_venv_and_never_installs(checkout: Path) -> None:
    result = _run(checkout, "drive", "/page")
    assert result.returncode != 0
    assert "scripts/drive-browser install" in result.stderr
    assert not (checkout / "no-venv").exists(), "drive must never create or install the venv"


def test_drive_refuses_a_url_and_a_screenshot_path(checkout: Path) -> None:
    assert "not a page path" in _run(checkout, "drive", "http://example.invalid/").stderr
    (checkout / "no-venv" / "bin").mkdir(parents=True)
    (checkout / "no-venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (checkout / "no-venv" / "bin" / "python").chmod(0o755)
    result = _run(checkout, "drive", "/page", "--public", "--shot", "../../shot.png")
    assert result.returncode != 0 and "plain file name" in result.stderr


def test_install_is_pinned_and_hash_checked() -> None:
    text = WRAPPER.read_text(encoding="utf-8")
    assert "--require-hashes" in text and "requirements.txt" in text
    assert "--upgrade" not in text
    pins = [ln for ln in REQUIREMENTS.read_text(encoding="utf-8").splitlines() if ln and ln[0].isalpha()]
    assert pins and all("==" in ln for ln in pins), pins
    assert REQUIREMENTS.read_text(encoding="utf-8").count("--hash=sha256:") >= len(pins)


def test_only_the_four_routine_subcommands_are_pre_approved() -> None:
    skill = (REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "SKILL.md").read_text(encoding="utf-8")
    grant = next(ln for ln in skill.splitlines() if ln.startswith("allowed-tools:"))
    assert "Bash(scripts/drive-browser *)" not in grant
    assert "install" not in grant
    for sub in ("probe)", "drive *)", "fetch *)", "graph-nodes *)"):
        assert f"Bash(scripts/drive-browser {sub}" in grant


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("http://localhost:8999/page", True),
        ("http://localhost:8999/static/app.js?v=1", True),
        ("ws://localhost:8999/ws", True),
        ("data:image/png;base64,AAAA", True),
        ("http://localhost:9000/other-stack", False),
        ("https://localhost:8999/page", False),
        ("http://127.0.0.1:8999/page", False),
        ("https://cdn.example.com/lib.js", False),
        ("http://example.invalid@localhost.example.com:8999/", False),
        ("wss://example.invalid/socket", False),
    ],
)
def test_the_browser_stays_on_the_one_local_origin(url: str, allowed: bool) -> None:
    drive = _drive_module()
    origin = drive.origin_of("http://localhost:8999/start")
    assert drive.allowed_request(url, origin) is allowed


def test_drive_refuses_a_start_url_off_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    drive = _drive_module()
    monkeypatch.setattr("sys.argv", ["drive.py", "--url", "https://example.invalid/"])
    with pytest.raises(SystemExit, match="local dev stack only"):
        drive.main()
