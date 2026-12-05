"""The drive-browser boundary: the wrapper's writes and installs, and drive.py's origin policy.

`tap_web/skills/drive-browser/SKILL.md` pre-approves four subcommands of `scripts/drive-browser`
(owner ruling 2026-12-04, Q58c), so the script is the boundary. These checks run hermetically: a
throwaway git checkout holding a copy of the script, no stack, no network, no browser. Every refusal
under test happens before the script reaches the container or the network.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess  # nosec B404 - runs the repository's own wrapper against a throwaway checkout
from pathlib import Path
from types import ModuleType

import pytest

from tap.guards.base import REPO_ROOT

WRAPPER = REPO_ROOT / "scripts" / "drive-browser"
DRIVE = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "drive.py"
REQUIREMENTS = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "requirements.txt"
WRITE_NEW = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "write_new.py"


def _drive_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("drive_browser_drive", DRIVE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout with the wrapper, its writer, a .env.local and no venv."""
    root = tmp_path / "wt"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "scripts" / "drive-browser")
    (root / "scripts" / "py").write_text('#!/bin/sh\nexec python3 "$@"\n', encoding="utf-8")
    (root / "scripts" / "py").chmod(0o755)
    (root / "tap_web" / "skills" / "drive-browser").mkdir(parents=True)
    shutil.copy2(WRITE_NEW, root / "tap_web" / "skills" / "drive-browser" / "write_new.py")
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
    with pytest.raises(SystemExit, match="local dev stack at http://localhost:<port> only"):
        drive.main()


ORIGIN = ("http", "localhost", 8999)


def test_the_network_layer_reaches_only_the_exact_host_and_port() -> None:
    """Layer 1, checked at the launch-args level: a live Chromium run is not possible on every host
    (this one lacks libnspr4), so the test pins what Chromium is told. Every connection goes through a
    closed port except `localhost:8999`, and `<-loopback>` removes Chromium's implicit bypass of every
    loopback address, so `localhost:<other port>` (where the unported cookie would otherwise go) fails."""
    options = _drive_module().launch_options(ORIGIN)
    assert options["proxy"] == {"server": "http://127.0.0.1:9", "bypass": "<-loopback>,localhost:8999"}


@pytest.mark.parametrize(
    ("status", "location", "allowed"),
    [
        (302, "http://localhost:9000/other-service", False),
        (301, "https://localhost:8999/page", False),
        (307, "http://example.invalid/", False),
        (302, "//localhost:9000/x", False),
        (302, None, False),
        (302, "/next", True),
        (303, "http://localhost:8999/next", True),
        (200, "http://localhost:9000/ignored", True),
    ],
)
def test_a_redirect_off_the_origin_is_never_followed(status: int, location: str | None, allowed: bool) -> None:
    drive = _drive_module()
    assert drive.redirect_allowed(status, location, "http://localhost:8999/start", ORIGIN) is allowed


def test_the_session_cookie_is_bound_to_the_exact_origin_url() -> None:
    cookie = _drive_module().session_cookie("sessionid_x", "v", ORIGIN)
    assert cookie["url"] == "http://localhost:8999" and "domain" not in cookie and cookie["httpOnly"] is True


@pytest.mark.parametrize("url", ["http://127.0.0.1:8999/", "http://localhost/", "file:///etc/passwd"])
def test_the_start_url_is_localhost_with_a_port(url: str) -> None:
    with pytest.raises(SystemExit):
        _drive_module().check_start(url)


def test_curl_ignores_the_developers_config_proxies_and_redirects(checkout: Path, tmp_path: Path) -> None:
    fake = tmp_path / "bin"
    fake.mkdir()
    record = tmp_path / "argv"
    (fake / "curl").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {record}\n', encoding="utf-8")
    (fake / "curl").chmod(0o755)
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "HOME": str(checkout)}
    subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(checkout / "scripts" / "drive-browser"), "probe"], cwd=checkout, env=env, check=False
    )
    argv = record.read_text(encoding="utf-8").splitlines()
    assert argv[0] == "-q", "-q must come first, or curl has already read ~/.curlrc"
    assert argv[argv.index("--noproxy") + 1] == "*"
    assert argv[argv.index("--proto") + 1] == "=http,https"
    assert argv[argv.index("--max-redirs") + 1] == "0"
    assert "-L" not in argv and "--location" not in argv


def test_every_curl_goes_through_the_one_hardened_call() -> None:
    lines = [ln.strip() for ln in WRAPPER.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith("#")]
    raw = [ln for ln in lines if re.search(r"(^|[\s($])curl\s", ln)]
    assert raw == ["curl -q --noproxy '*' --proto =http,https --max-redirs 0 -sf \"$@\""], raw


# A planted session key: alphanumeric, the shape the mint prints, and found nowhere it must not be.
_LEAK_CANARY = "canary7f3a9e1b0c2dmustnotescape"


