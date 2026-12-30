"""The boot's schema preflight: refuse a database whose migration history predates the floor.

``req-boot-schema-floor`` in ``specs/spec-tap-boot-v0.md``. TAP resets its migration history once,
at the compatibility floor (``tap.compat_floor.COMPAT_FLOOR``): every TAP-owned app's chain starts
again at ``0001_baseline``. A database migrated before the reset records the old names
(``0001_initial`` and on), and a plain ``migrate`` would read those as already applied and run
nothing, or run the baseline on top of tables it already has. So before the boot chooses a road
(build from the models, or migrate), this preflight reads ``django_migrations`` and refuses such
a database by name, with the floor and the reload command.

Which apps it covers. Only the apps TAP owns, whose migration names TAP's reset changed:

* core's apps: a package that sits directly at the root of the core repository
  (``tap_grid``, ``tap_web``, …);
* each installed plugin's apps: an app under the ``tap_plugin`` namespace, which the pre-boot
  conformance gate holds every plugin to (``req-tap-plugin-arch-identity-3``).

Django's own apps (``auth``, ``contenttypes``, …), allauth and every other third-party app keep
their own migration names and are never checked.

What it decides, per covered app:

* no row recorded: a fresh install of that app (a new database, or a plugin added to a database
  already at the floor). It migrates normally;
* rows recorded, at least one of them in the app's baseline lineage: at or after the floor. It
  migrates normally. The lineage is ``0001_baseline`` and every migration on disk whose
  ``replaces`` names a member of the lineage, so a later squash of the baseline still counts;
* rows recorded and none in the lineage: the database predates the floor, and the boot refuses.

And per covered app, before any of that, what it carries on disk: an app with migrations on disk
and none of them in its baseline lineage ships a chain from before the floor, and the boot refuses
it whatever the database records. Without this a plugin that declares the floor but was never
reset (``0001_initial`` and on) would pass as a fresh app, migrate and write, and only be refused
on the next boot, when the cure is a reload (``req-boot-schema-floor-6``, PR# 1409 - tap review).
An app with no migrations on disk carries no chain and passes.

And once more for grid data, at the grid data floor (``tap.compat_floor.GRID_DATA_FLOOR``, 0.10.0):
a database that records ``tap_grid`` migrations but not :data:`GRID_DATA_MARKER`, the first migration
of the 0.10 line, holds grid data an older release wrote, and the boot refuses it, naming the latest
``tap_grid`` migration it records and the upgrade note. 0.10 breaks that data on purpose (owner
ruling 2026-12-29) and resets no chain, so this is judged by one marker, not by a lineage. A database
that records no ``tap_grid`` migration is fresh and passes; so an empty 0.9 install whose migrations
were recorded is refused too, and its cure is the same reset.

It refuses nothing else. A database written by a newer core than this code is refused at start
by ``tap_grid.spine_version.refuse_newer_database`` (``req-grid-entity-spine-version`` rule 2),
which this preflight leaves as it is. It reads the database and writes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, connections

from tap.compat_floor import COMPAT_FLOOR, GRID_DATA_FLOOR

logger = logging.getLogger(__name__)

#: The first migration of every TAP-owned app's chain from the floor on.
BASELINE = "0001_baseline"
#: Where a plugin's apps live (``tap.plugin_identity.NAMESPACE_PACKAGE``, held by the conformance gate).
PLUGIN_NAMESPACE = "tap_plugin"
#: How an operator reloads a database refused here.
RELOAD_COMMAND = (
    "drop this database and boot again, which builds it from the models at the floor, then re-seed "
    "(a session stack: `scripts/dc down -v && scripts/dc up -d` — this destroys the stack's data)"
)

#: The first migration of the 0.10 line: a database recording ``tap_grid`` migrations but not this one
#: holds grid data from before the grid data floor.
GRID_DATA_MARKER = ("tap_grid", "0005_grid_data_floor")
#: Where an operator refused at the grid data floor reads what to do, from the repository root.
UPGRADE_NOTE = "docs/upgrading-to-0.10.md"

#: The exit status of ``manage.py check_schema_floor`` when the floor refuses (req-boot-schema-floor-7).
#: Any other non-zero status means the preflight never reached a verdict (an import error in
#: ``django.setup()``, a database it could not reach), and the entrypoint says so instead of
#: blaming the database. Not 1 or 2: Python exits 1 on an uncaught exception and 2 on a usage error.
REFUSED_EXIT_CODE = 3

#: The core repository's root: tap_boot/schema_floor.py -> <repo>.
_CORE_ROOT = Path(__file__).resolve().parent.parent


class SchemaFloorRefused(ImproperlyConfigured):
    """The database records a TAP-owned app's migrations from before the floor."""


