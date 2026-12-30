"""The boot's schema preflight: a database from before the compatibility floor is refused (req-boot-schema-floor).

The decisions are tested against stand-in ``django_migrations`` rows and stand-in migration files,
and then against this suite's own test database: built from the models after the reset
(req-boot-reset-baselines), it records one ``0001_baseline`` for every TAP-owned app and passes,
and the same database made to record a pre-reset name is refused.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap.compat_floor import COMPAT_FLOOR, GRID_DATA_FLOOR
from tap_boot import schema_floor
from tap_boot.management.commands import cold_boot_gate


def _disk(*entries: tuple[str, str] | tuple[str, str, list[tuple[str, str]]]) -> dict[tuple[str, str], Any]:
    """Stand-in migration files: (app, name) or (app, name, replaces)."""
    disk: dict[tuple[str, str], Any] = {}
    for entry in entries:
        app, name = entry[0], entry[1]
        replaces = entry[2] if len(entry) == 3 else []
        disk[(app, name)] = SimpleNamespace(replaces=replaces)
    return disk


BASELINED = _disk(("tap_grid", "0001_baseline"), ("tap_grid", "0002_after"), ("tap_web", "0001_baseline"))


@pytest.mark.spec("req-boot-schema-floor-1")
def test_an_app_recording_only_pre_floor_names_is_refused() -> None:
    recorded = [("tap_grid", "0001_initial"), ("tap_grid", "0024_spine_copies"), ("tap_web", "0001_baseline")]
    found = schema_floor.pre_floor_apps(recorded, BASELINED, {"tap_grid", "tap_web"})
    assert found == [schema_floor.PreFloorApp("tap_grid", ("0001_initial", "0024_spine_copies"))]


@pytest.mark.spec("req-boot-schema-floor-1")
def test_an_app_recording_its_baseline_migrates_normally() -> None:
    recorded = [("tap_grid", "0001_baseline"), ("tap_grid", "0002_after"), ("tap_web", "0001_baseline")]
    assert schema_floor.pre_floor_apps(recorded, BASELINED, {"tap_grid", "tap_web"}) == []


@pytest.mark.spec("req-boot-schema-floor-1")
def test_a_squash_that_replaces_the_baseline_is_in_its_lineage() -> None:
    """A later squash keeps its ``replaces`` (D5), and a database that records only the squash is at the floor."""
    disk = _disk(
        ("tap_grid", "0001_baseline"),
        ("tap_grid", "0002_x"),
        ("tap_grid", "0001_squashed_0002", [("tap_grid", "0001_baseline"), ("tap_grid", "0002_x")]),
        ("tap_grid", "0001_squashed_0005", [("tap_grid", "0001_squashed_0002"), ("tap_grid", "0005_y")]),
        ("tap_grid", "0001_initial_elsewhere", [("tap_grid", "0001_initial")]),
    )
    assert schema_floor.baseline_lineage("tap_grid", disk) == {
        "0001_baseline",
        "0001_squashed_0002",
        "0001_squashed_0005",
    }
    assert schema_floor.pre_floor_apps([("tap_grid", "0001_squashed_0005")], disk, {"tap_grid"}) == []
    # A migration that replaces a pre-floor name is not in the lineage.
    assert schema_floor.pre_floor_apps([("tap_grid", "0001_initial_elsewhere")], disk, {"tap_grid"})


@pytest.mark.spec("req-boot-schema-floor-2")
def test_an_app_with_no_rows_is_a_fresh_install_of_that_app() -> None:
    """A plugin added to a database already at the floor records nothing yet, and migrates."""
    recorded = [("tap_grid", "0001_baseline")]
    covered = {"tap_grid", "grid_fixtures"}
    assert schema_floor.pre_floor_apps(recorded, BASELINED, covered) == []
    assert schema_floor.pre_floor_apps([], BASELINED, covered) == []


@pytest.mark.spec("req-boot-schema-floor-3")
def test_third_party_apps_are_never_checked() -> None:
    recorded = [("auth", "0001_initial"), ("contenttypes", "0001_initial"), ("account", "0001_initial")]
    assert schema_floor.pre_floor_apps(recorded, BASELINED, {"tap_grid", "tap_web"}) == []


@pytest.mark.spec("req-boot-schema-floor-3")
def test_coverage_is_core_s_apps_and_the_plugins() -> None:
    root = Path(schema_floor.__file__).resolve().parent.parent
    assert schema_floor.is_tap_owned("tap_grid", root / "tap_grid")
    assert schema_floor.is_tap_owned("tap_plugin.grid_fixtures", "/anywhere/tap_plugin/grid_fixtures")
    assert not schema_floor.is_tap_owned("django.contrib.auth", "/venv/django/contrib/auth")
    assert not schema_floor.is_tap_owned("allauth.account", "/venv/allauth/account")
    assert not schema_floor.is_tap_owned("tap_lookalike", "/venv/site-packages/tap_lookalike")
    assert not schema_floor.is_tap_owned("tap_plugins_lookalike.x", root / "x")

    covered = schema_floor.covered_app_labels()
    assert {"tap_auth", "tap_grid", "tap_web", "tap_viz", "tap_cares", "tap_files"} <= covered
    assert not covered & {"auth", "contenttypes", "admin", "sessions", "sites", "account", "socialaccount"}


@pytest.mark.spec("req-boot-schema-floor-4")
def test_the_refusal_names_the_app_the_floor_and_the_reload_command() -> None:
    message = schema_floor.refusal_message([schema_floor.PreFloorApp("tap_grid", ("0001_initial", "0024_x"))])
    assert "tap_grid (2 recorded: 0001_initial … 0024_x)" in message
    assert f"TAP {COMPAT_FLOOR}" in message and schema_floor.BASELINE in message
    assert "scripts/dc down -v" in message


def _recorded_by_app() -> dict[str, set[str]]:
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    by_app: dict[str, set[str]] = {}
    for app_label, name in MigrationRecorder(connection).applied_migrations():
        by_app.setdefault(app_label, set()).add(name)
    return by_app


@pytest.mark.spec("req-boot-schema-floor-1")
@pytest.mark.spec("req-boot-reset-baselines-1")
@pytest.mark.django_db
def test_this_suite_s_model_built_database_records_every_baseline_and_passes() -> None:
    """The test database is built from the models (``tap_boot.model_schema``), the road every fresh install takes."""
    from django.db.migrations.loader import MigrationLoader

    with_migrations = {app for app, _ in MigrationLoader(None, ignore_no_migrations=True).disk_migrations}
    covered = schema_floor.covered_app_labels() & with_migrations
    assert {"tap_auth", "tap_cares", "tap_files", "tap_grid", "tap_viz", "tap_web"} <= covered
    recorded = _recorded_by_app()
    on_disk: dict[str, set[str]] = {}
    for app, name in MigrationLoader(None, ignore_no_migrations=True).disk_migrations:
        on_disk.setdefault(app, set()).add(name)
    # Each app records its baseline and every migration after it on disk: the model-built road
    # stands where `migrate` from zero would (req-boot-reset-baselines-1, relaxed by Q111).
    for app in sorted(covered):
        assert schema_floor.BASELINE in (recorded.get(app) or set()), app
    assert {app: recorded.get(app) for app in sorted(covered)} == {app: on_disk[app] for app in sorted(covered)}
    schema_floor.check_schema_floor()
    call_command("check_schema_floor")


@pytest.mark.spec("req-boot-schema-floor-1")
@pytest.mark.django_db
def test_the_same_database_recording_a_pre_reset_name_is_refused() -> None:
    """``tap_grid`` recording ``0001_initial`` and not its baseline: a database migrated on the old chain."""
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    recorder = MigrationRecorder(connection)
    for app, name in list(recorder.applied_migrations()):
        if app == "tap_grid":  # the baseline and any migration after it
            recorder.record_unapplied(app, name)
    recorder.record_applied("tap_grid", "0001_initial")
    with pytest.raises(schema_floor.SchemaFloorRefused, match=r"tap_grid \(1 recorded: 0001_initial\)"):
        schema_floor.check_schema_floor()
    with pytest.raises(CommandError, match=f"predates TAP {COMPAT_FLOOR}"):
        call_command("check_schema_floor")


@pytest.mark.spec("req-boot-schema-floor-1")
@pytest.mark.django_db
def test_a_database_recording_baselines_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    covered = schema_floor.covered_app_labels()
    at_0_10 = [(label, schema_floor.BASELINE) for label in covered] + [schema_floor.GRID_DATA_MARKER]
    monkeypatch.setattr(schema_floor, "_recorded", lambda using: at_0_10)
    schema_floor.check_schema_floor()
    monkeypatch.setattr(schema_floor, "_recorded", lambda using: [])
    schema_floor.check_schema_floor()


@pytest.mark.spec("req-boot-schema-floor-5")
def test_the_cold_boot_gate_runs_the_preflight_before_it_chooses_a_road(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []

    def refuse(using: str = "default") -> None:
        ran.append("preflight")
        raise schema_floor.SchemaFloorRefused("pre-floor")

    monkeypatch.setattr(schema_floor, "check_schema_floor", refuse)
    monkeypatch.setattr(cold_boot_gate, "call_command", lambda *a, **k: ran.append(a[0]))
    monkeypatch.setattr("tap.preboot.resolve_schema_from_models", lambda _p: ran.append("resolve"))
    gate = cold_boot_gate.Command()
    gate._profile_id = "core_ci"
    with pytest.raises(cold_boot_gate.GateStepFailed, match="pre-floor"):
        gate._step_migrate(gate)
    assert ran == ["preflight"], "nothing is built, cached or resolved on a refused database"


# --- the code side: a chain on disk from before the floor (req-boot-schema-floor-6) ------------

UNRESET_PLUGIN = _disk(("tap_grid", "0001_baseline"), ("stale_plugin", "0001_initial"), ("stale_plugin", "0002_more"))


@pytest.mark.spec("req-boot-schema-floor-6")
def test_an_app_carrying_only_a_pre_floor_chain_is_refused_whatever_is_recorded() -> None:
    found = schema_floor.unreset_apps(UNRESET_PLUGIN, {"tap_grid", "stale_plugin"})
    assert found == [schema_floor.UnresetApp("stale_plugin", ("0001_initial", "0002_more"))]
    message = schema_floor.unreset_message(found)
    for part in ("stale_plugin (2 on disk: 0001_initial … 0002_more)", COMPAT_FLOOR, schema_floor.BASELINE):
        assert part in message


@pytest.mark.spec("req-boot-schema-floor-6")
def test_a_baseline_a_squash_of_it_or_no_migrations_at_all_passes() -> None:
    squashed = _disk(("app", "0001_squashed"), ("app", "0001_baseline"))
    squashed[("app", "0001_squashed")] = SimpleNamespace(replaces=[("app", schema_floor.BASELINE)])
    assert schema_floor.unreset_apps(BASELINED, {"tap_grid", "tap_web"}) == []
    assert schema_floor.unreset_apps(squashed, {"app"}) == []
    assert schema_floor.unreset_apps(BASELINED, {"empty_migrations_package"}) == []


@pytest.mark.spec("req-boot-schema-floor-6")
@pytest.mark.django_db
def test_an_unreset_plugin_is_refused_on_its_first_boot_before_it_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The case the code check exists for: no row recorded, so the history check alone would pass it,
    it would migrate and write, and the next boot would refuse a database that then needs a reload."""
    disk = {**schema_floor._disk_migrations(), **_disk(("stale_plugin", "0001_initial"))}
    covered = schema_floor.covered_app_labels() | {"stale_plugin"}
    monkeypatch.setattr(schema_floor, "_disk_migrations", lambda: disk)
    monkeypatch.setattr(schema_floor, "covered_app_labels", lambda: covered)
    assert schema_floor.pre_floor_apps(schema_floor._recorded("default"), disk, covered) == []
    with pytest.raises(schema_floor.SchemaFloorRefused, match=r"stale_plugin \(1 on disk: 0001_initial\)"):
        schema_floor.check_schema_floor()