def _fake_stack(checkout: Path, tmp_path: Path, during_mint: str = "") -> tuple[dict[str, str], Path]:
    """A fake `scripts/dc` that prints a minted session (running `during_mint` first, which lands
    between the wrapper's name checks and the write), and a fake curl and venv python that record
    their argv and stdin. Returns the environment and the record directory."""
    (checkout / "scripts" / "dc").write_text(
        f"#!/bin/sh\ncat >/dev/null\n{during_mint}\necho SESSIONKEY={_LEAK_CANARY}\necho SESSIONCOOKIE=sessionid_lab\n",
        encoding="utf-8",
    )
    (checkout / "scripts" / "dc").chmod(0o755)
    mint = checkout / "tap_web" / "skills" / "drive-browser" / "mint_session.py"
    mint.parent.mkdir(parents=True, exist_ok=True)
    mint.write_text("# the fake dc above stands in for the mint\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    recorder = f'#!/bin/sh\nn=$(basename "$0")\nprintf "%s\\n" "$@" > {records}/$n.argv\ncat > {records}/$n.stdin\n'
    fake = tmp_path / "bin"
    fake.mkdir()
    for path in (fake / "curl", checkout / "no-venv" / "bin" / "python"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(recorder, encoding="utf-8")
        path.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake}:{os.environ['PATH']}",
        "HOME": str(checkout),
        "TAP_PLAYWRIGHT_VENV": str(checkout / "no-venv"),
    }
    return env, records


def _wrapper(checkout: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(checkout / "scripts" / "drive-browser"), *args], cwd=checkout, env=env, check=False
    )


@pytest.mark.parametrize("args", [("fetch", "/page", "page.html"), ("graph-nodes", "/page")])
def test_the_session_key_reaches_curl_on_stdin_never_on_argv(
    checkout: Path, tmp_path: Path, args: tuple[str, ...]
) -> None:
    env, records = _fake_stack(checkout, tmp_path)
    _wrapper(checkout, env, *args)
    argv = (records / "curl.argv").read_text(encoding="utf-8").splitlines()
    assert _LEAK_CANARY not in "\n".join(argv), "the key is on curl's argv, where ps shows it"
    assert argv[0] == "-q" and argv[argv.index("--config") + 1] == "-"
    assert (records / "curl.stdin").read_text(encoding="utf-8") == f'cookie = "sessionid_lab={_LEAK_CANARY}"\n'


def test_the_session_key_reaches_drive_py_on_stdin_never_on_argv(checkout: Path, tmp_path: Path) -> None:
    env, records = _fake_stack(checkout, tmp_path)
    _wrapper(checkout, env, "drive", "/page")
    argv = (records / "python.argv").read_text(encoding="utf-8").splitlines()
    assert _LEAK_CANARY not in "\n".join(argv)
    assert "--session-stdin" in argv and argv[argv.index("--cookie-name") + 1] == "sessionid_lab"
    assert (records / "python.stdin").read_text(encoding="utf-8") == f"{_LEAK_CANARY}\n"


def test_drive_py_reads_the_key_from_stdin_only() -> None:
    text = DRIVE.read_text(encoding="utf-8")
    assert '"--session-stdin"' in text and '"--session",' not in text


def test_two_runs_racing_for_one_name_create_it_once(tmp_path: Path) -> None:
    """Both writers try to create before reading stdin, so they race at creation: O_EXCL lets one win."""
    runs = [
        subprocess.Popen(  # nosemgrep  # nosec B603 B607 - the writer under test; argv is this repo's helper path
            ["python3", str(WRITE_NEW), "same.html"],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(2)
    ]
    results = [run.communicate(input=f"run {i}".encode()) for i, run in enumerate(runs)]
    codes = sorted(run.returncode for run in runs)
    assert codes[0] == 0 and codes[1] != 0, (codes, results)
    assert (tmp_path / ".drive-browser" / "same.html").read_text(encoding="utf-8") in ("run 0", "run 1")


def test_a_directory_swapped_for_a_symlink_after_the_checks_is_not_followed(checkout: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    swap = f"rm -rf .drive-browser; ln -s {elsewhere} .drive-browser"
    env, _ = _fake_stack(checkout, tmp_path, during_mint=swap)
    _wrapper(checkout, env, "fetch", "/page", "page.html")
    assert (checkout / ".drive-browser").is_symlink(), "the swap ran after the wrapper's name checks"
    assert list(elsewhere.iterdir()) == [], "the write followed a symlink swapped in after validation"


def test_a_file_symlink_planted_after_the_checks_is_not_followed(checkout: Path, tmp_path: Path) -> None:
    target = tmp_path / "victim"
    target.write_text("keep", encoding="utf-8")
    plant = f"mkdir -p .drive-browser; ln -s {target} .drive-browser/page.html"
    env, _ = _fake_stack(checkout, tmp_path, during_mint=plant)
    _wrapper(checkout, env, "fetch", "/page", "page.html")
    assert (checkout / ".drive-browser" / "page.html").is_symlink()
    assert target.read_text(encoding="utf-8") == "keep"


def test_the_screenshot_is_created_new_before_the_browser_starts(tmp_path: Path) -> None:
    drive = _drive_module()
    fd = drive.open_new("shot.png", str(tmp_path))
    os.close(fd)
    with pytest.raises(SystemExit, match="exists"):
        drive.open_new("shot.png", str(tmp_path))
    assert "shot_fd = open_new(args.shot)" in DRIVE.read_text(encoding="utf-8")
    assert "path=args.shot" not in DRIVE.read_text(encoding="utf-8")
