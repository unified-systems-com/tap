"""The upgraded road of tap.schema_parity (req-boot-upgrade-parity).

The comparison rules are pinned on synthetic snapshots, without a database. Then the road itself
runs in pre-R mode (req-boot-upgrade-parity-6): a source built from the current models with the
upgrade probe at its ``source`` variant, populated through the service and GRIFT surface, minted
into a versioned fixture, replayed, and upgraded by the probe's representative ``0002``. It must
pass with the transform declared, and FAIL on the same migration with one undeclared write more,
so its pass is not vacuous. These build scratch databases on the stack's server, as the nightly
does (about a minute and a half together).
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tap import schema_parity
from tap.migration_transforms import (
    Drop,
    Transform,
    TransformDeclarationError,
    declared,
    dropped_columns,
    exempt_columns,
)
from tap.schema_parity import Meaning
from tap_boot.tests import upgrade_probe

TABLE = "validation_sample__sample_node"


def _meaning(rows: dict[str, dict[str, dict[str, str]]], migrations: set[tuple[str, str]] | None = None) -> Meaning:
    return Meaning(rows=rows, migrations=migrations if migrations is not None else {("app", "0001_initial")})


_ROW = {"id": "1", "description": '"before"', "updated_at": '"2026-11-28 10:00:00+00:00"'}


@pytest.mark.spec("req-boot-upgrade-parity-2")
def test_an_unchanged_database_means_the_same() -> None:
    held = _meaning({TABLE: {"id=1": dict(_ROW)}})
    assert schema_parity.compare_meaning(held, held) == ([], [])


@pytest.mark.spec("req-boot-upgrade-parity-2")
def test_a_timestamp_is_meaning() -> None:
    """The from-zero roads skip timestamps; an upgrade of the same rows may not change one."""
    after = _meaning({TABLE: {"id=1": {**_ROW, "updated_at": '"2026-11-28 11:00:00+00:00"'}}})
    problems, _ = schema_parity.compare_meaning(_meaning({TABLE: {"id=1": dict(_ROW)}}), after)
    assert problems == [
        f'{TABLE}.updated_at: changed in 1 row(s), e.g. key id=1: "2026-11-28 10:00:00+00:00" -> "2026-11-28 11:00:00+00:00"'
    ]


@pytest.mark.spec("req-boot-upgrade-parity-3")
def test_only_a_declared_column_is_exempt() -> None:
    before = _meaning({TABLE: {"id=1": dict(_ROW)}})
    after = _meaning({TABLE: {"id=1": {**_ROW, "description": '"after"'}}})
    assert schema_parity.compare_meaning(before, after)[0]
    exempt = {TABLE: {"description": ["probe.0002_marker"]}}
    problems, notes = schema_parity.compare_meaning(before, after, exempt)
    assert problems == []
    assert notes == [f"{TABLE}.description not compared: probe.0002_marker declares it transforms it"]
    # The same exemption does not cover another table's column of the same name.
    other = _meaning({"other": {"id=1": {"description": '"a"'}}})
    assert schema_parity.compare_meaning(other, _meaning({"other": {"id=1": {"description": '"b"'}}}), exempt)[0]


@pytest.mark.spec("req-boot-upgrade-parity-3")
def test_a_declaration_must_name_a_column_the_source_has() -> None:
    held = _meaning({TABLE: {"id=1": dict(_ROW)}})
    problems, _ = schema_parity.compare_meaning(held, held, {TABLE: {"no_such": ["probe.0002_marker"]}})
    assert problems == [f"probe.0002_marker declares a transform of {TABLE}.no_such, which source does not have"]


@pytest.mark.spec("req-boot-upgrade-parity-2")
def test_lost_and_added_rows_fail_outside_post_migrate_tables() -> None:
    before = _meaning({TABLE: {"id=1": dict(_ROW)}, "django_content_type": {}, "tap_new": {}})
    after = _meaning(
        {
            TABLE: {"id=2": {**_ROW, "id": "2"}},
            "django_content_type": {"id=9": {"id": "9", "model": '"probe"'}},
            "tap_seeded": {"id=1": {"id": "1"}},
            "tap_new": {},
        }
    )
    problems, notes = schema_parity.compare_meaning(before, after)
    assert f"{TABLE}: 1 row(s) lost, e.g. key id=1" in problems
    assert f"{TABLE}: 1 row(s) added, e.g. key id=2" in problems
    assert "tap_seeded: a new table with 1 row(s) a migration wrote (a model build cannot carry them)" in problems
    assert any(note.startswith("django_content_type: 1 row(s) added") for note in notes)
    strict, _ = schema_parity.compare_meaning(before, after, strict=True)
    # Strict sets nothing aside: the added row fails, named by what it names (NAMED_BY), not its id.
    assert 'django_content_type: 1 row(s) added, e.g. key app_label=, model="probe"' in strict


@pytest.mark.spec("req-boot-upgrade-parity-2")
@pytest.mark.parametrize("table", ["tap_entity_type", "tap_natural_key_recipe", "tap_spine_type_table"])
def test_the_type_rows_post_migrate_registers_for_an_added_model_are_noted_not_failed(table: str) -> None:
    """A migration that adds a model adds its type rows; changing or losing one still fails."""
    held = {"id=1": {"id": "1", "entity_type": '"collector"'}}
    before = _meaning({table: dict(held)})
    after = _meaning({table: {**held, "id=2": {"id": "2", "entity_type": '"action"'}}})
    problems, notes = schema_parity.compare_meaning(before, after)
    assert problems == []
    assert any(note.startswith(f"{table}: 1 row(s) added (post_migrate records") for note in notes)
    changed = _meaning({table: {"id=1": {"id": "1", "entity_type": '"emitter"'}}})
    assert schema_parity.compare_meaning(before, changed)[0] == [
        f'{table}.entity_type: changed in 1 row(s), e.g. key id=1: "collector" -> "emitter"'
    ]
    assert schema_parity.compare_meaning(after, before)[0] == [f"{table}: 1 row(s) lost, e.g. key id=2"]


def _django_rows(order: tuple[str, str]) -> dict[str, dict[str, dict[str, str]]]:
    """Content types and permissions for two added models, ids assigned in ``order``."""
    types = {
        f"id={10 + i}": {"id": str(10 + i), "app_label": '"tap_cares"', "model": f'"{m}"'} for i, m in enumerate(order)
    }
    permissions = {
        f"id={50 + i}": {
            "id": str(50 + i),
            "content_type_id": str(10 + i),
            "codename": f'"add_{m}"',
            "name": f'"Can add {m}"',
        }
        for i, m in enumerate(order)
    }
    return {"django_content_type": types, "auth_permission": permissions}


@pytest.mark.spec("req-boot-upgrade-parity-5")
def test_two_upgrades_match_django_rows_by_what_they_name_not_by_id() -> None:
    """Two reloads create two added models' rows in a different order; the ids are not meaning."""
    stock = _meaning(_django_rows(("action", "actionjob")))
    shallow = _meaning(_django_rows(("actionjob", "action")))
    assert schema_parity.compare_meaning(stock, shallow, strict=True)[0] == []
    renamed = _django_rows(("actionjob", "action"))
    renamed["auth_permission"]["id=50"]["name"] = '"Can append action job"'
    assert schema_parity.compare_meaning(stock, _meaning(renamed), strict=True)[0] == [
        'auth_permission.name: changed in 1 row(s), e.g. key content_type_id="tap_cares"."actionjob", '
        'codename="add_actionjob": "Can add actionjob" -> "Can append action job"'
    ]
    missing = _django_rows(("actionjob", "action"))
    del missing["auth_permission"]["id=51"]
    [problem] = schema_parity.compare_meaning(stock, _meaning(missing), strict=True)[0]
    assert problem.startswith('auth_permission: 1 row(s) lost, e.g. key content_type_id="tap_cares".')
    # The source-to-upgraded comparison still keys on the id: an upgrade must not renumber a held row.
    assert schema_parity.compare_meaning(stock, shallow)[0] != []


