"""The boot record's ``api`` section: which mounts serve non-session credentials (req-boot-api-routes).

``tap_api`` owns the reading and the applying; the bootloader carries the section and calls this after
the record's run configurations are applied, so a route's own settings exist when its preflight runs.

The list rides the boot-variable ladder (req-boot-variable-resolution): ``TAP_BOOT_API__ROUTES``, a
comma-separated list of app labels, wins over the record's ``api.routes``. Where no layer supplies a
list, nothing is switched. Where one does, it is the whole truth: every named mount is switched on
through its app's preflight, and every other switched mount is switched off (D3, owner ruling
2026-12-13, Q86).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final

from tap.preboot import env_var_name, resolve_var

logger = logging.getLogger(__name__)

SECTION: Final = "api"
KEY_ROUTES: Final = "routes"


class RouteListError(Exception):
    """The effective route list cannot be applied as written. Raised before anything is switched."""


@dataclass(frozen=True)
class EffectiveRoutes:
    """The route list boot applies, and the layer it came from (``env`` or ``profile``)."""

    labels: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class RouteOutcome:
    """What boot did with one switched mount."""

    label: str
    named: bool
    serving: bool
    changed: bool
    problems: tuple[str, ...] = ()

    @property
    def refused(self) -> bool:
        """A named route the preflight would not vouch for: it is off, and the API step fails."""
        return self.named and bool(self.problems)

    @property
    def held(self) -> bool:
        """A named route whose preflight passed but which this boot was not allowed to switch on."""
        return self.named and not self.problems and not self.serving


def routes_from_section(section: dict[str, Any] | None) -> EffectiveRoutes | None:
    """Resolve ``api.routes`` through the env > record ladder; None when no layer supplies a list.

    A blank ``TAP_BOOT_API__ROUTES`` counts as absent and falls through to the record
    (``resolve_var``), so the environment cannot spell an empty list: only a record's ``"routes": []``
    is the list that switches every mount off. A variable that is set but names no label (only commas
    and spaces) is refused, never read as that empty list.
    """
    flat = {KEY_ROUTES: section[KEY_ROUTES]} if isinstance(section, dict) and KEY_ROUTES in section else None
    resolved = resolve_var(SECTION, KEY_ROUTES, profile_section=flat, default=None)
    if resolved.source == "default":
        return None
    if resolved.source == "env":
        labels = [part.strip() for part in str(resolved.value).split(",") if part.strip()]
        if not labels:
            raise RouteListError(
                f"{env_var_name(SECTION, KEY_ROUTES)} is set but names no app label; unset it, or name the "
                'routes to serve. Only a record\'s "routes": [] switches every route off.'
            )
    else:
        raw = resolved.value
        if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
            raise RouteListError("api.routes must be a list of app labels")
        labels = list(raw)
    repeated = sorted({label for label in labels if labels.count(label) > 1})
    if repeated:
        raise RouteListError(f"the route list names {', '.join(repeated)} more than once")
    return EffectiveRoutes(tuple(labels), resolved.source)


def unknown_labels(effective: EffectiveRoutes) -> list[str]:
    """The labels in the list that are not an installed mount with non-session access. Reads no database."""
    from tap_api.mounts import switched_labels

    known = set(switched_labels())
    return [label for label in effective.labels if label not in known]


def apply_routes(
    effective: EffectiveRoutes, *, actor: Any, act: dict[str, Any], may_switch_on: bool = True
) -> list[RouteOutcome]:
    """Make the stored switches match the list, as the record's act; one outcome per switched mount.

    Every switched mount is visited, in installed-app order. A named mount runs its preflight and is
    on when it reports nothing, off when it reports anything (also when it was on before). A mount the
    list omits is switched off without a preflight. Nothing here raises for a failed preflight: the
    caller decides what a refused route means for the boot, after every mount has been made safe.

    ``may_switch_on=False`` (a boot whose population failed) only takes away: a named mount whose
    preflight passes is left as it was, never newly switched on, because the settings that preflight
    read may be an earlier boot's.

    TAP-IMPLEMENTS: req-boot-api-routes@0c922aace0cf/e44714f12335 (enforcement) — the one place a record's route list becomes stored switch state
    """
    from tap_api.mounts import switched_labels
    from tap_api.switch import clear_serving_from_record, set_serving_from_record

    named = set(effective.labels)
    outcomes: list[RouteOutcome] = []
    for label in switched_labels():
        if label in named:
            result, problems = set_serving_from_record(label, actor=actor, act=act, may_switch_on=may_switch_on)
            outcomes.append(RouteOutcome(label, True, result.serving, result.changed, tuple(problems)))
        else:
            result = clear_serving_from_record(label, actor=actor, act=act)
            outcomes.append(RouteOutcome(label, False, False, result.changed))
    return outcomes
