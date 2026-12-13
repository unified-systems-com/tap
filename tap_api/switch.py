"""Reading and flipping the route switch (req-tap-api-route-switch).

:func:`is_serving` is the live reader tap_api hands ``tap_auth`` for each switched mount: it reads the
row on every call, so a flip takes effect on the next request with no restart (-2). No row means off,
and so does any failure to read it: off fails closed.

:func:`set_serving` is a person's writer. Switching on runs the app's ``api_route_preflight()`` first and
refuses while it reports any problem (-4); switching off never runs it.

:func:`set_serving_from_record` and :func:`clear_serving_from_record` are a boot record's writers
(req-boot-api-routes): the same preflight, no capability check, and the flip stored as the record's act.
All three store through :func:`_store`, the one place a row is written.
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

    TAP-IMPLEMENTS: req-tap-api-route-switch@3f872b6a0ba0/f79523b3f81a (derivation) — the live, fail-closed reader tap_auth consults on every request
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
    TAP-IMPLEMENTS: req-tap-api-route-switch@3f872b6a0ba0/e8b7e5256e42 (enforcement) — the one writer: preflight before on, history records who
    """
    mount = _switched_mount(label)
    if serving:
        problems = list(mount.app_config.api_route_preflight())
        if problems:
            raise SwitchRefused(f"/api/{label}/ stays off: its preflight reports {len(problems)} problem(s)", problems)
    return _store(label, serving, user=user, record_act=None)


def set_serving_from_record(
    label: str, *, actor: Any, act: dict[str, Any], may_switch_on: bool = True
) -> tuple[SwitchResult, list[str]]:
    """Switch ``/api/<label>/`` as a boot record declares it, and say what the preflight reported.

    The record's act in an operator's place (req-boot-record-operator): no capability is checked,
    because the record is trusted as code is (req-boot-trust), and the flip is stored with ``act``
    (the profile id, the record's digest, the boot run and the source of the list) beside ``actor``.
    The app's preflight runs exactly as for a person and cannot be skipped. Unlike the command, a
    preflight that reports problems ends with the route OFF whatever it was before
    (req-boot-api-routes-6): a record never keeps serving a route it can no longer vouch for.

    A preflight that raises is a refusal too, reported as one problem naming the exception's type.
    The exception's own text is never logged or returned: a hook's error may quote what it read.

    ``may_switch_on=False`` is for a boot whose earlier phase failed, where the record's settings may
    not have been applied: a passing preflight then leaves the route exactly as it was (on stays on,
    off stays off), and only a failing one changes it, to off.

    Returns the stored result and the preflight's problems (empty when the route is on).
    Raises :class:`SwitchRefused` for a label with no switched mount.
    """
    mount = _switched_mount(label)
    try:
        problems = [str(p) for p in mount.app_config.api_route_preflight()]
    except Exception as exc:
        # A preflight that raises has vouched for nothing. It is a refusal like any reported problem,
        # so the route ends off and the caller goes on to the other mounts.
        logger.error("[a1f2] /api/%s/ preflight raised %s; the route is switched off", label, type(exc).__name__)
        problems = [f"its preflight raised {type(exc).__name__}"]
    if not problems and not may_switch_on:
        return SwitchResult(label, is_serving(label), changed=False), problems
    return _store(label, not problems, user=actor, record_act=act), problems


def clear_serving_from_record(label: str, *, actor: Any, act: dict[str, Any]) -> SwitchResult:
    """Switch ``/api/<label>/`` off because a record's effective route list omits it (req-boot-api-routes-8)."""
    _switched_mount(label)
    return _store(label, False, user=actor, record_act=act)


def _store(label: str, serving: bool, *, user: Any, record_act: dict[str, Any] | None) -> SwitchResult:
    """Write one switch row and its history. An unchanged state writes nothing."""
    from django.db import transaction

    from tap_api.models import ApiRoute

    with transaction.atomic():
        row = ApiRoute.objects.select_for_update().filter(app_label=label).first()
        if row is not None and row.serving == serving:
            return SwitchResult(label, serving, changed=False)
        if row is None:
            row = ApiRoute(app_label=label)
        row.serving = serving
        row.record_act = record_act
        row._history_user = user  # type: ignore[attr-defined]
        row.save()
    by = f"boot record {record_act.get('profile')}" if record_act else getattr(user, "username", "?")
    logger.info("[a1f1] /api/%s/ switched %s by %s", label, "on" if serving else "off", by)
    return SwitchResult(label, serving, changed=True)
