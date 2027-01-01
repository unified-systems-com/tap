"""A batch's write identity: who wrote it, set by core when the batch opens (req-grift-yield rule 1).

A FLIP entry points at a batch, and the batch's write identity is the **source** of the value. It is
recorded once, by ``tap_grid.batch.create_batch``, in ``Batch.write_identity``: a column no document
and no service payload can set. The batch's ``source`` text and a ``metadata.collector`` a document
carried are labels and decide nothing here.

Four shapes of identity are recorded, and a batch written before identities were recorded holds
``None``:

- ``{"kind": "collector" | "action", "plugin": <slug>, "component": <name>, "configuration": <id>}``:
  a batch a collector's or an action's run opened, by its GRIFT submission or by a service call of
  its own; an action's lifecycle batch too, since a direct write of its code lands there (Q371a).
  ``configuration`` is the entity id of the ``RunConfiguration`` the run executes, so two
  configurations of one component are two sources (owner ruling, 2026-12-28: "yes this makes sense
  as well"). The component's version is not part of it.
- ``{"kind": "receiver", "plugin": <app label>, "route": <route label>, "configuration": <id> | null,
  "caller": <user id>}``: a batch a reception's GRIFT import opened. Two callers of one route are two
  sources; a route with no configuration records ``null`` (owner ruling Q372, "caller plus config").
- ``{"kind": "user", "user": <user id>}``: any other write, identified by the acting user, a named
  program actor included;
- ``{"kind": "none"}``: a write with no run and no acting user.

A batch recorded under an earlier shape (``{"kind": "collector", "plugin", "collector"}``, with no
configuration) is a different source from every identity recorded now; its data is reloaded, not
mapped (owner decision d, 2026-12-28).

The identity is fixed: a write that joins or re-executes a batch under another identity is refused with ``batch_identity_mismatch`` (:func:`assert_may_join`).

A run write scope also carries the run's **dimension stamp** (:func:`run_stamp`): the dimensions its
run configuration sets on everything the run writes (req-grid-import-grift-run-stamp). It travels
beside the identity and is no part of it: the recorded identity is the same with or without a stamp.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator, Mapping
from typing import Any

RUN_COLLECTOR = "collector"
USER = "user"
NONE = "none"

#: The run kinds a run write scope records (owner rulings 2026-12-28: "371 a, 372 caller plus config").
RUN_ACTION = "action"
RUN_RECEIVER = "receiver"
RUN_KINDS = frozenset({RUN_COLLECTOR, RUN_ACTION, RUN_RECEIVER})

#: The run the current execution context is writing for, as its recorded identity.
_RUN: contextvars.ContextVar[dict[str, str | None] | None] = contextvars.ContextVar(
    "tap_grid_run_write_identity", default=None
)

#: The dimension stamp of the run the current execution context is writing for: dimension key to
#: value. Empty when the run's configuration stamps nothing. ``None`` outside a run write scope, and
#: inside one that has not been given the run's stamp yet (an action's kickoff and task-body scopes,
#: which open the run's record before its configuration revision is read).
_STAMP: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("tap_grid_run_stamp", default=None)

#: The keys the run's configuration stamped at its previous revision and no longer does, with the
#: value each had: what the importer reports when such a key stays on an entity
#: (req-grid-import-grift-run-stamp rule 8). Stated with the stamp, by the same caller.
_DROPPED: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "tap_grid_run_stamp_dropped", default=None
)


def _checked_stamp(stamp: Any) -> dict[str, str] | None:
    """A run's stamp as the scope holds it; raises ``ValueError`` for anything but key to non-empty text."""
    if stamp is None:
        return None
    if not isinstance(stamp, Mapping):
        raise ValueError(
            f"a run's dimension stamp is a map of dimension to value, got {type(stamp).__name__} "
            "(req-grid-import-grift-run-stamp rule 1)"
        )
    for key, value in stamp.items():
        if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
            raise ValueError(
                f"a run's dimension stamp holds a non-empty text value per dimension; {key!r}: {value!r} is not one "
                "(req-grid-import-grift-run-stamp rule 1)"
            )
    return dict(stamp)


