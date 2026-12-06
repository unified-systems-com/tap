"""Whether a receiver is serving, taken once per request (req-tap-cares-receiver-gate, "One serving decision per request").

A receiver is *serving* when its run configuration's desired state is ``active`` and its binding is
not stale (req-tap-cares-receiver-node, req-tap-cares-receiver-activation). The gate asks
:func:`resolve_serving` once, at step 1, and every later step of that request reads the
:class:`ServingSnapshot` it returns, never the registry again: the receiver route's resolver, the
login-wall exemption, the CSRF branch, the limits and the config.

The decision reads the receiver's one run configuration. The binding ``activate_receiver`` wrote
(``tap_cares.services.reception``) names a history row, ``activated_history_id``; the snapshot's
limits and ``ReceiverConfig`` come from that row, never from the latest one, so an edit made since
is staged until reload (req-tap-cares-receiver-activation-7). The binding is stale, and the receiver
not serving, when the receiver's ``RECEIVER_VERSION``, its source hash or its served-code digest
differs from the bound one, or the bound row cannot be read (``-3``, ``-8``); the first request
that meets a stale binding writes the receiver's health ``failed`` / ``activation_stale``.

There is no test seam: a test makes a receiver serve by activating it through the one writer
(``tap_cares.tests.receiver_kit.serving``).
"""

from __future__ import annotations

from collections.abc import Mapping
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


#: The ``ReceiverConfig`` of each receiver's current binding, built once per binding, not per
#: request (req-tap-cares-receiver-class): receiver key -> (binding, config). One entry per receiver.
_BOUND_CONFIGS: dict[str, tuple[tuple[Any, ...], ReceiverConfig]] = {}


def serving_state(registration: ReceiverRegistration) -> ServingSnapshot:
    """The receiver's serving decision from its run configuration and binding, with no side effect.

    TAP-IMPLEMENTS: req-tap-cares-receiver-activation@e58668a79a6e/7648bd59d3ac (derivation) — serving is the desired state
        active with a binding that is not stale, served from the bound history row, never the latest.
    """
    from tap_cares.models import RunConfigurationDesiredState
    from tap_cares.receivers import activation

    key = registration.key
    inactive = ServingSnapshot(receiver_key=key, serving=False, reason=REASON_INACTIVE)
    receiver = activation.receiver_node(key)
    configuration = activation.configuration_of(receiver) if receiver is not None else None
    if receiver is None or configuration is None or configuration.desired_state != RunConfigurationDesiredState.ACTIVE:
        return inactive
    stale = ServingSnapshot(receiver_key=key, serving=False, reason=REASON_STALE)
    history_id = configuration.activated_history_id
    row = activation.history_row(configuration.entity_id, history_id) if history_id is not None else None
    if history_id is None or row is None:
        return stale  # nothing can show the bound revision still stands: fail closed
    binding_key = (
        configuration.entity_id,
        history_id,
        configuration.activated_version,
        configuration.activated_secret_ref,
    )
    cached = _BOUND_CONFIGS.get(key)
    if cached is not None and cached[0] == binding_key:
        config = cached[1]
    else:
        config = activation.build_config(
            receiver,
            configuration,
            {**row, "secret_ref": configuration.activated_secret_ref},
            history_id,
            configuration.activated_version,
        )
        _BOUND_CONFIGS[key] = (binding_key, config)
    try:
        code = activation.current_code(registration, config)
    except Exception:
        return stale  # the served code cannot be named: nothing shows it is the bound code
    if (
        not code.source_hash
        or code.receiver_version != configuration.activated_receiver_version
        or code.source_hash != configuration.activated_source_hash
        or code.tools_digest != configuration.activated_tools_digest
    ):
        return stale
    return ServingSnapshot(
        receiver_key=key,
        serving=True,
        reason="",
        limits=dict(row.get("receiver_limits") or {}),
        config=config,
        binding={
            "run_configuration_id": str(configuration.entity_id),
            "history_id": history_id,
            "version": configuration.activated_version,
            "dependencies": dict(configuration.activated_dependencies or {}),
            "dependencies_digest": configuration.activated_dependencies_digest,
            "tools_digest": configuration.activated_tools_digest,
        },
    )


def resolve_serving(registration: ReceiverRegistration) -> ServingSnapshot:
    """The serving decision for one request, taken once (gate step 1).

    The first request that meets a stale binding writes the receiver's health ``failed`` /
    ``activation_stale``, as the shared receiver actor, when it does not say so already; a failure of
    that write is logged and does not change the decision.
    """
    from dataclasses import replace

    from tap_cares.receivers.authenticators import is_session

    snapshot = serving_state(registration)
    if snapshot.receiver_key != registration.key:
        raise ValueError(f"the serving decision answered for {snapshot.receiver_key!r}, not {registration.key!r}")
    if snapshot.reason == REASON_STALE:
        _note_stale(registration)
    return replace(snapshot, session_authenticator=is_session(registration.cls.AUTHENTICATOR), path=registration.path)


def _note_stale(registration: ReceiverRegistration) -> None:
    from tap_cares.receivers import activation

    receiver = activation.receiver_node(registration.key)
    if receiver is not None and receiver.health_reason == activation.REASON_ACTIVATION_STALE:
        return
    activation.refresh_health_quietly(registration, stale=True)


#: The snapshot of the request in flight on this thread, for the route and the login wall, which are
#: not handed the request's gate state any other way. Set by the gate for exactly one request.
CURRENT_SNAPSHOT: ContextVar[ServingSnapshot | None] = ContextVar("tap_cares_reception_snapshot", default=None)


def snapshot_of(request: Any) -> ServingSnapshot | None:
    """The snapshot the gate attached to ``request``, or None for a path no receiver owns."""
    return getattr(request, "tap_reception_snapshot", None)
