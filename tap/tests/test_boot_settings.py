"""The boot settings table and the flag layer above the ladder (req-boot-variable-resolution)."""

from __future__ import annotations

import pytest

from tap import boot_settings, preboot
from tap.boot_settings import READ_BY_BOOT, READ_BY_PREBOOT, READ_BY_SERVER, BootFlagError, parse_set_flags

SNAPSHOT = ("install", "snapshot_before_migrate")
SNAPSHOT_ENV = "TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE"


@pytest.mark.spec("req-boot-variable-resolution-1")
def test_a_flag_wins_over_the_environment_and_the_record_and_is_named_as_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SNAPSHOT_ENV, "true")
    record = {"snapshot_before_migrate": True}
    with boot_settings.flags_in_force({SNAPSHOT: "false"}):
        resolved = preboot.resolve_var(*SNAPSHOT, profile_section=record, default=True, is_bool=True)
    assert (resolved.value, resolved.source) == (False, "flag")
    # Out of force, the same call reads the environment again: a flag lasts one command.
    resolved = preboot.resolve_var(*SNAPSHOT, profile_section=record, default=True, is_bool=True)
    assert (resolved.value, resolved.source) == (True, "env")


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_set_accepts_a_setting_the_command_reads() -> None:
    flags = parse_set_flags(
        ["population.collector_preflight=false", "population.on_failure=continue"], command=READ_BY_BOOT
    )
    assert flags == {("population", "collector_preflight"): "false", ("population", "on_failure"): "continue"}
    assert parse_set_flags(["install.schema_from_models=off"], command=READ_BY_PREBOOT) == {
        ("install", "schema_from_models"): "off"
    }


@pytest.mark.spec("req-boot-variable-resolution-6")
@pytest.mark.parametrize(
    "pair,env",
    [
        ("web.landing_slug=home", "TAP_BOOT_WEB__LANDING_SLUG"),
        ("web.branding__name=Acme", "TAP_BOOT_WEB__BRANDING__NAME"),
        ("ai.bounds.window_seconds=60", "TAP_BOOT_AI__BOUNDS__WINDOW_SECONDS"),
        ("api.routes=mcp", "TAP_BOOT_API__ROUTES"),
        # The ladder key and the record's own path are the same setting, refused the same way.
        ("web.branding__glyph_plugin=acme", "TAP_BOOT_WEB__BRANDING__GLYPH_PLUGIN"),
        ("web.branding.glyph.plugin=acme", "TAP_BOOT_WEB__BRANDING__GLYPH_PLUGIN"),
        ("web.branding.glyph.path=a.svg", "TAP_BOOT_WEB__BRANDING__GLYPH_PATH"),
        ("auth.agent_oauth.enabled=true", "TAP_BOOT_AUTH__AGENT_OAUTH__ENABLED"),
        ("auth.agent_oauth__signing_key_secret=k", "TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET"),
    ],
)
def test_a_flag_for_a_setting_the_running_server_reads_is_refused_and_names_the_variable(pair: str, env: str) -> None:
    for command in (READ_BY_BOOT, READ_BY_PREBOOT):
        with pytest.raises(BootFlagError, match="the running server reads this setting") as refused:
            parse_set_flags([pair], command=command)
        assert env in str(refused.value)


@pytest.mark.spec("req-boot-variable-resolution-6")
def test_a_flag_given_to_the_command_that_does_not_read_the_setting_is_refused() -> None:
    with pytest.raises(BootFlagError, match="python -m tap.preboot reads this setting") as refused:
        parse_set_flags(["install.snapshot_before_migrate=false"], command=READ_BY_BOOT)
    assert SNAPSHOT_ENV in str(refused.value)
    with pytest.raises(BootFlagError, match="manage.py boot reads this setting"):
        parse_set_flags(["population.on_failure=continue"], command=READ_BY_PREBOOT)


@pytest.mark.spec("req-boot-variable-resolution-5")
@pytest.mark.parametrize(
    "pair,message",
    [
        ("population.collector_preflight", "expected <section>.<key>=<value>"),
        ("collector_preflight=false", "expected <section>.<key>=<value>"),
        ("population.no_such_key=1", "not a boot setting"),
        ("population.collector_preflight=", "no value given"),
        ("population.collector_preflight=flase", "is not one of"),
        ("population.on_failure=ignore", "is not one of abort, continue"),
        ("population.collections=defer", "has its own flag, --collections"),
        ("boot.profile=core_dev", "has its own flag, --profile"),
    ],
)
def test_a_flag_that_is_malformed_unknown_or_not_a_value_the_setting_takes_is_refused(pair: str, message: str) -> None:
    with pytest.raises(BootFlagError, match=message):
        parse_set_flags([pair], command=READ_BY_BOOT)


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_the_same_setting_given_twice_must_agree() -> None:
    twice = ["population.on_failure=abort", "population.on_failure=abort"]
    assert parse_set_flags(twice, command=READ_BY_BOOT) == {("population", "on_failure"): "abort"}
    with pytest.raises(BootFlagError, match="given twice with different values"):
        parse_set_flags(["population.on_failure=abort", "population.on_failure=continue"], command=READ_BY_BOOT)


