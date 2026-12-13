"""The write matrix's kit: run one scenario under one write engine and say what it left.

A scenario (``tap_grid/write_matrix``) is run twice from the same starting grid, once with
``TAP_GRID_WRITE_ENGINE=per_row`` (the unbuffered pipeline, the reference) and once with ``auto``
(the buffered pipeline), and the two runs must agree on three things:

(a) what every call reported: success, each operation's result, its error codes and warnings;
(b) what every behaviour the scenario gave a type could read of the grid at the moment it ran;
(c) the rows left in every table the scenario can touch: batch events in order, the spine, the
    typed rows, the history rows of each object in order, the edges and the batch rows.

Generated ids and write-time timestamps are left out, as the requirement leaves them out
(req-grid-service-batch-setbased rule 16). Every id the scenario chooses is fixed, so the same
object has the same id under both engines; ids are printed as the scenario's own names.

Everything here goes through the public surface: ``tap_grid.services.write_batch``,
``tap_grid.grift.grift_import`` and the ``TAP_GRID_WRITE_ENGINE`` setting. Nothing reads the write
buffer, whose internals are still moving. Faults are injected where a row is inserted (the model's
``save`` and the queryset's ``bulk_create``), which is the same place whichever engine inserts it.

The kit lives beside the tests because it calls the write surface directly, as a test does.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from unittest import mock

import pytest
from django.db import models as django_models
from django.db import transaction
from django.db.models import QuerySet
from django.db.models.signals import post_save, pre_save
from django.test import override_settings

from tap_grid import batch_consistency, set_lookup
from tap_grid.caller_context import CallerContext
from tap_grid.cascade_corpus.timing import contend
from tap_grid.dimension_names import view
from tap_grid.grift import grift_import
from tap_grid.grift.upgrade import build_header
from tap_grid.models import Batch, BatchEvent, Edge, Entity
from tap_grid.registry import get_model_class
from tap_grid.service_types import BatchWriteResult, CollectionWindow, WriteOperation
from tap_grid.services import write_batch
from tap_grid.write_matrix import model as reference_model
from tap_grid.write_matrix.loader import Scenario

__all__ = [
    "REFERENCE",
    "UNDER_TEST",
    "Run",
    "check_candidate",
    "check_reference",
    "compare",
    "judge",
    "run",
    "run_and_undo",
]

#: The unbuffered pipeline: the reference the buffered one is held to.
REFERENCE = "per_row"
#: What a deployment runs when it sets nothing.
UNDER_TEST = "auto"

NODE = "grid_fixtures__node"
HUB = "grid_fixtures__hub"
FIXTURE_TYPES = (NODE, HUB)
LINKS = reference_model.LINKS
NESTS = reference_model.NESTS
TYPED_FIELDS = ("name", "description", "kind", "severity_score", "is_open", "observed_at", "tags", "flip_map")
#: The history columns the differential leaves out: ids the database or the recorder generates and
#: the recorder's own write time. Every other column of a history row is compared.
HISTORY_GENERATED = ("id", "history_id", "history_date")
#: How the engine names the receiver `_connect` installs, in a reason it reports (`receiver:<name>`).
CONNECTED_RECEIVER = f"receiver:{__name__}._connect.<locals>.receiver"

_ID_BASE = 0x0F00D000_0000_7000_8000_000000000000
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


@dataclass
class Built:
    """The scenario's names and the fixed ids they stand for in one run."""

    ids: dict[str, uuid.UUID]
    batches: tuple[str, ...]
    names: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.names = {str(entity_id): name for name, entity_id in self.ids.items()}

    @property
    def batch_ids(self) -> list[uuid.UUID]:
        return [self.ids[name] for name in self.batches]

    @property
    def object_ids(self) -> list[uuid.UUID]:
        return [entity_id for name, entity_id in self.ids.items() if name not in self.batches]

    def symbolic(self, value: Any) -> Any:
        """``value`` with every id the scenario chose replaced by its name, and times as text."""
        if isinstance(value, uuid.UUID):
            return self.names.get(str(value), str(value))
        if isinstance(value, str):
            return _UUID.sub(lambda found: self.names.get(found.group(0).lower(), found.group(0)), value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {self.symbolic(key): self.symbolic(inner) for key, inner in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.symbolic(inner) for inner in value]
        return value


@dataclass
class Run:
    """What one run of a scenario under one engine reported and left."""

    engine: str
    built: Built
    #: one per call (the steps, then the holder, then the contender), ids as names
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    #: per call: the per-operation tokens of a write_batch call, or None for a GRIFT import
    tokens: list[list[str] | None] = field(default_factory=list)
    #: per call: what became of a GRIFT import's batch, or None for a write_batch call
    fates: list[str | None] = field(default_factory=list)
    #: per write_batch call: the engine's own account of why it ran as it did
    engine_reasons: list[str | None] = field(default_factory=list)
    readings: list[dict[str, Any]] = field(default_factory=list)
    rows: dict[str, Any] = field(default_factory=dict)
    #: per batch row left behind: the engine record in its metadata, or None when it has none.
    #: It differs between the engines by design, so it is kept out of ``rows`` and judged apart.
    engine_records: dict[str, Any] = field(default_factory=dict)
    added: dict[str, int] = field(default_factory=dict)
    #: how many bulk inserts an injected fault refused: none under per_row, which issues none
    bulk_refusals: int = 0
    #: whether the buffer logged that a bulk write failed and its rows were written singly
    fallback_logged: bool = False
    #: whether a refused bulk event insert named a row past its first chunk: the call's
    #: ``batch_size`` was smaller than the position of the row the fault names
    refused_in_a_later_chunk: bool = False


def build(scenario: Scenario, namespace: int = 0) -> Built:
    """Fix an id for every name. Two runs in one database take two namespaces."""
    batches = tuple(dict.fromkeys(step["batch"] for step in scenario.all_steps()))
    ids = {
        name: uuid.UUID(int=_ID_BASE + (namespace << 24) + position)
        for position, name in enumerate(scenario.names, start=1)
    }
    return Built(ids=ids, batches=batches)


# --- calls ---------------------------------------------------------------------------------


def _window(op: dict[str, Any]) -> CollectionWindow | None:
    stated = op.get("collected")
    return CollectionWindow(start=stated["start"], end=stated["end"]) if stated else None


def _operation(op: dict[str, Any], built: Built) -> WriteOperation:
    verb = op["verb"]
    own = str(built.ids[op["id"]])
    if verb == "create_node":
        return WriteOperation(
            verb=verb,
            type_slug=op["type"],
            payload=dict(op["props"]),
            entity_id=own,
            entity_expected_version=op.get("expected_version"),
            collected=_window(op),
        )
    if verb == "create_edge":
        return WriteOperation(
            verb=verb,
            edge_type=op.get("edge", LINKS),
            from_target=str(built.ids[op["from"]]),
            to_target=str(built.ids[op["to"]]),
            entity_id=own,
        )
    if verb == "patch_node":
        return WriteOperation(
            verb=verb,
            target=own,
            payload=dict(op["props"]),
            entity_expected_version=op.get("expected_version"),
            collected=_window(op),
        )
    if verb == "replace_node":
        return WriteOperation(
            verb=verb,
            target=own,
            payload=dict(op["props"]),
            absent=op.get("absent", "reset"),
            entity_expected_version=op.get("expected_version"),
            collected=_window(op),
        )
    if verb == "delete_node":
        return WriteOperation(
            verb=verb,
            target=own,
            reason="operator",
            cascade=op.get("cascade", "none"),
            entity_expected_version=op.get("expected_version"),
        )
    return WriteOperation(verb="delete_edge", target=own, reason="operator")


def _token(result: Any) -> str:
    """One operation's result as the scenario files write it (see the schema's ``token``)."""
    if not result.success:
        return f"fail:{result.errors[0].code}" if result.errors else "fail"
    if any(str(warning).startswith("noop_already_tombstoned") for warning in result.warnings):
        return "noop"
    if result.operation in ("delete_node", "delete_edge"):
        return "delete" if result.operation == "delete_node" else "unlink"
    if result.state == "unchanged":
        return "observe"
    if result.operation == "create_node":
        return "create"
    if result.operation == "create_edge":
        return "link"
    return "update"


def _write_batch(step: dict[str, Any], built: Built, into: Run) -> None:
    result: BatchWriteResult = write_batch(
        [_operation(op, built) for op in step["ops"]],
        caller_context=CallerContext(batch_id=str(built.ids[step["batch"]])),
        dry_run=bool(step.get("dry_run", False)),
    )
    into.outcomes.append(
        built.symbolic(
            {
                "success": result.success,
                "dry_run": result.dry_run,
                "engine": result.engine,
                "errors": [error.code for error in result.errors],
                "results": [
                    {
                        "success": r.success,
                        "operation": r.operation,
                        "entity": r.entity_id,
                        "state": r.state,
                        "errors": [error.code for error in r.errors],
                        "warnings": list(r.warnings),
                    }
                    for r in result.results
                ],
            }
        )
    )
    into.tokens.append([_token(r) for r in result.results])
    into.fates.append(None)
    into.engine_reasons.append(result.engine_reason)


def _document(step: dict[str, Any], built: Built) -> dict[str, Any]:
    """The step as one single-batch GRIFT document, every object addressed by its fixed id."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    removed_nodes: list[dict[str, Any]] = []
    removed_edges: list[dict[str, Any]] = []
    for op in step["ops"]:
        own = str(built.ids[op["id"]])
        if op["verb"] in ("create_node", "replace_node"):
            model_cls: Any = get_model_class(op["type"])
            envelope = {
                "entity_id": own,
                "entity_type": op["type"],
                "name": op["props"].get("name", ""),
                # The type's own defaults, stated: an empty map on a re-import would clear them.
                "dimensions": dict(getattr(model_cls, "DEFAULT_DIMENSIONS", {}) or {}),
            }
            nodes.append({"entity": envelope, "node": dict(op["props"])})
        elif op["verb"] == "create_edge":
            edges.append(
                {
                    "entity": {"entity_id": own, "entity_type": "edge", "dimensions": {}},
                    "edge": {
                        "edge_type": op.get("edge", LINKS),
                        "properties": {},
                        "from_entity_id": str(built.ids[op["from"]]),
                        "to_entity_id": str(built.ids[op["to"]]),
                    },
                }
            )
        elif op["verb"] == "delete_node":
            removed_nodes.append({"entity_id": own, "entity_type": op["type"], "reason": "no longer observed"})
        else:
            removed_edges.append({"entity_id": own, "entity_type": "edge", "reason": "no longer observed"})
    container: dict[str, Any] = {
        "batch_entity": {
            "entity_id": str(built.ids[step["batch"]]),
            "entity_type": "batch",
            "name": step["batch"],
            "dimensions": {},
        },
        "batch_node": {
            "name": step["batch"],
            "description": "",
            "description_json": None,
            "source": "write_matrix",
            "metadata": {},
        },
        "nodes": nodes,
        "edges": edges,
    }
    if removed_nodes or removed_edges:
        container["deletes"] = {
            "on_missing": "error",
            "on_tombstoned": "error",
            "edges": removed_edges,
            "nodes": removed_nodes,
        }
    document: dict[str, Any] = {"_reserved": {}, "batches": [container]}
    return {"metadata": build_header(document), **document}


def _grift_import(step: dict[str, Any], built: Built, into: Run) -> None:
    result: Any = grift_import(_document(step, built))
    batch_id = str(built.ids[step["batch"]])
    imported = {str(b.batch_entity_id): b for b in result.imported_batches}
    skipped = {str(b.batch_entity_id) for b in result.skipped_batches}
    batch_model: Any = Batch
    if batch_id in skipped:
        fate = "skipped"
    elif (
        batch_id in imported
        and imported[batch_id].errors_count == 0
        and batch_model.all_objects.filter(entity_id=batch_id).exists()
    ):
        fate = "committed"
    else:
        fate = "failed"
    into.outcomes.append(
        built.symbolic(
            {
                "success": result.success,
                "errors": sorted((issue.code, issue.path) for issue in result.errors),
                "warnings": sorted(issue.code for issue in result.warnings),
                "imported": {
                    key: (b.nodes_imported, b.edges_imported, b.errors_count) for key, b in sorted(imported.items())
                },
                "skipped": sorted(skipped),
            }
        )
    )
    into.tokens.append(None)
    into.fates.append(fate)
    into.engine_reasons.append(None)


# --- what a scenario adds to the world for the length of a run ------------------------------


@dataclass
class _Clock:
    """Which call the run is at, so a fault can come alive part-way through a scenario."""

    call: int = 0


def _history_models() -> dict[Any, str]:
    out: dict[Any, str] = {}
    for slug in FIXTURE_TYPES:
        typed: Any = get_model_class(slug)
        out[typed.history.model] = slug
    edge: Any = Edge
    out[edge.history.model] = "edge"
    return out


def _sender(on: str) -> Any:
    if on == "batch_event":
        return BatchEvent
    if on == "spine":
        return Entity
    if on.startswith("history:"):
        typed: Any = get_model_class(on.removeprefix("history:"))
        return typed.history.model
    return get_model_class(on)


def _reading(label: str, instance: Any, built: Built) -> dict[str, Any]:
    """What code running inside an operation can read of the grid right now."""
    event_model: Any = BatchEvent
    entity_model: Any = Entity
    events = [
        (event_type, built.symbolic(entity_id))
        for event_type, entity_id in event_model.objects.filter(batch__entity_id__in=built.batch_ids)
        .order_by("timestamp", "id")
        .values_list("event_type", "entity_id")
    ]
    history: dict[str, int] = {}
    for history_model in _history_models():
        for entity_id in history_model.objects.filter(entity_id__in=built.object_ids).values_list(
            "entity_id", flat=True
        ):
            name = built.symbolic(entity_id)
            history[name] = history.get(name, 0) + 1
    windows = {
        built.symbolic(pk): (built.symbolic(start), built.symbolic(end))
        for pk, start, end in entity_model.objects.filter(pk__in=built.object_ids).values_list(
            "pk", "collected_start", "collected_end"
        )
    }
    return {
        "at": label,
        # A typed row, a history row and an event name their object; a spine row is its object.
        "instance": built.symbolic(getattr(instance, "entity_id", None) or getattr(instance, "pk", None)),
        "events": events,
        "history": dict(sorted(history.items())),
        "windows": dict(sorted(windows.items())),
    }


def _connect(stack: contextlib.ExitStack, behaviour: dict[str, Any], uid: str, record: Callable[[Any], None]) -> None:
    sender = _sender(behaviour["on"])
    if behaviour["kind"] == "receiver":
        signal = pre_save if behaviour.get("signal", "post_save") == "pre_save" else post_save

        def receiver(sender: Any, instance: Any, **kwargs: Any) -> None:
            del sender, kwargs
            record(instance)

        signal.connect(receiver, sender=sender, dispatch_uid=uid, weak=False)
        stack.callback(signal.disconnect, sender=sender, dispatch_uid=uid)
        return
    hook = behaviour.get("hook", "clean")
    inherited = getattr(sender, hook)

    def overridden(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = inherited(self, *args, **kwargs)
        record(self)
        return result

    stack.enter_context(mock.patch.object(sender, hook, overridden))


def _label(behaviour: dict[str, Any]) -> str:
    how = behaviour.get("signal", "post_save") if behaviour["kind"] == "receiver" else behaviour.get("hook", "clean")
    return f"{behaviour['kind']}:{how}:{behaviour['on']}"


class _InjectedFailure(RuntimeError):
    """The failure a scenario's fault raises where a row is inserted."""


def _install_faults(stack: contextlib.ExitStack, scenario: Scenario, built: Built, clock: _Clock, into: Run) -> None:
    faults = scenario.faults
    if not faults:
        return
    history_models = _history_models()

    def live(at: str) -> list[dict[str, Any]]:
        return [f for f in faults if f["at"] == at and f.get("from_call", 0) <= clock.call]

    def names(fault: dict[str, Any], row: Any) -> bool:
        return "entity" in fault and str(getattr(row, "entity_id", "")) == str(built.ids[fault["entity"]])

    def refuse_single(at: str, row: Any) -> None:
        for fault in live(at):
            if not fault.get("bulk_only", False) and names(fault, row):
                raise _InjectedFailure(f"write matrix: the {at} of {fault['entity']} was refused")

    def refuse_bulk(at: str, rows: list[Any]) -> None:
        for fault in live(at):
            if "entity" not in fault or any(names(fault, row) for row in rows):
                into.bulk_refusals += 1
                raise _InjectedFailure(f"write matrix: a bulk {at} was refused")

    real_event_save = BatchEvent.save
    real_bulk_create = QuerySet.bulk_create

    def event_save(self: Any, *args: Any, **kwargs: Any) -> Any:
        refuse_single("event_insert", self)
        return real_event_save(self, *args, **kwargs)

    def bulk_create(self: Any, objs: Any, *args: Any, **kwargs: Any) -> Any:
        rows = list(objs)
        if self.model is BatchEvent:
            # The engine hands Django every pending event in one call and a ``batch_size``;
            # Django issues one statement per chunk. Where the refused row sits says which chunk.
            size = kwargs.get("batch_size")
            for fault in live("event_insert"):
                at = [i for i, row in enumerate(rows) if names(fault, row)]
                if at and size is not None and at[0] >= size:
                    into.refused_in_a_later_chunk = True
            refuse_bulk("event_insert", rows)
        elif self.model in history_models:
            refuse_bulk("history_insert", rows)
        return real_bulk_create(self, rows, *args, **kwargs)

    stack.enter_context(mock.patch.object(BatchEvent, "save", event_save))
    stack.enter_context(mock.patch.object(QuerySet, "bulk_create", bulk_create))
    if any(f["at"] == "history_insert" for f in faults):
        # At the insert itself, wherever it is issued: at the operation under per_row, and in the
        # buffer's row-by-row fallback under auto, after its bulk insert was refused above.
        real_model_save = django_models.Model.save

        def model_save(self: Any, *args: Any, **kwargs: Any) -> Any:
            if type(self) in history_models:
                refuse_single("history_insert", self)
            return real_model_save(self, *args, **kwargs)

        stack.enter_context(mock.patch.object(django_models.Model, "save", model_save))
    if any(f["at"] == "consistency" for f in faults):

        def injected_check(touched: batch_consistency.TouchedEntities) -> list[batch_consistency.ConsistencyFailure]:
            # What the check can read when it runs: the buffers must have been written first
            # (rule 16), so both engines' checks must find the same events, history rows and stamps.
            watched = [built.ids[fault["entity"]] for fault in live("consistency")]
            entity_model: Any = Entity
            into.readings.append(
                built.symbolic(
                    {
                        "label": "consistency check",
                        "events": BatchEvent.objects.filter(entity_id__in=watched).count(),
                        "history": sum(m.objects.filter(entity_id__in=watched).count() for m in history_models),
                        "observed_by": sorted(
                            str(b)
                            for b in entity_model.objects.filter(pk__in=watched).values_list(
                                "last_observed_batch_id", flat=True
                            )
                        ),
                    }
                )
            )
            return [
                batch_consistency.ConsistencyFailure(
                    entity_id=built.ids[fault["entity"]],
                    code="write_matrix.injected",
                    message=f"write matrix: {fault['entity']} was reported broken by an injected check",
                )
                for fault in live("consistency")
                if built.ids[fault["entity"]] in touched.node_ids
            ]

        checks = {**batch_consistency.registered_batch_checks(), "write_matrix.injected": injected_check}
        stack.enter_context(mock.patch.object(batch_consistency, "_CHECKS", checks))


@contextlib.contextmanager
def _world(scenario: Scenario, built: Built, engine: str, into: Run, clock: _Clock) -> Iterator[None]:
    """The scenario's engine, settings, behaviours and faults, for the length of one run."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(override_settings(TAP_GRID_WRITE_ENGINE=engine))
        chunk_rows = scenario.settings.get("chunk_rows")
        if chunk_rows is not None:
            event_model: Any = BatchEvent
            bound = chunk_rows * len(event_model._meta.concrete_fields)
            stack.enter_context(mock.patch.object(set_lookup, "MAX_BIND_PARAMETERS", bound))
        if scenario.settings.get("containment", False):
            stack.enter_context(mock.patch.object(get_model_class(NODE), "CONTAINMENT_EDGES", (NESTS,), create=True))
        for position, behaviour in enumerate(scenario.behaviours):
            label = _label(behaviour)

            def record(instance: Any, _label: str = label) -> None:
                into.readings.append(_reading(_label, instance, built))

            _connect(stack, behaviour, f"write_matrix.{scenario.id}.{engine}.{position}", record)
        _install_faults(stack, scenario, built, clock, into)

        class _Fallbacks(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                if "[7c1e]" in record.getMessage():
                    into.fallback_logged = True

        handler = _Fallbacks(level=logging.WARNING)
        # On the logger the buffer writes to, by its name (a public surface, unlike the module):
        # whether its record propagates to the root
        # depends on whoever configured logging last (production's config stops tap_grid propagating,
        # and a test that left it so failed A-29/31/46 in later tests, tap#1843).
        buffer_log = logging.getLogger("tap_grid.write_buffer")
        buffer_log.addHandler(handler)
        stack.callback(buffer_log.removeHandler, handler)
        yield


# --- what a run left -----------------------------------------------------------------------


def _rows(built: Built) -> dict[str, Any]:
    """Every row the scenario can touch, by name, with generated ids and write times left out."""
    event_model: Any = BatchEvent
    entity_model: Any = Entity
    edge_model: Any = Edge
    batch_model: Any = Batch
    objects, batches = built.object_ids, built.batch_ids

    events: dict[str, list[dict[str, Any]]] = {name: [] for name in built.batches}
    recorded = event_model.objects.filter(batch__entity_id__in=batches).order_by("timestamp", "id")
    for row in recorded.values(
        "batch__entity_id",
        "event_type",
        "entity_id",
        "entity_type",
        "model_name",
        "actor_id",
        "metadata",
        "collected_start",
        "collected_end",
    ):
        batch_name = built.symbolic(row.pop("batch__entity_id"))
        events.setdefault(batch_name, []).append(built.symbolic(row))
    # Events on the scenario's objects under any other batch: the two runs must agree on how many.
    stray = event_model.objects.filter(entity_id__in=objects).exclude(batch__entity_id__in=batches).count()

    spine: dict[str, Any] = {}
    for row in entity_model.objects.filter(pk__in=[*objects, *batches]):
        spine[built.symbolic(row.pk)] = built.symbolic(
            {
                "entity_type": row.entity_type,
                "name": row.name,
                "version": row.version,
                "live": row.deleted_at is None,
                "last_changed_batch_id": row.last_changed_batch_id,
                "last_observed_batch_id": row.last_observed_batch_id,
                "collected_start": row.collected_start,
                "collected_end": row.collected_end,
                "dimensions": view(row.dimensions),
            }
        )

    typed: dict[str, Any] = {}
    history: dict[str, Any] = {}
    for slug in FIXTURE_TYPES:
        typed_model: Any = get_model_class(slug)
        typed[slug] = {
            built.symbolic(row.pop("entity_id")): built.symbolic(row)
            for row in typed_model.all_objects.filter(entity_id__in=objects).values("entity_id", *TYPED_FIELDS)
        }
        history[slug] = _history(typed_model, built)

    edges = {
        built.symbolic(row.pop("entity_id")): built.symbolic(row)
        for row in edge_model.all_objects.filter(entity_id__in=objects).values(
            "entity_id", "from_entity_id", "to_entity_id", "edge_type", "properties"
        )
    }
    history["edge"] = _history(edge_model, built)

    batch_rows: dict[str, Any] = {}
    engine_records: dict[str, Any] = {}
    for row in batch_model.all_objects.filter(entity_id__in=batches).values(
        "entity_id", "name", "description", "description_json", "status", "source", "metadata", "actor_id"
    ):
        name = built.symbolic(row.pop("entity_id"))
        metadata = dict(row.pop("metadata") or {})
        # Which engine wrote the batch, and why, is recorded on the batch itself when there is a
        # reason to give (rules 3 and 16). per_row always has one, so it is judged apart.
        engine_records[name] = metadata.pop("write_engine", None)
        row["description_json"] = _without_import_time(row.get("description_json"))
        batch_rows[name] = built.symbolic({**row, "metadata": metadata})
    # The batch rows have history of their own. Its write times are left out, and so is the
    # engine record, which differs between the engines by design and is judged apart.
    batch_history: dict[str, list[dict[str, Any]]] = {}
    for row in (
        batch_model.history.filter(entity_id__in=batches).order_by("entity_id", "history_date", "history_id").values()
    ):
        for generated in (*HISTORY_GENERATED, "started_at", "closed_at"):
            row.pop(generated, None)
        name = built.symbolic(row.pop("entity_id"))
        row["retirement_copy"] = row.pop("spine_deleted_at") is not None
        row["metadata"] = {k: v for k, v in (row.get("metadata") or {}).items() if k != "write_engine"}
        row["description_json"] = _without_import_time(row.get("description_json"))
        batch_history.setdefault(name, []).append(built.symbolic(row))
    history["batch"] = dict(sorted(batch_history.items()))
    return {
        "events": events,
        "events under another batch": stray,
        "spine": dict(sorted(spine.items())),
        "typed": typed,
        "history": history,
        "edges": dict(sorted(edges.items())),
        "batches": dict(sorted(batch_rows.items())),
        "engine records": dict(sorted(engine_records.items())),
    }


def _without_import_time(description: Any) -> Any:
    """A batch's description, less the time a GRIFT import stamps into it: a write time."""
    described = copy.deepcopy(description or {})
    if isinstance(described.get("data"), dict):
        described["data"].pop("imported_at", None)
    return described


def _history(model_cls: Any, built: Built) -> dict[str, list[dict[str, Any]]]:
    """Each object's history rows, in the order they were written, every column but the generated ones."""
    out: dict[str, list[dict[str, Any]]] = {}
    rows = model_cls.history.filter(entity_id__in=built.object_ids).order_by("entity_id", "history_date", "history_id")
    for row in rows.values():
        for generated in HISTORY_GENERATED:
            row.pop(generated, None)
        name = built.symbolic(row.pop("entity_id"))
        # The copy of the spine's retirement time is a write time; whether the row has one is compared.
        row["retirement_copy"] = row.pop("spine_deleted_at") is not None
        out.setdefault(name, []).append(built.symbolic(row))
    return dict(sorted(out.items()))


def _counts() -> dict[str, int]:
    event_model: Any = BatchEvent
    entity_model: Any = Entity
    return {"entities": entity_model.objects.count(), "events": event_model.objects.count()}


# --- running -------------------------------------------------------------------------------


def run(scenario: Scenario, engine: str, namespace: int = 0) -> Run:
    """Run every call of the scenario under ``engine`` and read back what it left.

    The steps run in order on this connection. A two-writer scenario then runs its holder and
    its contender on two more connections, in the order the lock fixes, so it needs a test whose
    writes really commit (``django_db(transaction=True)``) and a namespace of its own per run.
    """
    built = build(scenario, namespace)
    result = Run(engine=engine, built=built)
    clock = _Clock()
    call = _grift_import if scenario.caller == reference_model.GRIFT_IMPORT else _write_batch
    before = _counts()
    with _world(scenario, built, engine, result, clock):
        for step in scenario.steps:
            call(step, built, result)
            clock.call += 1
        writers = scenario.writers
        if writers is not None:
            holder, contender = Run(engine=engine, built=built), Run(engine=engine, built=built)
            contend(
                built.ids[writers["lock_on"]],
                lambda: _write_batch(writers["holder"], built, holder),
                lambda: _write_batch(writers["contender"], built, contender),
                must_block=writers["must_block"],
            )
            for writer in (holder, contender):
                result.outcomes.extend(writer.outcomes)
                result.tokens.extend(writer.tokens)
                result.fates.extend(writer.fates)
                result.engine_reasons.extend(writer.engine_reasons)
        result.rows = _rows(built)
        result.engine_records = result.rows.pop("engine records")
    after = _counts()
    result.added = {key: after[key] - before[key] for key in before}
    return result


def run_and_undo(scenario: Scenario, engine: str) -> Run:
    """Run a single-connection scenario inside a savepoint and roll it back, so the next engine
    starts from the same grid and writes the same ids."""
    if scenario.writers is not None:
        raise ValueError(f"{scenario.id} has two writers; its writes must commit, so it cannot be undone")
    savepoint = transaction.savepoint()
    try:
        return run(scenario, engine)
    finally:
        transaction.savepoint_rollback(savepoint)


# --- judging -------------------------------------------------------------------------------


def _differences(where: str, reference: Any, candidate: Any) -> list[str]:
    if isinstance(reference, dict) and isinstance(candidate, dict):
        out: list[str] = []
        for key in sorted(set(reference) | set(candidate), key=str):
            if key not in candidate:
                out.append(f"{where}[{key}]: per_row has {reference[key]!r}, the buffered run has nothing")
            elif key not in reference:
                out.append(f"{where}[{key}]: per_row has nothing, the buffered run has {candidate[key]!r}")
            else:
                out.extend(_differences(f"{where}[{key}]", reference[key], candidate[key]))
        return out
    if isinstance(reference, list) and isinstance(candidate, list) and len(reference) == len(candidate):
        out = []
        for position, (mine, theirs) in enumerate(zip(reference, candidate, strict=True)):
            out.extend(_differences(f"{where}[{position}]", mine, theirs))
        return out
    if reference != candidate:
        return [f"{where}: per_row {reference!r}, buffered {candidate!r}"]
    return []


def compare(reference: Run, candidate: Run) -> list[str]:
    """Every difference between the reference run and the buffered run (empty means equal)."""
    return (
        _differences("results", reference.outcomes, candidate.outcomes)
        + _differences("readings", reference.readings, candidate.readings)
        + _differences("rows", reference.rows, candidate.rows)
        + _differences("rows added", reference.added, candidate.added)
    )


def check_reference(scenario: Scenario, reference: Run) -> list[str]:
    """Hold the reference run to the hand-authored expectation and to the reference model, so two
    engines that are wrong the same way are still caught, and to the checks that keep the
    comparison from being vacuous."""
    failures: list[str] = []
    for position, (hand, outcome) in enumerate(zip(scenario.expect, reference.outcomes, strict=True)):
        if outcome["success"] != hand["success"]:
            failures.append(f"call {position}: success {outcome['success']}, expected {hand['success']}: {outcome}")
        tokens = reference.tokens[position]
        if tokens is not None and not reference_model.tokens_agree(hand["ops"], tokens):
            failures.append(f"call {position}: operations reported {tokens}, expected {hand['ops']}")
        fate = reference.fates[position]
        if fate is not None and fate != hand["batch"]:
            failures.append(f"call {position}: the batch was {fate}, expected {hand['batch']}")
    for position, step in enumerate(scenario.all_steps()):
        if step.get("dry_run", False) and not reference.outcomes[position].get("dry_run"):
            failures.append(f"call {position}: asked for a dry run and the result does not say it was one")
    modelled = scenario.model
    if modelled is not None and modelled.rows_known:
        spine = reference.rows["spine"]
        for name in scenario.names:
            if name in reference.built.batches:
                continue
            row = spine.get(name)
            state = "absent" if row is None else ("live" if row["live"] else "tombstoned")
            if state != modelled.state(name):
                failures.append(f"{name} is {state}, the reference model says {modelled.state(name)}")
            expected = modelled.rows.get(name)
            # Versions are the model's for write_batch only: what an import's envelope does to the
            # spine (its name and dimensions) is the importer's, and the differential holds it.
            if (
                scenario.caller == reference_model.WRITE_BATCH
                and row is not None
                and expected is not None
                and expected.kind == "node"
                and row["version"] != expected.version
            ):
                failures.append(f"{name} is at version {row['version']}, the reference model says {expected.version}")
    for behaviour in scenario.behaviours:
        if not any(reading["at"] == _label(behaviour) for reading in reference.readings):
            failures.append(f"the behaviour {_label(behaviour)} never ran, so it proves nothing")
    committed = [
        position
        for position, (step, outcome) in enumerate(zip(scenario.all_steps(), reference.outcomes, strict=True))
        if outcome["success"] and not step.get("dry_run", False)
    ]
    if committed and not any(reference.rows["events"].values()):
        failures.append("calls succeeded and no event was recorded: the comparison would be vacuous")
    if not committed and reference.added != {"entities": 0, "events": 0}:
        failures.append(f"no call committed, yet rows were added: {reference.added}")
    return failures


def check_candidate(scenario: Scenario, reference: Run, candidate: Run) -> list[str]:
    """What each engine says about itself, on the result and on the batch row
    (req-grid-service-batch-setbased rules 3 and 16)."""
    failures: list[str] = []
    events_received = any(b["kind"] == "receiver" and b["on"] == "batch_event" for b in scenario.behaviours)
    for position, reason in enumerate(reference.engine_reasons):
        # A write_batch call reports its reason on its result; a GRIFT import's result has no such
        # field (its None), and its batch row is judged below.
        if reference.tokens[position] is not None and reason != "forced":
            failures.append(f"call {position}: per_row reported engine_reason {reason!r}, expected 'forced'")
    for position, reason in enumerate(candidate.engine_reasons):
        if candidate.tokens[position] is None:
            continue  # a GRIFT import's result carries no reason; its batch row is judged below
        if events_received and reason != CONNECTED_RECEIVER:
            failures.append(
                f"call {position}: a receiver is connected to batch events and the engine reported {reason!r}, "
                f"not {CONNECTED_RECEIVER!r}, the receiver that kept the batch unbuffered"
            )
        if not events_received and reason != "":
            # A hook or a receiver on one type keeps that type's operations unbuffered; only a
            # receiver on batch events is a reason about the whole batch.
            failures.append(
                f"call {position}: auto reported engine_reason {reason!r} for a batch nothing kept unbuffered"
            )
    # Every batch row left behind, whichever caller wrote it: a GRIFT import writes through
    # write_batch, so its batch carries the record too.
    forced = {"engine": "per_operation", "reason": "forced"}
    for batch, record in reference.engine_records.items():
        if record != forced:
            failures.append(f"batch {batch}: per_row left the engine record {record!r}, expected {forced!r}")
    for batch, record in candidate.engine_records.items():
        if events_received:
            if record != {"engine": "per_operation", "reason": CONNECTED_RECEIVER}:
                failures.append(
                    f"batch {batch}: a receiver on batch events kept the batch unbuffered and its row records "
                    f"{record!r}, not {CONNECTED_RECEIVER!r}"
                )
        elif record is not None:
            failures.append(f"batch {batch}: auto left the engine record {record!r} on a batch it buffered")
    # A scenario that refuses an insert must reach the buffered path it is about: per_row issues
    # no bulk insert to refuse, and auto must have had one refused. Without this a run that
    # quietly wrote row by row would report and leave exactly the same.
    insert_faults = [f for f in scenario.faults if f["at"] in ("event_insert", "history_insert")]
    if insert_faults:
        if reference.bulk_refusals:
            failures.append(f"per_row had {reference.bulk_refusals} bulk insert(s) refused; it issues none")
        if not events_received and not candidate.bulk_refusals:
            failures.append("auto never had a bulk insert refused, so the buffered path was not exercised")
        chunked = scenario.settings.get("chunk_rows") is not None
        if chunked and any(f["at"] == "event_insert" and "entity" in f for f in insert_faults):
            # A scenario about a later chunk failing: the refused row must sit past the first
            # chunk of a chunked insert, or no second chunk was exercised.
            if not candidate.refused_in_a_later_chunk:
                failures.append("the refused event was in the first chunk, or the insert was not chunked")
        if any(f.get("bulk_only", False) for f in insert_faults) and not candidate.fallback_logged:
            failures.append("a bulk-only failure did not log that its rows were written singly ([7c1e])")
    return failures


def judge(scenario: Scenario, reference: Run, candidate: Run) -> None:
    """Pass, fail, or report an expected failure, the way every corpus treats ``pending``."""
    failures = (
        check_reference(scenario, reference)
        + check_candidate(scenario, reference, candidate)
        + compare(reference, candidate)
    )
    report = f"{scenario.id} {scenario.name}\n  must hold: {scenario.must_hold}\n  " + "\n  ".join(failures)
    if scenario.pending is None:
        assert not failures, report
    elif failures:
        pytest.xfail(f"pending {scenario.pending}, verified in-body: {report}")
    else:
        pytest.fail(f"{scenario.id} holds but is still tagged pending {scenario.pending}: remove the tag")