@pytest.mark.spec("req-boot-schema-floor-6")
def test_every_app_this_suite_installs_carries_a_reset_chain() -> None:
    assert schema_floor.unreset_apps(schema_floor._disk_migrations(), schema_floor.covered_app_labels()) == []


@pytest.mark.spec("req-boot-schema-floor-7")
def test_the_command_exits_the_refusal_status_only_on_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.core.management import CommandError, call_command

    from tap_boot.management.commands import check_schema_floor as command

    def refuse(_using: str) -> None:
        raise schema_floor.SchemaFloorRefused("tap_grid records 0001_initial")

    monkeypatch.setattr(command, "check_schema_floor", refuse)
    with pytest.raises(CommandError) as refused:
        call_command("check_schema_floor")
    assert refused.value.returncode == schema_floor.REFUSED_EXIT_CODE == 3

    def crash(_using: str) -> None:
        raise RuntimeError("not a verdict")

    monkeypatch.setattr(command, "check_schema_floor", crash)
    with pytest.raises(RuntimeError):
        call_command("check_schema_floor")


# ---------------------------------------------------------------------------
# The grid data floor (0.10.0): grid data an older release wrote is refused, never upgraded
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-boot-schema-floor-8")
def test_grid_data_from_before_0_10_is_refused_naming_the_latest_migration() -> None:
    recorded = [("tap_grid", "0001_baseline"), ("tap_grid", "0004_batch_version_3"), ("tap_web", "0001_baseline")]
    assert schema_floor.pre_grid_data_floor(recorded) == "0004_batch_version_3"
    message = schema_floor.grid_data_message("0004_batch_version_3")
    assert "breaking change" in message
    assert GRID_DATA_FLOOR in message and GRID_DATA_FLOOR == "0.10.0"
    assert "0004_batch_version_3" in message and "0005_grid_data_floor" in message
    assert "Back up this data first" in message and schema_floor.UPGRADE_NOTE in message
    assert "Nothing has been migrated or written" in message


