"""Reset every in-repository TAP app's migration chain to one ``0001_baseline`` (req-boot-reset-baselines).

The compatibility floor (``tap.compat_floor.COMPAT_FLOOR``) is where TAP's migration history starts
again: each TAP-owned app's chain is deleted and one ``0001_baseline`` is generated from the
models, with no ``replaces`` (plan D4). The boot's schema preflight (``tap_boot.schema_floor``)
looks for exactly that name. This module is the reset, written so it can be run again in one
command (``scripts/reset-baselines``) when a branch carrying more of the old chain merges first.

Which apps. Every installed app the preflight covers (``schema_floor.is_tap_owned``) whose
migrations package sits inside this repository: core's apps and the in-repository fixture plugins
(``tap_plugins/tests/fixtures/``). A plugin installed from its own repository is that
repository's to reset, and its chain depends on core's old names, so the run must not load one:
``scripts/reset-baselines`` names only the in-repository plugins in ``TAP_PLUGINS``.

What it refuses, before it deletes anything:

* the models and the chain disagree (``makemigrations --check``): the baseline would then capture
  a schema no migrated database has;
* an effect the models cannot carry, which the baseline would silently drop on every fresh
  install (plan D13): ``RunSQL``, ``CreateExtension`` and every ``RunPython`` not named in
  :data:`AUDITED` with the treatment that replaces it. A new one is classified by a person, in
  this table, before the reset can run.

Then it deletes each chain, runs ``makemigrations --name baseline`` for every app at once (so the
generated inter-app dependencies name each other's ``0001_baseline``), and checks the result:
``makemigrations --check`` is clean, every app has ``0001_baseline`` and no ``replaces``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tap_boot.schema_floor import BASELINE, is_tap_owned

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Every effect of the deleted chains that no model describes, with where its fresh-install
#: treatment lives (plan D13). Keyed (app, migration, operation, function or ``-``). Audited
#: 2026-11-28 against the chains at the reset: each ``RunPython`` transforms or deletes rows that
#: already exist, so on an empty database it does nothing; the one that also writes rows on an
#: empty database (``0010``'s recipe fingerprints) is repeated by a ``post_migrate`` hook on both
#: roads. No chain carried ``RunSQL``, ``CreateExtension``, a trigger or a view.
AUDITED: Mapping[tuple[str, str, str, str], str] = {
    ("tap_grid", "0005_entity_natural_key_clear", "RunPython", "clear_natural_keys"): (
        "transform: clears stored natural keys; nothing to clear on an empty database"
    ),
    ("tap_grid", "0010_entity_natural_key_backfill", "RunPython", "publish"): (
        "transform plus seed: re-derives stored keys and records each type's recipe fingerprint; "
        "the post_migrate hook tap_grid.spine_natural_key.sync_after_migrate does both on every road"
    ),
    ("tap_grid", "0012_dimensions_keyed_by_node", "RunPython", "forwards"): (
        "transform: re-keys stored dimensions by dimension node id; no rows on an empty database"
    ),
    ("tap_grid", "0023_spine_copies", "RunPython", "batch_to_version_2"): (
        "version restamp: apply_version('batch', 2) leaves an uncatalogued type alone; registration "
        "records the declared version (tap_grid.model_version.register_type)"
    ),
    ("tap_cares", "0003_spine_copies", "RunPython", "to_version_2"): (
        "version restamp: collection_job, schedule, schedule_fire to 2; registration records the declared version"
    ),
    ("tap_cares", "0005_run_configuration", "RunPython", "collector_to_version_2"): (
        "version restamp: collector to 2; registration records the declared version"
    ),
    ("tap_cares", "0006_collection_job_run_record", "RunPython", "collection_job_to_version_3"): (
        "version restamp: collection_job to 3; registration records the declared version"
    ),
    ("tap_cares", "0006_collection_job_run_record", "RunPython", "schedules_target_configurations"): (
        "version restamp: schedule to 3 and SCHEDULED_TARGET to 2; no stored value changes; registration records the declared version"
    ),
    ("tap_cares", "0007_emitter", "RunPython", "schedule_fire_to_version_3"): (
        "version restamp: schedule_fire to 3; registration records the declared version"
    ),
    ("tap_web", "0002_strip_uses_search_binding_key", "RunPython", "strip_search_id"): (
        "transform: strips a dead key from stored USES_SEARCH edges; no rows on an empty database"
    ),
    ("tap_web", "0003_drop_landing_page", "RunPython", "delete_landing_rows"): (
        "transform: deletes retired landing_page rows; no rows on an empty database"
    ),
    ("tap_viz", "0002_strip_uses_layout_binding_key", "RunPython", "strip_layout_id"): (
        "transform: strips a dead key from stored USES_LAYOUT edges; no rows on an empty database"
    ),
}


class ResetRefused(RuntimeError):
    """The reset would lose something, or would capture a schema the chain does not build."""


@dataclass(frozen=True)
class Target:
    """One app whose chain is reset: its label and its migrations directory."""

    label: str
    directory: Path

    def chain(self) -> list[Path]:
        return sorted(p for p in self.directory.glob("[0-9][0-9][0-9][0-9]_*.py"))


@dataclass(frozen=True)
class Effect:
    """One operation of a migration that no model describes."""

    app_label: str
    migration: str
    operation: str
    name: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.app_label, self.migration, self.operation, self.name)

    def describe(self) -> str:
        return f"{self.app_label}.{self.migration}: {self.operation} {self.name}"


def in_repository(directory: Path) -> bool:
    """Whether a migrations package is this repository's source, not an installed distribution.

    Inside the checkout is not enough: CI and the stack keep the venv under it (``/app/.venv``), so
    a plugin installed from its own repository's wheel also resolves below ``REPO_ROOT``, and
    resetting it would rewrite an installed package (PR# 1409 - tap core_ci line).
    """
    try:
        relative = directory.resolve().relative_to(REPO_ROOT)
    except ValueError:
        return False
    return not {"site-packages", "dist-packages"} & set(relative.parts)


def targets() -> list[Target]:
    """The installed TAP-owned apps whose migrations package lives in this repository, by label."""
    from django.apps import apps

    found: list[Target] = []
    for config in apps.get_app_configs():
        if not is_tap_owned(config.name, config.path):
            continue
        directory = Path(config.path).resolve() / "migrations"
        if not (directory / "__init__.py").exists():
            continue
        if not in_repository(directory):
            continue  # a plugin installed from its own repository resets there
        found.append(Target(config.label, directory))
    return sorted(found, key=lambda t: t.label)


def outside_plugins() -> list[str]:
    """Installed TAP-owned apps with migrations outside this repository. Their chains name core's old migrations."""
    from django.apps import apps

    inside = {t.label for t in targets()}
    outside: list[str] = []
    for config in apps.get_app_configs():
        if config.label in inside or not is_tap_owned(config.name, config.path):
            continue
        if (Path(config.path) / "migrations" / "__init__.py").exists():
            outside.append(f"{config.label} ({config.path})")
    return sorted(outside)


def _operations(operations: Iterable[Any]) -> Iterator[Any]:
    from django.db.migrations.operations import SeparateDatabaseAndState

    for operation in operations:
        if isinstance(operation, SeparateDatabaseAndState):
            yield from _operations(operation.database_operations)
        else:
            yield operation


def effects(migrations: Iterable[tuple[str, str, Any]]) -> list[Effect]:
    """The operations no model describes, over (app, name, migration) triples."""
    from django.contrib.postgres.operations import CreateExtension
    from django.db.migrations.operations import RunPython, RunSQL

    found: list[Effect] = []
    for app_label, name, migration in migrations:
        for operation in _operations(migration.operations):
            if isinstance(operation, RunPython):
                found.append(
                    Effect(app_label, name, "RunPython", getattr(operation.code, "__name__", repr(operation.code)))
                )
            elif isinstance(operation, RunSQL):
                sql = operation.sql if isinstance(operation.sql, str) else repr(operation.sql)
                found.append(Effect(app_label, name, "RunSQL", " ".join(sql.split())[:60]))
            elif isinstance(operation, CreateExtension):
                found.append(Effect(app_label, name, "CreateExtension", operation.name))
    return sorted(found, key=lambda e: e.key)


def unaudited(found: Iterable[Effect], audited: Mapping[tuple[str, str, str, str], str] | None = None) -> list[Effect]:
    """The effects with no fresh-install treatment named in ``audited`` (default :data:`AUDITED`).

    ``RunSQL`` and ``CreateExtension`` are always returned: the baseline would have to carry
    them as an explicit operation, which this reset does not write by itself.
    """
    known = AUDITED if audited is None else audited
    return [e for e in found if e.operation != "RunPython" or e.key not in known]


def _chain_migrations(labels: set[str]) -> list[tuple[str, str, Any]]:
    import importlib

    from django.db.migrations.loader import MigrationLoader

    importlib.invalidate_caches()  # files this process just deleted or wrote
    loader = MigrationLoader(None, ignore_no_migrations=True)
    return [(app, name, migration) for (app, name), migration in loader.disk_migrations.items() if app in labels]


def _makemigrations(*labels: str, **options: Any) -> None:
    """``makemigrations`` over files only.

    Django's command also checks the connected database's recorded history against the files.
    The reset is about the files, and the database it happens to be connected to (a session
    stack's, migrated on the old chain) is exactly the kind the reset leaves behind, so that
    check would refuse every run after the deletion. It is switched off for this call alone.
    """
    from unittest import mock

    from django.core.management import call_command

    with mock.patch("django.db.migrations.loader.MigrationLoader.check_consistent_history"):
        call_command("makemigrations", *labels, verbosity=0, interactive=False, **options)


def _models_match_chain(labels: list[str]) -> bool:
    try:
        _makemigrations(*labels, check=True, dry_run=True)
    except SystemExit as exit_:
        return exit_.code in (0, None)
    return True


def check(chain_targets: list[Target]) -> list[Effect]:
    """Refuse a reset that would lose something. Returns the audited effects it drops, for the report."""
    outside = outside_plugins()
    if outside:
        raise ResetRefused(
            "plugins installed from their own repositories are loaded, and their migrations name core's "
            f"pre-reset chain: {', '.join(outside)}. Run with TAP_PLUGINS naming only the in-repository "
            "plugins (scripts/reset-baselines does)."
        )
    labels = [t.label for t in chain_targets]
    if not _models_match_chain(labels):
        raise ResetRefused(
            "the models and the migration chain disagree (makemigrations --check): a baseline generated "
            "now would build a schema no migrated database has. Generate and commit the missing migration "
            "on the old chain first, or confirm the change belongs in the baseline and generate it there."
        )
    found = effects(_chain_migrations(set(labels)))
    missing = unaudited(found)
    if missing:
        raise ResetRefused(
            "these migration effects are not carried by the models, and no fresh-install treatment is "
            "named for them (plan D13): "
            + "; ".join(e.describe() for e in missing)
            + ". Classify each in tap_boot.reset_baselines.AUDITED (a RunPython that only transforms "
            "existing rows, or the post_migrate hook that repeats it), or carry it into the baseline."
        )
    return [e for e in found if e.key in AUDITED]


def reset(chain_targets: list[Target]) -> dict[str, list[str]]:
    """Delete every target's chain and generate one ``0001_baseline`` each. Returns label -> new files."""
    import importlib

    for target in chain_targets:
        for path in target.chain():
            path.unlink()
    importlib.invalidate_caches()
    _makemigrations(*[t.label for t in chain_targets], name="baseline")
    return {t.label: [p.name for p in t.chain()] for t in chain_targets}


def verify(chain_targets: list[Target]) -> list[str]:
    """What is wrong with the generated baselines; empty when every app has one and the models agree."""
    problems: list[str] = []
    labels = {t.label for t in chain_targets}
    on_disk = {(app, name): migration for app, name, migration in _chain_migrations(labels)}
    for target in chain_targets:
        names = sorted(name for (app, name) in on_disk if app == target.label)
        if BASELINE not in names:
            problems.append(f"{target.label}: no {BASELINE} (has {names})")
        for name in names:
            migration = on_disk[(target.label, name)]
            if getattr(migration, "replaces", None):
                problems.append(f"{target.label}.{name}: declares replaces; a baseline replaces nothing")
            for app, dependency in migration.dependencies:
                if app in labels and dependency not in {"__first__", "__latest__"} and (app, dependency) not in on_disk:
                    problems.append(f"{target.label}.{name}: depends on {app}.{dependency}, which is not on disk")
    if not _models_match_chain(sorted(labels)):
        problems.append("makemigrations --check is not clean after the reset")
    return problems
