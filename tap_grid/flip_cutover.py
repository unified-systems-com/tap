"""The FLIP cutover pass: every key existing before the cutover gets the migration owner (req-grid-flip-nested rule 12).

The release that builds per-key ownership for the dimensions map marks every batch that exists
when it is migrated as opened before the cutover (`Batch.opened_before_cutover`). Such a batch's
identity is unknown, so it is proof of nobody's ownership. This pass gives every ownable key whose
entry is missing, or names a batch opened before the cutover or one that no longer exists, an
entry for the FLIP migration owner: every `declared` or `derived` dimension, and every key of a
field tracked per key (rule 13; owner rulings Q362c, Q368, Q373b, Q374).

Boot runs it once, after the migrations and the account setup, as the FLIP migration owner (owner
ruling Q387a, 2026-12-28: a pass, not a migration, because a core migration cannot run after the
plugin migrations whose rows it reads), and it runs as nobody else: another actor is refused with
`flip_cutover_actor_refused`. It opens one cutover batch, which records that it ran: a later boot
finds that batch, closed and recorded under the migration owner's identity, and runs nothing. A batch
that merely carries the same `source` label, which a GRIFT document can set, proves nothing.

The instance may already be taking writes while boot runs, so the pass is single-flight and
row-locked. One boot at a time holds a session lock on the pass, and the ran-check is made under it,
so a second boot waits and then finds the pass done. Each row is re-read under the same entity row
lock every writer takes before it reads (`select_for_update(no_key=True)`), and the pass is one
transaction, so no entry a concurrent writer commits is lost. Writers to the rows it touches wait
until the pass commits (owner call, tap#1173 step 2 review round 2: correctness over short locks for
a once-per-grid pass).

It rewrites `flip_map` and nothing else, so no typed value, history row or revision changes, and it
records a maintenance event per row it changes, naming each key: that is its report of what it gave
away.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django.db import connection, transaction

from tap_auth.capabilities import WRITE_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_grid.write_guard import below_pipeline_write

if TYPE_CHECKING:
    from tap_grid.caller_context import CallerContext

logger = logging.getLogger(__name__)

BATCH_SOURCE = "grid:flip_cutover"
REASON = "flip_cutover"
WRITER = "flip_cutover"
CHUNK = 2_000

#: The refusal of a pass run by any actor but the FLIP migration owner (owner call, tap#1173 step 2).
FLIP_CUTOVER_ACTOR_REFUSED = "flip_cutover_actor_refused"

#: The session lock one boot holds while it runs the pass. Session-scoped on purpose: no runtime code
#: takes a transaction-scoped advisory lock (req-grid-entity-identity-lock-1), and
#: `tap/initialize.py`'s installation lock is held the same way.
LOCK_KEY = "tap-grid:flip-cutover"

# The migration owner's entries are written yielded (rule 10), so a different source that sends the
# same value takes the key back (`req-grift-yield` rules 7 and 8): a run that reloads its data
# re-owns it (owner ruling Q383a, 2026-12-28). False writes plain entries, which only an operator or
# a full replace can clear: the alternative the owner did not choose, kept as the one switch.
MIGRATION_ENTRIES_YIELDED = True


@dataclass
class CutoverReport:
    """What one pass read and gave the migration owner."""

    ran: bool = False
    batch_id: str | None = None
    types: int = 0
    rows: int = 0
    rows_changed: int = 0
    keys: int = 0
    by_type: dict[str, int] = field(default_factory=dict)


def _owner_identity() -> dict[str, str | None]:
    """The write identity of the FLIP migration owner, the only actor the pass runs as."""
    from tap_auth.actors import FLIP_MIGRATION, get_builtin_actor
    from tap_grid.write_identity import USER

    return {"kind": USER, "user": str(get_builtin_actor(FLIP_MIGRATION).pk)}


def _cutover_ran(owner: Mapping[str, Any]) -> bool:
    """True once the pass has run on this grid: its batch exists, closed, under the owner's identity.

    Read inside the pass's gate and under its lock. The batch's `source` label alone proves nothing,
    because a GRIFT document sets its own batch's source; its write identity is set by core alone.
    """
    from tap_grid.models import Batch, BatchStatus

    return bool(
        Batch.all_objects.filter(source=BATCH_SOURCE, status=BatchStatus.CLOSED, write_identity=dict(owner)).exists()
    )


def _refuse_another_actor(actor: Any, owner: Mapping[str, Any]) -> None:
    """Refuse the pass unless it would run, and record its batch, as the FLIP migration owner."""
    from tap_grid.exceptions import CodedServiceValidationError
    from tap_grid.write_identity import resolve_write_identity

    writer = resolve_write_identity(actor)
    if writer != dict(owner):
        raise CodedServiceValidationError(
            FLIP_CUTOVER_ACTOR_REFUSED,
            f"the FLIP cutover runs only as the FLIP migration owner, and this call would run as {writer} "
            "(req-grid-flip-nested rule 12)",
        )


@contextmanager
def _single_flight() -> Iterator[None]:
    """Hold the pass's session lock until the block exits: one boot runs the pass at a time."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [LOCK_KEY])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [LOCK_KEY])


