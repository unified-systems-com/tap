"""Stored Search tools: list, describe and run (req-tap-ai-search).

Every mode (``gryphon``, ``orm``, ``module``) runs through the Search service, the same call a page
makes, so a Search returns the same rows to an agent as to a page (owner ruling 2026-12-02, Q120c).
What this does not claim: a ``module`` runner is handed the read-only alias, but nothing stops its
code writing through the default connection (tap#1454). The ``read`` class describes what a Search
is for; it is not an enforced boundary for module runners.

TAP-IMPLEMENTS: req-tap-ai-search@d40cbe626f46/43580d3b7a3d (surface) —
    the three Search tools' declarations and bodies; run calls execute_search whole, every mode, and pages the result.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_ai.tools import paging
from tap_ai.tools.envelope import ENVELOPE_PROPERTIES, ENVELOPE_REQUIRED
from tap_auth.capabilities import READ_CAPABILITY

if TYPE_CHECKING:
    from tap_grid.models import Search

_SELECTOR_PROPERTIES: dict[str, Any] = {
    "name": {
        "type": "string",
        "minLength": 1,
        "description": "The Search's name; refused as ambiguous if several share it.",
    },
    "entity_id": {"type": "string", "format": "uuid", "description": "The Search's entity id; authoritative."},
}
_ONE_SELECTOR = [{"required": ["name"]}, {"required": ["entity_id"]}]

_MODES = ["gryphon", "orm", "module"]

# What to do when a Search result is over a bound (its max_limit, or one row over the byte backstop): a stored
# Search's text cannot be edited from here, so the remedy is narrower inputs or an ad-hoc query with a LIMIT.
_RUN_REMEDY = "Narrow the Search's inputs (add filters), or ask grid.query the same question with a LIMIT."


def _primary_count(search: Search, envelope: dict[str, Any]) -> int:
    """How many results ``max_limit`` counts: the projected rows when the Search projects, else its
    primary side (nodes for a node-rooted Search, edges for an edge-rooted one), the side the Search
    service pages and clamps."""
    rows = envelope.get("rows") or []
    if rows:
        return len(rows)
    side = "edges" if search.root == "edge" else "nodes"
    return len(envelope.get(side) or [])


def _summary(search: Search) -> dict[str, Any]:
    return {
        "entity_id": str(search.entity_id),
        "name": search.name,
        "description": search.description,
        "mode": search.search_type,
        "root": search.root,
    }


_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One stored Search.",
    "required": ["entity_id", "name", "description", "mode", "root"],
    "properties": {
        "entity_id": {"type": "string", "description": "The Search's entity id: select it by this when names collide."},
        "name": {"type": "string", "description": "The Search's name."},
        "description": {"type": "string", "description": "What the Search answers; may be empty."},
        "mode": {"type": "string", "enum": _MODES, "description": "How it executes: gryphon, orm or module."},
        "root": {"type": "string", "description": "Whether its primary result side is nodes or edges."},
    },
}


def _find(inputs: dict[str, Any]) -> Search:
    """The Search the input selects, with lookup failures as typed tool errors."""
    from tap_grid.exceptions import ServiceNotFoundError
    from tap_grid.search import AmbiguousSearchName, find_search

    try:
        return find_search(name=inputs.get("name"), entity_id=inputs.get("entity_id"))
    except ServiceNotFoundError as exc:
        raise ToolError(ErrorCode.NOT_FOUND, str(exc), remedy="Call grid.search.list to see the Searches.") from exc
    except AmbiguousSearchName as exc:
        raise ToolError(
            ErrorCode.AMBIGUOUS,
            str(exc),
            entity_ids=exc.entity_ids,
            remedy="Call again with one of these entity ids as entity_id.",
        ) from exc
    except ValueError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, str(exc)) from exc


def _list(inputs: dict[str, Any]) -> ToolResult:
    from tap_grid.search import list_searches

    found = list_searches(text=inputs.get("text"), search_type=inputs.get("mode"))
    return ToolResult(output={"searches": [_summary(s) for s in found]})


SEARCH_LIST = Tool(
    name="grid.search.list",
    description=(
        "List the stored Searches: TAP's named, reviewed queries, the same ones pages and panels run. "
        "Filter by text (matched against name and description) or by mode. Use grid.search.describe to "
        "learn a Search's inputs, then grid.search.run to run it."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "text": {
                "type": "string",
                "minLength": 1,
                "description": "Keep Searches whose name or description contains this (case-insensitive).",
            },
            "mode": {"type": "string", "enum": _MODES, "description": "Keep Searches of this mode."},
        },
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["searches"],
        "properties": {
            "searches": {"type": "array", "description": "The matching Searches, by name.", "items": _SUMMARY_SCHEMA}
        },
    },
    capability=READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_list,
)


def _describe(inputs: dict[str, Any]) -> ToolResult:
    search = _find(inputs)
    returns = search.returns if isinstance(search.returns, dict) else None
    return ToolResult(
        output={
            **_summary(search),
            "input_schema": search.input_schema if isinstance(search.input_schema, dict) else None,
            "returns": returns,
        }
    )


SEARCH_DESCRIBE = Tool(
    name="grid.search.describe",
    description=(
        "Describe one stored Search so it can be called without reading code: its description, mode, "
        "input_schema (with each input's default, which grid.search.run fills exactly as a page does) "
        "and its declared result shape."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": _SELECTOR_PROPERTIES,
        "oneOf": _ONE_SELECTOR,
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [*_SUMMARY_SCHEMA["required"], "input_schema", "returns"],
        "properties": {
            **_SUMMARY_SCHEMA["properties"],
            "input_schema": {
                "type": ["object", "null"],
                "description": "JSON Schema for the Search's inputs, defaults included; null when it takes none.",
            },
            "returns": {
                "type": ["object", "null"],
                "description": "The result shape the Search declares (its columns); null when it declares none.",
            },
        },
    },
    capability=READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_describe,
)


SEARCH_RUN_NAME = "grid.search.run"


def _run(inputs: dict[str, Any]) -> ToolResult:
    from django.core.exceptions import ValidationError

    from tap_grid.exceptions import SearchExecutionError
    from tap_grid.search import execute_search

    cursor = inputs.get("cursor")
    if cursor is not None:
        paging.verify_issued(SEARCH_RUN_NAME, cursor)  # a bad cursor is invalid_input before the lookup
        try:
            search = _find(inputs)
        except ToolError as exc:
            # A genuine cursor sent with a selector that no longer resolves to one Search is a cursor sent with
            # other inputs: invalid_input, with the restart remedy, not the lookup's own code (#1851 review r3).
            raise ToolError(
                ErrorCode.INVALID_INPUT,
                f"cursor continues a grid.search.run call whose Search this selector does not name ({exc.message}); "
                "send the selector of the call it came from, or call again without a cursor to start over",
            ) from exc
    else:
        search = _find(inputs)
    # The cursor is bound to the resolved Search (so by name or by entity id continue alike), the inputs as
    # given, the layer and the caller; it is checked before the Search runs.
    position = paging.position_for(
        SEARCH_RUN_NAME,
        {"search": str(search.entity_id), "inputs": inputs.get("inputs") or {}, "layer": inputs.get("layer", "full")},
        inputs.get("cursor"),
    )
    try:
        envelope = execute_search(
            search,
            dict(inputs.get("inputs") or {}),
            layer=inputs.get("layer", "full"),
            paginate=False,
        )
    except ValidationError as exc:
        detail = exc.message_dict if hasattr(exc, "message_dict") else exc.messages
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"inputs fail the Search's input_schema: {detail}",
            remedy="Call grid.search.describe for its input_schema.",
        ) from exc
    except SearchExecutionError as exc:
        raise ToolError(ErrorCode.EXECUTION_FAILED, str(exc)) from exc
    if search.max_limit is not None:
        # The Search's declared cap (owner ruling Q16, 2026-12-03): a cap, not a page. The run stays
        # whole, so a result over it is refused, never cut, and paging happens within the allowed
        # result. Counted after the run: a page of max_limit + 1 is not the same query (the service
        # clamps any page to max_limit, Gryphon pages after it has run, and a module runner is handed
        # the limit to interpret as it likes).
        produced = _primary_count(search, envelope)
        if produced > search.max_limit:
            raise ToolError(
                ErrorCode.RESULT_TOO_LARGE,
                f"Search {search.name!r} ({search.entity_id}) produced {produced} results, over its declared "
                f"max_limit of {search.max_limit}; nothing is returned. {_RUN_REMEDY}",
                bound="max_limit",
                limit=search.max_limit,
                produced=produced,
            )
    query = search.definition.get("query") if isinstance(search.definition, dict) else None
    # Only a Gryphon Search's order can be read from its text; an orm or module runner's order is its
    # author's, so it is kept (and the cursor's digest refuses a re-run that orders differently).
    declared = search.search_type != "gryphon" or not isinstance(query, str) or paging.gryphon_declares_order(query)
    return paging.page(position, envelope, declared_order=declared, extra={"search": _summary(search)})


SEARCH_RUN = Tool(
    name=SEARCH_RUN_NAME,
    description=(
        "Run a stored Search by name or entity id with inputs, validated against its input_schema with "
        "defaults filled as a page fills them, and return what it produces: the same rows a page gets. "
        "A result over the Search's own max_limit is refused with result_too_large, never cut. A small "
        "result comes back whole; a larger one a page at a time, with page and next_cursor: call again "
        "with the same selector, inputs and layer and that cursor for the next page, until a page has no "
        "next_cursor. Every page runs the Search again; if its result changes between pages the cursor "
        "is refused cursor_stale: start again without one."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **_SELECTOR_PROPERTIES,
            "inputs": {"type": "object", "description": "The Search's inputs, as its input_schema declares them."},
            "layer": {
                "type": "string",
                "enum": ["lite", "full", "extended"],
                "description": "How much of each whole node or edge to return. Defaults to full.",
            },
            "cursor": paging.CURSOR_INPUT,
        },
        "oneOf": _ONE_SELECTOR,
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["search", *ENVELOPE_REQUIRED],
        "properties": {
            "search": {**_SUMMARY_SCHEMA, "description": "The Search that ran."},
            **ENVELOPE_PROPERTIES,
            **paging.PAGE_PROPERTIES,
        },
    },
    capability=READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_run,
    over_bound_remedy=_RUN_REMEDY,
)

TOOLS = (SEARCH_LIST, SEARCH_DESCRIBE, SEARCH_RUN)