def _run_identity(kind: str, registry_key: str, configuration: Any, caller: Any) -> dict[str, str | None]:
    """The identity a run write scope records; raises ``ValueError`` for anything it cannot name."""
    if kind not in RUN_KINDS:
        raise ValueError(f"a run write scope's kind is one of {sorted(RUN_KINDS)}, got {kind!r} (req-grift-yield rule 1)")
    plugin, separator, component = registry_key.partition(":")
    if not separator or not plugin or not component:
        raise ValueError(
            f"a run's write identity needs '<plugin slug>:<component name>', got {registry_key!r} "
            "(req-grift-yield rule 1)"
        )
    named = configuration is not None and bool(str(configuration).strip())
    if kind == RUN_RECEIVER:
        # A reception is its route's, its configuration's when the route has one, and its caller's:
        # two callers of one route stay two sources (owner ruling Q372, "caller plus config").
        if caller is None or not str(caller).strip():
            raise ValueError(
                f"a reception's write identity names its caller; none was given for route {registry_key!r} "
                "(req-grift-yield rule 1)"
            )
        return {
            "kind": kind,
            "plugin": plugin,
            "route": component,
            "configuration": str(configuration) if named else None,
            "caller": str(caller),
        }
    if caller is not None:
        raise ValueError(f"only a reception's write identity names a caller, not a {kind}'s (req-grift-yield rule 1)")
    if not named:
        raise ValueError(
            f"a run's write identity names the run configuration it executes; none was given for {registry_key!r} "
            "(req-grift-yield rule 1)"
        )
    return {"kind": kind, "plugin": plugin, "component": component, "configuration": str(configuration)}


def _describe(identity: dict[str, str | None]) -> str:
    name = identity.get("component") or identity.get("route")
    text = f"{identity['kind']} {identity['plugin']}:{name} (configuration {identity['configuration']})"
    return text + (f" for caller {identity['caller']}" if identity.get("caller") else "")


@contextlib.contextmanager
def run_write_scope(
    kind: str,
    registry_key: str,
    configuration: Any,
    *,
    caller: Any = None,
    stamp: Mapping[str, str] | None = None,
    stamp_dropped: Mapping[str, str] | None = None,
) -> Iterator[None]:
    """Batches opened inside this block are a CARES run's, identified by its component and configuration.

    Entered only by the CARES runner (``tap_cares``): around a collector's construction and run and
    the GRIFT import its context makes; around an action's lifecycle batch at kickoff and its run;
    and around a reception's GRIFT import. A test pins the callers, so a second writer cannot claim a
    run's identity unnoticed.

    Args:
        kind: The run kind, one of :data:`RUN_KINDS`.
        registry_key: ``<plugin slug>:<component name>`` for a collector or an action (the
            component's version is not part of its identity); ``<plugin>:<route label>`` for a
            reception.
        configuration: The entity id of the ``RunConfiguration`` the run executes. Required for a
            collector and an action. A reception's route may have none, and then it is recorded as
            ``None`` (owner ruling Q372).
        caller: A reception's caller, the request's user id. Required for a reception, refused for
            any other kind.
        stamp: The run's dimension stamp, dimension key to value, as the run's configuration
            revision sets it (req-grid-import-grift-run-stamp rule 1); ``{}`` says the run stamps
            nothing. ``None`` does not state it: the scope keeps the stamp it already holds, or
            holds none, and an import inside a scope that holds none stamps nothing. A scope that
            was not given the stamp may be given it once, by a nested entry for the same run.
        stamp_dropped: The keys the configuration stamped at its previous revision and does not
            stamp now, each with the value it had. Read only where ``stamp`` is stated; a nested
            entry that repeats the stamp already held keeps the dropped keys already held.

    Raises:
        ValueError: An unknown kind, a key that does not name both parts, a missing configuration
            or caller, a caller on a kind that has none, a stamp that is not dimension to non-empty
            text, or a scope for a different run or with a different stamp already held.
    """
    identity = _run_identity(kind, registry_key, configuration, caller)
    held = _checked_stamp(stamp)
    dropped = {key: value for key, value in (_checked_stamp(stamp_dropped) or {}).items() if key not in (held or {})}
    active = _RUN.get()
    if active is not None:
        # The scope already held is authoritative: the runner set it from the component node and the
        # configuration core started. Entering it again for the same run changes nothing; another
        # run's identity is refused, never recorded, because a recorded identity is not restamped.
        if active != identity:
            raise ValueError(
                f"a run write scope for {_describe(identity)} cannot be entered inside the scope of "
                f"{_describe(active)}: a run writes as the run core started (req-grift-yield rule 1)"
            )
        current = _STAMP.get()
        if held is None or held == current:
            yield
            return
        if current is not None:
            # One run has one stamp, from the configuration revision core started. A second,
            # different one is refused as another run's identity is.
            raise ValueError(
                f"the run write scope of {_describe(active)} already holds the dimension stamp {current}; "
                f"it cannot be entered again with {held} (req-grid-import-grift-run-stamp rule 1)"
            )
        stamp_token = _STAMP.set(held)
        dropped_token = _DROPPED.set(dropped)
        try:
            yield
        finally:
            _DROPPED.reset(dropped_token)
            _STAMP.reset(stamp_token)
        return
    token = _RUN.set(identity)
    stamp_token = _STAMP.set(held)
    dropped_token = _DROPPED.set(dropped if held is not None else None)
    try:
        yield
    finally:
        _DROPPED.reset(dropped_token)
        _STAMP.reset(stamp_token)
        _RUN.reset(token)


