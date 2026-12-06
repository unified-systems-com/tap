"""Whether a receiver is serving, taken once per request (req-tap-cares-receiver-gate, "One serving decision per request").

A receiver is *serving* when its desired state is ``active`` and its binding is not stale
(req-tap-cares-receiver-node). The gate asks :func:`resolve_serving` once, at step 1, and every later
step of that request reads the :class:`ServingSnapshot` it returns, never the registry again: the
receiver route's resolver, the login-wall exemption, the CSRF branch, the limits and the config.

**The seam for activation.** Activation, reload and health (``activate_receiver``,
req-tap-cares-receiver-activation) are not built yet, so in this version nothing serves: the one
resolver, :func:`_nothing_serves`, answers every receiver ``inactive``. That is the closed default a
receiver installs with (Goal 1). The activation build replaces ``_RESOLVER``'s body with the read of
the receiver's run configuration (its desired state, its bound revision at ``activated_history_id``,
the bound limits and the staleness check); nothing else in the gate changes. Tests stand a receiver
up as serving by replacing ``_RESOLVER`` (``tap_cares.tests.receiver_kit.serving``); no production
code path can.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from tap_cares.receivers.base import ReceiverConfig
    from tap_cares.receivers.registry import ReceiverRegistration

#: Why a receiver is not serving (the finished record's reason with outcome ``inactive``).
REASON_INACTIVE: Final = "inactive"
REASON_STALE: Final = "stale"


@dataclass(frozen=True)
class ServingSnapshot:
    """One request's serving decision and binding, taken at gate step 1.

    ``limits`` and ``config`` are the bound revision's; ``binding`` carries what activation bound
    (revision, dependency values, served-code digest) for the record. A snapshot that is not serving
    carries no limits and no config: nothing of the request is read for it.
    """

    receiver_key: str
    serving: bool
    reason: str
    limits: Mapping[str, Any] = field(default_factory=dict)
    config: ReceiverConfig | None = None
    binding: Mapping[str, Any] = field(default_factory=dict)
    # Set by `resolve_serving` from the registration: the receiver authenticates by the login
    # session (`tap_auth.session`), so it keeps the login wall and CSRF (Q45).
    session_authenticator: bool = False
    # Set by `resolve_serving` from the registration: the receiver's own path, so the route matches
    # against the snapshot and never rereads the registry (req-tap-cares-receiver-gate-10).
    path: str | None = None

    @property
    def login_exempt(self) -> bool:
        """Exempt from the login wall: serving, and not a session receiver (req-tap-cares-receiver-node)."""
        return self.serving and not self.session_authenticator

    def __post_init__(self) -> None:
        if self.serving and self.reason:
            raise ValueError("a serving snapshot carries no reason")
        if not self.serving and self.reason not in (REASON_INACTIVE, REASON_STALE):
            raise ValueError(f"a snapshot that is not serving says why: {REASON_INACTIVE!r} or {REASON_STALE!r}")


def _nothing_serves(registration: ReceiverRegistration) -> ServingSnapshot:
    """This version's resolver: no receiver is active until activation is built (installs inactive)."""
    return ServingSnapshot(receiver_key=registration.key, serving=False, reason=REASON_INACTIVE)


#: The one resolver. Replaced by the activation build; replaced in tests by ``receiver_kit.serving``.
_RESOLVER: Callable[[ReceiverRegistration], ServingSnapshot] = _nothing_serves


def resolve_serving(registration: ReceiverRegistration) -> ServingSnapshot:
    """The serving decision for one request, taken once (gate step 1)."""
    from dataclasses import replace

    from tap_cares.receivers.authenticators import is_session

    snapshot = _RESOLVER(registration)
    if snapshot.receiver_key != registration.key:
        raise ValueError(f"the serving resolver answered for {snapshot.receiver_key!r}, not {registration.key!r}")
    return replace(
        snapshot, session_authenticator=is_session(registration.cls.AUTHENTICATOR), path=registration.path
    )


#: The snapshot of the request in flight on this thread, for the route and the login wall, which are
#: not handed the request's gate state any other way. Set by the gate for exactly one request.
CURRENT_SNAPSHOT: ContextVar[ServingSnapshot | None] = ContextVar("tap_cares_reception_snapshot", default=None)


def snapshot_of(request: Any) -> ServingSnapshot | None:
    """The snapshot the gate attached to ``request``, or None for a path no receiver owns."""
    return getattr(request, "tap_reception_snapshot", None)
