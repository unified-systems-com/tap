"""Unprefixed shared fields guard — `tap_grid/specs/spec-grid-node.md` (`req-grid-node-reserved-prefix-12`).

Core's abstract bases and mixins contribute fields to every grid model that inherits them, plugin
models included. New ones must start with `tap_` (`req-grid-node-reserved-prefix-8`); the unprefixed
ones that existed when the rule shipped are listed in `tap_grid/data/unprefixed_shared_fields.txt`,
which the boot check reads as its allowlist.

An allowlist that anyone can extend is not a rule: a change could add an unprefixed shared field and
a row for it in the same diff, and the boot check would pass. So the rows are frozen here as well.
This guard fails on any row of the inventory that is not in `FROZEN`. Removing a row from both, when
a field is renamed or dropped, is the only allowed change; a row left in `FROZEN` after it leaves
the inventory fails too, so the two stay the same list.

`FROZEN` is not a ratchet baseline of debt to pay down. These fields are permanent unless
deliberately renamed (`req-grid-node-naming-2`, no blanket rename), so it carries no owner issue.
"""

from __future__ import annotations

from tap.guards.base import REPO_ROOT, Guard

INVENTORY = REPO_ROOT / "tap_grid" / "data" / "unprefixed_shared_fields.txt"

#: The inventory as it stood when the reserved-prefix check shipped. It only shrinks.
FROZEN: frozenset[str] = frozenset(
    {
        "tap_cares.runs.ParentLinkMixin:parent_run_id",
        "tap_cares.runs.ParentLinkMixin:step_name",
        "tap_cares.runs.RunMixin:cleanup_failure",
        "tap_cares.runs.RunMixin:cleanup_started_at",
        "tap_cares.runs.RunMixin:cleanup_status",
        "tap_cares.runs.RunMixin:cleanup_task_id",
        "tap_cares.runs.RunMixin:closed_by",
        "tap_cares.runs.RunMixin:conclusion",
        "tap_cares.runs.RunMixin:conclusion_reason",
        "tap_cares.runs.RunMixin:declared_scopes",
        "tap_cares.runs.RunMixin:failure",
        "tap_cares.runs.RunMixin:failure_kind",
        "tap_cares.runs.RunMixin:finished_at",
        "tap_cares.runs.RunMixin:owner_job_id",
        "tap_cares.runs.RunMixin:report",
        "tap_cares.runs.RunMixin:results_written",
        "tap_cares.runs.RunMixin:started_at",
        "tap_cares.runs.RunMixin:status",
        "tap_grid.models.BaseModel:entity",
        "tap_grid.models.BaseModel:flip_map",
        "tap_grid.models.BaseModel:spine_deleted_at",
        "tap_grid.models.BaseModel:spine_dimensions",
    }
)


def inventory_rows() -> set[str]:
    """The inventory's rows; blank lines and `#` comments are skipped."""
    rows: set[str] = set()
    for line in INVENTORY.read_text(encoding="utf-8").splitlines():
        row = line.strip()
        if row and not row.startswith("#"):
            rows.add(row)
    return rows


class UnprefixedSharedFieldsGuard(Guard):
    """The inventory of unprefixed shared core fields matches the copy frozen here."""

    slug = "unprefixed-shared-fields"
    map_row = "Unprefixed shared core fields (the inventory matches its frozen copy)"
    rid = "req-grid-node-reserved-prefix"
    description = (
        "The boot check allows an unprefixed field on a core mixin only if the inventory lists it. Without "
        "this guard a change could add such a field and its inventory row together and pass, putting a new "
        "core name on every plugin model with no `tap_` prefix to warn of the clash. The rows are frozen "
        "here, so adding one to the inventory alone fails; a change that grows the list must also edit "
        "the frozen copy, where a reviewer sees it. The guard reads one change and does not compare "
        "with an earlier revision."
    )

    def check(self) -> None:
        rows = inventory_rows()
        added = sorted(rows - FROZEN)
        assert not added, (  # nosec B101
            f"{len(added)} row(s) added to tap_grid/data/unprefixed_shared_fields.txt: {', '.join(added)}. "
            "The inventory is meant only to shrink. A new field core contributes to grid models is named `tap_<name>` "
            "and declared with tap_grid.reserved_prefix.declare_supplied_field "
            "(req-grid-node-reserved-prefix-8, -12)."
        )
        stale = sorted(FROZEN - rows)
        assert not stale, (  # nosec B101
            f"{len(stale)} row(s) left in FROZEN after leaving the inventory: {', '.join(stale)}. "
            "Remove them from tap_grid/guards/unprefixed_shared_fields.py too."
        )