def run_stamp() -> dict[str, str]:
    """The dimension stamp of the run whose write scope is held: empty outside one, or when it stamps nothing.

    Read by the GRIFT importer, which merges it into every envelope a document writes
    (req-grid-import-grift-run-stamp rules 1 and 3). A copy: the scope's own map is never handed out.
    """
    return dict(_STAMP.get() or {})


def run_stamp_dropped() -> dict[str, str]:
    """The keys the held run's configuration no longer stamps, with the value each last had; empty outside a run."""
    return dict(_DROPPED.get() or {})


@contextlib.contextmanager
def outside_run_scope() -> Iterator[None]:
    """Write as the bound actor, not as the run whose scope is held, until the block exits.

    A run's record is written under the identity its lifecycle batch was opened with (owner ruling,
    tap#1173 step 2). A collector's and a reception's lifecycle batch is opened by core as the
    program actor, outside the run's scope, so the writes that keep that record (the job's declared
    scopes, its counts) step out of the scope even when the run's own code triggers them. The run's
    grid data is untouched: it lands in its own batches, under the run's identity. Not for an
    action, whose lifecycle batch is the run's own (Q371a).
    """
    token = _RUN.set(None)
    stamp_token = _STAMP.set(None)
    dropped_token = _DROPPED.set(None)
    try:
        yield
    finally:
        _DROPPED.reset(dropped_token)
        _STAMP.reset(stamp_token)
        _RUN.reset(token)


def resolve_write_identity(actor: Any) -> dict[str, str | None]:
    """The identity of the write opening a batch now: the CARES run, else the acting user, else none.

    Args:
        actor: The batch's resolved actor. ``None`` falls back to the bound caller context's user,
            and a write with neither has no identity.

    Returns:
        The identity to record on the batch.

    TAP-IMPLEMENTS: req-grift-yield@e0fad7025824/3fd8d32e2d92 (derivation) — the one place a write's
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


BATCH_IDENTITY_MISMATCH = "batch_identity_mismatch"


def may_join(recorded: Any, writer: Any) -> bool:
    """True when a writer of identity ``writer`` may land in a batch recorded as ``recorded``.

    A batch's write identity is fixed (req-grift-yield rule 1). A later write that joins it, or a
    force re-import that re-executes it, must resolve to the same identity. A write with no
    established identity joins only a batch opened with none, and a batch whose identity is unknown
    (``None``, recorded before identities existed) is joined by no write. Unlike
    :func:`same_source`, two ``{"kind": "none"}`` identities match here: joining is about the
    batch's fixed recording, not about ownership.
    """
    if not isinstance(recorded, dict) or not isinstance(writer, dict):
        return False
    return recorded == writer


def assert_may_join(batch: Any, actor: Any, *, how: str) -> None:
    """Refuse, with ``batch_identity_mismatch``, a write into ``batch`` by another identity.

    Args:
        batch: The existing ``Batch`` row being joined or re-executed.
        actor: The write's resolved actor, or ``None`` to use the bound caller context's.
        how: What the write is doing, for the message: ``"join"`` or ``"force re-import"``.

    Raises:
        tap_grid.exceptions.CodedServiceValidationError: The identities differ, naming the batch,
            its identity and the writer's. Nothing is written; the batch is never restamped.
    """
    recorded = getattr(batch, "write_identity", None)
    writer = resolve_write_identity(actor)
    from tap_grid.exceptions import CodedServiceValidationError

    if may_join(recorded, writer):
        return
    raise CodedServiceValidationError(
        BATCH_IDENTITY_MISMATCH,
        f"batch {batch.entity_id} was opened as {recorded if recorded is not None else 'an unknown identity'} "
        f"and a {how} by {writer} cannot land in it: a batch's write identity is fixed and never restamped "
        "(req-grift-yield rule 1)",
    )
