"""Registered pre-commit consistency checks: the second consumer of write_batch's consistency phase.

req-grid-service-batch-precommit-consistency (tap_grid/specs/spec-grid-service-batch.md).

`write_batch` runs a consistency phase after every operation in the batch has landed and before
the transaction commits. Hotlinks were its only consumer. This module is the registry that lets an
app attach a cross-row invariant to that same phase, with the same timing, the same per-op failure
attribution and the same all-or-nothing rollback, instead of inventing a hook of its own.

A check is a function `check(touched: TouchedEntities) -> list[ConsistencyFailure]`. It reads the
in-transaction graph (the batch's intended end state) and reports every failure it finds; it never
writes. It is registered once, at app `ready()`, under a stable name:

    register_batch_check("tap_cares.run_configuration", check_run_configurations)

Every registered check runs on every batch that touched anything, so a check must narrow itself to
the entities it cares about cheaply (one query by type over `touched`).
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.db.models import Q


@dataclass(frozen=True, slots=True)
class TouchedEntities:
    """What one batch wrote: node ids, and edges with both endpoints.

    `node_ids` holds every entity id an operation created, changed or retired (tombstoned rows
    included), edges included, plus both endpoints of every edge an operation created, changed or
    retired. `written_ids` is the subset an operation wrote itself (its target, its minted id or its
    result), without the endpoints that are there only because an edge names them. `edges` maps
    each touched edge's id to `(edge_type, from_entity_id, to_entity_id)`.
    """

    node_ids: frozenset[uuid.UUID]
    edges: dict[uuid.UUID, tuple[str, uuid.UUID, uuid.UUID]] = field(default_factory=dict)
    written_ids: frozenset[uuid.UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class ConsistencyFailure:
    """One invariant the batch would leave broken, about one entity."""

    entity_id: uuid.UUID
    code: str
    message: str
    field: str | None = None


BatchCheck = Callable[[TouchedEntities], list[ConsistencyFailure]]

_CHECKS: dict[str, BatchCheck] = {}


def register_batch_check(name: str, check: BatchCheck) -> None:
    """Register `check` under `name`; re-registering the same function under its name is a no-op."""
    existing = _CHECKS.get(name)
    if existing is not None and existing is not check:
        raise ValueError(f"a different batch consistency check is already registered as {name!r}")
    _CHECKS[name] = check


def registered_batch_checks() -> dict[str, BatchCheck]:
    return dict(_CHECKS)


def _as_uuid(value: object) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def collect_touched(operations: Iterable[object], result_entity_ids: Iterable[uuid.UUID | None]) -> TouchedEntities:
    """Build the touched set from a batch's operations and its results (inside the transaction)."""
    from tap_grid.models import Edge

    ids: set[uuid.UUID] = set()
    written: set[uuid.UUID] = set()
    for value in result_entity_ids:
        eid = _as_uuid(value)
        if eid is not None:
            written.add(eid)
    for op in operations:
        for attr in ("target", "entity_id"):
            eid = _as_uuid(getattr(op, attr, None))
            if eid is not None:
                written.add(eid)
        for attr in ("from_target", "to_target"):
            eid = _as_uuid(getattr(op, attr, None))
            if eid is not None:
                ids.add(eid)
    ids |= written
    edges: dict[uuid.UUID, tuple[str, uuid.UUID, uuid.UUID]] = {}
    if ids:
        rows = Edge.all_objects.filter(Q(entity_id__in=ids)).values_list(  # type: ignore[misc]  # django-stubs types all_objects as the history manager
            "entity_id", "edge_type", "from_entity_id", "to_entity_id"
        )
        for eid, edge_type, from_id, to_id in rows:
            edges[eid] = (edge_type, from_id, to_id)
            ids.add(from_id)
            ids.add(to_id)
    return TouchedEntities(node_ids=frozenset(ids), edges=edges, written_ids=frozenset(written))


def run_batch_checks(touched: TouchedEntities) -> list[ConsistencyFailure]:
    """Run every registered check and collect every failure (no first-failure bail)."""
    failures: list[ConsistencyFailure] = []
    if not touched.node_ids:
        return failures
    for _name, check in sorted(_CHECKS.items()):
        failures.extend(check(touched))
    return failures


# The operations of the write_batch call in progress, so a row-level hook can see an edge the same
# batch is about to write (GRIFT writes a node before its edges). Read-only for callers.
_CURRENT_OPERATIONS: contextvars.ContextVar[tuple[object, ...] | None] = contextvars.ContextVar(
    "tap_grid_batch_operations", default=None
)


@contextmanager
def batch_operations_scope(operations: Iterable[object]) -> Iterator[None]:
    """Expose `operations` to `pending_edges` for the duration of one write_batch call."""
    token = _CURRENT_OPERATIONS.set(tuple(operations))
    try:
        yield
    finally:
        _CURRENT_OPERATIONS.reset(token)


def pending_edges(*, from_id: uuid.UUID, edge_type: str) -> list[uuid.UUID]:
    """Target ids of `create_edge` operations of `edge_type` from `from_id` in the batch in progress."""
    ops = _CURRENT_OPERATIONS.get()
    if not ops:
        return []
    found: list[uuid.UUID] = []
    for op in ops:
        if getattr(op, "verb", None) != "create_edge" or getattr(op, "edge_type", None) != edge_type:
            continue
        if _as_uuid(getattr(op, "from_target", None)) != from_id:
            continue
        target = _as_uuid(getattr(op, "to_target", None))
        if target is not None:
            found.append(target)
    return found
