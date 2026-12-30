"""Applying a version to stored rows: the adapter a migration calls.

``req-grid-entity-model-version`` rules 18 and 27 to 33. A plugin's data migration does not write
the typed table itself. It calls :func:`apply_version`, which carries every stored row of one type
from version N to N+1 by the step the type's author declared, the same step an import uses.

What the adapter does, in one transaction:

1. checks first, changing nothing (rule 33): the link is a step, the applied version is the one
   the step starts from, no live edge is refused by a tightened rule (rule 32), and every history
   value of a field whose type changes can be converted (rule 27);
2. for every row the step changes: writes the typed row, moves the entity's revision, sets
   ``last_changed_batch_id`` to its own batch, writes one history row, and records one batch event
   of the ``maintenance`` type. The last-observed pointers, ``last_observed_at`` and the collection
   pair stay where they were. A row the step returns unchanged is not written (rule 30);
3. leaves each FLIP entry with the source that asserted the value, following the step's
   declaration and never the values (rule 31);
4. writes the applied version last (rule 33).

How it is called from a migration
---------------------------------
A Django data migration works on historical models, which carry a model's fields and none of its
class attributes. So the adapter takes three things from three places:

- the rows, from the historical model of ``apps`` at that point of the migration. That model has
  the columns the database has right then, which is what a chain needs: a field version 2 added
  and version 3 removed exists in the database between the two migrations and on no class;
- the step, from the type's ``model_links`` module (``tap_grid.version_links``), which never
  imports the model class;
- what the type is (its entity type, whether it keeps history, how its spine values are derived),
  from the installed class in the registry, read only for that.

The typed write goes through the historical model, so it writes the columns that exist at that
point. The spine write goes through the guarded ``Entity`` manager as the named below-pipeline
writer ``version_migration``, which may write the revision, the changed-by pointer, and the name
and event time the grid derives from a typed row, and nothing else. The stored key on the spine is
brought in step by its own catch-up, called here for the type.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from django.db import DEFAULT_DB_ALIAS, connections, models, transaction
from django.utils import timezone

from tap_grid import version_links
from tap_grid.event_time import SPINE_EVENT_FIELDS
from tap_grid.model_version import EDGE, FIRST_VERSION, NODE

if TYPE_CHECKING:
    from tap_grid.models import Batch

logger = logging.getLogger(__name__)

BATCH_SOURCE = "grid:maintenance"
REASON = "model_version"
WRITER = "version_migration"
CHUNK = 2_000
_CHECK_NOW = "SET CONSTRAINTS ALL IMMEDIATE"
_DEFER_AGAIN = "SET CONSTRAINTS ALL DEFERRED"
SAMPLE = 10

#: The spine fields the adapter may write: the revision and its time, the batch that last changed
#: the row, and the values the grid derives from a typed row.
SPINE_FIELDS = frozenset(
    {
        "version",
        "updated_at",
        "last_changed_batch_id",
        "name",
        "event_start",
        "event_end",
        "event_precision",
        "dimensions",
    }
)


class VersionMigrationRefused(Exception):
    """The adapter will not carry the type to the version asked for. Nothing was changed."""


@dataclass
class MigrationReport:
    """What one call read and changed."""

    type_slug: str
    from_version: int
    to_version: int
    rows: int = 0
    changed: int = 0
    history_rows: int = 0
    history_discarded: dict[str, int] = field(default_factory=dict)
    batch_id: str | None = None
    applied: bool = False
    note: str = ""
    # FLIP entries a carried version could not place before or after it (rule 34); left as they were.
    flip_unplaced: int = 0
    # FLIP entries a carried version dated before the conversion and moved by its declaration (rule 34).
    flip_moved: int = 0


@dataclass(frozen=True)
class _Target:
    """The type the adapter is carrying, as the three sources describe it."""

    slug: str
    kind: str
    live: Any  # the installed class: what the type is, never its columns
    rows: Any  # the historical model the rows are read and written through
    history: Any | None  # the historical model of its history table; None where it keeps none
    declared: int


def _actor() -> Any:
    """Who a migration's batch is recorded under: the bootloader's program actor.

    A migration has no request and no named user. The bootloader actor is the one every other
    write made while a grid is being stood up runs as.
    """
    from tap_auth.actors import BOOTLOADER, get_builtin_actor

    return get_builtin_actor(BOOTLOADER)


def _target(apps: Any, type_slug: str) -> _Target:
    from tap_grid import model_version
    from tap_grid.constraints import list_registered_edge_types
    from tap_grid.models import Edge
    from tap_grid.registry import get_model_class, list_entity_types

    if type_slug in list_entity_types() and type_slug != EDGE:
        live: Any = get_model_class(type_slug)
        kind, declared = NODE, model_version.declared_version(live)
    elif type_slug in list_registered_edge_types() or model_version.edge_version_declared(type_slug):
        live, kind, declared = Edge, EDGE, model_version.declared_edge_version(type_slug)
    else:
        raise VersionMigrationRefused(f"{type_slug!r} is not an installed node type or edge type")
    meta = live._meta
    rows = apps.get_model(meta.app_label, meta.object_name)
    history = None
    if getattr(live, "TRACK_HISTORY", True):
        try:
            history = apps.get_model(meta.app_label, f"Historical{meta.object_name}")
        except LookupError as missing:
            # A type that keeps history is never carried without writing it. The history model is
            # absent from this point of the migration only when the migration does not depend on
            # the state that has it.
            raise VersionMigrationRefused(
                f"{type_slug!r} keeps history, and the migration's state has no Historical{meta.object_name} "
                f"model in {meta.app_label!r}. The migration must depend on the migration that creates the "
                "history table, so the adapter can write a history row for every row it changes; nothing was "
                "changed"
            ) from missing
    return _Target(type_slug, kind, live, rows, history, declared)


def _own_fields(target: _Target) -> list[Any]:
    """The type's own columns at this point of the migration: not the ones every type inherits."""
    from tap_grid.model_definition import inherited_field_names
    from tap_grid.models import BaseModel

    inherited = inherited_field_names(BaseModel)
    return [f for f in target.rows._meta.concrete_fields if f.name not in inherited and not f.primary_key]


