"""A batch's write identity: who wrote it, set by core when the batch opens (req-grift-yield rule 1).

A FLIP entry points at a batch, and the batch's write identity is the **source** of the value. It is
recorded once, by ``tap_grid.batch.create_batch``, in ``Batch.write_identity``: a column no document
and no service payload can set. The batch's ``source`` text and a ``metadata.collector`` a document
carried are labels and decide nothing here.

Three kinds are recorded, and a batch written before identities were recorded holds ``None``:

- ``{"kind": "collector", "plugin": <slug>, "collector": <name>}``: a batch a collector's code
  opened during its run, by ``submit_grift`` or by a service call of its own;
- ``{"kind": "user", "user": <user id>}``: any other write, identified by the acting user, a named
  program actor included;
- ``{"kind": "none"}``: a write with no collector run and no acting user.

Only the recording is built. Refusing a write that joins or re-executes a batch under another
identity (``batch_identity_mismatch``) arrives with ``on_other_source: yield``.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from typing import Any

COLLECTOR = "collector"
USER = "user"
NONE = "none"

#: The collector run the current execution context is writing for, as its recorded identity.
_COLLECTOR_RUN: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "tap_grid_collector_write_identity", default=None
)


@contextlib.contextmanager
def collector_write_scope(registry_key: str) -> Iterator[None]:
    """Batches opened inside this block are a collector run's, identified by its plugin slug and name.

    Entered only by the collector runner (``tap_cares``): around the collector's construction and
    ``run``, and around a GRIFT import (``CollectionContext.submit_grift``). A test pins the
    callers, so a second writer cannot claim a collector's identity unnoticed.

    Args:
        registry_key: The collector's ``<plugin slug>:<collector name>`` registry key. The
            collector's version is not part of its identity.

    Raises:
        ValueError: The key does not name both a plugin and a collector, or a scope for a
            different collector is already held.
    """
    plugin, separator, collector = registry_key.partition(":")
    if not separator or not plugin or not collector:
        raise ValueError(
            f"a collector's write identity needs '<plugin slug>:<collector name>', got {registry_key!r} "
            "(req-grift-yield rule 1)"
        )
    identity = {"kind": COLLECTOR, "plugin": plugin, "collector": collector}
    active = _COLLECTOR_RUN.get()
    if active is not None:
        # The scope already held is authoritative: the runner set it from the Collector node core
        # started. Entering it again for the same collector changes nothing; another collector's
        # key is refused, never recorded, because a recorded identity is not restamped.
        if active != identity:
            raise ValueError(
                f"a collector write scope for {registry_key!r} cannot be entered inside the scope of "
                f"{active['plugin']}:{active['collector']}: a run writes as the collector core started "
                "(req-grift-yield rule 1)"
            )
        yield
        return
    token = _COLLECTOR_RUN.set(identity)
    try:
        yield
    finally:
        _COLLECTOR_RUN.reset(token)


def resolve_write_identity(actor: Any) -> dict[str, str]:
    """The identity of the write opening a batch now: the collector run, else the acting user, else none.

    Args:
        actor: The batch's resolved actor. ``None`` falls back to the bound caller context's user,
            and a write with neither has no identity.

    Returns:
        The identity to record on the batch.

    TAP-IMPLEMENTS: req-grift-yield@7a41a61d1069/6370ce2e92b2 (derivation) — the one place a write's
        source is decided, from the write boundary and never from the document.
    """
    run = _COLLECTOR_RUN.get()
    if run is not None:
        return dict(run)
    if actor is None:
        # A caller that passed no actor still has one when a context is bound (a service call's
        # ambient actor): the acting user is whoever the boundary named.
        from tap_grid.caller_context import get_caller_context

        active = get_caller_context()
        actor = active.user if active is not None else None
    actor_id = getattr(actor, "pk", None)
    if actor_id is not None:
        return {"kind": USER, "user": str(actor_id)}
    return {"kind": NONE}


def same_source(left: Any, right: Any) -> bool:
    """True when two recorded identities are one source.

    An unrecorded identity (``None``) and a write with no identity (``{"kind": "none"}``) are never
    the same source as anything, themselves included: a yielding writer treats such an entry as
    another source's.
    """
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if left.get("kind") in (None, NONE) or right.get("kind") in (None, NONE):
        return False
    return left == right
