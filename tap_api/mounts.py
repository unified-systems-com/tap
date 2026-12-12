"""Which apps hand tap_api a router, and what each mount accepts (spec-tap-api-v0).

Governed by ``tap_api/specs/spec-tap-api-v0.md``: req-tap-api-router-hook, req-tap-api-reserved-labels,
req-tap-api-credentials and req-tap-api-route-switch. The spec wins over this code.

:func:`resolve_mounts` is the one resolver. The URLconf build (:func:`tap_api.api.build_api`) mounts what
it returns, and :func:`switched_labels` reads the same result for boot's reconcile, which creates a
``Receiver`` node per switched mount (tap_cares; agreed with hard-things, tap#1766 receiver half). The
two cannot disagree. Resolving touches no database and registers nothing.

Every operation's auth is read *after* Ninja's router and operation inheritance is resolved, by binding
the router to a throwaway probe API whose default is ``SESSION``. Ninja 1.6 binds a router template to
any number of APIs, cloning its operations each time, so the probe changes nothing the real mount sees.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured

from tap.flaws import HANDLING_REFUSE_BOOT, AppFlaw

logger = logging.getLogger(__name__)

#: Labels no app may take: they are tap_api's own paths under ``/api/`` (req-tap-api-reserved-labels-2).
#: ``openapi.json`` is not a valid app label, but it is listed so the one constant names every reserved
#: path segment that the URLconf serves.
DOCS_SEGMENT: Final = "docs"
OPENAPI_SEGMENT: Final = "openapi.json"
V1_SEGMENT: Final = "v1"
RESERVED_LABELS: Final[frozenset[str]] = frozenset({DOCS_SEGMENT, OPENAPI_SEGMENT, V1_SEGMENT})

#: The ``AppConfig`` hooks a switched mount's app declares (req-tap-api-credentials, req-tap-api-route-switch).
SIGNED_SCHEME_HOOK: Final = "api_signed_request_scheme"
PREFLIGHT_HOOK: Final = "api_route_preflight"


@dataclass(frozen=True)
class Mount:
    """One app's router, mounted at ``/api/<label>/``."""

    label: str
    tag: str
    router: Any
    app_config: Any
    #: The union of credential kinds the router's operations accept.
    kinds: frozenset[str]

    @property
    def prefix(self) -> str:
        """The mount, exact, trailing slash kept: ``/api/<label>/``."""
        return f"/api/{self.label}/"

    @property
    def switched(self) -> bool:
        """Whether any operation accepts a kind other than the session: such a mount has a route switch."""
        return bool(self.kinds - {"session"})


def _refuse(invariant_id: str, message: str, **fields: Any) -> ImproperlyConfigured:
    """Report a refuse-boot ``AppFlaw`` and return the exception that is the refusal (spec-tap-flaw-v0)."""
    AppFlaw.report(
        invariant_id=invariant_id,
        tags=["integration"],
        handling=HANDLING_REFUSE_BOOT,
        message=message,
        logger=logger,
        **fields,
    )
    return ImproperlyConfigured(message)


def _operation_name(path: str, operation: Any) -> str:
    methods = ",".join(sorted(getattr(operation, "methods", []) or []))
    view = getattr(getattr(operation, "view_func", None), "__name__", "?")
    return f"{methods} {path} ({view})"