def _queryset(target: _Target, using: str) -> Any:
    rows = target.rows._default_manager.using(using)
    return rows.filter(edge_type=target.slug) if target.kind == EDGE else rows


def _held(target: _Target, using: str) -> bool:
    return bool(_queryset(target, using).exists())


# ---------------------------------------------------------------------------
# The checks made before anything is changed (rules 27, 32 and 33)
# ---------------------------------------------------------------------------


def _edge_violations(target: _Target, using: str) -> list[str]:
    """Live edges the installed rules would refuse, grouped (rule 32). Retired edges are not checked.

    For a node type: every live edge that starts or ends at a node of the type. For an edge type:
    every live edge of the type. The rules asked are the installed ones, through the same
    ``validate_edge`` a write is held to.
    """
    from django.db.models import Count, Q

    from tap_grid.constraints import validate_edge
    from tap_grid.exceptions import InvalidEdgeError
    from tap_grid.models import Edge

    # Typed as Any: the manager's stubs are the base model's, which has none of an edge's fields.
    live_edges: Any = Edge.all_objects.using(using).filter(entity__deleted_at__isnull=True)
    if target.kind == EDGE:
        live_edges = live_edges.filter(edge_type=target.slug)
    else:
        live_edges = live_edges.filter(Q(from_entity__entity_type=target.slug) | Q(to_entity__entity_type=target.slug))
    groups = (
        live_edges.values("edge_type", "from_entity__entity_type", "to_entity__entity_type")
        .annotate(held=Count("pk"))
        .order_by("edge_type", "from_entity__entity_type", "to_entity__entity_type")
    )
    found: list[str] = []
    for group in groups:
        edge_type = group["edge_type"]
        source, destination = group["from_entity__entity_type"], group["to_entity__entity_type"]
        try:
            validate_edge(source, destination, edge_type)
        except InvalidEdgeError:
            sample = live_edges.filter(
                edge_type=edge_type, from_entity__entity_type=source, to_entity__entity_type=destination
            ).values_list("entity_id", flat=True)[:SAMPLE]
            found.append(
                f"{group['held']} live {edge_type} edge(s) from {source} to {destination} "
                f"(for example {', '.join(str(entity_id) for entity_id in sample)})"
            )
    return found


#: What reading a committed record can raise: no such app, a malformed file, or one that cannot be read.
_RECORD_UNREADABLE = (LookupError, ValueError, OSError)


def _recorded_definition(target: _Target, version: int) -> Mapping[str, Any] | None:
    """The committed definition of the type at ``version``, where its owner has recorded one."""
    from django.apps import apps as installed

    from tap_grid import model_definition as definition

    owner = installed.get_containing_app_config(target.live.__module__)
    if owner is None or target.kind != NODE:
        return None
    try:
        record = definition.load_record(definition.app_record_path(owner.name))
    except _RECORD_UNREADABLE:
        return None
    for entry in (record.get(definition._SECTIONS[NODE]) or {}).get(target.slug) or []:
        if isinstance(entry, Mapping) and entry.get("version") == version:
            found = entry.get("definition")
            return found if isinstance(found, Mapping) else None
    return None


#: Django's field classes by name: what a recorded definition's ``type`` names.
_FIELD_CLASSES: dict[str, Callable[..., models.Field[Any, Any]]] = {
    name: value for name, value in vars(models).items() if isinstance(value, type) and issubclass(value, models.Field)
}


