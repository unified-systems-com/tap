"""Batch service layer — batch lifecycle and event recording.

This module provides the API for:
1. Creating and managing batches
2. Recording batch events
3. Querying batch history

Note: batch_context() has been removed. Batch lifecycle is now managed by the
service layer, which generates a batch_id and threads it via CallerContext.
See req-grid-service-batch-infra and req-grid-service-batch-signals.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from django.utils import timezone

from tap_auth.capabilities import WRITE_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_grid.context import get_batch_id
from tap_grid.history import get_history_user
from tap_grid.write_guard import below_pipeline_write

if TYPE_CHECKING:
    from collections.abc import Iterable

    # Actor is generic over AUTH_USER_MODEL — not the concrete tap_auth.User
    # (req-tap-auth-user-model-5).
    from django.contrib.auth.models import AbstractUser

    from tap_grid.models import Batch, BatchEvent, Entity

logger = logging.getLogger(__name__)

#: The batch row one `write_batch` call writes into, read once for the whole call
#: (req-grid-service-batch-event-8). Unset outside a call, so every other caller reads the row itself.
_HELD_BATCH: ContextVar[Batch | None] = ContextVar("tap_grid_held_batch", default=None)


@contextmanager
def batch_row_held(batch_id: str) -> Iterator[None]:
    """Read the batch's row once and let every event recorded inside the block name it.

    `write_batch` opens this after the batch row exists, inside its transaction, so the row cannot
    go away under it: a batch is never deleted while one of its own writes is in flight, and a
    rollback discards the events with it. Without it, `record_batch_event` read the same row once
    per operation, which was one extra statement for every row a collector wrote.
    """
    from tap_grid.models import Batch

    token = _HELD_BATCH.set(cast("Batch | None", Batch.objects.filter(entity_id=batch_id).first()))
    try:
        yield
    finally:
        _HELD_BATCH.reset(token)


def _batch_row(batch_id: str | uuid.UUID) -> Batch | None:
    """The held row when it is this batch's, else the row read from the database (or None)."""
    from tap_grid.models import Batch

    held = _HELD_BATCH.get()
    if held is not None:
        try:
            # Compared as UUIDs, so another spelling of the same id (upper case, braces) still hits.
            if held.entity_id == uuid.UUID(str(batch_id)):
                return held
        except ValueError:
            pass  # not a UUID at all: the database lookup below answers it as before
    return cast("Batch | None", Batch.objects.filter(entity_id=batch_id).first())


# `source` stamped on a Batch the service layer minted for a write that supplied
# none of its own (see `tap_grid.services._impl._ensure_batch`). It names the
# service layer as the producer, which is the true answer — these batches have no
# plugin, collector or importer behind them. A consumer asking "which batches did
# plugin X produce" can therefore tell "produced by the service layer itself" from
# "producer not recorded" (`source=""`, which after this only pre-existing rows
# carry). See spec-grid-service-batch.md req-grid-service-batch-metadata-7.
AUTO_BATCH_SOURCE = "tap_grid.services.write_batch"


def _clamp_batch_name(name: str) -> str:
    """Clamp a batch name to what BOTH ends of the spine can hold.

    A batch name is written twice — onto `Batch.name` and onto the backing
    `Entity.name` — so it must fit the SHORTER of the two columns or one end
    rejects a value the other accepted. The limit is read from the model fields
    rather than hardcoded, so widening a column cannot leave a stale constant
    behind.

    Clamping here, at the one place that sets both ends, is deliberate: a caller
    composing a name from data it does not control (a schedule name, a plugin
    slug, a bundle path) cannot know the budget left after the prefix. Before
    this, an overlong composite raised inside the caller's transaction — for the
    scheduler that rolled back the slot claim too, so a schedule with a
    maximum-length name failed identically on every tick and never fired at all.
    A truncated display name is a far smaller loss than an unfireable schedule.

    This applies to AUTHORED names too, not only generated composites, and that
    is deliberate: every production caller composes from data it does not own,
    and the table-panel editor composes from raw user form input, so narrowing
    the clamp to generated names would leave a user's long panel title blowing up
    their own save. What is given up is that two names sharing a 255-character
    prefix become indistinguishable — acceptable only because `Batch.name` is a
    display label: it carries no uniqueness constraint and nothing resolves a
    batch by it (identity is the backing Entity UUID; `get_batch` and
    `batch_summary` both key on `entity_id`). A clamp that actually trims is
    logged, so the truncation is recorded rather than silent.
    """
    from tap_grid.models import Batch, Entity, clamp_to_fields

    clamped = clamp_to_fields(name, (Batch, "name"), (Entity, "name"))
    if clamped != name:
        logger.info("[5b7a] batch name truncated to %s chars to fit the column: %r", len(clamped), clamped)
    return clamped


