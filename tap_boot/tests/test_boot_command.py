"""manage.py boot — profile resolution + required-by-default guard (req-boot-profile)."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError


@pytest.fixture(autouse=True)
def _no_ambient_profile(monkeypatch):
    monkeypatch.delenv("TAP_BOOT_PROFILE", raising=False)
    monkeypatch.delenv("DJANGO_SUPERUSER_USERNAME", raising=False)


@pytest.mark.django_db
def test_missing_profile_fails_without_allow_empty():
    # A profile is required by default — no inverted --require-profile flag.
    with pytest.raises(CommandError, match="profile is required"):
        call_command("boot")


@pytest.mark.django_db
def test_allow_empty_runs_auth_only():
    # The single escape hatch: an intentional auth-only standup, no raise.
    call_command("boot", "--allow-empty")


@pytest.mark.django_db
def test_unknown_profile_fails_loud():
    with pytest.raises(CommandError, match="not found"):
        call_command("boot", "--profile", "no-such-profile")


# --- The flag layer (req-boot-variable-resolution) ---------------------------------------------


@pytest.fixture
def _boot_seen(monkeypatch):
    """Stand in for the boot itself: what the command resolved, and the variables it recorded."""
    from tap_boot.management.commands import boot as command
    from tap_boot.profile import BootProfile

    seen: dict[str, list[tuple[object, ...]]] = {"variables": [], "runs": []}

    class _Record:
        def record_variable(self, section, key, value, source):
            seen["variables"].append((section, key, value, source))

        def finish_aborted(self, domain, reason, **_):
            seen.setdefault("aborted", []).append((domain, reason))

    monkeypatch.setattr(
        command,
        "load_profile",
        lambda pid: BootProfile(profile_id=pid, version=1, description="", on_failure="abort", steps=()),
    )
    monkeypatch.setattr(command, "maybe_boot_record", lambda *a, **k: _Record())
    monkeypatch.setattr(command, "run_boot", lambda profile, **k: seen["runs"].append((profile.profile_id, k["collections"])))
    monkeypatch.setattr(command, "clear_first_half", lambda: None)
    monkeypatch.setattr(command, "first_half_record", lambda: None)
    monkeypatch.setattr(command, "split_boot_lock", lambda: __import__("contextlib").nullcontext())
    monkeypatch.delenv("TAP_BOOT_POPULATION__COLLECTIONS", raising=False)
    return seen


@pytest.mark.spec("req-boot-variable-resolution-6")
@pytest.mark.parametrize(
    "pair,names",
    [
        ("web.landing_slug=home", "TAP_BOOT_WEB__LANDING_SLUG"),
        ("api.routes=mcp", "TAP_BOOT_API__ROUTES"),
        ("install.snapshot_before_migrate=false", "python -m tap.preboot"),
    ],
)
def test_a_flag_this_command_cannot_honour_stops_it_before_any_record_or_run(_boot_seen, pair, names):
    with pytest.raises(CommandError, match=names):
        call_command("boot", "--profile", "p", "--set", pair)
    assert _boot_seen == {"variables": [], "runs": []}


@pytest.mark.spec("req-boot-variable-resolution-7")
def test_the_record_and_the_split_are_resolved_by_the_ladder_and_recorded_with_their_source(_boot_seen, monkeypatch):
    monkeypatch.setenv("TAP_BOOT_PROFILE", "from_env")
    call_command("boot")
    monkeypatch.setenv("TAP_BOOT_POPULATION__COLLECTIONS", "defer")
    call_command("boot", "--profile", "from_flag")
    call_command("boot", "--collections", "run")
    assert _boot_seen["runs"] == [("from_env", "run"), ("from_flag", "defer"), ("from_env", "run")]
    assert _boot_seen["variables"] == [
        ("boot", "profile", "from_env", "env"),
        ("population", "collections", "run", "default"),
        ("boot", "profile", "from_flag", "flag"),
        ("population", "collections", "defer", "env"),
        ("boot", "profile", "from_env", "env"),
        ("population", "collections", "run", "flag"),
    ]


@pytest.mark.spec("req-boot-variable-resolution-7")
@pytest.mark.parametrize("blank", ["", " "])
def test_a_blank_profile_flag_is_refused_and_never_falls_through_to_the_environment(_boot_seen, monkeypatch, blank):
    monkeypatch.setenv("TAP_BOOT_PROFILE", "from_env")
    with pytest.raises(CommandError, match="--profile is blank"):
        call_command("boot", "--profile", blank)
    with pytest.raises(CommandError, match="--profile is blank"):
        call_command("boot", "--profile", blank, "--allow-empty")
    assert _boot_seen == {"variables": [], "runs": []}


@pytest.mark.spec("req-boot-variable-resolution-7")
def test_a_boot_that_cannot_load_its_record_still_records_where_the_name_came_from(_boot_seen, monkeypatch):
    from tap_boot.management.commands import boot as command
    from tap_boot.profile import BootProfileError

    def _unloadable(pid):
        raise BootProfileError(f"no such record {pid}")

    monkeypatch.setattr(command, "load_profile", _unloadable)
    monkeypatch.setenv("TAP_BOOT_POPULATION__COLLECTIONS", "defer")
    with pytest.raises(CommandError, match="no such record missing"):
        call_command("boot", "--profile", "missing")
    assert _boot_seen["variables"] == [
        ("boot", "profile", "missing", "flag"),
        ("population", "collections", "defer", "env"),
    ]
    assert _boot_seen["aborted"] == [("boot", "profile load failed: no such record missing")]
    assert _boot_seen["runs"] == []


@pytest.mark.spec("req-boot-variable-resolution-7")
def test_a_split_the_environment_misspells_is_refused(_boot_seen, monkeypatch):
    monkeypatch.setenv("TAP_BOOT_POPULATION__COLLECTIONS", "later")
    with pytest.raises(CommandError, match="TAP_BOOT_POPULATION__COLLECTIONS='later' is not one of run, defer, only"):
        call_command("boot", "--profile", "p")
    assert _boot_seen == {"variables": [], "runs": []}


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_a_set_flag_is_in_force_for_the_run_and_gone_after_it(_boot_seen, monkeypatch):
    from tap import boot_settings
    from tap_boot.management.commands import boot as command

    during = []
    monkeypatch.setattr(
        command, "run_boot", lambda profile, **k: during.append(boot_settings.flag_value("population", "on_failure"))
    )
    call_command("boot", "--profile", "p", "--set", "population.on_failure=continue")
    assert during == ["continue"]
    assert boot_settings.flag_value("population", "on_failure") is None


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_a_check_refuses_a_flag_it_would_drop(_boot_seen):
    with pytest.raises(CommandError, match="--check resolves the record and applies nothing; it takes no --set"):
        call_command("boot", "--profile", "p", "--check", "--set", "population.on_failure=continue")
    assert _boot_seen == {"variables": [], "runs": []}


@pytest.mark.spec("req-boot-variable-resolution-5")
def test_a_boot_with_no_record_refuses_a_flag_it_would_drop(_boot_seen):
    with pytest.raises(CommandError, match="no boot record is named"):
        call_command("boot", "--allow-empty", "--set", "population.on_failure=continue")
    assert _boot_seen == {"variables": [], "runs": []}
