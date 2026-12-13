"""tap_cares collector registry.

req-tap-cares-collector-registry, req-tap-cares-collector-registration
(spec-tap-cares-collector.md).

Mirrors the search runner registry pattern in `tap_grid/registry.py`:
    - `collector_registry` is a ScopedRegistry[type[CollectorBase]] using the
      validator hooks added by req-grid-registry-scope-validators
    - `register_collector(key, cls, *, scope, name, description)` is the
      read-only half of dual-existence registration: it registers the runner
      class and records the on-grid node descriptor in memory, writing no grid
      node (req-tap-plugin-load-v0-ready-readonly). `scope` is REQUIRED and must be
      the plugin's stable slug — a collector's derived entity id is a durable,
      cross-referenced grid key, so its identity input must be an explicit
      declaration, never inferred from `cls.__module__` (which module renames
      silently change — see req-tap-cares-collector-model-10).
    - `reconcile_collector_nodes()` is the deferred grid-side half: the sole path
      that materializes the on-grid Collector node (deterministic UUIDv5
      identity) under a caller-bound actor. See
      `tap_grid/specs/spec-grid-dual-existence.md`.
    - `_validate_collector_token` enforces the scope:key format by deferring to
      the canonical grammar in `tap.registry` (shared with the secret registry
      and the pre-boot resolver, so the grammar cannot drift). The Collector
      model's validate() hook calls it too so model-side and registry-side
      enforcement cannot drift (req-tap-cares-collector-registry-10).
"""

from __future__ import annotations

import inspect
import uuid
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured

from tap.registry import ScopedRegistry, validate_scoped_token
from tap_auth.enforcement import requires_capability
from tap_cares.actions.base import ActionBase
from tap_cares.collectors.base import CollectorBase
from tap_cares.emitters.base import EmitterBase
from tap_cares.exceptions import (
    CollectorNotFoundError,
    InvalidCollectorRegistryKeyError,
)

# Deterministic UUIDv5 namespace for Collector grid-side identity.
# Derived once from a stable seed string; the value is frozen for the lifetime
# of the v0 collector subsystem. Changing this value would re-identify every
# Collector node on every grid — not permitted (req-tap-cares-collector-registration-8).
NAMESPACE_COLLECTOR: Final[uuid.UUID] = uuid.uuid5(uuid.NAMESPACE_DNS, "tap_cares.collector")


def _validate_collector_token(value: str) -> None:
    """Reject malformed scope or key tokens.

    Delegates to the canonical grammar in `tap.registry` so collector, secret,
    and pre-boot-resolver token checks share one source of truth. Used as both
    validate_scope and validate_key on collector_registry, and invoked by
    Collector.validate() on each half of the persisted `collector_registry`
    field so model and registry stay aligned.
    """
    validate_scoped_token(value, error_cls=InvalidCollectorRegistryKeyError, label="collector registry")


collector_registry: ScopedRegistry[type[CollectorBase]] = ScopedRegistry(
    "collector",
    validate_key=_validate_collector_token,
    validate_scope=_validate_collector_token,
    title="Collector Registry",
    description="Scoped registry of registered tap_cares collector classes.",
)

# Node-descriptor metadata captured at registration (app `ready()` time) and
# consumed by `reconcile_collector_nodes()`. Keyed by qualified `scope:key`.
# `register_collector` stashes here INSTEAD OF writing the grid, so `ready()` stays
# read-only w.r.t. graph state (req-tap-plugin-load-v0-ready-readonly); the Collector
# node is materialized later by an explicit reconcile, under whatever actor its
# caller has bound.
_COLLECTOR_NODE_METADATA: dict[str, dict[str, str]] = {}


