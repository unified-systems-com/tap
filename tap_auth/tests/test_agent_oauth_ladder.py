"""The agent authorization server's settings on the boot ladder (req-boot-variable-resolution, tap#1909)."""

from __future__ import annotations

import pytest

from tap_auth import boot as auth_boot
from tap_auth.boot import AuthBootError, agent_oauth_from_section, check_agent_oauth

ENABLED = "TAP_BOOT_AUTH__AGENT_OAUTH__ENABLED"
ACCESS = "TAP_BOOT_AUTH__AGENT_OAUTH__ACCESS_TOKEN_LIFETIME_SECONDS"
REFRESH = "TAP_BOOT_AUTH__AGENT_OAUTH__REFRESH_TOKEN_LIFETIME_SECONDS"
KEY = "TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_REF"
# The name before owner ruling Q215a (req-boot-variable-resolution-10).
RETIRED_KEY = "TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET"

RECORD = {
    "agent_oauth": {
        "description": "on",
        "enabled": True,
        "access_token_lifetime_seconds": 3600,
        "refresh_token_lifetime_seconds": 2592000,
        "signing_key_ref": "agent-oauth-dev",
    }
}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (ENABLED, ACCESS, REFRESH, KEY, RETIRED_KEY):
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
    assert resolved.values["signing_key_ref"] == "other-key"
    assert resolved.source == {
        "enabled": "profile",
        "access_token_lifetime_seconds": "env",
        "refresh_token_lifetime_seconds": "profile",
        "signing_key_ref": "env",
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
    "missing", ["access_token_lifetime_seconds", "refresh_token_lifetime_seconds", "signing_key_ref"]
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
        (ENABLED, "flase", "not one of true"),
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
        "signing_key_ref": "agent-oauth-dev",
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
    _record_agent_oauth(RECORD, rec)  # type: ignore[arg-type]
    assert seen == [
        ("auth", "agent_oauth__enabled", True, "profile"),
        ("auth", "agent_oauth__access_token_lifetime_seconds", 3600, "profile"),
        ("auth", "agent_oauth__refresh_token_lifetime_seconds", 86400, "env"),
        ("auth", "agent_oauth__signing_key_ref", "agent-oauth-dev", "profile"),
    ]
    seen.clear()
    _record_agent_oauth({}, rec)  # type: ignore[arg-type]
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
    monkeypatch.setenv(ENABLED, "false")
    assert [ref for ref, _ in _auth_and_install_consumers(data)] == ["auth:agent-oauth-dev", "auth:other-key"]
    monkeypatch.delenv(KEY)
    assert [ref for ref, _ in _auth_and_install_consumers(data)] == ["auth:agent-oauth-dev"]


# Stands for key material pasted where a setting belongs; it matches no setting's form.
_LEAK_CANARY = "canary-5f1c-must-not-escape/MIIEvQIBADANBg+not+a+name"


@pytest.mark.spec("req-boot-variable-resolution-9")
@pytest.mark.parametrize("name", [ENABLED, ACCESS, REFRESH, KEY])
def test_a_refused_value_reaches_no_boot_record_and_no_message(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A key pasted where a setting belongs is recorded as unusable with its source, never as given."""
    from types import SimpleNamespace

    from tap_boot.orchestrator import _record_agent_oauth

    monkeypatch.setenv(name, _LEAK_CANARY)
    seen: list[tuple[str, str, object, str]] = []
    rec = SimpleNamespace(record_variable=lambda s, k, v, src: seen.append((s, k, v, src)))
    _record_agent_oauth(RECORD, rec)  # type: ignore[arg-type]
    assert "canary" not in repr(seen)
    assert (auth_boot.UNUSABLE_VALUE, "env") in [(value, source) for _s, _k, value, source in seen]

    resolved = agent_oauth_from_section(RECORD)
    assert "canary" not in repr(resolved)
    with pytest.raises(AuthBootError) as refused:
        check_agent_oauth(RECORD, echo=lambda _line: None)
    assert "canary" not in str(refused.value) and name in str(refused.value)


@pytest.mark.spec("req-boot-variable-resolution-9")
@pytest.mark.parametrize("name,value", [(ACCESS, "soon"), (REFRESH, "0"), (KEY, "Not A Name"), (ENABLED, "maybe")])
def test_a_malformed_value_is_refused_while_the_server_is_off(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    """Being stated depends on the server being on; being usable does not."""
    monkeypatch.setenv(ENABLED, "false")
    monkeypatch.setenv(name, value)
    with pytest.raises(AuthBootError, match=name):
        check_agent_oauth({}, echo=lambda _line: None)
    # Off with nothing else stated is still fine.
    monkeypatch.delenv(name)
    monkeypatch.setenv(ENABLED, "false")
    assert not check_agent_oauth({}, echo=lambda _line: None).enabled


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_turning_off_a_server_the_environment_turned_on_leaves_its_secrets_entry_referenced(
    monkeypatch: pytest.MonkeyPatch, tmp_path, settings
) -> None:
    """A record with no agent_oauth block and a secrets entry only the environment's key name uses loads on and off."""
    import json
    from pathlib import Path

    from tap_boot.profile import BootProfileError, load_profile

    source = json.loads((Path(settings.BASE_DIR) / "boot" / "core_dev_agent.boot.json").read_text())
    del source["auth"]["agent_oauth"]
    (tmp_path / "env_only_agent.boot.json").write_text(json.dumps(source))
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    # With no layer naming the key, the entry is stale: this is the rule the environment's name satisfies.
    with pytest.raises(BootProfileError, match="req-boot-required-secrets-4"):
        load_profile("env_only_agent")
    monkeypatch.setenv(KEY, "agent-oauth-dev")
    monkeypatch.setenv(ACCESS, "3600")
    monkeypatch.setenv(REFRESH, "86400")
    for enabled in ("true", "false"):
        monkeypatch.setenv(ENABLED, enabled)
        profile = load_profile("env_only_agent")
        assert "auth:agent-oauth-dev" in {entry.ref for entry in profile.required_secrets}


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_a_key_name_the_record_gives_while_it_leaves_the_server_off_consumes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path, settings
) -> None:
    """Only the environment's key name is the added consumer; a disabled record's name keeps no entry alive."""
    import json
    from pathlib import Path

    from tap_boot.profile import BootProfileError, _auth_and_install_consumers, load_profile

    disabled = {"agent_oauth": {"description": "off", "enabled": False, "signing_key_ref": "agent-oauth-dev"}}
    assert list(_auth_and_install_consumers({"auth": disabled})) == []

    source = json.loads((Path(settings.BASE_DIR) / "boot" / "core_dev_agent.boot.json").read_text())
    source["auth"]["agent_oauth"] = disabled["agent_oauth"]
    (tmp_path / "record_off.boot.json").write_text(json.dumps(source))
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    with pytest.raises(BootProfileError, match="req-boot-required-secrets-4"):
        load_profile("record_off")


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_a_key_name_that_is_not_a_name_is_what_the_operator_is_told_not_a_stale_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path, settings
) -> None:
    """With the environment's name the entry's only consumer, a refused name is reported as the setting to fix."""
    import json
    from pathlib import Path

    from tap_boot.profile import BootProfileError, load_profile

    source = json.loads((Path(settings.BASE_DIR) / "boot" / "core_dev_agent.boot.json").read_text())
    del source["auth"]["agent_oauth"]
    (tmp_path / "env_only_agent.boot.json").write_text(json.dumps(source))
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    monkeypatch.setenv(ENABLED, "true")
    monkeypatch.setenv(ACCESS, "3600")
    monkeypatch.setenv(REFRESH, "86400")
    monkeypatch.setenv(KEY, "Not A Name")
    with pytest.raises(BootProfileError) as refused:
        load_profile("env_only_agent")
    message = str(refused.value)
    assert KEY in message and "set by the environment" in message and "not the name of a secret" in message
    assert "req-boot-required-secrets-4" not in message and "Not A Name" not in message


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_a_boot_that_cannot_load_its_record_still_records_the_refused_settings_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KEY, "Not A Name")
    seen: list[tuple[str, str, object, str]] = []
    auth_boot.record_agent_oauth({}, lambda s, k, v, src: seen.append((s, k, v, src)))
    assert seen == [("auth", "agent_oauth__signing_key_ref", auth_boot.UNUSABLE_VALUE, "env")]


