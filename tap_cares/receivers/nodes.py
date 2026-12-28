"""The Receiver node of each switched API route, and the route's settings (req-tap-cares-receiver-node).

Receivers became ``tap_api`` routes (ruling l1, unified-systems-com/tap#1766). What tap_cares keeps of
them is one ``Receiver`` node per switched mount, keyed by the mount's app label: the target of the
route's run configuration and the source of its opt-in reception jobs.

- :func:`reconcile_receiver_nodes` converges the nodes on ``tap_api.mounts.switched_labels()``. Boot
  runs it beside the collector, emitter and action reconciles.
- :func:`route_declaration` reads a route's settings declaration from its app's
  ``api_route_settings()`` hook, which every app with a switched mount defines: ``None`` declares no
  settings, otherwise a class carrying the collector-style declaration (req-tap-api-route-switch-5).
- :func:`route_settings` is what a route reads on each request: its one live configuration's settings,
  or ``None``.

Spec: tap_cares/specs/spec-tap-cares-receiver.md
"""

from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import replace
from typing import Any, Final, cast

from django.core.exceptions import ImproperlyConfigured

from tap.flaws import HANDLING_REFUSE_BOOT, AppFlaw

logger = logging.getLogger(__name__)

#: The ``AppConfig`` hook every app with a switched mount defines (req-tap-api-route-switch-5).
SETTINGS_HOOK: Final = "api_route_settings"
#: The capability the receiver actor's own bookkeeping is authorized for (req-tap-cares-receiver-actor).
RECORD_RECEPTIONS: Final = "cares.record_receptions"
CONFIGURES: Final = "CONFIGURES"


class RouteSettingsError(ImproperlyConfigured):
    """A switched mount's app declares no ``api_route_settings()``, or a declaration that is refused."""


def _refuse(label: str, message: str) -> RouteSettingsError:
    """Report a refuse-boot ``AppFlaw`` and return the exception that is the refusal, as tap_api's mount does."""
    AppFlaw.report(
        invariant_id="api_route_settings",
        tags=["integration"],
        handling=HANDLING_REFUSE_BOOT,
        message=message,
        logger=logger,
        app_label=label,
    )
    return RouteSettingsError(message)


def switched_mounts() -> list[Any]:
    """The installed mounts that have a route switch, in installed-app order (``tap_api.mounts``)."""
    from tap_api.mounts import installed_mounts

    return [m for m in installed_mounts() if m.switched]


def declaration_of(app_config: Any) -> Any:
    """The settings declaration ``app_config`` makes for its route, or ``None`` for a route with no settings.

    Raises :class:`RouteSettingsError` when the app defines no ``api_route_settings()`` (nothing
    defaults it), or when the class it returns is refused by ``check_declaration``. A route makes no
    overlap declaration (a request is not a scheduled run), so the class is checked on a view that
    supplies both as ``False``.

    TAP-IMPLEMENTS: req-tap-cares-receiver-settings@a0230a10d35d/9c9fac184ebf (enforcement) — every switched mount's app declares its settings, or declares it has none.
    """
    from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration

    label = app_config.label
    hook = getattr(app_config, SETTINGS_HOOK, None)
    if not callable(hook):
        raise _refuse(
            label,
            f"app {label!r} serves a switched mount but declares no {SETTINGS_HOOK}(); "
            "return None if the route has no settings",
        )
    cls = hook()
    if cls is None:
        return None
    if not isinstance(cls, type):
        raise _refuse(label, f"app {label!r}: {SETTINGS_HOOK}() returned {cls!r}; return None or a declaration class")
    view = type(
        cls.__name__,
        (cls,),
        {"OVERLAP_WITHIN_CONFIGURATION": False, "OVERLAP_ACROSS_CONFIGURATIONS": False, "__module__": cls.__module__},
    )
    try:
        return check_declaration(view)
    except ConfigurationDeclarationError as exc:
        raise _refuse(label, f"app {label!r}: {SETTINGS_HOOK}() {exc}") from exc


def route_declaration(api_label: str) -> Any:
    """The settings declaration of the switched route ``/api/<api_label>/``, or ``None`` when it has none.

    Raises ``LookupError`` when no installed app serves a switched mount under that label, and
    :class:`RouteSettingsError` as :func:`declaration_of` does.
    """
    for mount in switched_mounts():
        if mount.label == api_label:
            return declaration_of(mount.app_config)
    raise LookupError(f"no installed app serves a switched mount at /api/{api_label}/")


