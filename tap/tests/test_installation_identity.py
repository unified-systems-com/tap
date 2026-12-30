"""The boot record declares the installation's identity (req-tap-bake-identity-declared, tap#1731).

Spec: `specs/spec-tap-baked-instance.md` (Identity Is Declared By The Record) and
`specs/spec-tap-boot-v0.md` (the `identity` section). The initializer's half, the grid-id guard, is in
`tap/tests/test_initialize.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tap import installation_identity as ii
from tap.installation_secret import resolve_secret_key
from tap.jsonfiles import JsonFileError, validate_json

REPO = Path(__file__).resolve().parents[2]
SCHEMA = REPO / "tap_boot" / "schemas" / "boot.schema.json"
NAMED = "019af0c2-6b1e-7c3d-9e4f-0a1b2c3d4e5f"
POINTER_REF = "tap.installation:secret_key"
_LEAK_CANARY = "canary-value-that-must-never-be-printed-0123456789abcdefghijklmnopqrstuvwxyz"


def _entry(kind: str = ii.SECRET_KEY_KIND) -> dict[str, Any]:
    return {
        "scope": "tap.installation",
        "key": "secret_key",
        "kind": kind,
        "note": "The installation's Django signing key.",
        "source": "aws_secrets_manager",
        "secret_id": "tap-ami-x1/secret-key",
    }


def _record(identity: Any = None, *, secrets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"version": 1, "install": {"offline": False}}
    if identity is not None:
        record["identity"] = identity
    if secrets is not None:
        record["secrets"] = secrets
    return record


@pytest.fixture
def boot_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository root of our own, so the records under test live in `<root>/boot/`."""
    (tmp_path / "boot").mkdir()
    monkeypatch.setattr(ii, "REPO_ROOT", tmp_path)
    return tmp_path / "boot"


def _write(boot_dir: Path, profile_id: str, record: dict[str, Any]) -> None:
    (boot_dir / f"{profile_id}.boot.json").write_text(json.dumps(record))


# =============================================================================
# The declaration
# =============================================================================


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_a_record_without_the_block_fails_loudly() -> None:
    with pytest.raises(ii.IdentityError, match="declares no identity block"):
        ii.parse_declaration(_record(), "acme")


@pytest.mark.spec("req-tap-bake-identity-declared-1")
@pytest.mark.parametrize(
    ("identity", "match"),
    [
        ({"grid_id": "mint"}, "no secret_key"),
        ({"secret_key": "mint"}, "no grid_id"),
        ({"grid_id": "mint", "secret_key": "mint", "extra": 1}, "unknown field"),
        ({"grid_id": "MINT", "secret_key": "mint"}, "identity.grid_id"),
        ({"grid_id": "0b6f1c2e-7c1d-4a5b-8c9d-0e1f2a3b4c5d", "secret_key": "mint"}, "identity.grid_id"),  # a UUIDv4
        ({"grid_id": NAMED.upper(), "secret_key": "mint"}, "identity.grid_id"),  # not canonical
        ({"grid_id": "mint", "secret_key": "random"}, "identity.secret_key"),
        ({"grid_id": "mint", "secret_key": {"secret": "no-colon"}}, "not a <scope>:<key>"),
        ({"grid_id": "mint", "secret_key": {"secret": POINTER_REF, "also": 1}}, "identity.secret_key"),
        ("mint", "must be an object"),
        ({"grid_id": "mint", "secret_key": "mint", "note": 7}, "identity.note must be a string"),  # as the schema says
    ],
)  # fmt: skip
def test_a_malformed_declaration_is_refused(identity: Any, match: str) -> None:
    with pytest.raises(ii.IdentityError, match=match):
        ii.parse_declaration(_record(identity, secrets=[_entry()]), "acme")


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_pointer_must_name_a_secrets_entry_of_the_key_kind() -> None:
    pointer = {"grid_id": "mint", "secret_key": {"secret": POINTER_REF}}
    with pytest.raises(ii.IdentityError, match="declares no such entry"):
        ii.parse_declaration(_record(pointer, secrets=[]), "acme")
    with pytest.raises(ii.IdentityError, match="of kind 'github_pat'"):
        ii.parse_declaration(_record(pointer, secrets=[_entry("github_pat")]), "acme")
    declared = ii.parse_declaration(_record(pointer, secrets=[_entry()]), "acme")
    assert (declared.key_source, declared.secret_ref) == (ii.POINTER, POINTER_REF)