@pytest.mark.spec("req-boot-variable-resolution-9")
def test_a_record_that_leaves_the_server_off_boots_when_the_environment_alone_turns_it_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path, settings
) -> None:
    """The key the server will load is a secrets consumer, whichever layer named it."""
    import json
    from pathlib import Path

    from tap_boot.profile import BootProfileError, _auth_and_install_consumers, load_profile

    off = {**RECORD["agent_oauth"], "enabled": False}
    source = json.loads((Path(settings.BASE_DIR) / "boot" / "core_dev_agent.boot.json").read_text())
    source["auth"]["agent_oauth"] = off
    (tmp_path / "record_off.boot.json").write_text(json.dumps(source))
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    # Off by every layer: the entry is stale, as before.
    with pytest.raises(BootProfileError, match="req-boot-required-secrets-4"):
        load_profile("record_off")

    monkeypatch.setenv(ENABLED, "true")
    assert agent_oauth_from_section({"agent_oauth": off}).serving
    assert [ref for ref, _ in _auth_and_install_consumers({"auth": {"agent_oauth": off}})] == ["auth:agent-oauth-dev"]
    profile = load_profile("record_off")
    assert "auth:agent-oauth-dev" in {entry.ref for entry in profile.required_secrets}
    # And a record enabled by itself is still counted once.
    assert [ref for ref, _ in _auth_and_install_consumers({"auth": RECORD})] == ["auth:agent-oauth-dev"]


