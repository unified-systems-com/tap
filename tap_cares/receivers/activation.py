"""Activation and health, below the gate (req-tap-cares-receiver-activation).

Activation is modelled on emitter arming (`req-tap-cares-runconfig-emitter-arming`, Q23b): the one
writer is ``tap_cares.services.reception`` (``activate_receiver`` / ``deactivate_receiver`` /
``reload_receiver``), gated by ``cares.activate_receivers``, each write on an audit batch of its own.
This module holds what that writer, the serving resolver and the health writer share:

- the receiver's one run configuration and the history row its activation bound (the gate serves
  that row, never the latest, ``-7``);
- the code identity the binding is checked against: ``RECEIVER_VERSION``, the class's source hash,
  and the served-code digest over the protocol handler's code identity and every piece
  ``served_code`` names (``-3``, ``-8``). The hashes of loaded code (the receiver class's package
  and the handler's) are computed once per process: the code a process serves is the code it
  loaded, and a deploy that changes it starts a new process. ``served_code`` itself is called on
  every decision, since what it names may be read from the grid;
- the required settings and their digest, and the limits under the handler's limits schema;
- the observed health, written by core only, as the shared receiver actor, on change (``-5``).

Nothing here authorizes an operator: the writer does that once at its top. Nothing here runs as an
actor during a request's serving decision but the health write on a stale binding, which is core's
own bookkeeping (``req-tap-cares-receiver-actor``).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from tap_cares.models import Receiver, RunConfiguration
    from tap_cares.receivers.base import ReceiverConfig
    from tap_cares.receivers.registry import ReceiverRegistration

logger = logging.getLogger(__name__)

#: The fields of a configuration revision the binding holds the receiver to. A later history row that
#: differs from the bound one in any of them is a staged change, named in ``pending_changes``. The
#: activation fields are not among them, so an activation's own history row stages nothing.
REVISION_FIELDS: Final = (
    "name",
    "description",
    "configurability",
    "settings",
    "schema_id",
    "schema_version",
    "secret_ref",
    "seeded_by",
    "receiver_limits",
)

#: Health reasons (an open list with conventions).
REASON_ACTIVATION_STALE: Final = "activation_stale"
REASON_NO_CONFIGURATION: Final = "no_configuration"
REASON_LIMITS_UNSET: Final = "limits_unset"
REASON_REQUIRED_SETTING_UNSET: Final = "required_setting_unset"
REASON_AUTHENTICATOR_UNRESOLVED: Final = "authenticator_unresolved"
#: An active binding whose envelope does not resolve (revoked, or not loaded): its requests answer 500.
REASON_ENVELOPE_UNRESOLVED: Final = "envelope_unresolved"
#: An active binding whose envelope resolves to a kind the receiver does not declare, or whose data
#: fails that kind's schema (req-tap-cares-runconfig-credential-2): it does not serve.
REASON_ENVELOPE_KIND_MISMATCH: Final = "envelope_kind_mismatch"
#: The health reasons that a later successful serving decision clears: each is a judgement of the
#: present (the code, the envelope), not an operator's setting, so it is written back when it passes.
TRANSIENT_REASONS: Final = frozenset({"activation_stale", "envelope_unresolved", "envelope_kind_mismatch"})
#: The prefix of a health reason that comes from the last self-test: ``self_test_<status>``.
SELF_TEST_REASON_PREFIX: Final = "self_test_"

#: A staged change of a declared required setting, as ``pending_changes`` names it.
STAGED_REQUIRED_SETTINGS: Final = "required_settings"


# ---------------------------------------------------------------------------
# The configuration and its bound revision
# ---------------------------------------------------------------------------


def receiver_node(receiver_key: str) -> Receiver | None:
    from tap_cares.models import Receiver

    return cast("Receiver | None", Receiver.objects.filter(receiver_registry=receiver_key).first())


def configuration_of(receiver: Receiver) -> RunConfiguration | None:
    """The receiver's one live run configuration, or None when it has none, or (refused at write) several."""
    from tap_cares.models import RunConfiguration
    from tap_grid.models import Edge

    ids = Edge.objects.filter(  # type: ignore[misc]  # django-stubs: BaseModel manager
        to_entity_id=receiver.entity_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
    ).values("from_entity_id")
    found = list(RunConfiguration.objects.filter(entity_id__in=ids)[:2])
    return cast("RunConfiguration", found[0]) if len(found) == 1 else None