@pytest.mark.spec("req-tap-bake-identity-declared")
@pytest.mark.parametrize(
    ("grid_id", "secret_key", "mode", "initializer"),
    [
        ("environment", "environment", "environment", False),
        ("mint", "environment", "mint", True),
        ("environment", "mint", "environment", True),
        (NAMED, "environment", "named", True),
        ("mint", {"secret": POINTER_REF}, "mint", True),
        ("environment", {"secret": POINTER_REF}, "environment", True),
    ],
)  # fmt: skip
def test_the_initializer_runs_for_anything_but_the_environment(
    grid_id: str, secret_key: Any, mode: str, initializer: bool
) -> None:
    declared = ii.parse_declaration(_record({"grid_id": grid_id, "secret_key": secret_key}, secrets=[_entry()]), "acme")
    assert declared.grid_mode == mode and declared.needs_initializer is initializer


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_the_schema_requires_the_block_and_describes_its_shape(tmp_path: Path) -> None:
    def check(record: dict[str, Any]) -> None:
        path = tmp_path / "r.boot.json"
        path.write_text(json.dumps(record))
        validate_json(record, SCHEMA, source=path)

    with pytest.raises(JsonFileError, match="identity"):
        check(_record())
    for identity in (
        {"grid_id": "mint", "secret_key": "mint"},
        {"grid_id": NAMED, "secret_key": {"secret": POINTER_REF}},
        {"grid_id": "environment", "secret_key": "environment", "note": "dev"},
    ):
        check(_record(identity))
    for bad in (
        {"grid_id": "mint"},
        {"grid_id": NAMED.upper(), "secret_key": "mint"},
        {"grid_id": "mint", "secret_key": {"secret": "x"}},
        {"grid_id": "mint", "secret_key": "mint", "owner_password": "mint"},  # role passwords are never declared
    ):
        with pytest.raises(JsonFileError):
            check(_record(bad))
    described = json.loads(SCHEMA.read_text())["properties"]["identity"]
    text = json.dumps(described)
    for phrase in (
        "never inferred",
        "always mints the database role passwords",
        "naming both ids",
        "each other's sessions",
    ):
        assert phrase in text, phrase


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_every_shipped_record_declares_its_identity() -> None:
    records = sorted((REPO / "boot").glob("*.boot.json"))
    assert records
    for path in records:
        declared = ii.read_declaration(path.name.removesuffix(".boot.json"))
        if json.loads(path.read_text()).get("profile_kind") == "dev_local":
            assert not declared.needs_initializer, f"{path.name}: development and CI take it from the environment"


