"""Receiver activation: the one writer of a receiver configuration's activation fields.

req-tap-cares-receiver-activation (tap_cares/specs/spec-tap-cares-receiver.md), modelled on emitter
arming (``tap_cares.services.emission.arm_emitter``, req-tap-cares-runconfig-emitter-arming, Q23b):
the operator is checked once at the top for ``cares.activate_receivers``, which no program actor
holds; each switch writes the configuration on a batch of its own whose metadata is the audit record
(operator, shell OS user, receiver, configuration, before, after); the write itself is made as the
shared receiver actor inside ``activation_write``, the one scope that opens the activation fields.

- ``activate_receiver`` (``--on``) and ``reload_receiver`` (``--reload``) run every activation check
  against the present (the configuration's latest revision, the code, the required settings, the
  served code, the self-test) and, only if all pass, move the whole binding in one write; any
  failure changes nothing and names every reason (``-4``, ``-6``).
- ``deactivate_receiver`` (``--off``) sets the desired state ``inactive`` and keeps the last
  binding for comparison, as disarming does.

Each switch then writes the receiver's observed health, as the shared receiver actor, when it
changed; a refused activation or reload writes it too, since the self-test it ran may have changed it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Final, cast

from django.db import transaction

from tap_auth.capabilities import WRITE_CAPABILITY
from tap_auth.enforcement import authorized, requires_capability
from tap_cares.models import RunConfiguration, RunConfigurationDesiredState
from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch

logger = logging.getLogger(__name__)

ACTIVATE_RECEIVERS: Final = "cares.activate_receivers"
ACTIVATE_RECEIVER_BATCH_SOURCE: Final = "cares.activate_receivers"
ACTIVATE_RECEIVER_AUDIT_KEY: Final = "activate_receiver"

_ON, _OFF, _RELOAD = "on", "off", "reload"


class ActivationRefused(RuntimeError):
    """An activation, reload or deactivation was refused before any write; ``reasons`` names each one."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


@requires_capability(ACTIVATE_RECEIVERS)
def activate_receiver(
    run_configuration_id: uuid.UUID | str, *, caller_context: CallerContext | None = None
) -> dict[str, Any]:
    """Activate a receiver's run configuration (``activate_receiver --on``): check, then bind and open."""
    return _switch(run_configuration_id, _ON, caller_context)


@requires_capability(ACTIVATE_RECEIVERS)
def reload_receiver(
    run_configuration_id: uuid.UUID | str, *, caller_context: CallerContext | None = None
) -> dict[str, Any]:
    """Re-run every activation check and move an active receiver's whole binding in one write (``--reload``)."""
    return _switch(run_configuration_id, _RELOAD, caller_context)


@requires_capability(ACTIVATE_RECEIVERS)
def deactivate_receiver(
    run_configuration_id: uuid.UUID | str, *, caller_context: CallerContext | None = None
) -> dict[str, Any]:
    """Set a receiver's desired state ``inactive`` (``--off``); the last binding is kept for comparison."""
    return _switch(run_configuration_id, _OFF, caller_context)


