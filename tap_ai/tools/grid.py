"""Grid tools: ``grid.query`` (req-tap-ai-query) and ``grid.schema.describe`` (req-tap-ai-schema).

TAP-IMPLEMENTS: req-tap-ai-query@f658b65cd2b3/7e27459f7ada (surface) —
    grid.query's declaration and body: Gryphon on the read-only alias, paged by cursor, refusals passed through.
TAP-IMPLEMENTS: req-tap-ai-schema@21bced127f62/7e27459f7ada (surface) —
    grid.schema.describe's declaration and body, under grid.discover, over the type-catalog service.
"""

from __future__ import annotations

from typing import Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_ai.tools import paging
from tap_ai.tools.envelope import ENVELOPE_PROPERTIES, ENVELOPE_REQUIRED
from tap_auth.capabilities import DISCOVER_CAPABILITY, READ_CAPABILITY

_LAYER = {
    "type": "string",
    "enum": ["lite", "full", "extended"],
    "description": (
        "How much of each whole node or edge to return: lite (ids and names), full (properties), "
        "extended (full plus display and icon fields). Defaults to full. Projected rows are unaffected."
    ),
}

QUERY_NAME = "grid.query"


def _query(inputs: dict[str, Any]) -> ToolResult:
    """Run Gryphon on the read-only connection and return the result, or one page of it.

    A refusal passes through with Gryphon's own message. The query runs whole on every call, a cursor's
    included (owner ruling 2026-12-07, Q22a); the page is cut from the built result (``tap_ai.tools.paging``).
    """
    from tap_grid.exceptions import SearchExecutionError
    from tap_grid.gryphon.executor import execute_gryphon_raw

    # The cursor is checked before the query runs, so a forged or misapplied one costs no execution.
    position = paging.position_for(
        QUERY_NAME,
        {"query": inputs["query"], "params": inputs.get("params") or {}, "layer": inputs.get("layer", "full")},
        inputs.get("cursor"),
    )
    try:
        envelope = execute_gryphon_raw(
            inputs["query"],
            dict(inputs.get("params") or {}),
            layer=inputs.get("layer", "full"),
        )
    except SearchExecutionError as exc:
        raise ToolError(
            ErrorCode.QUERY_REJECTED,
            str(exc),
            remedy="Call grid.query.help for the dialect, the refusals and their remedies.",
        ) from exc
    return paging.page(position, envelope, declared_order=paging.gryphon_declares_order(inputs["query"]))


QUERY = Tool(
    name=QUERY_NAME,
    description=(
        "Run a Gryphon query against the grid and return its result. Gryphon looks like Cypher "
        "but is not Cypher: call grid.query.help before writing one. Runs on a read-only database role "
        "as the calling user. A small result comes back whole. A larger one comes back a page at a time: "
        "the response carries page (its offset and the whole result's totals) and next_cursor; call again "
        "with the same inputs and that cursor for the next page, until a page has no next_cursor. Every "
        "page runs the query again. A query without ORDER BY is paged in a canonical order (rows by value, "
        "nodes and edges by entity_id). If the grid changes between pages the cursor is refused "
        "cursor_stale: start again without one."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "minLength": 1, "description": "The Gryphon query text."},
            "params": {
                "type": "object",
                "description": "Values for the query's $parameters, by name without the $.",
            },
            "layer": _LAYER,
            "cursor": paging.CURSOR_INPUT,
        },
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ENVELOPE_REQUIRED,
        "properties": {**ENVELOPE_PROPERTIES, **paging.PAGE_PROPERTIES},
    },
    capability=READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_query,
)


def _schema(inputs: dict[str, Any]) -> ToolResult:
    """List the type catalog, or describe one type, through the discovery service."""
    from tap_grid.exceptions import ServiceNotFoundError
    from tap_grid.type_catalog import describe_type, list_type_catalog

    type_slug = inputs.get("type")
    if type_slug is None:
        return ToolResult(output={"types": list_type_catalog()})
    try:
        return ToolResult(output={"type": describe_type(type_slug)})
    except ServiceNotFoundError as exc:
        raise ToolError(
            ErrorCode.NOT_FOUND, str(exc), remedy="Call grid.schema.describe with no type to list them."
        ) from exc