def create_batch(
    source: str = "",
    actor: AbstractUser | None = None,
    name: str = "",
    description: str = "",
    description_json: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    entity_id: uuid.UUID | str | None = None,
) -> Batch:
    """Create a new batch.

    Args:
        source: Source identifier (e.g., 'scanner:aws').
        actor: User initiating the batch (falls back to context user).
        name: Human-readable batch name; also used as the backing Entity name.
        description: Long-form description of the batch purpose.
        description_json: Structured description payload with format and data keys.
        metadata: Additional context for the batch.
        entity_id: Optional pre-specified UUID for the backing Entity (e.g. GRIFT import).
            When omitted, a new UUIDv7 is generated.

    Returns:
        The created Batch instance.
    """
    from tap_grid.models import Batch, Entity

    actor = actor or get_history_user()

    resolved_name = _clamp_batch_name(name or f"Batch {datetime.now().isoformat()}")

    # A batch is the pipeline's own bookkeeping and cannot be written in a batch, so its rows
    # are a named below-pipeline writer: they pass the write guard only under a grid write
    # gate the caller already holds (req-tap-auth-write-batch-routing).
    with below_pipeline_write("batch"):
        # Create backing Entity for the Batch, optionally with a pre-specified ID.
        if entity_id is not None:
            resolved_id = uuid.UUID(str(entity_id)) if not isinstance(entity_id, uuid.UUID) else entity_id
            entity = Entity.objects.create(
                id=resolved_id,
                entity_type="batch",
                name=resolved_name,
            )
        else:
            entity = _create_batch_spine(resolved_name)

        from tap_grid.batch_provenance import stamp
        from tap_grid.write_identity import resolve_write_identity

        # The request's provenance rides on every batch it creates (tap_grid.batch_provenance; Q13a).
        metadata = stamp(metadata)
        return Batch.objects.create(
            entity=entity,
            source=source,
            actor=actor,
            write_identity=resolve_write_identity(actor),
            name=resolved_name,
            description=description,
            description_json=description_json,
            metadata=metadata or {},
        )


@requires_capability(WRITE_CAPABILITY, operation="create_batch")
def _create_batch_spine(name: str) -> Entity:
    """The backing Entity of a batch that names no id of its own.

    A batch is the pipeline's own bookkeeping and cannot live inside a batch, so its spine row is
    written here rather than through ``write_batch``. Gated with ``grid.write``, as the general
    Entity helper it replaces was (Issue# 957 - tap); a batch given an id joins a write that is
    already authorised and takes the other path.
    """
    from tap_grid.models import Entity

    with below_pipeline_write("batch"):
        return Entity.objects.create(entity_type="batch", name=name)


def close_batch(batch: Batch) -> Batch:
    """Close a batch successfully.

    Args:
        batch: The batch to close.

    Returns:
        The updated batch.

    Raises:
        ValueError: If batch is not open.
    """
    from tap_grid.models import BatchStatus

    if batch.status != BatchStatus.OPEN:
        raise ValueError(f"Cannot close batch in status '{batch.status}'")

    batch.status = BatchStatus.CLOSED
    batch.closed_at = timezone.now()
    with below_pipeline_write("batch"):
        batch.save(update_fields=["status", "closed_at"])
    return batch