def register_collector(
    key: str,
    cls: type[CollectorBase],
    *,
    scope: str,
    name: str,
    description: str,
) -> None:
    """Register a collector capability — the read-only half of dual existence.

    Runs at app `ready()` and performs NO graph write (req-tap-plugin-load-v0-ready-readonly):

      1. Registers `cls` in `collector_registry` under `scope:key`. `scope` is
         REQUIRED and must be the plugin's stable slug. It is deliberately NOT
         inferred from `cls.__module__`: a collector's derived entity id is a
         durable, cross-referenced grid key (the reconcile key for its on-grid
         Collector node and a hardcoded edge target in schedule grift bundles),
         so a module rename must never silently change it. Making scope an
         explicit declaration is what keeps that identity stable across
         package-layout refactors (req-tap-cares-collector-model-10).
      2. Records the on-grid node descriptor (`name`/`description`) in
         `_COLLECTOR_NODE_METADATA` for later materialization.

    The on-grid `Collector` node (deterministic identity
    `uuid5(NAMESPACE_COLLECTOR, "{scope}:{key}")`) is upserted separately by
    `reconcile_collector_nodes()` — an explicit reconcile its caller runs under a
    bound actor (boot today; plugin install/configure conceivably later). Splitting
    the two halves keeps `ready()` from writing the grid before a named actor exists:
    a fresh standup that wrote at `ready()` would either fail closed (no actor) or be
    silently masked, leaving an empty Collector inventory.

    Rejects anything that is not a CollectorBase subclass
    (req-tap-cares-collector-module-class-6). `name` and `description` are
    required: every collector that lands on the grid carries human-readable
    identity for Administrivia surfaces (req-tap-cares-collector-registration-3).

    Spec: req-tap-cares-collector-registration.
    """
    if not (isinstance(cls, type) and issubclass(cls, CollectorBase)):
        raise ImproperlyConfigured(f"register_collector: {cls!r} must be a subclass of CollectorBase.")

    _refuse_key_another_kind_holds("register_collector", "collector", f"{scope}:{key}")
    # In-memory registration of the runner class (validates the token format and
    # raises on a duplicate before anything is recorded).
    collector_registry.register(key, cls, scope=scope)

    # Record the node descriptor for the deferred grid-side materialization.
    qualified_key = f"{scope}:{key}"
    _COLLECTOR_NODE_METADATA[qualified_key] = {"name": name, "description": description}


