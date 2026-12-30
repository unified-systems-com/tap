"""Changed, or re-observed unchanged: the one comparison an update-shaped write is classified by.

The write pipeline takes an object's stored values before it applies a payload and compares them,
field by field, with the values after it. FLIP, the history decision, the version counter and the
batch's record of the operation all read that one result; none re-derives it
(req-grid-flip-change rule 1, req-grid-history-reobservation rule 5).
"""

import copy
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from tap_grid.flip import _get_service_writeable_fields, is_flip_enabled

#: The fields the grid manages on every typed row. They are outside FLIP (req-grid-flip-default-3)
#: and outside the comparison (req-grid-flip-change rule 7). This is the one place the list is
#: kept; a test fails when a field is added to ``BaseModel`` without being listed here.
#: The spine copies are here (req-grid-entity-spine-copies rule 14): the database writes them, so a
#: write whose only effect on a row is a changed copy is not a change to that row.
SYSTEM_MANAGED_FIELDS: frozenset[str] = frozenset({"entity", "flip_map", "spine_deleted_at", "spine_dimensions"})


@dataclass(frozen=True)
class WriteClassification:
    """What one update-shaped operation did to the object it named.

    Attributes:
        changed_fields: Fields whose stored value differs after the write. Every stored field of the
            row is compared, so a value the model's write hook set counts, though only the
            service-writeable ones earn a FLIP entry.
        flip_fields: The fields FLIP tracks for this write: the service-writeable surface and
            whatever the payload named.
        first_asserted: Fields the payload named that had no FLIP entry and whose value did not move.
        spine_changed: A spine value differs: the derived name or natural key, or a value the caller
            writes itself in this batch (the GRIFT envelope's name and dimensions).
    """

    changed_fields: frozenset[str]
    first_asserted: frozenset[str]
    spine_changed: bool
    flip_fields: frozenset[str] = frozenset()

    @property
    def changed(self) -> bool:
        """True when the operation is a change; False when it re-observed the object unchanged."""
        return bool(self.changed_fields or self.first_asserted or self.spine_changed)

    @property
    def stamped(self) -> list[str]:
        """The fields whose FLIP entry moves to the writing batch."""
        return sorted((self.changed_fields & self.flip_fields) | self.first_asserted)


def compared_fields(model_cls: type) -> frozenset[str]:
    """The fields a write is compared over: the service-writeable surface, system-managed fields excluded."""
    return frozenset(_get_service_writeable_fields(model_cls)) - SYSTEM_MANAGED_FIELDS


def stored_fields(model_cls: type) -> frozenset[str]:
    """Every column the typed row stores, system-managed fields excluded.

    A write is unchanged only when none of these moved, so a value a model's write hook derives
    (``BaseModel.prepare_for_write``) is never lost to a skipped save, whether or not it is on
    the service-writeable surface.
    """
    meta = getattr(model_cls, "_meta", None)
    names = {field.name for field in meta.concrete_fields} if meta is not None else set()
    return frozenset(names) - SYSTEM_MANAGED_FIELDS


def _stored(instance: Any, field_name: str) -> Any:
    """A field's value as it is compared: a relation by id, anything else by value."""
    try:
        model_field = instance._meta.get_field(field_name)
    except Exception:  # noqa: BLE001 — a schema property with no model field compares by attribute
        return getattr(instance, field_name, None)
    if getattr(model_field, "is_relation", False) and hasattr(model_field, "attname"):
        return getattr(instance, model_field.attname)
    return getattr(instance, field_name)


@dataclass(frozen=True)
class Snapshot:
    """An object's compared values, its derived spine values and its FLIP keys, taken before a payload is applied."""

    values: dict[str, Any]
    name: str
    derived_key: Any
    flip_keys: frozenset[str]
    #: The per-key entries of each tracked field as stored (req-grid-flip-nested rule 3).
    key_entries: dict[str, dict[str, Any]] = dataclass_field(default_factory=dict)


def snapshot(instance: Any, named: frozenset[str] = frozenset()) -> Snapshot:
    """Take the stored state an update-shaped write will be compared against.

    ``named`` is what the payload names. A type that publishes no schema for the verb accepts
    fields outside ``compared_fields``; they are compared too, so a write is never dropped as
    unchanged because the field it moved was not on the published surface.
    """
    from tap_grid.flip_keys import key_entries, tracked_fields

    values = {
        name: copy.deepcopy(_stored(instance, name))
        for name in compared_fields(type(instance)) | stored_fields(type(instance)) | named
    }
    return Snapshot(
        values=values,
        name=instance.get_name(),
        derived_key=instance.derive_natural_key(),
        flip_keys=frozenset(instance.flip_map or {}),
        key_entries={
            field: key_entries(instance.flip_map, field, values.get(field))
            for field in tracked_fields(type(instance))
            if field in values
        },
    )


