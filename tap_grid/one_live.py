"""At most one live edge per source (req-grid-edge-one-live-per-source, tap_grid/specs/spec-grid-edge.md).

The write pipeline's count and refusal for every edge type that declares ``at_most_one_live_per_source``
true. It is a registered pre-commit consistency check (`tap_grid.batch_consistency`), so it runs in the
same phase as every other cross-row invariant: after every operation has landed, before commit, inside
the batch transaction, and it rolls the whole batch back on failure.

Order matters. For each (type, source) pair the batch touched, the check first claims the identity-lock
key ``one-live:<type>:<source>`` (`claim_identity_keys`, READ COMMITTED, so two writers of one source
serialise), and only then counts the live edges. The count therefore sees everything the previous holder
committed.

Live means ``spine_deleted_at`` is empty, the database's copy of ``Entity.deleted_at``. A tombstone never
occupies the slot (-5).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from tap_grid.batch_consistency import ConsistencyFailure, TouchedEntities, register_batch_check
from tap_grid.constraints import is_one_live_per_source, true_one_live_types
from tap_grid.identity_lock import claim_identity_keys

logger = logging.getLogger(__name__)

CHECK_NAME = "tap_grid.one_live_per_source"
VIOLATION_CODE = "edge_one_live_per_source_violated"


def one_live_key(edge_type: str, source_id: uuid.UUID | str) -> str:
    """The identity-lock key that serialises writers of one (type, source) pair."""
    return f"one-live:{edge_type}:{source_id}"


def _live_edges_of(edge_type: str, source_id: uuid.UUID) -> dict[str, object]:
    """The filter for live edges of one type from one source. Built as a mapping so the static
    field check does not treat the manager as untyped (the ORM resolves these at run time)."""
    return {"from_entity_id": source_id, "edge_type": edge_type, "spine_deleted_at__isnull": True}


def check_one_live_per_source(touched: TouchedEntities) -> list[ConsistencyFailure]:
    """Refuse the batch if any touched (declared-true type, source) pair leaves two live edges."""
    from tap_grid.models import Edge

    pairs: dict[tuple[str, uuid.UUID], list[uuid.UUID]] = {}
    for edge_id, (edge_type, source_id, _target_id) in touched.edges.items():
        if is_one_live_per_source(edge_type):
            pairs.setdefault((edge_type, source_id), []).append(edge_id)
    if not pairs:
        return []

    failures: list[ConsistencyFailure] = []
    for (edge_type, source_id), edge_ids in sorted(pairs.items(), key=lambda item: (item[0][0], str(item[0][1]))):
        # The claim comes before the count, inside the batch transaction (READ COMMITTED).
        claim_identity_keys([one_live_key(edge_type, source_id)])
        live = sorted(
            str(pk)
            for pk in Edge.objects.filter(**_live_edges_of(edge_type, source_id)).values_list("pk", flat=True)
        )
        if len(live) > 1:
            failures.append(
                ConsistencyFailure(
                    entity_id=sorted(edge_ids, key=str)[0],
                    code=VIOLATION_CODE,
                    message=(
                        f"edge type {edge_type} allows one live edge per source, and source {source_id} "
                        f"would hold {len(live)}: {', '.join(live)}"
                    ),
                )
            )
    return failures


def report_one_live_at_boot() -> dict[str, Any]:
    """Log, never refuse: the sources holding more than one live edge of a true type
    (req-grid-edge-one-live-per-source-7). Read-only; returns what it logged.

    Every edge type declares the key (0.10), so there is no undeclared list to report. The query is
    wrapped so that a failure is logged and boot continues: the report is a diagnostic, not a gate.
    """
    from django.db.models import Count

    from tap_grid.models import Edge

    duplicates: list[dict[str, Any]] = []
    true_types = true_one_live_types()
    if true_types:
        try:
            live_true = Edge.objects.filter(**{"edge_type__in": true_types, "spine_deleted_at__isnull": True})
            # order_by() clears any Meta.ordering, which would otherwise join the GROUP BY and split
            # each group so that no count exceeds one.
            rows = (
                live_true.order_by()
                .values(*["edge_type", "from_entity_id"])
                .annotate(n=Count("pk"))
                .filter(**{"n__gt": 1})
            )
            for row in rows:
                edge_ids = (
                    live_true.filter(**{"edge_type": row["edge_type"], "from_entity_id": row["from_entity_id"]})
                    .order_by()
                    .values_list("pk", flat=True)
                )
                duplicates.append(
                    {
                        "edge_type": row["edge_type"],
                        "source": str(row["from_entity_id"]),
                        "count": row["n"],
                        "edges": [str(pk) for pk in edge_ids],
                    }
                )
        except Exception:
            logger.warning(
                "[9c41] one-live-per-source: the boot report could not read live edges; boot continues",
                exc_info=True,
            )
            return {"duplicates": []}
        for dup in duplicates:
            logger.warning(
                "[45d4] one-live-per-source: source %s holds %s live %s edges (%s); its next write is refused until one is retired",
                dup["source"],
                dup["count"],
                dup["edge_type"],
                ", ".join(dup["edges"]),
            )
    return {"duplicates": duplicates}


def register() -> None:
    """Attach the check to the batch consistency phase. Called once from TapCoreConfig.ready()."""
    register_batch_check(CHECK_NAME, check_one_live_per_source)
