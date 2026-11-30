"""Set-based identity lookups: a batch's searches as one query per type (``req-grid-import-grift-setresolve``).

The per-object searches (:meth:`tap_grid.models.BaseModel.find_existing` for a node's natural key,
:func:`tap_grid.edge_identity.find_live_edges` for an edge's identity) each issue one query per object. A
batch resolves thousands of objects, so each becomes a statement. The functions here answer every object
of one type in one statement, and say for each object what its per-object search would have said.

How a set search stays exact. Every object's key values travel as arrays, one per declared entry, and
the statement runs the per-object search once per object, against that object's values, through a
``LATERAL`` join over the arrays:

    SELECT keys.n, found.entity_id
      FROM unnest(%s::<type>[], …) WITH ORDINALITY AS keys(k0, …, n)
      CROSS JOIN LATERAL (<the type's live rows> AND <each entry = keys.ki>
                          ORDER BY entity_id LIMIT 11) AS found

Each entry is compared as the per-object search compares it: a column by ``=`` against its field's
prepared value, a path into a JSON field by ``->`` and ``jsonb`` equality, a dimension entry by ``@>`` on
the spine's ``dimensions``. The live rows are the same queryset the per-object search starts from
(``live()``, or the edge manager), compiled by Django. So the predicates are the per-object ones, the
order and the cap of eleven candidates are the per-object ones, and the database never returns more than
eleven rows for an object (PR# 1446 - tap review 3). Results map back by the ordinal of each object's
values, never by the order rows come back in.

A statement carries one array per entry, so its bind parameters do not grow with the batch.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from django.db import connection
from django.db.models import QuerySet

#: PostgreSQL's bound on the bind parameters of one statement: the protocol counts them in 16 bits.
#: The searches pass arrays and stay far below it; a list of ids passed element by element is
#: chunked under it.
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


def _quoted(*names: str) -> str:
    return ".".join(connection.ops.quote_name(name) for name in names)


class _Entry:
    """One compared value: the array it travels in, and the predicate that compares a row with it."""

    def __init__(
        self, cast: str, predicate: str, params: Sequence[Any] = (), value_range: tuple[int, int] | None = None
    ) -> None:
        self.cast = cast
        self.predicate = predicate  # contains "{k}", the reference to this entry's array element
        self.params = list(params)
        self.value_range = value_range  # an integer column's bounds; a value outside them matches nothing


def _transport_type(field: Any) -> str:
    """The type a column's lookup values travel as: the column's own type without its length, precision
    or scale (PR# 1446 - tap, Codex).

    A cast to ``varchar(3)`` or ``char(3)`` truncates ``'abcd'`` to ``'abc'``, and one to ``numeric(5,2)``
    rounds ``1.005`` to ``1.01``, so the bounded type would make a value equal to a row it is not equal
    to. The per-object search compares the prepared value as given, so the array is the unbounded base
    type, which compares exactly as the column does and keeps its index (``bpchar`` for a ``char`` column,
    since a bare ``char`` is ``char(1)``).
    """
    base = re.sub(r"\([^)]*\)", "", field.db_type(connection)).strip()
    return "bpchar" if base in ("char", "character") else base


def _integer_range(field: Any) -> tuple[int, int] | None:
    try:
        low, high = connection.ops.integer_field_range(field.get_internal_type())
    except KeyError, TypeError:
        return None
    return (low, high) if low is not None and high is not None else None


def _column(table: str, field: Any) -> _Entry:
    return _Entry(_transport_type(field), f"{_quoted(table, field.column)} = {{k}}", value_range=_integer_range(field))


def _json_path(table: str, column: str, keys: Sequence[str]) -> _Entry:
    expression = _quoted(table, column) + "".join(" -> %s" for _ in keys)
    return _Entry("jsonb", f"({expression}) = {{k}}", keys)


def _per_object(
    base: QuerySet[Any], order_by: str, entries: Sequence[_Entry], values: Sequence[Sequence[Any]]
) -> list[list[uuid.UUID]]:
    """Run the per-object search ``base`` + ``entries`` once for each row of ``values``, in one statement."""
    sql, params = base.order_by().values("entity_id").query.sql_with_params()
    if " WHERE " not in sql:  # pragma: no cover - every live queryset filters tombstones
        raise RuntimeError(f"a set search needs a filtered live queryset; got {sql!r}")
    columns = ", ".join(f"k{i}" for i in range(len(entries)))
    # The statement text is model metadata only: quoted identifiers, unbounded type names, the entry count
    # and Django's compiled live queryset. Every value is a bound parameter.
    statement = (  # nosec B608  # nosemgrep  # NOSONAR
        f"SELECT keys.n, found.entity_id FROM unnest({', '.join(f'%s::{e.cast}[]' for e in entries)}) "  # nosec B608
        f"WITH ORDINALITY AS keys({columns}, n) CROSS JOIN LATERAL ("
        f"{sql} AND {' AND '.join(e.predicate.format(k=f'keys.k{i}') for i, e in enumerate(entries))} "
        f"ORDER BY {order_by} LIMIT %s) AS found"
    )
    arrays = [[row[i] for row in values] for i in range(len(entries))]
    found: list[list[uuid.UUID]] = [[] for _ in values]
    with connection.cursor() as cursor:
        values_bound = [*arrays, *params, *(p for e in entries for p in e.params), CANDIDATE_LIMIT]
        cursor.execute(statement, values_bound)  # nosec B608  # nosemgrep  # NOSONAR
        for ordinal, entity_id in cursor.fetchall():
            found[ordinal - 1].append(entity_id)
    return found


def search_many(
    model: Any, queryset: QuerySet[Any], wanted: Sequence[Mapping[str, Any]]
) -> list[list[uuid.UUID] | Exception]:
    """The live rows each mapping in ``wanted`` names, in one statement.

    The set form of the per-object ``search`` (the natural-key module's) with its order and cap: every
    mapping carries exactly the type's declared entries, none of them ``None`` (the caller has normalised
    them and answered a hole itself). Returns, at each mapping's position, the matching rows' entity ids
    in entity-id order, at most :data:`CANDIDATE_LIMIT`, or the exception preparing that mapping's
    values raised (a value its column cannot hold), which the per-object search would have raised.

    Raises:
        LookupError, ValueError: A dimension entry of the declaration is undeclared or ineligible
            (``req-grid-entity-natural-key-29``), as the per-object search raises it.
    """
    from tap_grid.natural_key import is_dimension, is_path, key_dimension, split_path

    if not wanted:
        return []
    table = model._meta.db_table
    names = list(wanted[0])
    entries: list[_Entry] = []
    prepare: list[Any] = []
    for name in names:
        if is_dimension(name):
            storage = key_dimension(model, name)
            entries.append(_Entry("jsonb", f"{_quoted('tap_entity', 'dimensions')} @> {{k}}"))
            prepare.append(lambda value, storage=storage: json.dumps({storage: {"v": value}}))
        elif is_path(name):
            column, keys = split_path(name)
            entries.append(_json_path(table, model._meta.get_field(column).column, keys))
            prepare.append(json.dumps)
        else:
            from django.db.models import JSONField

            field = model._meta.get_field(name)
            if isinstance(field, JSONField):
                entries.append(_Entry("jsonb", f"{_quoted(table, str(field.column))} = {{k}}"))
                prepare.append(json.dumps)
            else:
                entries.append(_column(table, field))
                prepare.append(lambda value, field=field: field.get_db_prep_value(value, connection))
    answers: list[list[uuid.UUID] | Exception] = [[] for _ in wanted]
    rows: list[list[Any]] = []
    positions: list[int] = []
    for position, item in enumerate(wanted):
        try:
            row = [convert(item[name]) for name, convert in zip(names, prepare, strict=True)]
        except Exception as exc:  # noqa: BLE001 — returned to its object; the caller raises it in order
            answers[position] = exc
            continue
        # An integer outside its column's range matches no row, as the ORM's exact lookup answers it,
        # rather than failing the whole statement on the cast (PR# 1446 - tap, Codex).
        if any(
            e.value_range is not None and not e.value_range[0] <= value <= e.value_range[1]
            for e, value in zip(entries, row, strict=True)
        ):
            continue
        rows.append(row)
        positions.append(position)
    if rows:
        found = _per_object(queryset, _quoted(table, "entity_id"), entries, rows)
        for position, ids in zip(positions, found, strict=True):
            answers[position] = ids
    return answers


def find_live_edges_many(
    lookups: Sequence[tuple[str, uuid.UUID, uuid.UUID, Mapping[str, Any]]],
) -> list[list[uuid.UUID]]:
    """The live edges each ``(edge_type, from_id, to_id, discriminator values)`` names, in one statement per declared search.

    The set form of :func:`tap_grid.edge_identity.find_live_edges`: bound to the two endpoint ids,
    compared on each discriminator path by ``jsonb`` equality, live edges only, in entity-id order and
    capped as it is. The endpoint ids are canonical :class:`uuid.UUID`; empty values are the plain (or
    keyless) key. Lookups that compare the same discriminator paths share a statement.
    """
    from tap_grid.edge_identity import IDENTITY_PATH_ROOT
    from tap_grid.models import Edge
    from tap_grid.natural_key import split_path

    found: list[list[uuid.UUID]] = [[] for _ in lookups]
    by_paths: defaultdict[tuple[str, ...], list[int]] = defaultdict(list)
    for position, (_, _, _, values) in enumerate(lookups):
        by_paths[tuple(values)].append(position)
    meta = Edge._meta
    table = meta.db_table
    for paths, positions in by_paths.items():
        entries = [
            _column(table, meta.get_field("edge_type")),
            _column(table, meta.get_field("from_entity")),
            _column(table, meta.get_field("to_entity")),
            *(_json_path(table, *split_path(f"{IDENTITY_PATH_ROOT}.{path}")) for path in paths),
        ]
        rows = [
            [lookups[p][0], lookups[p][1], lookups[p][2], *(json.dumps(lookups[p][3][path]) for path in paths)]
            for p in positions
        ]
        for position, ids in zip(
            positions, _per_object(Edge.objects.all(), _quoted(table, "entity_id"), entries, rows), strict=True
        ):
            found[position] = ids
    return found


__all__ = ["CANDIDATE_LIMIT", "MAX_BIND_PARAMETERS", "find_live_edges_many", "search_many", "take_identity_locks"]
