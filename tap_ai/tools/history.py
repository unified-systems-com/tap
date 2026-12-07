"""``grid.history.timeline``: one node's or edge's versions, from the history service (req-tap-ai-history).

The source is ``tap_grid.history.timeline`` (req-grid-history-timeline), which checks ``grid.read_history``
and ``grid.read`` on the bound caller before any read and reads on the read-only connection. The tool
projects its ``Timeline`` into JSON and derives nothing from it. History is not part of Gryphon, so this
is the one way an agent reads a row's past versions.

TAP-IMPLEMENTS: req-tap-ai-history@c3b60d231abe/ec3eb695414f (surface) —
    grid.history.timeline's declaration and body: the timeline() entries as JSON, failures mapped to typed codes.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING, Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import READ_CAPABILITY, READ_HISTORY_CAPABILITY

if TYPE_CHECKING:
    from tap_grid.history import Timeline

# The prefix of timeline()'s own unknown-field ValueError (req-grid-history-timeline rule 2). Only that
# message is returned to the caller: it holds the type slug and the names the caller sent, nothing stored.
_UNKNOWN_FIELD_PREFIX = "not a field of "

_JSON_SCALARS = (str, int, float, bool, type(None))


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _plain(value: Any, field: str) -> Any:
    """``value`` if it is JSON data all the way down; a stored value of any other type is a server bug.

    ``timeline()`` already makes stored values JSON-ready (ids, decimals, times, bytes). A type it does
    not convert is refused here rather than turned into its Python ``str``: the message names the field
    and the Python type, never the value.
    """
    if isinstance(value, _JSON_SCALARS):
        return value
    if isinstance(value, list):
        return [_plain(item, field) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _plain(item, field) for key, item in value.items()}
    raise ToolError(
        ErrorCode.OUTPUT_SCHEMA_VIOLATION,
        f"grid.history.timeline read a value of field {field!r} whose type ({type(value).__name__}) is not "
        "JSON-ready; this is a server bug, and no result is returned",
    )


def _output(result: Timeline) -> dict[str, Any]:
    entries = []
    for row in result.rows():
        entries.append(
            {
                "version": row["version"],
                "recorded_at": _iso(row["recorded_at"]),
                "change": row["change"],
                "actor": row["actor"],
                "batch_id": row["batch_id"],
                "event_start": _iso(row["event_start"]),
                "event_end": _iso(row["event_end"]),
                "event_precision": row["event_precision"],
                "values": {name: _plain(value, name) for name, value in row["values"].items()},
                "changed": list(row["changed"]),
            }
        )
    return {
        "subject_id": result.subject_id,
        "entity_type": result.entity_type,
        "recorded_versions": result.recorded_versions,
        "expected_versions": result.expected_versions,
        "complete": result.complete,
        "entries": entries,
    }


def _missing_capability() -> str | None:
    """The first of the two history-read capabilities the bound caller lacks, for the denial's details."""
    from tap_auth import policy
    from tap_grid.caller_context import get_caller_context

    caller = get_caller_context()
    for capability in (READ_HISTORY_CAPABILITY, READ_CAPABILITY):
        if not policy.can(caller, capability):
            return capability
    return None


def _timeline(inputs: dict[str, Any]) -> ToolResult:
    from django.core.exceptions import PermissionDenied

    from tap_grid.history import HistoryNotTracked, timeline

    try:
        subject = uuid.UUID(inputs["subject"])
    except ValueError:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            "subject is not an entity id: give a node's or edge's entity_id (a UUID)",
            path=["subject"],
        ) from None
    fields = inputs.get("fields")
    try:
        result = timeline(subject, fields=fields)
    except PermissionDenied as exc:
        capability = _missing_capability()
        raise ToolError(
            ErrorCode.CAPABILITY_DENIED,
            f"a history timeline needs both {READ_HISTORY_CAPABILITY} and {READ_CAPABILITY}; "
            f"the caller lacks {capability or READ_HISTORY_CAPABILITY}",
            capability=capability,
        ) from exc
    except HistoryNotTracked as exc:
        entity_type = getattr(exc.model_class, "ENTITY_TYPE", exc.model_class.__name__)
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"{entity_type} does not track history (it declares TRACK_HISTORY = False), so it has no timeline",
            entity_type=entity_type,
        ) from None
    except KeyError, IndexError:
        # LookupError subclasses that mean a fault inside the read, not a missing subject.
        raise ToolError(
            ErrorCode.EXECUTION_FAILED,
            "reading the subject's history failed; nothing is returned",
        ) from None
    except LookupError:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            f"no entity with id {subject}; an unknown or purged subject has no timeline",
            remedy="Check the id; grid.query finds a node's or edge's entity_id.",
        ) from None
    except ValueError as exc:
        message = str(exc)
        if fields is not None and message.startswith(_UNKNOWN_FIELD_PREFIX):
            raise ToolError(
                ErrorCode.INVALID_INPUT,
                message,
                path=["fields"],
                remedy="grid.schema.describe with the subject's type lists its fields.",
            ) from None
        raise ToolError(
            ErrorCode.EXECUTION_FAILED,
            "reading the subject's history failed; nothing is returned",
        ) from None
    output = _output(result)
    return ToolResult(output=output, rows=len(output["entries"]))


_ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One version of the subject, as its history row recorded it.",
    "additionalProperties": False,
    "required": [
        "version",
        "recorded_at",
        "change",
        "actor",
        "batch_id",
        "event_start",
        "event_end",
        "event_precision",
        "values",
        "changed",
    ],
    "properties": {
        "version": {
            "type": "integer",
            "minimum": 1,
            "description": (
                "The version's 1-based position among all of the subject's history rows, in write order. "
                "A field filter never renumbers it."
            ),
        },
        "recorded_at": {
            "type": "string",
            "description": "When TAP wrote this version (ISO 8601): the transaction time, not the event time.",
        },
        "change": {
            "type": "string",
            "enum": ["created", "changed", "retired"],
            "description": "What this version did: created the subject, changed it, or retired it.",
        },
        "actor": {
            "type": ["integer", "string", "null"],
            "description": "The primary key of the user who wrote this version, or null when none was recorded.",
        },
        "batch_id": {
            "type": ["string", "null"],
            "description": "The batch this version was written in, or null when it was written with no batch.",
        },
        "event_start": {
            "type": ["string", "null"],
            "description": "When the thing happened or began to hold, at this version (ISO 8601); null if none.",
        },
        "event_end": {
            "type": ["string", "null"],
            "description": "When it stopped holding, at this version (ISO 8601, exclusive); null if none.",
        },
        "event_precision": {
            "type": ["string", "null"],
            "description": "How exact the event time's source was: year, month, day or second; null if none.",
        },
        "values": {
            "type": "object",
            "description": "The type's own fields at this version, by field name, as JSON values.",
        },
        "changed": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The fields whose value differs from the previous version; the first version lists every field.",
        },
    },
}

TIMELINE = Tool(
    name="grid.history.timeline",
    description=(
        "How did one node or edge change, who changed it, and when? Returns every recorded version of "
        "the subject, oldest first: when TAP wrote it, whether it created, changed or retired the "
        "subject, the user and batch that wrote it, its event time, the type's field values at that "
        "version and which fields changed. With fields, keeps only the first version, the versions "
        "that changed one of those fields, and the retirement. History is not part of Gryphon; this is "
        "the tool that reads it. complete is false when the recorded versions do not account for every "
        "version the subject has had; the entries are then returned as recorded, never padded."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["subject"],
        "properties": {
            "subject": {
                "type": "string",
                "minLength": 1,
                "description": "The node's or edge's entity_id (a UUID).",
            },
            "fields": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "description": (
                    "Field names of the subject's type. When given, only the first version, the versions "
                    "that changed one of them and the retirement are returned."
                ),
            },
        },
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["subject_id", "entity_type", "recorded_versions", "expected_versions", "complete", "entries"],
        "properties": {
            "subject_id": {"type": "string", "description": "The subject's entity id."},
            "entity_type": {"type": "string", "description": "The subject's entity type slug."},
            "recorded_versions": {"type": "integer", "description": "How many history rows the subject has."},
            "expected_versions": {
                "type": "integer",
                "description": "How many versions the subject has had (its entity version).",
            },
            "complete": {
                "type": "boolean",
                "description": "Whether recorded_versions equals expected_versions, so no version is missing.",
            },
            "entries": {
                "type": "array",
                "description": "The versions, oldest first; with fields, only the ones the filter keeps.",
                "items": _ENTRY_SCHEMA,
            },
        },
    },
    capability=READ_HISTORY_CAPABILITY,
    also_requires=(READ_CAPABILITY,),  # timeline() authorizes both (req-grid-history-timeline rule 7)
    tool_class=ToolClass.READ,
    fn=_timeline,
    over_bound_remedy=(
        "Pass fields to keep only the versions that changed those fields (the first version and the "
        "retirement are always kept)."
    ),
)

TOOLS = (TIMELINE,)
