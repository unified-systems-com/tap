"""Fields that are written once: set when a row is created and never changed after.

A mixin that supplies such a field declares it here (`declare_write_once_field`). The grid then
holds two things for every type that inherits the mixin, on every write path:

- a write that would change the stored value of an existing row is refused, and
- the value a row is submitted with is the value stored: a model hook (`normalize_natural_key`,
  `prepare_for_write`) that returns another one is refused.

The service write pipeline checks each row as it persists (`baseline` and `refuse_if_changed`). The
GRIFT importer checks a whole document before any batch runs (`document_refusals`), so a
refusal there leaves nothing of the document written.

The grid knows no particular field. `tap_cares.runs.RunMinted` declares `tap_run_id`
(`req-tap-cares-run-id-10`, `-13`, `-18`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The code a refusal carries, on a service error and on a GRIFT issue.
WRITE_ONCE_REFUSED = "write_once_refused"

_DECLARED: dict[type, tuple[str, ...]] = {}


def declare_write_once_field(mixin: type, name: str) -> None:
    """Declare that ``name``, a field ``mixin`` supplies, is written once on every type inheriting it."""
    names = _DECLARED.get(mixin, ())
    if name not in names:
        _DECLARED[mixin] = (*names, name)


def write_once_fields(model: Any) -> tuple[str, ...]:
    """The write-once fields of ``model`` (a class), in declaration order; () for most types."""
    if not _DECLARED or not isinstance(model, type):
        return ()
    return tuple(name for mixin, names in _DECLARED.items() if issubclass(model, mixin) for name in names)


def same_value(left: object, right: object) -> bool:
    """Whether two values are one stored value. A UUID and its spellings are equal."""
    if left == right:
        return True
    if left is None or right is None:
        return False
    try:
        return uuid.UUID(str(left)) == uuid.UUID(str(right))
    except ValueError:
        return False


def baseline(instance: Any, *, existing: bool, payload: Mapping[str, object]) -> dict[str, object]:
    """What each write-once field of ``instance`` must still hold when the row persists.

    Call it before the payload is applied. For a row that exists it is the stored value. For a
    new row it is the value the writer submitted; a field the writer left out has no baseline.
    """
    names = write_once_fields(type(instance))
    if existing:
        return {name: getattr(instance, name, None) for name in names}
    return {name: payload[name] for name in names if payload.get(name) is not None}


def refuse_if_changed(instance: Any, held: Mapping[str, object], *, existing: bool, after: str) -> None:
    """Refuse the write when a write-once field no longer holds its baseline.

    ``after`` names what just ran ("the submitted values" or "the type's write hooks"), so the
    message says whether the writer or the model changed the value.

    TAP-IMPLEMENTS: req-tap-cares-run-id@299db4f56c76/de0f0e221aba (enforcement) — the one refusal
        every service write and every GRIFT row meets as it persists: a stored stamp does not
        change, and a hook does not replace the one submitted (-run-id-10, -17, -18).
    """
    from tap_grid.exceptions import CodedServiceValidationError

    for name, expected in held.items():
        current = getattr(instance, name, None)
        if expected is None or same_value(current, expected):
            continue
        what = "is written once and the stored value is" if existing else "was submitted as"
        raise CodedServiceValidationError(
            WRITE_ONCE_REFUSED,
            f"{type(instance).__name__}.{name} {what} {expected}; after {after} it is {current}. "
            "A write-once field keeps the value its row was created with.",
        )


@dataclass(frozen=True)
class DocumentRefusal:
    """One record of a document that would change, or whose type's hooks change, a write-once field."""

    entity_id: str
    entity_type: str
    field: str
    message: str
    record: Mapping[str, Any]


def _hooked(model: Any, fields: Mapping[str, object], dimensions: object) -> dict[str, object] | None:
    """The write-once values the type's hooks leave on a row submitted with ``fields``.

    ``None`` when a hook could not run on the record alone. That record is not judged here: the
    same hooks run again when its row persists, with everything the write pipeline gives them,
    and the check there refuses its batch.
    """
    from tap_grid.natural_key import normalized_key_values

    names = write_once_fields(model)
    try:
        declared = getattr(model, "NATURAL_KEY", None)
        keyed: dict[str, object] = {}
        if isinstance(declared, tuple) and set(declared) <= set(fields):
            normalized = normalized_key_values(model, {name: fields[name] for name in declared})
            keyed = {name: normalized[name] for name in names if name in normalized}
        columns = {field.name for field in model._meta.concrete_fields}
        instance = model()
        for name, value in fields.items():
            if name in columns:
                setattr(instance, name, value)
        if isinstance(dimensions, Mapping):
            instance._initial_dimensions = dict(dimensions)
        instance.prepare_for_write()
        prepared = {name: getattr(instance, name, None) for name in names}
    except Exception:  # noqa: BLE001 — a hook that needs the pipeline is judged at persist time
        return None
    # Key normalisation is reported first when it is the hook that changed the value.
    return {
        name: keyed[name] if name in keyed and not same_value(keyed[name], fields.get(name)) else prepared[name]
        for name in names
    }


def document_refusals(records: Iterable[tuple[Any, Mapping[str, Any]]]) -> list[DocumentRefusal]:
    """Judge every node record of a document before any of it is written.

    ``records`` yields ``(model, record)`` for each node record whose entity id is final, in
    document order. A record is refused when the value it names differs from the stored row's,
    or from an earlier record of the same document for the same entity, or when the type's hooks
    return a different value from the one submitted. A record that names no value for a field
    changes nothing and is not judged for it.
    """
    pending: list[tuple[Any, str, Mapping[str, Any], dict[str, object]]] = []
    for model, record in records:
        names = write_once_fields(model)
        entity = record.get("entity")
        fields = record.get("node")
        if not names or not isinstance(entity, Mapping) or not isinstance(fields, Mapping):
            continue
        named = {name: fields[name] for name in names if fields.get(name) is not None}
        if named and entity.get("entity_id") is not None:
            pending.append((model, str(entity["entity_id"]), record, named))
    if not pending:
        return []

    stored: dict[tuple[Any, str], dict[str, object]] = {}
    by_model: dict[Any, set[str]] = {}
    for model, entity_id, _record, _named in pending:
        by_model.setdefault(model, set()).add(entity_id)
    for model, ids in by_model.items():
        wanted = [candidate for candidate in ids if _is_uuid(candidate)]
        for row in model.objects.filter(entity_id__in=wanted).values("entity_id", *write_once_fields(model)):
            stored[(model, str(row.pop("entity_id")))] = row

    refusals: list[DocumentRefusal] = []
    for model, entity_id, record, named in pending:
        slug = str(record["entity"].get("entity_type", ""))
        held = stored.setdefault((model, _canonical(entity_id)), {})
        hooked = _hooked(model, record["node"], record["entity"].get("dimensions"))
        for name, value in named.items():
            message = None
            if held.get(name) is not None and not same_value(held[name], value):
                message = f"{name} is written once: this entity already holds {held[name]} and the record names {value}"
            elif hooked is not None and not same_value(hooked.get(name), value):
                message = (
                    f"{name} was submitted as {value} and the type's write hooks return {hooked.get(name)}; "
                    "a write-once field is stored as submitted"
                )
            if message is not None:
                refusals.append(DocumentRefusal(entity_id, slug, name, message, record))
            elif held.get(name) is None:
                held[name] = value
    return refusals


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _canonical(entity_id: str) -> str:
    return str(uuid.UUID(entity_id)) if _is_uuid(entity_id) else entity_id