@pytest.mark.spec("req-boot-schema-floor-8")
def test_an_empty_0_9_install_with_recorded_migrations_is_refused_too() -> None:
    """No grid row, but migrations recorded: an older release migrated it, so the cure is the same reset."""
    assert schema_floor.pre_grid_data_floor([("tap_grid", "0001_baseline")]) == "0001_baseline"


@pytest.mark.spec("req-boot-schema-floor-9")
def test_a_fresh_database_and_a_0_10_database_pass_the_grid_data_floor() -> None:
    assert schema_floor.pre_grid_data_floor([]) is None
    assert schema_floor.pre_grid_data_floor([("tap_web", "0001_baseline")]) is None  # no tap_grid row: fresh
    assert schema_floor.pre_grid_data_floor([("tap_grid", "0001_baseline"), schema_floor.GRID_DATA_MARKER]) is None


@pytest.mark.spec("req-boot-schema-floor-9")
@pytest.mark.django_db
def test_the_marker_is_on_disk_and_this_suite_s_database_records_it() -> None:
    from django.db.migrations.loader import MigrationLoader

    assert schema_floor.GRID_DATA_MARKER in MigrationLoader(None, ignore_no_migrations=True).disk_migrations
    assert schema_floor.GRID_DATA_MARKER[1] in (_recorded_by_app().get("tap_grid") or set())