@pytest.mark.spec("req-boot-upgrade-parity-5")
def test_two_upgrades_may_differ_only_in_when_a_sync_wrote_a_row() -> None:
    """The upgrade-against-upgrade comparison sets a write time aside and nothing else."""
    row = {"id": "1", "entity_type": '"action"', "fingerprint": '"abc"', "synced_at": '"2026-01-01 00:00:01"'}
    stock = _meaning({"tap_natural_key_recipe": {"id=1": dict(row)}})
    later = _meaning({"tap_natural_key_recipe": {"id=1": {**row, "synced_at": '"2026-01-01 00:00:04"'}}})
    assert schema_parity.compare_meaning(stock, later, strict=True)[0] == []
    # The source-to-upgraded comparison still reads it: an upgrade must not touch a held row's.
    assert schema_parity.compare_meaning(stock, later)[0] == [
        'tap_natural_key_recipe.synced_at: changed in 1 row(s), e.g. key id=1: "2026-01-01 00:00:01" -> '
        '"2026-01-01 00:00:04"'
    ]
    other = _meaning({"tap_natural_key_recipe": {"id=1": {**row, "fingerprint": '"xyz"'}}})
    assert schema_parity.compare_meaning(stock, other, strict=True)[0] == [
        'tap_natural_key_recipe.fingerprint: changed in 1 row(s), e.g. key id=1: "abc" -> "xyz"'
    ]