_TYPE_SUMMARY: dict[str, Any] = {
    "type": "object",
    "description": "One registered type.",
    "required": ["slug", "kind", "name", "description", "plugin"],
    "properties": {
        "slug": {"type": "string", "description": "The type's slug: the label a Gryphon pattern names, e.g. (h:host)."},
        "kind": {
            "type": "string",
            "enum": ["node", "edge"],
            "description": "Whether it is a node type or an edge type.",
        },
        "name": {"type": "string", "description": "Display name."},
        "description": {"type": "string", "description": "What the type represents; may be empty."},
        "plugin": {"type": "string", "description": "The plugin that registers it; empty for a core type."},
    },
}

SCHEMA = Tool(
    name="grid.schema.describe",
    description=(
        "Describe what the grid can hold. With no type: every registered node and edge type with its "
        "description and owning plugin. With a type: a node type's fields (name, JSON type, description, "
        "required), natural key, the edge types it sends and receives, and its default dimensions; or an "
        "edge type's allowed endpoints and property schema. Returns declarations, never graph data."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "type": {"type": "string", "minLength": 1, "description": "A node or edge type slug to describe."},
        },
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "types": {
                "type": "array",
                "description": "Every registered type, when no type was asked for.",
                "items": _TYPE_SUMMARY,
            },
            "type": {
                "type": "object",
                "description": (
                    "The one type asked for. Node types carry fields, identity, outbound_edge_types, "
                    "inbound_edge_types and default_dimensions; edge types carry allowed_sources, "
                    "allowed_targets and property_schema."
                ),
                "required": ["slug", "kind", "name", "description", "plugin"],
                "properties": {
                    **_TYPE_SUMMARY["properties"],
                    "fields": {
                        "type": "array",
                        "description": "A node type's declared fields.",
                        "items": {
                            "type": "object",
                            "description": "One field.",
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "description": "Field name, as a Gryphon property path names it.",
                                },
                                "type": {"description": "The field's JSON Schema type (a string or a list of them)."},
                                "description": {"type": "string", "description": "What the field holds; may be empty."},
                                "required": {"type": "boolean", "description": "Whether a create must supply it."},
                            },
                        },
                    },
                    "identity": {
                        "type": "object",
                        "description": (
                            "The type's natural-key declaration (its NATURAL_KEY): how its identity is found "
                            "again, as its key fields, or keyless with the reason."
                        ),
                        "properties": {
                            "keyless": {
                                "type": "boolean",
                                "description": "True when the type declares no natural key.",
                            },
                            "fields": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "The key's fields.",
                            },
                            "reason": {"type": "string", "description": "Why the type is keyless; empty when keyed."},
                        },
                    },
                    "outbound_edge_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Edge types this node type may send.",
                    },
                    "inbound_edge_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Edge types this node type may receive.",
                    },
                    "default_dimensions": {
                        "type": "object",
                        "description": "Dimension values a new node of this type carries by default.",
                    },
                    "allowed_sources": {
                        "description": 'An edge type\'s allowed source node types, or "unconstrained" when the edge type allows any node type.'
                    },
                    "allowed_targets": {
                        "description": 'An edge type\'s allowed target node types, or "unconstrained" when the edge type allows any node type.'
                    },
                    "property_schema": {
                        "description": "An edge type's property JSON Schema, or null when it declares none."
                    },
                },
            },
        },
    },
    capability=DISCOVER_CAPABILITY,
    # The catalog is read from EntityType, a table the ORM read guard protects with grid.read
    # (tap_grid/read_guard.py), so a caller holding grid.discover alone is refused by the guard.
    also_requires=(READ_CAPABILITY,),
    tool_class=ToolClass.READ,
    fn=_schema,
)

TOOLS = (QUERY, SCHEMA)
