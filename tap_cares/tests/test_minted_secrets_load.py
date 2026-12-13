"""The secrets an installation minted are loaded beside the provisioned ones (req-tap-bake-minted-secrets)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tap import minted_generators, minted_secrets, secrets_root
from tap.minted_secrets import MintEntry
from tap.registry import ScopedRegistry
from tap_cares.exceptions import SecretLoadError
from tap_cares.secrets.loader import load_secrets
from tap_cares.secrets.registry import SecretLoadReport
from tap_cares.tests.test_secrets import _fresh_registry

ENTRY = MintEntry(scope="auth", key="agent-oauth", kind="oidc_signing_key")
_LEAK_CANARY = "canary-71c2-must-not-escape"


def _ensure(installation_dir: Path, entries: list[MintEntry]) -> list[tuple[MintEntry, str]]:
    """Mint under an installation directory that exists, as the initializer's always does."""
    installation_dir.mkdir(parents=True, exist_ok=True)
    return minted_generators.ensure(installation_dir, entries)


def _load(root: Path | None, extra: tuple[Path, ...]) -> tuple[list[str], SecretLoadReport, ScopedRegistry[Any]]:
    registry: ScopedRegistry[Any] = _fresh_registry()
    report = SecretLoadReport()
    refs = load_secrets(root, registry=registry, report=report, extra_roots=extra)
    return [ref.qualified for ref in refs], report, registry


@pytest.mark.spec("req-tap-bake-minted-secrets-1")
def test_a_minted_secret_loads_with_no_secrets_root_at_all(tmp_path: Path) -> None:
    _ensure(tmp_path, [ENTRY])
    loaded, report, _ = _load(None, (minted_secrets.minted_root(tmp_path),))
    assert loaded == ["auth:agent-oauth"] and report.failures == []


@pytest.mark.spec("req-tap-bake-minted-secrets-1")
def test_a_minted_root_that_does_not_exist_is_skipped(tmp_path: Path) -> None:
    loaded, report, _ = _load(tmp_path / "no-root", (tmp_path / "no-minted",))
    assert loaded == [] and report.failures == []


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_the_same_secret_minted_and_provisioned_is_a_recorded_duplicate(tmp_path: Path) -> None:
    """Neither silently shadows the other: the second is recorded and skipped."""
    installation, provisioned = tmp_path / "installation", tmp_path / "provisioned"
    _ensure(installation, [ENTRY])
    source = minted_secrets.envelope_path(installation, "auth", "agent-oauth")
    (provisioned / "auth").mkdir(parents=True)
    (provisioned / "auth" / "agent-oauth.secret.json").write_text(source.read_text())
    loaded, report, _ = _load(provisioned, (minted_secrets.minted_root(installation),))
    assert loaded == ["auth:agent-oauth"]
    assert len(report.failures) == 1 and "Duplicate" in report.failures[0].reason


def test_a_minted_root_that_is_a_file_is_a_loud_misconfiguration(tmp_path: Path) -> None:
    bad = tmp_path / "secrets"
    bad.write_text("x")
    with pytest.raises(SecretLoadError, match="minted secrets root"):
        _load(None, (bad,))


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_the_minted_root_is_read_from_the_installation_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("TAP_INSTALLATION_DIR", raising=False)
    assert secrets_root.minted() is None
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(tmp_path))
    assert secrets_root.minted() == tmp_path / "secrets"


@pytest.mark.spec("req-tap-bake-minted-secrets-1")
def test_the_signing_key_is_read_from_what_the_installation_minted(
    monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    from tap_auth.idp_adapter import SigningKeyError, load_signing_key_pem

    settings.TAP_SECRETS_ROOT = str(tmp_path / "absent")
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(tmp_path))
    with pytest.raises(SigningKeyError):
        load_signing_key_pem("agent-oauth")
    _ensure(tmp_path, [ENTRY])
    pem = load_signing_key_pem("agent-oauth")
    stored = json.loads(minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth").read_text())
    assert pem == stored["data"]["private_key_pem"]


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_a_signing_key_both_minted_and_provisioned_is_refused(
    monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    from tap_auth.idp_adapter import SigningKeyError, load_signing_key_pem

    installation, provisioned = tmp_path / "installation", tmp_path / "provisioned"
    _ensure(installation, [ENTRY])
    provisioned.mkdir()
    (provisioned / "agent-oauth.secret.json").write_text(
        minted_secrets.envelope_path(installation, "auth", "agent-oauth").read_text()
    )
    settings.TAP_SECRETS_ROOT = str(provisioned)
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(installation))
    with pytest.raises(SigningKeyError, match="remove one"):
        load_signing_key_pem("agent-oauth")


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_only_mintable_kinds_are_loaded_from_the_installation_volume(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An envelope of any other kind there was not minted by TAP and is never taken for a provisioned one."""
    stray = tmp_path / "secrets" / "github_core"
    stray.mkdir(parents=True)
    (stray / "collector.secret.json").write_text(
        json.dumps(
            {
                "scope": "github_core",
                "key": "collector",
                "kind": _LEAK_CANARY,
                "description": "d",
                "data": {"token": "x"},
            }
        )
    )
    with caplog.at_level("WARNING"):
        loaded, report, _ = _load(None, (minted_secrets.minted_root(tmp_path),))
    assert loaded == []
    assert len(report.failures) == 1 and "not one an installation mints" in report.failures[0].reason
    # The stored kind has just failed the list and may hold anything; it is never shown.
    assert _LEAK_CANARY not in report.failures[0].reason
    skipped = [r.getMessage() for r in caplog.records if "[e7a3]" in r.getMessage()]
    assert len(skipped) == 1 and _LEAK_CANARY not in skipped[0]


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_an_unreadable_provisioned_key_is_a_refusal_not_a_reason_to_use_the_minted_one(
    monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    from tap_auth.idp_adapter import SigningKeyError, load_signing_key_pem

    installation, provisioned = tmp_path / "installation", tmp_path / "provisioned"
    _ensure(installation, [ENTRY])
    provisioned.mkdir()
    (provisioned / "agent-oauth.secret.json").write_text("{ not json")
    settings.TAP_SECRETS_ROOT = str(provisioned)
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(installation))
    with pytest.raises(SigningKeyError, match="unreadable/invalid JSON"):
        load_signing_key_pem("agent-oauth")


@pytest.mark.parametrize("value", ["relative/dir", "/var/lib/tap/../etc", "/var/lib/tap restore", ""])
def test_a_path_the_initializer_would_not_write_under_names_no_minted_secrets(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("TAP_INSTALLATION_DIR", value)
    assert secrets_root.minted() is None


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_the_signing_key_reader_never_resolves_a_minted_envelope_through_a_source(
    monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    from tap_auth.idp_adapter import SigningKeyError, load_signing_key_pem

    _ensure(tmp_path, [ENTRY])
    path = minted_secrets.envelope_path(tmp_path, "auth", "agent-oauth")
    document = json.loads(path.read_text())
    document["metadata"] = {"source": "aws_secrets_manager", "source_ref": {"secret_id": "x"}}
    path.write_text(json.dumps(document))
    settings.TAP_SECRETS_ROOT = str(tmp_path / "absent")
    monkeypatch.setenv("TAP_INSTALLATION_DIR", str(tmp_path))
    with pytest.raises(SigningKeyError, match="holds its value inline"):
        load_signing_key_pem("agent-oauth")
