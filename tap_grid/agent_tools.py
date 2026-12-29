"""``grid.grift.submit`` and ``grid.grift.validate``: GRIFT submission as agent tools.

Declared here, in the app that owns the grid, and registered from ``TapGridConfig.ready()`` through
``tap_ai.registry.register()`` (req-tap-ai-plugin-tools). Neither holds data logic: each calls one
``tap_grid.grift`` function as the bound caller, so the human is the actor of every write and a bearer
token's scopes cap every check the import makes.

``grid.grift.submit`` is a ``write`` tool. A document is not one transaction: each batch commits alone,
so a result with ``success`` false can still name batches that landed. Before anything is written the
tool asks ``grift_required_capabilities`` what this document needs and authorizes each capability as the
caller; a missing one refuses the whole call and no batch runs.

TAP-IMPLEMENTS: req-grid-import-grift-agent-tools@6bc362eee803/b316198e6d81 (surface) —
    the two declarations and bodies: grid.grift.submit over grift_import with the pre-check and the late
    refusal, grid.grift.validate over the preflight-only entry.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import (
    DELETE_CAPABILITY,
    IMPORT_GRIFT_CAPABILITY,
    PURGE_CAPABILITY,
    READ_CAPABILITY,
    WRITE_CAPABILITY,
)

SUBMIT_NAME = "grid.grift.submit"
VALIDATE_NAME = "grid.grift.validate"

# Every import reads the grid in its preflight and writes through the batch writer, whose backstops ask
# for grid.read and grid.write of every caller (the grid.import_grift cover satisfies neither). So every
# call requires both, and the registry checks them at the top.
SUBMIT_ALSO_REQUIRES = (READ_CAPABILITY, WRITE_CAPABILITY)
# Capabilities only some documents need (req-tap-ai-tool-may-require): a document that removes nothing
# asks for neither, so a caller without grid.delete may still submit it.
SUBMIT_MAY_REQUIRE = (DELETE_CAPABILITY, PURGE_CAPABILITY)


def _issues(issues: list[Any]) -> list[dict[str, Any]]:
    return [dataclasses.asdict(issue) for issue in issues]


def _late_refusal(issue: Any) -> ToolError:
    """The registry's typed refusal for a ``permission_denied`` issue, when no batch landed.

    The same answer the pre-check gives. ``insufficient_scope`` only for a capability the tool declares: a
    scope refusal of any other capability is a declaration defect, and the caller is never told to obtain a
    scope the tool does not declare (req-tap-ai-tool-may-require rule 6).
    """
    capability = issue.capability
    if issue.refusal_kind == "scope":
        if capability in SUBMIT.capabilities:
            return ToolError(
                ErrorCode.INSUFFICIENT_SCOPE,
                f"the token's scopes do not cover {capability!r}, which this document requires; nothing was written",
                scopes=[capability],
            )
        return ToolError(
            ErrorCode.EXECUTION_FAILED,
            f"{SUBMIT_NAME} needed a capability it does not declare ({capability!r}); this is a server bug in "
            "the tool's declaration, and nothing was written",
            undeclared_capability=capability,
        )
    return ToolError(
        ErrorCode.CAPABILITY_DENIED,
        f"the caller lacks capability {capability!r}, which this document requires; nothing was written",
        capability=capability,
    )


def _submit(inputs: dict[str, Any]) -> ToolResult:
    """Import one GRIFT document as the caller, refusing it whole when the caller may not do what it asks.

    TAP-IMPLEMENTS: req-grid-import-grift-agent-tools@6bc362eee803/565fd4ffe8f9 (enforcement) —
        grid.grift.submit: the pre-check before any write, the import as the caller, and the late refusal.
    """
    from tap_auth import policy
    from tap_grid.caller_context import get_caller_context
    from tap_grid.grift import grift_import, grift_required_capabilities

    document = inputs["document"]
    caller = get_caller_context()
    needs = grift_required_capabilities(document)
    if needs.issues:
        # No answer (the document fails the schema or its upgrade), so there is nothing to authorize against
        # and the import is not started: no batch runs without the whole-document check (rule 5).
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            "the document could not be read, so nothing was written; grid.grift.validate reports the same issues",
            issues=[dataclasses.asdict(issue) for issue in needs.issues],
        )
    for capability in sorted(needs.capabilities):
        # A refusal here is raised to the registry, which answers capability_denied or, for a capability
        # this tool declares and the token's scopes omit, insufficient_scope.
        policy.authorize(caller, capability, operation=f"agent_tool:{SUBMIT_NAME}")

    result = grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift as the caller the registry already authorized
        document, dangling_edge_mode=inputs["dangling_edge_mode"]
    )
    landed = tuple(batch.batch_entity_id for batch in result.imported_batches if batch.landed)
    if not landed:
        denied = next((issue for issue in result.errors if issue.code == "permission_denied"), None)
        if denied is not None:
            raise _late_refusal(denied)
    output = dataclasses.asdict(result)
    for row, batch in zip(output["imported_batches"], result.imported_batches, strict=True):
        row["landed"] = batch.landed
    return ToolResult(output=output, batches=landed)


def _validate(inputs: dict[str, Any]) -> ToolResult:
    """Run the import's preflight on one GRIFT document and write nothing.

    TAP-IMPLEMENTS: req-grid-import-grift-agent-tools@6bc362eee803/e79f6e351b69 (surface) —
        grid.grift.validate: the preflight-only entry's report, with the checks it did not run stated.
    """
    from tap_grid.grift import grift_preflight

    report = grift_preflight(inputs["document"], dangling_edge_mode=inputs["dangling_edge_mode"])
    return ToolResult(
        output={
            "ok": report.ok,
            "grift_version": report.grift_version,
            "dangling_edge_mode": report.dangling_edge_mode,
            "errors": _issues(report.errors),
            "warnings": _issues(report.warnings),
            "skipped_batches": [dataclasses.asdict(batch) for batch in report.skipped_batches],
            "in_transaction_checks_run": False,
        }
    )


_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["document", "dangling_edge_mode"],
    "properties": {
        "document": {
            "type": "object",
            "description": (
                "One GRIFT document as a JSON object: metadata, _reserved and batches. Removals (deletes, "
                "purges) and retirement blocks ride inside it. A larger submission is split into several calls."
            ),
        },
        "dangling_edge_mode": {
            "type": "string",
            "enum": ["strict", "permissive"],
            "description": (
                "What to do with an edge whose endpoint does not exist: strict fails the document at "
                "preflight; permissive skips only those edges and reports each. Required; there is no default."
            ),
        },
    },
}

_ISSUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One issue. Fields that do not apply to its code are null.",
    "required": ["code", "message", "phase", "path"],
    "properties": {
        "code": {"type": "string", "description": "The stable issue code, e.g. dangling_edge or permission_denied."},
        "message": {"type": "string", "description": "What went wrong, for a person or a model to read."},
        "phase": {
            "type": "string",
            "enum": ["parse", "schema", "validation", "preflight", "execution"],
            "description": "Where it was found. Only execution issues come from inside a batch's transaction.",
        },
        "path": {"type": "string", "description": "The JSONPath of the part of the document the issue is about."},
        "entity_id": {"type": ["string", "null"], "description": "The entity the issue is about, when it names one."},
        "batch_entity_id": {"type": ["string", "null"], "description": "The batch the issue belongs to."},
        "entity_type": {"type": ["string", "null"], "description": "The entity's type slug, when known."},
        "operation": {"type": ["string", "null"], "description": "The write operation that failed, when one did."},
        "from_entity_id": {"type": ["string", "null"], "description": "An edge issue's source endpoint id."},
        "to_entity_id": {"type": ["string", "null"], "description": "An edge issue's target endpoint id."},
        "edge_entity_id": {"type": ["string", "null"], "description": "The edge an endpoint issue is about."},
        "entity_expected_version": {
            "type": ["integer", "null"],
            "description": "For entity_version_conflict: the version the document expected.",
        },
        "actual_entity_version": {
            "type": ["integer", "null"],
            "description": "For entity_version_conflict: the version found; null when the entity is missing.",
        },
        "capability": {
            "type": ["string", "null"],
            "description": "For permission_denied: the capability that was refused.",
        },
        "refusal_kind": {
            "type": ["string", "null"],
            "enum": ["capability", "scope", None],
            "description": (
                "For permission_denied: capability when the caller does not hold it, scope when the caller "
                "holds it and the token's scopes omit it."
            ),
        },
    },
}

_SKIPPED_BATCHES: dict[str, Any] = {
    "type": "array",
    "description": "Batches not imported because this grid already holds them. Importing a batch twice is a no-op.",
    "items": {
        "type": "object",
        "description": "One skipped batch.",
        "properties": {
            "batch_entity_id": {"type": "string", "description": "The batch's entity id."},
        },
    },
}

_SUBMIT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": [
        "success",
        "grift_version",
        "import_mode",
        "dangling_edge_mode",
        "reference_time",
        "counts",
        "imported_batches",
        "skipped_batches",
        "errors",
        "warnings",
    ],
    "properties": {
        "success": {
            "type": "boolean",
            "description": (
                "True only when no batch reported an error. False does NOT mean nothing was written: each "
                "batch commits alone, so read imported_batches for the ones with landed true."
            ),
        },
        "grift_version": {"type": "string", "description": "The format version the document stated."},
        "import_mode": {"type": "string", "description": "Always upsert: create if new, replace if present."},
        "dangling_edge_mode": {"type": "string", "description": "The mode this import ran with."},
        "reference_time": {"type": "string", "description": "The import's reference time, ISO 8601."},
        "counts": {
            "type": "object",
            "description": "Totals across the document: batches, nodes and edges imported, removed and skipped.",
            "additionalProperties": {"type": "integer"},
        },
        "imported_batches": {
            "type": "array",
            "description": "Every batch that was executed, in document order, whether it landed or failed.",
            "items": {
                "type": "object",
                "description": "One executed batch and what it did.",
                "required": ["batch_entity_id", "path", "landed", "errors_count", "warnings_count"],
                "properties": {
                    "batch_entity_id": {"type": "string", "description": "The batch's entity id."},
                    "path": {"type": "string", "description": "The batch's JSONPath in the document."},
                    "landed": {
                        "type": "boolean",
                        "description": "True when the batch's transaction committed and its writes are on the grid.",
                    },
                    "errors_count": {"type": "integer", "description": "Errors this batch reported."},
                    "warnings_count": {"type": "integer", "description": "Warnings this batch reported."},
                },
            },
        },
        "skipped_batches": _SKIPPED_BATCHES,
        "errors": {
            "type": "array",
            "description": "Every error, preflight and execution. A preflight error means no batch ran.",
            "items": _ISSUE_SCHEMA,
        },
        "warnings": {"type": "array", "description": "Issues that did not fail a batch.", "items": _ISSUE_SCHEMA},
    },
}

_VALIDATE_OUTPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "ok",
        "grift_version",
        "dangling_edge_mode",
        "errors",
        "warnings",
        "skipped_batches",
        "in_transaction_checks_run",
    ],
    "properties": {
        "ok": {"type": "boolean", "description": "True when the preflight found no error."},
        "grift_version": {"type": "string", "description": "The format version the document stated."},
        "dangling_edge_mode": {"type": "string", "description": "The mode the preflight ran with."},
        "errors": {
            "type": "array",
            "description": "The errors an import of this document would report before running any batch.",
            "items": _ISSUE_SCHEMA,
        },
        "warnings": {
            "type": "array",
            "description": "Preflight issues that would not stop an import.",
            "items": _ISSUE_SCHEMA,
        },
        "skipped_batches": _SKIPPED_BATCHES,
        "in_transaction_checks_run": {
            "type": "boolean",
            "description": (
                "Always false. A clean answer is not a promise: target existence, tombstone state, expected "
                "versions and the capabilities each batch asks for are checked only inside an import."
            ),
        },
    },
}

SUBMIT = Tool(
    name=SUBMIT_NAME,
    description=(
        "WRITES to the grid: imports one GRIFT document as you. Use it to create or replace nodes and edges, "
        "and to end, retire or purge them, in batches. A document is NOT one transaction: each batch commits "
        "alone, so a result with success false can still have written earlier batches; imported_batches says "
        "which landed. A batch id the grid already holds is skipped, so resubmitting a document is safe. "
        "A retirement is not undone by any tool. The document is checked before anything is written: if it "
        "asks for something you may not do (a removal without grid.delete), the whole call is refused and "
        "nothing is written. Call grid.grift.validate first to check a document without writing."
    ),
    input_schema=_INPUT_SCHEMA,
    output_schema=_SUBMIT_OUTPUT,
    capability=IMPORT_GRIFT_CAPABILITY,
    tool_class=ToolClass.WRITE,
    fn=_submit,
    over_bound_remedy="Submit fewer batches per call; the batches that landed are named in landed_batches.",
    also_requires=SUBMIT_ALSO_REQUIRES,
    may_require=SUBMIT_MAY_REQUIRE,
)

VALIDATE = Tool(
    name=VALIDATE_NAME,
    description=(
        "Checks one GRIFT document the way an import would before it writes, and writes nothing. Returns the "
        "errors and warnings an import's preflight would report. A clean answer is not a promise: checks made "
        "inside each batch's transaction are not run. Use it before grid.grift.submit."
    ),
    input_schema=_INPUT_SCHEMA,
    output_schema=_VALIDATE_OUTPUT,
    capability=IMPORT_GRIFT_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_validate,
    over_bound_remedy="Validate fewer batches per call.",
    also_requires=(READ_CAPABILITY,),
)

TOOLS = (SUBMIT, VALIDATE)