def operation_kinds(label: str, router: Any) -> frozenset[str]:
    """The union of kinds ``router``'s operations accept, after inheritance; refuses a bad declaration.

    Each operation's effective auth must be exactly one callback whose type is exactly
    :class:`tap_auth.ninja_auth.Accepts` (req-tap-api-credentials-2, -4, -5; deferred item 2 of #1783:
    several callbacks compose badly, because a session callback can refuse an explicit credential before
    a bearer callback runs). ``auth=None`` and ``auth=[]`` are both refused: no operation handed over
    through the hook is public.
    TAP-IMPLEMENTS: req-tap-api-credentials@14f25801da6e/16649bedee7c (enforcement) — refuses at mount any operation whose effective auth is not exactly one Accepts
    """
    from ninja import NinjaAPI

    from tap_auth.ninja_auth import SESSION, Accepts

    probe = NinjaAPI(
        auth=SESSION,
        urls_namespace=f"tap-api-probe-{label}",
        docs_url=None,
        openapi_url=None,
    )
    probe.add_router(f"/{label}/", router)
    kinds: set[str] = set()
    for bound in probe._get_bound_routers():
        for path, path_view in bound.path_operations.items():
            for operation in path_view.operations:
                callbacks = list(operation.auth_callbacks or [])
                name = _operation_name(path, operation)
                if not callbacks:
                    raise _refuse(
                        "api_operation_auth",
                        f"app {label!r}: operation {name} declares no auth (auth=None or auth=[]); "
                        "every /api operation declares tap_auth Accepts(...) or takes the SESSION default",
                        app_label=label,
                        operation=name,
                    )
                if len(callbacks) != 1:
                    raise _refuse(
                        "api_operation_auth",
                        f"app {label!r}: operation {name} declares {len(callbacks)} auth callbacks; "
                        "declare exactly one Accepts(*kinds) naming every kind it takes",
                        app_label=label,
                        operation=name,
                    )
                callback = callbacks[0]
                if type(callback) is not Accepts:
                    raise _refuse(
                        "api_operation_auth",
                        f"app {label!r}: operation {name} uses auth {type(callback).__name__}; "
                        "only tap_auth.ninja_auth.Accepts (not a subclass) is allowed",
                        app_label=label,
                        operation=name,
                    )
                kinds |= callback.credential_kinds
    return frozenset(kinds)


def resolve_mounts(app_configs: Iterable[Any]) -> list[Mount]:
    """Every installed app that hands over a router, in installed-app order, with its kinds checked.

    Raises ``ImproperlyConfigured`` (with a refuse-boot ``AppFlaw``) for a reserved label, a bad auth
    declaration, a signed-request hook that does not match the router's kinds, or a switched mount whose
    app has no ``api_route_preflight()``.
    TAP-IMPLEMENTS: req-tap-api-router-hook@95774f975b1c/9090801c4c77 (derivation) — the one place that decides which apps mount and with what, for the URLconf and for reconcile
    TAP-IMPLEMENTS: req-tap-api-reserved-labels@145fea6a7cfc/9090801c4c77 (enforcement) — refuses boot for an app that takes a reserved label
    """
    mounts: list[Mount] = []
    for app_config in app_configs:
        label = app_config.label
        # Checked before the hook: holding a reserved label refuses boot whether or not the app hands over
        # a router, so adding one later can never be what changes whether the instance boots.
        if label in RESERVED_LABELS:
            raise _refuse(
                "api_reserved_label",
                f"app {app_config.name!r} has the label {label!r}, which tap_api reserves for /api/{label}",
                app=app_config.name,
                label=label,
            )
        hook = getattr(app_config, "get_api_router", None)
        if not callable(hook):
            continue
        router = hook()
        if router is None:
            continue
        kinds = operation_kinds(label, router)
        has_scheme_hook = callable(getattr(app_config, SIGNED_SCHEME_HOOK, None))
        if ("signed_request" in kinds) != has_scheme_hook:
            raise _refuse(
                "api_signed_scheme_hook",
                f"app {label!r}: {SIGNED_SCHEME_HOOK}() is required exactly when an operation accepts signed_request",
                app_label=label,
            )
        mount = Mount(
            label=label,
            tag=str(app_config.verbose_name) if app_config.verbose_name else label,
            router=router,
            app_config=app_config,
            kinds=kinds,
        )
        if mount.switched and not callable(getattr(app_config, PREFLIGHT_HOOK, None)):
            raise _refuse(
                "api_preflight_missing",
                f"app {label!r} serves a switched mount but declares no {PREFLIGHT_HOOK}(); "
                "return [] if there is nothing to check",
                app_label=label,
            )
        mounts.append(mount)
    return mounts


def installed_mounts() -> list[Mount]:
    """:func:`resolve_mounts` over the installed apps."""
    from django.apps import apps

    return resolve_mounts(apps.get_app_configs())


def switched_labels() -> tuple[str, ...]:
    """The labels of installed apps whose mount has a route switch, in installed-app order.

    For boot's reconcile (tap_cares creates one ``Receiver`` node per label). It builds no URLconf,
    registers nothing with tap_auth, and touches no database.
    """
    return tuple(m.label for m in installed_mounts() if m.switched)
