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
a grid of that age has it, every type with a link at its chain's floor (or past its last
break, below), through the catalog
model as that migration state has it. The executor then migrates those apps to their last
migration, and the catalog is read. While they run, every write of an applied version is
noted: the type, the version the catalog held before, the version written, whether the
write was made by the adapter (``tap_grid.version_migration.apply_version``) or by something
else, and the migration the executor was applying when it was made (the executor's own
progress callback says which).

The database is named after the test database (``<name>_versions``), and the name is checked
before anything is created or dropped: PostgreSQL cuts a name to ``max_identifier_length``
bytes, read from the server, so a name longer than that could be another database's, the test
database's own among them. Such a name is refused, loudly; none is shortened.

**What is asked of the upgrade** (rules 18, 29 and 35). For every step of every chain, the
adapter applied it in a migration of the chain's own app: one write of the applied version,
from the version before the step to the step's version, made by the adapter while a migration
of the app whose ``model_links`` declares the chain was being applied. All the core apps are
upgraded together, so without that a step one app's migrations leave out would pass wherever
another app's happened to apply it; the guard this test replaced compared each app's chains
with that app's own migrations, and this keeps what it held. The adapter carries one version per call and refuses any other
start, so a chain of three steps is three applications, in one migration or in three. A
migration that writes a later version itself (``set_applied_version`` from the migration, or a
write that passes several versions at once) leaves the catalog where the chain arrives and is
still named, step by step, because no step it passed was applied. And the catalog ends at the
version the chain arrives at: that is asked of every chain with a link, a chain of breaks only
included.

**A declared break** (rule 14) is not a step, and no migration is asked for it: no step exists
across it, and the adapter refuses one. A grid at a version below a break is not carried past
it by any migration, so the upgrade stages a chain that has a break at its last break's
version, which is the oldest version a migration can still start from, and asks for the steps
after it. A chain of breaks only is staged where it arrives and asked for no application; its
catalog row must still be there, at that version, when the upgrade ends. The steps
before a chain's last break are not asked for: a grid that needs them meets the break next.
No core chain declares a break today; the rule is held by tests on chains made for it.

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

The tests, and what each can and cannot show:

- the freshly built test database has a catalog row at the declared version for every type
  core declares, a missing row named like a wrong one (a plugin's type is judged where it has
  a row, and not asked for one: its row is written when the plugin registers at a start). This proves little about
  migrations: a database built from nothing has no catalog row for a type until the type is
  registered, and registration records the version the class declares
  (``tap_grid.model_version.register_type``). It is here to catch a catalog that disagrees for
  any other reason, and to name every type at once;
- every chain arrives at the version its type's code declares;
- the upgraded grid had every step applied by the adapter and is at every declared version.
  This is the case that matters;
- the seeded defects, each judged against the same upgraded grid with one thing changed: one
  more link on a real chain; a step of a real chain whose application is taken away; two steps
  replaced by one write that passes both; a step applied by another app's migration, or
  outside any; and chains with breaks. They prove the judgement,
  not the upgrade: the proof that a migration which does not run, or which writes the version
  without the adapter, is noticed is made by hand (move a migration's ``RunPython`` into a
  branch Django does not select; replace a migration's adapter call with
  ``set_applied_version``), recorded in the commits that introduced each form;
- the name of the upgrade's database is refused where the server would cut it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from unittest.mock import patch

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from tap_grid import model_version, version_links
from tap_grid.version_links import SPINE, Break, Step, TypeLinks

pytestmark = pytest.mark.django_db


def _declared_chains() -> dict[str, TypeLinks]:
    """Every chain a core app declares, by type slug. The spine's has no catalog row."""
    version_links.links_for(SPINE)  # discovery, once per process
    core = {slug for module in _links_modules() for slug in _chains_of(module)}
    return {slug: chain for slug, chain in version_links._declared.items() if slug != SPINE and slug in core}


def _top(chain: TypeLinks) -> int:
    """The version a chain arrives at: its last link, or its floor where it has none."""
    return max(chain.links) if chain.links else chain.oldest