def _field_from_definition(definition: Mapping[str, Any]) -> models.Field[Any, Any] | None:
    """A field of the recorded type, enough of it to ask the database what column type it has."""
    field_class = _FIELD_CLASSES.get(str(definition.get("type", "")))
    if field_class is None:
        return None
    options: dict[str, Any] = {"null": bool(definition.get("null"))}
    for name in ("max_length", "max_digits", "decimal_places"):
        if definition.get(name) is not None:
            options[name] = definition[name]
    try:
        return field_class(**options)
    except TypeError:
        return None


def _retyped_fields(target: _Target, to_version: int, using: str) -> dict[str, tuple[Any, str, bool]]:
    """Fields the type keeps whose column type changes at ``to_version``.

    Name -> (the field as the database has it now, the column type it is changing to, whether the
    new field can be empty). The new type is read from the committed record of ``to_version``
    where there is one, and from the installed class where ``to_version`` is the version it
    declares. Where neither says, nothing is known and nothing is returned.
    """
    connection = connections[using]
    recorded = _recorded_definition(target, to_version)
    new_fields: dict[str, tuple[str | None, bool]] = {}
    if recorded is not None:
        for name, spec in (recorded.get("fields") or {}).items():
            built = _field_from_definition(spec) if isinstance(spec, Mapping) else None
            if built is not None:
                new_fields[name] = (built.db_type(connection), bool(spec.get("null")))
    elif to_version == target.declared and target.kind == NODE:
        for live_field in target.live._meta.concrete_fields:
            new_fields[live_field.name] = (live_field.db_type(connection), bool(live_field.null))
    retyped: dict[str, tuple[Any, str, bool]] = {}
    for stored in _own_fields(target):
        new_type, can_be_empty = new_fields.get(stored.name, (None, False))
        if new_type and stored.db_type(connection) != new_type:
            retyped[stored.name] = (stored, new_type, can_be_empty)
    return retyped


def _unreadable_history(history: Any, name: str, new_type: str, using: str) -> Any:
    """The history rows whose value of field ``name`` the database could not read as ``new_type``.

    ``pg_input_is_valid(value::text, type)`` asked through the ORM on the history model, so the
    table and the column are the model's own and no SQL text is put together here.
    """
    from django.db.models import BooleanField, F, Func, TextField, Value
    from django.db.models.functions import Cast

    readable = Func(
        Cast(F(name), TextField()),
        Value(new_type),
        function="pg_input_is_valid",
        output_field=BooleanField(),
    )
    return (
        history._default_manager.using(using)
        .filter(**{f"{name}__isnull": False})
        .annotate(version_migration_readable=readable)
        .filter(version_migration_readable=False)
    )


def _unconvertible(history: Any, name: str, new_type: str, using: str) -> int:
    """How many history values of field ``name`` the database could not read as ``new_type``."""
    return int(_unreadable_history(history, name, new_type, using).count())


def _discard_unconvertible(history: Any, name: str, new_type: str, using: str) -> int:
    """Empty the history values of field ``name`` the database could not read as ``new_type``."""
    return int(_unreadable_history(history, name, new_type, using).update(**{name: None}))


def _history_plan(
    target: _Target, step: version_links.Step, to_version: int, using: str, problems: list[str]
) -> list[tuple[str, str]]:
    """What must be emptied in the history table before a field's type changes (rule 27).

    Appends a problem for every field with history values that cannot be converted and are not
    declared discarded, or are declared discarded with nowhere to leave an empty value. Returns
    (field, new type) for the fields whose unconvertible values are to be emptied.
    """
    if target.history is None or connections[using].vendor != "postgresql":
        return []
    discard: list[tuple[str, str]] = []
    for name, (_stored, new_type, can_be_empty) in sorted(_retyped_fields(target, to_version, using).items()):
        count = _unconvertible(target.history, name, new_type, using)
        if not count:
            continue
        where = version_links.describe(to_version)
        if name not in step.discards_history:
            problems.append(
                f"{count} history value(s) of {target.slug}.{name} cannot be converted to {new_type}, the type the "
                f"field takes from {where}. Convert them, or declare them discarded on the step "
                f"(discards_history) where the new field can be empty, or declare a break"
            )
        elif not can_be_empty:
            problems.append(
                f"{target.slug}.{name}: the step from {where} declares history values that cannot be converted "
                "discarded, and the new field cannot be empty, so there is nowhere truthful to leave one"
            )
        elif not target.history._meta.get_field(name).null:
            problems.append(
                f"{target.slug}.{name}: {count} history value(s) are to be discarded, and the history column "
                "cannot be empty yet. Make the field nullable in an operation before this one"
            )
        else:
            discard.append((name, new_type))
    return discard


# ---------------------------------------------------------------------------
# One row
# ---------------------------------------------------------------------------


