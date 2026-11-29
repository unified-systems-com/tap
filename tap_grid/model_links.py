"""The version links of core's own types and of the spine (``req-grid-entity-model-version`` rules 9 to
17, ``req-grid-entity-spine-version`` rule 5). Read by ``tap_grid.version_links``.

A step takes what one record asserts at version N and returns it at N+1. It never imports a model.

The floor. Each chain starts at the version its type had at the compatibility floor
(``tap.compat_floor.COMPAT_FLOOR``, the 0.6.0 reset): ``oldest`` is that version, a record stated
below it is refused by name (``version_too_old``), and the links below it were deleted with the
pre-reset migration chain that applied them (rule 17). A version added after the floor gets its
step here, keyed by the version it arrives at.
"""

from __future__ import annotations

from tap_grid.version_links import SPINE, TypeLinks

LINKS: dict[str, TypeLinks] = {
    # Spine 2 at the floor: the typed row's ``batch_id`` removed and the two spine copies added
    # (req-grid-entity-spine-copies, Issue# 1288 - tap).
    SPINE: TypeLinks({}, oldest=2),
    # batch 2 at the floor: its event-time declaration (none), by the owner's ruling on Issue# 1284 - tap.
    "batch": TypeLinks({}, oldest=2),
}
