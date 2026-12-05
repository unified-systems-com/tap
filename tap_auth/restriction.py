"""The request-restriction scope and the bookkeeping marker (req-tap-cares-receiver-actor).

Two context variables of their own, separate from the caller context, that `tap_auth.policy`
reads on every check:

- **The request-restriction scope** (`RequestRestriction`). A receiver's gate binds it for a
  request: the receiver, the original authenticated caller, the receiver's `ROLE` (its key, and
  the capability set activation bound), the token's scopes when the authenticator reported
  them, the delegator and the client. While it is bound, every check passes only if all of
  these allow it::

      the named actor's present capabilities
      ∩ the original authenticated caller's present capabilities   (always)
      ∩ the delegator's present capabilities                      (when there is a delegator)
      ∩ the token's scopes                                         (when the authenticator reported them)
      ∩ (the ROLE's bound capability set ∩ its present one)

  "Present" is looked up live on every check, so a capability removed from the caller, the
  delegator or the role is refused at the next check, not at the next request or the next
  reload. Widening a role waits for a reload (the bound set); narrowing never does.

  Helpers rebuild `CallerContext` from an actor (the GRIFT importer does), so restrictions
  carried only on `CallerContext` would be dropped by the first such helper. Here they are
  not: nothing that builds or binds a `CallerContext`, `acting_as` included, touches this
  variable.

- **The bookkeeping marker** (`BookkeepingMarker`). Core's own bookkeeping (reconcile,
  activation, the health writer, the run mop-up) binds a receiver's program actor with the
  marker naming that receiver. Under it, policy allows that actor `cares.record_receptions`
  and nothing else, and the write backstop accepts its writes only where the own-rows
  predicate `tap_cares` registers with `tap_grid.write_guard` says they are that receiver's
  own rows.

**Who may bind them.** Only the binders below, both private. The receiver gate (for the scope)
and `tap_cares`' bookkeeping context manager (for the marker) are the only intended callers,
each resolving the receiver itself, so no plugin, command or task entry point chooses which
receiver it runs as. The module's public surface reads; it never sets. A test pins both: the
public names are the readers listed in ``__all__``, and no module outside the allowed callers
names a binder (`tap_auth/tests/test_restriction.py`).
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractUser

__all__ = [
    "BookkeepingMarker",
    "RequestRestriction",
    "bookkeeping_for",
    "current_bookkeeping",
    "current_restriction",
]


@dataclass(frozen=True)
class RequestRestriction:
    """What a request through a receiver may never exceed.

    Attributes:
        receiver: The receiver's registry key.
        caller: The original authenticated caller: the TAP user the authenticator reported
            (the delegated agent actor, for a token call), or the receiver's actor for a
            caller that is not a TAP user. Its present capabilities always bound the request,
            delegator or not (owner ruling 2026-12-04, Q41).
        role: The key of the receiver's `ROLE`, which names its protected group. The role's
            present capabilities are that group's permissions, read live.
        role_bound: The role's capability set as activation bound it. A grant added to the
            role after activation stays out until reload.
        scopes: The token's scopes when the authenticator reported them; None when it
            reported none (an empty set is a token that grants nothing).
        delegator: The human a delegated actor acts for, or None. Read live on every check.
        client: The OAuth client (or other client identity) the authenticator reported, for
            records and denial logs; it grants and restricts nothing itself.
    """

    receiver: str
    caller: AbstractUser
    role: str
    role_bound: frozenset[str]
    scopes: frozenset[str] | None = None
    delegator: AbstractUser | None = None
    client: str | None = None


@dataclass(frozen=True)
class BookkeepingMarker:
    """Core's bookkeeping, running as one receiver's program actor.

    Attributes:
        receiver: The receiver whose own rows the bookkeeping writes.
        actor: That receiver's program actor. The marker changes nothing for any other actor.
    """

    receiver: str
    actor: AbstractUser


_restriction: contextvars.ContextVar[RequestRestriction | None] = contextvars.ContextVar(
    "tap_auth_request_restriction",
    default=None,
)

_bookkeeping: contextvars.ContextVar[BookkeepingMarker | None] = contextvars.ContextVar(
    "tap_auth_bookkeeping_marker",
    default=None,
)


def current_restriction() -> RequestRestriction | None:
    """The request-restriction scope bound around the current code, or None."""
    return _restriction.get()


def current_bookkeeping() -> BookkeepingMarker | None:
    """The bookkeeping marker bound around the current code, or None."""
    return _bookkeeping.get()


def bookkeeping_for(user: Any) -> BookkeepingMarker | None:
    """The bound bookkeeping marker if it names ``user`` as its actor, else None.

    Matched on primary key, so a re-fetched instance of the same actor matches.
    """
    marker = _bookkeeping.get()
    if marker is None or user is None:
        return None
    if getattr(marker.actor, "pk", None) is None or marker.actor.pk != getattr(user, "pk", None):
        return None
    return marker


@contextlib.contextmanager
def _bind_request_restriction(restriction: RequestRestriction) -> Iterator[None]:
    """Bind ``restriction`` for the block. For the receiver gate alone.

    The gate resolves the receiver from the request's own path against its per-request
    serving snapshot; nothing else may call this. Nesting is refused: a request is through one
    receiver, and a second bind inside it could only be an attempt to replace the first.
    """
    if _restriction.get() is not None:
        raise RuntimeError("a request-restriction scope is already bound; it cannot be replaced or nested")
    token = _restriction.set(restriction)
    try:
        yield
    finally:
        _restriction.reset(token)


@contextlib.contextmanager
def _bind_bookkeeping(marker: BookkeepingMarker) -> Iterator[None]:
    """Bind the bookkeeping ``marker`` for the block. For `tap_cares`' bookkeeping alone.

    That context manager resolves the receiver and its actor itself; no plugin, command or task
    entry point passes either.
    """
    if _bookkeeping.get() is not None:
        raise RuntimeError("a bookkeeping marker is already bound; it cannot be replaced or nested")
    token = _bookkeeping.set(marker)
    try:
        yield
    finally:
        _bookkeeping.reset(token)