def _record(target: _Target, row: Any, fields: list[Any]) -> dict[str, Any]:
    """What a stored row asserts, in the form an export gives a step."""
    from tap_grid.grift.subgraph import json_safe

    if target.kind == EDGE:
        return dict(row.properties) if isinstance(row.properties, dict) else {}
    return {f.name: json_safe(getattr(row, f.attname)) for f in fields}


def _carry_flip(flip: Any, step: version_links.Step) -> dict[str, Any]:
    """A row's FLIP map after the step, by the step's declaration alone (rule 31).

    A kept field keeps its entry. A renamed field's entry moves to the new name. A field built
    from one old field takes that field's entry, and so does each of several built from it. A
    dropped field's entry goes with it. A new field from no old field has none.
    """
    before: dict[str, Any] = dict(flip) if isinstance(flip, dict) else {}
    after = dict(before)
    for new_name, old_name in step.renames.items():
        if old_name in before:
            after[new_name] = before[old_name]
    for new_name, old_name in step.derived.items():
        if isinstance(old_name, str) and old_name in before:
            after[new_name] = before[old_name]
    for old_name in (*step.renames.values(), *step.drops):
        after.pop(old_name, None)
    return after


def _carried_at(type_slug: str, carried_by: str, using: str) -> datetime:
    """When the migration ``carried_by`` names was applied on this database (rule 34).

    That moment divides a row's FLIP entries: a write recorded before it asserted a value of the
    version before, and one recorded at or after it was made by code that already knew the
    version (:class:`_EntryAges`). A name the database has no record of applying is refused, so
    the repair never guesses which side an entry is on.
    """
    from django.db.migrations.recorder import MigrationRecorder

    app_label, _, name = carried_by.partition(".")
    applied = (
        MigrationRecorder(connections[using])
        .migration_qs.filter(app=app_label, name=name)
        .values_list("applied", flat=True)
        .first()
    )
    if not app_label or not name or applied is None:
        raise VersionMigrationRefused(
            f"{type_slug!r}: carried_by names {carried_by!r}, and this database has no record of applying a "
            "migration of that app and name. Name the migration that converted the rows, as 'app_label.name'"
        )
    return cast("datetime", applied)


#: The events by which a batch wrote a row. A re-observation changed nothing, a skip and an
#: authority proposal wrote nothing, and a maintenance event is the grid's own re-derivation: none
#: of them asserted a field, so none of them dates a FLIP entry.
_WRITING_EVENTS = ("create", "update", "delete", "link", "unlink", "force_reimport")


class _EntryAges:
    """Which FLIP entries a carried version still has to move: those asserted before it (rule 34).

    A FLIP entry is the id of the batch that asserted the field on this row. The batch's own
    creation time does not date the assertion: a run opens one batch at its kickoff and writes
    through it until it ends, so a batch opened before the conversion can have asserted a field
    after it (PR# 1715 - tap, Codex). What dates it is the record of the write: the batch's events
    on this row. An entry is moved only when every write its batch made to the row is before the
    conversion. Where the batch wrote the row on both sides, or the grid holds no event of that
    batch writing the row, the time of the assertion cannot be established: the entry is left
    where it is and counted, and nothing is inferred from the batch's age.
    """

    def __init__(self, carried_at: datetime, using: str) -> None:
        self.carried_at = carried_at
        self.using = using
        self.unplaced = 0
        #: Entries dated before the conversion, which the step's declaration moves.
        self.moved = 0
        #: Of the unplaced: no event of the entry's batch writing the row (or the entry is no id),
        #: and a batch that wrote the row on both sides of the conversion.
        self.undated = 0
        self.straddling = 0

    def before(self, flip: Mapping[str, Any], entity_id: Any) -> dict[str, Any]:
        """The entries of ``flip`` that every write of their batch to this row places before the conversion."""
        from django.db.models import Max, Min

        from tap_grid.models import BatchEvent

        from tap_grid.flip_keys import entry_batch, is_whole_entry

        def batches_of(value: Any) -> list[str | None]:
            # A field tracked per key holds an entry per key (req-grid-flip-nested rule 3).
            if not is_whole_entry(value):
                return [entry_batch(entry) for entry in value.values()]
            return [value if isinstance(value, str) else None]

        ids = _uuids(sorted({batch for value in flip.values() for batch in batches_of(value) if batch}))
        wrote: dict[str, tuple[datetime, datetime]] = {}
        if ids:
            for found in (
                BatchEvent.objects.using(self.using)
                .filter(entity_id=entity_id, batch__entity_id__in=ids, event_type__in=_WRITING_EVENTS)
                .values("batch__entity_id")
                .annotate(first=Min("timestamp"), last=Max("timestamp"))
            ):
                wrote[str(found["batch__entity_id"])] = (found["first"], found["last"])
        legacy: dict[str, Any] = {}
        for name, value in flip.items():
            if not is_whole_entry(value):
                # A per-key entry moves as one when every key's batch wrote this row before the
                # conversion; one undated key leaves the whole field standing.
                spans = [wrote.get(batch) if batch else None for batch in batches_of(value)]
                if not spans or any(found is None for found in spans):
                    span = None
                else:
                    span = (min(found[0] for found in spans), max(found[1] for found in spans))  # type: ignore[index]
            else:
                span = wrote.get(value) if isinstance(value, str) else None
            if span is None:
                self.unplaced += 1  # no record of that batch writing this row, or not an id
                self.undated += 1
            elif span[1] < self.carried_at:
                legacy[name] = value
                self.moved += 1
            elif span[0] < self.carried_at:
                self.unplaced += 1  # the batch wrote the row on both sides of the conversion
                self.straddling += 1
        return legacy


