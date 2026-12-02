"""The migration reset refuses to lose what the models cannot carry (req-boot-reset-baselines)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 — this interpreter + manage.py, no shell
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations

from tap_boot import reset_baselines
from tap_boot.schema_floor import BASELINE


def _transform(apps: Any, schema_editor: Any) -> None:
    """A stand-in data migration."""


def _migration(*operations: Any) -> Any:
    return SimpleNamespace(operations=list(operations))


@pytest.mark.spec("req-boot-reset-baselines-2")
def test_every_effect_the_models_cannot_carry_is_found_inside_separate_state_too() -> None:
    chain = [
        ("app_a", "0002_rows", _migration(migrations.RunPython(_transform))),
        (
            "app_a",
            "0003_sql",
            _migration(migrations.SeparateDatabaseAndState([migrations.RunSQL("CREATE VIEW v AS SELECT 1")])),
        ),
        ("app_b", "0001_trgm", _migration(TrigramExtension())),
    ]
    found = reset_baselines.effects(chain)
    assert [(e.app_label, e.migration, e.operation) for e in found] == [
        ("app_a", "0002_rows", "RunPython"),
        ("app_a", "0003_sql", "RunSQL"),
        ("app_b", "0001_trgm", "CreateExtension"),
    ]
    assert found[0].name == "_transform"


@pytest.mark.spec("req-boot-reset-baselines-2")
def test_only_a_classified_run_python_passes() -> None:
    chain = [
        ("app_a", "0002_rows", _migration(migrations.RunPython(_transform))),
        ("app_a", "0003_sql", _migration(migrations.RunSQL("CREATE TRIGGER t ..."))),
    ]
    found = reset_baselines.effects(chain)
    audited = {("app_a", "0002_rows", "RunPython", "_transform"): "transform: no rows on an empty database"}
    assert [e.operation for e in reset_baselines.unaudited(found, audited)] == ["RunSQL"]
    assert [e.operation for e in reset_baselines.unaudited(found, {})] == ["RunPython", "RunSQL"]
    # SQL is never passed by a classification: the baseline would have to carry it itself.
    assert reset_baselines.unaudited(found, {**audited, ("app_a", "0003_sql", "RunSQL", found[1].name): "x"})


@pytest.mark.spec("req-boot-reset-baselines-1")
@pytest.mark.django_db  # the fresh process checks against this test database, never the stack's own
def test_every_in_repository_app_is_reset_to_one_baseline_with_nothing_to_carry() -> None:
    targets = reset_baselines.targets()
    assert {"tap_auth", "tap_cares", "tap_files", "tap_grid", "tap_viz", "tap_web", "validation_sample"} <= {
        t.label for t in targets
    }
    # Every chain starts at its baseline. Ordinary migrations after it are how a later release
    # upgrades a database at the 0.6.0 floor, so they are allowed; what the reset proves is the
    # baseline itself (req-boot-reset-baselines-1, relaxed by Q111).
    for target in targets:
        assert target.chain() and target.chain()[0].name == f"{BASELINE}.py", target.label
    beside_the_models = [p for p in reset_baselines.verify(targets) if not p.startswith("makemigrations")]
    assert beside_the_models == []
    labels = {t.label for t in targets}
    baselines = [m for m in reset_baselines._chain_migrations(labels) if m[1] == BASELINE]
    assert {app for app, _, _ in baselines} == labels
    assert reset_baselines.effects(baselines) == []
    # The models-versus-chain half runs in a fresh process, as scripts/reset-baselines does: other
    # suites register throwaway models under core labels in this one (tap_grid/tests/test_validation.py
    # defines _DateSchemaModel and others as tap_grid models), which an in-process makemigrations
    # reads as new models once they have run (PR# 1409 - tap core_ci line, worker order).
    assert _makemigrations_check_in_a_fresh_process(sorted(labels)) == ""


@pytest.mark.spec("req-boot-reset-baselines-1")
def test_no_migration_after_a_baseline_rewrites_rows_beside_a_schema_change() -> None:
    """A later migration that rewrites rows does nothing else.

    On PostgreSQL the row updates queue trigger events, and Django builds a migration's indexes at
    its end, inside the same transaction, which PostgreSQL then refuses ("cannot CREATE INDEX ...
    because it has pending trigger events"). An empty test database never shows it; the upgrade
    lane did, on tap_cares 0002 (PR# 1459 - tap). Keeping the data change in its own migration is
    what lets a database at the floor upgrade by ``migrate``.
    """
    data_ops = (migrations.RunPython, migrations.RunSQL)
    labels = {t.label for t in reset_baselines.targets()}
    mixed = [
        f"{app}.{name}"
        for app, name, migration in reset_baselines._chain_migrations(labels)
        if name != BASELINE
        and any(isinstance(op, data_ops) for op in migration.operations)
        and not all(isinstance(op, data_ops) for op in migration.operations)
    ]
    assert mixed == []


def _makemigrations_check_in_a_fresh_process(labels: list[str]) -> str:
    """``makemigrations --check --dry-run`` for ``labels`` in a new interpreter; its output when not clean."""
    from django.db import connection

    db = connection.settings_dict
    url = f"postgres://{db['USER']}:{db['PASSWORD']}@{db['HOST']}:{db['PORT']}/{db['NAME']}"
    done = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — this interpreter, manage.py and app labels, no shell
        [sys.executable, "manage.py", "makemigrations", "--check", "--dry-run", *labels],
        cwd=reset_baselines.REPO_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=False,
    )
    return "" if done.returncode == 0 else done.stdout + done.stderr


@pytest.mark.spec("req-boot-reset-baselines-1")
def test_an_installed_package_under_the_checkout_is_not_in_the_repository() -> None:
    """A venv inside the checkout holds wheel-installed plugins; they are not this repo's to reset."""
    root = reset_baselines.REPO_ROOT
    assert reset_baselines.in_repository(root / "tap_grid" / "migrations")
    assert not reset_baselines.in_repository(
        root / ".venv" / "lib" / "python3.14" / "site-packages" / "tap_plugin" / "gryphon_playground" / "migrations"
    )
    assert not reset_baselines.in_repository(root.parent / "elsewhere" / "migrations")


@pytest.mark.spec("req-boot-reset-baselines-3")
def test_a_loaded_plugin_from_outside_the_repository_refuses_the_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reset_baselines, "outside_plugins", lambda: ["grid_fixtures (/venv/tap_plugin/grid_fixtures)"])
    with pytest.raises(reset_baselines.ResetRefused, match="grid_fixtures"):
        reset_baselines.check(reset_baselines.targets())
