"""scripts/codespace-env: a prebuilt Codespace learns its name from the identity file (tap#1308)."""

from __future__ import annotations

import os
import shutil
import stat
import string
import subprocess
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _derive(
    tmp_path: Path, identity: str | None, wait: int | str = 3, args: tuple[str, ...] = (), **env: str
) -> subprocess.CompletedProcess[str]:
    # A copy of the script, so the signing key it generates lands in the throwaway tree, not the repository.
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True, exist_ok=True)
    # codespace-env alone: it is the one script the image ships, so it may not lean on another.
    shutil.copy2(REPO / "scripts" / "codespace-env", tree / "scripts" / "codespace-env")
    base = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CODESPACES": "true",
        "CODESPACE_NAME": "",
        "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev",
        "GITHUB_API_URL": "http://127.0.0.1:9",  # no network: the owner stays unresolved, which is allowed
        "TAP_CODESPACE_NAME_WAIT": str(wait),
        "TAP_CODESPACE_OWNER_WAIT": "0",  # one lookup, as before; the retry has its own test
    }
    if identity is not None:
        base["TAP_CODESPACE_IDENTITY"] = identity
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — running the committed script IS the test; argv list of fixed strings, no shell  # nosec B603  # noqa: S603
        ["bash", str(tree / "scripts" / "codespace-env"), "--output", str(tmp_path / "out.env"), "--force", *args],
        env={**base, **env}, capture_output=True, text=True, check=False, timeout=60,
    )


def _full(name: str, user: str = "visitor") -> str:
    return f"CODESPACE_NAME={name}\nGITHUB_CODESPACES_PORT_FORWARDING_DOMAIN=app.github.dev\nGITHUB_USER={user}\n"