def history_row(config_id: uuid.UUID, history_id: int) -> dict[str, Any] | None:
    """The configuration's revision at ``history_id``: its revision fields, or None when there is none."""
    from tap_cares.models import RunConfiguration

    return cast(
        "dict[str, Any] | None",
        RunConfiguration.history.model.objects.filter(entity_id=config_id, history_id=history_id)
        .values(*REVISION_FIELDS)
        .first(),
    )


def latest_history_id(config_id: uuid.UUID) -> int | None:
    """The configuration's latest history row: the prior-row rule arming uses (``armed_history_id``)."""
    from tap_cares.models import RunConfiguration

    return cast(
        "int | None",
        RunConfiguration.history.model.objects.filter(entity_id=config_id)
        .order_by("-history_id")
        .values_list("history_id", flat=True)
        .first(),
    )


def staged_changes(configuration: RunConfiguration, registration: ReceiverRegistration) -> list[str]:
    """What differs from the binding and waits for reload: revision fields, and the required settings.

    Empty for a configuration with no binding. A bound revision that cannot be found stages nothing
    here: it makes the binding stale instead (``serving_state``).
    """
    if configuration.activated_history_id is None:
        return []
    bound = history_row(configuration.entity_id, configuration.activated_history_id)
    latest_id = latest_history_id(configuration.entity_id)
    changes: list[str] = []
    if bound is not None and latest_id is not None:
        latest = history_row(configuration.entity_id, latest_id) or {}
        changes = [name for name in REVISION_FIELDS if latest.get(name) != bound.get(name)]
    values, _unset = required_settings(registration.cls)
    if dependencies_digest(values) != configuration.activated_dependencies_digest:
        changes.append(STAGED_REQUIRED_SETTINGS)
    return changes


# ---------------------------------------------------------------------------
# Limits and required settings
# ---------------------------------------------------------------------------


def limits_problems(receiver_key: str, limits: Any, *, require_all: bool) -> list[tuple[str, str]]:
    """Why ``limits`` fails the receiver's protocol handler's limits schema, as ``(path, message)`` pairs.

    ``require_all=False`` checks the limits given and lets an unset one pass (a configuration may be
    saved before every limit is set); ``True`` is activation's check, which names each unset limit.
    A receiver not registered in this process is not judged.
    """
    from tap_cares.receivers.protocols import get_protocol_handler, limits_errors
    from tap_cares.receivers.registry import receiver_registry

    registration = receiver_registry.get_optional(receiver_key)
    if registration is None:
        return []
    protocol = registration.cls.PROTOCOL
    if limits is None:
        if not require_all:
            return []
        required = get_protocol_handler(protocol).cls.LIMITS_SCHEMA.get("required", [])
        return [("", f"no limit is set; {', '.join(sorted(required))} must be")]
    problems: list[tuple[str, str]] = []
    for error in limits_errors(protocol, limits, require_all=require_all):
        path, _, message = error.partition(": ")
        problems.append(("" if path == "/" else path, message))
    return problems


def required_settings(cls: type) -> tuple[dict[str, Any], list[str]]:
    """The receiver's declared required settings as JSON-safe values, and the names that are unset."""
    from tap_cares.receivers.base import NO_REQUIRED_SETTINGS, UNSET

    if getattr(cls, "REQUIRED_SETTINGS", None) is NO_REQUIRED_SETTINGS:
        return {}, []
    declared = cls.required_settings()  # type: ignore[attr-defined]
    values: dict[str, Any] = {}
    unset: list[str] = []
    for name in sorted(declared):
        value = declared[name]
        if value is UNSET:
            unset.append(name)
            values[name] = None
        else:
            values[name] = json.loads(json.dumps(value, sort_keys=True, default=str))
    return values, unset