@pytest.mark.spec("req-boot-variable-resolution-2")
def test_environment_names_follow_the_one_rule_except_the_record_selector() -> None:
    assert preboot.env_var_name("population", "collections") == "TAP_BOOT_POPULATION__COLLECTIONS"
    assert preboot.env_var_name("population", "on_failure") == "TAP_BOOT_POPULATION__ON_FAILURE"
    assert preboot.env_var_name("boot", "profile") == "TAP_BOOT_PROFILE"
    kept = [s.name for s in boot_settings.SETTINGS if s.env_override]
    assert kept == ["boot.profile"]


@pytest.mark.spec("req-boot-variable-resolution-6")
def test_every_setting_the_server_side_readers_resolve_is_declared_as_server_read() -> None:
    """A reader's key missing from the table would get "not a boot setting" instead of the pointer to its variable."""
    from tap_ai import boot as ai_boot
    from tap_api import boot as api_boot
    from tap_auth import boot as auth_boot
    from tap_web import boot as web_boot

    keys = [
        (web_boot.SECTION, web_boot.KEY_ENTITY_ID),
        (web_boot.SECTION, web_boot.KEY_SLUG),
        (web_boot.SECTION, web_boot.KEY_BRAND_NAME),
        (web_boot.SECTION, web_boot.KEY_BRAND_GLYPH_PLUGIN),
        (web_boot.SECTION, web_boot.KEY_BRAND_GLYPH_PATH),
        (api_boot.SECTION, api_boot.KEY_ROUTES),
        *((ai_boot.SECTION, f"{ai_boot.BOUNDS_BLOCK}__{name}") for name in ai_boot.BOUND_KEYS),
        *((auth_boot.SECTION, auth_boot.agent_oauth_ladder_key(name)) for name in auth_boot.AGENT_OAUTH_KEYS),
        (auth_boot.SECTION, auth_boot.KEY_DJANGO_ADMIN),
    ]
    for section, key in keys:
        declared = boot_settings.setting(section, key)
        assert declared is not None, f"{section}.{key} is resolved by a reader and not in SETTINGS"
        assert declared.read_by == READ_BY_SERVER
    assert len(keys) == len([s for s in boot_settings.SETTINGS if s.read_by == READ_BY_SERVER])


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_preboot_set_overrides_the_environment_for_the_schema_choice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": {"schema_from_models": True}})
    monkeypatch.setenv("TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS", "true")
    argv = ["--profile", "any", "--schema-from-models", "--set", "install.schema_from_models=false"]
    assert preboot.main(argv) == 0
    assert capsys.readouterr().out == "false\n"
    # The flag lasted that one command.
    assert preboot.main(["--profile", "any", "--schema-from-models"]) == 0
    assert capsys.readouterr().out == "true\n"


@pytest.mark.spec("req-boot-variable-resolution-6")
def test_preboot_refuses_a_flag_before_it_runs_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "run_preboot", lambda _pid: pytest.fail("pre-boot ran with a refused flag"))
    assert preboot.main(["--profile", "any", "--set", "web.landing_slug=home"]) == 1
    assert preboot.main(["--profile", "any", "--set", "population.on_failure=continue"]) == 1


@pytest.mark.spec("req-boot-variable-resolution-7")
def test_preboot_takes_the_record_from_the_flag_then_the_environment_and_needs_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def _ran(pid: str) -> list[str]:
        seen.append(pid)
        return []

    monkeypatch.setattr(preboot, "run_preboot", _ran)
    monkeypatch.setenv("TAP_BOOT_PROFILE", "from_env")
    assert preboot.main([]) == 0
    assert preboot.main(["--profile", "from_flag"]) == 0
    assert seen == ["from_env", "from_flag"]
    monkeypatch.delenv("TAP_BOOT_PROFILE")
    assert preboot.main([]) == 1
    assert seen == ["from_env", "from_flag"]
    capsys.readouterr()


@pytest.mark.spec("req-boot-variable-resolution-6")
def test_a_refusal_names_the_path_the_record_really_holds_the_setting_at() -> None:
    with pytest.raises(BootFlagError, match=r"in the record as web\.branding\.glyph\.plugin\."):
        parse_set_flags(["web.branding__glyph_plugin=acme"], command=READ_BY_BOOT)
    with pytest.raises(BootFlagError, match=r"in the record as ai\.bounds\.window_seconds\."):
        parse_set_flags(["ai.bounds__window_seconds=60"], command=READ_BY_BOOT)


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_the_schema_query_refuses_a_flag_it_would_drop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": {}})
    argv = ["--profile", "any", "--schema-from-models", "--set", "install.snapshot_before_migrate=false"]
    assert preboot.main(argv) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_a_pre_boot_run_refuses_the_flag_only_the_schema_query_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "run_preboot", lambda _pid: pytest.fail("pre-boot ran with a flag it would drop"))
    assert preboot.main(["--profile", "any", "--set", "install.schema_from_models=false"]) == 1


@pytest.mark.spec("req-boot-variable-resolution-7")
@pytest.mark.parametrize("blank", ["", " "])
def test_preboot_refuses_a_blank_profile_flag_and_never_uses_the_environments(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    monkeypatch.setattr(preboot, "run_preboot", lambda _pid: pytest.fail("pre-boot ran the environment's record"))
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: pytest.fail("the query read the environment's record"))
    monkeypatch.setenv("TAP_BOOT_PROFILE", "from_env")
    assert preboot.main(["--profile", blank]) == 1
    assert preboot.main(["--profile", blank, "--schema-from-models"]) == 1
