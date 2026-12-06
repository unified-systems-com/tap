"""Every version a type's chain declares is applied by a migration: checked by running them.

``req-grid-entity-model-version`` rule 35 (Issue# 1749 - tap). A type's version is raised, its
step is declared, and nothing records the version on a grid that already holds the type. The
grid's catalog then stays behind its rows until a later version of the same type is applied
through the adapter, which finds the catalog behind and refuses, and boot aborts on every grid
older than the raise (Issue# 1717 - tap).

This used to be a guard that read the migrations' source and decided which calls Django would
run. Five reviews each found a call it counted that never runs. So the fact is checked here
instead, by upgrading a grid: code that never runs moves nothing.

**The grid that is upgraded** (``upgraded``, built once for the module). A database of its own
is created empty, beside the test database, and Django's executor migrates it to the first
migration of every core app that declares a chain (``0001_baseline``: the compatibility floor,
which is where each chain's ``oldest`` was the type's version). The catalog is then written as
a grid of that age has it, every type with a link at its chain's floor, through the catalog
model as that migration state has it. The executor then migrates those apps to their last
migration, and the catalog is read.

**What each migration sees.** The schema its predecessors left, as on a grid being upgraded:
every migration after the baseline runs once, in dependency order, schema and data alike. No
migration is replayed against a later schema (the first form of this test un-recorded the
data migrations of a fully migrated database and ran them again, so an old one ran against
the final tables; Codex on PR# 1752 - tap). The carrying migrations a repair names
(``carried_by``) are in ``django_migrations`` because they ran here.

**What is not covered.**

- Rows. The tables are empty: no row in an old shape is built, because a row-level proof needs
  the row as an old release wrote it (``tap_cares/tests/test_run_versions_recorded.py`` builds
  those for the versions that have them, and the upgrade lane, ``tap.schema_parity --upgraded``,
  upgrades a populated grid). A step that would refuse or miswrite a row is not caught here; a
  version no migration applies is.
- Plugin apps. Only core's apps are migrated and only core's chains are judged: an app loaded
  as a plugin (``settings.TAP_PLUGINS_APPS``) is left out, and so is every migration nothing
  core depends on. A plugin's chain needs this check in the plugin's own repository.
- A grid older than the floor, which core does not upgrade (``tap.compat_floor``).
- A type first declared after the floor is staged with a catalog row at its floor from the
  start, before the migration that creates its table has run. A real grid gets that row at the
  first start after the table exists. The migrations between do not read it.

Three tests, and what each can and cannot show:

- the freshly built test database agrees with every declared version. This proves little about
  migrations: a database built from nothing has no catalog row for a type until the type is
  registered, and registration records the version the class declares
  (``tap_grid.model_version.register_type``). It is here to catch a catalog that disagrees for
  any other reason, and to name every type at once;
- the upgraded grid is at every declared version. This is the case that matters;
- a declared version no migration applies is named: one more link on a real chain, judged
  against the same upgraded grid. It proves the comparison, not the upgrade: the proof that a
  migration which does not run is noticed is made by hand (move a migration's ``RunPython``
  into a branch Django does not select, and the second test fails), recorded in the commit
  that introduced this form.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from tap_grid import model_version, version_links
from tap_grid.version_links import SPINE, Step, TypeLinks

pytestmark = pytest.mark.django_db


def _declared_chains() -> dict[str, TypeLinks]:
    """Every chain a core app declares, by type slug. The spine's has no catalog row."""
    version_links.links_for(SPINE)  # discovery, once per process
    core = {slug for module in _links_modules() for slug in _chains_of(module)}
    return {slug: chain for slug, chain in version_links._declared.items() if slug != SPINE and slug in core}


def _top(chain: TypeLinks) -> int:
    """The version a chain arrives at: its last link, or its floor where it has none."""
    return max(chain.links) if chain.links else chain.oldest


@dataclass(frozen=True)
class Upgraded:
    """What upgrading a grid from the floor left in its catalog, and what ran to get there."""

    #: Type slug -> the version the catalog records after the upgrade (None: no catalog row).
    applied: Mapping[str, int | None]
    #: The migrations the upgrade ran after the catalog was staged, in order.
    ran: tuple[tuple[str, str], ...]


@contextmanager
def _a_database_of_its_own() -> Iterator[None]:
    """Point the default connection at a new, empty database for the block, then drop it.

    Created and dropped the way the parity lane makes its scratch databases
    (``tap.schema_parity``): beside the test database, named after it, so each xdist worker has
    its own.
    """
    from tap.schema_parity import _recreate

    home = connection.settings_dict["NAME"]
    scratch = f"{home}_versions"
    connection.close()
    _recreate(scratch)
    connection.settings_dict["NAME"] = scratch
    try:
        yield
    finally:
        connection.close()
        connection.settings_dict["NAME"] = home
        _recreate(scratch, drop_only=True)