def dependencies_digest(values: Mapping[str, Any]) -> str:
    """SHA-256 over the required settings' effective values; ``""`` when the receiver declares none."""
    if not values:
        return ""
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------------------
# Code identity
# ---------------------------------------------------------------------------

#: The source hash of each loaded module, and the identity of each loaded protocol handler, taken once
#: per process: a process serves the code it loaded, and a deploy that changes code starts a new one.
#: Nothing else is held: the served-code digest is computed from its inputs on every decision, since a
#: piece ``served_code`` names may be read from the grid (a dispatch mapping, #1757 review).
_SOURCE_HASHES: dict[str, str] = {}
_HANDLER_IDENTITIES: dict[str, Any] = {}
#: Each loaded authenticator class's code identity, by class: it decides who reaches the handler.
_AUTHENTICATOR_IDENTITIES: dict[type, Any] = {}
#: Each loaded receiver class's configuration declaration (its schema and its secret kinds): code too.
_DECLARATIONS: dict[type, Any] = {}


def declaration_of(cls: type) -> Any:
    """The receiver class's configuration declaration, read once per process: it is the loaded code's."""
    from tap_cares.receivers.registry import receiver_declaration

    if cls not in _DECLARATIONS:
        _DECLARATIONS[cls] = receiver_declaration(cls)
    return _DECLARATIONS[cls]


def forget_code_identity() -> None:
    """Drop the loaded-code identities this process computed, as a new process starts without them.

    Tests that change a receiver's or a handler's package on disk call this to stand for that restart.
    """
    _SOURCE_HASHES.clear()
    _HANDLER_IDENTITIES.clear()
    _AUTHENTICATOR_IDENTITIES.clear()
    _DECLARATIONS.clear()


def receiver_version(cls: type) -> int | None:
    """The class's own ``RECEIVER_VERSION``, or None when it declares no valid one in its body."""
    own = cls.__dict__.get("RECEIVER_VERSION")
    return own if isinstance(own, int) and not isinstance(own, bool) else None


def class_source_hash(cls: type) -> str:
    """``tap_cares.run_record.source_hash`` of ``cls``, computed once per process per module."""
    from tap_cares.run_record import source_hash

    key = cls.__module__
    if key not in _SOURCE_HASHES:
        _SOURCE_HASHES[key] = source_hash(cls)
    return _SOURCE_HASHES[key]


def _release_of(module_name: str) -> str:
    """The release of the installed distribution that ships ``module_name``'s top package, or ``""``."""
    import importlib.metadata

    top = module_name.split(".", 1)[0]
    for dist in importlib.metadata.packages_distributions().get(top, []):
        try:
            return importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            continue
    return ""


def handler_identity(protocol: str) -> Any:
    """The protocol handler's code identity: served code of every receiver naming it (req-tap-cares-receiver-protocol)."""
    from tap_cares.receivers.base import CodeIdentity
    from tap_cares.receivers.protocols import get_protocol_handler

    if protocol not in _HANDLER_IDENTITIES:
        handler = get_protocol_handler(protocol).cls
        module = importlib.import_module(handler.__module__)  # nosemgrep — a registered handler's own, loaded module
        owner = getattr(module, "__package__", None) or handler.__module__
        _HANDLER_IDENTITIES[protocol] = CodeIdentity(
            owner=owner.split(".", 1)[0],
            release=_release_of(handler.__module__),
            source_hash=class_source_hash(handler),
        )
    return _HANDLER_IDENTITIES[protocol]