def fail_batch(batch: Batch, error_message: str = "") -> Batch:
    """Mark a batch as failed.

    Args:
        batch: The batch to fail.
        error_message: Description of the failure.

    Returns:
        The updated batch.

    Raises:
        ValueError: If batch is not open.
    """
    from tap_grid.models import BatchStatus

    if batch.status != BatchStatus.OPEN:
        raise ValueError(f"Cannot fail batch in status '{batch.status}'")

    batch.status = BatchStatus.FAILED
    batch.closed_at = timezone.now()
    batch.error_message = error_message
    with below_pipeline_write("batch"):
        batch.save(update_fields=["status", "closed_at", "error_message"])
    return batch


def record_batch_event(
    entity: Entity,
    event_type: str,
    model_name: str = "",
    actor: AbstractUser | None = None,
    metadata: dict[str, Any] | None = None,
    batch_id: str | None = None,
    collected_start: datetime | None = None,
    collected_end: datetime | None = None,
) -> BatchEvent | None:
    """Record a change event in the current batch.

    Args:
        entity: The Entity that was affected.
        event_type: Type of change (create, update, delete, link, unlink).
        model_name: ORM model class name if applicable.
        actor: User making the change (falls back to context user).
        metadata: Additional context.
        batch_id: Explicit batch ID (falls back to context batch_id).
        collected_start: When the collector began reading the object in this pass, if the
            writer stated it (req-grid-entity-collection-time). Never the write time.
        collected_end: When it finished.

    Returns:
        The created BatchEvent, or None if no batch context.
    """
    event = build_batch_event(
        entity, event_type, model_name, actor, metadata, batch_id, collected_start, collected_end
    )
    if event is not None:
        event.save(force_insert=True)
    return event


def build_batch_event(
    entity: Entity,
    event_type: str,
    model_name: str = "",
    actor: AbstractUser | None = None,
    metadata: dict[str, Any] | None = None,
    batch_id: str | None = None,
    collected_start: datetime | None = None,
    collected_end: datetime | None = None,
) -> BatchEvent | None:
    """The event `record_batch_event` would insert, unsaved, or None if there is no batch to record in.

    The write pipeline's buffer holds these and inserts them together
    (req-grid-service-batch-setbased rule 15). The id is assigned here, at the operation, and ids
    are time-ordered, so buffered events keep their operation order.
    """
    from tap_grid.models import BatchEvent

    # Resolve batch_id: explicit param > context > None
    resolved_batch_id = batch_id or get_batch_id()
    if not resolved_batch_id:
        return None

    batch = _batch_row(resolved_batch_id)
    if batch is None:
        return None

    actor = actor or get_history_user()

    return BatchEvent(
        batch=batch,
        event_type=event_type,
        entity_id=entity.id,
        entity_type=entity.entity_type,
        model_name=model_name,
        actor=actor,
        metadata=metadata or {},
        collected_start=collected_start,
        collected_end=collected_end,
    )


def record_skip_event(batch_id: str, edge_entity_id: str, metadata: dict[str, Any]) -> BatchEvent:
    """Record that a batch declined to write an edge because an endpoint did not resolve.

    Written inside the batch's own transaction, so it commits and rolls back with the batch
    (``req-grid-import-grift-edge-endpoints-7``, ruled 2026-10-02). ``entity_id`` is the edge's
    provisional id: no entity has it, because the edge was never written, but it is the id the
    import result and the batch's issues name the edge by.

    Args:
        batch_id: The entity id of the batch that skipped the edge.
        edge_entity_id: The edge's provisional id.
        metadata: The edge type, each unresolved endpoint, and the reason.

    Returns:
        The recorded event.
    """
    from tap_grid.models import Batch, BatchEvent, BatchEventType

    actor: Any = get_history_user()
    return BatchEvent.objects.create(
        batch=Batch.objects.get(entity_id=batch_id),
        event_type=BatchEventType.SKIP,
        entity_id=edge_entity_id,
        entity_type="edge",
        model_name="Edge",
        actor=actor,
        metadata=metadata,
    )


