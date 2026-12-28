"""Per-key FLIP: provenance for each key of a tracked object field (req-grid-flip-nested).

A tracked field's ``flip_map`` entry is an object mapping each key, verbatim, to the batch that set
it (rule 3), never a set of dotted paths: real keys hold dots, colons and slashes. Every edge's
``properties`` is tracked (rule 2); a node model opts a field in by listing it in
``FLIP_PER_KEY_FIELDS`` (rule 1). Depth is one: the field's top-level keys.

This module holds the rules every writer shares, so the service pipeline, the importer and the
readers of ``flip_map`` cannot each decide them differently:

- which fields are tracked (:func:`tracked_fields`);
- what a stored entry says per key, including a field's single entry from before it was tracked
  (:func:`key_entries`, rule 11);
- what a writer's whole view of its own keys leaves standing (:func:`owned_view`, rule 5);
- which keys a write stamps (:func:`stamp_keys`, rules 4 and 9).

Only what plain ``nodes`` and ``edges`` writes use is built here (owner ruling Q355a, 2026-12-28).
The ``updates``, ``remove``, ``yield`` and ``replaces`` clauses arrive with their sections.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterable, Mapping
from typing import Any

#: The class attribute a node model lists its per-key tracked object fields in (rule 1).
PER_KEY_ATTR = "FLIP_PER_KEY_FIELDS"

#: The ``flip_map`` key holding the per-key entries of an entity's ``dimensions`` map (rule 12). It
#: is the system field that holds the map's copy on the typed row, so no service field can collide.
SPINE_DIMENSIONS = "spine_dimensions"

#: Whether a write with no source (``{"kind": "none"}``) stamps the keys it sets. Such a writer is
#: never the same source as anything, itself included (``req-grift-yield`` rule 1), so a key it
#: stamps could not be cleared by its own next write. Whether it stamps them, or leaves them unowned
#: so any next writer's view may remove them, is open with the owner (Q362, 2026-12-28); this one
#: switch decides it everywhere.
SOURCELESS_WRITER_STAMPS = True


class TrackedFieldDeclarationError(Exception):
    """A model's ``FLIP_PER_KEY_FIELDS`` names something that cannot be tracked per key."""


def tracked_fields(model_cls: type) -> frozenset[str]:
    """The object fields of ``model_cls`` tracked per key.

    An edge's ``properties`` always is (rule 2). A node model lists its own (rule 1); a name that is
    not a JSON field of the model is refused, never ignored.
    """
    from tap_grid.models import Edge

    if isinstance(model_cls, type) and issubclass(model_cls, Edge):
        return frozenset({"properties"})
    declared = getattr(model_cls, PER_KEY_ATTR, ())
    if not declared:
        return frozenset()
    if isinstance(declared, str) or not isinstance(declared, Iterable):
        raise TrackedFieldDeclarationError(
            f"{model_cls.__name__}.{PER_KEY_ATTR} must list field names, got {declared!r} (req-grid-flip-nested rule 1)"
        )
    from django.db import models as django_models

    out = set()
    for name in declared:
        try:
            field = model_cls._meta.get_field(name)
        except Exception as error:  # noqa: BLE001 - FieldDoesNotExist and friends
            raise TrackedFieldDeclarationError(
                f"{model_cls.__name__}.{PER_KEY_ATTR} names {name!r}, which is not a field of the model "
                "(req-grid-flip-nested rule 1)"
            ) from error
        if not isinstance(field, django_models.JSONField):
            raise TrackedFieldDeclarationError(
                f"{model_cls.__name__}.{PER_KEY_ATTR} names {name!r}, which is not a JSON object field "
                "(req-grid-flip-nested rule 1)"
            )
        out.add(name)
    return frozenset(out)