def authenticator_identity(declared: Any) -> Any:
    """The authenticator's code identity: served code of the receiver that names it (#1757 review).

    The authenticator decides who reaches the handler, and it may live outside the receiver's own
    class (another module, another package, or a core authenticator named by string), so the
    receiver's source hash alone does not cover it. A deploy that changes it stales the binding.
    """
    from tap_cares.receivers.authenticators import resolve_authenticator
    from tap_cares.receivers.base import CodeIdentity

    cls = resolve_authenticator(declared)
    if cls not in _AUTHENTICATOR_IDENTITIES:
        module = importlib.import_module(cls.__module__)  # nosemgrep — a resolved authenticator's own, loaded module
        owner = getattr(module, "__package__", None) or cls.__module__
        # The module's hash says what code is loaded; the class's qualified name says which class in it
        # authenticates, so a switch between two classes of one unchanged module still changes the digest.
        which = f"{cls.__module__}.{cls.__qualname__}:{class_source_hash(cls)}"
        _AUTHENTICATOR_IDENTITIES[cls] = CodeIdentity(
            owner=owner.split(".", 1)[0],
            release=_release_of(cls.__module__),
            source_hash=hashlib.sha256(which.encode()).hexdigest(),
        )
    return _AUTHENTICATOR_IDENTITIES[cls]


def served_code_digest(registration: ReceiverRegistration, config: ReceiverConfig) -> str:
    """The served-code digest: the handler's and authenticator's identities and every piece ``served_code`` names.

    The handler's and the authenticator's identities are always bound, ``NO_SERVED_CODE`` or not.
    ``served_code`` is called on every decision, so the digest follows whatever it reads (a stored dispatch mapping included) from
    the next request on; nothing about it is cached (#1757 review). Raises what ``served_code`` raises:
    activation refuses on it, and a serving decision treats it as stale.
    """
    from tap_cares.receivers.base import NO_SERVED_CODE

    pieces = [handler_identity(registration.cls.PROTOCOL), authenticator_identity(registration.cls.AUTHENTICATOR)]
    if getattr(registration.cls, "SERVED_CODE", None) is not NO_SERVED_CODE:
        pieces += list(registration.cls.served_code(config))  # type: ignore[attr-defined]
    unnamed = sorted(f"{p.owner} {p.release}".strip() for p in pieces if not p.source_hash)
    if unnamed:
        # An empty hash approves nothing, as for the receiver's own source (#1757 review, round 4).
        raise ServedCodeUnnamed(f"served code with an empty source hash: {', '.join(unnamed)}")
    rows = sorted([p.owner, p.release, p.source_hash] for p in pieces)
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


# ---------------------------------------------------------------------------
# The receiver's config, built from one revision
# ---------------------------------------------------------------------------


class ServedCodeUnnamed(ValueError):
    """A piece of served code (the handler, or one ``served_code`` names) has an empty source hash."""


class EnvelopeRefused(RuntimeError):
    """The bound envelope may not be handed to the receiver; ``reason`` is the health reason it reports.

    The message names the reference, and the kind when it is the wrong one; never a value from the
    envelope's data.
    """

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def envelope_data(secret_ref: str, secret_kinds: Mapping[str, Any]) -> dict[str, Any]:
    """The envelope's data, after the run-start check of ``req-tap-cares-runconfig-credential-2``.

    It must resolve, be of a kind the receiver declares, and its data must pass that kind's schema,
    through the same validator a run's start uses (``tap_cares.secrets.validation.require_secret_kind``).
    """
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret
    from tap_cares.secrets.validation import require_secret_kind

    scope, _, key = secret_ref.partition(":")
    try:
        secret = resolve_secret(SecretRef(scope=scope, key=key))
    except Exception as exc:
        raise EnvelopeRefused(
            REASON_ENVELOPE_UNRESOLVED, f"envelope {secret_ref} is not loaded ({type(exc).__name__})"
        ) from None
    if secret.kind not in secret_kinds:
        raise EnvelopeRefused(
            REASON_ENVELOPE_KIND_MISMATCH,
            f"envelope {secret_ref} is of kind {secret.kind!r}, which the receiver does not declare "
            "(req-tap-cares-runconfig-credential-2)",
        )
    try:
        require_secret_kind(secret, secret.kind, data_schema=secret_kinds[secret.kind])
    except Exception:
        # The validator's message may quote the data; only the kind is named.
        raise EnvelopeRefused(
            REASON_ENVELOPE_KIND_MISMATCH,
            f"envelope {secret_ref} fails the schema of its kind {secret.kind!r} (req-tap-cares-runconfig-credential-2)",
        ) from None
    return dict(secret.data)