def _uuids(values: list[str]) -> list[uuid.UUID]:
    """The values that are ids; a FLIP entry that is not one names no batch."""
    out: list[uuid.UUID] = []
    for value in values:
        try:
            out.append(uuid.UUID(value))
        except ValueError:
            continue
    return out


def _carry_flip_asserted_before(flip: Any, step: version_links.Step, ages: _EntryAges, entity_id: Any) -> dict[str, Any]:
    """A row's FLIP map after a version carried earlier, decided entry by entry (rule 34).

    The entries asserted before the version was carried are moved by the step's declaration, as
    :func:`_carry_flip` moves a whole map. Every other entry stands exactly as it is, and where
    both name a field the standing one wins: it was written by code that knew the version, and
    names the source of the value the field holds now.
    """
    whole: dict[str, Any] = dict(flip) if isinstance(flip, dict) else {}
    legacy = ages.before(whole, entity_id)
    standing = {name: value for name, value in whole.items() if name not in legacy}
    return {**_carry_flip(legacy, step), **standing}


def _derived_spine(target: _Target, pk: Any, entity: Any, using: str) -> dict[str, Any]:
    """The name and event time the installed class derives from the row as now stored, where they
    differ. The stored key is brought in step for the whole type afterwards, by its own catch-up."""
    from tap_grid.dimension_map import grid_derived_update, with_grid_derived
    from tap_grid.event_time import derive_for_instance

    live = target.live.all_objects.using(using).get(pk=pk)
    updates: dict[str, Any] = {}
    name = live.get_name()
    if entity.name != name:
        updates["name"] = name
    event = derive_for_instance(live)
    for column, value in event.as_columns().items():
        if getattr(entity, column) != value:
            updates[column] = value
    stored_dims = entity.dimensions or {}
    if dict(with_grid_derived(stored_dims, event.as_dimensions())) != stored_dims:
        time_update = grid_derived_update(event.as_dimensions())
        if time_update is not None:
            updates["dimensions"] = time_update
    return updates


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