def _switch(run_configuration_id: uuid.UUID | str, mode: str, caller_context: CallerContext | None) -> dict[str, Any]:
    """The one writer of the activation fields, behind the three gated verbs, on an audit batch of its own.

    TAP-IMPLEMENTS: req-tap-cares-receiver-activation@ab2046120248/1b5f0a1b1207 (enforcement) — the one writer of the
        activation fields: every check before the binding moves, in one write, audited on its own batch.
    """
    import getpass

    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.errors import MissingActor
    from tap_cares.models import activation_write
    from tap_cares.receivers import activation
    from tap_cares.receivers.registry import receiver_registry
    from tap_cares.run_configuration_consistency import component_of
    from tap_grid.batch import close_batch, fail_batch
    from tap_grid.caller_context import get_caller_context
    from tap_grid.models import Entity

    ctx = caller_context if caller_context is not None else get_caller_context()
    if ctx is None or ctx.user is None:
        raise MissingActor("activate_receiver needs a named operator; refused before any read")
    operator = getattr(ctx.user, "username", None)
    try:
        shell_user: str | None = getpass.getuser()
    except Exception:  # noqa: BLE001 - no OS identity available
        shell_user = None
    config_id = uuid.UUID(str(run_configuration_id))
    actor = get_builtin_actor(RECEIVER)
    now = datetime.now(UTC)
    registration = None
    self_test_status: str | None = None
    try:
        with (
            transaction.atomic(),
            acting_as(actor),
            authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="tap_cares.receiver.activate"),
        ):
            locked = Entity.objects.select_for_update().filter(pk=config_id).first()
            if locked is None or locked.deleted_at is not None:
                raise ActivationRefused([f"run configuration {config_id} is retired or missing"])
            config = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))
            component = component_of(config)
            if component is None or component.entity_type != "receiver":
                raise ActivationRefused(
                    [f"run configuration {config_id} does not configure a receiver; only receivers are activated"]
                )
            receiver_key = component.registry_key
            registration = receiver_registry.get_optional(receiver_key)
            if registration is None and mode != _OFF:
                # Deactivation needs no class: a process without the receiver's plugin can still turn
                # it off (#1757 review, round 3). Activating and reloading check the class.
                raise ActivationRefused([f"receiver {receiver_key} is not registered in this process"])
            before = {name: getattr(config, name) for name in RunConfiguration.ACTIVATION_FIELDS}
            if mode == _OFF:
                after: dict[str, Any] = {**before, "desired_state": RunConfigurationDesiredState.INACTIVE.value}
            else:
                if registration is None:  # refused above for every mode but --off
                    raise ActivationRefused([f"receiver {receiver_key} is not registered in this process"])
                if mode == _RELOAD and config.desired_state != RunConfigurationDesiredState.ACTIVE:
                    raise ActivationRefused(
                        [f"receiver {receiver_key} is not active; --reload moves an active binding, --on activates"]
                    )
                binding, problems, self_test_status = _binding(registration, config, int(locked.version))
                if problems:
                    raise ActivationRefused(problems)
                after = {"desired_state": RunConfigurationDesiredState.ACTIVE.value, **binding}
            audit = {
                ACTIVATE_RECEIVER_AUDIT_KEY: {
                    "operator": operator,
                    "shell_user": shell_user,
                    "mode": mode,
                    "receiver": receiver_key,
                    "run_configuration_id": str(config_id),
                    "before": before,
                    "after": after,
                    "at": now.isoformat(),
                }
            }
            batch = create_batch(
                name=f"Receiver activation {mode.upper()}: {receiver_key} / {config_id}",
                description=(
                    f"Operator {operator!r} ran activate_receiver --{mode} on run configuration {config_id} of "
                    f"receiver {receiver_key!r} at {now.isoformat()}."
                ),
                source=ACTIVATE_RECEIVER_BATCH_SOURCE,
                actor=actor,
                metadata=audit,
            )
            # A keep-absent replace, not a patch, as the configuration service writes (#1757 review): a
            # patch deep-merges a JSON object into the stored one, so a dependency removed since the
            # last bind would survive in `activated_dependencies`. Each binding field replaces its
            # value whole; the two the replace schema requires repeat their stored values.
            payload = {**after, "name": config.name, "configurability": config.configurability}
            with activation_write(config_id):
                result = write_batch(  # TAP-AUTHZ-COV: cares.activate_receivers checked at the top for the operator; written as the receiver actor, grid.write authorized above
                    [WriteOperation(verb="replace_node", target=config_id, payload=payload, absent="keep")],
                    caller_context=CallerContext(user=actor, batch_id=str(batch.entity_id)),
                )
            if not result.success:
                errors = [(e.code, e.message) for r in result.results for e in r.errors]
                errors += [(e.code, e.message) for e in getattr(result, "errors", None) or []]
                fail_batch(batch, "; ".join(f"{code}: {message}" for code, message in errors)[:500])
                raise ActivationRefused([f"activate_receiver failed: {errors}"])
            close_batch(batch)
    except ActivationRefused:
        if registration is not None:
            activation.refresh_health_quietly(registration, last_self_test=self_test_status)
        raise
    if registration is not None:  # a process without the receiver's class leaves its health to one that has it
        activation.refresh_health_quietly(registration, last_self_test=self_test_status)
    logger.warning(
        "[d10a] receiver %s configuration %s: activate_receiver --%s by operator %r; audit batch %s",
        receiver_key,
        config_id,
        mode,
        operator,
        batch.entity_id,
    )
    return {**audit[ACTIVATE_RECEIVER_AUDIT_KEY], "batch": str(batch.entity_id)}


def _settings_problems(registration: Any, settings: Any) -> list[str]:
    """Why the revision's settings may not be bound under the receiver's present declaration (#1757 review, round 3).

    A configuration's settings were validated when they were saved, against the schema of that day;
    a deploy may since have changed the receiver's `CONFIG_SCHEMA`. Activation and reload check them
    against the present one, as a run checks its configuration at start, and name each failure.
    """
    from tap_cares.receivers.registry import receiver_declaration
    from tap_cares.run_configuration import validation_errors

    try:
        declaration = receiver_declaration(registration.cls)
    except Exception as exc:
        return [f"the receiver's configuration declaration is refused ({type(exc).__name__})"]
    if not declaration.configurable:
        return [] if settings in ({}, None) else ["settings: a not-configurable receiver's settings are always {}"]
    return [
        f"settings{'.' + path if path else ''}: {message}"
        for path, message in validation_errors(declaration, settings if settings is not None else {})
    ]


