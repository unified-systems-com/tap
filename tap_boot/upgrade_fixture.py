"""The populated upgrade fixture: a grid written through TAP's own surfaces, and what it must still mean.

``req-boot-upgrade-parity`` (``specs/spec-tap-boot-v0.md``). ``tap.schema_parity``'s upgraded road
populates a SOURCE database with :func:`write`, applies the head migrations to it, and then asks
:func:`verify`, run by the HEAD code against the upgraded database, whether the fixture still
says what it said when it was written. The row-level half of the meaning check (every row, every
column, timestamps included) is settings-free and lives in ``tap.schema_parity``; this is the
half that needs the models: identities, references, liveness, history, FLIP and dimensions read
back through the ORM the head release ships.

Written only through the service and GRIFT surface, never raw SQL or a direct ORM write:

* auth sync, the dimension vocabulary and the ``validation_sample`` fixture plugin's own seed,
  as the bootloader, the way boot writes them;
* the fixture's GRIFT documents (``upgrade_fixtures/v<N>/``: fixed ids; the second re-observes a
  node with a changed field and a changed dimension value), then service-layer patches and
  tombstones, as the collector actor, which holds ``grid.delete``;
* from v2, the run records (:func:`_write_runs`): a configuration of the fixture plugin's emitter,
  edited, armed (a revision pin) and edited again; a schedule targeting it and one targeting the
  collector's seeded configuration; a collection run and an emission run, each pinning the
  configuration revision it ran with. Through the configuration, schedule, arming and run
  services, as a ``tap_admin`` operator made the way boot's auth phase makes the first admin
  (``tap_auth.sync.ensure_initial_admin``), with the runs executed in-process.

Versioned. :data:`FIXTURE_VERSION` names the document and the expectations below, and its
batches' ``source`` records it in the database, so a fixture minted at one release (a dump of
the populated source) is recognised and verified by a later one. A later version adds a new
document and a new expectations entry; the old ones stay as long as a release that minted them
is supported.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FIXTURE_VERSION = 2
FIXTURE_SOURCE = "tap_boot.upgrade_fixture.v{version}"
#: The fixture's GRIFT documents, imported in name order (``01-create``, ``02-revise``, ...).
DOCUMENTS = Path(__file__).resolve().parent / "upgrade_fixtures"
FIXTURE_PLUGIN = "validation_sample"
NODE_TYPE = "validation_sample__sample_node"
DIMENSION = "tap.fixture"

ALPHA = "01a223c0-f131-7598-a5ea-a7aa79163f8f"
BETA = "01a223c0-f131-7598-a5ea-a7ab9fdd60d4"
GAMMA = "01a223c0-f131-7598-a5ea-a7acd3bf2629"
DELTA = "01a223c0-f131-7598-a5ea-a7ad64e796c5"
ALPHA_BETA = "01a223c0-f131-7598-a5ea-a7aed05a467f"
BETA_GAMMA = "01a223c0-f132-73da-bdba-7c59e549d6ad"
GAMMA_SEED = "01a223c0-f132-73da-bdba-7c5a3de8bd23"
#: The validation_sample seed's first node: a reference from the fixture into plugin seed data.
SEED_ALPHA = "01a0da4f-6389-73cf-998f-51dab3e05b09"
SEED_BETA = "01a0da4f-6389-73cf-998f-51db4f1b5b67"
SEED_LINK = "01a0da4f-6389-73cf-998f-51dc1b9053fb"

GAMMA_REVISIONS = ("Patched once through the service layer.", "Patched twice through the service layer.")

#: v2's run records. The emitter configuration has a fixed id; the schedules are found by name and
#: the runs by the configuration they pin, since their services mint the ids.
EMITTER_KEY = "validation_sample:sample_emitter"
COLLECTOR_KEY = "validation_sample:sample"
EMITTER_CONFIGURATION = "01a223f8-6509-7742-b7ce-66f4d009da5b"
#: The collector's not-configurable configuration, shipped by the plugin's seed.
SEEDED_CONFIGURATION = "01a21f8c-7505-70b1-b312-97c1b020e214"
EMITTER_SCHEDULE = "Upgrade fixture: emitter schedule"
COLLECTOR_SCHEDULE = "Upgrade fixture: collector schedule"
#: The emitter configuration's settings, revision by revision; it is armed between the second and third.
LABELS = ("first", "second", "third")
OPERATOR = "upgrade-fixture-operator"
#: From which version the fixture writes the run records.
RUNS_FROM = 2


@dataclass(frozen=True)
class Expected:
    """What one fixture entity must be after any supported upgrade."""

    entity_id: str
    entity_type: str
    live: bool
    version: int
    #: For an edge: (from, to) entity ids. For a node: its typed fields.
    edge: tuple[str, str] | None = None
    fields: tuple[tuple[str, str], ...] = ()
    dimension: str | None = None


#: Per fixture version, every entity it writes and what it must still be. Versions are kept, not
#: edited: a dump minted at an older release is verified against the version it records.
EXPECTED: dict[int, tuple[Expected, ...]] = {
    1: (
        Expected(
            ALPHA,
            NODE_TYPE,
            True,
            2,
            fields=(("description", "Revised by the fixture's second GRIFT batch."),),
            dimension="upgrade_fixture_revised",
        ),
        Expected(
            BETA,
            NODE_TYPE,
            True,
            1,
            fields=(("description", "Written once and never changed."),),
            dimension="upgrade_fixture",
        ),
        Expected(GAMMA, NODE_TYPE, True, 3, fields=(("description", GAMMA_REVISIONS[1]),), dimension="upgrade_fixture"),
        Expected(DELTA, NODE_TYPE, False, 2, dimension="upgrade_fixture"),
        Expected(ALPHA_BETA, "edge", True, 1, edge=(ALPHA, BETA)),
        Expected(BETA_GAMMA, "edge", False, 2, edge=(BETA, GAMMA)),
        Expected(GAMMA_SEED, "edge", True, 1, edge=(GAMMA, SEED_ALPHA)),
        Expected(SEED_ALPHA, NODE_TYPE, True, 1, fields=(("description", "First seeded fixture node."),)),
        Expected(SEED_BETA, NODE_TYPE, True, 1, fields=(("description", "Second seeded fixture node."),)),
        Expected(SEED_LINK, "edge", True, 1, edge=(SEED_ALPHA, SEED_BETA)),
    ),
}


EXPECTED[2] = EXPECTED[1]


class FixtureError(RuntimeError):
    """The fixture could not be written, or a database does not hold what it wrote."""


def documents(version: int = FIXTURE_VERSION) -> list[dict[str, Any]]:
    """Fixture ``version``'s GRIFT documents, in import order."""
    paths = sorted((DOCUMENTS / f"v{version}").glob("*.grift.json"))
    if not paths:
        raise FixtureError(f"no GRIFT document for upgrade fixture v{version} under {DOCUMENTS}")
    loaded: list[dict[str, Any]] = []
    for path in paths:
        with path.open(encoding="utf-8") as handle:
            loaded.append(json.load(handle))
    return loaded


