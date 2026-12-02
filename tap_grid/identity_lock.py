"""The identity lock: a row lock on one core table, claimed by one helper (req-grid-entity-identity-lock).

Two writers of one source object serialise on its identity key: a node's natural key, an edge's
identity, a keyless edge's (type, source, target). Each claim is a row lock on ``tap_identity_lock``,
one row per key hash, held until the claiming transaction ends. A row lock lives on the tuple, not in
PostgreSQL's shared lock table, so a batch can lock any number of identities (Issue# 1348 - tap). It
replaces the transaction-scoped advisory lock each identity took before.

What this module holds, and the only runtime code that names the table or its function (``-1``):

- **The table** (rule 1), :class:`IdentityLock`. Lock machinery, not grid data: a plain model, not a
  ``BaseModel``, with no ``Entity`` row, history or dimensions, never exported, imported or searched.
  It is a model, not ``RunSQL``, so a database built from the models has it (``tap_boot.model_schema``
  refuses ``RunSQL`` and builds every test database).
- **The claim function** (rule 3), installed by ``post_migrate`` for ``tap_grid`` with ``CREATE OR
  REPLACE``, for the same reason the spine copies' triggers are (``tap_grid.spine_copies``): a model
  cannot describe a function, and a migration's SQL would not run on a model-built database.
- **The helper** (rules 3 and 5a), :func:`claim_identity_keys`, which every identity path calls.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db import DEFAULT_DB_ALIAS, connection, connections, models, transaction

TABLE = "tap_identity_lock"
FUNCTION = "tap_claim_identity_keys"


class IdentityLock(models.Model):
    """One row per identity key hash ever claimed; whether a key is held is the row lock (rule 1).

    A row records no state, so nothing deletes one to release it and a writer that crashes leaves
    no stale lock: PostgreSQL drops the row lock with the transaction.
    """

    key_hash = models.BigIntegerField(primary_key=True)

    class Meta:
        app_label = "tap_grid"
        db_table = TABLE

    def __str__(self) -> str:
        return f"identity lock {self.key_hash}"


class IdentityClaimRefused(RuntimeError):
    """A claim asked for outside the caller's transaction (rule 3)."""


# The function's attributes are stated, not inherited, and its table and the built-ins it calls are
# schema-qualified, so no schema on a session's search path can shadow them (rule 3; PR# 1476 - tap,
# Grok). The isolation check runs first, inside the function, because the transaction's level is only
# known to the server: a client-side check is bypassed by ``SET TRANSACTION ISOLATION LEVEL`` (rule 5a;
# PR# 1451 - tap, Copilot). The loop claims one row per iteration in ascending hash order, so the
# acquisition order is the loop's. ``DO UPDATE … WHERE false`` row-locks an existing row without
# writing a new version of it.
_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION public.tap_claim_identity_keys(keys text[]) RETURNS void
  LANGUAGE plpgsql VOLATILE PARALLEL UNSAFE SECURITY INVOKER AS $fn$
DECLARE h bigint;
BEGIN
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'identity claims run only under READ COMMITTED, not %', pg_catalog.current_setting('transaction_isolation')
      USING ERRCODE = 'invalid_transaction_state',
            HINT = 'req-grid-entity-identity-lock rule 5a: under a higher level a waiter keeps a snapshot from before the previous owner committed.';
  END IF;
  FOR h IN SELECT DISTINCT pg_catalog.hashtextextended(k, 0) AS x FROM pg_catalog.unnest(keys) AS k WHERE k IS NOT NULL ORDER BY x LOOP
    INSERT INTO public.tap_identity_lock (key_hash) VALUES (h)
    ON CONFLICT (key_hash) DO UPDATE SET key_hash = EXCLUDED.key_hash WHERE false;
  END LOOP;
END $fn$
"""


def install(*, using: str = DEFAULT_DB_ALIAS) -> bool:
    """Install the claim function; True when installed, False where there is nothing to install it for.

    Idempotent (``CREATE OR REPLACE``). Skipped on a backend other than PostgreSQL and on a database
    without the table (a rollback of ``tap_grid`` to before it). Rules 1 and 3 of
    ``req-grid-entity-identity-lock``: installed on every migrated and every model-built database.
    """
    conn = connections[using]
    if conn.vendor != "postgresql":
        return False
    with conn.cursor() as cursor:
        if TABLE not in set(conn.introspection.table_names(cursor)):
            return False
    with transaction.atomic(using=using), conn.cursor() as cursor:
        cursor.execute(_FUNCTION_SQL)
    return True


def install_after_migrate(sender: Any, *, using: str = DEFAULT_DB_ALIAS, plan: Any = None, **kwargs: Any) -> None:
    """Install after ``migrate``, and after a build from the models, which sends an empty plan.

    ``flush`` sends no plan: it truncates tables and leaves functions in place, so nothing is done.
    """
    if plan is None:
        return
    install(using=using)


def claim_identity_keys(keys: Iterable[str | None]) -> None:
    """Claim every identity key in ``keys`` for the caller's transaction, in one statement (rule 3).

    The keys travel as one array, so the call has no bind-parameter bound to chunk under. The function
    skips a ``None`` key (a hole, rule 2), removes duplicates by hash and claims in ascending hash
    order, waiting on any row another transaction holds. Claiming a key this transaction already
    holds returns at once (rule 5).

    Refused before any SQL is sent outside an open transaction: a claim taken in autocommit would be
    released when its statement ended, before the lookup or write it protects. Refused by the
    function, before any key is claimed, under any isolation level but READ COMMITTED (rule 5a).

    TAP-IMPLEMENTS: req-grid-entity-identity-lock@e5040d711001/70c7ce28fe9a (derivation) — the one helper every
        identity path claims through (rules 3 and 5a).
    """
    if not connection.in_atomic_block:
        raise IdentityClaimRefused(
            "claim_identity_keys must run inside the caller's transaction: a claim is transaction-scoped, "
            "and in autocommit it would be released before the lookup or write it protects."
        )
    batch = list(keys)
    if not any(key is not None for key in batch):
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.tap_claim_identity_keys(%s::text[])", [batch])


__all__ = ["FUNCTION", "TABLE", "IdentityClaimRefused", "IdentityLock", "claim_identity_keys", "install"]
