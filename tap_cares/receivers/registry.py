"""The receiver registry: registration, path lookup and the on-grid ``Receiver`` node
(req-tap-cares-receiver-shape, req-tap-cares-receiver-class, req-tap-cares-receiver-node).

The registry is the receivers' own (owner note 2026-12-04): ``register_receiver`` writes only here,
and the collector, emitter and action registries list no receiver. Registration is the read-only
half of dual existence, called from ``AppConfig.ready()``; ``reconcile_receiver_nodes()`` is the
sole writer of ``Receiver`` rows.

No code here names a protocol. A receiver whose protocol handler mounts on the web service
(``LISTEN.mechanism == web_service``) has a path, read from its ``PROTOCOL_CONFIG["path"]``; that
path is reserved while the receiver is registered, and routed only while it is serving
(``tap_cares.receivers.gate``).
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured

from tap.registry import ScopedRegistry
from tap_cares.receivers.authenticators import authenticator_name, authenticator_problem
from tap_cares.receivers.base import NO_REQUIRED_SETTINGS, NO_SERVED_CODE, ReceiverBase
from tap_cares.receivers.protocols import (
    LABEL_PATTERN,
    LISTEN_WEB_SERVICE,
    UnknownProtocolError,
    get_protocol_handler,
    protocol_config_errors,
)

#: The capability the reception bookkeeping is authorized for at its top (req-tap-cares-receiver-actor).
RECORD_RECEPTIONS: Final = "cares.record_receptions"


def _validate_token(value: str) -> None:
    from tap_cares.registry import _validate_collector_token

    _validate_collector_token(value)


@dataclass(frozen=True)
class ReceiverRegistration:
    """One registered receiver: its qualified key, class, node descriptor and derived path."""

    key: str
    cls: type[ReceiverBase]
    scope: str
    name: str
    description: str
    path: str | None

    @property
    def protocol(self) -> str:
        return self.cls.PROTOCOL

    @property
    def protocol_config(self) -> dict[str, Any]:
        return self.cls.PROTOCOL_CONFIG

    @property
    def authenticator(self) -> str:
        return authenticator_name(self.cls.AUTHENTICATOR)


receiver_registry: ScopedRegistry[ReceiverRegistration] = ScopedRegistry(
    "receiver",
    validate_key=_validate_token,
    validate_scope=_validate_token,
    title="Receiver Registry",
    description="Scoped registry of registered tap_cares receivers (req-tap-cares-receiver-node).",
)


# ---------------------------------------------------------------------------
# The class contract (req-tap-cares-receiver-class)
# ---------------------------------------------------------------------------


def _declared_choice(cls: type, method: str, marker_attr: str, marker: Any, label: str) -> list[str]:
    """One "exactly one of" choice: a classmethod ``method`` or ``marker_attr = marker``."""
    implemented = hasattr(cls, method)
    declared_none = getattr(cls, marker_attr, None) is marker
    if implemented and declared_none:
        return [f"it implements {method} and also declares {marker_attr} = {marker!r}; choose one"]
    if not implemented and not declared_none:
        return [f"it neither implements {method}(cls, ...) nor declares {marker_attr} = {marker!r} ({label})"]
    if implemented and not isinstance(inspect.getattr_static(cls, method), classmethod):
        return [f"{method} must be a classmethod"]
    return []


def receiver_declaration(cls: type) -> Any:
    """The receiver's configuration declaration (``tap_cares.run_configuration.Declaration``).

    ``check_declaration`` also asks for the overlap declarations, which a receiver does not make (a
    concurrency limit is Backlog), so it is run on a view of the class that supplies them. Raises
    ``ConfigurationDeclarationError`` as ``check_declaration`` does.
    """
    from tap_cares.run_configuration import check_declaration

    view = type(
        cls.__name__,
        (cls,),
        {"OVERLAP_WITHIN_CONFIGURATION": False, "OVERLAP_ACROSS_CONFIGURATIONS": False, "__module__": cls.__module__},
    )
    return check_declaration(view)


def _configuration_problems(cls: type) -> list[str]:
    """The configuration choice under req-tap-cares-runconfig-schema, unchanged."""
    from tap_cares.run_configuration import ConfigurationDeclarationError

    try:
        receiver_declaration(cls)
    except ConfigurationDeclarationError as exc:
        return [str(exc)]
    return []


def _labels_problems(labels: Any) -> list[str]:
    if not isinstance(labels, frozenset):
        return ["LABELS must be a frozenset of labels (an empty one is a valid declaration)"]
    bad = sorted(repr(label) for label in labels if not (isinstance(label, str) and LABEL_PATTERN.fullmatch(label)))
    return [f"LABELS entries do not match the label pattern {LABEL_PATTERN.pattern}: {bad}"] if bad else []


def _role_problem(role: Any) -> str:
    from tap_auth import roles

    if not isinstance(role, str) or role not in roles.ROLES:
        return f"ROLE {role!r} is not a role in tap_auth.roles.json"
    if role not in roles.PROGRAM_ASSIGNABLE_ROLES:
        return f"ROLE {role!r} is not assignable to programs"
    return ""


def receiver_class_problems(cls: Any) -> list[str]:
    """Every reason registration refuses ``cls`` as a receiver, all at once (req-tap-cares-receiver-class-1..4).

    TAP-IMPLEMENTS: req-tap-cares-receiver-class@59898dce7619/25d1553b4b0d (enforcement) — every declaration of the receiver
        class contract checked at registration, each missing or doubled choice named.
    """
    from tap_cares.emitters.base import NO_SELF_TEST
    from tap_cares.run_configuration import NO_SECRETS

    if not (isinstance(cls, type) and issubclass(cls, ReceiverBase)):
        return [f"{cls!r} must be a subclass of ReceiverBase"]
    problems: list[str] = []
    if inspect.isabstract(cls):
        problems.append("it is abstract (handle is not implemented); a receiver implements handle(self, ctx)")
    else:
        handle = inspect.getattr_static(cls, "handle", None)
        if not inspect.isfunction(handle):
            problems.append(f"handle is {handle!r}; it must be a method handle(self, ctx)")
        elif inspect.iscoroutinefunction(handle) or inspect.isgeneratorfunction(handle):
            problems.append("handle is async or a generator; core calls handle(self, ctx) directly")

    missing = [
        attr
        for attr in ("RECEIVER_VERSION", "PROTOCOL", "PROTOCOL_CONFIG", "AUTHENTICATOR", "ROLE", "LABELS")
        if not hasattr(cls, attr)
    ]
    if "RECEIVER_VERSION" not in cls.__dict__ and "RECEIVER_VERSION" not in missing:
        missing.insert(0, "RECEIVER_VERSION")
    if missing:
        problems.append(f"missing declarations: {missing}")

    if "RECEIVER_VERSION" in cls.__dict__:
        own = cls.__dict__["RECEIVER_VERSION"]
        if type(own) is not int or own < 1:
            problems.append(f"RECEIVER_VERSION is {own!r}; it must be an integer of 1 or more")

    if hasattr(cls, "PROTOCOL"):
        try:
            get_protocol_handler(cls.PROTOCOL)
        except UnknownProtocolError:
            problems.append(f"PROTOCOL {cls.PROTOCOL!r} names no registered protocol handler")
        else:
            if hasattr(cls, "PROTOCOL_CONFIG"):
                errors = protocol_config_errors(cls.PROTOCOL, cls.PROTOCOL_CONFIG)
                if errors:
                    problems.append(f"PROTOCOL_CONFIG fails the {cls.PROTOCOL!r} handler's schema: {errors}")

    if hasattr(cls, "AUTHENTICATOR"):
        problem = authenticator_problem(cls.AUTHENTICATOR)
        if problem:
            problems.append(problem)
    if hasattr(cls, "ROLE"):
        problem = _role_problem(cls.ROLE)
        if problem:
            problems.append(problem)
    if hasattr(cls, "LABELS"):
        problems += _labels_problems(cls.LABELS)

    problems += _configuration_problems(cls)

    has_kinds, has_none = hasattr(cls, "SECRET_KINDS"), getattr(cls, "SECRETS", None) is NO_SECRETS
    if has_kinds and has_none:
        problems.append("it declares both SECRET_KINDS and SECRETS = NO_SECRETS; choose one")
    elif not has_kinds and not has_none:
        problems.append("it declares neither SECRET_KINDS nor SECRETS = NO_SECRETS; nothing is inferred from silence")
    elif has_kinds and not (isinstance(kinds := getattr(cls, "SECRET_KINDS"), dict) and kinds):
        problems.append("SECRET_KINDS must be a non-empty mapping; a receiver with none declares SECRETS = NO_SECRETS")

    problems += _declared_choice(cls, "self_test", "SELF_TEST", NO_SELF_TEST, "the self-test choice")
    problems += _declared_choice(
        cls, "required_settings", "REQUIRED_SETTINGS", NO_REQUIRED_SETTINGS, "the required-settings choice"
    )
    problems += _declared_choice(cls, "served_code", "SERVED_CODE", NO_SERVED_CODE, "the served-code choice")

    # A receiver declares no deadline and no overlap: a request is bounded by the serving layer's
    # worker timeout, and both limits are Backlog (req-tap-cares-receiver-class).
    stray = [a for a in ("DEADLINE", "OVERLAP_WITHIN_CONFIGURATION", "OVERLAP_ACROSS_CONFIGURATIONS") if hasattr(cls, a)]
    if stray:
        problems.append(f"it declares {stray}; a receiver declares no deadline and no overlap in this version")
    return problems


def _path_of(cls: type[ReceiverBase]) -> str | None:
    """The receiver's path when its handler mounts on the web service, else None."""
    handler = get_protocol_handler(cls.PROTOCOL).cls
    if handler.LISTEN.mechanism != LISTEN_WEB_SERVICE:
        return None
    return str(cls.PROTOCOL_CONFIG["path"])