def _models() -> list[Any]:
    """Every registered typed row that carries FLIP entries: node types and edges, not batches."""
    from tap_grid.models import BaseModel
    from tap_grid.registry import get_model_class, list_entity_types

    found = []
    for entity_type in sorted(list_entity_types()):
        model = get_model_class(entity_type)
        if (
            isinstance(model, type)
            and issubclass(model, BaseModel)
            and entity_type != "batch"
            and not getattr(model, "INTERNAL_ONLY", False)
        ):
            found.append(model)
    return found


def _unowned_defaults(model: Any, field_name: str) -> Mapping[str, Any]:
    """The keys of a tracked field's model default: no writer set them, so they get no entry (rule 13)."""
    default = model._meta.get_field(field_name).default
    value = default() if callable(default) else default
    return value if isinstance(value, Mapping) else {}


def _trusted(batch_ids: Iterable[str]) -> set[str]:
    """The batches named whose entries keep their source: they exist, were opened after the cutover,
    and recorded a source. A batch with no recorded identity, or ``{"kind": "none"}``, is proof of
    nobody's ownership, so its keys go to the migration owner like a pre-cutover batch's (rule 12).
    """
    from tap_grid.flip_keys import is_sourceless
    from tap_grid.models import Batch

    wanted = {batch_id for batch_id in batch_ids if batch_id}
    if not wanted:
        return set()
    live = Batch.all_objects.filter(entity_id__in=wanted, opened_before_cutover=False)
    rows = live.values_list("entity_id", "write_identity")  # type: ignore[misc]  # django-stubs reads Batch's manager as BaseModel's
    return {
        str(entity_id)
        for entity_id, identity in rows
        if isinstance(identity, Mapping) and identity.get("kind") and not is_sourceless(identity)
    }


def _row_entries(model: Any, row: Any) -> dict[str, tuple[Mapping[str, Any], dict[str, Any]]]:
    """For each per-key map on the row (tracked fields and the dimensions map): its keys and entries."""
    from tap_grid.flip_keys import SPINE_DIMENSIONS, key_entries, ownable_dimensions, tracked_fields

    flip_map = row.flip_map if isinstance(row.flip_map, dict) else {}
    maps: dict[str, tuple[Mapping[str, Any], dict[str, Any]]] = {}
    for name in sorted(tracked_fields(model)):
        value = getattr(row, name, None)
        if isinstance(value, Mapping) and value:
            defaults = _unowned_defaults(model, name)
            entries = key_entries(flip_map, name, value)
            ownable = {
                key: item
                for key, item in value.items()
                if key in entries or key not in defaults or defaults[key] != item
            }
            maps[name] = (ownable, entries)
    dims = ownable_dimensions(row.entity.dimensions)
    if dims:
        maps[SPINE_DIMENSIONS] = (dims, key_entries(flip_map, SPINE_DIMENSIONS, dims))
    return maps


def _open_cutover_batch(actor: Any) -> Any:
    """Open the one cutover batch, under the migration owner's identity."""
    from tap_grid.batch import create_batch

    return create_batch(
        source=BATCH_SOURCE,
        actor=actor,
        name="FLIP cutover",
        description=(
            "Grid maintenance, once per grid: every key that existed before per-key ownership of the "
            "dimensions map was built, and had no trustworthy owner, given to the FLIP migration owner. "
            "No typed value changed, so no history and no revision were written; this batch observed "
            "nothing. Each row it changed has a maintenance event naming the keys."
        ),
        metadata={"reason": REASON},
    )