def upgrade_from_the_floor(chains: Mapping[str, TypeLinks]) -> Upgraded:
    """Upgrade a grid at the compatibility floor to the present, and read its catalog.

    See the module's docstring for the state each migration sees and what is not covered.
    """
    stepped = {slug: chain for slug, chain in chains.items() if chain.links}
    labels = sorted(module.rpartition(".")[0].rpartition(".")[2] for module in _links_modules())
    with _a_database_of_its_own():
        executor = MigrationExecutor(connection)
        floor = [node for label in labels for node in sorted(executor.loader.graph.root_nodes(label))]
        state = executor.migrate(floor)
        # The catalog as that migration state has it: no column a later migration adds is named.
        catalog = state.apps.get_model("tap_grid", "EntityType")
        with transaction.atomic():
            for slug, chain in sorted(stepped.items()):
                catalog.objects.update_or_create(slug=slug, defaults={"name": slug, "model_version": chain.oldest})
        executor = MigrationExecutor(connection)
        present = [node for label in labels for node in sorted(executor.loader.graph.leaf_nodes(label))]
        ran = tuple((migration.app_label, migration.name) for migration, _backwards in executor.migration_plan(present))
        executor.migrate(present)
        return Upgraded({slug: model_version.applied_version(slug) for slug in stepped}, ran)


def lagging_catalog_problems(chains: Mapping[str, TypeLinks], upgraded: Upgraded) -> list[str]:
    """Each chain with a link whose last version the upgraded grid's catalog does not record."""
    problems = []
    for slug, chain in sorted(chains.items()):
        if not chain.links:
            continue
        applied = upgraded.applied.get(slug)
        if applied != _top(chain):
            problems.append(
                f"{slug}: its chain declares version {_top(chain)}, and a grid whose catalog is at the floor "
                f"({chain.oldest}) is left at {applied} by the migrations. No migration that runs applies "
                f"version{'s' if _top(chain) - (applied or 0) > 1 else ''} "
                f"{', '.join(str(v) for v in range((applied or chain.oldest) + 1, _top(chain) + 1))} "
                "(tap_grid.version_migration.apply_version in a migration of its own, rule 18)."
            )
    return problems


@pytest.fixture(scope="module")
def upgraded(django_db_setup: Any, django_db_blocker: Any) -> Upgraded:
    """One grid upgraded from the floor, for every test here that judges it."""
    with django_db_blocker.unblock():
        return upgrade_from_the_floor(_declared_chains())


def _chains_of(module: str) -> Mapping[str, Any]:
    import sys

    return dict(getattr(sys.modules[module], version_links.LINKS_NAME))


def _links_modules() -> list[str]:
    """The ``<app>.model_links`` modules discovery found in core's apps (not in an app loaded as a plugin)."""
    import sys

    from django.apps import apps
    from django.conf import settings

    plugins = set(settings.TAP_PLUGINS_APPS)  # AppConfig dotted paths
    return [
        f"{config.name}.{version_links.LINKS_MODULE}"
        for config in apps.get_app_configs()
        if f"{type(config).__module__}.{type(config).__qualname__}" not in plugins
        and isinstance(
            getattr(sys.modules.get(f"{config.name}.{version_links.LINKS_MODULE}"), version_links.LINKS_NAME, None),
            Mapping,
        )
    ]


def _declared_now(slug: str) -> int | None:
    """The version the installed code declares for a type; None where no installed code defines it."""
    from tap_grid.registry import get_model_class, list_entity_types

    if slug in list_entity_types():
        return model_version.declared_version(get_model_class(slug))
    if model_version.edge_declared(slug):
        return model_version.declared_edge_version(slug)
    return None


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_the_catalog_of_a_migrated_database_agrees_with_every_declared_version() -> None:
    from tap_grid.models import EntityType

    behind = []
    for slug, applied in sorted(EntityType.objects.values_list("slug", "model_version")):
        declared = _declared_now(slug)
        if declared is not None and applied != declared:
            behind.append(f"{slug}: the code declares version {declared}, the catalog records {applied}")
    assert not behind, "\n".join(behind)


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_every_chain_arrives_at_the_version_its_type_declares() -> None:
    """The chain's last link is the declared version: what the lagging test measures against."""
    wrong = []
    for slug, chain in sorted(_declared_chains().items()):
        declared = _declared_now(slug)
        if declared is not None and _top(chain) != declared:
            wrong.append(f"{slug}: the code declares version {declared}, its chain arrives at {_top(chain)}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_grid_whose_catalog_lags_is_carried_to_every_declared_version(upgraded: Upgraded) -> None:
    chains = _declared_chains()
    assert any(chain.links for chain in chains.values()), "no chain declares a link: nothing was checked"
    assert upgraded.ran, "the upgrade ran no migration: nothing was checked"
    problems = lagging_catalog_problems(chains, upgraded)
    assert not problems, "\n".join(problems)


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_declared_version_no_migration_applies_is_named(upgraded: Upgraded) -> None:
    """The seeded defect: one more link on a real chain, and no migration for it."""

    def unchanged(record: dict[str, Any]) -> dict[str, Any]:
        return record

    chains = _declared_chains()
    real = chains["collection_job"]
    seeded = dict(chains)
    seeded["collection_job"] = TypeLinks({**real.links, _top(real) + 1: Step(unchanged)}, oldest=real.oldest)

    problems = lagging_catalog_problems(seeded, upgraded)

    assert len(problems) == 1, problems
    assert problems[0].startswith(f"collection_job: its chain declares version {_top(real) + 1}")
    assert f"is left at {_top(real)} by the migrations" in problems[0]
    assert f"applies version {_top(real) + 1} " in problems[0]