def _overlaps(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix.rstrip("/") + "/") or prefix.startswith(path.rstrip("/") + "/")


def _app_reserved_prefixes() -> list[str]:
    """The reserved prefixes every app and the project declare, without the receivers' own."""
    from tap_web.reserved import get_reserved_url_prefixes

    own = set(registered_receiver_paths())
    return [p for p in get_reserved_url_prefixes() if p not in own]


def register_receiver(key: str, cls: type[ReceiverBase], *, scope: str, name: str, description: str) -> None:
    """Register a receiver, from ``AppConfig.ready()``: the read-only half of dual existence.

    Writes no grid node. Refuses, naming every problem at once, a class ``receiver_class_problems``
    rejects, an empty name, a key another component kind or receiver holds, and a path that equals
    or is under another receiver's path or any reserved prefix (req-tap-cares-receiver-node-4). A
    receiver class is registered under one key only, because its path is its own.

    TAP-IMPLEMENTS: req-tap-cares-receiver-node@c4c3cb79d2b9/1ff500d908ca (enforcement) — the one way a receiver enters the
        receiver registry: validated, path-checked, and writing nothing to the grid.
    """
    from tap_cares.registry import kinds_holding

    problems = receiver_class_problems(cls)
    if not isinstance(name, str) or not name.strip():
        problems.append("name must be a non-empty string")
    if not isinstance(description, str):
        problems.append("description must be a string")
    qualified = f"{scope}:{key}"
    held_by = kinds_holding(qualified, besides="receiver")
    if held_by:
        problems.append(f"the key is already registered as {' and '.join(held_by)}; a registry key names one component")
    if receiver_registry.get_optional(qualified) is not None:
        problems.append("the key is already registered as a receiver")
    path: str | None = None
    if not problems:
        others = [r for r in _registrations() if r.cls is cls]
        if others:
            problems.append(f"the class is already registered as {others[0].key}; a receiver is registered under one key")
        path = _path_of(cls)
        if path is not None:
            for other in _registrations():
                if other.path is not None and _overlaps(path, other.path):
                    problems.append(f"path {path!r} collides with receiver {other.key}'s path {other.path!r}")
            for prefix in _app_reserved_prefixes():
                if _overlaps(path, prefix):
                    problems.append(f"path {path!r} collides with the reserved prefix {prefix!r}")
    if problems:
        raise ImproperlyConfigured(f"register_receiver {qualified}: " + "; ".join(problems))
    receiver_registry.register(
        key,
        ReceiverRegistration(key=qualified, cls=cls, scope=scope, name=name, description=description, path=path),
        scope=scope,
    )