def _close_cutover_batch(batch: Any) -> None:
    """Close the cutover batch: closed, it is the record that the pass ran."""
    from tap_grid.batch import close_batch

    close_batch(batch)


def _give_row(model: Any, row: Any, owner_entry: Any, actor: Any, report: CutoverReport) -> None:
    """Give one row's untrusted keys the migration owner's entry, and record the keys given."""
    from tap_grid.batch import record_batch_event
    from tap_grid.flip_keys import entry_batch
    from tap_grid.models import BatchEventType

    maps = _row_entries(model, row)
    if not maps:
        return
    named = [entry_batch(entry) for _, entries in maps.values() for entry in entries.values()]
    trusted = _trusted(batch_id for batch_id in named if batch_id)
    flip_map = dict(row.flip_map) if isinstance(row.flip_map, dict) else {}
    given: dict[str, list[str]] = {}
    for name, (values, entries) in maps.items():
        out = dict(entries)
        for key in values:
            entry = entries.get(key)
            if entry is not None and entry_batch(entry) in trusted:
                continue
            out[key] = owner_entry
            given.setdefault(name, []).append(str(key))
        if name in given:
            flip_map[name] = out
    if not given:
        return
    with below_pipeline_write(WRITER):
        # The named writer may write `flip_map` on a typed row and nothing else.
        model._base_manager.filter(pk=row.pk).update(flip_map=flip_map)
    record_batch_event(
        row.entity,
        BatchEventType.MAINTENANCE,
        model_name=model.__name__,
        actor=actor,
        metadata={"reason": REASON, "keys": given},
        batch_id=report.batch_id,
    )
    report.rows_changed += 1
    report.keys += sum(len(keys) for keys in given.values())
    report.by_type[model.ENTITY_TYPE] = report.by_type.get(model.ENTITY_TYPE, 0) + 1


@requires_capability(WRITE_CAPABILITY, operation="flip_cutover")
def run_flip_cutover(*, caller_context: CallerContext | None = None) -> CutoverReport:
    """Give every ownable key existing before the cutover the FLIP migration owner, once per grid.

    Runs as the bound actor, which boot binds to the FLIP migration owner; any other actor is refused
    with ``flip_cutover_actor_refused``. Single-flight under a session lock, with the ran-check made
    under it, and one transaction: the entries, the batch and its events commit together or not at
    all. Each row is re-read under its entity's row lock, the lock every writer takes before reading.

    TAP-IMPLEMENTS: req-grid-flip-nested@94103a31d208/3688175d7a40 (derivation) — rule 12, "Existing rows":
        the one pass that gives every key existing before the cutover the FLIP migration owner (Q387a).
    """
    from tap_grid.models import Entity

    actor = caller_context.user if caller_context is not None else None
    owner = _owner_identity()
    _refuse_another_actor(actor, owner)
    report = CutoverReport()
    with _single_flight(), transaction.atomic():
        if _cutover_ran(owner):
            return report
        batch = _open_cutover_batch(actor)
        report.ran = True
        report.batch_id = str(batch.entity_id)
        owner_entry: Any = {"batch": report.batch_id, "yielded": True} if MIGRATION_ENTRIES_YIELDED else report.batch_id
        for model in _models():
            report.types += 1
            # In entity order, the order writers lock entities in, to keep lock waits short of a cycle.
            pairs = (
                model.all_objects.order_by("entity_id", "pk").values_list("pk", "entity_id").iterator(chunk_size=CHUNK)
            )
            for pk, entity_id in pairs:
                report.rows += 1
                # The entity row lock every writer takes before it reads the row, then the row afresh.
                Entity.objects.select_for_update(no_key=True).filter(pk=entity_id).values_list("pk").first()
                row = model.all_objects.select_related("entity").filter(pk=pk).first()
                if row is not None:
                    _give_row(model, row, owner_entry, actor, report)
        _close_cutover_batch(batch)
    logger.info(
        "[f1c7] flip cutover: %s key(s) on %s row(s) given to the FLIP migration owner in batch %s",
        report.keys,
        report.rows_changed,
        report.batch_id,
    )
    return report
