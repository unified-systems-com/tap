"""Reading and flipping the route switch (req-tap-api-route-switch).

:func:`is_serving` is the live reader tap_api hands ``tap_auth`` for each switched mount: it reads the
row on every call, so a flip takes effect on the next request with no restart (-2). No row means off,
and so does any failure to read it: off fails closed.

:func:`set_serving` is the one writer. Switching on runs the app's ``api_route_preflight()`` first and
refuses while it reports any problem (-4); switching off never runs it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from tap_auth.enforcement import requires_capability

logger = logging.getLogger(__name__)

#: Who may flip a route switch. Routes replace receiver activation (ruling l1), so the capability that
#: activated receivers switches routes.
SWITCH_CAPABILITY: Final = "cares.activate_receivers"


class SwitchRefused(Exception):
    """``api_route on`` refused: the label is not a switched mount, or its preflight reports problems."""

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        super().__init__(message)
        self.problems = list(problems or [])


def is_serving(label: str) -> bool:
    """Whether ``/api/<label>/`` serves its gated operations right now. Fails closed.

    TAP-IMPLEMENTS: req-tap-api-route-switch@6e780780ebb7/f79523b3f81a (derivation) — the live, fail-closed reader tap_auth consults on every request
    """
    from tap_api.models import ApiRoute

    try:
        return ApiRoute.objects.filter(app_label=label, serving=True).exists()
    except Exception as exc:  # a read fault is off, never on
        logger.error("[a1f0] route switch read failed for %s: %s", label, type(exc).__name__)
        return False


def serving_reader(label: str) -> Callable[[], bool]:
    """A zero-argument reader for one mount, as ``tap_auth.route_credentials`` takes it."""

    def _read() -> bool:
        return is_serving(label)

    _read.__name__ = f"is_serving_{label}"
    return _read


@dataclass(frozen=True)
class SwitchResult:
    label: str
    serving: bool
    changed: bool


def _switched_mount(label: str) -> Any:
    from tap_api.mounts import installed_mounts

    for mount in installed_mounts():
        if mount.label == label:
            if not mount.switched:
                raise SwitchRefused(f"/api/{label}/ is session-only and has no route switch")
            return mount
    raise SwitchRefused(f"no installed app mounts a router at /api/{label}/")


@requires_capability(SWITCH_CAPABILITY, operation="api_route")
def set_serving(label: str, serving: bool, *, user: Any) -> SwitchResult:
    """Switch ``/api/<label>/`` on or off as ``user``, recorded in the row's history.

    Raises :class:`SwitchRefused` for a label with no switched mount, or, when switching on, for a
    preflight that reports problems (each one named).
    TAP-IMPLEMENTS: req-tap-api-route-switch@6e780780ebb7/289be975083c (enforcement) — the one writer: preflight before on, history records who
    """
    from django.db import transaction

    from tap_api.models import ApiRoute

    mount = _switched_mount(label)
    if serving:
        problems = list(mount.app_config.api_route_preflight())
        if problems:
            raise SwitchRefused(f"/api/{label}/ stays off: its preflight reports {len(problems)} problem(s)", problems)
    with transaction.atomic():
        row = ApiRoute.objects.select_for_update().filter(app_label=label).first()
        if row is not None and row.serving == serving:
            return SwitchResult(label, serving, changed=False)
        if row is None:
            row = ApiRoute(app_label=label)
        row.serving = serving
        row._history_user = user  # type: ignore[attr-defined]
        row.save()
    logger.info("[a1f1] /api/%s/ switched %s by %s", label, "on" if serving else "off", getattr(user, "username", "?"))
    return SwitchResult(label, serving, changed=True)