@dataclass(frozen=True)
class PreFloorApp:
    """One covered app whose recorded migrations hold nothing from its baseline lineage."""

    app_label: str
    recorded: tuple[str, ...]

    def describe(self) -> str:
        names = self.recorded
        shown = names[0] if len(names) == 1 else f"{names[0]} … {names[-1]}"
        return f"{self.app_label} ({len(names)} recorded: {shown})"


def is_tap_owned(app_name: str, app_path: str | Path) -> bool:
    """Whether an app is one TAP owns: a core package at the repository root, or a plugin app.

    ``app_name`` is the AppConfig's ``name`` (its dotted module) and ``app_path`` its ``path``.
    """
    if app_name == PLUGIN_NAMESPACE or app_name.startswith(f"{PLUGIN_NAMESPACE}."):
        return True
    return "." not in app_name and Path(app_path).resolve().parent == _CORE_ROOT


def covered_app_labels() -> set[str]:
    """The labels of the installed apps the preflight covers: core's and each installed plugin's."""
    from django.apps import apps

    return {config.label for config in apps.get_app_configs() if is_tap_owned(config.name, config.path)}


def baseline_lineage(app_label: str, disk_migrations: Mapping[tuple[str, str], Any]) -> set[str]:
    """``0001_baseline`` and every migration of the app on disk that replaces a member of the lineage."""
    lineage = {BASELINE}
    own = [(name, migration) for (app, name), migration in disk_migrations.items() if app == app_label]
    grew = True
    while grew:
        grew = False
        for name, migration in own:
            if name in lineage:
                continue
            replaced = {
                replaced_name for app, replaced_name in (getattr(migration, "replaces", None) or ()) if app == app_label
            }
            if replaced & lineage:
                lineage.add(name)
                grew = True
    return lineage


def pre_floor_apps(
    recorded: Iterable[tuple[str, str]],
    disk_migrations: Mapping[tuple[str, str], Any],
    covered: Iterable[str],
) -> list[PreFloorApp]:
    """The covered apps whose recorded migrations include none of their baseline lineage, by label.

    ``recorded`` is the database's ``django_migrations`` rows as (app, name); ``disk_migrations``
    is what this code carries, as Django's loader reads it from disk. An app with no row is not
    listed: it is a fresh install of that app.
    """
    by_app: dict[str, set[str]] = {}
    for app_label, name in recorded:
        by_app.setdefault(app_label, set()).add(name)
    found: list[PreFloorApp] = []
    for app_label in sorted(set(covered)):
        names = by_app.get(app_label)
        if not names:
            continue
        if names & baseline_lineage(app_label, disk_migrations):
            continue
        found.append(PreFloorApp(app_label, tuple(sorted(names))))
    return found


@dataclass(frozen=True)
class UnresetApp:
    """One covered app whose migrations on disk hold nothing from its baseline lineage."""

    app_label: str
    on_disk: tuple[str, ...]

    def describe(self) -> str:
        names = self.on_disk
        shown = names[0] if len(names) == 1 else f"{names[0]} … {names[-1]}"
        return f"{self.app_label} ({len(names)} on disk: {shown})"


def unreset_apps(disk_migrations: Mapping[tuple[str, str], Any], covered: Iterable[str]) -> list[UnresetApp]:
    """The covered apps that carry migrations on disk, none of them in their baseline lineage, by label."""
    found: list[UnresetApp] = []
    for app_label in sorted(set(covered)):
        names = {name for (app, name) in disk_migrations if app == app_label}
        if not names or names & baseline_lineage(app_label, disk_migrations):
            continue
        found.append(UnresetApp(app_label, tuple(sorted(names))))
    return found


