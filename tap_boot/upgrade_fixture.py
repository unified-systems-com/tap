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
  tombstones, as the collector actor, which holds ``grid.delete``.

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

FIXTURE_VERSION = 1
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

    from tap_auth.actors import BOOTLOADER, COLLECTOR, get_builtin_actor
    from tap_auth.capabilities import IMPORT_GRIFT_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext
    from tap_grid.grift import grift_import
    from tap_grid.services import delete_edge_by_entity, delete_node, patch_node
    from tap_plugins.seeding import PluginNotFound, import_dimension_vocabulary, resolve_tap_plugin, seed_plugin

    if version not in EXPECTED:
        raise FixtureError(f"no upgrade fixture v{version}; known: {sorted(EXPECTED)}")
    call_command("sync_auth", verbosity=0)
    bootloader = get_builtin_actor(BOOTLOADER)
    import_dimension_vocabulary(actor=bootloader)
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
    problems = verify(version)
    if problems:
        raise FixtureError("the fixture does not read back as written:\n" + "\n".join(problems))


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
    key references.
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
        for name, batch in (row.flip_map or {}).items():
            if str(batch) not in batches:
                problems.append(f"{label}: FLIP names batch {batch} for {name}, and no such batch exists")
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
    return problems


def _dimension_names() -> dict[str, str]:
    """Dimension node uuid -> name, the reference an entity's dimension key carries."""
    from tap_grid.models import Entity

    return {str(e): n for e, n in Entity.objects.filter(entity_type="dimension").values_list("id", "name")}


def describe(problems: Iterable[str]) -> str:
    return "\n".join(f"  {problem}" for problem in problems)