@requires_capability("cares.reconcile_collectors")
def reconcile_collector_nodes() -> dict[str, int]:
    """Materialize the on-grid Collector node for every registered collector, in one batch.

    The deferred grid-side half of dual-existence registration
    (spec-grid-dual-existence): `register_collector` records the runner class and
    node descriptor in memory at app `ready()` (read-only,
    req-tap-plugin-load-v0-ready-readonly); this creates or updates the matching grid
    node. Splitting the two keeps `ready()` from writing before a named actor exists.

    Actor: runs under whatever actor the **caller** has bound — this function takes
    no actor and imports no built-in, so tap_cares carries no caller-specific
    config; the write inherits the ambient context like any other service call.
    Whoever calls it creates the nodes as their own actor. Today that caller is the
    boot orchestrator (the `reconcile_collectors` command binds `tap_bootloader`); a
    plugin install/configure flow could run the same reconcile under a different
    actor in future.

    Idempotent: re-running converges — creates missing nodes, patches drifted
    `name`/`description`, no-ops the rest — so it is safe to re-apply. Returns counts
    keyed `created` / `updated` / `unchanged`.

    Fails loud: a collector registered in `collector_registry` with no recorded node
    descriptor is an internal-consistency violation (`register_collector` records both
    halves together) and raises `ImproperlyConfigured` rather than skipping the node —
    boot relies on this reconcile, so a missing descriptor must never be a partial,
    silent skip-as-success.
    """
    from dataclasses import replace

    from tap_cares.models import Collector
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    summary = {"created": 0, "updated": 0, "unchanged": 0}
    registered = collector_registry.keys()  # sorted fully-qualified "scope:key"
    if not registered:
        return summary

    # Resolve the desired node descriptors, then read the existing rows in one
    # query so the diff (create vs. patch vs. no-op) is computed in memory.
    desired: list[tuple[str, uuid.UUID, dict[str, str]]] = []
    for qualified_key in registered:
        meta = _COLLECTOR_NODE_METADATA.get(qualified_key)
        if meta is None:
            # A runner registered in collector_registry with no recorded node
            # descriptor is an internal-consistency violation: register_collector
            # records both halves in one call, so this state means a registration
            # path bypassed it. Boot materializes Collector nodes through this
            # reconcile, so a missing descriptor must fail loud — never a partial
            # reconcile that silently omits a node while reporting success.
            raise ImproperlyConfigured(
                f"reconcile_collector_nodes: collector {qualified_key!r} is registered in "
                f"collector_registry but has no node descriptor; register_collector records "
                f"both halves together, so this indicates a registration path that bypassed it."
            )
        desired.append((qualified_key, uuid.uuid5(NAMESPACE_COLLECTOR, qualified_key), meta))

    existing_by_id = {c.entity_id: c for c in Collector.objects.filter(entity_id__in=[eid for _, eid, _ in desired])}

    # Diff every registered collector against the grid, accumulating one
    # WriteOperation per node that needs a create or a patch.
    ops: list[WriteOperation] = []
    for qualified_key, entity_id, meta in desired:
        existing = existing_by_id.get(entity_id)
        if existing is None:
            ops.append(
                WriteOperation(
                    verb="create_node",
                    type_slug="collector",
                    payload={
                        "name": meta["name"],
                        "description": meta["description"],
                        "collector_registry": qualified_key,
                    },
                    entity_id=entity_id,
                )
            )
            summary["created"] += 1
            continue
        # collector_registry is identity-bearing and never patched here.
        drift: dict[str, str] = {}
        if existing.name != meta["name"]:
            drift["name"] = meta["name"]
        if existing.description != meta["description"]:
            drift["description"] = meta["description"]
        if drift:
            ops.append(WriteOperation(verb="patch_node", target=entity_id, payload=drift))
            summary["updated"] += 1
        else:
            summary["unchanged"] += 1

    if not ops:
        return summary

    # One batch for the whole reconcile: every collector node lands together under a
    # single batch_id — one visible, atomic operation on the grid (all converge or
    # none do; an idempotent re-apply heals a transient failure). Runs under whatever
    # actor the caller bound upstream (e.g. the reconcile_collectors boot command);
    # write_batch inherits it from the ambient context. INTERNAL_ONLY would block the
    # public batch path, so this uses the trusted-internal `_internal_only_bypass` —
    # the same escape hatch `_create_node_internal` wraps, now over N ops at once.
    # Labelled through the context, not the call: if the caller bound a batch this
    # joins it (a joined batch keeps its own label), otherwise the label names the
    # batch it mints (req-grid-service-batch-label-required).
    bound = get_caller_context() or CallerContext()
    labelled = replace(
        bound,
        batch_name="Reconcile collector nodes",
        batch_description=(
            f"Converge the grid's Collector nodes on the registered collectors: "
            f"{summary['created']} created, {summary['updated']} updated."
        ),
    )
    result = write_batch(  # TAP-AUTHZ-COV: runs under the caller-bound program actor; grid.write re-checked at the write backstop
        ops,
        caller_context=labelled,
        _internal_only_bypass=True,
    )
    if not result.success:
        failed = [(r.operation, [(e.code, e.message) for e in r.errors]) for r in result.results if not r.success]
        raise ImproperlyConfigured(
            f"reconcile_collector_nodes: batch of {len(ops)} op(s) failed "
            f"(batch errors={[(e.code, e.message) for e in result.errors]}; op errors={failed})"
        )
    return summary