def unreset_message(found: list[UnresetApp]) -> str:
    """The refusal of code that carries a pre-floor chain: which apps, the floor, and what to install."""
    apps_named = "; ".join(app.describe() for app in found)
    return (
        f"Installed code carries a migration chain from before TAP {COMPAT_FLOOR}: {apps_named} — none of "
        f"them is {BASELINE} or a migration that replaces it. Refused before anything migrates, so nothing "
        f"is written: install a release of each that resets its chain to {BASELINE} at {COMPAT_FLOOR} "
        "(req-boot-schema-floor)."
    )


def refusal_message(found: list[PreFloorApp]) -> str:
    """The refusal: which apps, the floor, and the reload command."""
    apps_named = "; ".join(app.describe() for app in found)
    return (
        f"This database's migration history predates TAP {COMPAT_FLOOR}, the oldest release TAP supports: "
        f"{apps_named} — none of them is {BASELINE} or a migration that replaces it. A database from "
        f"before {COMPAT_FLOOR} is not upgraded. To reload: {RELOAD_COMMAND} (req-boot-schema-floor)."
    )


def pre_grid_data_floor(recorded: Iterable[tuple[str, str]]) -> str | None:
    """The latest ``tap_grid`` migration recorded, when the database predates the grid data floor.

    ``None`` when no ``tap_grid`` migration is recorded (a fresh database) or the marker is.
    """
    app_label, marker = GRID_DATA_MARKER
    names = sorted(name for app, name in recorded if app == app_label)
    if not names or marker in names:
        return None
    return names[-1]


def grid_data_message(latest: str) -> str:
    """The refusal at the grid data floor: what the database holds, the floor, and where to read the cure."""
    return (
        f"This database holds grid data written by a TAP release older than {GRID_DATA_FLOOR}: it records "
        f"tap_grid migrations up to {latest} and not {GRID_DATA_MARKER[1]}. Upgrading to {GRID_DATA_FLOOR} is "
        f"a breaking change, and TAP {GRID_DATA_FLOOR} starts only on a fresh grid. Nothing has been migrated "
        f"or written. Back up this data first, then follow {UPGRADE_NOTE} (req-boot-schema-floor)."
    )


def _recorded(using: str) -> list[tuple[str, str]]:
    from django.db.migrations.recorder import MigrationRecorder

    recorder = MigrationRecorder(connections[using])
    if not recorder.has_table():
        return []
    return sorted(recorder.applied_migrations())


def _disk_migrations() -> Mapping[tuple[str, str], Any]:
    from django.db.migrations.loader import MigrationLoader

    # What this code carries, read from disk; no connection, so nothing here depends on the database.
    return MigrationLoader(None, ignore_no_migrations=True).disk_migrations


def check_schema_floor(using: str = DEFAULT_DB_ALIAS) -> None:
    """Refuse, with :class:`SchemaFloorRefused`, a database whose TAP-owned apps predate the floor.

    The one preflight the entrypoint (``manage.py check_schema_floor``) and the cold-boot gate run
    before either chooses a road, so it runs before ``migrate_from_models``, which migrates any
    non-empty database normally (``req-boot-schema-from-models-2``). Reads ``django_migrations``
    and writes nothing; a database with no migration table records nothing and passes.
    """
    disk = _disk_migrations()
    covered = covered_app_labels()
    unreset = unreset_apps(disk, covered)
    if unreset:
        raise SchemaFloorRefused(unreset_message(unreset))
    recorded = _recorded(using)
    found = pre_floor_apps(recorded, disk, covered)
    if found:
        raise SchemaFloorRefused(refusal_message(found))
    latest = pre_grid_data_floor(recorded)
    if latest is not None:
        raise SchemaFloorRefused(grid_data_message(latest))
    logger.info(
        "[ea1e] schema floor: %s holds no TAP-owned migration history from before %s, and no grid data from before %s",
        using,
        COMPAT_FLOOR,
        GRID_DATA_FLOOR,
    )