def get_batch(batch_id: str) -> Batch | None:
    """Retrieve a batch by its entity ID.

    Args:
        batch_id: The entity ID of the batch (string UUID).

    Returns:
        The Batch instance, or None if not found.
    """
    from tap_grid.models import Batch

    try:
        return Batch.objects.select_related("entity", "actor").get(entity_id=batch_id)
    except Batch.DoesNotExist:
        return None


def get_batch_events(batch_id: str) -> list[BatchEvent]:
    """Get all events for a batch.

    Args:
        batch_id: The entity ID of the batch (string UUID).

    Returns:
        List of BatchEvent instances, or empty list if batch not found.
    """
    from tap_grid.models import Batch

    try:
        batch = Batch.objects.get(entity_id=batch_id)
        return list(batch.events.all())
    except Batch.DoesNotExist:
        return []


def get_entity_batches(entity_id: uuid.UUID) -> list[Batch]:
    """Get all batches that affected a specific entity.

    Args:
        entity_id: The UUID of the entity.

    Returns:
        List of Batch instances that have events for this entity.
    """
    from tap_grid.models import Batch, BatchEvent

    batch_ids = BatchEvent.objects.filter(entity_id=entity_id).values_list("batch_id", flat=True).distinct()

    return list(Batch.objects.filter(id__in=batch_ids).order_by("-started_at"))


def batch_counts(batch_id: uuid.UUID | str, *, batch: Batch | None = None) -> dict[str, int]:
    """How many nodes/edges a batch added, deleted (tombstoned), and purged.

    The batch that last changed a row is the spine's ``last_changed_batch_id``
    (req-grid-entity-batch-pointers); the node questions go through Gryphon and the
    edge count is a direct ``Edge`` scan. A retirement is a change, so the deletes are
    the nodes the batch retired; purges survive only in the batch's recorded removal
    manifest (hard-deleted rows are gone). These scans are not free — callers
    rendering many batches in a list should prefer ``batch_summary(...,
    with_counts=False)``.
    """
    from collections import Counter

    from tap_grid.gryphon.executor import execute_gryphon_raw
    from tap_grid.models import Batch, Edge

    bid = str(batch_id)

    def _added(*, deleted: bool) -> list[dict[str, Any]]:
        clause = "IS NOT NULL" if deleted else "IS NULL"
        envelope = execute_gryphon_raw(
            f"MATCH (n) WHERE n.last_changed_batch_id = $bid AND n.deleted_at {clause} RETURN n",
            {"bid": bid},
            layer="extended",
        )
        # The batch node isn't "added by" itself.
        return [n for n in (envelope.get("nodes") or []) if n.get("entity_type") != "batch"]

    added = _added(deleted=False)
    tombstoned = _added(deleted=True)

    if batch is None:
        batch = Batch.objects.filter(entity_id=bid).first()
    removals = (getattr(batch, "metadata", None) or {}).get("removals")
    purges = [r for r in (removals or []) if r.get("action") == "purge"]

    return {
        "nodes": len(added),
        "edges": Edge.objects.filter(entity__last_changed_batch_id=bid).count(),
        "deletes": len(tombstoned),
        "purges": len(purges),
        "node_types": len(Counter(n.get("entity_type") for n in added)),
    }


