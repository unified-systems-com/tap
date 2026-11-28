"""The version links of ``tap_cares``'s types (``req-grid-entity-model-version`` rules 9 to 17).

Read by ``tap_grid.version_links``. A step takes what one record asserts at version N and returns it
at N+1, and never imports a model.

The floor. Each chain starts at the version its type had at the compatibility floor
(``tap.compat_floor.COMPAT_FLOOR``, the 0.6.0 reset): ``oldest`` is that version, a record stated
below it is refused by name, and the links below it were deleted with the pre-reset migration chain
that applied them (rule 17). A type first declared after the floor (``run_configuration`` and the
emitter types are at 1) needs no entry until it moves.
"""

from __future__ import annotations

from tap_grid.version_links import TypeLinks

LINKS: dict[str, TypeLinks] = {
    # 2: keyed on collector_registry, and the inbound CONFIGURES edge (req-tap-cares-collector-model-13,
    # req-tap-cares-runconfig-edge).
    "collector": TypeLinks({}, oldest=2),
    # 3: the run record's columns (req-tap-cares-collector-version-9); 2 was its event-time declaration.
    "collection_job": TypeLinks({}, oldest=3),
    # 3: a schedule targets one run configuration (req-tap-cares-runconfig-selection-1).
    "schedule": TypeLinks({}, oldest=3),
    # 2: the target is a run configuration (req-tap-cares-runconfig-selection-1).
    "SCHEDULED_TARGET": TypeLinks({}, oldest=2),
    # 3: a fire may also trigger an emission (TRIGGERED_EMISSION, req-tap-cares-v0-emitter-2).
    "schedule_fire": TypeLinks({}, oldest=3),
}
