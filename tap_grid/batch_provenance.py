"""Request-scoped batch provenance: facts about the request that every batch it creates carries.

Owner rulings 2026-12-06, Q13a-c (tap-auth; design by action-packed): a batch written while serving a request
made with an explicit credential records which credential made it, under a key its owner reserved
(``tap_auth.credential``). This is a channel of its own, beside ``CallerContext.batch_metadata``:

- ``batch_metadata`` is a caller's statement about the one batch its write mints, and is deliberately not
  inherited. Provenance is a fact about the whole request, so it lives in a ``ContextVar`` that the owner
  opens around the request with :func:`batch_provenance`.
- :func:`tap_grid.batch.create_batch`, the one place every batch is created, merges the open provenance
  into the new row's metadata. No code in between passes it along, so a rebuilt caller context cannot drop
  it, and it never competes with another owner's reserved ``batch_metadata`` keys.
- A write that joins an existing batch while provenance is open must join a batch created under the same
  provenance (:func:`refuse_foreign_join`; Q13b: a credentialed request may never write into a batch it did
  not create).

Only the owner that reserved a key may open it (``reserve_batch_metadata_keys``), and a caller's
``batch_metadata`` still cannot set it.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import json
from collections.abc import Iterator, Mapping
from typing import Any

_open: contextvars.ContextVar[Mapping[str, Any] | None] = contextvars.ContextVar("batch_provenance", default=None)


class ForeignBatchJoinError(Exception):
    """A write under open provenance tried to join a batch created without that same provenance (Q13b)."""


def current() -> dict[str, Any]:
    """A detached copy of the provenance open in this context: reserved key -> value. Empty when none is open.

    Detached so that nothing a caller does to what it reads, or to a batch's metadata stamped from it,
    changes what later writes in this context carry.
    """
    return copy.deepcopy(dict(_open.get() or {}))


@contextlib.contextmanager
def batch_provenance(owner: str, key: str, value: Mapping[str, Any]) -> Iterator[None]:
    """While open, every batch created in this context carries ``value`` under ``key``.

    Raises:
        ValueError: ``owner`` did not reserve ``key``, or ``key`` is already open in this context.
        TypeError: ``value`` cannot be stored in a batch's metadata.
    """
    from tap_grid.caller_context import (
        checked_batch_metadata,
        reserved_batch_metadata_keys,
        supplying_reserved_batch_metadata,
    )

    if reserved_batch_metadata_keys().get(key) != owner:
        raise ValueError(f"batch provenance key {key!r} is not reserved by {owner!r}")
    opened = current()
    if key in opened:
        raise ValueError(f"batch provenance key {key!r} is already open in this context")
    with supplying_reserved_batch_metadata(owner):
        checked = checked_batch_metadata({key: dict(value)})  # the same JSON and jsonb checks as batch_metadata
    if checked is None:  # a non-empty mapping always checks to a dict; never a silent pass under -O
        raise TypeError(f"batch provenance value for {key!r} did not check to a mapping")
    # Held as the batch's JSON column will store it (a tuple becomes a list), so a batch this request
    # creates always compares equal to what is open when the request joins it again.
    token = _open.set({**opened, **json.loads(json.dumps(checked))})
    try:
        yield
    finally:
        _open.reset(token)


def stamp(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """``metadata`` with the open provenance merged in; the provenance wins any clash."""
    return {**dict(metadata or {}), **current()}


def refuse_foreign_join(batch_id: str) -> None:
    """Refuse joining ``batch_id`` unless it carries the open provenance exactly (Q13b).

    Does nothing when no provenance is open, or when the batch does not exist (the write is minting it).
    """
    opened = current()
    if not opened:
        return
    from django.db import connection
    from django.db.models.fields.json import KeyTransform

    from tap_grid.models import Batch

    rows = Batch.objects.filter(entity_id=batch_id)
    # Locked inside a transaction, as the label check beside it is: the row this write lands in is the
    # one judged, whoever created it.
    batch = (rows.select_for_update() if connection.in_atomic_block else rows).first()
    if batch is None:
        return
    # Compared by the database, value to value as `jsonb` (a JSON key transform's exact lookup): both sides take the column's own
    # representation, so a number PostgreSQL normalises (the largest float reads back as an integer)
    # is the same on both and a request is never refused its own batch.
    mismatched = sorted(
        key
        for key, value in opened.items()
        # django-stubs 6.1.4 resolves a filter keyword against the model's fields only, not an annotation.
        if not rows.annotate(_provenance=KeyTransform(key, "metadata")).filter(_provenance=value).exists()  # type: ignore[misc]
    )
    if mismatched:
        raise ForeignBatchJoinError(
            f"this request's writes may not join batch {batch_id}: it was not created under this request's "
            f"provenance ({', '.join(mismatched)}); a credentialed request writes only into batches it creates "
            "(owner ruling 2026-12-06, Q13b)"
        )


@contextlib.contextmanager
def reopened(stored: Mapping[str, Any] | None) -> Iterator[None]:
    """Run under exactly the provenance recorded earlier (a run's job record), whatever is open now.

    A worker's provenance is its job's, never its caller's: what is open is set aside for the block and
    restored after it, so a task a synchronous backend runs inline inside some other request (an abort
    clean-up a mop-up dispatched, say) is attributed to its own run and not to that request. An empty
    record runs with nothing open. Each key is re-opened for the owner that reserves it now; a key no owner
    reserves any more is skipped, and the batch it lands on stays unstamped for that key.
    """
    from tap_grid.caller_context import reserved_batch_metadata_keys

    owners = reserved_batch_metadata_keys()
    token = _open.set(None)
    try:
        with contextlib.ExitStack() as stack:
            for key, value in sorted((stored or {}).items()):
                owner = owners.get(key)
                if owner is not None and isinstance(value, Mapping):
                    stack.enter_context(batch_provenance(owner, key, value))
            yield
    finally:
        _open.reset(token)