def _binding(registration: Any, config: RunConfiguration, version: int) -> tuple[dict[str, Any], list[str], str | None]:
    """Every activation check against the present, and the binding they approve (req-tap-cares-receiver-activation-4).

    Returns the binding fields, every refusal reason (empty when all pass), and the status the
    self-test reported (``None`` when the receiver declares none, or it did not run). Refused when
    the source hash cannot be computed, a limit or a required setting is unset, the authenticator
    does not resolve, the served code cannot be named, or the self-test reports the receiver not
    runnable. The configuration revision bound is the latest history row as it stands before this
    write, by the prior-row rule arming uses.
    """
    from tap_cares.emitters.base import NO_SELF_TEST
    from tap_cares.receivers import activation
    from tap_cares.receivers.authenticators import authenticator_problem, resolve_authenticator
    from tap_cares.receivers.registry import receiver_declaration

    cls = registration.cls
    problems: list[str] = []
    receiver = activation.receiver_node(registration.key)
    latest = activation.latest_history_id(config.entity_id)
    row = activation.history_row(config.entity_id, latest) if latest is not None else None
    if receiver is None or latest is None or row is None:
        return {}, [f"receiver {registration.key} has no Receiver node or its configuration no revision"], None

    digest = activation.class_source_hash(cls)
    if not digest:
        problems.append(f"{registration.key}'s source hash cannot be computed, and an empty hash approves nothing")
    for path, message in activation.limits_problems(registration.key, row.get("receiver_limits"), require_all=True):
        problems.append(f"receiver_limits{'.' + path if path else ''}: {message}")
    problems += _settings_problems(registration, row.get("settings"))
    values, unset = activation.required_settings(cls)
    problems += [f"required setting {name} is unset" for name in unset]
    problem = authenticator_problem(cls.AUTHENTICATOR)
    if problem:
        problems.append(problem)
    else:
        try:
            resolve_authenticator(cls.AUTHENTICATOR)
        except Exception as exc:
            problems.append(f"the authenticator does not resolve ({type(exc).__name__})")
    try:
        kinds = receiver_declaration(cls).secret_kinds
    except Exception as exc:
        problems.append(f"the receiver's configuration declaration is refused ({type(exc).__name__})")
        return {}, problems, None
    try:
        receiver_config = activation.build_config(
            receiver, config, row, latest, version, required=values, secret_kinds=kinds
        )
    except activation.EnvelopeRefused as exc:
        # Its kind is checked as a run checks it at start (req-tap-cares-runconfig-credential-2); the
        # message names the reference and the kind, never the data (#1757 review, round 4).
        problems.append(str(exc))  # TAP-SECRET-FLOW: core's own text: a reference and a kind, no data
        return {}, problems, None
    except Exception as exc:
        problems.append(f"the configuration's envelope does not resolve ({type(exc).__name__})")
        return {}, problems, None
    tools_digest = ""
    try:
        # Judged without the envelope's data, exactly as the serving decision judges it.
        unsealed = activation.build_config(
            receiver, config, row, latest, version, required=values, secret_kinds=kinds, resolve_secret=False
        )
        tools_digest = activation.served_code_digest(registration, unsealed)
    except activation.ServedCodeUnnamed as exc:
        problems.append(f"the served code cannot be named: {exc}")  # TAP-SECRET-FLOW: code owners, no secret
    except Exception as exc:
        problems.append(f"the served code cannot be named ({type(exc).__name__})")
    self_test_status: str | None = None
    if getattr(cls, "SELF_TEST", None) is not NO_SELF_TEST:
        try:
            result = cls.self_test(receiver_config)
            self_test_status = str(getattr(result.status, "value", result.status))
            if not result.runnable:
                problems.append(f"the self-test reports the receiver not runnable ({self_test_status})")
        except Exception as exc:
            self_test_status = "error"
            problems.append(f"the self-test raised {type(exc).__name__}")
    own = cls.__dict__.get("RECEIVER_VERSION")
    binding = {
        "activated_receiver_version": own,
        "activated_source_hash": digest,
        "activated_history_id": latest,
        "activated_version": version,
        "activated_secret_ref": str(row.get("secret_ref") or ""),
        "activated_dependencies": values,
        "activated_dependencies_digest": activation.dependencies_digest(values),
        "activated_tools_digest": tools_digest,
    }
    return binding, problems, self_test_status