def get_collector(collector_key: str) -> type[CollectorBase]:
    """Return the collector class for a fully-qualified 'scope:key'.

    Raises:
        InvalidCollectorRegistryKeyError: if the key format is invalid.
        CollectorNotFoundError: if no class is registered for the key.
    """
    try:
        return collector_registry.get(collector_key)
    except KeyError:
        raise CollectorNotFoundError(
            f"No collector registered for key '{collector_key}'. Registered: {collector_registry.keys()}"
        ) from None


# --- Emitters (req-tap-cares-v0-emitter) -------------------------------------------------------
#
# The collector's dual existence, copied as it stands (consolidating the two is Issue# 1367 - tap):
# `register_emitter` at ready() writes no grid node; `reconcile_emitter_nodes()` is the sole writer
# of `Emitter` rows. One difference, by ruling: an Emitter's id is ASSIGNED (minted at create), not
# derived; reconcile finds the row by its unique `emitter_registry` (req-tap-cares-v0-emitter-4).

emitter_registry: ScopedRegistry[type[EmitterBase]] = ScopedRegistry(
    "emitter",
    validate_key=_validate_collector_token,
    validate_scope=_validate_collector_token,
    title="Emitter Registry",
    description="Scoped registry of registered tap_cares emitter classes.",
)

_EMITTER_NODE_METADATA: dict[str, dict[str, str]] = {}


def emitter_class_problems(cls: type) -> list[str]:
    """Every reason registration refuses `cls` as an emitter (req-tap-cares-v0-emitter-4, -15, -20)."""
    from datetime import timedelta

    from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration

    if not (isinstance(cls, type) and issubclass(cls, EmitterBase)):
        return [f"{cls!r} must be a subclass of EmitterBase"]
    problems: list[str] = []
    own = cls.__dict__.get("EMITTER_VERSION")
    if "EMITTER_VERSION" not in cls.__dict__:
        problems.append("EMITTER_VERSION is not declared in the class's own body")
    elif type(own) is not int or own < 1:
        problems.append(f"EMITTER_VERSION is {own!r}; it must be an integer of 1 or more")
    deadline = getattr(cls, "DEADLINE", None)
    if not isinstance(deadline, timedelta) or deadline <= timedelta(0):
        problems.append(f"DEADLINE is {deadline!r}; it must be a positive timedelta the author chooses")
    for attr in ("SECRET_KIND", "SECRET_SCHEMA"):
        if not hasattr(cls, attr):
            problems.append(f"{attr} is not declared")
    problems.extend(_self_test_problems(cls))
    try:
        check_declaration(cls)
    except ConfigurationDeclarationError as exc:
        problems.append(str(exc))
    return problems


def has_self_test(cls: type) -> bool:
    """True when `cls` implements `self_test` itself rather than inheriting EmitterBase's refusal."""
    return getattr(cls.self_test, "__func__", None) is not EmitterBase.self_test.__func__  # type: ignore[attr-defined]


def _self_test_problems(cls: type) -> list[str]:
    """req-tap-cares-v0-emitter-27: the self-test is implemented or its absence declared, never inferred."""
    from tap_cares.emitters.base import NO_SELF_TEST

    declared_none = getattr(cls, "SELF_TEST", None) is NO_SELF_TEST
    if has_self_test(cls) and declared_none:
        return ["it implements self_test and also declares SELF_TEST = NO_SELF_TEST; choose one"]
    if not has_self_test(cls) and not declared_none:
        return ["it neither implements self_test(cls, config) nor declares SELF_TEST = NO_SELF_TEST"]
    return []


def kinds_holding(registry_key: str, *, besides: str) -> list[str]:
    """The component kinds, other than `besides`, that hold `registry_key` in their registry.

    A receiver is a switched API route named by its app label, never a `scope:key`, so no receiver can
    hold a component's registry key (ruling l1, tap#1766).
    """
    from tap_cares.workflows.registry import workflow_registry

    return [
        kind
        for kind, registry in (
            ("collector", collector_registry),
            ("emitter", emitter_registry),
            ("action", action_registry),
            ("workflow", workflow_registry),
        )
        if kind != besides and registry.get_optional(registry_key) is not None
    ]