def apply_version(
    apps: Any,
    schema_editor: Any,
    type_slug: str,
    *,
    to_version: int,
    carried_by: str = "",
) -> MigrationReport:
    """Carry every stored row of ``type_slug`` from version ``to_version - 1`` to ``to_version``.

    Called from a ``RunPython`` in the migration that ships the version, after the operations
    that add the columns the step writes and before the ones that remove the columns it reads or
    change a column's type::

        def forwards(apps, schema_editor):
            apply_version(apps, schema_editor, "widget", to_version=2)

    Raises :class:`VersionMigrationRefused`, having changed nothing, where a check fails or the
    step refuses a record. Anything it raises rolls the migration back with it, and the applied
    version stays where it was.

    A type the grid holds no rows of, in a database that has never catalogued it, is left alone:
    its first registration records the version its class declares. A type already at
    ``to_version`` or beyond is left alone too, so a migration can be run again.

    ``carried_by`` names an earlier migration that already converted the rows' values to
    ``to_version`` with its own statements and never recorded the version (rule 18's data half,
    done without this adapter). The step's function is then not run: the rows are no longer
    version ``to_version - 1`` records, and the function would refuse or change them. What that
    migration did not do is done here: of each row's FLIP map, the entries asserted before that
    migration was applied are carried by the step's declaration (rule 31) and every later entry
    is left as it is (rule 34), and the applied version is recorded. The checks before any change still run, and
    a grid at another version than ``to_version - 1`` is refused or left alone exactly as above.
    """
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid import model_version
    from tap_grid.caller_context import CallerContext

    using = getattr(getattr(schema_editor, "connection", None), "alias", DEFAULT_DB_ALIAS)
    # The batch, its events and the actor are written through helpers that use the default
    # database. A migration aimed at another one would split its work across two, so it is refused.
    if using != DEFAULT_DB_ALIAS:
        raise VersionMigrationRefused(
            f"{type_slug!r} cannot be carried to version {to_version} on the database {using!r}: the "
            f"adapter works on the {DEFAULT_DB_ALIAS!r} database only."
        )
    # The rule that a failed migration leaves the applied version where it was holds only while
    # the whole migration is one transaction. In a migration that sets ``atomic = False`` the
    # adapter's own transaction would commit, and a later operation could then fail on its own.
    if schema_editor is not None and not getattr(schema_editor, "atomic_migration", True):
        raise VersionMigrationRefused(
            f"{type_slug!r} cannot be carried to version {to_version} from a migration that sets "
            "atomic = False: the rows, the applied version and the schema operations beside them must "
            "succeed or fail together. Leave the migration atomic, which is Django's default."
        )
    target = _target(apps, type_slug)
    report = MigrationReport(type_slug, to_version - 1, to_version)

    if to_version <= FIRST_VERSION or to_version > target.declared:
        raise VersionMigrationRefused(
            f"{type_slug!r} is declared at version {target.declared}; a migration cannot carry it to version {to_version}"
        )
    link = version_links.links_for(type_slug).links.get(to_version)
    where = version_links.describe(to_version)
    if isinstance(link, version_links.Break):
        raise VersionMigrationRefused(
            f"{type_slug!r}: the link from {where} is a declared break ({link.reason}). No step carries stored "
            "rows across it"
        )
    if not isinstance(link, version_links.Step):
        raise VersionMigrationRefused(f"{type_slug!r}: no step is declared from {where}")

    with transaction.atomic(using=using):
        held = _held(target, using)
        ages: _EntryAges | None = None
        applied = _locked_applied_version(target, held, using)
        if applied is None:
            report.note = "the grid holds no rows of the type and has not catalogued it; nothing to carry"
            return report
        if applied >= to_version:
            report.note = f"the rows are already at version {applied}"
            return report
        if applied != to_version - 1:
            raise VersionMigrationRefused(
                f"{type_slug!r}: the rows are at version {applied} and this migration starts from version "
                f"{to_version - 1}. Apply the migration to version {applied + 1} first"
            )

        # Rule 33: every check before any change.
        problems: list[str] = []
        violations = _edge_violations(target, using) if link.tightens_edges else []
        problems.extend(
            f"the edge rules of {type_slug!r} from {where} would refuse {found}. Retire or correct those edges "
            "through an ordinary batch and migrate again; retirement by id is allowed while the versions disagree"
            for found in violations
        )
        # A version carried earlier has had its column changes too: there is no retyped history
        # value left to plan for, and the history table is at its final shape.
        discard = [] if carried_by else _history_plan(target, link, to_version, using, problems)
        if problems:
            raise VersionMigrationRefused(
                f"The migration of {type_slug!r} from {where} is refused and nothing was changed:\n  "
                + "\n  ".join(problems)
            )

        if held:
            actor = _actor()
            # Bound as well as authorized, as every no-request boundary binds its program actor
            # (`acting_as`): `migrate` runs with no caller bound, and the batch's own gate
            # (`create_batch`'s `grid.write` check) reads the bound caller, not this block's. Without
            # the binding it found none and a step that changed a stored row aborted boot (Issue#
            # 1999 - tap). The prior caller, if any, is bound again on exit.
            with acting_as(actor), authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="apply_version"):
                if carried_by:
                    ages = _EntryAges(_carried_at(type_slug, carried_by, using), using)
                _carry_rows(target, link, to_version, using, actor, report, ages=ages)
        # History outlives the rows it describes, so a declared discard is applied whether or not
        # the type holds a live row: a value left behind would fail the column change that follows.
        for name, new_type in discard:
            report.history_discarded[name] = _discard_unconvertible(target.history, name, new_type, using)
        if report.history_discarded and report.batch_id is None:
            logger.info(
                "[5f1b] %s: history values discarded with no row changed: %s", type_slug, report.history_discarded
            )
        model_version.set_applied_version(type_slug, to_version, using=using)
        report.applied = True
        if carried_by:
            report.note = f"the rows' values were carried by {carried_by}; the version and the FLIP maps are recorded here"
            if ages is not None:
                report.flip_moved = ages.moved
            if ages is not None and ages.unplaced:
                report.flip_unplaced = ages.unplaced
                report.note += (
                    f"; {ages.unplaced} FLIP entr(ies) could not be dated and were left as they are: "
                    f"{ages.undated} with no record of their batch writing the row, "
                    f"{ages.straddling} whose batch wrote the row on both sides of the conversion"
                )
        _settle_deferred_checks(schema_editor, using)
    logger.info(
        "[5f1a] %s carried from %s: %s row(s) read, %s changed, batch %s, FLIP entries moved %s, left undated %s%s",
        type_slug,
        where,
        report.rows,
        report.changed,
        report.batch_id,
        report.flip_moved,
        report.flip_unplaced,
        f" ({report.note})" if report.note else "",
    )
    return report


