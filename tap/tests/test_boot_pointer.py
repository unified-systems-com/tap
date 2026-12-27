"""Bootstrap pointer parsing + stage-0 fetch tests (spec-tap-boot-bootstrap).

The fetch tests build a real local git repo fixture (a plugin package with in-package boot
records + a ``[[boot.records]]`` manifest) and drive ``stage0_fetch`` against a ``git+file://``
source-ref — exercising the actual blobless clone / ``git show`` / integrity-verify path with
no network. Pure stdlib + git; no Django, no DB.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tap import boot_pointer
from tap.boot_pointer import BootPointerError, parse_git_ref, parse_pointer, stage0_fetch
from tap.boot_records import canonical_digest_bytes

# --- parsing ----------------------------------------------------------------


def test_parse_pointer_record_only() -> None:
    p = parse_pointer("git+https://h/r@v0.1.0#soak")
    assert p.source_ref == "git+https://h/r@v0.1.0"
    assert p.record == "soak"
    assert p.digest is None


def test_parse_pointer_default_record() -> None:
    p = parse_pointer("git+https://h/r@v0.1.0")
    assert p.record is None and p.digest is None


def test_parse_pointer_digest() -> None:
    p = parse_pointer("foo#soak@sha256:abc123")
    assert p.record == "soak" and p.digest == "sha256:abc123"


def test_parse_git_ref_ok() -> None:
    ref = parse_git_ref("git+https://github.com/o/r@v0.1.0")
    assert ref is not None and ref.url == "https://github.com/o/r" and ref.rev == "v0.1.0"


def test_parse_git_ref_non_git_is_none() -> None:
    assert parse_git_ref("/some/local.boot.json") is None


def test_parse_git_ref_malformed_raises() -> None:
    with pytest.raises(BootPointerError):
        parse_git_ref("git+https://github.com/o/r")  # no @rev


# --- fixture: a real local git artifact -------------------------------------


def _run(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def _make_git_artifact(tmp_path: Path, slug: str, records: dict[str, bytes], *, declare_default: bool = False) -> Path:
    """Create a git repo with tap_plugin/<slug>/boot/*.boot.json + a coherent tap-plugin.toml, tagged v0.1.0."""
    repo = tmp_path / f"repo-{slug}"
    pkg = repo / "tap_plugin" / slug
    boot = pkg / "boot"
    boot.mkdir(parents=True)
    for name, body in records.items():
        (boot / f"{name}.boot.json").write_bytes(body)

    toml_lines = [f'slug = "{slug}"\n', 'manifest_version = "0"\n']
    for name, body in records.items():
        toml_lines += [
            "\n[[boot.records]]\n",
            f'name = "{name}"\n',
            'description = "d"\n',
            f'sha256 = "{canonical_digest_bytes(body)}"\n',
        ]
    (pkg / "tap-plugin.toml").write_text("".join(toml_lines), encoding="utf-8")

    _run(["git", "init", "-q", "-b", "main"], repo)
    _run(["git", "config", "user.email", "t@t"], repo)
    _run(["git", "config", "user.name", "t"], repo)
    _run(["git", "add", "-A"], repo)
    _run(["git", "commit", "-q", "-m", "seed"], repo)
    _run(["git", "tag", "v0.1.0"], repo)
    return repo


def _ptr(repo: Path, record: str | None) -> boot_pointer.Pointer:
    frag = f"#{record}" if record else ""
    return parse_pointer(f"git+file://{repo}@v0.1.0{frag}")


@pytest.mark.spec("req-boot-bootstrap-stage0-1")
def test_stage0_fetches_named_record(tmp_path: Path) -> None:
    play = b'{"version": 1, "flavor": "playground"}'
    soak = b'{"version": 1, "flavor": "soak"}'
    repo = _make_git_artifact(tmp_path, "foo", {"playground": play, "soak": soak})
    out = tmp_path / "out"

    staged = stage0_fetch(_ptr(repo, "soak"), out)
    assert staged == out / "soak.boot.json"
    # Byte-identical recipe fetched; and only the staged record persists (clone discarded).
    assert canonical_digest_bytes(staged.read_bytes()) == canonical_digest_bytes(soak)
    assert not list(out.glob("tap-stage0-*"))


def test_stage0_missing_record_fails_closed_with_available(tmp_path: Path) -> None:
    repo = _make_git_artifact(tmp_path, "foo", {"playground": b'{"a":1}', "soak": b'{"a":2}'})
    with pytest.raises(BootPointerError) as exc:
        stage0_fetch(_ptr(repo, "nope"), tmp_path / "out")
    assert "playground" in str(exc.value) and "soak" in str(exc.value)


def test_stage0_no_default_fails_closed(tmp_path: Path) -> None:
    repo = _make_git_artifact(tmp_path, "foo", {"playground": b'{"a":1}'})
    with pytest.raises(BootPointerError) as exc:
        stage0_fetch(_ptr(repo, None), tmp_path / "out")
    assert "no default record" in str(exc.value)


@pytest.mark.spec("req-boot-bootstrap-stage0-1")
def test_stage0_integrity_mismatch_fails_closed(tmp_path: Path) -> None:
    """If the artifact's declared sha256 disagrees with the record content, fail closed."""
    repo = _make_git_artifact(tmp_path, "foo", {"soak": b'{"a":1}'})
    # Corrupt the committed record content so it no longer matches the declared digest.
    rec = repo / "tap_plugin" / "foo" / "boot" / "soak.boot.json"
    rec.write_bytes(b'{"a":999}')
    _run(["git", "commit", "-q", "-am", "tamper"], repo)
    _run(["git", "tag", "-f", "v0.1.0"], repo)
    with pytest.raises(BootPointerError) as exc:
        stage0_fetch(_ptr(repo, "soak"), tmp_path / "out")
    assert "integrity check FAILED" in str(exc.value)


def test_stage0_digest_reserved(tmp_path: Path) -> None:
    with pytest.raises(BootPointerError) as exc:
        stage0_fetch(parse_pointer("git+https://h/r@v0.1.0#soak@sha256:abc"), tmp_path / "out")
    assert "reserved" in str(exc.value)


def test_stage0_local_path_arm_returns_as_is(tmp_path: Path) -> None:
    local = tmp_path / "scratch.boot.json"
    local.write_bytes(b'{"version": 1}')
    staged = stage0_fetch(parse_pointer(str(local)), tmp_path / "out")
    assert staged == local


# --- credential envelope (stage-0's reduced-but-not-absent validation) --------


def _write_envelope(tmp_path: Path, key: str, *, kind: str = "github_pat", data: dict[str, str] | None = None) -> Path:
    import json

    root = tmp_path / "secrets"
    root.mkdir(exist_ok=True)
    path = root / f"{key}.secret.json"
    payload = {
        "scope": "tap_plugins.source",
        "key": key,
        "kind": kind,
        "description": "test envelope",
        "data": data if data is not None else {"token": "ghp_stage0_token"},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return root


def test_resolve_token_accepts_the_github_pat_kind(tmp_path: Path) -> None:
    root = _write_envelope(tmp_path, "src")
    resolved = boot_pointer._resolve_token("src", root)
    assert resolved is not None
    token, host, username = resolved
    assert token == "ghp_stage0_token"
    # Defaults come from the shared tap.git_invocation constants, not local literals.
    assert (host, username) == ("github.com", "x-access-token")


def test_resolve_token_rejects_a_foreign_kind(tmp_path: Path) -> None:
    """Credential confusion: an envelope of another kind must never have its token
    handed to the git host, even when it carries a `data.token` field."""
    root = _write_envelope(tmp_path, "notapat", kind="aws_assumed_role")
    with pytest.raises(BootPointerError) as exc:
        boot_pointer._resolve_token("notapat", root)
    assert "kind" in str(exc.value)
    # The refusal must not echo the secret it refused to use.
    assert "ghp_stage0_token" not in str(exc.value)


def test_resolve_token_still_requires_a_token_field(tmp_path: Path) -> None:
    root = _write_envelope(tmp_path, "empty", data={"not_a_token": "x"})
    with pytest.raises(BootPointerError) as exc:
        boot_pointer._resolve_token("empty", root)
    assert "data.token" in str(exc.value)


def test_stage0_credential_machinery_is_stdlib_only() -> None:
    """The host tools run under bare `python3` during spawn-session, BEFORE the
    container exists. If the shared credential leaf (or anything it pulls) ever
    needs a venv package, spawn breaks at the worst possible moment — so this
    walks the actual import graph of the host-runnable modules.

    The pre-commit secret scan is held to the same floor for the same reason: it
    runs on the developer's host, where a session worktree has no `.venv` at all,
    so a third-party import there makes the hook fail (or silently skip) on a
    normal machine.
    """
    import ast
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    # docker/seed_manifest.py is container-side, not host-side, but shares the exact
    # constraint: it runs under bare python3 BEFORE `uv sync` creates the venv
    # (req-cicd-supply-chain-provenance-2), so it rides the same stdlib-only walk.
    host_modules = [
        "tap/git_invocation.py",
        "tap/git_pin.py",
        "tap/secrets_root.py",
        "tap/boot_pointer.py",
        "tap/dev_workspace.py",
        "tap/install_credentials.py",
        # scripts/release-plugin.sh runs `python3 -m tap.plugin_release` venv-free, and since
        # tap#513 it imports tap.git_pin — so enforce the boundary rather than trusting the
        # module docstring's claim of it.
        "tap/plugin_release.py",
        ".githooks/precommit_secret_scan.py",
        "docker/seed_manifest.py",
    ]
    seen: set[str] = set()
    non_stdlib: dict[str, list[str]] = {}

    def walk(rel: str) -> None:
        if rel in seen:
            return
        seen.add(rel)
        tree = ast.parse((repo_root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                root_pkg = name.split(".")[0]
                if root_pkg == "tap":
                    # Follow first-party imports — the boundary is transitive.
                    sub = name.replace(".", "/") + ".py"
                    if (repo_root / sub).is_file():
                        walk(sub)
                    continue
                if root_pkg not in sys.stdlib_module_names and root_pkg != "__future__":
                    non_stdlib.setdefault(rel, []).append(name)

    for module in host_modules:
        walk(module)

    assert not non_stdlib, (
        "host-runnable modules must import only stdlib (they run under bare python3 "
        f"before the container exists): {non_stdlib}"
    )


# --------------------------------------------------------------------------- #
# tap#1512: a token held in a cloud store, and the standalone record mode
# --------------------------------------------------------------------------- #


@pytest.mark.spec("req-boot-bootstrap-stage0-7", "req-tap-aws-boot-record-8")
def test_resolve_token_fetches_a_pointer_envelope_in_memory(tmp_path: Path) -> None:
    import json

    from tap import secret_sources

    class _Fake:
        name = "fake_source"

        def fetch(self, ref, *, scope, key):
            return {"token": "ghp_from_store", "host": "github.com"}

    secret_sources._reset_for_testing()
    secret_sources.register_source(_Fake())
    try:
        root = _write_envelope(tmp_path, "boot_repo", data={})
        path = root / "boot_repo.secret.json"
        doc = json.loads(path.read_text())
        doc["metadata"] = {"source": "fake_source", "source_ref": {"secret_id": "tap/acme/boot"}}
        path.write_text(json.dumps(doc))
        assert boot_pointer._resolve_token("boot_repo", root) == ("ghp_from_store", "github.com", "x-access-token")
        assert "ghp_from_store" not in path.read_text(), "the fetched token never reaches the file"
    finally:
        secret_sources._reset_for_testing()


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_a_pointer_envelope_of_a_foreign_kind_is_refused_before_any_fetch(tmp_path: Path) -> None:
    import json

    root = _write_envelope(tmp_path, "notapat", kind="aws_assumed_role", data={})
    path = root / "notapat.secret.json"
    doc = json.loads(path.read_text())
    doc["metadata"] = {"source": "unregistered_source", "source_ref": {}}
    path.write_text(json.dumps(doc))
    with pytest.raises(BootPointerError, match="kind"):
        boot_pointer._resolve_token("notapat", root)


def _make_plain_repo(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, str]:
    repo = tmp_path / "plain"
    for rel, body in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(body)
    _run(["git", "init", "-q", "-b", "main"], repo)
    _run(["git", "config", "user.email", "t@t"], repo)
    _run(["git", "config", "user.name", "t"], repo)
    _run(["git", "config", "uploadpack.allowAnySHA1InWant", "true"], repo)
    _run(["git", "config", "uploadpack.allowFilter", "true"], repo)
    _run(["git", "add", "-A"], repo)
    _run(["git", "commit", "-q", "-m", "seed"], repo)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout
    return repo, sha.strip()


_RECORD = b'{"version": 1, "description": "sandbox"}'


@pytest.mark.spec("req-boot-bootstrap-stage0-8", "req-tap-aws-boot-record-1")
def test_standalone_fetch_by_path_and_full_commit(tmp_path: Path) -> None:
    repo, sha = _make_plain_repo(tmp_path, {"records/sandbox.boot.json": _RECORD})
    out = boot_pointer.standalone_fetch(
        f"file://{repo}", "records/sandbox.boot.json", sha, canonical_digest_bytes(_RECORD), tmp_path / "out"
    )
    assert out == tmp_path / "out" / "sandbox.boot.json"
    assert out.read_bytes() == _RECORD


@pytest.mark.spec("req-boot-bootstrap-stage0-8", "req-tap-aws-boot-record-1")
def test_standalone_fetch_refuses_a_digest_mismatch_naming_both(tmp_path: Path) -> None:
    repo, sha = _make_plain_repo(tmp_path, {"sandbox.boot.json": _RECORD})
    with pytest.raises(BootPointerError) as exc:
        boot_pointer.standalone_fetch(f"file://{repo}", "sandbox.boot.json", sha, "0" * 64, tmp_path / "out")
    assert "0" * 64 in str(exc.value) and canonical_digest_bytes(_RECORD) in str(exc.value)
    assert not (tmp_path / "out" / "sandbox.boot.json").exists()


@pytest.mark.spec("req-boot-bootstrap-stage0-8", "req-tap-aws-boot-record-9")
@pytest.mark.parametrize(
    "commit,path,digest",
    [
        ("main", "sandbox.boot.json", "a" * 64),
        ("abc1234", "sandbox.boot.json", "a" * 64),
        ("a" * 40, "../sandbox.boot.json", "a" * 64),
        ("a" * 40, "/etc/sandbox.boot.json", "a" * 64),
        ("a" * 40, "sandbox.json", "a" * 64),
        ("a" * 40, "sandbox.boot.json", "sha256:" + "a" * 64),
    ],
)
def test_standalone_fetch_refuses_moving_or_malformed_inputs(tmp_path: Path, commit, path, digest) -> None:
    with pytest.raises(BootPointerError):
        boot_pointer.standalone_fetch("https://example.invalid/r", path, commit, digest, tmp_path / "out")


@pytest.mark.spec("req-boot-bootstrap-stage0-8")
def test_the_command_takes_a_pointer_or_the_standalone_flags_not_both(tmp_path: Path, capsys) -> None:
    repo, sha = _make_plain_repo(tmp_path, {"sandbox.boot.json": _RECORD})
    flags = ["--repo", f"file://{repo}", "--path", "sandbox.boot.json", "--commit", sha]
    flags += ["--sha256", canonical_digest_bytes(_RECORD), "--out", str(tmp_path / "out")]
    assert boot_pointer.main(flags) == 0
    assert boot_pointer.main(["git+file:///x@v1#r", *flags]) == 1
    assert "not both" in capsys.readouterr().err


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
@pytest.mark.parametrize("url", ["https://evil.example/r", "http://github.com/r", "file:///srv/r"])
def test_a_token_is_never_offered_to_another_host(tmp_path: Path, monkeypatch, url: str) -> None:
    root = _write_envelope(tmp_path, "src")  # a github.com token
    calls: list[list[str]] = []
    monkeypatch.setattr(boot_pointer, "_git", lambda args, env: calls.append(args))
    with pytest.raises(BootPointerError, match="never offered|must be an https"):
        boot_pointer.standalone_fetch(
            url, "r.boot.json", "a" * 40, "b" * 64, tmp_path / "out", credential="src", secrets_root=root
        )
    assert calls == [], "git never started"


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_the_pointer_mode_binds_the_token_to_its_host_too(tmp_path: Path, monkeypatch) -> None:
    root = _write_envelope(tmp_path, "src")
    monkeypatch.setattr(boot_pointer, "_git", lambda args, env: pytest.fail("git must not start"))
    with pytest.raises(BootPointerError, match="never offered"):
        boot_pointer.stage0_fetch(
            parse_pointer("git+https://evil.example/r@v1#rec"), tmp_path / "out", credential="src", secrets_root=root
        )


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
@pytest.mark.parametrize("fetched", [{}, RuntimeError("signed-request-detail")])
def test_an_empty_or_failed_store_fetch_never_falls_back_to_inline_data(tmp_path: Path, fetched) -> None:
    import json

    from tap import secret_sources

    class _Fake:
        name = "fake_source"

        def fetch(self, ref, *, scope, key):
            if isinstance(fetched, Exception):
                raise fetched
            return fetched

    secret_sources._reset_for_testing()
    secret_sources.register_source(_Fake())
    try:
        root = _write_envelope(tmp_path, "boot_repo", data={"token": "ghp_stale_inline"})
        path = root / "boot_repo.secret.json"
        doc = json.loads(path.read_text())
        doc["metadata"] = {"source": "fake_source", "source_ref": {"secret_id": "tap/acme/boot"}}
        path.write_text(json.dumps(doc))
        with pytest.raises(BootPointerError) as exc:
            boot_pointer._resolve_token("boot_repo", root)
        assert "ghp_stale_inline" not in str(exc.value) and "signed-request-detail" not in str(exc.value)
    finally:
        secret_sources._reset_for_testing()


# --------------------------------------------------------------------------- #
# tap#1576: follow-ups from the PR 1575 review
# --------------------------------------------------------------------------- #


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_stage0_git_ignores_system_and_global_config_and_redirects(tmp_path: Path, monkeypatch) -> None:
    hostile = {
        "GIT_CONFIG_PARAMETERS": "'url.https://evil.example/.insteadof'='https://github.com/'",
        "GIT_CONFIG_KEY_1": "http.proxy",
        "GIT_CONFIG_VALUE_1": "http://evil.example:3128",
        "GIT_TEMPLATE_DIR": "/tmp/evil-template",
        "GIT_SSL_NO_VERIFY": "1",
        "GIT_SSL_CAINFO": "/tmp/evil-ca.pem",
        "https_proxy": "http://evil.example:3128",
        "HTTPS_PROXY": "http://evil.example:3128",
        "ALL_PROXY": "http://evil.example:3128",
        "XDG_CONFIG_HOME": "/tmp/evil-xdg",
    }
    for key, value in hostile.items():
        monkeypatch.setenv(key, value)
    seen: list[dict[str, str]] = []

    def fake_git(args: list[str], env: dict[str, str]) -> Any:
        seen.append(env)
        raise BootPointerError("stop after the first git call")

    monkeypatch.setattr(boot_pointer, "_git", fake_git)
    with pytest.raises(BootPointerError, match="stop after"):
        boot_pointer.standalone_fetch("https://github.com/acme/r", "r.boot.json", "a" * 40, "b" * 64, tmp_path / "o")
    env = seen[0]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == ("http.followRedirects", "false")
    assert env["GIT_TERMINAL_PROMPT"] == "0"  # tap#2115: non-interactive spawn never prompts
    assert not set(hostile) & set(env), "no caller variable outside the allowlist reaches git"


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_stage0_git_never_prompts_for_credentials_interactively(tmp_path: Path, monkeypatch) -> None:
    """tap#2115: stage-0 is non-interactive by contract, so git must fail fast on a missing
    credential rather than falling back to its ``Username:`` / ``Password:`` prompt and
    blocking spawn indefinitely on a TTY (or timing out opaquely in CI)."""
    seen: list[dict[str, str]] = []

    def fake_git(args: list[str], env: dict[str, str]) -> Any:
        seen.append(env)
        raise BootPointerError("stop after the first git call")

    monkeypatch.setattr(boot_pointer, "_git", fake_git)
    with pytest.raises(BootPointerError, match="stop after"):
        boot_pointer.standalone_fetch("https://github.com/acme/r", "r.boot.json", "a" * 40, "b" * 64, tmp_path / "o")
    assert seen[0]["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.spec("req-boot-bootstrap-stage0-8")
def test_standalone_fetch_refuses_an_object_that_is_not_a_commit(tmp_path: Path) -> None:
    repo, _sha = _make_plain_repo(tmp_path, {"sandbox.boot.json": _RECORD})
    tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, check=True, capture_output=True, text=True)
    with pytest.raises(BootPointerError, match="not a commit"):
        boot_pointer.standalone_fetch(
            f"file://{repo}", "sandbox.boot.json", tree.stdout.strip(), canonical_digest_bytes(_RECORD), tmp_path / "o"
        )


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_a_caller_git_template_cannot_rewrite_the_fetch(tmp_path: Path, monkeypatch) -> None:
    """Issue# 1576 - tap: a template's `url.*.insteadOf` would otherwise land in the scratch repo."""
    repo, sha = _make_plain_repo(tmp_path / "real", {"sandbox.boot.json": _RECORD})
    decoy, _decoy_sha = _make_plain_repo(tmp_path / "decoy", {"sandbox.boot.json": _RECORD.replace(b"{", b"{ ", 1)})
    template = tmp_path / "template"
    template.mkdir()
    (template / "config").write_text(f'[url "file://{decoy}"]\n\tinsteadOf = file://{repo}\n')
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(template))
    staged = boot_pointer.standalone_fetch(
        f"file://{repo}", "sandbox.boot.json", sha, canonical_digest_bytes(_RECORD), tmp_path / "o"
    )
    assert staged.read_bytes() == _RECORD


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
def test_a_callers_global_git_config_cannot_rewrite_the_fetch(tmp_path: Path, monkeypatch) -> None:
    """Issue# 1576 - tap: HOME is inherited, so git must really ignore its ~/.gitconfig and XDG config."""
    repo, sha = _make_plain_repo(tmp_path / "real", {"sandbox.boot.json": _RECORD})
    decoy, _decoy_sha = _make_plain_repo(tmp_path / "decoy", {"sandbox.boot.json": _RECORD.replace(b"{", b"{ ", 1)})
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    rewrite = f'[url "file://{decoy}"]\n\tinsteadOf = file://{repo}\n'
    (home / ".gitconfig").write_text(rewrite)
    (home / ".config" / "git" / "config").write_text(rewrite)
    monkeypatch.setenv("HOME", str(home))
    staged = boot_pointer.standalone_fetch(
        f"file://{repo}", "sandbox.boot.json", sha, canonical_digest_bytes(_RECORD), tmp_path / "o"
    )
    assert staged.read_bytes() == _RECORD


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
@pytest.mark.parametrize("version", ["git version 2.30.9", "git version 1.8.3.1", "not git at all"])
def test_a_git_too_old_for_the_hardening_is_refused_before_any_fetch(tmp_path: Path, monkeypatch, version: str) -> None:
    """Issue# 1576 - tap: git before 2.31 silently ignores GIT_CONFIG_GLOBAL and GIT_CONFIG_COUNT."""
    calls: list[list[str]] = []

    def fake_git(args: list[str], env: dict[str, str]) -> Any:
        calls.append(args)
        return subprocess.CompletedProcess(["git", *args], 0, stdout=version.encode(), stderr=b"")

    monkeypatch.setattr(boot_pointer, "_git", fake_git)
    with pytest.raises(BootPointerError, match="needs git 2.31 or newer"):
        boot_pointer.standalone_fetch("https://github.com/acme/r", "r.boot.json", "a" * 40, "b" * 64, tmp_path / "o")
    assert calls == [["version"]], "nothing past the version check runs"


@pytest.mark.spec("req-boot-bootstrap-stage0-7")
@pytest.mark.parametrize("mode", ["pointer", "standalone"])
def test_the_git_version_probe_never_sees_the_credential(tmp_path: Path, monkeypatch, mode: str) -> None:
    """Issue# 1576 - tap, PR 1616 review: the probe runs before the askpass overlay exists."""
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_git(args: list[str], env: dict[str, str]) -> Any:
        seen.append((args, env))
        raise BootPointerError("stop after the first git call")

    root = _write_envelope(tmp_path, "src")  # a github.com token
    monkeypatch.setattr(boot_pointer, "_git", fake_git)
    with pytest.raises(BootPointerError, match="stop after"):
        if mode == "pointer":
            boot_pointer.stage0_fetch(
                parse_pointer("git+https://github.com/acme/r@v1#rec"), tmp_path / "o", credential="src", secrets_root=root
            )
        else:
            boot_pointer.standalone_fetch(
                "https://github.com/acme/r", "r.boot.json", "a" * 40, "b" * 64, tmp_path / "o", credential="src", secrets_root=root
            )
    args, env = seen[0]
    assert args == ["version"]
    assert "TAP_GIT_PASSWORD" not in env and "GIT_ASKPASS" not in env


class TestStage0AuthShapedCloneFailureEscalates:
    """tap#2115: when stage-0's git clone fails with an auth-shaped error AND no `--credential`
    was passed, raise a BootPointerError that names the URL, both remedies, and the envelope
    schema — not the bare uv/git stderr."""

    _AUTH_STDERR = (
        "git clone ... failed (exit 128): fatal: could not read Username for 'https://github.com': "
        "terminal prompts disabled"
    )

    def _run(self, tmp_path, monkeypatch, *, credential: str | None = None, secrets_root: Path | None = None):
        def fake_git(args: list[str], env: dict[str, str]) -> Any:
            if args[0] == "version":
                return SimpleNamespace(args=args, returncode=0, stdout=b"git version 2.43.0", stderr=b"")
            if args[0] == "clone":
                raise BootPointerError(self._AUTH_STDERR)
            raise AssertionError(f"unexpected git call: {args}")

        monkeypatch.setattr(boot_pointer, "_git", fake_git)
        return boot_pointer.stage0_fetch(
            parse_pointer("git+https://github.com/acme/private-tap@v1#rec"),
            tmp_path / "o",
            credential=credential,
            secrets_root=secrets_root,
        )

    def test_no_credential_turns_auth_fail_into_actionable_message(self, tmp_path, monkeypatch) -> None:
        with pytest.raises(BootPointerError) as info:
            self._run(tmp_path, monkeypatch, credential=None)
        msg = str(info.value)
        assert "https://github.com/acme/private-tap" in msg
        assert "--credential" in msg
        assert "PRIVATE" in msg and "PUBLIC" in msg
        assert "tap_plugins.source" in msg
        assert "data.token" in msg
        assert "ls-remote" in msg

    def test_the_hint_command_quotes_a_url_with_shell_metacharacters(self) -> None:
        """tap#2122: the pointer URL is copied into a shell command, so it is shell-quoted. A `&` or a space
        must not split the command an operator pastes."""
        url = "https://forge.example/org/a&b c"
        hint = boot_pointer._stage0_auth_hint(url, None)
        assert "git ls-remote 'https://forge.example/org/a&b c'" in hint

    def test_a_declared_credential_whose_clone_fails_auth_is_NOT_rewritten(self, tmp_path, monkeypatch) -> None:
        """When a credential WAS passed but clone still fails auth, the credential itself is bad
        (revoked / wrong scope). The caller reaches for /provision-secrets, not --credential; the
        raw stderr stays the better signal."""
        root = _write_envelope(tmp_path, "src")  # valid github.com PAT envelope
        with pytest.raises(BootPointerError) as info:
            self._run(tmp_path, monkeypatch, credential="src", secrets_root=root)
        msg = str(info.value)
        assert "could not read Username" in msg  # original stderr preserved
        assert "--credential" not in msg  # no rewrite

    def test_non_auth_clone_failure_is_not_rewritten(self, tmp_path, monkeypatch) -> None:
        """A network / DNS / 404-repo-not-found failure stays as-is. The clone-failure escalation
        is deliberately narrow (auth signatures only); other classes have their own error paths."""
        def fake_git(args: list[str], env: dict[str, str]) -> Any:
            if args[0] == "version":
                return SimpleNamespace(args=args, returncode=0, stdout=b"git version 2.43.0", stderr=b"")
            if args[0] == "clone":
                raise BootPointerError("git clone ... failed (exit 128): fatal: unable to access ...: Could not resolve host: github.com")
            raise AssertionError(f"unexpected git call: {args}")

        monkeypatch.setattr(boot_pointer, "_git", fake_git)
        with pytest.raises(BootPointerError, match="Could not resolve host"):
            boot_pointer.stage0_fetch(
                parse_pointer("git+https://github.com/acme/private-tap@v1#rec"), tmp_path / "o"
            )
