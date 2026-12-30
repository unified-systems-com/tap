"""``cares.run.inspect``: how a run went, and what it produced (req-tap-ai-run-inspect).

Answered from two stored things only (owner ruling 2026-12-01, Q119d): the run's sealed report and
the nodes the run minted (by their ``tap_run_id``). Beside the report it returns the run's stored
lifecycle fields, among them the configuration revision the run pinned (maintainer ruling
2026-12-05). The source is ``tap_cares.services.run_inspect``
(gated on ``grid.read``); the tool projects its answer and derives nothing from the report.

The output has no field for created, re-observed or retired persistent entities: that history is
not stored per run, so the tool does not claim it (req-tap-ai-run-inspect-4).

TAP-IMPLEMENTS: req-tap-ai-run-inspect@a02ef6af1af8/4a4d51aec890 (surface) —
    cares.run.inspect's declaration: selectors, the output schema with no persistent-history field, its remedy.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import READ_CAPABILITY

if TYPE_CHECKING:
    from tap_cares.services.run_inspect import RunInspection


def _ANY_OF(*names: str) -> dict[str, Any]:  # noqa: N802 - reads as the schema keyword it builds
    """A schema matching an object that has any of ``names``: one selector at a time."""
    return {"anyOf": [{"required": [name]} for name in names]}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _run(run: RunInspection) -> dict[str, Any]:
    return {
        "run_id": str(run.run_id),
        "run_type": run.run_type,
        "owner_job_id": str(run.owner_job_id) if run.owner_job_id is not None else None,
        "status": run.status,
        "conclusion": run.conclusion,
        "conclusion_reason": run.conclusion_reason,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "run_configuration_history_id": run.run_configuration_history_id,
        "run_configuration_version": run.run_configuration_version,
        "report": run.report,
        "minted": {
            "nodes": run.minted,
            "by_type": dict(run.minted_by_type),
            "count": len(run.minted),
        },
    }


def _inspect(inputs: dict[str, Any]) -> ToolResult:
    from tap_cares.services.run_inspect import inspect_runs
    from tap_grid.exceptions import ServiceNotFoundError

    try:
        runs = inspect_runs(
            run_id=inputs.get("run_id"),
            job_id=inputs.get("job_id"),
            run_configuration_id=inputs.get("run_configuration_id"),
            count=inputs.get("count"),
            layer=inputs.get("layer", "full"),
        )
    except ServiceNotFoundError as exc:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            str(exc),
            remedy="Check the id; a run configuration's jobs are listed on its page, and grid.query can find a run node.",
        ) from exc
    except ValueError as exc:
        raise ToolError(ErrorCode.INVALID_INPUT, str(exc)) from exc
    output = [_run(r) for r in runs]
    minted = sum(r["minted"]["count"] for r in output)
    return ToolResult(
        output={"runs": output, "counts": {"runs": len(output), "minted": minted}},
        rows=len(output) + minted,
    )


_UUID = {"type": "string", "format": "uuid"}

_RUN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One run: its stored lifecycle fields, its sealed report as stored, and the nodes it minted.",
    "additionalProperties": False,
    "required": [
        "run_id",
        "run_type",
        "owner_job_id",
        "status",
        "conclusion",
        "conclusion_reason",
        "started_at",
        "finished_at",
        "run_configuration_history_id",
        "run_configuration_version",
        "report",
        "minted",
    ],
    "properties": {
        "run_id": {
            "type": "string",
            "description": "The run node's entity id: the value its minted nodes carry as tap_run_id.",
        },
        "run_type": {
            "type": "string",
            "description": (
                "The run node's type: collection_job, emission_job, action_job, reception_job, or a plugin's own "
                "run type."
            ),
        },
        "owner_job_id": {
            "type": ["string", "null"],
            "description": "The collection, emission, action or reception job that executed the run; a job names itself.",
        },
        "status": {
            "type": "string",
            "description": "Lifecycle status: running, complete, failed or abandoned. complete means the code finished, not that the run did what it was asked; read conclusion.",
        },
        "conclusion": {
            "type": "string",
            "description": "How the run went: complete, partial or failed; empty while running.",
        },
        "conclusion_reason": {
            "type": "string",
            "description": "The machine reason code for the conclusion; empty when it is complete.",
        },
        "started_at": {"type": ["string", "null"], "description": "When the run started (ISO 8601), if it did."},
        "finished_at": {
            "type": ["string", "null"],
            "description": "When the run closed (ISO 8601); null while running.",
        },
        "run_configuration_history_id": {
            "type": ["integer", "null"],
            "description": (
                "The history id of the run configuration revision the run pinned at its start, as its job "
                "holds it. Null for a job that bound no revision (refused at admission, or closed before its "
                "task started) and for a run type that pins none (a plugin's own run)."
            ),
        },
        "run_configuration_version": {
            "type": ["integer", "null"],
            "description": "That revision's version number; null exactly when run_configuration_history_id is null.",
        },
        "report": {
            "type": "object",
            "description": (
                "The sealed run report exactly as stored: schema_version, summary, per-scope status, "
                "authoritative counts, the diagnostics sample with its truncation marker, plugin extension "
                "blocks and the pointers it carries (lifecycle batch, produced batches, owner job). Empty "
                "while the run is running, and for a run closed before the report existed."
            ),
        },
        "minted": {
            "type": "object",
            "description": (
                "The nodes of run-minted types whose tap_run_id is this run. Persistent entities the run re-observed "
                "never carry a tap_run_id and are not here."
            ),
            "additionalProperties": False,
            "required": ["nodes", "by_type", "count"],
            "properties": {
                "nodes": {
                    "type": "array",
                    "description": "Whole nodes in the GRIFT subgraph shape of the requested layer, by type then entity id.",
                    "items": {"type": "object"},
                },
                "by_type": {
                    "type": "object",
                    "description": "How many minted nodes of each type.",
                    "additionalProperties": {"type": "integer"},
                },
                "count": {"type": "integer", "description": "How many minted nodes in all."},
            },
        },
    },
}

RUN_INSPECT = Tool(
    name="cares.run.inspect",
    description=(
        "How did a collector, emitter, action or receiver run go, and what did it produce? Select one run by "
        "run_id, a collection, emission, action or reception job by job_id (its own run plus any plugin runs it "
        "owns), or a run "
        "configuration by run_configuration_id with count (its most recent runs, newest first). Returns "
        "each run's status, conclusion and reason, the configuration revision it pinned, its sealed report "
        "as stored, and the nodes the run "
        "minted (found by tap_run_id). It does not report which persistent entities a run created, "
        "re-observed or retired: that history is not stored per run. A result over the 16 MiB size "
        "backstop is refused with result_too_large; ask for fewer runs or the lite layer."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "run_id": {
                **_UUID,
                "description": (
                    "A run node's entity id: a collection job, an emission job, an action job, a reception job "
                    "or a plugin run."
                ),
            },
            "job_id": {**_UUID, "description": "A collection, emission, action or reception job's entity id."},
            "run_configuration_id": {
                **_UUID,
                "description": "A run configuration's entity id; requires count.",
            },
            "count": {
                "type": "integer",
                "minimum": 1,
                "description": "With run_configuration_id: how many of its most recent runs to return. No default.",
            },
            "layer": {
                "type": "string",
                "enum": ["lite", "full", "extended"],
                "description": "How much of each minted node to return: lite (spine only), full (with its fields) or extended. Defaults to full.",
            },
        },
        "oneOf": [
            {"required": ["run_id"], "not": _ANY_OF("job_id", "run_configuration_id", "count")},
            {"required": ["job_id"], "not": _ANY_OF("run_id", "run_configuration_id", "count")},
            {"required": ["run_configuration_id", "count"], "not": _ANY_OF("run_id", "job_id")},
        ],
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["runs", "counts"],
        "properties": {
            "runs": {"type": "array", "description": "The selected runs, in selection order.", "items": _RUN_SCHEMA},
            "counts": {
                "type": "object",
                "description": "How many runs and minted nodes the answer holds: their sum is the call's row count.",
                "additionalProperties": False,
                "required": ["runs", "minted"],
                "properties": {
                    "runs": {"type": "integer", "description": "Number of runs returned."},
                    "minted": {"type": "integer", "description": "Number of minted nodes across them."},
                },
            },
        },
    },
    capability=READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_inspect,
    over_bound_remedy=(
        "Ask for fewer runs (a smaller count, or one run_id instead of a job_id) or the lite layer; "
        "for one run whose minted nodes alone are too large, read them with grid.query on n.data.tap_run_id, "
        "narrowed by a WHERE or a LIMIT."
    ),
)

TOOLS = (RUN_INSPECT,)