def _refuse_key_another_kind_holds(caller: str, kind: str, registry_key: str) -> None:
    """One registry key names one component, whichever kind registers first (req-tap-cares-action-node-4)."""
    held_by = kinds_holding(registry_key, besides=kind)
    if held_by:
        raise ImproperlyConfigured(
            f"{caller} {registry_key}: the key is already registered as {' and '.join(held_by)}; "
            "a registry key names one component"
        )


def register_emitter(
    key: str,
    cls: type[EmitterBase],
    *,
    scope: str,
    name: str,
    description: str,
) -> None:
    """Register an emitter capability: the read-only half of dual existence (req-tap-cares-v0-emitter-4).

    Writes no grid node (req-tap-plugin-load-v0-ready-readonly). `scope` is the plugin's stable
    slug, never inferred. Refuses, naming every problem, a class that is not an `EmitterBase`, lacks
    `EMITTER_VERSION` in its own body (or it is not an integer of 1 or more), lacks a positive
    `DEADLINE`, lacks `SECRET_KIND` / `SECRET_SCHEMA`, or whose run-configuration declaration is
    refused (req-tap-cares-runconfig-schema-4). A class may be registered under several keys.
    """
    problems = emitter_class_problems(cls)
    if problems:
        raise ImproperlyConfigured(f"register_emitter {scope}:{key}: " + "; ".join(problems))
    _refuse_key_another_kind_holds("register_emitter", "emitter", f"{scope}:{key}")
    emitter_registry.register(key, cls, scope=scope)
    _EMITTER_NODE_METADATA[f"{scope}:{key}"] = {"name": name, "description": description}


def get_emitter(emitter_key: str) -> type[EmitterBase]:
    """Return the emitter class registered under 'scope:key'."""
    from tap_cares.exceptions import EmitterNotFoundError

    try:
        return emitter_registry.get(emitter_key)
    except KeyError:
        raise EmitterNotFoundError(
            f"No emitter registered for key '{emitter_key}'. Registered: {emitter_registry.keys()}"
        ) from None


