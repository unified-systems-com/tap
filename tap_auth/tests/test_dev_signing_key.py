"""The dev signing key: the mint command, the health probe, and core_dev_agent's declaration (owner rulings Q11a, Q18a)."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_auth.health import probe_agent_oauth_signing_key
from tap_health.results import ProbeStatus

REPO = Path(__file__).resolve().parents[2]


def _mint(monkeypatch: pytest.MonkeyPatch, profile: str) -> dict[str, Any]:
    monkeypatch.setenv("TAP_BOOT_PROFILE", profile)
    out = StringIO()
    call_command("mint_dev_oidc_signing_key", "--key", "agent-oauth-dev", stdout=out)
    envelope: dict[str, Any] = json.loads(out.getvalue())
    return envelope


def test_mint_refuses_a_profile_that_is_not_dev_local(monkeypatch: pytest.MonkeyPatch) -> None:
    for profile in ("codespace_demo", "operator_sso", ""):
        with pytest.raises(CommandError, match="not a dev_local profile"):
            _mint(monkeypatch, profile)


def test_mint_prints_an_envelope_the_server_loads(
    monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Path
) -> None:
    from tap_auth.idp_adapter import load_signing_key_pem

    envelope = _mint(monkeypatch, "core_dev")
    assert envelope["scope"] == "auth" and envelope["key"] == "agent-oauth-dev"
    assert envelope["kind"] == "oidc_signing_key"
    (tmp_path / "agent-oauth-dev.secret.json").write_text(json.dumps(envelope))
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    assert load_signing_key_pem("agent-oauth-dev").startswith("-----BEGIN " + "PRIVATE KEY-----")


def test_the_probe_is_healthy_while_the_server_is_off(settings: Any) -> None:
    settings.TAP_AGENT_OAUTH = {}
    assert probe_agent_oauth_signing_key().status is ProbeStatus.HEALTHY


def test_the_probe_names_a_missing_key_and_its_fix(settings: Any, tmp_path: Path) -> None:
    from tap_auth.idp_adapter import _configured_private_keys

    settings.TAP_AGENT_OAUTH = {"enabled": True, "signing_key_secret": "agent-oauth-dev"}
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    _configured_private_keys.cache_clear()
    try:
        result = probe_agent_oauth_signing_key()
    finally:
        _configured_private_keys.cache_clear()
    assert result.status is ProbeStatus.UNHEALTHY
    assert result.detail is not None and "mint_dev_oidc_signing_key" in result.detail


def test_core_dev_agent_turns_the_server_on_with_the_shared_dev_key() -> None:
    from tap_auth.boot import validate_auth_section

    profile = json.loads((REPO / "boot" / "core_dev_agent.boot.json").read_text())
    block = profile["auth"]["agent_oauth"]
    assert block["enabled"] is True and block["signing_key_secret"] == "agent-oauth-dev"
    assert (block["access_token_lifetime_seconds"], block["refresh_token_lifetime_seconds"]) == (3600, 2592000)
    declared = profile["secrets"][0]
    assert (declared["scope"], declared["key"], declared["kind"]) == ("auth", "agent-oauth-dev", "oidc_signing_key")
    validate_auth_section(profile["auth"])


def test_the_signing_key_entry_is_not_stale_in_core_dev_agent() -> None:
    """req-boot-required-secrets-4: an enabled agent server's signing key counts as a reference."""
    from tap_boot.profile import load_profile

    profile = load_profile("core_dev_agent")
    assert any(entry.ref == "auth:agent-oauth-dev" for entry in profile.required_secrets)


def test_core_dev_stays_secrets_free_and_the_server_off() -> None:
    """Q18a: CI's fuzz lanes, spawn, gate-lean, the entrypoint fallback and Codespaces boot core_dev with no secrets."""
    profile = json.loads((REPO / "boot" / "core_dev.boot.json").read_text())
    assert not profile.get("secrets")
    assert not (profile.get("auth") or {}).get("agent_oauth", {}).get("enabled")


def test_core_dev_agent_is_core_dev_plus_the_server() -> None:
    """The two profiles differ only in the agent server, its key, the agent tool bounds and their descriptions.

    Installs and population agree. ``ai`` carries the dev-only agent tool bounds (req-boot-ai-section; owner
    ruling 2026-12-07, mcp Q20c/d: in this dev profile only).
    """
    base = json.loads((REPO / "boot" / "core_dev.boot.json").read_text())
    agent = json.loads((REPO / "boot" / "core_dev_agent.boot.json").read_text())
    same = ("version", "profile_kind", "identity", "install", "population")
    assert {k: agent.get(k) for k in same} == {k: base.get(k) for k in same}
    assert set(agent) - set(base) <= {"secrets", "auth", "ai"}
