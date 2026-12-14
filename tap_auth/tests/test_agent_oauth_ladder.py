"""The agent authorization server's settings on the boot ladder (req-boot-variable-resolution, tap#1909)."""

from __future__ import annotations

import pytest

from tap_auth import boot as auth_boot
from tap_auth.boot import AuthBootError, agent_oauth_from_section, check_agent_oauth

ENABLED = "TAP_BOOT_AUTH__AGENT_OAUTH__ENABLED"
ACCESS = "TAP_BOOT_AUTH__AGENT_OAUTH__ACCESS_TOKEN_LIFETIME_SECONDS"
REFRESH = "TAP_BOOT_AUTH__AGENT_OAUTH__REFRESH_TOKEN_LIFETIME_SECONDS"
KEY = "TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET"

RECORD = {
    "agent_oauth": {
        "description": "on",
        "enabled": True,
        "access_token_lifetime_seconds": 3600,
        "refresh_token_lifetime_seconds": 2592000,
        "signing_key_secret": "agent-oauth-dev",
    }
}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (ENABLED, ACCESS, REFRESH, KEY):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.spec("req-boot-variable-resolution-2")
def test_each_setting_has_the_environment_name_the_one_rule_gives() -> None:
    from tap.preboot import env_var_name

    names = [env_var_name(auth_boot.SECTION, auth_boot.agent_oauth_ladder_key(k)) for k in auth_boot.AGENT_OAUTH_KEYS]
    assert names == [ENABLED, ACCESS, REFRESH, KEY]


@pytest.mark.spec("req-boot-variable-resolution-1")
def test_the_record_alone_resolves_with_every_source_named_as_the_record() -> None:
    resolved = agent_oauth_from_section(RECORD)
    assert resolved.serving
    assert resolved.values == {k: RECORD["agent_oauth"][k] for k in auth_boot.AGENT_OAUTH_KEYS}
    assert set(resolved.source.values()) == {"profile"}


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_the_environment_wins_over_the_record_setting_by_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ACCESS, "900")
    monkeypatch.setenv(KEY, "other-key")
    resolved = agent_oauth_from_section(RECORD)
    assert resolved.serving
    assert resolved.values["access_token_lifetime_seconds"] == 900
    assert resolved.values["refresh_token_lifetime_seconds"] == 2592000
    assert resolved.values["signing_key_secret"] == "other-key"
    assert resolved.source == {
        "enabled": "profile",
        "access_token_lifetime_seconds": "env",
        "refresh_token_lifetime_seconds": "profile",
        "signing_key_secret": "env",
    }


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_the_environment_can_turn_the_server_off_and_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENABLED, "false")
    off = agent_oauth_from_section(RECORD)
    assert not off.enabled and not off.problems and off.source["enabled"] == "env"

    monkeypatch.setenv(ENABLED, "true")
    monkeypatch.setenv(ACCESS, "3600")
    monkeypatch.setenv(REFRESH, "86400")
    monkeypatch.setenv(KEY, "agent-oauth-dev")
    on = agent_oauth_from_section({})
    assert on.serving and set(on.source.values()) == {"env"}
    assert on.values["refresh_token_lifetime_seconds"] == 86400