@pytest.mark.spec("req-boot-schema-floor-8")
@pytest.mark.django_db
def test_the_same_database_without_the_marker_is_refused_with_the_refusal_status() -> None:
    """This suite's database, made to look as a 0.9 grid does: every tap_grid row but the marker."""
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    recorder = MigrationRecorder(connection)
    recorder.record_unapplied(*schema_floor.GRID_DATA_MARKER)
    with pytest.raises(schema_floor.SchemaFloorRefused, match="older than 0.10.0"):
        schema_floor.check_schema_floor()
    with pytest.raises(CommandError) as refused:
        call_command("check_schema_floor")
    assert refused.value.returncode == schema_floor.REFUSED_EXIT_CODE
    assert "docs/upgrading-to-0.10.md" in str(refused.value)


@pytest.mark.spec("req-boot-schema-floor-10")
@pytest.mark.django_db
def test_a_migrate_run_by_hand_is_refused_before_it_records_the_marker() -> None:
    """A hand-run migrate on a 0.9 grid would apply the empty marker and pass every later boot."""
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    recorder = MigrationRecorder(connection)
    recorder.record_unapplied(*schema_floor.GRID_DATA_MARKER)
    with pytest.raises(CommandError) as refused:
        call_command("migrate", "tap_grid", verbosity=0)
    assert refused.value.returncode == schema_floor.REFUSED_EXIT_CODE
    assert "older than 0.10.0" in str(refused.value)
    assert schema_floor.GRID_DATA_MARKER not in recorder.applied_migrations()