def entry_batch(entry: Any) -> str | None:
    """The batch an entry names: a plain id, or the ``batch`` of a yielded entry (rule 10)."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, Mapping):
        batch = entry.get("batch")
        return batch if isinstance(batch, str) else None
    return None


def key_entries(flip_map: Mapping[str, Any] | None, field: str, value: Any) -> dict[str, Any]:
    """The per-key entries of a tracked field as stored, keyed by the field's keys.

    A tracked field's entry is an object of per-key entries (rule 3). A field written before it
    was tracked holds one batch id; that id is the entry of every key the stored value holds
    (rule 11), so the first write after tracking starts from what the row already says.
    """
    raw = (flip_map or {}).get(field)
    # A tracked field's entry is always the per-key object, whatever its keys are called: a key
    # named "batch" is a key, and a whole-field yielded entry is never written for a tracked field.
    if isinstance(raw, Mapping):
        return dict(raw)
    if raw is None or not isinstance(value, Mapping):
        return {}
    return dict.fromkeys(value, raw)


def flat_entries(flip_map: Mapping[str, Any] | None) -> list[tuple[str, str | None, str | None, bool]]:
    """Every entry of a ``flip_map`` as ``(field, key, batch id, yielded)``, sorted for display.

    A whole-field entry has no key. A field tracked per key gives one row per key (rule 3), and its
    keys are kept verbatim. For readers that list provenance rather than write it.
    """
    rows: list[tuple[str, str | None, str | None, bool]] = []
    for field_name, raw in (flip_map or {}).items():
        if isinstance(raw, Mapping) and not is_whole_entry(raw):
            for key, entry in raw.items():
                rows.append((field_name, str(key), entry_batch(entry), _yielded(entry)))
        else:
            rows.append((field_name, None, entry_batch(raw), _yielded(raw)))
    return sorted(rows, key=lambda row: (row[0], row[1] or ""))


def is_whole_entry(raw: Any) -> bool:
    """True for one entry (a batch id, or a yielded entry), False for a tracked field's per-key object.

    The two are told apart without the model: a yielded entry is exactly ``{"batch": <id>,
    "yielded": true}`` (rule 10), and a per-key entry is never the bare value ``true``, so a
    per-key object is never one, even when the field has keys called ``batch`` and ``yielded``.
    """
    if not isinstance(raw, Mapping):
        return True
    return set(raw) == {"batch", "yielded"} and raw.get("yielded") is True and isinstance(raw.get("batch"), str)


def _yielded(entry: Any) -> bool:
    return isinstance(entry, Mapping) and entry.get("yielded") is True


# --- Sources ----------------------------------------------------------------------------------

#: The write identities read for the batch now writing, keyed by batch id. Held for one active batch
#: at a time and dropped when another batch writes, so it is bounded by the batches one batch's
#: entries name. A batch's identity is recorded when it opens and never changes, so a held value is
#: never stale.
_IDENTITIES: contextvars.ContextVar[tuple[str | None, dict[str, Any]]] = contextvars.ContextVar(
    "tap_grid_flip_key_identities", default=(None, {})
)


def identities(batch_ids: Iterable[str], *, writing_batch: str | None) -> dict[str, Any]:
    """The recorded write identity of each batch named, read in one query for those not yet held."""
    from tap_grid.models import Batch

    held_for, held = _IDENTITIES.get()
    if held_for != writing_batch:
        held = {}
        _IDENTITIES.set((writing_batch, held))
    wanted = {batch_id for batch_id in batch_ids if batch_id and batch_id not in held}
    if wanted:
        # A FLIP entry is the batch's entity id, the id every batch pointer names.
        for entity_id, identity in Batch.objects.filter(entity_id__in=wanted).values_list(
            "entity_id", "write_identity"
        ):
            held[str(entity_id)] = identity
        for missing in wanted - set(held):
            held[missing] = None
    return held


def writer_owns(entry: Any, writer: Any, known: Mapping[str, Any]) -> bool:
    """True when an entry was written by the writer's source."""
    from tap_grid.write_identity import same_source

    batch = entry_batch(entry)
    return batch is not None and same_source(known.get(batch), writer)


def writer_stamps(writer: Any) -> bool:
    """Whether a write by this identity stamps the keys it sets (see :data:`SOURCELESS_WRITER_STAMPS`)."""
    from tap_grid.write_identity import NONE

    if isinstance(writer, Mapping) and writer.get("kind") == NONE:
        return SOURCELESS_WRITER_STAMPS
    return True


# --- Writing ----------------------------------------------------------------------------------


def owned_view(
    stored: Mapping[str, Any] | None,
    sent: Mapping[str, Any],
    entries: Mapping[str, Any],
    *,
    writer: Any,
    writing_batch: str | None,
) -> dict[str, Any]:
    """The value a writer's whole view of its own keys leaves (rule 5, ``nodes`` and ``edges``).

    The keys sent are set. A stored key the writer left out is removed when its entry is the
    writer's source or it has none, and stays when another source set it.
    """
    out = dict(sent)
    absent = [key for key in (stored or {}) if key not in sent]
    if not absent:
        return out
    known = identities(
        (entry_batch(entries[key]) for key in absent if key in entries and entry_batch(entries[key])),
        writing_batch=writing_batch,
    )
    for key in absent:
        entry = entries.get(key)
        if entry is None or writer_owns(entry, writer, known):
            continue
        out[key] = stored[key]  # type: ignore[index]
    # Keep the stored order for keys that stayed, then the writer's keys, so the value reads stably.
    ordered = {key: out[key] for key in (stored or {}) if key in out}
    ordered.update((key, value) for key, value in out.items() if key not in ordered)
    return ordered