def _registrations() -> list[ReceiverRegistration]:
    return [receiver_registry.get(k) for k in receiver_registry.keys()]


def get_receiver(receiver_key: str) -> ReceiverRegistration:
    """The registration under ``scope:key``."""
    registration = receiver_registry.get_optional(receiver_key)
    if registration is None:
        raise LookupError(f"no receiver registered as {receiver_key!r}; registered: {receiver_registry.keys()}")
    return registration


def receiver_for_path(path: str) -> ReceiverRegistration | None:
    """The registered receiver that owns ``path`` (its own path or below it), serving or not."""
    for registration in _registrations():
        own = registration.path
        if own is not None and (path == own or path.startswith(own + "/")):
            return registration
    return None


def registered_receiver_paths() -> list[str]:
    """The path of every registered receiver, serving or not (req-tap-cares-receiver-node-3)."""
    return sorted(r.path for r in _registrations() if r.path is not None)


class RegisteredReceiverPaths:
    """``TapCaresConfig.reserved_url_prefixes``: the registered receivers' paths, read when iterated.

    Receivers register in ``ready()``, after settings are loaded, so the reservation cannot be a value
    fixed at import; ``tap_web.reserved.get_reserved_url_prefixes`` iterates this at the time it asks.
    """

    def __iter__(self) -> Iterator[str]:
        return iter(registered_receiver_paths())

    def __repr__(self) -> str:
        return f"RegisteredReceiverPaths({registered_receiver_paths()!r})"


