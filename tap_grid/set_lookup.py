"""Set-based identity lookups: a batch's searches as one query per type (``req-grid-import-grift-setresolve``).

The per-object searches (:meth:`tap_grid.models.BaseModel.find_existing` for a node's natural key,
:func:`tap_grid.edge_identity.find_live_edges` for an edge's identity) each issue one query per object. A
batch resolves thousands of objects, so each becomes a statement. The functions here answer every object
of one type in one query per chunk, and say for each object what its per-object search would have said.

How a set search stays exact. Each per-object search is an equality on every declared entry. The set
query narrows the same live rows by each entry's values at once (``entry IN (…)``, or ``@>`` for a
dimension entry), which fetches every row any object names and possibly a few that pair one object's
value with another's. Each object then keeps only the rows equal to it on every entry, compared the way
PostgreSQL compares them: a column by its field's own preparation of the value, a JSON value by
``jsonb`` equality (type-aware, numbers by value), a dimension entry by ``jsonb`` containment. Nothing
else filters a row, so a tombstone, which ``live()`` and the edge manager leave out, is never a candidate.
Candidates are sorted by entity id and capped as the per-object searches cap them.

Results come back by the object's position in the input, never by the order rows come back in.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from django.db import connection
from django.db.models import Q, QuerySet

#: PostgreSQL's bound on the bind parameters of one statement: the protocol counts them in 16 bits.
#: A set query is chunked so that it never needs more. Each chunk is one statement, and every chunk
#: runs in the caller's transaction.
MAX_BIND_PARAMETERS = 65_535

#: The per-object searches' cap: a caller names candidates, it does not enumerate a grid.
CANDIDATE_LIMIT = 11


def take_identity_locks(keys: Iterable[str]) -> None:
    """Take every identity advisory lock in ``keys`` in one statement, in ascending key order.

    The set form of the per-key ``pg_advisory_xact_lock`` calls (``req-grid-service-batch-setbased`` rule 7,
    Issue# 943 - tap): the keys are sorted here, and the statement takes them in that order, one row at a
    time, so two batches that share keys acquire them in one order. The keys travel as one array, so the
    statement has one bind parameter however many keys there are. Advisory transaction locks are
    re-entrant, so a verb that takes one of these again returns at once.
    """
    ordered = sorted(set(keys))
    if not ordered:
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(k, 0)) "
            "FROM unnest(%s::text[]) WITH ORDINALITY AS keys(k, n) ORDER BY n",
            [ordered],
        )


def _canon(value: Any) -> Any:
    """A JSON value as a hashable that is equal exactly when ``jsonb`` equality holds.

    Type-aware as ``jsonb`` is: ``true`` is not ``1`` and ``"1"`` is not ``1``, while ``1`` equals
    ``1.0`` because ``jsonb`` compares numbers by value. Objects compare by key set and values,
    arrays element by element.
    """
    if value is None:
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return ("num", Decimal(repr(value)).normalize() if isinstance(value, float) else Decimal(value).normalize())
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, Mapping):
        return ("obj", frozenset((key, _canon(item)) for key, item in value.items()))
    if isinstance(value, list | tuple):
        return ("arr", tuple(_canon(item) for item in value))
    return ("other", repr(value))


def jsonb_contains(stored: Any, wanted: Any) -> bool:
    """``stored @> wanted`` as PostgreSQL decides it for two non-top-level ``jsonb`` values.

    An object contains another when it has each of its keys with a containing value; an array contains
    another when each element of the other is contained by some element of it; a scalar contains only an
    equal scalar. Values of different JSON kinds never contain one another.
    """
    if isinstance(wanted, Mapping):
        return isinstance(stored, Mapping) and all(
            key in stored and jsonb_contains(stored[key], item) for key, item in wanted.items()
        )
    if isinstance(wanted, list | tuple):
        return isinstance(stored, list | tuple) and all(
            any(jsonb_contains(have, item) for have in stored) for item in wanted
        )
    if isinstance(stored, Mapping | list | tuple):
        return False
    return bool(_canon(stored) == _canon(wanted))


def _walk(value: Any, keys: Sequence[str]) -> tuple[bool, Any]:
    """The value at ``keys`` inside a JSON value, and whether it is there at all (SQL ``->`` is NULL if not)."""
    for key in keys:
        if not isinstance(value, Mapping) or key not in value:
            return False, None
        value = value[key]
    return True, value


def _chunks(items: Sequence[Any], per_item: int, fixed: int) -> Iterable[Sequence[Any]]:
    """``items`` in chunks whose statements stay within :data:`MAX_BIND_PARAMETERS`."""
    size = max(1, (MAX_BIND_PARAMETERS - fixed) // max(1, per_item))
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _fixed_parameters(queryset: QuerySet[Any]) -> int:
    return len(queryset.query.sql_with_params()[1])


class _Entry:
    """One declared natural-key entry: how the set query narrows by it and how a row is compared on it."""

    def __init__(self, model: Any, name: str, position: int) -> None:
        from tap_grid.natural_key import is_dimension, is_path, key_dimension, split_path

        self.name = name
        self.dimension = is_dimension(name)
        self.path = is_path(name)
        self.json = False
        if self.dimension:
            self.storage_key = key_dimension(model, name)  # refuses an undeclared or ineligible dimension
            self.select = "entity__dimensions"
        elif self.path:
            self.alias = f"_nk_path_{position}"
            self.column, self.keys = split_path(name)
            self.select = self.alias
        else:
            from django.db.models import JSONField

            self.field = model._meta.get_field(name)
            self.json = isinstance(self.field, JSONField)
            self.select = name

    def wanted(self, value: Any) -> Any:
        """The value as the database compares it; a column value goes through its field's preparation."""
        if self.dimension or self.path or self.json:
            return value
        prepared = self.field.get_prep_value(value)
        return self.field.to_python(prepared)

    def comparable(self, value: Any) -> Any:
        """The hashable a stored or wanted value is matched on (dimension entries are matched by containment)."""
        return _canon(value) if self.path or self.json else value

    def narrow(self, values: Sequence[Any]) -> Q:
        if self.dimension:
            q = Q()
            for value in values:
                q |= Q(entity__dimensions__contains={self.storage_key: {"v": value}})
            return q
        if self.path:
            return Q(**{f"{self.alias}__in": list(values)})
        return Q(**{f"{self.name}__in": list(values)})


def search_many(model: Any, queryset: QuerySet[Any], wanted: Sequence[Mapping[str, Any]]) -> list[list[uuid.UUID]]:
    """The live rows each mapping in ``wanted`` names, in one query per chunk.

    The set form of the per-object ``search`` (the natural-key module's) followed by its cap: every mapping
    carries exactly the type's declared entries, none of them ``None`` (the caller has normalised them
    and answered a hole itself). Returns, at each mapping's position, the matching rows' entity ids,
    sorted, at most :data:`CANDIDATE_LIMIT`.

    Raises:
        LookupError, ValueError: A dimension entry of the declaration is undeclared or ineligible
            (``req-grid-entity-natural-key-29``), as the per-object search raises it.
    """
    from tap_grid.natural_key import _key_transform

    if not wanted:
        return []
    names = list(wanted[0])
    entries = [_Entry(model, name, position) for position, name in enumerate(names)]
    base = queryset.annotate(**{e.alias: _key_transform(e.name) for e in entries if e.path})
    selected = ["entity_id", *dict.fromkeys(e.select for e in entries)]
    # Each object brings at most one value per entry to the statement.
    fixed = _fixed_parameters(base)
    prepared: list[list[Any]] = [[entry.wanted(item[entry.name]) for entry in entries] for item in wanted]
    found: list[list[uuid.UUID]] = [[] for _ in wanted]
    positions = list(range(len(wanted)))
    for chunk in _chunks(positions, len(entries), fixed):
        narrowed = base
        for index, entry in enumerate(entries):
            values = list({entry.comparable(prepared[p][index]): prepared[p][index] for p in chunk}.values())
            narrowed = narrowed.filter(entry.narrow(values))
        rows = list(narrowed.values_list(*selected))
        column = {name: index for index, name in enumerate(selected)}
        plain = [i for i, e in enumerate(entries) if not e.dimension]
        dims = [i for i, e in enumerate(entries) if e.dimension]
        bucket: defaultdict[tuple[Any, ...], list[tuple[uuid.UUID, Any]]] = defaultdict(list)
        for row in rows:
            key = tuple(entries[i].comparable(row[column[entries[i].select]]) for i in plain)
            bucket[key].append((row[0], row))
        for p in chunk:
            key = tuple(entries[i].comparable(prepared[p][i]) for i in plain)
            matches = []
            for entity_id, row in bucket.get(key, []):
                stored_dimensions = row[column["entity__dimensions"]] if dims else None
                if all(
                    jsonb_contains(stored_dimensions or {}, {entries[i].storage_key: {"v": prepared[p][i]}})
                    for i in dims
                ):
                    matches.append(entity_id)
            found[p] = sorted(set(matches))[:CANDIDATE_LIMIT]
    return found


def find_live_edges_many(
    lookups: Sequence[tuple[str, uuid.UUID, uuid.UUID, Mapping[str, Any]]],
) -> list[list[uuid.UUID]]:
    """The live edges each ``(edge_type, from_id, to_id, discriminator values)`` names, in one query per chunk.

    The set form of :func:`tap_grid.edge_identity.find_live_edges`: bound to the two endpoint ids, compared
    on each discriminator by ``jsonb`` equality, live edges only, sorted by entity id and capped as it is.
    The endpoint ids are canonical :class:`uuid.UUID`; empty values are the plain (or keyless) key.
    """
    from tap_grid.edge_identity import IDENTITY_PATH_ROOT
    from tap_grid.models import Edge
    from tap_grid.natural_key import split_path

    if not lookups:
        return []
    needs_properties = any(values for _, _, _, values in lookups)
    selected = ["entity_id", "edge_type", "from_entity_id", "to_entity_id"] + (
        ["properties"] if needs_properties else []
    )
    fixed = _fixed_parameters(Edge.objects.all())
    found: list[list[uuid.UUID]] = [[] for _ in lookups]
    positions = list(range(len(lookups)))
    for chunk in _chunks(positions, 3, fixed):
        rows = Edge.objects.filter(
            edge_type__in={lookups[p][0] for p in chunk},
            from_entity_id__in={lookups[p][1] for p in chunk},
            to_entity_id__in={lookups[p][2] for p in chunk},
        ).values_list(*selected)
        between: defaultdict[tuple[str, uuid.UUID, uuid.UUID], list[tuple[uuid.UUID, Any]]] = defaultdict(list)
        for row in rows:
            between[(row[1], row[2], row[3])].append((row[0], row[4] if needs_properties else None))
        for p in chunk:
            edge_type, source, target, values = lookups[p]
            matches = []
            for entity_id, properties in between.get((edge_type, source, target), []):
                if all(
                    _matches_path(properties, split_path(f"{IDENTITY_PATH_ROOT}.{path}")[1], value)
                    for path, value in values.items()
                ):
                    matches.append(entity_id)
            found[p] = sorted(matches)[:CANDIDATE_LIMIT]
    return found


def _matches_path(document: Any, keys: Sequence[str], value: Any) -> bool:
    present, stored = _walk(document, keys)
    return present and _canon(stored) == _canon(value)


__all__ = [
    "CANDIDATE_LIMIT",
    "MAX_BIND_PARAMETERS",
    "find_live_edges_many",
    "jsonb_contains",
    "search_many",
    "take_identity_locks",
]