def _step(actor: Any, step: str, version: int) -> Any:
    """Bind ``actor`` for one service write, naming the batch it mints after the fixture step."""
    from tap_auth.actors import acting_as

    return acting_as(
        actor,
        batch_name=f"TAP upgrade fixture v{version}: {step}",
        batch_description=f"The populated upgrade fixture's {step} step (req-boot-upgrade-parity).",
    )


def _check(result: Any, step: str) -> None:
    if not getattr(result, "success", False):
        errors = getattr(result, "errors", None) or getattr(result, "error", None)
        raise FixtureError(f"upgrade fixture step {step!r} failed: {errors}")


def write(version: int = FIXTURE_VERSION) -> None:
    """Populate this (freshly built, otherwise empty) database with fixture ``version``."""
    from django.core.management import call_command

    from tap_auth.actors import BOOTLOADER, COLLECTOR, acting_as, get_builtin_actor
    from tap_auth.capabilities import IMPORT_GRIFT_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.registry import reconcile_collector_nodes, reconcile_emitter_nodes
    from tap_grid.caller_context import CallerContext
    from tap_grid.grift import grift_import
    from tap_grid.services import delete_edge_by_entity, delete_node, patch_node
    from tap_plugins.seeding import PluginNotFound, import_dimension_vocabulary, resolve_tap_plugin, seed_plugin

    if version not in EXPECTED:
        raise FixtureError(f"no upgrade fixture v{version}; known: {sorted(EXPECTED)}")
    call_command("sync_auth", verbosity=0)
    bootloader = get_builtin_actor(BOOTLOADER)
    import_dimension_vocabulary(actor=bootloader)
    # As boot does before any seed (tap_boot.orchestrator._reconcile_collectors): the plugin's run
    # configuration seeds name their collector's and receiver's nodes, which only the reconciles
    # write. The receiver reconcile runs as the shared receiver actor, which it binds itself.
    from tap_cares.receivers.nodes import reconcile_receiver_nodes

    with acting_as(bootloader):
        reconcile_collector_nodes()
        reconcile_emitter_nodes()
    reconcile_receiver_nodes()
    try:
        plugin = resolve_tap_plugin(FIXTURE_PLUGIN)
    except PluginNotFound as exc:
        raise FixtureError(f"the upgrade fixture writes {FIXTURE_PLUGIN} data, and it is not installed: {exc}") from exc
    for outcome in seed_plugin(plugin, actor=bootloader):
        if not outcome.ok:
            raise FixtureError(
                f"seeding {FIXTURE_PLUGIN}/{outcome.bundle_name} failed: {outcome.read_error or outcome.result}"
            )

    collector = get_builtin_actor(COLLECTOR)
    for number, grift in enumerate(documents(version), start=1):
        with authorized(CallerContext(user=collector), IMPORT_GRIFT_CAPABILITY, operation="upgrade_fixture"):
            result = grift_import(grift, actor=collector)
        _check(result, f"grift document {number}")
    for step, text in zip(("patch once", "patch twice"), GAMMA_REVISIONS, strict=True):
        with _step(collector, step, version):
            _check(patch_node(GAMMA, {"description": text}), step)
    with _step(collector, "tombstone node", version):
        _check(delete_node(DELTA, reason="dropped_from_observation"), "tombstone node")
    with _step(collector, "tombstone edge", version):
        _check(delete_edge_by_entity(BETA_GAMMA, reason="dropped_from_observation"), "tombstone edge")
    if version >= RUNS_FROM:
        _write_runs()
    problems = verify(version)
    if problems:
        raise FixtureError("the fixture does not read back as written:\n" + "\n".join(problems))


