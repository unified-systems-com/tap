"""``health.report``: the instance's health report, as an agent tool (req-tap-health-agent-tool).

Declared here, in the app that owns health, and registered from ``TapHealthConfig.ready()``
through ``tap_ai.registry.register()`` (app-declared tools, owner ruling 2026-12-04, Q44; Q43b).
The source is ``tap_health.service.run_health`` (req-tap-health-service), a pure producer; the
tool returns ``HealthReport.agent_view()`` unchanged (req-tap-health-agent-tool, owner ruling
2026-12-04, Q42c) and derives nothing from it. An unhealthy instance is a normal result, not an
error: the report is the answer.

The tool holds no health logic and no projection: what a caller sees is decided by
``agent_view()`` in ``tap_health.results``, and the registry authorizes ``health.read`` before
the body runs.

TAP-IMPLEMENTS: req-tap-health-agent-tool@9892594d8b3e/a6c3c8a4d9c8 (surface) —
    health.report's declaration and body: run_health(selection) projected by agent_view(), failures typed.
"""

from __future__ import annotations

from typing import Any

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import HEALTH_READ_CAPABILITY
from tap_health.selection import SELECTION_NAMES, STANDARD_SELECTIONS

_STATUSES = ["healthy", "degraded", "unhealthy", "unknown"]


def _report(inputs: dict[str, Any]) -> ToolResult:
    from tap_health.service import run_health

    try:
        report = run_health(selection=inputs["selection"])
    except ValueError:
        # Unreachable behind the input enum; resolve_selection's message echoes only the caller's input.
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"unknown health selection; valid selections: {', '.join(SELECTION_NAMES)}",
            path=["selection"],
        ) from None
    except Exception:  # noqa: BLE001 — probes are isolated, so this is the runner itself failing.
        raise ToolError(ErrorCode.EXECUTION_FAILED, "running the health probes failed; nothing is returned") from None
    output = report.agent_view()
    return ToolResult(output=output, rows=len(output["probes"]))


_SELECTION_HELP = " ".join(f"{s.name}: {s.description}" for s in STANDARD_SELECTIONS)

_PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One selected probe's result. Every selected probe appears, unknown included; none is filtered.",
    "additionalProperties": False,
    "required": ["name", "status", "critical", "group"],
    "properties": {
        "name": {"type": "string", "description": "The probe's globally unique name, e.g. db, cache, secrets."},
        "status": {
            "type": "string",
            "enum": _STATUSES,
            "description": "This probe's status. unknown means it could not tell, never that it passed.",
        },
        "critical": {
            "type": "boolean",
            "description": "Whether this probe being unhealthy makes the overall status unhealthy.",
        },
        "group": {"type": "string", "description": "The app that owns the probe (core, tap_grid, tap_cares, …)."},
        "code": {
            "type": "string",
            "description": (
                "A stable, probe-namespaced code, present for every result that is not healthy "
                "(e.g. db.query_failed, secrets.required_for_boot_failed). Branch on this, not on detail."
            ),
        },
        "detail": {
            "type": "string",
            "description": "A short human string the probe wrote; never the machine contract.",
        },
        "reasoning": {"type": "string", "description": "Why the probe reached its status, when it says."},
        "context": {
            "type": "object",
            "description": (
                "Structured diagnostics the probe collected (counts, names, paths, free space). Secret values "
                "are replaced by ***REDACTED(<label>)***; secret names are shown."
            ),
        },
    },
}

REPORT = Tool(
    name="health.report",
    description=(
        "Is this TAP instance healthy, and if not, what is wrong? Runs the instance's health probes for one "
        "selection (readiness is the question the boot gates ask) and returns the overall status "
        "(healthy, degraded, unhealthy or unknown), whether a critical probe failed (ok), and every "
        "selected probe's status, criticality, owning group, stable code, detail, reasoning and context. "
        "An unhealthy instance is a normal answer, not an error. liveness is deliberately empty, so it "
        "answers unknown, never healthy. It does not check worker liveness, and it does not say what "
        "failed at boot (the boot record does). Side effects, though it changes no grid data: each call "
        "writes and deletes a cache key, writes and removes a probe file in each plugin data directory, "
        "and makes two loopback HTTP GETs to this instance's web tier. When the database is down the CLI "
        "cannot resolve the caller, and answers database_unavailable with the db probe's result instead."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["selection"],
        "properties": {
            "selection": {
                "type": "string",
                "enum": list(SELECTION_NAMES),
                "description": f"Which question to ask; there is no default. {_SELECTION_HELP}",
            },
        },
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["status", "ok", "selection", "probes"],
        "properties": {
            "status": {
                "type": "string",
                "enum": _STATUSES,
                "description": (
                    "The overall verdict for this selection: unhealthy if a critical probe is unhealthy; "
                    "degraded if any probe is degraded or a non-critical one unhealthy; unknown if no probe ran."
                ),
            },
            "ok": {"type": "boolean", "description": "False only when a critical probe is unhealthy."},
            "selection": {"type": "string", "description": "The selection this verdict answers."},
            "probes": {
                "type": "array",
                "description": "Every selected probe, in (group, name) order.",
                "items": _PROBE_SCHEMA,
            },
        },
    },
    capability=HEALTH_READ_CAPABILITY,
    tool_class=ToolClass.READ,
    fn=_report,
    over_bound_remedy=(
        "There is no narrower selection that drops probes (readiness and all run the same set today); "
        "run manage.py health --set <selection> --json inside the container instead."
    ),
)

TOOLS = (REPORT,)
