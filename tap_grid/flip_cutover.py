"""The FLIP cutover pass: every key existing before the cutover gets the migration owner (req-grid-flip-nested rule 12).

The release that builds per-key ownership for the dimensions map marks every batch that exists
when it is migrated as opened before the cutover (`Batch.opened_before_cutover`). Such a batch's
identity is unknown, so it is proof of nobody's ownership. This pass gives every ownable key whose
entry is missing, or names a batch opened before the cutover or one that no longer exists, an
entry for the FLIP migration owner: every `declared` or `derived` dimension, and every key of a
field tracked per key (rule 13; owner rulings Q362c, Q368, Q373b, Q374).

Boot runs it once, after the migrations and the account setup and before the instance takes writes,
as the FLIP migration owner (owner ruling Q387a, 2026-12-28: a pass, not a migration, because a
core migration cannot run after the plugin migrations whose rows it reads). It opens one cutover
batch, which records that it ran: a later boot finds it and runs nothing. It rewrites `flip_map`
and nothing else, so no typed value, history row or revision changes, and it records a
maintenance event per row it changes, naming each key: that is its report of what it gave away.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django.db import transaction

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


def _cutover_ran() -> bool:
    """True once the pass has run on this grid: its batch exists. Read inside the pass's gate."""
    from tap_grid.models import Batch

    return bool(Batch.all_objects.filter(source=BATCH_SOURCE).exists())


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
    """The batches named that exist and were opened after the cutover: their entries keep their source."""
    from tap_grid.models import Batch

    wanted = {batch_id for batch_id in batch_ids if batch_id}
    if not wanted:
        return set()
    return {
        str(entity_id)
        for entity_id in Batch.all_objects.filter(entity_id__in=wanted, opened_before_cutover=False).values_list(
            "entity_id", flat=True
        )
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


@requires_capability(WRITE_CAPABILITY, operation="flip_cutover")
def run_flip_cutover(*, caller_context: CallerContext | None = None) -> CutoverReport:
    """Give every ownable key existing before the cutover the FLIP migration owner, once per grid.

    Runs as the bound actor, which boot binds to the FLIP migration owner. One transaction: the
    entries, the batch and its events commit together or not at all.

    TAP-IMPLEMENTS: req-grid-flip-nested@2179dd6d6924/3f4fb0b74225 (derivation) — rule 12, "Existing rows":
        the one pass that gives every key existing before the cutover the FLIP migration owner (Q387a).
    """
    from tap_grid.batch import close_batch, create_batch, record_batch_event
    from tap_grid.flip_keys import entry_batch
    from tap_grid.models import BatchEventType

    report = CutoverReport()
    if _cutover_ran():
        return report
    actor = caller_context.user if caller_context is not None else None
    with transaction.atomic():
        batch = create_batch(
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
        report.ran = True
        report.batch_id = str(batch.entity_id)
        owner_entry: Any = (
            {"batch": report.batch_id, "yielded": True} if MIGRATION_ENTRIES_YIELDED else report.batch_id
        )
        for model in _models():
            report.types += 1
            rows = model.all_objects.select_related("entity").order_by("pk").iterator(chunk_size=CHUNK)
            for row in rows:
                report.rows += 1
                maps = _row_entries(model, row)
                if not maps:
                    continue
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
                    continue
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
        close_batch(batch)
    logger.info(
        "[f1c7] flip cutover: %s key(s) on %s row(s) given to the FLIP migration owner in batch %s",
        report.keys,
        report.rows_changed,
        report.batch_id,
    )
    return report