# --------------------------------------------------------------------------- #
# The renamed signing key field (req-boot-variable-resolution-10, owner ruling Q215a)
# --------------------------------------------------------------------------- #

_PLANTED_NAME = "planted-leak-canary"


def _with_retired_field(enabled: bool) -> dict[str, object]:
    block = {k: v for k, v in RECORD["agent_oauth"].items() if k != "signing_key_ref"}
    return {"agent_oauth": {**block, "enabled": enabled, "signing_key_secret": _PLANTED_NAME}}


@pytest.mark.spec("req-boot-variable-resolution-10")
@pytest.mark.parametrize("enabled", [True, False])
def test_a_record_with_the_former_field_name_is_refused_naming_the_new_one(enabled: bool) -> None:
    section = _with_retired_field(enabled)
    resolved = agent_oauth_from_section(section)
    assert not resolved.serving
    assert "signing_key_ref" not in resolved.values, "the former name is never read as the new one"
    message = "; ".join(resolved.problems)
    assert "auth.agent_oauth.signing_key_secret was renamed auth.agent_oauth.signing_key_ref" in message
    assert _PLANTED_NAME not in message
    with pytest.raises(AuthBootError, match="renamed auth.agent_oauth.signing_key_ref"):
        check_agent_oauth(section, echo=lambda _line: None)


@pytest.mark.spec("req-boot-variable-resolution-10")
def test_the_former_field_is_refused_before_the_schema_reports_an_unexpected_property() -> None:
    from tap_auth.boot import validate_auth_section

    with pytest.raises(AuthBootError) as refused:
        validate_auth_section(_with_retired_field(True))
    message = str(refused.value)
    assert "renamed auth.agent_oauth.signing_key_ref" in message
    assert "unexpected" not in message.lower() and _PLANTED_NAME not in message


@pytest.mark.spec("req-boot-variable-resolution-10")
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_the_former_environment_name_is_refused_naming_the_new_one(
    monkeypatch: pytest.MonkeyPatch, enabled: str
) -> None:
    monkeypatch.setenv(ENABLED, enabled)
    monkeypatch.setenv(RETIRED_KEY, _PLANTED_NAME)
    resolved = agent_oauth_from_section(RECORD)
    message = "; ".join(resolved.problems)
    assert f"{RETIRED_KEY} was renamed {KEY}" in message and _PLANTED_NAME not in message
    assert resolved.values["signing_key_ref"] == "agent-oauth-dev", "the former variable never overrides the record"
    with pytest.raises(AuthBootError, match=KEY):
        check_agent_oauth(RECORD, echo=lambda _line: None)


@pytest.mark.spec("req-boot-variable-resolution-10")
def test_an_empty_former_environment_name_is_unset_as_everywhere_on_the_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(RETIRED_KEY, "  ")
    assert auth_boot.retired_setting_problems(RECORD) == []
    assert agent_oauth_from_section(RECORD).serving


@pytest.mark.spec("req-boot-variable-resolution-10")
def test_a_profile_with_the_former_field_is_told_to_rename_it_not_that_an_entry_is_stale(
    tmp_path, settings, monkeypatch
) -> None:
    import json
    from pathlib import Path

    from tap_boot.profile import BootProfileError, load_profile

    source = json.loads((Path(settings.BASE_DIR) / "boot" / "core_dev_agent.boot.json").read_text())
    block = source["auth"]["agent_oauth"]
    block["signing_key_secret"] = block.pop("signing_key_ref")
    (tmp_path / "retired_name.boot.json").write_text(json.dumps(source))
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    with pytest.raises(BootProfileError) as refused:
        load_profile("retired_name")
    message = str(refused.value)
    assert "renamed auth.agent_oauth.signing_key_ref" in message
    assert "req-boot-required-secrets-4" not in message