def build_config(
    receiver: Receiver,
    configuration: RunConfiguration,
    row: Mapping[str, Any],
    history_id: int,
    version: int | None,
    *,
    required: Mapping[str, Any],
    secret_kinds: Mapping[str, Any],
    resolve_secret: bool = True,
) -> ReceiverConfig:
    """The ``ReceiverConfig`` of one revision: its settings, and the data of its envelope when it names one.

    Built per use, never held: the envelope is resolved at each call, so a rotated or revoked secret
    takes effect at the next one (#1757 review). It is checked then as a run checks its envelope at
    start (req-tap-cares-runconfig-credential-2): of a kind ``secret_kinds`` (the receiver's
    declaration) names, its data valid under that kind's schema; otherwise ``EnvelopeRefused`` and no
    data is handed over (#1757 review, round 4). ``resolve_secret=False`` builds it without the
    envelope's data, for judging the served code, which names code and never needs a credential.
    ``required`` is the required settings' values it carries: the bound ones when serving, the
    present ones when activation checks what it is about to bind.
    """
    from tap_cares.receivers.base import ReceiverConfig

    secret_ref = str(row.get("secret_ref") or "")
    secret_data: dict[str, Any] = {}
    if secret_ref and resolve_secret:
        secret_data = envelope_data(secret_ref, secret_kinds)
    return ReceiverConfig(
        receiver_entity_id=receiver.entity_id,
        run_configuration_entity_id=configuration.entity_id,
        run_configuration_history_id=history_id,
        run_configuration_version=version,
        settings=dict(row.get("settings") or {}),
        secret_ref=secret_ref,
        secret_data=secret_data,
        required_settings=dict(required),
    )


# ---------------------------------------------------------------------------
# Observed health (written by core only, on change)
# ---------------------------------------------------------------------------


def observe_health(
    registration: ReceiverRegistration, *, stale: bool | None = None, last_self_test: str | None = None
) -> dict[str, Any]:
    """The receiver's health fields as core observes them now (req-tap-cares-receiver-activation).

    ``failed`` when it cannot serve: a stale binding (named first, since a code change is the cause
    an operator needs to see, #1757 review), no configuration, an authenticator that does not
    resolve, a required setting unset, a limit unset, or a last self-test that reported
    ``misconfigured`` or ``unconfigured``; and an inactive receiver whose last self-test reported
    ``error``, which cannot be activated. ``degraded`` only when it serves (active, not stale) and its
    last self-test reported ``error``: a reload refused for it left the old binding serving. ``ok``
    otherwise. ``pending_reload`` is apart from all three: true while a change is staged on an active
    binding. An inactive receiver has a health too, so an operator sees whether it is ready before
    activating it. ``stale`` is passed by a caller that has just judged it.
    """
    from tap_cares.models import ReceiverHealth, RunConfigurationDesiredState
    from tap_cares.receivers.authenticators import authenticator_problem, resolve_authenticator

    receiver = receiver_node(registration.key)
    self_test = last_self_test if last_self_test is not None else (receiver.last_self_test if receiver else "")
    configuration = configuration_of(receiver) if receiver is not None else None
    active = configuration is not None and configuration.desired_state == RunConfigurationDesiredState.ACTIVE
    reason = ""
    if active:
        unservable = ""
        if stale is None:
            from tap_cares.receivers.serving import serving_state

            try:
                stale = serving_state(registration).reason == "stale"
            except EnvelopeRefused as exc:
                # Not stale (the code identity is judged before the envelope), but it cannot serve:
                # the bound envelope does not resolve or is not of a declared kind (#1757 review).
                stale, unservable = False, exc.reason
            except Exception:
                stale, unservable = False, REASON_ENVELOPE_UNRESOLVED
        if stale:
            reason = REASON_ACTIVATION_STALE
        elif unservable:
            reason = unservable
    if not reason and configuration is None:
        reason = REASON_NO_CONFIGURATION
    if not reason:
        try:
            if authenticator_problem(registration.cls.AUTHENTICATOR):
                reason = REASON_AUTHENTICATOR_UNRESOLVED
            else:
                resolve_authenticator(registration.cls.AUTHENTICATOR)
        except Exception:
            reason = REASON_AUTHENTICATOR_UNRESOLVED
    if not reason and required_settings(registration.cls)[1]:
        reason = REASON_REQUIRED_SETTING_UNSET
    if not reason and configuration is not None:
        limits = configuration.receiver_limits
        if active and configuration.activated_history_id is not None:
            bound = history_row(configuration.entity_id, configuration.activated_history_id)
            limits = bound.get("receiver_limits") if bound is not None else None
        if limits_problems(registration.key, limits, require_all=True):
            reason = REASON_LIMITS_UNSET
    if not reason and self_test in ("misconfigured", "unconfigured"):
        reason = SELF_TEST_REASON_PREFIX + self_test
    if not reason and self_test == "error" and not active:
        reason = SELF_TEST_REASON_PREFIX + self_test  # not serving, and not activatable while it reports error
    if reason:
        health = ReceiverHealth.FAILED.value
    elif self_test == "error":
        health, reason = ReceiverHealth.DEGRADED.value, SELF_TEST_REASON_PREFIX + self_test
    else:
        health = ReceiverHealth.OK.value
    pending = staged_changes(configuration, registration) if active and configuration is not None else []
    return {
        "observed_health": health,
        "health_reason": reason,
        "pending_reload": bool(pending),
        "pending_changes": pending,
        "last_self_test": self_test or "",
    }