@pytest.mark.spec("req-boot-upgrade-parity-2")
def test_a_dropped_table_column_or_recorded_migration_fails() -> None:
    before = _meaning({TABLE: {"id=1": dict(_ROW)}, "gone": {}}, {("app", "0001_initial"), ("app", "0002_x")})
    trimmed = {k: v for k, v in _ROW.items() if k != "description"}
    problems, _ = schema_parity.compare_meaning(before, _meaning({TABLE: {"id=1": trimmed}}))
    assert "gone: dropped by upgraded, with 0 row(s)" in problems
    assert f'{TABLE}.description: changed in 1 row(s), e.g. key id=1: "before" -> <column dropped>' in problems
    assert "django_migrations: app.0002_x recorded by source and lost by upgraded" in problems


@pytest.mark.spec("req-boot-upgrade-parity-3")
def test_a_transform_declaration_is_explicit() -> None:
    Transform(table=TABLE, columns=("description",), reason="why")
    for bad in (
        {"table": "", "columns": ("a",), "reason": "why"},
        {"table": TABLE, "columns": "description", "reason": "why"},
        {"table": TABLE, "columns": (), "reason": "why"},
        {"table": TABLE, "columns": ("a",), "reason": " "},
    ):
        with pytest.raises(TransformDeclarationError):
            Transform(**bad)

    class Listed:
        app_label, name = "app", "0002_x"
        tap_transforms = [Transform(table=TABLE, columns=("a",), reason="why")]

    with pytest.raises(TransformDeclarationError, match="app.0002_x"):
        declared(Listed)

    class Undeclared:
        pass

    assert declared(Undeclared) == ()


@pytest.mark.spec("req-boot-upgrade-parity-3")
def test_only_the_applied_migrations_declarations_count() -> None:
    declarations = {
        "app.0002_x": [{"table": TABLE, "columns": ["description"], "reason": "why"}],
        "app.0003_y": [{"table": TABLE, "columns": ["name"], "reason": "why"}],
    }
    assert exempt_columns(declarations, {"app.0002_x"}) == {TABLE: {"description": ["app.0002_x"]}}


@pytest.mark.spec("req-boot-upgrade-parity-8")
def test_a_declared_drop_is_checked_not_failed() -> None:
    """Q121a: a migration may drop a column that holds data if it declares the Drop."""
    before = _meaning({TABLE: {"id=1": dict(_ROW)}})
    trimmed = _meaning({TABLE: {"id=1": {k: v for k, v in _ROW.items() if k != "description"}}})
    drop = {TABLE: {"description": ["app.0004_run_report"]}}
    # Undeclared, the drop still fails (req-boot-upgrade-parity-2).
    assert schema_parity.compare_meaning(before, trimmed)[0]
    problems, notes = schema_parity.compare_meaning(before, trimmed, dropped=drop)
    assert problems == []
    assert notes == [f"{TABLE}.description dropped: app.0004_run_report declares it drops it"]
    # A declared drop the upgrade did not make fails, and so does one of a column the source lacks.
    assert schema_parity.compare_meaning(before, before, dropped=drop)[0] == [
        f"app.0004_run_report declares a drop of {TABLE}.description, which upgraded still has"
    ]
    assert schema_parity.compare_meaning(before, trimmed, dropped={TABLE: {"nope": ["app.0004_run_report"]}})[0] == [
        f"app.0004_run_report declares a drop of {TABLE}.nope, which source does not have",
        f'{TABLE}.description: changed in 1 row(s), e.g. key id=1: "before" -> <column dropped>',
    ]


