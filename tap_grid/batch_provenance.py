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
import json
from collections.abc import Iterator, Mapping
from typing import Any

_open: contextvars.ContextVar[Mapping[str, Any] | None] = contextvars.ContextVar("batch_provenance", default=None)


class ForeignBatchJoinError(Exception):
    """A write under open provenance tried to join a batch created without that same provenance (Q13b)."""


def current() -> dict[str, Any]:
    """The provenance open in this context: reserved key -> value. Empty when none is open."""
    return dict(_open.get() or {})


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
    token = _open.set({**opened, **checked})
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
    from tap_grid.models import Batch

    batch = Batch.objects.filter(entity_id=batch_id).first()
    if batch is None:
        return
    stored = dict(getattr(batch, "metadata", None) or {})
    mismatched = sorted(key for key, value in opened.items() if stored.get(key) != value)
    if mismatched:
        raise ForeignBatchJoinError(
            f"this request's writes may not join batch {batch_id}: it was not created under this request's "
            f"provenance ({', '.join(mismatched)}); a credentialed request writes only into batches it creates "
            "(owner ruling 2026-12-06, Q13b)"
        )


@contextlib.contextmanager
def reopened(stored: Mapping[str, Any] | None) -> Iterator[None]:
    """Re-open provenance recorded earlier (a run's job record) for work that runs later, in a worker.

    Each key is re-opened for the owner that reserves it now. A key no owner reserves any more is skipped:
    nothing could have opened it, and the batch it lands on stays unstamped for that key. A key already
    open with the same value is left as it is: the work runs inside the request that recorded it (a
    synchronous task backend).

    Raises:
        ValueError: a key is already open in this context with a different value.
    """
    from tap_grid.caller_context import reserved_batch_metadata_keys

    owners = reserved_batch_metadata_keys()
    opened = current()
    with contextlib.ExitStack() as stack:
        for key, value in sorted((stored or {}).items()):
            owner = owners.get(key)
            if owner is None or not isinstance(value, Mapping):
                continue
            if key in opened:
                # Compared as stored: a value opened with a tuple reads back as a list.
                if json.loads(json.dumps(opened[key])) != json.loads(json.dumps(dict(value))):
                    raise ValueError(f"batch provenance key {key!r} is already open with a different value")
                continue
            stack.enter_context(batch_provenance(owner, key, value))
        yield
