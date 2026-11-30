"""Batch-level helpers for resolving a GRIFT batch's identities (``req-grid-import-grift-setresolve``).

The importer resolves thousands of objects per batch. The batched service verbs answer each object
with its per-object verb's own body; what they share from here is the identity lock statement and
the backend's bind-parameter bound. A single-statement set search, one query per entity type, is
backlogged (Issue# 1449 - tap).
"""

from __future__ import annotations

from collections.abc import Iterable

from django.db import connection

#: PostgreSQL's bound on the bind parameters of one statement: the protocol counts them in 16 bits.
#: A list of ids passed element by element is chunked under it.
MAX_BIND_PARAMETERS = 65_535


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


__all__ = ["MAX_BIND_PARAMETERS", "take_identity_locks"]