# =============================================================================
# The entrypoint's reader
# =============================================================================


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_the_entrypoint_reads_the_declaration_with_the_system_interpreter() -> None:
    """Before any venv exists: the image's /usr/bin/python3, stdlib only, the profile from the environment."""
    python = shutil.which("python3", path="/usr/bin") or sys.executable
    env = {"PATH": os.environ.get("PATH", ""), "TAP_BOOT_PROFILE": "core_dev"}
    # A fixed argv: the interpreter and a module name. The record comes from the environment, never an argument.
    out = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv, no shell  # nosec B603  # noqa: S603
        [python, "-s", "-m", "tap.installation_identity"], capture_output=True, text=True, env=env, cwd=REPO
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "no environment environment"
    env["TAP_BOOT_PROFILE"] = "operator_sso"
    out = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — fixed argv, no shell  # nosec B603  # noqa: S603
        [python, "-s", "-m", "tap.installation_identity"], capture_output=True, text=True, env=env, cwd=REPO
    )
    assert out.stdout.strip() == "yes mint mint"


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_a_record_without_the_block_stops_the_entrypoint(
    boot_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(boot_dir, "acme", _record())
    monkeypatch.setenv("TAP_BOOT_PROFILE", "acme")
    assert ii.main() == 1
    captured = capsys.readouterr()
    assert (
        captured.out == "" and "TAP-ABORT: identity:" in captured.err and "declares no identity block" in captured.err
    )
    text = (REPO / "docker" / "entrypoint.sh").read_text()
    assert 'emit_abort identity "boot record ${BOOT_PROFILE_ID} declares no usable identity' in text
    for profile_id in ("../etc/passwd", "a/b", ""):
        monkeypatch.setenv("TAP_BOOT_PROFILE", profile_id)
        assert ii.main() == 1


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_the_entrypoint_runs_the_initializer_on_the_declaration_not_the_image() -> None:
    text = (REPO / "docker" / "entrypoint.sh").read_text()
    block = text[text.index("# Initializer (req-tap-bake-initializer") : text.index("# Pre-boot stage")]
    assert 'if [[ "${TAP_IDENTITY_INITIALIZER}" == "yes" ]]; then' in block
    assert "TAP_PRODUCT_IMAGE" not in block, "the image type no longer decides"
    assert "but TAP_INSTALLATION_DIR is not set" in block
    # After the development image's sync made the venv the initializer runs in, before pre-boot.
    assert (
        text.index("uv sync --all-packages 2>")
        < text.index("python -m tap.initialize run")
        < text.index("python -m tap.preboot --profile")
    )


# =============================================================================
# Settings: each value from where the record says it lives
# =============================================================================


def _settings(environ: dict[str, str]) -> ii.SettingsIdentity:
    return ii.settings_identity(environ, resolve_secret_key=resolve_secret_key)


def _store(root: Path, **values: Any) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = {"schema": ii.STATE_SCHEMA, "status": "active", "owner_password": "o", "search_password": "s", **values}
    (root / ii.IDENTITY_FILE).write_text(json.dumps(record))


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_with_no_record_named_both_come_from_the_environment() -> None:
    got = _settings({"SECRET_KEY": " k ", "TAP_GRID_ID": NAMED})
    assert (got.secret_key, got.grid_id) == ("k", NAMED)


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_environment_reads_the_environment(boot_dir: Path) -> None:
    _write(boot_dir, "dev", _record({"grid_id": "environment", "secret_key": "environment"}))
    got = _settings({"TAP_BOOT_PROFILE": "dev", "SECRET_KEY": "k", "TAP_GRID_ID": NAMED})
    assert (got.secret_key, got.grid_id) == ("k", NAMED)


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_mint_reads_the_installation_volume_not_the_environment(boot_dir: Path, tmp_path: Path) -> None:
    """A process beside the server (`docker exec`) has compose's environment; it must sign with the kept key."""
    _write(boot_dir, "box", _record({"grid_id": "mint", "secret_key": "mint"}))
    _store(tmp_path / "installation", grid_id=NAMED, secret_key=_LEAK_CANARY)
    environ = {
        "TAP_BOOT_PROFILE": "box",
        "TAP_INSTALLATION_DIR": str(tmp_path / "installation"),
        "SECRET_KEY": "dev-secret-key-change-me",
        "TAP_GRID_ID": "019c2a9a-cfdb-768e-82c5-7a037556064d",
    }
    got = _settings(environ)
    assert (got.secret_key, got.grid_id) == (_LEAK_CANARY, NAMED)
    assert _LEAK_CANARY not in repr(got)


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_mint_before_activation_is_refused(boot_dir: Path, tmp_path: Path) -> None:
    _write(boot_dir, "box", _record({"grid_id": "mint", "secret_key": "environment"}))
    with pytest.raises(ii.IdentityError, match="TAP_INSTALLATION_DIR"):
        _settings({"TAP_BOOT_PROFILE": "box", "SECRET_KEY": "k"})
    (tmp_path / "empty").mkdir()
    with pytest.raises(ii.IdentityError, match="has not activated"):
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": str(tmp_path / "empty")})


def _installed(tmp_path: Path) -> str:
    """An activated installation volume, for a record whose declaration runs the initializer."""
    _store(tmp_path / "installation", grid_id=NAMED, secret_key=_LEAK_CANARY)
    return str(tmp_path / "installation")


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_a_named_grid_id_is_the_declared_one(boot_dir: Path, tmp_path: Path) -> None:
    _write(boot_dir, "box", _record({"grid_id": NAMED, "secret_key": "environment"}))
    got = _settings(
        {"TAP_BOOT_PROFILE": "box", "SECRET_KEY": "k", "TAP_GRID_ID": "x", "TAP_INSTALLATION_DIR": _installed(tmp_path)}
    )
    assert got.grid_id == NAMED


OTHER = "019af0c2-6b1e-7c3d-9e4f-ffffffffffff"


@pytest.mark.spec("req-tap-bake-identity-declared-3")
@pytest.mark.parametrize(
    ("grid_id", "environ"),
    [
        (OTHER, {}),  # a named id the volume contradicts
        ("environment", {"TAP_GRID_ID": OTHER}),  # the environment's id, adopted like a name
    ],
)  # fmt: skip
def test_settings_refuses_a_grid_id_the_volume_contradicts(
    grid_id: str, environ: dict[str, str], boot_dir: Path, tmp_path: Path
) -> None:
    """A `docker exec` never runs the initializer: settings refuses the same mismatch it refuses, naming both."""
    _write(boot_dir, "box", _record({"grid_id": grid_id, "secret_key": "mint"}))
    with pytest.raises(ii.IdentityError, match="installation volume carries grid id") as err:
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path), **environ})
    assert OTHER in str(err.value) and NAMED in str(err.value) and _LEAK_CANARY not in str(err.value)
    if grid_id == "environment":  # the environment naming the volume's own id is adopted
        got = _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path), "TAP_GRID_ID": NAMED})
        assert got.grid_id == NAMED


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_a_named_record_without_the_block_fails_at_settings(boot_dir: Path) -> None:
    _write(boot_dir, "box", _record())
    with pytest.raises(ii.IdentityError, match="declares no identity block"):
        _settings({"TAP_BOOT_PROFILE": "box", "SECRET_KEY": "k"})