def write_health(registration: ReceiverRegistration, observed: Mapping[str, Any]) -> bool:
    """Write ``observed`` on the receiver's node when it differs from what is stored; whether it wrote.

    Core's own bookkeeping: written as the shared receiver actor, on a batch authorized once at its top
    for ``cares.record_receptions`` (req-tap-cares-receiver-actor), through the trusted-internal path
    reconcile uses.
    """
    from dataclasses import replace

    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.enforcement import authorized
    from tap_cares.receivers.registry import RECORD_RECEPTIONS
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    receiver = receiver_node(registration.key)
    if receiver is None:
        return False
    if all(getattr(receiver, name) == value for name, value in observed.items()):
        return False
    actor = get_builtin_actor(RECEIVER)
    caller = CallerContext(user=actor)
    payload = {**observed, "health_checked_at": datetime.now(UTC).isoformat()}
    from tap_cares.models import health_write

    with (
        acting_as(actor),
        authorized(caller, RECORD_RECEPTIONS, operation="tap_cares.receiver.health"),
        health_write(receiver.entity_id),
    ):
        result = write_batch(  # TAP-AUTHZ-COV: authorized above for cares.record_receptions as the receiver actor; grid.write re-checked at the write backstop
            [WriteOperation(verb="patch_node", target=receiver.entity_id, payload=payload)],
            caller_context=replace(
                caller,
                batch_name=f"Receiver health: {registration.key}",
                batch_description=(
                    f"Core observed receiver {registration.key} {payload['observed_health']}"
                    f"{' (' + str(payload['health_reason']) + ')' if payload['health_reason'] else ''}"
                    f"{', a reload pending' if payload['pending_reload'] else ''}."
                ),
            ),
            _internal_only_bypass=True,
        )
    if not result.success:
        raise RuntimeError(
            f"receiver health write for {registration.key} failed: "
            f"{[(e.code, e.message) for r in result.results for e in r.errors]}"
        )
    return True


def refresh_health(registration: ReceiverRegistration, **observe: Any) -> bool:
    """Observe the receiver's health and write it when it changed; whether it wrote."""
    return write_health(registration, observe_health(registration, **observe))


def refresh_health_quietly(registration: ReceiverRegistration, **observe: Any) -> None:
    """``refresh_health``, logging a failure by its class only: a health write never fails its caller."""
    try:
        refresh_health(registration, **observe)
    except Exception as exc:
        logger.error("[8bdb] receiver %s: writing its observed health failed: %s", registration.key, type(exc).__name__)