def reconcile_receiver_nodes() -> dict[str, int]:
    """Converge the grid's ``Receiver`` nodes on the switched mounts, in one batch.

    The sole writer of ``Receiver`` rows. Core's own bookkeeping, so it runs as the shared receiver
    actor (``tap_cares.receiver``), authorized once at its top for ``cares.record_receptions``
    (req-tap-cares-receiver-actor), on the trusted-internal batch path. Every switched mount's settings
    declaration is checked first, so an app that declares none refuses boot before anything is written.
    A missing node is created with a minted id; a drifted name or description is patched; ``api_label``
    is identity. A node whose label no longer serves a switched mount is kept and logged, never retired:
    a retirement needs ``grid.delete``, which the receiver actor does not hold, and the node may still
    carry an operator's configuration (as a collector's node outlives its plugin). Idempotent.

    TAP-IMPLEMENTS: req-tap-cares-receiver-node@919329d3add0/69f67b1f04d2 (derivation) — the sole writer of Receiver rows,
        converged from tap_api's switched mounts as the shared receiver actor.
    """
    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.enforcement import authorized
    from tap_cares.models import Receiver
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    mounts = switched_mounts()
    for mount in mounts:
        declaration_of(mount.app_config)
    summary = {"created": 0, "updated": 0, "unchanged": 0, "unswitched": 0}
    desired: dict[str, dict[str, str]] = {
        m.label: {
            "name": m.tag,
            "description": f"The API route /api/{m.label}/, accepting {', '.join(sorted(m.kinds))}.",
        }
        for m in mounts
    }
    existing: dict[str, Any] = {
        r.api_label: r  # type: ignore[attr-defined]  # django-stubs: BaseModel manager
        for r in list(Receiver.objects.all())
    }
    if not desired and not existing:
        return summary
    actor = get_builtin_actor(RECEIVER)
    caller = CallerContext(user=actor)
    with (
        acting_as(actor),
        authorized(caller, RECORD_RECEPTIONS, operation="tap_cares.receiver.reconcile"),
    ):
        ops: list[WriteOperation] = []
        for label, fields in desired.items():
            row = existing.get(label)
            if row is None:
                ops.append(
                    WriteOperation(
                        verb="create_node",
                        type_slug="receiver",
                        payload={**fields, "api_label": label},
                        entity_id=uuid.uuid7(),
                    )
                )
                summary["created"] += 1
                continue
            drift = {k: v for k, v in fields.items() if getattr(row, k) != v}
            if drift:
                ops.append(WriteOperation(verb="patch_node", target=row.entity_id, payload=drift))
                summary["updated"] += 1
            else:
                summary["unchanged"] += 1
        for label in sorted(set(existing) - set(desired)):
            logger.warning("[6d2f] receiver %s serves no switched mount on this instance; its node is kept", label)
            summary["unswitched"] += 1
        if not ops:
            return summary
        labelled = replace(
            caller,
            batch_name="Reconcile receiver nodes",
            batch_description=(
                "Converge the grid's Receiver nodes on tap_api's switched mounts: "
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
    return summary


def route_settings(api_label: str) -> dict[str, Any] | None:
    """The settings of the route ``/api/<api_label>/``, read live on each call (req-tap-api-route-switch-5).

    A route with operator settings reads them here on every request, so a saved configuration takes
    effect on the next request with no restart. The value is a copy of the settings of the one live
    ``RunConfiguration`` that ``CONFIGURES`` the label's live ``Receiver`` node. ``None`` when:

    - the app's ``api_route_settings()`` returns ``None`` (the route has no settings);
    - there is no live node, or not exactly one live configuration of it;
    - the stored settings fail the declaration's schema at its current version. Settings stamped with an
      older schema version are carried forward by the declaration's own steps first (``migrate_settings``,
      as a collector's run does at its start), so a version bump never strands a valid configuration; a
      newer stamp, a missing step or a step that fails gives ``None`` (#1807 review);
    - anything raises while reading: only the exception's class is logged, and a read fault is off,
      as ``tap_api.switch.is_serving``'s is.

    It never raises and applies no default: a route treats ``None`` as unconfigured.

    TAP-IMPLEMENTS: req-tap-cares-receiver-settings@a0230a10d35d/b5004af57821 (derivation) — a route's settings, read live from its one configuration.
    """
    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext

    try:
        # A route's settings are core's own configuration, not data the caller reads: they are read as the
        # shared receiver actor, authorized once at the top for grid.read, never under the request's caller.
        # So a bearer token whose human lacks grid.read, or whose ceiling does not cover it, still gets its
        # route's settings (tap#1762 item 13; found by mcp-build on mcp-tap#4).
        actor = get_builtin_actor(RECEIVER)
        with (
            acting_as(actor),
            authorized(
                CallerContext(user=actor, scope_ceiling=None), READ_CAPABILITY, operation="tap_cares.route_settings"
            ),
        ):
            return _route_settings(api_label)
    except Exception as exc:  # a read fault is unconfigured, never a guess
        logger.error("[6d2e] route settings read failed for %s: %s", api_label, type(exc).__name__)
        return None


def _route_settings(api_label: str) -> dict[str, Any] | None:
    from tap_cares.models import Receiver, RunConfiguration
    from tap_cares.run_configuration import SettingsInvalidError, migrate_settings, validation_errors
    from tap_grid.models import Edge

    declaration = route_declaration(api_label)
    if declaration is None:
        return None
    node = Receiver.objects.filter(api_label=api_label).first()
    if node is None:
        return None
    configs = cast(
        "list[RunConfiguration]",
        list(
            RunConfiguration.objects.filter(
                entity_id__in=Edge.objects.filter(  # type: ignore[misc]
                    to_entity_id=node.entity_id, edge_type=CONFIGURES, entity__deleted_at__isnull=True
                ).values("from_entity_id"),
            )[:2]
        ),
    )
    if len(configs) != 1:
        return None
    config = configs[0]
    settings = config.settings
    # Saved under this declaration at all: the same configurability, and at the same schema version the same
    # schema ($id). A schema replaced without a version bump, or a changed configurability, is not this
    # declaration's, so its settings are not served even if they happen to validate (tap#1762 item 11). An
    # older version is the declaration's own CONFIG_MIGRATIONS' to carry, whatever its $id was.
    if config.configurability != declaration.configurability:
        return None
    if (
        declaration.configurable
        and config.schema_version == declaration.schema_version
        and config.schema_id != declaration.schema_id
    ):
        return None
    if declaration.configurable and config.schema_version != declaration.schema_version:
        try:
            # Validates against the current schema too, so the check below re-confirms it.
            # An unstamped row (None) is no version: migrate_settings refuses 0, so it reads as None.
            settings = migrate_settings(declaration, dict(settings), config.schema_version or 0)
        except SettingsInvalidError:
            return None
    if validation_errors(declaration, settings):
        return None
    return copy.deepcopy(dict(settings))


class RouteConfigurationAmbiguous(LookupError):
    """A route has more than one live configuration, so a reception's write identity cannot name one (Q375)."""

    code = "route_configuration_ambiguous"


def route_configuration_id(api_label: str) -> uuid.UUID | None:
    """The entity id of the one live ``RunConfiguration`` that ``CONFIGURES`` the route's ``Receiver``.

    Part of a reception's write identity (req-grift-yield rule 1, owner ruling Q372: "caller plus
    config"). ``None`` when the route has no live node or no live configuration.

    Raises:
        RouteConfigurationAmbiguous: The route has more than one live configuration, so no one
            configuration is the reception's; the write is refused rather than recorded as having
            none (owner ruling Q375, 2026-12-28: "375 refuse").
    """
    from tap_cares.models import Receiver, RunConfiguration
    from tap_grid.models import Edge

    node = Receiver.objects.filter(api_label=api_label).first()
    if node is None:
        return None
    ids = list(
        RunConfiguration.objects.filter(
            entity_id__in=Edge.objects.filter(  # type: ignore[misc]
                to_entity_id=node.entity_id, edge_type=CONFIGURES, entity__deleted_at__isnull=True
            ).values("from_entity_id"),
        ).values_list("entity_id", flat=True)[:2]
    )
    if len(ids) > 1:
        raise RouteConfigurationAmbiguous(
            f"route /api/{api_label}/ has more than one live run configuration, so a reception cannot name the one "
            "it writes under; remove all but one CONFIGURES edge to its Receiver (req-grift-yield rule 1, Q375)"
        )
    return cast("uuid.UUID", ids[0]) if ids else None