def _envelope(
    root: Path,
    *,
    kind: str = ii.SECRET_KEY_KIND,
    data: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    (root / "tap.installation").mkdir(parents=True, exist_ok=True)
    envelope: dict[str, Any] = {
        "scope": "tap.installation",
        "key": "secret_key",
        "kind": kind,
        "description": "test",
        "data": {"secret_key": _LEAK_CANARY} if data is None else data,
    }
    if metadata is not None:
        envelope["metadata"] = metadata
    (root / "tap.installation" / "secret_key.secret.json").write_text(json.dumps(envelope))


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_pointer_resolves_into_memory(boot_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(
        boot_dir,
        "box",
        _record({"grid_id": NAMED, "secret_key": {"secret": POINTER_REF}}, secrets=[{**_entry(), "source": "disk"}]),
    )
    secrets_root = tmp_path / "secrets"
    _envelope(secrets_root)
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(secrets_root))
    got = _settings(
        {"TAP_BOOT_PROFILE": "box", "SECRET_KEY": "dev", "TAP_INSTALLATION_DIR": _installed(tmp_path / "v")}
    )
    assert got.secret_key == _LEAK_CANARY and _LEAK_CANARY not in repr(got)


@pytest.mark.spec("req-tap-bake-identity-declared-2")
@pytest.mark.parametrize(
    ("kind", "data", "match"),
    [
        ("github_pat", None, "expected 'django_secret_key'"),
        (ii.SECRET_KEY_KIND, {"secret_key": ""}, "holds no non-empty"),
        (ii.SECRET_KEY_KIND, {"value": "x"}, "holds no non-empty"),
    ],
)  # fmt: skip
def test_a_pointer_that_does_not_hold_a_key_is_refused_without_a_value(
    kind: str, data: dict[str, Any] | None, match: str, boot_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(
        boot_dir,
        "box",
        _record(
            {"grid_id": "environment", "secret_key": {"secret": POINTER_REF}}, secrets=[{**_entry(), "source": "disk"}]
        ),
    )
    _envelope(tmp_path / "secrets", kind=kind, data=data)
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(tmp_path / "secrets"))
    with pytest.raises(ii.IdentityError, match=match) as err:
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path / "v")})
    assert _LEAK_CANARY not in str(err.value)


@pytest.mark.spec("req-tap-bake-identity-declared-2")
@pytest.mark.parametrize(
    ("entry", "metadata", "match"),
    [
        # The record says Secrets Manager; a hand-made disk envelope of the same scope:key is not it.
        (_entry(), None, "declared with source 'aws_secrets_manager', but its envelope names source 'disk'"),
        ({**_entry(), "source": "disk"}, {"source": "aws_secrets_manager", "source_ref": {"secret_id": "x"}},
         "declared with source 'disk'"),
        (_entry(), {"source": "aws_secrets_manager", "source_ref": {"secret_id": "tap-ami-x1/another"}},
         "declared as secret_id 'tap-ami-x1/secret-key'"),
    ],
)  # fmt: skip
def test_a_pointer_whose_envelope_names_another_source_is_refused(
    entry: dict[str, Any],
    metadata: dict[str, Any] | None,
    match: str,
    boot_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The envelope found by scope:key must come from where the record's entry says, checked before any fetch."""
    _write(boot_dir, "box", _record({"grid_id": "mint", "secret_key": {"secret": POINTER_REF}}, secrets=[entry]))
    _envelope(tmp_path / "secrets", metadata=metadata)
    monkeypatch.setenv("TAP_SECRETS_ROOT", str(tmp_path / "secrets"))

    def no_fetch(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a mismatched envelope is refused before its value is fetched")

    monkeypatch.setattr("tap.secret_sources.resolve_sourced_data", no_fetch)
    with pytest.raises(ii.IdentityError, match=match) as err:
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path / "v")})
    assert _LEAK_CANARY not in str(err.value)


