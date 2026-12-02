"""Batch-level helpers for resolving a GRIFT batch's identities (``req-grid-import-grift-setresolve``).

The importer resolves thousands of objects per batch. The batched service verbs answer each object
with its per-object verb's own body; what they share from here is the backend's bind-parameter
bound. The identity claim is ``tap_grid.identity_lock.claim_identity_keys``
(req-grid-entity-identity-lock). A single-statement set search, one query per entity type, is
backlogged (Issue# 1449 - tap).
"""

from __future__ import annotations

#: PostgreSQL's bound on the bind parameters of one statement: the protocol counts them in 16 bits.
#: A list of ids passed element by element is chunked under it.
MAX_BIND_PARAMETERS = 65_535


__all__ = ["MAX_BIND_PARAMETERS"]