# ---------------------------------------------------------------------------
# The Receiver node (req-tap-cares-receiver-node)
# ---------------------------------------------------------------------------


def reconcile_receiver_nodes() -> dict[str, int]:
    """Converge the grid's ``Receiver`` nodes on the registered receivers, in one batch.

    The sole writer of ``Receiver`` rows. Core's own bookkeeping, so it runs as the shared receiver
    actor (``tap_cares.receiver``), authorized once at its top for ``cares.record_receptions``
    (req-tap-cares-receiver-actor), on the trusted-internal batch path. A missing row is created with
    a minted id; a drifted name, description, protocol, protocol configuration, authenticator, role
    or version is patched; ``receiver_registry`` is identity and never patched. Idempotent. Never
    retires a row.

    TAP-IMPLEMENTS: req-tap-cares-receiver-node@c4c3cb79d2b9/5306a1808627 (derivation) — the sole writer of Receiver rows,
        converged from the registry as the shared receiver actor.
    """
    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.enforcement import authorized
    from tap_cares.models import Receiver
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    summary = {"created": 0, "updated": 0, "unchanged": 0}
    registered = receiver_registry.keys()
    if not registered:
        return summary
    actor = get_builtin_actor(RECEIVER)
    caller = CallerContext(user=actor)
    with (
        acting_as(actor),
        authorized(caller, RECORD_RECEPTIONS, operation="tap_cares.receiver.reconcile"),
    ):
        existing: dict[str, Any] = {
            r.receiver_registry: r  # type: ignore[attr-defined]  # django-stubs: BaseModel manager
            for r in list(Receiver.objects.filter(receiver_registry__in=registered))
        }
        ops: list[WriteOperation] = []
        for qualified_key in registered:
            registration = receiver_registry.get(qualified_key)
            cls = registration.cls
            desired: dict[str, object] = {
                "name": registration.name,
                "description": registration.description,
                "protocol": cls.PROTOCOL,
                "protocol_config": dict(cls.PROTOCOL_CONFIG),
                "authenticator": registration.authenticator,
                "role": cls.ROLE,
                "receiver_version": cls.__dict__["RECEIVER_VERSION"],
                "actor_username": actor.username,
            }
            row = existing.get(qualified_key)
            if row is None:
                ops.append(
                    WriteOperation(
                        verb="create_node",
                        type_slug="receiver",
                        payload={**desired, "receiver_registry": qualified_key},
                        entity_id=uuid.uuid7(),
                    )
                )
                summary["created"] += 1
                continue
            drift = {k: v for k, v in desired.items() if getattr(row, k) != v}
            if drift:
                ops.append(WriteOperation(verb="patch_node", target=row.entity_id, payload=drift))
                summary["updated"] += 1
            else:
                summary["unchanged"] += 1
        if not ops:
            _observe_health()
            return summary
        labelled = replace(
            caller,
            batch_name="Reconcile receiver nodes",
            batch_description=(
                f"Converge the grid's Receiver nodes on the registered receivers: "
                f"{summary['created']} created, {summary['updated']} updated."
            ),
        )
        result = write_batch(  # TAP-AUTHZ-COV: authorized above for cares.record_receptions as the receiver actor; grid.write re-checked at the write backstop
            ops,
            caller_context=labelled,
            _internal_only_bypass=True,
        )
    if not result.success:
        failed = [(r.operation, [(e.code, e.message) for e in r.errors]) for r in result.results if not r.success]
        raise ImproperlyConfigured(
            f"reconcile_receiver_nodes: batch of {len(ops)} op(s) failed "
            f"(batch errors={[(e.code, e.message) for e in result.errors]}; op errors={failed})"
        )
    _observe_health()
    return summary


def _observe_health() -> None:
    """At reconcile, each registered receiver's observed health, written when it changed (req-tap-cares-receiver-activation)."""
    from tap_cares.receivers.activation import refresh_health_quietly

    for qualified_key in receiver_registry.keys():
        refresh_health_quietly(receiver_registry.get(qualified_key))