def test_a_deprecated_required_secrets_entry_without_a_source_is_read_as_disk() -> None:
    entry = {k: v for k, v in _entry().items() if k not in ("source", "secret_id")}
    record = {
        "version": 1,
        "identity": {"grid_id": "mint", "secret_key": {"secret": POINTER_REF}},
        "required_secrets": [entry],
    }
    declared = ii.parse_declaration(record, "acme")
    assert (declared.secret_source, declared.secret_id) == ("disk", "")


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_pointer_with_no_secrets_root_is_refused(
    boot_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(
        boot_dir,
        "box",
        _record({"grid_id": "environment", "secret_key": {"secret": POINTER_REF}}, secrets=[_entry()]),
    )
    monkeypatch.delenv("TAP_SECRETS_ROOT", raising=False)
    with pytest.raises(ii.IdentityError, match="TAP_SECRETS_ROOT is not set"):
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path / "v")})


@pytest.mark.spec("req-tap-bake-identity-declared-3")
def test_environment_under_the_initializer_must_be_a_uuid7() -> None:
    declared = ii.parse_declaration(_record({"grid_id": "environment", "secret_key": "mint"}), "x")
    assert ii.declared_grid_id(declared, {"TAP_GRID_ID": NAMED}) == NAMED
    with pytest.raises(ii.IdentityError, match="not a UUIDv7"):
        ii.declared_grid_id(declared, {"TAP_GRID_ID": "not-a-uuid"})
    minted = ii.parse_declaration(_record({"grid_id": "mint", "secret_key": "mint"}), "x")
    assert ii.declared_grid_id(minted, {"TAP_GRID_ID": NAMED}) is None


@pytest.mark.spec("req-tap-bake-identity-declared")
def test_a_kept_installation_gives_settings_its_role_passwords(boot_dir: Path, tmp_path: Path) -> None:
    """The owning role was re-keyed away from the bootstrap password: a `docker exec` must still connect."""
    _write(boot_dir, "box", _record({"grid_id": "mint", "secret_key": "mint"}))
    got = _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": _installed(tmp_path)})
    assert (got.owner_password, got.search_password) == ("o", "s") and "o" not in repr(got).split("source")[0]
    _write(boot_dir, "dev", _record({"grid_id": "environment", "secret_key": "environment"}))
    got = _settings({"TAP_BOOT_PROFILE": "dev", "SECRET_KEY": "k"})
    assert (got.owner_password, got.search_password) == ("", ""), "the environment road keeps DATABASE_URL as given"
    _store(tmp_path / "bare", grid_id=NAMED, secret_key="k", owner_password="", search_password="")
    with pytest.raises(ii.IdentityError, match="no database role passwords"):
        _settings({"TAP_BOOT_PROFILE": "box", "TAP_INSTALLATION_DIR": str(tmp_path / "bare")})


def test_the_database_url_takes_the_kept_password_and_nothing_else() -> None:
    url = "postgres://tap:boot%2Fstrap@db:5432/tap?sslmode=require"
    assert ii.with_database_password(url, "a/b:c@d") == "postgres://tap:a%2Fb%3Ac%40d@db:5432/tap?sslmode=require"


def test_an_id_read_from_the_volume_is_logged_only_in_canonical_uuid_form() -> None:
    """The volume is outside the process: a forged value never reaches the log as written (S5145)."""
    from tap.initialize import _logged_id

    assert _logged_id("01A248BD-C9A7-733E-82E5-5E31A4963099") == "01a248bd-c9a7-733e-82e5-5e31a4963099"
    assert _logged_id("x\n[i1a4] initializer: activated installation (forged)") == "<not a uuid>"
    assert _logged_id(None) == "<not a uuid>"


def test_a_malformed_key_reference_is_refused_without_echoing_it() -> None:
    """An operator may paste the key itself where a reference belongs: the refusal never shows it (PR 1751 review)."""
    with pytest.raises(ii.IdentityError) as refused:
        ii.parse_declaration({"identity": {"grid_id": "mint", "secret_key": {"secret": _LEAK_CANARY}}}, "x1")
    assert _LEAK_CANARY not in str(refused.value) and "not a <scope>:<key> reference" in str(refused.value)


def test_a_reference_that_matches_no_entry_is_refused_without_echoing_it() -> None:
    """A pasted key can happen to fit the <scope>:<key> grammar, so an unmatched reference is not shown (PR 1761 review)."""
    shaped = "tap.installation:" + _LEAK_CANARY.replace("canary-value", "canary_value")
    assert ii._SECRET_REF.match(shaped), "the canary must take the reference grammar's shape, or this test is vacuous"
    with pytest.raises(ii.IdentityError) as refused:
        ii.parse_declaration(_record({"grid_id": "mint", "secret_key": {"secret": shaped}}, secrets=[]), "x1")
    assert shaped not in str(refused.value) and "declares no such entry" in str(refused.value)
