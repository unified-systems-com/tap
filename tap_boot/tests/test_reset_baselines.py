"""The migration reset refuses to lose what the models cannot carry (req-boot-reset-baselines)."""

from __future__ import annotations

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
def test_every_in_repository_app_is_reset_to_one_baseline_with_nothing_to_carry() -> None:
    targets = reset_baselines.targets()
    assert {"tap_auth", "tap_cares", "tap_files", "tap_grid", "tap_viz", "tap_web", "validation_sample"} <= {
        t.label for t in targets
    }
    for target in targets:
        assert [p.name for p in target.chain()] == [f"{BASELINE}.py"], target.label
    assert reset_baselines.verify(targets) == []
    labels = {t.label for t in targets}
    assert reset_baselines.effects(reset_baselines._chain_migrations(labels)) == []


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