def _hosts(tmp_path: Path) -> str:
    for line in (tmp_path / "out.env").read_text().splitlines():
        if line.startswith("ALLOWED_HOSTS="):
            return line.removeprefix("ALLOWED_HOSTS=").split(",")[0]
    raise AssertionError("no ALLOWED_HOSTS line")


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_the_identity_file_names_a_codespace_the_environment_does_not(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text('CODESPACE_NAME="spike-abc"\nGITHUB_CODESPACES_PORT_FORWARDING_DOMAIN=app.github.dev\nGITHUB_USER=visitor\n')
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode == 0, proc.stderr
    assert _hosts(tmp_path) == "spike-abc-8000.app.github.dev"


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_the_file_wins_over_a_stale_environment(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text(_full("current-one"))
    proc = _derive(tmp_path, str(ident), CODESPACE_NAME="stale-one")
    assert proc.returncode == 0, proc.stderr
    assert _hosts(tmp_path) == "current-one-8000.app.github.dev"


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_name_written_after_start_is_waited_for(tmp_path: Path) -> None:
    """The dev container's postStartCommand writes the file after web has started."""
    ident = tmp_path / "identity.env"
    ident.write_text("")

    def late() -> None:
        time.sleep(1.5)
        ident.write_text(_full("late-one"))

    writer = threading.Thread(target=late)
    writer.start()
    proc = _derive(tmp_path, str(ident), wait=20)
    writer.join()
    assert proc.returncode == 0, proc.stderr
    assert _hosts(tmp_path) == "late-one-8000.app.github.dev"


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_half_written_file_is_waited_out_never_mixed_with_the_environment(tmp_path: Path) -> None:
    """A name without its user must not borrow the prebuild's user: GITHUB_USER decides the owner."""
    ident = tmp_path / "identity.env"
    ident.write_text("CODESPACE_NAME=current\n")

    def finish() -> None:
        time.sleep(1.5)
        ident.write_text(_full("current", user="current-user"))

    writer = threading.Thread(target=finish)
    writer.start()
    proc = _derive(tmp_path, str(ident), wait=20, GITHUB_USER="stale-user")
    writer.join()
    assert proc.returncode == 0, proc.stderr
    assert "current (opened by current-user)" in proc.stderr
    assert "stale-user" not in proc.stderr


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_an_incomplete_file_refuses_rather_than_fall_back(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text("CODESPACE_NAME=current\nGITHUB_CODESPACES_PORT_FORWARDING_DOMAIN=app.github.dev\n")
    proc = _derive(tmp_path, str(ident), wait=1, CODESPACE_NAME="from-env", GITHUB_USER="stale-user")
    assert proc.returncode != 0
    assert not (tmp_path / "out.env").exists()


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_prebuild_with_no_name_still_refuses(tmp_path: Path) -> None:
    """Nothing writes the file during a prebuild, so derivation fails closed and initializes nothing."""
    ident = tmp_path / "identity.env"
    ident.write_text("")
    proc = _derive(tmp_path, str(ident), wait=1)
    assert proc.returncode != 0
    assert "held no complete identity" in proc.stderr
    assert not (tmp_path / "out.env").exists()


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_malformed_name_is_refused_not_run(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    marker = tmp_path / "pwned"
    ident.write_text(f"CODESPACE_NAME=x$(touch {marker})\n")
    proc = _derive(tmp_path, str(ident), wait=1)
    assert proc.returncode != 0
    assert not marker.exists()


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_hostile_wait_runs_nothing(tmp_path: Path) -> None:
    """The wait reaches bash arithmetic, where an array subscript would run a command."""
    ident = tmp_path / "identity.env"
    ident.write_text(_full("named"))
    marker = tmp_path / "pwned"
    proc = _derive(tmp_path, str(ident), wait=f"x[$(touch {marker})]")
    assert not marker.exists()
    assert proc.returncode == 0, proc.stderr
    assert "must be 0-900 seconds" in proc.stderr


@pytest.mark.spec("req-tap-serving-codespace-9")
def test_a_wait_with_leading_zeros_is_decimal(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text(_full("zeros"))
    proc = _derive(tmp_path, str(ident), wait="008")
    assert proc.returncode == 0, proc.stderr
    assert _hosts(tmp_path) == "zeros-8000.app.github.dev"


@pytest.mark.spec("req-tap-serving-codespace-5")
def test_the_generated_file_runs_nothing_from_its_own_comments(tmp_path: Path) -> None:
    """The heredoc is unquoted, so a backtick span in its comments was a command substitution."""
    proc = _derive(tmp_path, None, CODESPACE_NAME="from-env")
    assert proc.returncode == 0, proc.stderr
    assert "command not found" not in proc.stderr and "syntax error" not in proc.stderr
    assert "'gh codespace ports forward'" in (tmp_path / "out.env").read_text()


@pytest.mark.spec("req-tap-serving-codespace-5")
def test_the_template_holds_no_command_syntax() -> None:
    """The heredoc must stay unquoted to interpolate values, so nothing in it may be a command."""
    text = (REPO / "scripts" / "codespace-env").read_text()
    start = text.index('cat > "$output" <<ENVFILE')
    template = text[start : text.index("\nENVFILE\n", start)]
    assert "`" not in template
    assert "$(" not in template


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_an_installation_takes_no_key_from_the_derivation(tmp_path: Path) -> None:
    """The initializer mints the key into the installation's volume; the workspace gets none."""
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-one"))
    proc = _derive(tmp_path, str(ident), args=("--no-secret-key",))
    assert proc.returncode == 0, proc.stderr
    out = (tmp_path / "out.env").read_text()
    assert "SECRET_KEY" not in "\n".join(line for line in out.splitlines() if not line.startswith("#"))
    assert not (tmp_path / "tree" / ".codespace-secret-key").exists()
    assert _hosts(tmp_path) == "cs-one-8000.app.github.dev"


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_without_the_flag_the_workspace_key_is_kept(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-two"))
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode == 0, proc.stderr
    key = (tmp_path / "tree" / ".codespace-secret-key").read_text().strip()
    assert f"SECRET_KEY={key}" in (tmp_path / "out.env").read_text().splitlines()


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_the_key_is_minted_alone_at_token_urlsafe_64_strength(tmp_path: Path) -> None:
    """The tree holds codespace-env and nothing else of scripts/, as the image does (req-cicd-image-context-reason-2)."""
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-three"))
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in (tmp_path / "tree" / "scripts").iterdir()) == ["codespace-env"]
    key_file = tmp_path / "tree" / ".codespace-secret-key"
    key = key_file.read_text().strip()
    # 64 random bytes in unpadded URL-safe base64 is 86 characters: token_urlsafe(64)'s shape.
    assert len(key) >= 86 and set(key) <= set(string.ascii_letters + string.digits + "-_"), key
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


_URLSAFE = set(string.ascii_letters + string.digits + "-_")


def _stub_openssl(tmp_path: Path, body: str) -> str:
    """A PATH with an `openssl` that runs `body` first, so the mint's failure handling is what is tested."""
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "openssl").write_text(f"#!/bin/sh\n{body}\n")
    (stub / "openssl").chmod(0o755)
    return f"{stub}:{os.environ['PATH']}"


def _assert_valid_key_or_nothing(tmp_path: Path, proc: subprocess.CompletedProcess[str]) -> None:
    """Either a fallback minted a valid key, or the run failed; never an empty or junk key, never a temp file."""
    tree = tmp_path / "tree"
    # The lock file beside the key is kept on purpose (removing a flock file races a waiter); no temp file is.
    leftovers = sorted(
        p.name
        for p in tree.iterdir()
        if p.name.startswith(".codespace-secret-key.") and p.name != ".codespace-secret-key.lock"
    )
    assert leftovers == [], leftovers
    key_file = tree / ".codespace-secret-key"
    if proc.returncode == 0:
        key = key_file.read_text().strip()
        assert len(key) >= 86 and set(key) <= _URLSAFE, key
        assert f"SECRET_KEY={key}" in (tmp_path / "out.env").read_text().splitlines()
    else:
        assert not key_file.exists()
        assert "minting the signing key failed" in proc.stderr


@pytest.mark.spec("req-tap-bake-hosts-5")
@pytest.mark.parametrize(
    "body",
    ["exit 1", "echo 'not!a*key' ; exit 0", "printf '%0100d' 0 | tr 0 '!' ; exit 0"],
    ids=["fails-silent", "prints-garbage", "prints-long-garbage"],
)
def test_a_broken_openssl_never_stores_a_bad_key(tmp_path: Path, body: str) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-four"))
    proc = _derive(tmp_path, str(ident), PATH=_stub_openssl(tmp_path, body))
    _assert_valid_key_or_nothing(tmp_path, proc)
    if os.access("/app/.venv/bin/python", os.X_OK):
        # In the container the venv interpreter is the fallback, so the mint must succeed through it.
        assert proc.returncode == 0, proc.stderr
        assert "openssl did not produce a valid key" in proc.stderr


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_an_empty_stored_key_is_reminted_not_trusted(tmp_path: Path) -> None:
    """A key file an older version left empty (just a newline) is replaced, not served as SECRET_KEY=."""
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / ".codespace-secret-key").write_text("\n")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-five"))
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode == 0, proc.stderr
    _assert_valid_key_or_nothing(tmp_path, proc)


# The system directories alone: no venv bin on PATH, and the throwaway tree carries no scripts/py,
# so the only generator the script can reach without a failure message is openssl itself.
_SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"


@pytest.mark.spec("req-tap-bake-hosts-5")
@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_openssl_alone_mints_the_key(tmp_path: Path) -> None:
    """The openssl branch succeeds on its own, so no tr build can quietly hand the key to a fallback."""
    real = shutil.which("openssl")
    mark = tmp_path / "openssl-ran"
    path = _stub_openssl(tmp_path, f'touch "{mark}"\nexec "{real}" "$@"')
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-six"))
    proc = _derive(tmp_path, str(ident), PATH=path.replace(os.environ["PATH"], _SYSTEM_PATH))
    assert proc.returncode == 0, proc.stderr
    assert mark.exists()
    # A fallback announces itself; none may have run.
    assert "did not produce a valid key" not in proc.stderr, proc.stderr
    assert not (tmp_path / "tree" / "scripts" / "py").exists()
    key = (tmp_path / "tree" / ".codespace-secret-key").read_text().strip()
    assert len(key) == 86 and set(key) <= _URLSAFE, key


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_openssl_output_is_mapped_to_the_url_safe_alphabet(tmp_path: Path) -> None:
    """Fixed base64 in, exact key out: '+' becomes '-', '/' becomes '_', padding and newlines go."""
    b64 = ("ab+/" * 22)[:86] + "==\n"
    path = _stub_openssl(tmp_path, f"printf '%s' '{b64}'")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-seven"))
    proc = _derive(tmp_path, str(ident), PATH=path.replace(os.environ["PATH"], _SYSTEM_PATH))
    assert proc.returncode == 0, proc.stderr
    assert "did not produce a valid key" not in proc.stderr, proc.stderr
    expected = b64.strip().rstrip("=").replace("+", "-").replace("/", "_")
    assert (tmp_path / "tree" / ".codespace-secret-key").read_text().strip() == expected


def _line(tmp_path: Path, key: str) -> str | None:
    for line in (tmp_path / "out.env").read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.removeprefix(f"{key}=")
    return None


@pytest.mark.spec("req-tap-serving-codespace-7")
def test_an_owner_lookup_that_fails_at_first_is_retried(tmp_path: Path) -> None:
    """A prebuilt Codespace's network may not answer in its first seconds; the lookup is retried."""
    import http.server
    import json as _json

    calls: list[str] = []

    class Api(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            calls.append(self.path)
            if len(calls) < 3:
                self.send_response(503)
                self.end_headers()
                return
            body = _json.dumps({"login": "visitor", "id": 4242}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ident = tmp_path / "identity.env"
        ident.write_text(_full("cs-retry"))
        proc = _derive(
            tmp_path, str(ident), GITHUB_API_URL=f"http://127.0.0.1:{server.server_port}", TAP_CODESPACE_OWNER_WAIT="20"
        )
    finally:
        server.shutdown()
    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 3 and all(c == "/users/visitor" for c in calls)
    assert _line(tmp_path, "TAP_AUTH_INSTANCE_OWNER") == '{"login": "visitor", "user_id": "4242"}'


@pytest.mark.spec("req-tap-serving-codespace-7")
def test_a_lookup_that_never_answers_still_ends_empty(tmp_path: Path) -> None:
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-down"))
    started = time.monotonic()
    proc = _derive(tmp_path, str(ident), TAP_CODESPACE_OWNER_WAIT="3")
    assert proc.returncode == 0, proc.stderr
    assert time.monotonic() - started >= 3, "the wait was honoured"
    assert _line(tmp_path, "TAP_AUTH_INSTANCE_OWNER") == ""


@pytest.mark.spec("req-tap-bake-hosts-5")
def test_the_passkey_origin_is_the_forwarded_origin(tmp_path: Path) -> None:
    """The first admin link, minted when no owner resolves, needs the exact passkey origin."""
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-pk"))
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode == 0, proc.stderr
    assert _line(tmp_path, "TAP_PASSKEY_ORIGIN") == "https://cs-pk-8000.app.github.dev"
    assert _line(tmp_path, "TAP_BASE_URL") == _line(tmp_path, "TAP_PASSKEY_ORIGIN")


def _race_two_first_mints(tmp_path: Path, path: str) -> list[str]:
    """Two runs start together on a tree with no key; openssl is slowed so both pass the first,
    unlocked check before either has minted. Returns the SECRET_KEY each one reported."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    shutil.copy2(REPO / "scripts" / "codespace-env", tree / "scripts" / "codespace-env")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-race"))
    env = {
        "PATH": path,
        "HOME": str(tmp_path),
        "CODESPACES": "true",
        "CODESPACE_NAME": "",
        "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev",
        "GITHUB_API_URL": "http://127.0.0.1:9",
        "TAP_CODESPACE_NAME_WAIT": "3",
        "TAP_CODESPACE_OWNER_WAIT": "0",
        "TAP_CODESPACE_IDENTITY": str(ident),
    }
    runs = [
        subprocess.Popen(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — running the committed script IS the test; fixed argv  # nosec B603  # noqa: S603
            ["bash", str(tree / "scripts" / "codespace-env"), "--output", str(tmp_path / f"out{i}.env"), "--force"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for i in range(2)
    ]
    for run in runs:
        _out, err = run.communicate(timeout=120)
        assert run.returncode == 0, err
    reported = []
    for i in range(2):
        lines = (tmp_path / f"out{i}.env").read_text().splitlines()
        reported.append(next(line.removeprefix("SECRET_KEY=") for line in lines if line.startswith("SECRET_KEY=")))
    return reported


def _slow_openssl(tmp_path: Path) -> str:
    """An openssl that waits before minting, so two runs overlap in the mint."""
    real = shutil.which("openssl")
    assert real, "needs openssl"
    return _stub_openssl(tmp_path, f'sleep 1\nexec "{real}" "$@"')


@pytest.mark.spec("req-tap-bake-hosts-5")
@pytest.mark.skipif(shutil.which("openssl") is None or shutil.which("flock") is None, reason="needs openssl, flock")
def test_two_first_runs_at_once_end_with_one_key(tmp_path: Path) -> None:
    reported = _race_two_first_mints(tmp_path, _slow_openssl(tmp_path))
    stored = (tmp_path / "tree" / ".codespace-secret-key").read_text().strip()
    assert reported[0] == reported[1] == stored, "two runs minted, and served, two different keys"
    assert len(stored) >= 86 and set(stored) <= _URLSAFE
    leftovers = sorted(p.name for p in (tmp_path / "tree").iterdir() if p.name.startswith(".codespace-secret-key."))
    assert leftovers == [".codespace-secret-key.lock"], leftovers


@pytest.mark.spec("req-tap-bake-hosts-5")
@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_without_flock_the_mkdir_lock_still_ends_with_one_key(tmp_path: Path) -> None:
    """A PATH holding every program the system has except flock: the mkdir lock takes over."""
    path = _slow_openssl(tmp_path).replace(os.environ["PATH"], _no_flock_bin(tmp_path))
    assert shutil.which("flock", path=path) is None
    reported = _race_two_first_mints(tmp_path, path)
    stored = (tmp_path / "tree" / ".codespace-secret-key").read_text().strip()
    assert reported[0] == reported[1] == stored
    assert _lock_leftovers(tmp_path) == [], "the mkdir lock was not released"


def _no_flock_bin(tmp_path: Path) -> str:
    """A directory linking every program on PATH except flock, so the script takes its mkdir lock."""
    nofl = tmp_path / "no-flock-bin"
    nofl.mkdir()
    for directory in os.environ["PATH"].split(os.pathsep):
        if not os.path.isdir(directory):
            continue
        for name in os.listdir(directory):
            target = os.path.join(directory, name)
            if name != "flock" and not (nofl / name).exists() and os.access(target, os.X_OK):
                (nofl / name).symlink_to(target)
    return str(nofl)


def _lock_leftovers(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "tree").iterdir() if p.name.startswith(".codespace-secret-key.lock"))


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])  # nosec B603 B607 - fixed argv; its PID is used once it has exited
    proc.wait()
    return proc.pid


@pytest.mark.spec("req-tap-bake-hosts-6")
@pytest.mark.parametrize("left", ["empty", "dead-pid"])
def test_without_flock_an_interrupted_lock_is_broken_not_waited_on(tmp_path: Path, left: str) -> None:
    """An older run interrupted between mkdir and its PID left an empty lock; a killed run left its dead PID."""
    lockdir = tmp_path / "tree" / ".codespace-secret-key.lock.d"
    lockdir.mkdir(parents=True)
    if left == "dead-pid":
        (lockdir / "pid").write_text(f"{_dead_pid()}\n")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-stale"))
    proc = _derive(tmp_path, str(ident), PATH=_no_flock_bin(tmp_path))
    assert proc.returncode == 0, proc.stderr
    key = (tmp_path / "tree" / ".codespace-secret-key").read_text().strip()
    assert len(key) >= 86 and set(key) <= _URLSAFE
    assert _lock_leftovers(tmp_path) == []


@pytest.mark.spec("req-tap-bake-hosts-6")
@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_without_flock_a_run_interrupted_holding_the_lock_releases_it(tmp_path: Path) -> None:
    """SIGTERM while the mint runs under the mkdir lock: the trap releases it, so the next run proceeds."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    shutil.copy2(REPO / "scripts" / "codespace-env", tree / "scripts" / "codespace-env")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-term"))
    real = shutil.which("openssl")
    path = _stub_openssl(tmp_path, f'sleep 2\nexec "{real}" "$@"').replace(os.environ["PATH"], _no_flock_bin(tmp_path))
    env = {
        "PATH": path,
        "HOME": str(tmp_path),
        "CODESPACES": "true",
        "CODESPACE_NAME": "",
        "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev",
        "GITHUB_API_URL": "http://127.0.0.1:9",
        "TAP_CODESPACE_NAME_WAIT": "3",
        "TAP_CODESPACE_OWNER_WAIT": "0",
        "TAP_CODESPACE_IDENTITY": str(ident),
    }
    run = subprocess.Popen(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — running the committed script IS the test; fixed argv  # nosec B603  # noqa: S603
        ["bash", str(tree / "scripts" / "codespace-env"), "--output", str(tmp_path / "out.env"), "--force"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    lockdir = tree / ".codespace-secret-key.lock.d"
    deadline = time.monotonic() + 30
    while not list(lockdir.glob(f"holder.{run.pid}.*")) and run.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert list(lockdir.glob(f"holder.{run.pid}.*")), "the lock never appeared with the run's PID in it"
    run.terminate()
    _out, err = run.communicate(timeout=60)
    assert run.returncode != 0, err
    assert _lock_leftovers(tmp_path) == [], "the interrupted run left its lock behind"


@pytest.mark.spec("req-tap-bake-hosts-6")
@pytest.mark.parametrize("shape", ["directory", "symlink-to-directory", "dangling-symlink"])
def test_the_key_is_never_moved_onto_a_directory_or_symlink(tmp_path: Path, shape: str) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    key_file = tree / ".codespace-secret-key"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if shape == "directory":
        key_file.mkdir()
    elif shape == "symlink-to-directory":
        key_file.symlink_to(elsewhere)
    else:
        key_file.symlink_to(tmp_path / "missing")
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-mv"))
    proc = _derive(tmp_path, str(ident))
    assert proc.returncode != 0
    assert "symlink or not a regular file" in proc.stderr, proc.stderr
    assert list(elsewhere.iterdir()) == []
    if shape == "directory":
        assert list(key_file.iterdir()) == []
    assert not (tmp_path / "missing").exists()


@pytest.mark.spec("req-tap-bake-hosts-6")
@pytest.mark.parametrize("flock", [True, False], ids=["flock", "no-flock"])
def test_a_symlink_to_a_valid_key_is_refused_not_served(tmp_path: Path, flock: bool) -> None:
    """`[[ -f ]]` and `cat` follow a symlink: the path is refused before the key is ever read from it."""
    tree = tmp_path / "tree"
    tree.mkdir()
    target = tmp_path / "elsewhere-key"
    planted = "A" * 86
    target.write_text(planted + "\n")
    (tree / ".codespace-secret-key").symlink_to(target)
    ident = tmp_path / "identity.env"
    ident.write_text(_full("cs-link"))
    if flock:
        proc = _derive(tmp_path, str(ident))
    else:
        proc = _derive(tmp_path, str(ident), PATH=_no_flock_bin(tmp_path))
    assert proc.returncode != 0, proc.stdout
    assert "symlink or not a regular file" in proc.stderr, proc.stderr
    assert target.read_text() == planted + "\n"
    out = tmp_path / "out.env"
    assert not out.exists() or planted not in out.read_text()


def _lock_functions() -> str:
    """The script's key and lock functions alone, so a test can call them in an order it chooses."""
    text = (REPO / "scripts" / "codespace-env").read_text()
    return text[text.index("_valid_key() {") : text.index('secret_line=""\n')]


@pytest.mark.spec("req-tap-bake-hosts-6")
@pytest.mark.parametrize("observed", ["dead-holder", "same-pid-older-token", "no-holder"])
def test_breaking_a_stale_lock_never_breaks_one_retaken_in_between(tmp_path: Path, observed: str) -> None:
    """Two runs read the same stale lock; the first breaks it and a live run re-takes it; then the second
    breaks what it read. The live run's lock survives: the break removes only the entry it observed."""
    script = _lock_functions() + r"""
key_file="$TREE/.codespace-secret-key"
lockdir="$key_file.lock.d"
mkdir -p "$lockdir"
case "$OBSERVED" in
  dead-holder) : > "$lockdir/holder.$DEAD.aaaaaa" ;;
  same-pid-older-token) : > "$lockdir/holder.$$.aaaaaa" ;;
  no-holder) mkdir "$lockdir/$(basename "$key_file").lock.d.new.zzzzzz" ;;
esac
stale="$(_key_lock_observe)"
second_read="$(_key_lock_observe)"
[[ "$stale" == "$second_read" ]] || { echo "the two reads differ" >&2; exit 3; }
_key_lock_break "$stale" || { echo "the first break left the lock" >&2; exit 3; }
# A live run takes the lock before the second breaker acts on its stale read.
stage="$(mktemp -d "$lockdir.new.XXXXXX")"
: > "$stage/holder.$$.bbbbbb"
mv -- "$stage" "$lockdir"
if _key_lock_break "$stale"; then echo "BROKE"; else echo "HELD"; fi
ls -A "$lockdir"
"""
    tree = tmp_path / "tree"
    tree.mkdir()
    proc = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — the script's own functions, fixed argv  # nosec B603 B607  # noqa: S603
        ["bash", "-c", "set -euo pipefail\n" + script],
        env={"PATH": os.environ["PATH"], "TREE": str(tree), "DEAD": str(_dead_pid()), "OBSERVED": observed},
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    verdict, *left = proc.stdout.split()
    assert verdict == "HELD"
    assert len(left) == 1 and left[0].startswith("holder.") and left[0].endswith(".bbbbbb"), left
