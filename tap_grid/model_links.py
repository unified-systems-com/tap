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

from typing import Any

from tap_grid.version_links import SPINE, Step, TypeLinks


def _unchanged(record: dict[str, Any]) -> dict[str, Any]:
    """A step for a version that changes nothing a record asserts."""
    return record


LINKS: dict[str, TypeLinks] = {
    # Spine 2 at the floor: the typed row's ``batch_id`` removed and the two spine copies added
    # (req-grid-entity-spine-copies, Issue# 1288 - tap).
    SPINE: TypeLinks({}, oldest=2),
    # batch 2 at the floor: its event-time declaration (none), by the owner's ruling on Issue# 1284 - tap.
    # batch 3: the core-set `write_identity` column (req-grift-yield rule 1). No document carries a
    # value for it, so a version-2 record is already a version-3 record.
    "batch": TypeLinks({3: Step(_unchanged)}, oldest=2),
    # dimension 2: the database keeps one live node per name (req-grid-dimension-reference-10). The
    # constraint changes nothing a record asserts, so a version-1 record is already a version-2
    # record. A document that declares a name a live node already carries was refused at version 1
    # too, by the model's own check (`DuplicateDimensionName`).
    "dimension": TypeLinks({2: Step(_unchanged)}),
}