@pytest.mark.spec("req-boot-upgrade-parity-8")
def test_a_transform_cannot_cover_a_drop() -> None:
    before = _meaning({TABLE: {"id=1": dict(_ROW)}})
    trimmed = _meaning({TABLE: {"id=1": {k: v for k, v in _ROW.items() if k != "description"}}})
    problems, _ = schema_parity.compare_meaning(before, trimmed, {TABLE: {"description": ["app.0004_x"]}})
    assert problems == [
        f"app.0004_x declares a transform of {TABLE}.description, which upgraded dropped (declare a Drop)"
    ]


@pytest.mark.spec("req-boot-upgrade-parity-8")
def test_drops_and_transforms_are_listed_apart() -> None:
    drop = Drop(table=TABLE, columns=("summary",), reason="why")
    assert drop.as_json() == {"kind": "drop", "table": TABLE, "columns": ["summary"], "reason": "why"}
    with pytest.raises(TransformDeclarationError):
        Drop(table=TABLE, columns=("summary",), reason="")

    class Declares:
        app_label, name = "app", "0004_x"
        tap_transforms = (drop, Transform(table=TABLE, columns=("status",), reason="why"))

    declarations = {"app.0004_x": [t.as_json() for t in declared(Declares)]}
    assert dropped_columns(declarations, {"app.0004_x"}) == {TABLE: {"summary": ["app.0004_x"]}}
    assert exempt_columns(declarations, {"app.0004_x"}) == {TABLE: {"status": ["app.0004_x"]}}
    # A declaration listed before kinds existed is a transform.
    assert exempt_columns({"app.0002": [{"table": TABLE, "columns": ["a"], "reason": "w"}]}, {"app.0002"}) == {
        TABLE: {"a": ["app.0002"]}
    }


def test_main_routes_the_upgraded_road(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, object]] = []

    def upgraded(prefix: str, **kw: object) -> int:
        calls.append(("upgraded", kw))
        return 0

    def mint(prefix: str, out: Path, **kw: object) -> int:
        calls.append(("mint", out))
        return 0

    monkeypatch.setattr(schema_parity, "upgraded", upgraded)
    monkeypatch.setattr(schema_parity, "mint", mint)
    assert schema_parity.main(["--upgraded", "--source-dump", str(tmp_path)]) == 0
    assert schema_parity.main(["--mint-fixture", str(tmp_path)]) == 0
    assert calls == [("upgraded", {"source_dump": tmp_path, "keep": False}), ("mint", tmp_path)]
    with pytest.raises(SystemExit):
        schema_parity.main(["--source-dump", str(tmp_path)])


@pytest.mark.parametrize("flag", ["--mint-fixture", "--source-dump"])
def test_a_fixture_directory_outside_the_checkout_and_temp_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    """Neither road takes an arbitrary host path from argv (S8707, PR# 1409 - tap review)."""
    monkeypatch.setattr(schema_parity, "upgraded", lambda *a, **k: pytest.fail("ran"))
    monkeypatch.setattr(schema_parity, "mint", lambda *a, **k: pytest.fail("ran"))
    outside = schema_parity.REPO_ROOT.parent / "not-the-checkout"
    argv = [flag, str(outside)] if flag == "--mint-fixture" else ["--upgraded", flag, str(outside)]
    with pytest.raises(SystemExit):
        schema_parity.main(argv)
    assert "must be inside this checkout" in capsys.readouterr().err
    assert schema_parity.contained_dir(schema_parity.REPO_ROOT / ".." / "x") is None
    assert schema_parity.contained_dir(schema_parity.REPO_ROOT / "fixtures") == schema_parity.REPO_ROOT / "fixtures"


# --- the road itself, in pre-R mode -----------------------------------------------------------

_PROBE = {"DJANGO_SETTINGS_MODULE": upgrade_probe.SETTINGS}


def _env(variant: str) -> dict[str, str]:
    return {**_PROBE, upgrade_probe.ENV: variant}


def _needs_a_server() -> None:
    if not os.environ.get("DATABASE_URL") or shutil.which("pg_dump") is None or shutil.which("pg_restore") is None:
        pytest.fail("the upgraded road needs DATABASE_URL naming the stack's server, and pg_dump/pg_restore on PATH")


