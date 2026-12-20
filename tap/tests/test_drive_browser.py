"""The drive-browser boundary: the wrapper's writes and installs, and drive.py's origin policy.

`tap_web/skills/drive-browser/SKILL.md` pre-approves four subcommands of `scripts/drive-browser`
(owner ruling 2026-12-04, Q58c), so the script is the boundary. These checks run hermetically: a
throwaway git checkout holding a copy of the script, no stack, no network, no browser. Every refusal
under test happens before the script reaches the container or the network.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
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
VENV_CHECK = REPO_ROOT / "tap_web" / "skills" / "drive-browser" / "venv_check.py"


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _drive_module() -> ModuleType:
    return _load(DRIVE, "drive_browser_drive")


def _venv_check() -> ModuleType:
    return _load(VENV_CHECK, "drive_browser_venv_check")


def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def _add_dist(site: Path, name: str, version: str, files: dict[str, bytes]) -> Path:
    """A wheel-shaped install of `name`: its files, METADATA, and a RECORD hashing every one."""
    info = site / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    files = {**files, f"{info.name}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode()}
    rows = []
    for rel, data in files.items():
        (site / rel).parent.mkdir(parents=True, exist_ok=True)
        (site / rel).write_bytes(data)
        rows.append(f"{rel},{_record_hash(data)},{len(data)}")
    rows.append(f"{info.name}/RECORD,,")
    (info / "RECORD").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return info


def _pinned_venv(venv: Path, requirements: Path = REQUIREMENTS, *, stamp: bool = True) -> Path:
    """A fake venv holding exactly the pinned closure, stamped as `install` would stamp it."""
    pins = _venv_check().pins(requirements)
    site = venv / "lib" / "python3.14" / "site-packages"
    for name, version in pins.items():
        _add_dist(site, name, version, {f"{name}/__init__.py": f"# {name} {version}\n".encode()})
    _add_dist(site, "pip", "25.0", {"pip/__init__.py": b"# pip\n"})
    python = venv / "bin" / "python"
    if not python.exists():
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        python.chmod(0o755)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\ninclude-system-site-packages = false\n", encoding="utf-8")
    if stamp:
        _venv_check().stamp(venv, requirements)
    return site


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout with the wrapper, its writer, a .env.local and no venv."""
    root = tmp_path / "wt"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "scripts" / "drive-browser")
    (root / "scripts" / "py").write_text('#!/bin/sh\nexec python3 "$@"\n', encoding="utf-8")
    (root / "scripts" / "py").chmod(0o755)
    (root / "tap_web" / "skills" / "drive-browser").mkdir(parents=True)
    for helper in (WRITE_NEW, VENV_CHECK, REQUIREMENTS):
        shutil.copy2(helper, root / "tap_web" / "skills" / "drive-browser" / helper.name)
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
    # The hash-checked install is stamped, and an existing venv is never handed to pip to call "satisfied".
    assert 'venv_check.py" stamp' in text and 'venv_check.py" check' in text


def test_a_failed_venv_is_cleared_before_the_uv_fallback() -> None:
    """A host python without ensurepip leaves a half-built venv (lib/python3.X, no pip). uv laid over
    it added a second lib/python3.Y and the check refused the result; seen 2026-12-06 on a Debian host
    with python 3.13 (no python3-venv) and uv on 3.14. The fallback must start from an empty path —
    and only one this run owns: the path is reserved with a bare `mkdir` (which fails if a concurrent
    install created it first), and the fallback clears only the inside of that reserved directory."""
    text = WRAPPER.read_text(encoding="utf-8")
    absolute = text.index('[[ "$VENV" == /?* && "$VENV" != *//* ]] || die')
    reserve = text.index('mkdir -- "$VENV" 2>/dev/null || die', absolute)
    identity = text.index("reserved=\"$(stat -c '%d:%i' -- \"$VENV\")\"", reserve)
    fallback = text.index('if ! scripts/py -m venv "$VENV"', identity)
    recheck = text.index("[[ \"$(stat -c '%d:%i' -- \"$VENV\")\" == \"$reserved\"", fallback)
    clear = text.index('find -P "$VENV" -mindepth 1 -delete', recheck)
    uv = text.index('uv venv --seed --no-project --allow-existing "$VENV"', clear)
    assert absolute < reserve < identity < fallback < recheck < clear < uv
    assert 'rm -rf -- "$VENV"' not in text  # never removes the path itself, so never another run's tree