def _staged_at(chain: TypeLinks) -> int:
    """Where the upgrade starts a chain: its floor, or its last break's version where it has one.

    No migration carries a grid across a break (rule 14), so the version a break arrives at is
    the oldest one a migration can still start from.
    """
    breaks = [version for version, link in chain.links.items() if isinstance(link, Break)]
    return max(breaks) if breaks else chain.oldest


def _steps_asked_for(chain: TypeLinks) -> list[int]:
    """The versions a migration must apply through the adapter: every step after the staging point."""
    start = _staged_at(chain)
    return sorted(version for version, link in chain.links.items() if isinstance(link, Step) and version > start)


@dataclass(frozen=True)
class Write:
    """One write of a type's applied version made while the upgrade ran."""

    slug: str
    before: int | None  # what the catalog held when the write was made (None: no row)
    after: int
    by_adapter: bool  # made by tap_grid.version_migration.apply_version, and by nothing else
    #: The migration that was running when the write was made, as (app label, name); None where none was.
    during: tuple[str, str] | None = None


@dataclass(frozen=True)
class Upgraded:
    """What upgrading a grid from the floor left in its catalog, and what ran to get there."""

    #: Type slug -> the version the catalog records after the upgrade (None: no catalog row).
    applied: Mapping[str, int | None]
    #: The migrations the upgrade ran after the catalog was staged, in order.
    ran: tuple[tuple[str, str], ...]
    #: Every write of an applied version the upgrade made, in order.
    writes: tuple[Write, ...] = ()
    #: Type slug -> the label of the app whose ``model_links`` declares its chain.
    owners: Mapping[str, str] = field(default_factory=dict)


@contextmanager
def _noting_applied_versions(noted: list[Write], running: list[tuple[str, str]]) -> Iterator[None]:
    """Note every write of an applied version made in the block, who made it, and during which migration.

    ``running`` holds the migration the executor is applying, kept by ``_following`` below.

    ``set_applied_version`` is the one function that writes it (rule 3; any other write of the
    column is refused by the catalog's manager). It is wrapped where it is defined, and the
    adapter reaches it through that module at the time of the call, so the adapter's write is
    seen however a migration imported the adapter. The write is the adapter's when the frame
    that called is the adapter's own function. A migration that bound ``set_applied_version``
    by name before this block is not seen; its version then has no noted write and is named
    as not applied.
    """
    import sys

    from tap_grid import version_migration

    real = model_version.set_applied_version
    adapter = version_migration.apply_version.__code__

    def noting(type_slug: str, version: int, *, using: str = "default") -> None:
        before = model_version.applied_version(type_slug, using=using)
        real(type_slug, version, using=using)
        during = running[-1] if running else None
        noted.append(Write(type_slug, before, version, sys._getframe(1).f_code is adapter, during))

    with patch.object(model_version, "set_applied_version", noting):
        yield


def _following(running: list[tuple[str, str]]) -> Any:
    """The executor's own progress callback, keeping the migration it is applying in ``running``.

    Django calls it with ``apply_start`` before a migration's operations run and ``apply_success``
    after them, one migration at a time, so a write made in between was made by that migration.
    """

    def progress(action: str, migration: Any = None, fake: bool = False) -> None:
        if action == "apply_start":
            running.append((migration.app_label, migration.name))
        elif action == "apply_success":
            running.pop()

    return progress


def scratch_name(home: str, longest: int) -> str:
    """The name of the database the upgrade is made in, refused where it could name another one.

    PostgreSQL cuts an identifier to ``max_identifier_length`` bytes (63 as built by default:
    NAMEDATALEN - 1; it is the server's bound, read from the server, and no limit of this
    test's). A name longer than that is not the database it spells: cut, it can be the test
    database itself, which the next statement would drop. So a name that does not fit is refused
    here, before any statement, and no shorter one is made up.
    """
    scratch = f"{home}_versions"
    size = len(scratch.encode())
    if size > longest:
        raise RuntimeError(
            f"the version check will not create its database: the name {scratch!r} is {size} bytes, and this "
            f"server cuts a name to {longest} (max_identifier_length), so it could name another database, "
            f"the test database {home!r} among them. Give the test database a shorter name."
        )
    if scratch == home:
        raise RuntimeError(f"the version check will not create its database over the test database {home!r}")
    return scratch