def values_equal(left: Any, right: Any) -> bool:
    """Equality by JSON value, type-sensitive (req-grid-flip-change rule 6).

    ``True`` and ``1`` differ, so ``[False]`` and ``[0]`` do; ``{}`` and ``{"k": None}`` differ; the
    order of an object's keys does not matter and the order of a list does. An integer and a float
    are one JSON number, so ``1`` equals ``1.0``.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(values_equal(value, right[key]) for key, value in left.items())
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(values_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, (dict, list, tuple)) or isinstance(right, (dict, list, tuple)):
        return False
    return bool(left == right)


def classify(
    instance: Any,
    before: Snapshot,
    named: frozenset[str],
    *,
    caller_spine_change: bool = False,
    sent_keys: Mapping[str, Iterable[str]] | None = None,
) -> WriteClassification:
    """Compare an instance, after its payload was applied and validated, with its snapshot.

    Args:
        instance: The object with the payload applied and its values cleaned to their stored types.
        before: The snapshot taken before the payload was applied.
        named: The fields the payload named, including a field reset from an explicit null.
        caller_spine_change: The caller writes a spine value itself in this batch and it differs.
        sent_keys: For a keep-absent replace, the keys it sent for each field tracked per key. The
            applied value also holds stored keys the writer left out, and a key it did not send is
            never asserted by it, so only these are judged for a first assertion. ``None``: the
            applied value is what the writer sent.

    Returns:
        The classification every later step of the operation reads.

    TAP-IMPLEMENTS: req-grid-flip-change@e20cc3805533/36838f8b5892 (derivation) — the one
        stored-versus-written comparison, and the stamped set it yields: changed fields, plus
        named fields asserted for the first time.
    TAP-IMPLEMENTS: req-grid-history-reobservation@c613b5f23bfe/36838f8b5892 (derivation) — the one
        place an update-shaped operation is ruled changed or re-observed unchanged; the save, the
        version, FLIP and the batch's record all read this result.
    """
    fields = frozenset(before.values)
    changed = frozenset(name for name in fields if not values_equal(before.values[name], _stored(instance, name)))
    flip_fields = (compared_fields(type(instance)) | named) & fields
    first_asserted: frozenset[str] = frozenset()
    if is_flip_enabled(type(instance)):
        # A named field with no entry yet is asserted for the first time, although its value did
        # not move: a null nobody had looked at becomes a null a source asserted (rule 4).
        # A field tracked per key is judged per key only (below): it has no entry as a whole, so the
        # whole-field check would read an empty object as asserted on every write (Issue# 2183 - tap).
        first_asserted = frozenset(
            name for name in (named & fields) - changed - before.key_entries.keys() if name not in before.flip_keys
        )
        # A field tracked per key is asserted for the first time where a key it carries has no
        # entry, although the field has entries for others (req-grid-flip-nested rule 4, per key).
        from tap_grid.flip_keys import unasserted_keys

        first_asserted |= frozenset(
            name
            for name in (named & fields) - changed
            if name in before.key_entries
            and unasserted_keys(before.key_entries[name], _sent_part(_stored(instance, name), name, sent_keys))
        )
    spine_changed = (
        caller_spine_change or instance.get_name() != before.name or instance.derive_natural_key() != before.derived_key
    )
    return WriteClassification(
        changed_fields=changed, first_asserted=first_asserted, spine_changed=spine_changed, flip_fields=flip_fields
    )


def _refuse_keyed_dimension_change(entity_type: str, persisted: dict[str, Any], expected: dict[str, Any]) -> None:
    """A replace never re-keys a row: a keyed dimension's stored value stays (``req-grid-entity-natural-key-31``,
    unified-systems-com/tap#1186). Changing it, removing it, or adding it to a row stored without one raises
    ``ServiceConstraintError``."""
    from tap_grid.natural_key import constituting_properties, keyed_dimension_entries
    from tap_grid.registry import get_model_class

    try:
        model = get_model_class(entity_type)
    except KeyError:
        return
    entries = keyed_dimension_entries(model)
    if not entries:
        return
    before = constituting_properties(entries, {}, persisted)
    after = constituting_properties(entries, {}, expected)
    # Any difference, including a value arriving on a row stored without one: a keyed row acquires its
    # identity at create, never later (PR# 1356 - tap review, round 2).
    moved = [entry for entry in entries if before[entry] != after[entry]]
    if moved:
        from tap_grid.exceptions import ServiceConstraintError

        detail = ", ".join(f"{entry}: {before[entry]!r} -> {after[entry]!r}" for entry in moved)
        raise ServiceConstraintError(
            f"{entity_type}: a keyed dimension is fixed once written and a replace cannot change it ({detail}); "
            "a different value is a different row (req-grid-entity-natural-key-31)."
        )


def spine_delta(intent: dict[str, Any] | None) -> dict[str, Any]:
    """The spine values a caller's intent would change on the stored row: ``name``, ``dimensions``, or neither.

    The intent is the GRIFT envelope of a node the import replaces. It is read from one definition
    in two places: by the write pipeline, under the target's row lock, to classify the operation
    (req-grid-history-reobservation rule 2), and by the importer's post-pass that writes the
    values, in the same transaction and so under the same lock.
    """
    if not intent:
        return {}
    envelope_name = intent.get("envelope_name")
    # The envelope is authoritative for the caller's values on a replace, an empty one included:
    # {} clears them (Issue# 608 - tap; aws-build Q46b). The type's defaults are re-merged under
    # it, src default, as a create builds them, so a collector's run never wipes them (aws-build
    # Q59 D6; req-grid-dimension-reference-7).
    from tap_grid.models import Entity

    # Read the persisted spine values to decide whether anything needs to
    # change. A no-op update should not bump updated_at.
    try:
        persisted = Entity.objects.values("name", "dimensions").get(pk=uuid.UUID(str(intent["entity_id"])))
    except Entity.DoesNotExist:
        return {}
    stored_dims = intent_dimensions(intent, persisted["dimensions"] or {})

    _refuse_keyed_dimension_change(intent.get("entity_type") or "", persisted["dimensions"] or {}, stored_dims)

    delta: dict[str, Any] = {}
    if envelope_name is not None and envelope_name != persisted["name"]:
        delta["name"] = envelope_name
    if stored_dims != (persisted["dimensions"] or {}):
        delta["dimensions"] = dict(stored_dims)
    return delta


def intent_dimensions(intent: dict[str, Any], persisted: dict[str, Any]) -> dict[str, Any]:
    """The dimension map a replaced node's GRIFT envelope leaves on its spine row, given the stored map.

    The one place the importer's expected map is built, read by :func:`spine_delta` to classify the
    write and decide the post-pass, and by ``BaseModel.save`` for the history row the replace writes
    (req-grid-entity-spine-copies rule 12). Built where every stored map is
    (``dimension_map.settle``): the type's defaults, the envelope over them, and the grid's own
    derived entries (the ``tap.time`` dimension) carried from the stored map. An envelope never
    carries those, so leaving them out would make every re-import of a row that has one differ from
    the spine, be classified changed, and have the post-pass strip the entry it just compared against.
    """
    from tap_grid.dimension_map import settle
    from tap_grid.registry import get_model_class

    try:
        type_defaults = dict(getattr(get_model_class(intent.get("entity_type") or ""), "DEFAULT_DIMENSIONS", {}) or {})
    except KeyError:
        type_defaults = {}
    if intent.get("edge_type"):
        # An edge's defaults are its edge type's, as Edge.save applies them on create
        # (req-grid-dimension-dc-4); without them every re-import of such an edge reads as a change.
        from tap_grid.constraints import get_edge_default_dimensions

        type_defaults.update(get_edge_default_dimensions(str(intent["edge_type"])))
    settled = dict(settle(type_defaults, intent.get("envelope_dims") or {}, persisted=persisted))
    if intent.get("partial"):
        return _partial_dimensions(settled, persisted, intent)
    # The envelope is the writer's whole view of its own keys, not of the map: a key another source
    # set stays (req-grid-flip-nested rule 12, `nodes` of a format "1" document).
    from tap_grid.flip_keys import kept_dimensions

    return kept_dimensions(
        settled,
        persisted,
        supplied=(intent.get("envelope_dims") or {}).keys(),
        entity_type=intent.get("entity_type") or "",
        entity_id=intent.get("entity_id"),
        batch_id=intent.get("batch_id"),
    )


def refuse_dimension_removals(intent: dict[str, Any] | None) -> None:
    """Refuse the ``remove`` dimension paths of an ``updates`` record the stored map rules out (rule 9).

    The stored map is read as :func:`spine_delta` reads it, under the write's row lock. A key stored
    ``src: default`` or kept by the grid (``tap.time``) is refused, and so is a key that names no live
    dimension, unless it is the id of one the row stores and the writing batch is an operator's (owner
    ruling Q384a): a batch whose recorded write identity is a user's (`{"kind": "user"}`,
    `tap_grid/write_identity.py`), never a collector's, an action's, a receiver's or a sourceless one. A
    key the envelope's `dimensions` also carries is refused, compared as node ids, so a name on one side
    and an id on the other cannot slip past the preflight check, which compares what was written. Judged
    once, before the
    write is classified: :func:`intent_dimensions` runs again at the save and in the importer's spine
    pass, where the released key already holds its default, so it computes and never refuses.
    """
    from tap_grid.dimension_map import SRC_DEFAULT, grid_derived_ids
    from tap_grid.exceptions import CodedServiceValidationError
    from tap_grid.models import Entity

    if not intent or not intent.get("partial") or not intent.get("remove_dims"):
        return
    try:
        stored = Entity.objects.values_list("dimensions", flat=True).get(pk=uuid.UUID(str(intent["entity_id"])))
    except Entity.DoesNotExist:
        stored = None
    persisted: Mapping[str, Any] = stored or {}
    grid_kept = grid_derived_ids()
    carried = set((intent.get("envelope_dims") or {}).keys())
    refused = []
    for key, live, named in intent.get("remove_dims") or ():
        entry = persisted.get(key)
        if key in carried:
            refused.append(f"{named!r} is also carried in the envelope's dimensions")
        elif key in grid_kept:
            refused.append(f"{named!r} is kept by the grid and no writer owns it")
        elif isinstance(entry, Mapping) and entry.get("src") == SRC_DEFAULT:
            refused.append(f"{named!r} holds the type's default, which no writer owns")
        elif not live and entry is None:
            refused.append(f"{named!r} names no live dimension")
        elif not live and not _writer_is_operator(intent.get("batch_id")):
            refused.append(f"{named!r} names a retired dimension, whose key only an operator's batch removes (Q384a)")
    if refused:
        raise CodedServiceValidationError(
            "remove_path_refused",
            f"{'; '.join(refused)} (req-grift-partial-update rule 9).",
        )


def _writer_is_operator(batch_id: Any) -> bool:
    """True when ``batch_id``'s recorded write identity is a user's, the operator of owner ruling Q384a."""
    from tap_grid.flip_keys import identities
    from tap_grid.write_identity import USER

    if not batch_id:
        return False
    writer = identities([str(batch_id)], writing_batch=str(batch_id)).get(str(batch_id))
    return isinstance(writer, Mapping) and writer.get("kind") == USER

def _partial_dimensions(settled: dict[str, Any], persisted: dict[str, Any], intent: dict[str, Any]) -> dict[str, Any]:
    """The map an ``updates`` record's envelope leaves: its keys set, every other stored key kept (rule 5).

    A key is removed only by ``remove`` (``req-grift-partial-update`` rule 9): the writer's value and
    entry go and the type's default, if it declares one, returns ``src: default``. ``remove_dims``
    holds each named dimension's node id, or the key as written where it named no live dimension.
    What ``remove`` may not name was refused before the write was classified
    (:func:`refuse_dimension_removals`); this runs at every pass and only computes.
    """
    from tap_grid.flip_keys import ownable_dimensions

    released = {key for key, _live, _named in intent.get("remove_dims") or ()}
    sent = set((intent.get("envelope_dims") or {}).keys())
    out = dict(settled)
    for key, entry in ownable_dimensions(persisted).items():
        if key not in sent and key not in released:
            out[key] = dict(entry)
    return out


def _sent_part(value: Any, name: str, sent_keys: Mapping[str, Iterable[str]] | None) -> Any:
    """The part of a tracked field's applied value its writer sent: all of it, unless ``sent_keys`` says less.

    A keep-absent replace keeps the stored keys it omits, and one with no entry (a model-default key
    no writer owns) would otherwise read as first asserted on every identical write, writing a
    revision and a history row each time while stamping nothing (review of PR# 2166 - tap, round 3).
    """
    if sent_keys is None or not isinstance(value, Mapping):
        return value
    sent = set(sent_keys.get(name) or ())
    return {key: item for key, item in value.items() if key in sent}