def batch_summary(batch_id: uuid.UUID | str, *, with_counts: bool = True) -> dict[str, Any] | None:
    """Display-oriented summary of one batch — the single source of truth for
    "what is this batch" across panels, inline references, the API, and tooling.

    Returns ``None`` when ``batch_id`` does not resolve to a batch. With
    ``with_counts`` (default), also reports node/edge/delete/purge counts via
    :func:`batch_counts` (extra DB work — pass ``with_counts=False`` for list
    rendering where only the metadata + a link is wanted).
    """
    from tap_grid.models import Batch

    batch = Batch.objects.filter(entity_id=str(batch_id)).select_related("actor").first()
    if batch is None:
        return None

    summary: dict[str, Any] = {
        "entity_id": str(batch.entity_id),
        "name": batch.name or "(unnamed batch)",
        "source": batch.source,
        "status": batch.status,
        "started_at": batch.started_at,
        "closed_at": batch.closed_at,
        "description": batch.description,
        "error_message": batch.error_message,
    }
    if with_counts:
        summary["counts"] = batch_counts(str(batch.entity_id), batch=batch)
    # The run's completeness statement, when it recorded one (req-grid-reconcile-evidence):
    # None means nothing recorded, never "complete".
    from tap_grid.candidates import candidates_of
    from tap_grid.completeness import completeness_of

    summary["completeness"] = completeness_of(batch)
    # The run's candidate record (req-grid-reconcile-candidates), derived from that
    # statement with authority off: None means no derivation was recorded.
    summary["candidates"] = candidates_of(batch)
    # The falsifier verdicts on those candidates (req-grid-reconcile-falsifier), authority off:
    from tap_grid.falsifiers import verdicts_of

    summary["verdicts"] = verdicts_of(batch)
    return summary


def produced_batches_by_producer(
    producer_entity_ids: Iterable[uuid.UUID | str],
) -> dict[str, dict[str, list[str]]]:
    """Bulk PRODUCED_BATCH targets, grouped by producer then disposition.

    One ``Edge`` scan for all producers, so a page listing many runs avoids an
    N+1. Returns ``{producer_id: {"imported": [...], "skipped": [...]}}`` with
    an entry for every requested producer (empty lists when it produced
    nothing). The ``disposition`` edge property (``req-grid-edge-produced-batch``)
    partitions the targets. Order is newest-edge-first (the ``Edge`` model's
    default ordering), so a "most recent batch produced" reader can take ``[0]``.
    """
    from tap_grid.models import Edge

    ids = [str(p) for p in producer_entity_ids]
    grouped: dict[str, dict[str, list[str]]] = {pid: {"imported": [], "skipped": []} for pid in ids}
    if not ids:
        return grouped
    rows = Edge.objects.filter(
        from_entity_id__in=ids,
        edge_type="PRODUCED_BATCH",
    ).values_list("from_entity_id", "to_entity_id", "properties")
    for from_id, to_id, properties in rows:
        disposition = (properties or {}).get("disposition")
        bucket = grouped.get(str(from_id))
        if bucket is not None and disposition in bucket:
            bucket[disposition].append(str(to_id))
    return grouped


def imported_by(batch_entity_id: uuid.UUID | str) -> list[str]:
    """The producers holding a live ``imported`` PRODUCED_BATCH edge to one batch.

    At most one, by ``req-grid-edge-produced-batch-claims-4``: a batch is produced by one job. A
    caller about to record a new ``imported`` claim reads this with the batch's row locked, so the
    check and its write cannot interleave with another job's.
    """
    from tap_grid.models import Edge

    # django-stubs types the live manager as BaseModel's, which has no from_entity_id.
    rows = Edge.objects.filter(  # type: ignore[misc]
        edge_type="PRODUCED_BATCH", to_entity_id=batch_entity_id, properties__disposition="imported"
    ).values_list("from_entity_id", flat=True)
    return [str(producer) for producer in rows]


def produced_batches(producer_entity_id: uuid.UUID | str) -> dict[str, list[str]]:
    """PRODUCED_BATCH targets for one producer, grouped by disposition.

    ``{"imported": [...], "skipped": [...]}`` — the canonical, traversable
    replacement for the embedded ``CollectionJob.grift_batches`` field. A
    producer that produced nothing returns empty lists. Newest-edge-first.
    """
    return produced_batches_by_producer([producer_entity_id])[str(producer_entity_id)]