@contextmanager
def _a_database_of_its_own() -> Iterator[None]:
    """Point the default connection at a new, empty database for the block, then drop it.

    Created and dropped the way the parity lane makes its scratch databases
    (``tap.schema_parity``): beside the test database, named after it, so each xdist worker has
    its own.
    """
    from tap.schema_parity import _recreate

    home = connection.settings_dict["NAME"]
    with connection.cursor() as cursor:
        cursor.execute("SHOW max_identifier_length")
        row = cursor.fetchone()
        assert row is not None
        longest = int(row[0])
    scratch = scratch_name(home, longest)  # refuses before any statement below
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
    owners = _owners()
    labels = sorted(module.rpartition(".")[0].rpartition(".")[2] for module in _links_modules())
    with _a_database_of_its_own():
        executor = MigrationExecutor(connection)
        floor = [node for label in labels for node in sorted(executor.loader.graph.root_nodes(label))]
        state = executor.migrate(floor)
        # The catalog as that migration state has it: no column a later migration adds is named.
        catalog = state.apps.get_model("tap_grid", "EntityType")
        with transaction.atomic():
            for slug, chain in sorted(stepped.items()):
                catalog.objects.update_or_create(slug=slug, defaults={"name": slug, "model_version": _staged_at(chain)})
        running: list[tuple[str, str]] = []
        executor = MigrationExecutor(connection, progress_callback=_following(running))
        present = [node for label in labels for node in sorted(executor.loader.graph.leaf_nodes(label))]
        ran = tuple((migration.app_label, migration.name) for migration, _backwards in executor.migration_plan(present))
        noted: list[Write] = []
        with _noting_applied_versions(noted, running):
            executor.migrate(present)
        applied = {slug: model_version.applied_version(slug) for slug in stepped}
        return Upgraded(applied, ran, tuple(noted), {slug: owners[slug] for slug in stepped})