@pytest.fixture(scope="module")
def minted(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A populated source at the probe's ``source`` variant, minted once and replayed by each test."""
    _needs_a_server()
    out = tmp_path_factory.mktemp("upgrade-fixture")
    assert schema_parity.mint(f"tap_upgrade_t{os.getpid()}", out, env=_env(upgrade_probe.SOURCE)) == 0
    yield out


@pytest.mark.spec("req-boot-upgrade-parity-4", "req-boot-upgrade-parity-6")
def test_a_minted_fixture_records_its_version(minted: Path) -> None:
    from tap_boot.upgrade_fixture import FIXTURE_VERSION

    manifest = json.loads((minted / schema_parity.MANIFEST).read_text())
    assert manifest["fixture_version"] == FIXTURE_VERSION
    assert (minted / manifest["dump"]).is_file()
    assert "tap_upgrade_probe.0001_baseline" in manifest["migrations"]
    assert "tap_upgrade_probe.0002_marker" not in manifest["migrations"]


@pytest.mark.spec("req-boot-upgrade-parity-1", "req-boot-upgrade-parity-5", "req-boot-upgrade-parity-6")
def test_a_declared_transform_upgrades_cleanly(minted: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = schema_parity.upgraded(
        f"tap_upgrade_t{os.getpid()}",
        source_env=_env(upgrade_probe.SOURCE),
        head_env=_env(upgrade_probe.HEAD),
        source_dump=minted,
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "upgrade applied 1 migration(s): tap_upgrade_probe.0002_marker" in out
    assert f"{TABLE}.description not compared: tap_upgrade_probe.0002_marker declares it transforms it" in out


@pytest.mark.spec("req-boot-upgrade-parity-2", "req-boot-upgrade-parity-6")
def test_a_corrupting_migration_fails_the_meaning_check(minted: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = schema_parity.upgraded(
        f"tap_upgrade_t{os.getpid()}",
        source_env=_env(upgrade_probe.SOURCE),
        head_env=_env(upgrade_probe.CORRUPT),
        source_dump=minted,
    )
    out = capsys.readouterr().out
    assert rc == 1, out
    meaning = out.split("::error::the populated fixture lost its meaning in the upgrade:\n", 1)[1]
    assert meaning.startswith("tap_entity.updated_at: changed in "), out
    assert "schema differs" not in out  # the schema is right; only the data is not


# ---------------------------------------------------------------------------
# The grid data floor (req-boot-schema-floor-8): a release whose data predates it is refused, not upgraded
# ---------------------------------------------------------------------------


def _manifest(tmp_path: Path, *, tap_version: str, migrations: list[str]) -> Path:
    (tmp_path / schema_parity.MANIFEST).write_text(json.dumps({"tap_version": tap_version, "migrations": migrations}))
    return tmp_path


@pytest.mark.spec("req-boot-schema-floor-8")
def test_a_fixture_without_the_marker_is_checked_for_the_refusal(tmp_path: Path) -> None:
    old = _manifest(tmp_path, tap_version="0.9.2", migrations=["tap_grid.0001_baseline", "tap_grid.0004_batch_version_3"])
    assert schema_parity._minted_below_grid_data_floor(old) == "0.9.2"


@pytest.mark.spec("req-boot-schema-floor-9")
def test_a_fixture_with_the_marker_runs_parity_whatever_its_version_string(tmp_path: Path) -> None:
    """A development head records the marker while pyproject still names the last release."""
    head = _manifest(tmp_path, tap_version="0.9.2", migrations=["tap_grid.0001_baseline", "tap_grid.0005_grid_data_floor"])
    assert schema_parity._minted_below_grid_data_floor(head) is None
    assert schema_parity._minted_below_grid_data_floor(None) is None


@pytest.mark.spec("req-boot-schema-floor-8")
def test_the_refusal_check_passes_only_on_exit_3_with_the_floor_and_the_note(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess

    def answer(code: int, text: str) -> Any:
        return lambda *_a, **_k: subprocess.CompletedProcess([], code, stdout="", stderr=text)

    said = "This database holds grid data written by a TAP release older than 0.10.0 ... docs/upgrading-to-0.10.md"
    monkeypatch.setattr(schema_parity, "_manage", answer(3, said))
    assert schema_parity._refused_at_grid_data_floor("src", {}, "0.9.2") == 0
    monkeypatch.setattr(schema_parity, "_manage", answer(0, "Schema floor: no TAP-owned migration history"))
    assert schema_parity._refused_at_grid_data_floor("src", {}, "0.9.2") == 1
    assert "did not refuse grid data from tap 0.9.2" in capsys.readouterr().out
    monkeypatch.setattr(schema_parity, "_manage", answer(3, "predates TAP 0.6.0"))  # the other floor's refusal
    assert schema_parity._refused_at_grid_data_floor("src", {}, "0.9.2") == 1