@pytest.mark.spec("req-tap-auth-oauth-lifetimes-1")
@pytest.mark.parametrize(
    "missing", ["access_token_lifetime_seconds", "refresh_token_lifetime_seconds", "signing_key_secret"]
)
def test_an_enabled_server_with_a_setting_no_layer_sets_stays_off_and_fails_boot(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv(ENABLED, "true")
    block = {k: v for k, v in RECORD["agent_oauth"].items() if k not in (missing, "enabled")}
    section = {"agent_oauth": {**block, "enabled": False}}
    resolved = agent_oauth_from_section(section)
    assert resolved.enabled and not resolved.serving
    assert missing not in resolved.values and resolved.source[missing] == "default"
    with pytest.raises(AuthBootError, match=f"auth.agent_oauth.{missing} is not stated"):
        check_agent_oauth(section, echo=lambda _line: None)


@pytest.mark.spec("req-boot-variable-resolution-9")
@pytest.mark.parametrize(
    "name,value,message",
    [
        (ENABLED, "flase", "is not one of true"),
        (ACCESS, "0", "not a whole number of seconds"),
        (ACCESS, "-5", "not a whole number of seconds"),
        (REFRESH, "an hour", "not a whole number of seconds"),
        (KEY, "../etc/passwd", "not the name of a secret"),
    ],
)
def test_an_unusable_environment_value_is_refused_and_never_read_as_on(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    monkeypatch.setenv(name, value)
    resolved = agent_oauth_from_section(RECORD)
    assert not resolved.serving
    with pytest.raises(AuthBootError, match=message) as refused:
        check_agent_oauth(RECORD, echo=lambda _line: None)
    assert name in str(refused.value)


@pytest.mark.spec("req-boot-variable-resolution-1")
def test_a_blank_environment_value_falls_through_to_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENABLED, " ")
    monkeypatch.setenv(ACCESS, "")
    resolved = agent_oauth_from_section(RECORD)
    assert resolved.serving and set(resolved.source.values()) == {"profile"}


@pytest.mark.spec("req-tap-auth-oauth-lifetimes-1")
def test_settings_get_the_effective_values_or_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_boot, "read_auth_section", lambda _pid: RECORD)
    monkeypatch.setenv(ACCESS, "900")
    assert auth_boot.agent_oauth_for_settings("any") == {
        "enabled": True,
        "access_token_lifetime_seconds": 900,
        "refresh_token_lifetime_seconds": 2592000,
        "signing_key_secret": "agent-oauth-dev",
    }
    monkeypatch.setenv(ACCESS, "soon")
    assert auth_boot.agent_oauth_for_settings("any") == {}
    monkeypatch.delenv(ACCESS)
    monkeypatch.setenv(ENABLED, "off")
    assert auth_boot.agent_oauth_for_settings("any") == {}


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_the_boot_record_carries_each_effective_value_and_its_source(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from tap_boot.orchestrator import _record_agent_oauth

    seen: list[tuple[str, str, object, str]] = []
    rec = SimpleNamespace(record_variable=lambda s, k, v, src: seen.append((s, k, v, src)))
    monkeypatch.setenv(REFRESH, "86400")
    _record_agent_oauth(SimpleNamespace(auth=RECORD), rec)  # type: ignore[arg-type]
    assert seen == [
        ("auth", "agent_oauth__enabled", True, "profile"),
        ("auth", "agent_oauth__access_token_lifetime_seconds", 3600, "profile"),
        ("auth", "agent_oauth__refresh_token_lifetime_seconds", 86400, "env"),
        ("auth", "agent_oauth__signing_key_secret", "agent-oauth-dev", "profile"),
    ]
    seen.clear()
    _record_agent_oauth(SimpleNamespace(auth=None), rec)  # type: ignore[arg-type]
    assert seen == [("auth", "agent_oauth__refresh_token_lifetime_seconds", 86400, "env")]


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_the_key_the_environment_names_is_a_secret_consumer_and_the_records_stays_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tap_boot.profile import _auth_and_install_consumers

    data = {"auth": RECORD}
    assert [ref for ref, _ in _auth_and_install_consumers(data)] == ["auth:agent-oauth-dev"]
    monkeypatch.setenv(KEY, "other-key")
    assert [ref for ref, _ in _auth_and_install_consumers(data)] == ["auth:agent-oauth-dev", "auth:other-key"]
    monkeypatch.delenv(KEY)
    monkeypatch.setenv(ENABLED, "false")
    assert [ref for ref, _ in _auth_and_install_consumers(data)] == ["auth:agent-oauth-dev"]