def test_a_relative_or_option_like_venv_path_is_refused(checkout: Path) -> None:
    """`find` reads an option-like start path (e.g. `-delete`) as an expression defaulting to `.`,
    the checkout; the venv path must be absolute before anything is created or cleared."""
    before = sorted(p.name for p in checkout.iterdir())
    for bad in ("-delete", "rel/path", "/", "//x"):
        proc = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the copied wrapper under test, fixed argv
            ["bash", str(checkout / "scripts" / "drive-browser"), "install"],
            cwd=checkout,
            env={**os.environ, "TAP_PLAYWRIGHT_VENV": bad, "HOME": str(checkout)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0, bad
        assert "must be an absolute path" in proc.stderr, (bad, proc.stderr)
    assert sorted(p.name for p in checkout.iterdir()) == before


def test_the_wrapper_finds_its_checkout_from_its_own_location() -> None:
    """Run from $HOME, a bare `cd "$(git rev-parse --show-toplevel)"` cd'd nowhere (the empty cd is a
    no-op even under set -e) and `install` created the venv before its relative paths failed. The
    checkout is the wrapper file's own (symlinks resolved), so checkout A's wrapper drives checkout A."""
    text = WRAPPER.read_text(encoding="utf-8")
    assert '_self="$(readlink -f -- "${BASH_SOURCE[0]}")" && [[ "$_self" == /* ]]' in text
    assert '_top="$(git -C "${_self%/*}" rev-parse --show-toplevel)" && [[ "$_top" == /* ]]' in text
    assert '\ncd "$(git rev-parse --show-toplevel)"' not in text


def test_the_stamped_pinned_venv_passes(tmp_path: Path) -> None:
    _pinned_venv(tmp_path / "venv")
    _venv_check().check(tmp_path / "venv", REQUIREMENTS)


def _refused(venv: Path, requirements: Path = REQUIREMENTS) -> str:
    check = _venv_check()
    with pytest.raises(check.VenvRefused) as refused:
        check.check(venv, requirements)
    return str(refused.value)


def test_a_leftover_or_hand_made_venv_has_no_stamp_and_is_refused(tmp_path: Path) -> None:
    """The older, unpinned setup left the right package names behind, maybe even the right versions."""
    _pinned_venv(tmp_path / "venv", stamp=False)
    assert "not made by the pinned, hash-checked install" in _refused(tmp_path / "venv")


def test_a_venv_at_another_version_cannot_be_stamped_or_pass(tmp_path: Path) -> None:
    site = tmp_path / "venv" / "lib" / "python3.14" / "site-packages"
    _add_dist(site, "playwright", "1.40.0", {"playwright/__init__.py": b"# old\n"})
    _add_dist(site, "greenlet", "3.5.6", {"greenlet/__init__.py": b"# g\n"})
    check = _venv_check()
    with pytest.raises(check.VenvRefused, match="playwright is 1.40.0"):
        check.stamp(tmp_path / "venv", REQUIREMENTS)
    # Even a marker naming the right requirements file does not get an old version past the check.
    forged = {"requirements_sha256": hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()}
    (tmp_path / "venv" / check.MARKER).write_text(json.dumps(forged), encoding="utf-8")
    assert "playwright is 1.40.0" in _refused(tmp_path / "venv")


def test_an_unpinned_extra_package_is_refused(tmp_path: Path) -> None:
    site = _pinned_venv(tmp_path / "venv")
    _add_dist(site, "pyee", "11.0.0", {"pyee/__init__.py": b"# extra\n"})
    assert "installed but not pinned: ['pyee']" in _refused(tmp_path / "venv")
    check = _venv_check()
    with pytest.raises(check.VenvRefused, match="installed but not pinned"):
        check.stamp(tmp_path / "venv", REQUIREMENTS)


def test_a_file_edited_after_install_is_refused(tmp_path: Path) -> None:
    site = _pinned_venv(tmp_path / "venv")
    (site / "playwright" / "__init__.py").write_text("import os  # changed\n", encoding="utf-8")
    assert "does not match its RECORD hash" in _refused(tmp_path / "venv")


def test_a_reinstall_or_a_new_pth_file_is_refused(tmp_path: Path) -> None:
    site = _pinned_venv(tmp_path / "venv")
    (site / "evil.pth").write_text("import os\n", encoding="utf-8")
    assert "changed since the hash-checked install" in _refused(tmp_path / "venv")
    (site / "evil.pth").unlink()
    record = next(site.glob("greenlet-*.dist-info")) / "RECORD"
    record.write_text(record.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert "changed since the hash-checked install" in _refused(tmp_path / "venv")


def test_a_bumped_requirements_file_needs_a_fresh_install(tmp_path: Path) -> None:
    _pinned_venv(tmp_path / "venv")
    bumped = tmp_path / "requirements.txt"
    bumped.write_text(REQUIREMENTS.read_text(encoding="utf-8") + "# bumped\n", encoding="utf-8")
    assert "requirements.txt changed" in _refused(tmp_path / "venv", bumped)


def test_drive_refuses_an_unstamped_venv_before_the_mint(checkout: Path, tmp_path: Path) -> None:
    """A venv named by TAP_PLAYWRIGHT_VENV with an executable python is not enough."""
    env, records = _fake_stack(checkout, tmp_path)
    (checkout / "no-venv" / _venv_check().MARKER).unlink()
    (checkout / "scripts" / "dc").write_text(f"#!/bin/sh\ntouch {records}/minted\n", encoding="utf-8")
    result = subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(checkout / "scripts" / "drive-browser"), "drive", "/page"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0 and "not the pinned install" in result.stderr, result.stderr
    assert not (records / "python.argv").exists(), "the unpinned venv's python ran"
    assert not (records / "minted").exists(), "a session was minted for a refused venv"


@pytest.mark.spec("req-dev-localexec-skill-grants-11")
def test_a_swapped_or_repointed_interpreter_is_refused(tmp_path: Path) -> None:
    """The stamp binds bin/python's real path and bytes, and pyvenv.cfg, not only the packages."""
    venv = tmp_path / "venv"
    base = tmp_path / "base-python"
    base.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(base)
    _pinned_venv(venv)
    stamped = json.loads((venv / _venv_check().MARKER).read_text(encoding="utf-8"))["interpreter"]
    assert stamped["path"] == os.path.realpath(base)

    base.write_text("#!/bin/sh\nexec /bin/sh\n", encoding="utf-8")
    assert "interpreter" in _refused(venv)
    base.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    _venv_check().check(venv, REQUIREMENTS)

    other = tmp_path / "other-python"
    other.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (venv / "bin" / "python").unlink()
    (venv / "bin" / "python").symlink_to(other)
    assert "interpreter" in _refused(venv), "same bytes at another path is still another interpreter"
    (venv / "bin" / "python").unlink()
    (venv / "bin" / "python").symlink_to(base)

    (venv / "pyvenv.cfg").write_text("home = /elsewhere\n", encoding="utf-8")
    assert "interpreter" in _refused(venv)


@pytest.mark.spec("req-dev-localexec-skill-grants-11")
def test_drive_refuses_a_swapped_interpreter_before_the_mint(checkout: Path, tmp_path: Path) -> None:
    """The recorder python is stamped; replacing it after install must stop `drive` before any session."""
    env, records = _fake_stack(checkout, tmp_path)
    python = checkout / "no-venv" / "bin" / "python"
    python.write_text(python.read_text(encoding="utf-8") + "# swapped\n", encoding="utf-8")
    (checkout / "scripts" / "dc").write_text(f"#!/bin/sh\ntouch {records}/minted\n", encoding="utf-8")
    result = subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(checkout / "scripts" / "drive-browser"), "drive", "/page"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0 and "not the pinned install" in result.stderr, result.stderr
    assert "interpreter" in result.stderr
    assert not (records / "python.argv").exists(), "the swapped interpreter ran"
    assert not (records / "minted").exists(), "a session was minted for a swapped interpreter"


def test_install_refuses_to_reuse_an_unstamped_venv(checkout: Path, tmp_path: Path) -> None:
    env, records = _fake_stack(checkout, tmp_path)
    (checkout / "no-venv" / _venv_check().MARKER).unlink()
    result = subprocess.run(  # nosec B603 - the wrapper under test, fixed path
        ["bash", str(checkout / "scripts" / "drive-browser"), "install"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0 and "is not the pinned, hash-checked install" in result.stderr, result.stderr
    assert not (records / "python.argv").exists(), "install ran pip or playwright in an unstamped venv"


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
    args = _drive_module().launch_options(ORIGIN)["args"]
    assert "--proxy-server=http://127.0.0.1:9" in args
    assert "--proxy-bypass-list=<-loopback>;localhost:8999" in args
    assert [a for a in args if a.startswith("--proxy")] == [
        "--proxy-server=http://127.0.0.1:9",
        "--proxy-bypass-list=<-loopback>;localhost:8999",
    ]


def test_the_guards_own_fetch_is_not_sent_to_the_dead_proxy() -> None:
    """tap#2052: Playwright applies a `proxy` launch option to the request client behind `route.fetch`
    as well, and that client's bypass check compares host names only, so `localhost:<port>` never
    matched and every allowed request was fetched through the dead proxy (ECONNREFUSED 127.0.0.1:9).
    The proxy is Chromium's own switches instead, so only the browser's traffic goes through it; the
    guard fetches only what `allowed_request` passed, with redirects off."""
    options = _drive_module().launch_options(ORIGIN)
    assert "proxy" not in options
    text = DRIVE.read_text(encoding="utf-8")
    guard = text[text.index("    def guard(route: Any)") : text.index("    def guard_socket(")]
    assert guard.index("if not allowed_request(url, origin):") < guard.index("route.fetch(max_redirects=0)")


def test_webrtc_may_use_only_the_dead_proxy() -> None:
    """WebRTC is not HTTP routing: Chromium's IP-handling policy is what keeps it off raw UDP. The
    headless shell reads the `force-` switch, full Chromium the preference switch; both are passed."""
    args = _drive_module().launch_options(ORIGIN)["args"]
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--webrtc-ip-handling-policy=disable_non_proxied_udp" in args


def test_the_confinement_claims_say_what_is_enforced_and_what_is_not() -> None:
    """The driver's own words, the skill's and the spec's: in-browser controls, never OS-level egress."""
    texts = {
        "drive.py": DRIVE.read_text(encoding="utf-8"),
        "SKILL.md": (DRIVE.parent / "SKILL.md").read_text(encoding="utf-8"),
        "spec": (REPO_ROOT / "specs" / "spec-dev-local-execution.md").read_text(encoding="utf-8"),
    }
    for where, text in texts.items():
        flat = " ".join(text.split())
        assert "not OS-level egress" in flat or "not an OS-level egress boundary" in flat, where
        assert "disable_non_proxied_udp" in flat, where
    assert "Nothing then reaches any other scheme, host or port" not in texts["drive.py"]
    assert "aborts every request that leaves" not in texts["SKILL.md"]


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
    # `drive` refuses any venv but the stamped, pinned install, so the fake one is stamped too.
    _pinned_venv(checkout / "no-venv", checkout / "tap_web" / "skills" / "drive-browser" / "requirements.txt")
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
