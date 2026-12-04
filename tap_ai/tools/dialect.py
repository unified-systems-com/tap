"""``grid.query.help``: the Gryphon dialect for an agent that has never read its source (req-tap-ai-dialect).

The content is data, not code: ``tap_ai/dialect/tap_ai.dialect_help.json``, written from the language spec
(``tap_grid/specs/spec-grid-traversal-language.md``) and validated at load against
``tap_ai/dialect/dialect-help.schema.json``. The tool's output schema is built from that same schema, so the
file, the loader and the declared output cannot describe three different shapes.

Every worked example and every refusal trigger in the file is executed against a fixture grid by
``tap_ai/tests/test_dialect_examples.py`` (req-tap-ai-dialect-2), so an example Gryphon stops
accepting, or a refusal whose message changes, fails the build.

TAP-IMPLEMENTS: req-tap-ai-dialect@24db0f009a8c/f2ff515954cd (surface) —
    grid.query.help: loads and validates the help file, returns all of it or one topic, under grid.discover.
"""

from __future__ import annotations

import copy
import functools
import json
from pathlib import Path
from typing import Any

import jsonschema

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import DISCOVER_CAPABILITY

DIALECT_DIR = Path(__file__).resolve().parent.parent / "dialect"
HELP_PATH = DIALECT_DIR / "tap_ai.dialect_help.json"
SCHEMA_PATH = DIALECT_DIR / "dialect-help.schema.json"

_SECTIONS = ("topics", "refusals", "examples")


class DialectHelpError(Exception):
    """``tap_ai.dialect_help.json`` fails its schema or its cross-references: a server bug, never a caller error."""


def _inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    """``node`` with every local ``#/$defs/<name>`` reference replaced by a copy of the definition."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return _inline_refs(copy.deepcopy(defs[ref.removeprefix("#/$defs/")]), defs)
        return {key: _inline_refs(value, defs) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline_refs(item, defs) for item in node]
    return node


@functools.cache
def _schema() -> dict[str, Any]:
    """The help file's JSON Schema."""
    with SCHEMA_PATH.open(encoding="utf-8") as handle:
        schema: dict[str, Any] = json.load(handle)
    return schema


def _check_references(help_doc: dict[str, Any]) -> None:
    """Refuse duplicate ids and any reference to an id the file does not define."""
    seen: set[str] = set()
    for section in _SECTIONS:
        for entry in help_doc[section]:
            if entry["id"] in seen:
                raise DialectHelpError(f"{HELP_PATH}: id {entry['id']!r} is defined more than once")
            seen.add(entry["id"])
    topic_ids = {entry["id"] for entry in help_doc["topics"]}
    example_ids = {entry["id"] for entry in help_doc["examples"]}
    refusal_ids = {entry["id"] for entry in help_doc["refusals"]}
    dangling: list[str] = []
    for topic in help_doc["topics"]:
        dangling += [f"{topic['id']} -> {ref}" for ref in topic["examples"] if ref not in example_ids]
        dangling += [f"{topic['id']} -> {ref}" for ref in topic["refusals"] if ref not in refusal_ids]
    for example in help_doc["examples"]:
        dangling += [f"{example['id']} -> {ref}" for ref in example["topics"] if ref not in topic_ids]
    if dangling:
        raise DialectHelpError(f"{HELP_PATH}: references to undefined ids: {dangling}")


@functools.cache
def load_help() -> dict[str, Any]:
    """The help content, validated against its schema and its own cross-references.

    Raises:
        DialectHelpError: The file fails its schema, repeats an id, or references an undefined id.
    """
    with HELP_PATH.open(encoding="utf-8") as handle:
        help_doc: dict[str, Any] = json.load(handle)
    try:
        jsonschema.Draft202012Validator(_schema()).validate(help_doc)
    except jsonschema.ValidationError as exc:
        raise DialectHelpError(f"{HELP_PATH} fails {SCHEMA_PATH.name}: {exc.message}") from exc
    _check_references(help_doc)
    return help_doc


def _index(help_doc: dict[str, Any]) -> list[dict[str, str]]:
    """Every addressable id with its kind and title, in file order."""
    entries = [{"id": t["id"], "kind": t["kind"], "title": t["title"]} for t in help_doc["topics"]]
    entries += [{"id": r["id"], "kind": "refusal", "title": r["title"]} for r in help_doc["refusals"]]
    entries += [{"id": e["id"], "kind": "example", "title": e["question"]} for e in help_doc["examples"]]
    return entries


def _help(inputs: dict[str, Any]) -> ToolResult:
    """The whole help with its index, or the one topic, refusal or example asked for."""
    help_doc = load_help()
    topic = inputs.get("topic")
    if topic is None:
        return ToolResult(
            output={
                "source": help_doc["source"],
                "index": _index(help_doc),
                **{section: help_doc[section] for section in _SECTIONS},
            }
        )
    for section in _SECTIONS:
        for entry in help_doc[section]:
            if entry["id"] == topic:
                output: dict[str, Any] = {"source": help_doc["source"]}
                output.update({name: ([entry] if name == section else []) for name in _SECTIONS})
                return ToolResult(output=output)
    raise ToolError(
        ErrorCode.NOT_FOUND,
        f"no dialect help topic {topic!r}",
        known=[entry["id"] for entry in _index(help_doc)],
        remedy="Call grid.query.help with no topic for the index, or pass one of the known ids.",
    )


def _output_schema() -> dict[str, Any]:
    """The tool's output schema, built from the help file's own schema definitions."""
    schema = _schema()
    defs = schema["$defs"]
    sections = {name: _inline_refs(copy.deepcopy(schema["properties"][name]), defs) for name in _SECTIONS}
    for name in _SECTIONS:
        sections[name]["description"] += " With a topic: only the matching entry, or empty when it is in another list."
        sections[name].pop("minItems", None)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["source", *_SECTIONS],
        "properties": {
            "source": _inline_refs(copy.deepcopy(defs["source"]), defs),
            "index": {
                "type": "array",
                "description": "Every topic, refusal and example id with its kind and title; present only without a topic.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "description": "One addressable entry.",
                    "required": ["id", "kind", "title"],
                    "properties": {
                        "id": {"type": "string", "description": "Pass as topic to get this entry alone."},
                        "kind": {
                            "type": "string",
                            "description": "clause, operator, path, semantics or cypher for a topic; refusal; example.",
                        },
                        "title": {
                            "type": "string",
                            "description": "The topic or refusal title, or the example's question.",
                        },
                    },
                },
            },
            **sections,
        },
    }


HELP = Tool(
    name="grid.query.help",
    description=(
        "Teach the Gryphon query language that grid.query runs. Gryphon looks like Cypher and is not Cypher: "
        "it refuses constructs Cypher accepts and differs in meaning in places (several MATCH clauses union, "
        "one global WHERE, =~ is a substring search, per-type fields live under .data). Returns grammar notes "
        "by topic (clauses, operators, field paths, parameters, results, the differences from Cypher), the "
        "refusals grid.query returns with their remedies, and worked examples (a question, the Gryphon text, "
        "its params and the shape of the answer). Call it with no topic for everything plus an index; pass a "
        "topic id (e.g. 'match', 'field-paths', 'differs-from-cypher', 'refusal.type-mismatch', "
        "'example.optional-count') for that part alone. Returns no graph data; grid.schema.describe gives "
        "the grid's own types and fields."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "topic": {
                "type": "string",
                "minLength": 1,
                "description": "A topic, refusal or example id from the index; omit for the whole help.",
            },
        },
    },
    output_schema=_output_schema(),
    capability=DISCOVER_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_help,
)

TOOLS = (HELP,)
