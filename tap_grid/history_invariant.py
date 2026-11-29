"""History count equals version, and history is never backdated.

req-grid-history-version-4 and -8 (tap_grid/specs/spec-grid-history.md). A run configuration's
revision is pinned by its history row's `history_id`, and version N of an entity is the Nth history
row in `history_id` order (req-tap-cares-runconfig-model). That holds only while every version has
exactly one history row and no row is dated before the one it follows. This module reports where
either fails; guard tests call it after writing through each path.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class HistoryDrift:
    """One entity whose history disagrees with its spine."""

    entity_id: uuid.UUID
    entity_type: str
    problem: str


def history_drift(model: type[Any], entity_ids: Iterable[uuid.UUID] | None = None) -> list[HistoryDrift]:
    """Every entity of `model` (or just `entity_ids`) whose history breaks -4 or -8.

    -4: the number of history rows equals `Entity.version`.
    -8: no history row is dated earlier than the row before it in `history_id` order.
    A model with no history table (TRACK_HISTORY = False) reports nothing.
    """
    from tap_grid.models import Entity

    history = getattr(model, "history", None)
    if history is None:
        return []
    history_model = history.model
    rows = history_model.objects.all()
    spine = Entity.objects.filter(entity_type=model.ENTITY_TYPE)
    if entity_ids is not None:
        ids = list(entity_ids)
        rows = rows.filter(entity_id__in=ids)
        spine = spine.filter(pk__in=ids)

    dates: dict[uuid.UUID, list[Any]] = {}
    for entity_id, history_date in rows.order_by("entity_id", "history_id").values_list("entity_id", "history_date"):
        dates.setdefault(entity_id, []).append(history_date)

    drift: list[HistoryDrift] = []
    for entity_id, version in spine.order_by("pk").values_list("pk", "version"):
        seen = dates.get(entity_id, [])
        if len(seen) != version:
            drift.append(
                HistoryDrift(
                    entity_id,
                    model.ENTITY_TYPE,
                    f"{len(seen)} history rows but version {version} (req-grid-history-version-4)",
                )
            )
        for n, (earlier, later) in enumerate(zip(seen, seen[1:], strict=False), start=2):
            if later < earlier:
                drift.append(
                    HistoryDrift(
                        entity_id,
                        model.ENTITY_TYPE,
                        f"history row {n} is dated {later.isoformat()}, before row {n - 1} at "
                        f"{earlier.isoformat()} (req-grid-history-version-8)",
                    )
                )
    return drift
