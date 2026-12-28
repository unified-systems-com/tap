"""A batch's write identity: who wrote it, set by core when the batch opens (req-grift-yield rule 1).

A FLIP entry points at a batch, and the batch's write identity is the **source** of the value. It is
recorded once, by ``tap_grid.batch.create_batch``, in ``Batch.write_identity``: a column no document
and no service payload can set. The batch's ``source`` text and a ``metadata.collector`` a document
carried are labels and decide nothing here.

Three kinds of identity are recorded, and a batch written before identities were recorded holds
``None``:

- ``{"kind": <run kind>, "plugin": <slug>, "component": <name>, "configuration": <id>}``: a batch a
  CARES component's run opened, by its GRIFT submission or by a service call of its own. The run
  kind is ``collector``; ``configuration`` is the entity id of the ``RunConfiguration`` the run
  executes, so two configurations of one component are two sources (owner ruling, 2026-12-28:
  "yes this makes sense as well"). The component's version is not part of it.
- ``{"kind": "user", "user": <user id>}``: any other write, identified by the acting user, a named
  program actor included;
- ``{"kind": "none"}``: a write with no run and no acting user.

A batch recorded under an earlier shape (``{"kind": "collector", "plugin", "collector"}``, with no
configuration) is a different source from every identity recorded now; its data is reloaded, not
mapped (owner decision d, 2026-12-28).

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

#: The run kinds a run write scope records. Actions and receivers are not yet among them: how their
#: writes are identified is open with the owner, and until it is ruled they keep today's identity.
RUN_KINDS = frozenset({COLLECTOR})

#: The run the current execution context is writing for, as its recorded identity.
_RUN: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("tap_grid_run_write_identity", default=None)


@contextlib.contextmanager
def run_write_scope(kind: str, registry_key: str, configuration: Any) -> Iterator[None]:
    """Batches opened inside this block are a CARES run's, identified by its component and configuration.

    Entered only by the CARES runner (``tap_cares``): around the component's construction and run,
    and around a GRIFT import its context makes. A test pins the callers, so a second writer cannot
    claim a run's identity unnoticed.

    Args:
        kind: The run kind, one of :data:`RUN_KINDS`.
        registry_key: The component's ``<plugin slug>:<component name>`` registry key. The
            component's version is not part of its identity.
        configuration: The entity id of the ``RunConfiguration`` the run executes. Required: a run
            with no configuration has no identity of this shape, and nothing is inferred for it.

    Raises:
        ValueError: An unknown kind, a key that does not name both a plugin and a component, no
            configuration, or a scope for a different run already held.
    """
    if kind not in RUN_KINDS:
        raise ValueError(f"a run write scope's kind is one of {sorted(RUN_KINDS)}, got {kind!r} (req-grift-yield rule 1)")
    plugin, separator, component = registry_key.partition(":")
    if not separator or not plugin or not component:
        raise ValueError(
            f"a run's write identity needs '<plugin slug>:<component name>', got {registry_key!r} "
            "(req-grift-yield rule 1)"
        )
    if configuration is None or not str(configuration).strip():
        raise ValueError(
            f"a run's write identity names the run configuration it executes; none was given for {registry_key!r} "
            "(req-grift-yield rule 1)"
        )
    identity = {"kind": kind, "plugin": plugin, "component": component, "configuration": str(configuration)}
    active = _RUN.get()
    if active is not None:
        # The scope already held is authoritative: the runner set it from the component node and the
        # configuration core started. Entering it again for the same run changes nothing; another
        # run's identity is refused, never recorded, because a recorded identity is not restamped.
        if active != identity:
            raise ValueError(
                f"a run write scope for {kind} {registry_key!r} (configuration {configuration}) cannot be entered "
                f"inside the scope of {active['kind']} {active['plugin']}:{active['component']} "
                f"(configuration {active['configuration']}): a run writes as the run core started "
                "(req-grift-yield rule 1)"
            )
        yield
        return
    token = _RUN.set(identity)
    try:
        yield
    finally:
        _RUN.reset(token)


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
    run = _RUN.get()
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
