"""Every version a type's chain declares is applied by a migration: checked by running them.

``req-grid-entity-model-version`` rule 35 (Issue# 1749 - tap). A type's version is raised, its
step is declared, and nothing records the version on a grid that already holds the type. The
grid's catalog then stays behind its rows until a later version of the same type is applied
through the adapter, which finds the catalog behind and refuses, and boot aborts on every grid
older than the raise (Issue# 1717 - tap).

This used to be a guard that read the migrations' source and decided which calls Django would
run. Five reviews each found a call it counted that never runs. So the fact is checked here
instead: a catalog is put back where an older grid has it, the row-rewriting migrations are run
again by Django's own executor, and the catalog is read. Code that never runs moves nothing.

Two tests, and what each can and cannot show:

- the freshly migrated database agrees with every declared version. This proves little about
  migrations: a database migrated from nothing has no catalog row for a type until the type is
  registered, and registration records the version the class declares
  (``tap_grid.model_version.register_type``). It is here to catch a catalog that disagrees for
  any other reason, and to name every type at once;
- a lagging catalog is carried to the declared version. This is the case that matters. It is
  staged on the catalog only: no row in an old shape is built here, because a row-level proof
  needs the row as an old release wrote it (``tap_cares/tests/test_run_versions_recorded.py``
  builds those for the versions that have them). A step that would refuse or miswrite a row is
  therefore not caught here; a version no migration applies is.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.migrations import RunPython
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder

from tap_grid import model_version, version_links
from tap_grid.version_links import SPINE, Step, TypeLinks

pytestmark = pytest.mark.django_db


def _declared_chains() -> dict[str, TypeLinks]:
    """Every chain an installed app declares, by type slug. The spine's has no catalog row."""
    version_links.links_for(SPINE)  # discovery, once per process
    return {slug: chain for slug, chain in version_links._declared.items() if slug != SPINE}


def _top(chain: TypeLinks) -> int:
    """The version a chain arrives at: its last link, or its floor where it has none."""
    return max(chain.links) if chain.links else chain.oldest


def _row_rewriting_migrations(executor: MigrationExecutor, apps_with_links: set[str]) -> list[tuple[str, str]]:
    """The applied migrations of those apps that do nothing but run Python.

    A migration that rewrites rows does nothing else (req-boot-upgrade-parity-9), so these are
    the ones that can record a version, and they are the ones safe to run a second time: none
    creates a table or a column.
    """
    found = []
    for key, migration in sorted(executor.loader.disk_migrations.items()):
        if key[0] not in apps_with_links or key not in executor.loader.applied_migrations:
            continue
        if migration.operations and all(isinstance(operation, RunPython) for operation in migration.operations):
            found.append(key)
    return found


def lagging_catalog_problems(chains: Mapping[str, TypeLinks]) -> list[str]:
    """What is left behind when a grid at each chain's floor is migrated to the present.

    For every chain with a link: the catalog is put at the chain's floor, the row-rewriting
    migrations of the apps that declare chains are marked unapplied and run again through
    Django's executor, and the catalog is compared with the version the chain arrives at.
    """
    stepped = {slug: chain for slug, chain in chains.items() if chain.links}
    apps_with_links = {
        config_name for config_name in (module.rpartition(".")[0] for module in _links_modules()) if config_name
    }
    executor = MigrationExecutor(connection)
    replayed = _row_rewriting_migrations(executor, {name.rpartition(".")[2] for name in apps_with_links})
    recorder = MigrationRecorder(connection)
    with transaction.atomic():
        for slug, chain in stepped.items():
            model_version.set_applied_version(slug, chain.oldest)
        for app_label, name in replayed:
            recorder.record_unapplied(app_label, name)
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    # The plan is stated, not left to the executor to derive from the targets: asked for a leaf it
    # already holds as applied, it plans nothing for that app, and an unapplied ancestor would be
    # skipped. Every migration put back above is run, in the order a migrating grid runs them.
    plan = [
        (migration, backwards)
        for migration, backwards in executor.migration_plan(leaves, clean_start=True)
        if (migration.app_label, migration.name) in set(replayed)
    ]
    executor.migrate(leaves, plan=plan)

    problems = []
    for slug, chain in sorted(stepped.items()):
        applied = model_version.applied_version(slug)
        if applied != _top(chain):
            problems.append(
                f"{slug}: its chain declares version {_top(chain)}, and a grid whose catalog is at the floor "
                f"({chain.oldest}) is left at {applied} by the migrations. No migration that runs applies "
                f"version{'s' if _top(chain) - (applied or 0) > 1 else ''} "
                f"{', '.join(str(v) for v in range((applied or chain.oldest) + 1, _top(chain) + 1))} "
                "(tap_grid.version_migration.apply_version in a migration of its own, rule 18)."
            )
    return problems


def _links_modules() -> list[str]:
    """The ``<app>.model_links`` modules discovery found."""
    import sys

    from django.apps import apps

    return [
        f"{config.name}.{version_links.LINKS_MODULE}"
        for config in apps.get_app_configs()
        if isinstance(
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
def test_a_grid_whose_catalog_lags_is_carried_to_every_declared_version() -> None:
    chains = _declared_chains()
    assert any(chain.links for chain in chains.values()), "no chain declares a link: nothing was checked"
    problems = lagging_catalog_problems(chains)
    assert not problems, "\n".join(problems)


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_declared_version_no_migration_applies_is_named() -> None:
    """The seeded defect: one more link on a real chain, and no migration for it."""

    def unchanged(record: dict[str, Any]) -> dict[str, Any]:
        return record

    chains = _declared_chains()
    real = chains["collection_job"]
    seeded = dict(chains)
    seeded["collection_job"] = TypeLinks({**real.links, _top(real) + 1: Step(unchanged)}, oldest=real.oldest)

    problems = lagging_catalog_problems(seeded)

    assert len(problems) == 1, problems
    assert problems[0].startswith(f"collection_job: its chain declares version {_top(real) + 1}")
    assert f"is left at {_top(real)} by the migrations" in problems[0]
    assert f"applies version {_top(real) + 1} " in problems[0]