@requires_capability("cares.reconcile_emitters")
def reconcile_emitter_nodes() -> dict[str, int]:
    """Converge the grid's `Emitter` nodes on the registered emitters, in one batch.

    The sole writer of `Emitter` rows (req-tap-cares-v0-emitter-4), under the caller-bound actor
    (boot binds `tap_bootloader`). A missing row is created with a minted UUIDv7 id; a drifted
    `name`, `description`, `secret_kind`, `deadline` or `emitter_version` is patched;
    `emitter_registry` is identity and never patched. Idempotent. Returns `created` / `updated` /
    `unchanged` counts. Never retires a row: an emitter whose plugin is gone keeps its node and
    its run history, as collectors do.
    """
    from dataclasses import replace

    from tap_cares.models import Emitter
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    summary = {"created": 0, "updated": 0, "unchanged": 0}
    registered = emitter_registry.keys()
    if not registered:
        return summary
    existing: dict[str, Any] = {
        e.emitter_registry: e  # type: ignore[attr-defined]  # django-stubs: BaseModel manager
        for e in list(Emitter.objects.filter(emitter_registry__in=registered))
    }
    ops: list[WriteOperation] = []
    for qualified_key in registered:
        meta = _EMITTER_NODE_METADATA.get(qualified_key)
        if meta is None:
            raise ImproperlyConfigured(
                f"reconcile_emitter_nodes: emitter {qualified_key!r} is registered but has no node descriptor; "
                "register_emitter records both halves together, so a registration path bypassed it."
            )
        cls = emitter_registry.get(qualified_key)
        desired: dict[str, object] = {
            "name": meta["name"],
            "description": meta["description"],
            "secret_kind": cls.SECRET_KIND,
            "deadline_seconds": cls.DEADLINE.total_seconds(),
            "emitter_version": cls.__dict__["EMITTER_VERSION"],
        }
        row = existing.get(qualified_key)
        if row is None:
            ops.append(
                WriteOperation(
                    verb="create_node",
                    type_slug="emitter",
                    payload={**desired, "emitter_registry": qualified_key},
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
        return summary
    bound = get_caller_context() or CallerContext()
    labelled = replace(
        bound,
        batch_name="Reconcile emitter nodes",
        batch_description=(
            f"Converge the grid's Emitter nodes on the registered emitters: "
            f"{summary['created']} created, {summary['updated']} updated."
        ),
    )
    result = write_batch(  # TAP-AUTHZ-COV: runs under the caller-bound program actor; grid.write re-checked at the write backstop
        ops,
        caller_context=labelled,
        _internal_only_bypass=True,
    )
    if not result.success:
        failed = [(r.operation, [(e.code, e.message) for e in r.errors]) for r in result.results if not r.success]
        raise ImproperlyConfigured(
            f"reconcile_emitter_nodes: batch of {len(ops)} op(s) failed "
            f"(batch errors={[(e.code, e.message) for e in result.errors]}; op errors={failed})"
        )
    return summary


# --- Actions (spec-tap-cares-action.md) ---------------------------------------------------------
#
# The emitter's dual existence, copied as it stands: `register_action` at ready() writes no grid
# node (req-tap-cares-action-node-1).

action_registry: ScopedRegistry[type[ActionBase]] = ScopedRegistry(
    "action",
    validate_key=_validate_collector_token,
    validate_scope=_validate_collector_token,
    title="Action Registry",
    description="Scoped registry of registered tap_cares action classes.",
)

_ACTION_NODE_METADATA: dict[str, dict[str, str]] = {}


def action_has_self_test(cls: type) -> bool:
    """True when `cls` implements `self_test` itself rather than inheriting ActionBase's refusal."""
    return getattr(cls.self_test, "__func__", None) is not ActionBase.self_test.__func__  # type: ignore[attr-defined]


def _is_async(function: Any) -> bool:
    """True for a coroutine, async-generator or generator function: calling one runs none of its body."""
    return (
        inspect.iscoroutinefunction(function)
        or inspect.isasyncgenfunction(function)
        or inspect.isgeneratorfunction(function)
    )


def _takes_one_argument(bound: Any) -> bool:
    """True when the bound callable can be called with exactly one positional argument."""
    try:
        inspect.signature(bound).bind(object())
    except TypeError, ValueError:
        return False
    return True


def _takes_arguments(function: Any, count: int) -> bool:
    """True when the plain function can be called with exactly `count` positional arguments."""
    try:
        inspect.signature(function).bind(*([object()] * count))
    except TypeError, ValueError:
        return False
    return True


def action_class_problems(cls: type) -> list[str]:
    """Every reason registration refuses `cls` as an action (req-tap-cares-action-class-1, -2).

    Each missing declaration is named, and so is each choice made both ways: nothing is inferred
    from silence. The run-configuration and overlap declarations are `check_declaration`'s.

    TAP-IMPLEMENTS: req-tap-cares-action-class@d86c6c45cb0c/22c2bff79c7b (enforcement) —
        the registration-time check of an action class's declarations: every missing one named,
        both halves of a choice refused.
    """
    from datetime import timedelta

    from tap_cares.emitters.base import NO_SELF_TEST
    from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration

    if not (isinstance(cls, type) and issubclass(cls, ActionBase)):
        return [f"{cls!r} must be a subclass of ActionBase"]
    problems: list[str] = []
    if inspect.isabstract(cls):
        missing = ", ".join(sorted(cls.__abstractmethods__))
        problems.append(f"it is abstract ({missing} is not implemented); an action implements act(self, ctx)")
    else:
        # Overriding `act` with something that is not a method taking the context makes the class
        # concrete without making it runnable: core calls `instance.act(ctx)`.
        act = inspect.getattr_static(cls, "act", None)
        if not inspect.isfunction(act):
            problems.append(f"act is {act!r}; it must be a method act(self, ctx)")
        elif not _takes_arguments(act, 2):
            problems.append("act must take exactly one argument beside self, the run's context: act(self, ctx)")
        elif _is_async(act):
            problems.append(
                "act is async or a generator; core calls act(self, ctx) directly and neither awaits nor iterates it"
            )
    own = cls.__dict__.get("ACTION_VERSION")
    if "ACTION_VERSION" not in cls.__dict__:
        problems.append("ACTION_VERSION is not declared in the class's own body")
    elif type(own) is not int or own < 1:
        problems.append(f"ACTION_VERSION is {own!r}; it must be an integer of 1 or more")
    deadline = getattr(cls, "DEADLINE", None)
    if not isinstance(deadline, timedelta) or deadline <= timedelta(0):
        problems.append(f"DEADLINE is {deadline!r}; it must be a positive timedelta the author chooses")
    if hasattr(cls, "SECRET_KIND") or hasattr(cls, "SECRET_SCHEMA"):
        problems.append("it declares SECRET_KIND / SECRET_SCHEMA; an action declares a SECRET_KINDS mapping")
    if not hasattr(cls, "SECRET_KINDS") and not hasattr(cls, "SECRETS"):
        problems.append("it declares neither SECRET_KINDS nor SECRETS = NO_SECRETS; nothing is inferred from silence")
    elif hasattr(cls, "SECRET_KINDS") and not cls.SECRET_KINDS and not hasattr(cls, "SECRETS"):
        problems.append("SECRET_KINDS is empty; an action with no envelope kind declares SECRETS = NO_SECRETS")
    declared_none = getattr(cls, "SELF_TEST", None) is NO_SELF_TEST
    static_self_test = inspect.getattr_static(cls, "self_test", None)
    if not isinstance(static_self_test, classmethod):
        # `self_test = None`, a plain function or a staticmethod is not an implementation: phase 1
        # calls it as `cls.self_test(config)`.
        problems.append(
            f"self_test is {static_self_test!r}; it must be a classmethod self_test(cls, config), "
            "or be left out with SELF_TEST = NO_SELF_TEST declared"
        )
    elif action_has_self_test(cls) and not _takes_one_argument(cls.self_test):
        problems.append("self_test must take exactly one argument beside cls, the run's config: self_test(cls, config)")
    elif action_has_self_test(cls) and _is_async(static_self_test.__func__):
        problems.append(
            "self_test is async or a generator; core calls self_test(cls, config) directly and neither awaits nor iterates it"
        )
    elif action_has_self_test(cls) and declared_none:
        problems.append("it implements self_test and also declares SELF_TEST = NO_SELF_TEST; choose one")
    elif not action_has_self_test(cls) and not declared_none:
        problems.append("it neither implements self_test(cls, config) nor declares SELF_TEST = NO_SELF_TEST")
    try:
        check_declaration(cls)
    except ConfigurationDeclarationError as exc:
        problems.append(str(exc))
    return problems


def register_action(
    key: str,
    cls: type[ActionBase],
    *,
    scope: str,
    name: str,
    description: str,
) -> None:
    """Register an action: the read-only half of dual existence (req-tap-cares-action-node-1).

    Writes no grid node (req-tap-plugin-load-v0-ready-readonly). `scope` is the plugin's stable
    slug, never inferred. Refuses, naming every problem, a class `action_class_problems` rejects.
    A class may be registered under several keys.
    """
    problems = action_class_problems(cls)
    # One registry key names one component: the configuration service, the form and a boot profile
    # entry find a component by its key, and a key held by two kinds would let one be read as the other.
    held_by = kinds_holding(f"{scope}:{key}", besides="action")
    if held_by:
        problems.append(f"the key is already registered as {' and '.join(held_by)}; a registry key names one component")
    if problems:
        raise ImproperlyConfigured(f"register_action {scope}:{key}: " + "; ".join(problems))
    action_registry.register(key, cls, scope=scope)
    _ACTION_NODE_METADATA[f"{scope}:{key}"] = {"name": name, "description": description}


def get_action(action_key: str) -> type[ActionBase]:
    """Return the action class registered under 'scope:key'."""
    from tap_cares.exceptions import ActionNotFoundError

    try:
        return action_registry.get(action_key)
    except KeyError:
        raise ActionNotFoundError(
            f"No action registered for key '{action_key}'. Registered: {action_registry.keys()}"
        ) from None


@requires_capability("cares.reconcile_actions")
def reconcile_action_nodes() -> dict[str, int]:
    """Converge the grid's `Action` nodes on the registered actions, in one batch.

    The sole writer of `Action` rows (req-tap-cares-action-node), under the caller-bound actor (boot
    binds `tap_bootloader`). A missing row is created with a minted UUIDv7 id; a drifted `name`,
    `description`, `secret_kinds`, `deadline_seconds` or `action_version` is patched;
    `action_registry` is identity and never patched. Idempotent: a second call with nothing changed
    writes nothing. Returns `created` / `updated` / `unchanged` counts. Never retires a row: an
    action whose plugin is gone keeps its node and its run history, as collectors and emitters do.

    TAP-IMPLEMENTS: req-tap-cares-action-node@50ec083c5021/cc68c8b91c43 (derivation) —
        the sole writer of `Action` rows: one node per registered key, carrying the table's fields,
        converged idempotently.
    """
    from dataclasses import replace

    from tap_cares.models import Action
    from tap_cares.run_configuration import check_declaration
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    summary = {"created": 0, "updated": 0, "unchanged": 0}
    registered = action_registry.keys()
    if not registered:
        return summary
    existing: dict[str, Any] = {
        a.action_registry: a  # type: ignore[attr-defined]  # django-stubs: BaseModel manager
        for a in list(Action.objects.filter(action_registry__in=registered))
    }
    ops: list[WriteOperation] = []
    for qualified_key in registered:
        meta = _ACTION_NODE_METADATA.get(qualified_key)
        if meta is None:
            raise ImproperlyConfigured(
                f"reconcile_action_nodes: action {qualified_key!r} is registered but has no node descriptor; "
                "register_action records both halves together, so a registration path bypassed it."
            )
        cls = action_registry.get(qualified_key)
        desired: dict[str, object] = {
            "name": meta["name"],
            "description": meta["description"],
            # The declared kinds by name, sorted so the stored list has one order; [] for NO_SECRETS.
            "secret_kinds": sorted(check_declaration(cls).secret_kinds),
            "deadline_seconds": cls.DEADLINE.total_seconds(),
            "action_version": cls.__dict__["ACTION_VERSION"],
        }
        row = existing.get(qualified_key)
        if row is None:
            ops.append(
                WriteOperation(
                    verb="create_node",
                    type_slug="action",
                    payload={**desired, "action_registry": qualified_key},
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
        return summary
    bound = get_caller_context() or CallerContext()
    labelled = replace(
        bound,
        batch_name="Reconcile action nodes",
        batch_description=(
            f"Converge the grid's Action nodes on the registered actions: "
            f"{summary['created']} created, {summary['updated']} updated."
        ),
    )
    result = write_batch(  # TAP-AUTHZ-COV: runs under the caller-bound program actor; grid.write re-checked at the write backstop
        ops,
        caller_context=labelled,
        _internal_only_bypass=True,
    )
    if not result.success:
        failed = [(r.operation, [(e.code, e.message) for e in r.errors]) for r in result.results if not r.success]
        raise ImproperlyConfigured(
            f"reconcile_action_nodes: batch of {len(ops)} op(s) failed "
            f"(batch errors={[(e.code, e.message) for e in result.errors]}; op errors={failed})"
        )
    return summary