def _locked_applied_version(target: _Target, held: bool, using: str) -> int | None:
    """The version applied to the type's rows, read under a lock on its catalog row.

    The lock is held to the end of the transaction, so a second migration of the same type waits
    here, and when the first commits it reads the version the first applied and does nothing. A
    step is not run twice.

    A type the grid holds rows of and has never catalogued gets its catalog row here, at version
    1: rows written before versions were recorded are at version 1, which is what its first
    registration would record. The slug is unique, so of two callers creating it one waits for
    the other, and both then lock the same row. A type with no rows and no catalog row has
    nothing to lock and nothing to carry: None.
    """
    from tap_grid.models import EntityType, EntityTypeKind

    catalog = EntityType.objects.using(using)
    if held and not catalog.filter(slug=target.slug).exists():
        catalog.get_or_create(
            slug=target.slug,
            defaults={
                "name": target.slug,
                "kind": EntityTypeKind.EDGE if target.kind == EDGE else EntityTypeKind.NODE,
                "model_version": FIRST_VERSION,
            },
        )
    locked: int | None = (
        catalog.select_for_update().filter(slug=target.slug).values_list("model_version", flat=True).first()
    )
    return locked


def _settle_deferred_checks(schema_editor: Any, using: str) -> None:
    """Run the foreign-key checks the adapter's writes deferred, now.

    PostgreSQL refuses to alter a table that has deferred checks waiting ("pending trigger
    events"), and the operations after the adapter in the same migration alter these tables: a
    column is removed, or changes type. A history row names its user and a batch event its batch,
    and both checks are deferred to the end of the transaction unless they are run here.
    """
    connection = connections[using]
    if connection.vendor != "postgresql":
        return
    # Two constant statements, with nothing put into them. Through the migration's own schema
    # editor where there is one; a caller with none (a test) has only the connection.
    if schema_editor is not None and getattr(schema_editor, "connection", None) is connection:
        schema_editor.execute(_CHECK_NOW)
        schema_editor.execute(_DEFER_AGAIN)
        return
    with connection.cursor() as cursor:
        cursor.execute(_CHECK_NOW)
        cursor.execute(_DEFER_AGAIN)


def _open_batch(target: _Target, to_version: int, actor: Any) -> Batch:
    from tap_grid.batch import create_batch

    where = version_links.describe(to_version)
    return create_batch(
        source=BATCH_SOURCE,
        actor=actor,
        name=f"Model version: {target.slug} {where}"[:200],
        description=(
            f"Grid maintenance: the stored rows of {target.slug} carried from {where} by the step its author "
            "declared. Each changed row has a new revision and a history row; this batch observed nothing and "
            "is the source of no value."
        ),
        metadata={"reason": REASON, "type": target.slug, "from_version": to_version - 1, "to_version": to_version},
    )


def _locked_rows(target: _Target, using: str) -> Any:
    """Every row of the type in key order, a page at a time, each page locked as it is read.

    Pages by key and not a server-side cursor: a cursor does not survive a savepoint that is
    rolled back around it, and a migration runs inside whatever transaction its caller opened.
    """
    last: Any = None
    while True:
        page = _queryset(target, using).select_for_update().order_by("pk")
        if last is not None:
            page = page.filter(pk__gt=last)
        rows = list(page[:CHUNK])
        if not rows:
            return
        yield from rows
        last = rows[-1].pk


def _has_field(model: Any, name: str) -> bool:
    """Whether a migration-state model has the field ``name`` at this point of the migration."""
    return any(f.name == name for f in model._meta.concrete_fields)


