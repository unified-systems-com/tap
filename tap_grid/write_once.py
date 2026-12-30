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

import logging
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_log = logging.getLogger(__name__)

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

    TAP-IMPLEMENTS: req-tap-cares-run-id@b96a127e4315/de0f0e221aba (enforcement) — the one refusal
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


def _hooked(model: Any, row: Any, fields: Mapping[str, object], dimensions: object) -> dict[str, object]:
    """The write-once values the type's hooks leave on a row written with ``fields``.

    ``row`` is the stored row the record addresses, or ``None`` for a new one; the record's
    fields are applied over a copy of it, as the write will apply them. Each hook is judged on
    its own: one that could not run on the record alone contributes nothing, and what another
    hook returned still counts. A hook left out here runs again when the row persists, with
    everything the write pipeline gives it, and the check there refuses its batch.
    A hook left out is logged at debug by name and exception type only: the exception's text
    could carry submitted values.
    """
    from copy import copy

    from tap_grid.natural_key import normalized_key_values

    names = write_once_fields(model)
    columns = {field.name for field in model._meta.concrete_fields}
    found: dict[str, object] = {}
    try:
        instance = copy(row) if row is not None else model()
        for name, value in fields.items():
            if name in columns:
                setattr(instance, name, value)
        if row is None and isinstance(dimensions, Mapping):
            instance._initial_dimensions = dict(dimensions)
    except Exception as exc:  # noqa: BLE001 — a row that cannot be built here is judged at persist time
        _log.debug("%s row could not be built for the document check (%s)", model.__name__, type(exc).__name__)
        return found
    try:
        declared = getattr(model, "NATURAL_KEY", None)
        if isinstance(declared, tuple) and all(name in columns for name in declared):
            before = {name: getattr(instance, name, None) for name in declared}
            normalized = normalized_key_values(model, before)
            # Compared as stored values: an equivalent spelling is no change, and must not stand in
            # for what the next hook returns.
            found.update(
                {
                    name: normalized[name]
                    for name in names
                    if name in before and not same_value(normalized[name], before[name])
                }
            )
    except Exception as exc:  # noqa: BLE001 — see the docstring
        _log.debug("%s.normalize_natural_key left to the persist-time check (%s)", model.__name__, type(exc).__name__)
    try:
        held = {name: getattr(instance, name, None) for name in names}
        instance.prepare_for_write()
        for name in names:
            if name not in found and not same_value(getattr(instance, name, None), held[name]):
                found[name] = getattr(instance, name, None)
    except Exception as exc:  # noqa: BLE001 — see the docstring
        _log.debug("%s.prepare_for_write left to the persist-time check (%s)", model.__name__, type(exc).__name__)
    return found


def document_refusals(records: Iterable[tuple[Any, Mapping[str, Any]]]) -> list[DocumentRefusal]:
    """Judge every node record of a document before any of it is written.

    ``records`` yields ``(model, record)`` for each node record whose entity id is final, in
    document order, whatever write section it came from. Each record is held to a baseline: the
    stored row's value, else the value an earlier record of the same document gave that entity,
    else the value the record itself names. A record is refused when it names a different value
    from its baseline, or when the type's hooks, run on the row as the record would write it,
    return a different one. That covers a record that names no value for the field: it is held
    to the stored value, as the write is.
    """
    from tap_grid.read_guard import unguarded_read

    pending: list[tuple[Any, str, Mapping[str, Any]]] = []
    for model, record in records:
        entity = record.get("entity")
        if (
            write_once_fields(model)
            and isinstance(entity, Mapping)
            and isinstance(record.get("node"), Mapping)
            and entity.get("entity_id") is not None
        ):
            pending.append((model, _canonical(str(entity["entity_id"])), record))
    if not pending:
        return []

    by_model: dict[Any, set[str]] = {}
    for model, entity_id, _record in pending:
        if _is_uuid(entity_id):
            by_model.setdefault(model, set()).add(entity_id)
    rows: dict[tuple[Any, str], Any] = {}
    # Unguarded, like the importer's other "is this row already here" reads: a row the read guard
    # hid would look new, and its stamp would not be held.
    with unguarded_read():
        for model, ids in by_model.items():
            for row in model.objects.filter(entity_id__in=ids):
                rows[(model, str(row.entity_id))] = row

    earlier: dict[tuple[Any, str, str], object] = {}
    refusals: list[DocumentRefusal] = []
    for model, entity_id, record in pending:
        slug = str(record["entity"].get("entity_type", ""))
        row = rows.get((model, entity_id))
        fields = record["node"]
        hooked = _hooked(model, row, fields, record["entity"].get("dimensions"))
        for name in write_once_fields(model):
            named = fields.get(name)
            stored = getattr(row, name, None) if row is not None else earlier.get((model, entity_id, name))
            expected = stored if stored is not None else named
            if expected is None:
                continue  # a new row that names no value: the type's schema refuses it
            message = None
            if named is not None and not same_value(named, expected):
                message = f"{name} is written once: this entity already holds {expected} and the record names {named}"
            elif name in hooked and not same_value(hooked[name], expected):
                message = (
                    f"{name} is held at {expected} and the type's write hooks return {hooked[name]}; "
                    "a write-once field is stored as submitted"
                )
            if message is not None:
                refusals.append(DocumentRefusal(entity_id, slug, name, message, record))
            else:
                earlier.setdefault((model, entity_id, name), expected)
    return refusals


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _canonical(entity_id: str) -> str:
    return str(uuid.UUID(entity_id)) if _is_uuid(entity_id) else entity_id
