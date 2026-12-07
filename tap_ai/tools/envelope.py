"""The graph envelope as tools return it: one schema and one row count for every row-returning tool.

Gryphon and the Search service both answer with the canonical envelope — ``nodes``, ``edges`` and,
for a projecting or aggregating query, ``rows`` (``req-grid-gryphon-rows``). The tools return it as
the service built it, plus counts and the projected columns, so an agent reads the same rows a page
reads. A result too large for one response is paged by ``tap_ai.tools.paging``, which cuts pages from this
same shape.
"""

from __future__ import annotations

from typing import Any

ENVELOPE_PROPERTIES: dict[str, Any] = {
    "nodes": {
        "type": "array",
        "description": "Whole nodes the query returned, in the GRIFT subgraph shape of the requested layer.",
        "items": {"type": "object"},
    },
    "edges": {
        "type": "array",
        "description": "Whole edges the query returned, in the GRIFT subgraph shape of the requested layer.",
        "items": {"type": "object"},
    },
    "rows": {
        "type": "array",
        "description": (
            "Projected rows, one object per row keyed by column, for a query whose RETURN projects fields "
            "or aggregates; empty when the query returns whole nodes and edges."
        ),
        "items": {"type": "object"},
    },
    "columns": {
        "type": "array",
        "description": "The column names of rows, in the order the first row carries them; empty when there are no rows.",
        "items": {"type": "string"},
    },
    "counts": {
        "type": "object",
        "description": (
            "How many of each this response holds: the whole result, or, when page is present, this page "
            "(page.total counts the whole result). Nothing is ever cut without a page and its totals saying so."
        ),
        "properties": {
            "nodes": {"type": "integer", "description": "Number of nodes."},
            "edges": {"type": "integer", "description": "Number of edges."},
            "rows": {"type": "integer", "description": "Number of projected rows."},
        },
        "required": ["nodes", "edges", "rows"],
    },
    "warnings": {
        "type": "object",
        "description": "Warnings the executor attached to the result, by code; empty when there are none.",
    },
}

ENVELOPE_REQUIRED: list[str] = ["nodes", "edges", "rows", "columns", "counts", "warnings"]


def from_service(envelope: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The tool output for a service envelope, and its row count for the call record.

    The row count is the projected rows when the query projects, else the nodes and edges together:
    the number of things the caller receives.
    """
    rows = list(envelope.get("rows") or [])
    nodes = list(envelope.get("nodes") or [])
    edges = list(envelope.get("edges") or [])
    columns = list(next(iter(rows), {}).keys())  # row keys are uniform: Gryphon refuses ragged rows
    output = {
        "nodes": nodes,
        "edges": edges,
        "rows": rows,
        "columns": columns,
        "counts": {"nodes": len(nodes), "edges": len(edges), "rows": len(rows)},
        "warnings": dict(envelope.get("warnings") or {}),
    }
    return output, (len(rows) if rows else len(nodes) + len(edges))