def _operator() -> Any:
    """A ``tap_admin`` human, made by the op boot's auth phase uses for the first admin."""
    import os
    import secrets
    from unittest import mock

    from tap_auth.sync import ensure_initial_admin

    env = {
        "DJANGO_SUPERUSER_USERNAME": OPERATOR,
        "DJANGO_SUPERUSER_EMAIL": f"{OPERATOR}@example.invalid",
        "DJANGO_SUPERUSER_PASSWORD": secrets.token_urlsafe(24),
    }
    with mock.patch.dict(os.environ, env):
        operator = ensure_initial_admin()
    if operator is None:
        raise FixtureError("could not make the fixture's operator")
    return operator


def _write_runs() -> None:
    """v2: configurations with history and a revision pin, schedules, and one run of each kind."""
    import uuid

    from django.test import override_settings

    from tap_auth.actors import acting_as
    from tap_cares import models as cares
    from tap_cares.services import (
        arm_emitter,
        create_run_configuration,
        create_schedule,
        run_collection,
        run_emission,
        update_run_configuration,
    )
    from tap_grid.caller_context import CallerContext

    operator = _operator()
    ctx = CallerContext(user=operator)
    with acting_as(operator):
        create_run_configuration(
            component=EMITTER_KEY,
            name="Upgrade fixture emitter configuration",
            settings={"label": LABELS[0]},
            entity_id=uuid.UUID(EMITTER_CONFIGURATION),
            caller_context=ctx,
        )
        update_run_configuration(uuid.UUID(EMITTER_CONFIGURATION), settings={"label": LABELS[1]}, caller_context=ctx)
        arm_emitter(EMITTER_CONFIGURATION, on=True, caller_context=ctx)
        update_run_configuration(uuid.UUID(EMITTER_CONFIGURATION), settings={"label": LABELS[2]}, caller_context=ctx)
        configurations: Any = cares.RunConfiguration.objects  # the LiveManager is typed by BaseModel
        emitter_config = configurations.get(entity_id=EMITTER_CONFIGURATION)
        seeded = configurations.get(entity_id=SEEDED_CONFIGURATION)
        for name, configuration in ((EMITTER_SCHEDULE, emitter_config), (COLLECTOR_SCHEDULE, seeded)):
            create_schedule(
                name=name,
                cron_expression="0 3 * * *",
                run_configuration=configuration,
                enabled=False,
                caller_context=ctx,
            )
        # Run in this process: the fixture records finished runs, not tasks queued for a worker.
        with override_settings(TASKS={"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}}):
            run_collection(
                _get(cares.Collector, collector_registry=COLLECTOR_KEY), run_configuration=seeded, caller_context=ctx
            )
            run_emission(
                _get(cares.Emitter, emitter_registry=EMITTER_KEY),
                dry_run=True,
                run_configuration=emitter_config,
                caller_context=ctx,
            )


def _get(model: Any, **lookup: Any) -> Any:
    return model.objects.get(**lookup)


def _history_settings(history_id: Any, configuration: str) -> Any:
    """The settings of one history row of a configuration, or a marker when the row is not there."""
    from tap_cares.models import RunConfiguration

    history: Any = RunConfiguration.history  # simple-history's descriptor, untyped
    row = history.filter(history_id=history_id, entity_id=configuration).first()
    return row.settings if row is not None else "<no such history row>"


def verify_runs() -> list[str]:
    """Every way the v2 run records no longer mean what was written; empty when they do."""
    from tap_cares import models as cares
    from tap_grid.models import Edge, Entity

    RunConfiguration: Any = cares.RunConfiguration  # noqa: N806 - the managers are typed by BaseModel
    CollectionJob: Any = cares.CollectionJob  # noqa: N806
    EmissionJob: Any = cares.EmissionJob  # noqa: N806
    Emitter: Any = cares.Emitter  # noqa: N806
    Schedule: Any = cares.Schedule  # noqa: N806
    edges: Any = Edge.objects  # the LiveManager is typed by BaseModel
    problems: list[str] = []
    config = RunConfiguration.objects.filter(entity_id=EMITTER_CONFIGURATION).first()
    if config is None:
        return [f"{EMITTER_CONFIGURATION}: the emitter configuration is missing"]
    version = Entity.objects.get(id=EMITTER_CONFIGURATION).version
    history = list(RunConfiguration.history.filter(entity_id=EMITTER_CONFIGURATION).order_by("history_id"))
    if len(history) != version:
        problems.append(f"emitter configuration: {len(history)} history row(s) for version {version}")
    labels = [row.settings.get("label") for row in history]
    if [label for i, label in enumerate(labels) if i == 0 or label != labels[i - 1]] != list(LABELS):
        problems.append(f"emitter configuration: its history reads {labels}, expected the revisions {list(LABELS)}")
    if config.settings != {"label": LABELS[-1]}:
        problems.append(f"emitter configuration: settings {config.settings!r}")
    if config.armed_history_id is None:
        problems.append("emitter configuration: not armed (no armed_history_id)")
    elif _history_settings(config.armed_history_id, EMITTER_CONFIGURATION) != {"label": LABELS[1]}:
        problems.append(
            f"emitter configuration: the arming pin {config.armed_history_id} resolves to "
            f"{_history_settings(config.armed_history_id, EMITTER_CONFIGURATION)!r}, expected the {LABELS[1]!r} revision"
        )
    for name, target in ((EMITTER_SCHEDULE, EMITTER_CONFIGURATION), (COLLECTOR_SCHEDULE, SEEDED_CONFIGURATION)):
        schedule = Schedule.objects.filter(name=name).first()
        if schedule is None:
            problems.append(f"schedule {name!r}: missing")
            continue
        targets = {
            str(t)
            for t in edges.filter(
                from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET", entity__deleted_at__isnull=True
            ).values_list("to_entity_id", flat=True)
        }
        if targets != {target}:
            problems.append(f"schedule {name!r}: targets {sorted(targets)}, expected {target}")
    # (label, the runs, the configuration they ran with, whether the run must pin a revision)
    runs: list[tuple[str, Any, str, bool]] = [
        (
            "collection run",
            CollectionJob.objects.filter(run_configuration_id=SEEDED_CONFIGURATION),
            SEEDED_CONFIGURATION,
            True,
        ),
        (
            "emission run",
            EmissionJob.objects.filter(run_configuration_id=EMITTER_CONFIGURATION),
            EMITTER_CONFIGURATION,
            False,
        ),
    ]
    for label, jobs, configuration, pins in runs:
        found = list(jobs)
        if len(found) != 1:
            problems.append(f"{label}: {len(found)} run(s) of configuration {configuration}, expected 1")
            continue
        job = found[0]
        where = f"{label} {job.entity_id} (status {job.status!r})"
        if job.finished_at is None:
            problems.append(f"{where}: not finished")
        if job.run_configuration_history_id is None:
            if pins:
                problems.append(f"{where}: pins no revision of {configuration}")
        elif _history_settings(job.run_configuration_history_id, configuration) == "<no such history row>":
            problems.append(
                f"{where}: pins history row {job.run_configuration_history_id} of {configuration}, which is gone"
            )
    emitter = Emitter.objects.filter(emitter_registry=EMITTER_KEY).first()
    if emitter is None:
        problems.append(f"emitter {EMITTER_KEY}: missing")
    else:
        owned = edges.filter(from_entity_id=emitter.entity_id, edge_type="HAS_EMISSION_JOB").count()
        if owned != 1:
            problems.append(f"emitter {EMITTER_KEY}: {owned} HAS_EMISSION_JOB edge(s), expected 1")
    return problems


def recorded_version() -> int | None:
    """The fixture version this database holds, from its batches' ``source``; None when it holds none."""
    from tap_grid.models import Batch

    prefix = FIXTURE_SOURCE.format(version="")
    batches: Any = Batch.objects.filter(source__startswith=prefix)  # the LiveManager is typed by BaseModel
    sources = {batch.source for batch in batches}
    versions = {int(source.removeprefix(prefix)) for source in sources}
    if len(versions) > 1:
        raise FixtureError(f"this database holds more than one upgrade fixture version: {sorted(versions)}")
    return versions.pop() if versions else None


def verify(version: int | None = None, exempt: Mapping[str, Iterable[str]] | None = None) -> list[str]:
    """Every way this database no longer holds what fixture ``version`` wrote; empty when it does.

    ``exempt`` is table -> columns that the applied migrations declare they transform
    (``tap.migration_transforms``): a field stored in one is not compared, here as in the row check.

    ``version`` defaults to the one the database records. Checked: each entity's identity, type,
    liveness and version; that its history holds exactly ``version`` rows (``req-grid-history-version``)
    and its latest row is the current one; a node's fields and that FLIP names, for each, a batch
    that exists; an edge's endpoints; a dimension value, resolved through the Dimension node its
    key references. From v2, the run records too (:func:`verify_runs`): the configuration's
    revisions and its arming pin, each schedule's target, and that each run is finished and its
    pinned revision still resolves.
    """
    from tap_grid.models import Batch, Edge, Entity
    from tap_grid.registry import get_model_class

    if version is None:
        version = recorded_version()
        if version is None:
            return ["this database holds no upgrade fixture (no batch with source tap_boot.upgrade_fixture.v<N>)"]
    if version not in EXPECTED:
        return [
            f"this database holds upgrade fixture v{version}, which this release cannot verify (known: {sorted(EXPECTED)})"
        ]
    problems: list[str] = []
    batches = {str(b) for b in Batch.objects.values_list("entity_id", flat=True)}
    dimension_names = _dimension_names()
    for want in EXPECTED[version]:
        entity = Entity.objects.filter(id=want.entity_id).first()
        if entity is None:
            problems.append(f"{want.entity_id}: missing")
            continue
        label = f"{want.entity_id} ({entity.name})"
        if entity.entity_type != want.entity_type:
            problems.append(f"{label}: entity_type {entity.entity_type!r}, expected {want.entity_type!r}")
        if (entity.deleted_at is None) != want.live:
            problems.append(
                f"{label}: {'live' if entity.deleted_at is None else 'tombstoned'}, expected {'live' if want.live else 'tombstoned'}"
            )
        if entity.version != want.version:
            problems.append(f"{label}: version {entity.version}, expected {want.version}")
        model: Any = Edge if want.edge is not None else get_model_class(want.entity_type)
        row = model._base_manager.filter(entity_id=want.entity_id).first()
        if row is None:
            problems.append(f"{label}: no typed row")
            continue
        history = list(model.history.filter(entity_id=want.entity_id).order_by("history_id"))
        if len(history) != entity.version:
            problems.append(f"{label}: {len(history)} history row(s) for version {entity.version}")
        if want.edge is not None:
            ends = (str(row.from_entity_id), str(row.to_entity_id))
            if ends != want.edge:
                problems.append(f"{label}: edge {ends[0]} -> {ends[1]}, expected {want.edge[0]} -> {want.edge[1]}")
        for name, value in want.fields:
            if model._meta.get_field(name).column in set((exempt or {}).get(model._meta.db_table, ())):
                continue
            if getattr(row, name) != value:
                problems.append(f"{label}: {name} {getattr(row, name)!r}, expected {value!r}")
            if history and getattr(history[-1], name) != value:
                problems.append(f"{label}: latest history row has {name} {getattr(history[-1], name)!r}")
        from tap_grid.flip_keys import flat_entries

        # A field tracked per key has an entry per key (req-grid-flip-nested rule 3); each names a batch.
        for name, key, batch, _yielded in flat_entries(row.flip_map):
            where = name if key is None else f"{name} key {key!r}"
            if str(batch) not in batches:
                problems.append(f"{label}: FLIP names batch {batch} for {where}, and no such batch exists")
        if want.fields and not row.flip_map:
            problems.append(f"{label}: no FLIP map")
        if want.dimension is not None:
            values = {
                dimension_names.get(key, f"<unknown dimension {key}>"): cell.get("v")
                for key, cell in entity.dimensions.items()
            }
            if values.get(DIMENSION) != want.dimension:
                problems.append(
                    f"{label}: dimension {DIMENSION} is {values.get(DIMENSION)!r}, expected {want.dimension!r} ({values})"
                )
    if version >= RUNS_FROM:
        problems.extend(verify_runs())
    return problems


def _dimension_names() -> dict[str, str]:
    """Dimension node uuid -> name, the reference an entity's dimension key carries."""
    from tap_grid.models import Entity

    return {str(e): n for e, n in Entity.objects.filter(entity_type="dimension").values_list("id", "name")}


def describe(problems: Iterable[str]) -> str:
    return "\n".join(f"  {problem}" for problem in problems)
