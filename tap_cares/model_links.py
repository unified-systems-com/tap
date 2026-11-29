"""The version links of ``tap_cares``'s types (``req-grid-entity-model-version`` rules 9 to 17).

Read by ``tap_grid.version_links``. A step takes what one record asserts at version N and returns it
at N+1, and never imports a model.
"""

from __future__ import annotations

from typing import Any

from tap_grid.version_links import Step, TypeLinks


def _unchanged(record: dict[str, Any]) -> dict[str, Any]:
    """A version whose change no record asserts: the record is the same at the next version."""
    return record


# 1 to 2 for each: an event-time declaration (none) where there was none, by the owner's ruling on
# Issue# 1284 - tap (2026-11-23): a run, a schedule and a fire are TAP's own doings, timed by grid and
# collection time. No field changes and nothing was derived before, so no record does.
def _collector_key(record: dict[str, Any]) -> dict[str, Any]:
    """Collector 1 -> 2: keyless before, keyed on its registry key after (req-tap-cares-collector-model-13)."""
    return {"collector_registry": record.get("collector_registry")}


LINKS: dict[str, TypeLinks] = {
    # 1 to 2: NATURAL_KEY (collector_registry,) where it was KEYLESS, and the inbound CONFIGURES edge
    # (req-tap-cares-runconfig-edge). No field changes.
    "collector": TypeLinks(
        {
            2: Step(
                upgrade=_unchanged,
                key=_collector_key,
                tightens_edges=(
                    "a schedule targets a run configuration, not the collector (req-tap-cares-runconfig-selection-1)"
                ),
            )
        }
    ),
    # 3 adds the run record's columns, all empty on earlier runs (req-tap-cares-collector-version-9).
    "collection_job": TypeLinks({2: Step(upgrade=_unchanged), 3: Step(upgrade=_unchanged)}),
    # 3: SCHEDULED_TARGET targets a run configuration (req-tap-cares-runconfig-selection-1). A stored
    # edge to a collector is left as it is and fails loudly at its next slot (-mode-switch-3).
    "schedule": TypeLinks(
        {
            2: Step(upgrade=_unchanged),
            3: Step(
                upgrade=_unchanged,
                tightens_edges=(
                    "a schedule targets one run configuration, never a collector: the configuration names the "
                    "settings and credential a run uses (req-tap-cares-runconfig-selection-1, owner ruling 2026-11-25)"
                ),
            ),
        }
    ),
    # 2: the target is a run configuration (req-tap-cares-runconfig-selection-1). Pre-users: no grid
    # holds a schedule edge worth converting (pre-users-reload-ok); a stored one to a collector fails
    # loudly at its next slot.
    "SCHEDULED_TARGET": TypeLinks(
        {
            2: Step(
                upgrade=_unchanged,
                tightens_edges="the target is a run configuration, never a collector (req-tap-cares-runconfig-selection-1)",
            )
        }
    ),
    # 3: a fire may also trigger an emission (TRIGGERED_EMISSION, req-tap-cares-v0-emitter-2). A widening; no
    # stored value changes.
    "schedule_fire": TypeLinks({2: Step(upgrade=_unchanged), 3: Step(upgrade=_unchanged)}),
}