def lagging_catalog_problems(chains: Mapping[str, TypeLinks], upgraded: Upgraded) -> list[str]:
    """What the upgrade did not do for a chain: a step its own app's migration never applied through
    the adapter, a catalog that is not where the chain arrives.

    A break asks for no application (rule 14), and neither does a step before a chain's last break.
    Where the catalog ends is asked of every chain with a link, a chain of breaks only included.
    """
    problems = []
    for slug, chain in sorted(chains.items()):
        if not chain.links:
            continue
        asked = _steps_asked_for(chain)
        applied = upgraded.applied.get(slug)
        owner = upgraded.owners.get(slug)
        mine = [write for write in upgraded.writes if write.slug == slug]
        by_step = {write.after: write for write in mine if write.by_adapter and write.before == write.after - 1}
        for version in asked:
            write = by_step.get(version)
            if write is not None and write.during is not None and write.during[0] == owner:
                continue
            if write is not None:
                # Applied through the adapter, but not by a migration of the app that declares the chain.
                where = (
                    f"the migration {write.during[0]}.{write.during[1]}"
                    if write.during is not None
                    else "no migration (the write was made while none was being applied)"
                )
                problems.append(
                    f"{slug}: the step from version {version - 1} to {version} was applied by {where}, and "
                    f"not by a migration of {owner or 'the app that declares its chain'}. A type's step is "
                    "applied by a migration of the app that declares it (rules 18 and 29), so that app's "
                    "migrations carry its own types wherever they run."
                )
                continue
            if applied is None or applied < version:
                continue  # never reached: named below, with the version the grid was left at
            # A step the catalog passed with no application of it: another write carried the version.
            passing = [w for w in mine if (w.before or 0) < version <= w.after]
            how = (
                "; ".join(
                    f"the catalog was written from {w.before} to {w.after} "
                    f"{'by the adapter' if w.by_adapter else 'without the adapter'}"
                    for w in passing
                )
                or "no write of the applied version was seen for it"
            )
            problems.append(
                f"{slug}: the step from version {version - 1} to {version} was not applied by the adapter "
                f"({how}). Each step is applied by tap_grid.version_migration.apply_version(..., "
                f"to_version={version}) in a migration (rules 18 and 29)."
            )
        if applied == _top(chain):
            continue
        missing = [v for v in asked if applied is not None and v > applied]
        if applied is None:
            problems.append(
                f"{slug}: its chain declares version {_top(chain)}, and after the upgrade the catalog has no "
                f"row for it (it was staged at version {_staged_at(chain)})."
            )
        elif missing:
            problems.append(
                f"{slug}: its chain declares version {_top(chain)}, and a grid whose catalog starts at "
                f"version {_staged_at(chain)} is left at {applied} by the migrations. No migration that runs applies "
                f"version{'s' if len(missing) > 1 else ''} {', '.join(str(v) for v in missing)} "
                "(tap_grid.version_migration.apply_version in a migration of its own, rule 18)."
            )
        else:
            problems.append(
                f"{slug}: its chain declares version {_top(chain)}, and a grid whose catalog starts at "
                f"version {_staged_at(chain)} is left at {applied} by the migrations, which no step of the "
                "chain accounts for."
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


def _owners() -> dict[str, str]:
    """Type slug -> the label of the core app whose ``model_links`` declares its chain."""
    owners = {}
    for module in _links_modules():
        label = module.rpartition(".")[0].rpartition(".")[2]
        for slug in _chains_of(module):
            owners[slug] = label
    return owners


def _declared_now(slug: str) -> int | None:
    """The version the installed code declares for a type; None where no installed code defines it."""
    from tap_grid.registry import get_model_class, list_entity_types

    if slug in list_entity_types():
        return model_version.declared_version(get_model_class(slug))
    if model_version.edge_declared(slug):
        return model_version.declared_edge_version(slug)
    return None


def _core_declarations() -> dict[str, int]:
    """Every node and edge type core declares, with its version: the types rule 6 gives a row.

    The same two lists ``register_core_types`` fills the catalog from. A type declared by an app
    loaded as a plugin is not here: its row is written when the plugin registers at a start,
    which a database built for a test run has not had.
    """
    declared = {slug: model_version.declared_version(cls) for slug, cls in model_version.core_node_types().items()}
    for edge_type in model_version.core_edge_types():
        declared[edge_type] = model_version.declared_edge_version(edge_type)
    return declared


def catalog_disagreements(declared: Mapping[str, int], catalog: Mapping[str, int]) -> list[str]:
    """Each declared type whose catalog row is missing or records another version."""
    wrong = []
    for slug, version in sorted(declared.items()):
        if slug not in catalog:
            wrong.append(f"{slug}: the code declares version {version}, and the catalog has no row for it")
        elif catalog[slug] != version:
            wrong.append(f"{slug}: the code declares version {version}, the catalog records {catalog[slug]}")
    return wrong


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_the_catalog_of_a_migrated_database_agrees_with_every_declared_version() -> None:
    from tap_grid.models import EntityType

    catalog = dict(EntityType.objects.values_list("slug", "model_version"))
    declared = _core_declarations()
    assert declared, "core declares no type: nothing was checked"
    # Every other row the catalog holds whose type the installed code declares (a plugin's,
    # where one has registered): judged where it exists, not asked for.
    for slug in catalog:
        version = _declared_now(slug)
        if version is not None:
            declared.setdefault(slug, version)
    wrong = catalog_disagreements(declared, catalog)
    assert not wrong, "\n".join(wrong)


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_declared_type_with_no_catalog_row_is_named() -> None:
    """The seeded defects: a declared type the catalog has no row for, and one it records behind."""
    assert catalog_disagreements({"widget": 2, "gadget": 1, "gizmo": 3}, {"gadget": 1, "gizmo": 2}) == [
        "gizmo: the code declares version 3, the catalog records 2",
        "widget: the code declares version 2, and the catalog has no row for it",
    ]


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

    chains = _declared_chains()
    real = chains["collection_job"]
    seeded = dict(chains)
    seeded["collection_job"] = TypeLinks({**real.links, _top(real) + 1: Step(_unchanged)}, oldest=real.oldest)

    problems = lagging_catalog_problems(seeded, upgraded)

    assert len(problems) == 1, problems
    assert problems[0].startswith(f"collection_job: its chain declares version {_top(real) + 1}")
    assert f"is left at {_top(real)} by the migrations" in problems[0]
    assert f"applies version {_top(real) + 1} " in problems[0]


def _unchanged(record: dict[str, Any]) -> dict[str, Any]:
    return record


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_step_the_adapter_did_not_apply_is_named_though_the_catalog_arrives(upgraded: Upgraded) -> None:
    """The seeded defect: a real chain's first step, with its application taken out of what was noted."""
    chains = _declared_chains()
    real = chains["collection_job"]
    first = _steps_asked_for(real)[0]
    assert any(w.slug == "collection_job" and w.after == first and w.by_adapter for w in upgraded.writes)
    seeded = replace(
        upgraded, writes=tuple(w for w in upgraded.writes if not (w.slug == "collection_job" and w.after == first))
    )

    problems = lagging_catalog_problems(chains, seeded)

    assert len(problems) == 1, problems
    assert problems[0].startswith(
        f"collection_job: the step from version {first - 1} to {first} was not applied by the adapter "
        "(no write of the applied version was seen for it)"
    )


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_write_that_passes_two_versions_at_once_names_each_step_it_skipped(upgraded: Upgraded) -> None:
    """The seeded defect: two steps of a real chain recorded by one write, made without the adapter."""
    chains = _declared_chains()
    real = chains["collection_job"]
    first, second = _steps_asked_for(real)[:2]
    kept = tuple(w for w in upgraded.writes if not (w.slug == "collection_job" and w.after in (first, second)))
    seeded = replace(upgraded, writes=(Write("collection_job", first - 1, second, by_adapter=False), *kept))

    problems = lagging_catalog_problems(chains, seeded)

    assert len(problems) == 2, problems
    for version, problem in zip((first, second), problems, strict=True):
        assert problem.startswith(
            f"collection_job: the step from version {version - 1} to {version} was not applied by the adapter "
            f"(the catalog was written from {first - 1} to {second} without the adapter)"
        )


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_break_asks_for_no_migration() -> None:
    """A break carries no stored row, so there is no migration to ask for (rule 14)."""
    chains = {
        # Breaks only: staged where it arrives, asked for no application.
        "retired": TypeLinks({2: Break("no step exists")}),
        # A step, a break, a step: staged at the break's version, asked for the step after it.
        "reborn": TypeLinks({2: Step(_unchanged), 3: Break("no step exists"), 4: Step(_unchanged)}),
    }
    assert _staged_at(chains["retired"]) == 2 and _steps_asked_for(chains["retired"]) == []
    assert _staged_at(chains["reborn"]) == 3 and _steps_asked_for(chains["reborn"]) == [4]

    owners = {"retired": "shop", "reborn": "shop"}
    applied_by_its_app = Write("reborn", 3, 4, by_adapter=True, during=("shop", "0003_reborn_version_4"))
    carried = Upgraded({"retired": 2, "reborn": 4}, (), (applied_by_its_app,), owners)
    assert lagging_catalog_problems(chains, carried) == []

    # The step after the break is still asked for: with no application of it, it is named.
    stuck = Upgraded({"retired": 2, "reborn": 3}, (), (), owners)
    problems = lagging_catalog_problems(chains, stuck)
    assert len(problems) == 1, problems
    assert problems[0].startswith(
        "reborn: its chain declares version 4, and a grid whose catalog starts at version 3 is left at 3"
    )


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_chain_of_breaks_only_still_ends_where_it_arrives() -> None:
    """A break asks for no application, and the catalog is still asked to be where the chain arrives.

    Rule 35 asks the second thing of every chain. The first form of the break rule skipped a
    chain that asked for no step altogether, so a missing row or a wrong version on a retired
    type passed (Codex on PR# 1752 - tap, third review).
    """
    chains = {"retired": TypeLinks({2: Break("no step exists")})}
    owners = {"retired": "shop"}

    assert lagging_catalog_problems(chains, Upgraded({"retired": 2}, (), (), owners)) == []
    assert lagging_catalog_problems(chains, Upgraded({"retired": None}, (), (), owners)) == [
        "retired: its chain declares version 2, and after the upgrade the catalog has no row for it "
        "(it was staged at version 2)."
    ]
    (behind,) = lagging_catalog_problems(chains, Upgraded({"retired": 1}, (), (), owners))
    assert behind.startswith("retired: its chain declares version 2, and a grid whose catalog starts at version 2")
    assert "is left at 1 by the migrations, which no step of the chain accounts for" in behind


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_every_step_the_upgrade_applied_was_applied_by_a_migration_of_its_own_app(upgraded: Upgraded) -> None:
    """What is true today, stated on its own: no core migration applies another app's type."""
    adapter_writes = [w for w in upgraded.writes if w.by_adapter]
    assert adapter_writes, "the upgrade applied no step: nothing was checked"
    crossing = [w for w in adapter_writes if w.during is None or w.during[0] != upgraded.owners[w.slug]]
    assert not crossing, crossing


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_step_applied_by_another_apps_migration_is_named(upgraded: Upgraded) -> None:
    """The seeded defect: a real chain's first step, its application moved to another app's migration."""
    chains = _declared_chains()
    first = _steps_asked_for(chains["collection_job"])[0]
    assert upgraded.owners["collection_job"] == "tap_cares"
    seeded = replace(
        upgraded,
        writes=tuple(
            replace(w, during=("tap_grid", "0099_someone_elses"))
            if (w.slug, w.after) == ("collection_job", first)
            else w
            for w in upgraded.writes
        ),
    )

    problems = lagging_catalog_problems(chains, seeded)

    assert problems == [
        f"collection_job: the step from version {first - 1} to {first} was applied by the migration "
        "tap_grid.0099_someone_elses, and not by a migration of tap_cares. A type's step is applied by a "
        "migration of the app that declares it (rules 18 and 29), so that app's migrations carry its own "
        "types wherever they run."
    ]


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_write_made_while_no_migration_runs_applies_no_step(upgraded: Upgraded) -> None:
    """The seeded defect: the adapter's write for a step, made outside any migration."""
    chains = _declared_chains()
    first = _steps_asked_for(chains["collection_job"])[0]
    seeded = replace(
        upgraded,
        writes=tuple(
            replace(w, during=None) if (w.slug, w.after) == ("collection_job", first) else w for w in upgraded.writes
        ),
    )

    (problem,) = lagging_catalog_problems(chains, seeded)

    assert "was applied by no migration (the write was made while none was being applied)" in problem


def test_the_upgrades_database_name_is_refused_where_the_server_would_cut_it() -> None:
    """The name is checked before any statement: a cut name can be the test database's own."""
    assert scratch_name("test_tap_gw0", 63) == "test_tap_gw0_versions"
    fits = "t" * (63 - len("_versions"))
    assert scratch_name(fits, 63) == f"{fits}_versions"
    with pytest.raises(RuntimeError, match="is 64 bytes, and this server cuts a name to 63"):
        scratch_name(fits + "t", 63)
    # Bytes, not characters: PostgreSQL's bound is on the encoded name.
    with pytest.raises(RuntimeError, match="max_identifier_length"):
        scratch_name("é" * 30, 63)
    # A home name already at the bound, the case that would drop the test database itself.
    with pytest.raises(RuntimeError, match="could name another database"):
        scratch_name("t" * 63, 63)