def stamp_keys(
    entries: Mapping[str, Any],
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    batch_id: str,
    *,
    stamp: bool = True,
) -> dict[str, Any]:
    """The per-key entries after a write: rule 4 per key, and rule 9 for removed keys.

    A key whose value changed, or that has no entry, is stamped with ``batch_id``; an unchanged
    key keeps its entry; a key no longer in the value loses its entry. With ``stamp`` false (a
    source-less writer, while :data:`SOURCELESS_WRITER_STAMPS` is off) nothing is stamped and a
    changed key is left with no entry.
    """
    from tap_grid.write_classification import values_equal

    before = before or {}
    out: dict[str, Any] = {}
    for key, value in (after or {}).items():
        unchanged = key in before and values_equal(before[key], value)
        if unchanged and key in entries:
            out[key] = entries[key]
        elif stamp:
            out[key] = batch_id
    return out


# --- The dimensions map (rule 12) -------------------------------------------------------------


def ownable_dimensions(dims: Mapping[str, Any] | None) -> dict[str, Any]:
    """The keys of a stored dimensions map a writer can own: ``declared`` and ``derived`` ones.

    A ``src: default`` key is the type's and is re-merged under every write; a grid-derived key
    (``tap.time``) is the grid's and kept current by it. Neither ever gets an entry (rule 12).
    """
    from tap_grid.dimension_map import SRC_DECLARED, SRC_DERIVED, grid_derived_ids

    skip = grid_derived_ids()
    return {
        key: entry
        for key, entry in (dims or {}).items()
        if key not in skip and isinstance(entry, Mapping) and entry.get("src") in (SRC_DECLARED, SRC_DERIVED)
    }


def stamp_dimension_entries(
    instance: Any, before: Mapping[str, Any] | None, after: Mapping[str, Any] | None, batch_id: str | None
) -> bool:
    """Stamp the typed row's ``flip_map["spine_dimensions"]`` for a write that carries a dimensions map.

    Called only where the write carries one: a create, and a replace whose envelope names the map.
    A key whose entry changed, or that has no entry, is stamped; an unchanged key keeps its owner;
    a key no longer stored loses its entry. Returns whether ``flip_map`` changed.
    """
    if not batch_id or getattr(type(instance), "INTERNAL_ONLY", False):
        return False
    flip_map = instance.flip_map if isinstance(instance.flip_map, dict) else {}
    entries = key_entries(flip_map, SPINE_DIMENSIONS, None)
    writer = identities([batch_id], writing_batch=batch_id).get(batch_id)
    stamped = stamp_keys(
        entries, ownable_dimensions(before), ownable_dimensions(after), batch_id, stamp=writer_stamps(writer)
    )
    if stamped == entries and (bool(stamped) == (SPINE_DIMENSIONS in flip_map)):
        return False
    if stamped:
        flip_map[SPINE_DIMENSIONS] = stamped
    else:
        flip_map.pop(SPINE_DIMENSIONS, None)
    instance.flip_map = flip_map
    return True


def kept_dimensions(
    settled: Mapping[str, Any], persisted: Mapping[str, Any] | None, *, entity_type: str, entity_id: Any
) -> dict[str, Any]:
    """A replace's settled map with the keys another source owns put back (rule 12, ``nodes``).

    ``settled`` is what the envelope, the type's defaults and the grid's derived keys give. A stored
    key the envelope left out is removed when its entry is the writer's source or it has none, and
    stays when another source set it. The entries are read from the typed row only when such a key
    exists, so a replace that keeps every key costs no extra read.
    """
    candidates = {key: entry for key, entry in ownable_dimensions(persisted).items() if key not in settled}
    if not candidates:
        return dict(settled)
    from tap_grid.caller_context import get_caller_context
    from tap_grid.registry import get_model_class

    try:
        model = get_model_class(entity_type)
    except KeyError:
        return dict(settled)
    flip_map = model.all_objects.filter(entity_id=entity_id).values_list("flip_map", flat=True).first()
    entries = key_entries(flip_map, SPINE_DIMENSIONS, None)
    ctx = get_caller_context()
    batch_id = ctx.batch_id if ctx else None
    writer = identities([batch_id], writing_batch=batch_id).get(batch_id) if batch_id else None
    known = identities(
        (entry_batch(entries[key]) for key in candidates if key in entries and entry_batch(entries[key])),
        writing_batch=batch_id,
    )
    out = dict(settled)
    for key, entry in candidates.items():
        owned = entries.get(key)
        if owned is None or writer_owns(owned, writer, known):
            continue
        out[key] = dict(entry)
    return out


def unasserted_dimensions(flip_map: Mapping[str, Any] | None, carried: Mapping[str, Any] | None) -> frozenset[str]:
    """The ownable keys a writer carries that have no entry yet: carrying one asserts it first (rule 12)."""
    entries = key_entries(flip_map, SPINE_DIMENSIONS, None)
    return frozenset(key for key in ownable_dimensions(carried) if key not in entries)


def unasserted_keys(entries: Mapping[str, Any], value: Any) -> frozenset[str]:
    """The keys of a tracked field's value with no entry: a write carrying them asserts them first."""
    if not isinstance(value, Mapping):
        return frozenset()
    return frozenset(key for key in value if key not in entries)