def _carry_rows(
    target: _Target,
    step: version_links.Step,
    to_version: int,
    using: str,
    actor: Any,
    report: MigrationReport,
    *,
    ages: _EntryAges | None = None,
) -> None:
    """Every row of the type through the step: retired rows with live ones (rule 30).

    With ``ages`` the rows' values were converted earlier (``apply_version``'s ``carried_by``):
    the step's function is not called, and of each row's FLIP map only the entries asserted
    before that conversion move (rule 34).
    """
    from tap_grid.batch import close_batch, record_batch_event
    from tap_grid.models import BatchEventType, Entity
    from tap_grid.write_guard import below_pipeline_write

    fields = _own_fields(target)
    by_name = {f.name: f for f in fields}
    final = to_version == target.declared
    where = version_links.describe(to_version)
    batch: Batch | None = None
    refused: list[str] = []
    # Locked as they are read, and held to the end of the transaction: the FLIP map and the
    # properties are written back whole, and no other writer can change the row in between.
    for row in _locked_rows(target, using):
        report.rows += 1
        before = _record(target, row, fields)
        try:
            after = step.upgrade(dict(before)) if ages is None else dict(before)
        except version_links.RecordRefused as refusal:
            refused.append(f"{row.entity_id}: {refusal}")
            continue
        except Exception as failure:  # noqa: BLE001 — a step is an author's code; its failure refuses the migration
            refused.append(f"{row.entity_id}: the step failed ({type(failure).__name__[:80]})")
            continue
        if refused:
            continue
        if not isinstance(after, dict):
            refused.append(f"{row.entity_id}: the step returned a {type(after).__name__[:80]}, not a record")
            continue

        values: dict[str, Any] = {}
        changed: list[str] = []
        if target.kind == EDGE:
            if after != before:
                values["properties"] = after
                changed = sorted(set(before) ^ set(after) | {k for k in before if k in after and before[k] != after[k]})
        else:
            unknown = sorted(name for name in after if name not in by_name)
            if unknown:
                raise VersionMigrationRefused(
                    f"{target.slug!r}: the step from {where} returned {', '.join(unknown)}, which the table has "
                    "no column for at this point of the migration. Add the field in an operation before this one"
                )
            for name, value in after.items():
                if value != before.get(name):
                    values[by_name[name].attname] = by_name[name].to_python(value)
                    changed.append(name)
        if target.kind != NODE:
            flip = row.flip_map
        elif ages is None:
            flip = _carry_flip(row.flip_map, step)
        else:
            flip = _carry_flip_asserted_before(row.flip_map, step, ages, row.entity_id)
        if not values and flip == row.flip_map:
            continue  # a row the step returns unchanged is not written

        if batch is None:
            batch = _open_batch(target, to_version, actor)
            report.batch_id = str(batch.entity_id)
        now = timezone.now()
        if flip != row.flip_map:
            values["flip_map"] = flip
        # A typed row named its batch itself until the column was removed (Issue# 1288 - tap); a
        # migration that runs at a state before that removal still writes it. The history row
        # below names the batch either way.
        if _has_field(target.rows, "batch_id"):
            values["batch_id"] = report.batch_id
        target.rows._default_manager.using(using).filter(pk=row.pk).update(**values)
        for attname, value in values.items():
            setattr(row, attname, value)

        entity = Entity.objects.using(using).get(pk=row.entity_id)
        spine: dict[str, Any] = {
            "version": models.F("version") + 1,
            "updated_at": now,
            "last_changed_batch_id": batch.entity_id,
        }
        if final:
            spine.update(_derived_spine(target, row.pk, entity, using))
        with below_pipeline_write(WRITER):
            Entity.objects.using(using).filter(pk=entity.pk).update(**spine)  # TAP-WRITE-COV: version migration

        if target.history is not None:
            copied = {f.attname: getattr(row, f.attname) for f in target.rows._meta.concrete_fields}
            # The history row records the batch that produced it, and the spine copies as the entity
            # row stands after this write, not as the typed row was read (req-grid-entity-spine-copies
            # rule 12). Each only where the migration state has the column.
            if _has_field(target.history, "batch_id"):
                copied["batch_id"] = report.batch_id
            if _has_field(target.history, "spine_dimensions"):
                retired, dimensions = (
                    Entity.objects.using(using).values_list("deleted_at", "dimensions").get(pk=entity.pk)
                )
                copied["spine_deleted_at"] = retired
                copied["spine_dimensions"] = dimensions
            # The event time the entity row holds after this write (req-grid-history-event-time
            # rule 2), where the migration state has the history columns.
            if _has_field(target.history, "event_start"):
                copied.update(Entity.objects.using(using).values(*SPINE_EVENT_FIELDS).get(pk=entity.pk))
            target.history._default_manager.using(using).create(
                **copied,
                history_date=now,
                history_type="~",
                history_user_id=getattr(actor, "pk", None),
                history_change_reason=f"model version {where}"[:100],
            )
            report.history_rows += 1
        record_batch_event(
            entity,
            BatchEventType.MAINTENANCE,
            model_name=target.live.__name__,
            actor=actor,
            metadata={
                "reason": REASON,
                "type": target.slug,
                "from_version": to_version - 1,
                "to_version": to_version,
                "fields": sorted(changed),
            },
            batch_id=report.batch_id,
        )
        report.changed += 1

    if refused:
        shown = "\n  ".join(refused[:SAMPLE])
        more = f"\n  and {len(refused) - SAMPLE} more" if len(refused) > SAMPLE else ""
        raise VersionMigrationRefused(
            f"The migration of {target.slug!r} from {where} is refused: the step refused {len(refused)} "
            f"record(s), and nothing was changed.\n  {shown}{more}"
        )
    if final and target.kind == NODE:
        # The stored key on the spine, for every row of the type, by the catch-up a migration that
        # rewrites key values is told to call (req-grid-entity-natural-key). Always, and not only
        # where a row changed: a version can change which fields make the key and leave every
        # value as it was, and the stored keys are then stale with no row written. The catch-up
        # derives from the installed class, so it runs in the migration that arrives at the
        # version that class declares.
        from tap_grid.spine_natural_key import resync_natural_keys

        resync_natural_keys(target.slug, using=using)
    if batch is not None:
        close_batch(batch)
