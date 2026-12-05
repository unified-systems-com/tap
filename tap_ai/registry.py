"""The one transport-neutral agent tool registry (req-tap-ai-registry).

A tool is declared once here — name, description, described input and output schemas, required
capability, class, and the function it calls — and every adapter (the CLI now; later the
planned MCP plugin, which is not core code) carries the same declarations through :func:`call` and :func:`list_tools`. Adapters
resolve the caller and format the answer; they hold no query, Search, schema, run or plugin logic
(req-tap-ai-registry-4).

The call path, in order:

1. a named actor is required (``missing_actor`` otherwise, before anything runs);
2. the tool's capability is authorized through ``tap_auth.policy`` (``capability_denied`` names it);
3. the input is validated against the tool's input schema (``invalid_input``);
4. the tool runs in-process with the caller bound as the active ``CallerContext``;
5. the result is checked against the set row and byte bounds (``result_too_large``, never cut);
6. the result is validated against the tool's output schema (a violation is a server error);
7. one log record is written, whatever happened (req-tap-ai-audit-1).

Any app, core or plugin, registers its own tools from its own ``AppConfig.ready()`` with
:func:`register`, passing itself as ``app``; the registry records that app's label on the tool
(req-tap-ai-plugin-tools; owner ruling 2026-12-04, Q44). A registration made before ``tap_ai``'s
own ``ready()`` marks the registry ready is queued and applied then, through the same checks, so
the order of apps in ``INSTALLED_APPS`` does not matter.

TAP-IMPLEMENTS: req-tap-ai-registry@f48035272be6/32510bb701f2 (derivation) —
    the one registry: declaration checks, capability-filtered listing, typed errors, schemas enforced both ways.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import jsonschema
from django.db import InterfaceError, OperationalError

from tap_ai import audit, bounds
from tap_ai.errors import ErrorCode, ReadOnlyViolation, ToolDeclarationError, ToolError
from tap_auth import capabilities as caps
from tap_auth import policy
from tap_auth.errors import AuthzError, CapabilityDenied, InactiveActor, MissingActor
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

if TYPE_CHECKING:
    from django.apps import AppConfig


class ToolClass(StrEnum):
    """What a tool does to the grid. Phase 1 registers ``read`` only (req-tap-ai-read-only)."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True)
class ToolResult:
    """What a tool function returns: its output, and how many rows it carries (``None``: not a row result)."""

    output: dict[str, Any]
    rows: int | None = None


@dataclass(frozen=True)
class Tool:
    """One agent tool declaration.

    Attributes:
        name: Dotted name, e.g. ``grid.query``; the name every adapter shows.
        description: Written for a model to read: what the tool answers and when to use it.
        input_schema: JSON Schema for the input object; every property described.
        output_schema: JSON Schema for the output object; every property described.
        capability: The TAP capability a call requires.
        tool_class: ``read`` in phase 1.
        fn: The tool body. Takes the validated input, returns a :class:`ToolResult`. It calls the
            owning app's service functions and holds no data logic of its own.
        over_bound_remedy: What to do when a result is over a row or byte bound, for a tool whose
            input is not a query (``None``: the query remedy, narrow it or add a LIMIT).
        app: The label of the app that registered the tool. A declaration leaves it ``None``;
            :func:`register` sets it from the registering app, so every registered tool has one.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    capability: str
    tool_class: ToolClass
    fn: Callable[[dict[str, Any]], ToolResult]
    over_bound_remedy: str | None = None
    app: str | None = None

    def describe(self) -> dict[str, Any]:
        """The tool as an adapter presents it: everything but the function, with the app that registered it."""
        return {
            "name": self.name,
            "app": self.app,
            "description": self.description,
            "capability": self.capability,
            "class": self.tool_class.value,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
        }


_REGISTRY: dict[str, Tool] = {}

# Registrations made before tap_ai's ready() marked the registry ready, in arrival order
# (req-tap-ai-plugin-tools, owner ruling 2026-12-04, Q44b). mark_ready() applies them.
_PENDING: list[tuple[Tool, str]] = []
_ready = False


def _undescribed(schema: Any, path: str) -> list[str]:
    """Every property under ``schema`` (recursively) that carries no ``description``."""
    found: list[str] = []
    if not isinstance(schema, dict):
        return found
    for key, sub in (schema.get("properties") or {}).items():
        where = f"{path}.{key}"
        if not isinstance(sub, dict) or not str(sub.get("description", "")).strip():
            found.append(where)
        found.extend(_undescribed(sub, where))
    items = schema.get("items")
    if isinstance(items, dict):
        found.extend(_undescribed(items, f"{path}[]"))
    for keyword in ("anyOf", "oneOf", "allOf"):
        for i, branch in enumerate(schema.get(keyword) or []):
            found.extend(_undescribed(branch, f"{path}<{keyword}{i}>"))
    return found


def register(tool: Tool, *, app: AppConfig) -> Tool:
    """Register ``tool`` for ``app``, the app whose ``ready()`` is calling; queued until the registry is ready.

    Any app, core or plugin, registers its own tools this way (owner ruling 2026-12-04, Q44a).
    ``app`` is required, never inferred: the registry records its label on the tool, and every
    listing, description and call record shows it. Before ``tap_ai``'s ``ready()`` has run
    :func:`mark_ready`, the registration is queued and returns the declaration unregistered;
    :func:`mark_ready` applies it through the same checks, so a refused declaration still fails
    start-up (Q44b).

    TAP-IMPLEMENTS: req-tap-ai-plugin-tools@923724017a66/5a1be3788cd8 (enforcement) —
        every app's registration enters here: the registering app is required and recorded; early ones queue.

    Returns:
        The registered tool, carrying ``app``; or, while queued, the declaration as given.

    Raises:
        ReadOnlyViolation, ToolDeclarationError: As :func:`_apply`, once the registry is ready.
    """
    if not _ready:
        _PENDING.append((tool, app.label))
        return tool
    return _apply(tool, app.label)


def mark_ready() -> None:
    """Mark the registry ready and apply every queued registration, in arrival order.

    Called once from ``TapAiConfig.ready()``. Idempotent: a second call finds nothing queued.

    Raises:
        ReadOnlyViolation, ToolDeclarationError: A queued declaration is refused; start-up fails.
    """
    global _ready
    _ready = True
    while _PENDING:
        tool, label = _PENDING.pop(0)
        _apply(tool, label)


def _apply(tool: Tool, app_label: str) -> Tool:
    """Add a tool to the registry, refusing a malformed or forbidden declaration.

    TAP-IMPLEMENTS: req-tap-ai-read-only@5910744bd320/496ab11596fd (enforcement) —
        every tool enters through here, so a write-class tool is refused at start-up in this one place.

    Raises:
        ReadOnlyViolation: The tool is ``write``-class (req-tap-ai-read-only-1).
        ToolDeclarationError: Duplicate name, unknown capability, an input or output schema that is
            not a valid object schema, or a property without a description (req-ai-machine-legible).
    """
    if tool.tool_class is not ToolClass.READ:
        raise ReadOnlyViolation(
            f"tool {tool.name!r} is {tool.tool_class.value!r}-class; phase 1 registers read tools only "
            "while req-ai-readonly-v0 stands — adding a write tool is a spec change, not a code change"
        )
    if tool.name in _REGISTRY:
        raise ToolDeclarationError(
            f"tool {tool.name!r} is already registered (by app {_REGISTRY[tool.name].app!r}); "
            f"app {app_label!r} cannot register it again"
        )
    if caps.get_capability(tool.capability) is None:
        raise ToolDeclarationError(f"tool {tool.name!r} requires unknown capability {tool.capability!r}")
    if not tool.description.strip():
        raise ToolDeclarationError(f"tool {tool.name!r} has no description")
    for label, schema in (("input", tool.input_schema), ("output", tool.output_schema)):
        if schema.get("type") != "object":
            raise ToolDeclarationError(f"tool {tool.name!r}: the {label} schema must be an object schema")
        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as exc:
            raise ToolDeclarationError(f"tool {tool.name!r}: invalid {label} schema: {exc.message}") from exc
        undescribed = _undescribed(schema, label)
        if undescribed:
            raise ToolDeclarationError(f"tool {tool.name!r}: properties without a description: {undescribed}")
    registered = replace(tool, app=app_label)
    _REGISTRY[tool.name] = registered
    return registered


def all_tools() -> list[Tool]:
    """Every registered tool, by name. Unfiltered: for tests and declarations, not for callers."""
    return [_REGISTRY[name] for name in sorted(_REGISTRY)]


def list_tools(caller: CallerContext) -> list[Tool]:
    """The tools ``caller`` may call: a tool whose capability it lacks is absent (req-tap-ai-registry-3)."""
    return [tool for tool in all_tools() if policy.can(caller, tool.capability)]


def get_tool(name: str, caller: CallerContext | None = None) -> Tool:
    """The tool named ``name``.

    The ``unknown_tool`` error lists, as ``known``, the tools ``caller`` may list, so a guessed bad
    name reveals nothing the capability-filtered listing hides (req-tap-ai-registry-3). With no
    caller there is no listing to give, so ``known`` is omitted.

    Raises:
        ToolError: ``unknown_tool``.
    """
    tool = _REGISTRY.get(name) if isinstance(name, str) else None
    if tool is not None:
        return tool
    details: dict[str, Any] = {}
    if caller is not None:
        details["known"] = [t.name for t in list_tools(caller)]
    raise ToolError(ErrorCode.UNKNOWN_TOOL, f"no tool named {name!r}", **details)


@contextmanager
def database_reachable(step: str) -> Iterator[None]:
    """Turn a lost database connection during ``step`` into the typed ``database_unavailable`` refusal.

    Resolving the actor and authorizing a capability both read the database, so when it is
    unreachable every call, listing and description fails before any tool runs. That is an
    answer an agent can act on, not a traceback (owner ruling 2026-12-04, Q43d). The driver's
    message is dropped (``from None``): it can carry the host, port and role. An adapter may add
    the ``db`` health probe's own result to the refusal; the registry stays free of health code.

    Raises:
        ToolError: ``database_unavailable``, naming ``step``.
    """
    try:
        yield
    except OperationalError, InterfaceError:
        raise ToolError(
            ErrorCode.DATABASE_UNAVAILABLE,
            f"the database could not be reached while {step}; nothing ran",
        ) from None


def _authorize(caller: CallerContext, tool: Tool) -> None:
    """Authorize the tool's capability, turning a policy denial into the typed tool error."""
    try:
        policy.authorize(caller, tool.capability, operation=f"agent_tool:{tool.name}")
    except MissingActor as exc:
        raise ToolError(ErrorCode.MISSING_ACTOR, str(exc)) from exc
    except InactiveActor as exc:
        raise ToolError(ErrorCode.INACTIVE_ACTOR, str(exc)) from exc
    except CapabilityDenied as exc:
        raise ToolError(
            ErrorCode.CAPABILITY_DENIED,
            f"the caller lacks capability {tool.capability!r}, which {tool.name!r} requires",
            capability=tool.capability,
        ) from exc


def _check_bounds(tool: Tool, result: ToolResult, output_bytes: int) -> None:
    """Refuse a result over a set row or byte bound; never return part of it (req-tap-ai-bounds-3)."""
    have = bounds.configured()
    row_bound = have.get(bounds.ROWS_PER_RESULT)
    if row_bound is not None and result.rows is not None and result.rows > row_bound:
        raise ToolError(
            ErrorCode.RESULT_TOO_LARGE,
            f"{tool.name} produced {result.rows} rows, over the bound of {row_bound}; nothing is returned. "
            + (
                tool.over_bound_remedy
                or "Narrow the query (a tighter WHERE, fewer RETURN columns) or add a LIMIT under the bound."
            ),
            bound=bounds.ROWS_PER_RESULT,
            limit=row_bound,
            produced=result.rows,
        )
    byte_bound = have.get(bounds.BYTES_PER_RESPONSE)
    if byte_bound is not None and output_bytes > byte_bound:
        raise ToolError(
            ErrorCode.RESULT_TOO_LARGE,
            f"{tool.name} produced {output_bytes} bytes, over the bound of {byte_bound}; nothing is returned. "
            + (tool.over_bound_remedy or "Narrow the query (fewer RETURN columns, a tighter WHERE) or add a LIMIT."),
            bound=bounds.BYTES_PER_RESPONSE,
            limit=byte_bound,
            produced=output_bytes,
        )


def encode(payload: Any) -> str:
    """The one canonical JSON encoding: what the byte bound and the log measure, and what adapters emit.

    Compact, keys sorted, ASCII-only (``ensure_ascii``), so its length in characters is its length in
    UTF-8 bytes. An adapter writes this string as the whole response, so the size the bound admitted
    is the size the caller receives. Strict: ``allow_nan=False``, so it never emits ``NaN`` or
    ``Infinity``, which are not JSON.

    Raises:
        ValueError: The payload holds a non-finite float.
    """
    return json.dumps(payload, default=str, separators=(",", ":"), sort_keys=True, ensure_ascii=True, allow_nan=False)


def encoded_size(payload: Any) -> int:
    """The size in bytes of :func:`encode`'s output."""
    return len(encode(payload).encode("utf-8"))


def _input_size(inputs: Any) -> int:
    """The input's encoded size for the record; 0 when absent or not encodable (it is refused later)."""
    if inputs is None:
        return 0
    try:
        return encoded_size(inputs)
    except ValueError:
        return 0


def logged_name(name: Any) -> str:
    """The tool name a call record carries: the registered name, or ``audit.UNKNOWN_TOOL`` for anything else.

    An unregistered name is caller text, not an identifier; recording it would carry arbitrary content
    (a newline that forges a log line, say) into a record that holds sizes and identities only.
    """
    tool = _REGISTRY.get(name) if isinstance(name, str) else None
    return tool.name if tool is not None else audit.UNKNOWN_TOOL


def logged_app(name: Any) -> str | None:
    """The app a call record names: the registered tool's app, or ``None`` when no registered tool is named."""
    tool = _REGISTRY.get(name) if isinstance(name, str) else None
    return tool.app if tool is not None else None


def call(
    name: str,
    inputs: Any,
    *,
    caller: CallerContext,
    adapter: str,
    delegator: str | None = None,
    client: str | None = None,
) -> dict[str, Any]:
    """Run one tool for ``caller`` and return its output, or raise :class:`ToolError`.

    TAP-IMPLEMENTS: req-tap-ai-caller@077ccfcc3f20/fb66b071be56 (enforcement) —
        every adapter's call path: no named actor is missing_actor before anything runs, and the caller
        is bound as the CallerContext the service layer authorizes against.

    Args:
        name: The tool's dotted name.
        inputs: The input object, validated against the tool's input schema here.
        caller: The bound caller. The adapter resolves it; the registry never invents one.
        adapter: Which door the call came through (``cli``, ``mcp``), for the log.
        delegator: For a delegated call, the human the agent acts for (OAuth phase).
        client: For a delegated call, the OAuth client (OAuth phase).

    Every call — allowed or refused — writes exactly one log record (req-tap-ai-audit-1).
    """
    started = time.monotonic()
    user = caller.user
    record = audit.CallRecord(
        correlation_id=uuid.uuid4().hex,
        adapter=adapter,
        tool=logged_name(name),
        app=logged_app(name),
        actor=getattr(user, "username", None),
        actor_id=getattr(user, "pk", None),
        delegator=delegator,
        client=client,
        input_bytes=_input_size(inputs),
        rows=None,
        output_bytes=None,
        duration_ms=0,
        outcome="error",
        error_code=None,
    )
    try:
        if user is None:
            raise ToolError(ErrorCode.MISSING_ACTOR, "no named actor is bound; every tool call runs as a named user")
        with database_reachable("authorizing the call"):
            tool = get_tool(name, caller)
            _authorize(caller, tool)
        try:
            encode(inputs)
        except ValueError:
            raise ToolError(
                ErrorCode.INVALID_INPUT,
                "the input holds a non-finite number (NaN or Infinity), which JSON cannot carry",
            ) from None
        try:
            jsonschema.Draft202012Validator(tool.input_schema).validate(inputs)
        except jsonschema.ValidationError as exc:
            raise ToolError(
                ErrorCode.INVALID_INPUT,
                f"input fails {name}'s input schema: {exc.message}",
                path=list(exc.absolute_path),
            ) from exc

        previous = get_caller_context()
        set_caller_context(caller)
        try:
            result = tool.fn(inputs)
        except ToolError:
            raise
        except AuthzError as exc:
            # A service function's own gate refused (a capability beyond the tool's own).
            raise ToolError(ErrorCode.CAPABILITY_DENIED, str(exc), capability=getattr(exc, "capability", None)) from exc
        finally:
            set_caller_context(previous)

        try:
            output_bytes = encoded_size(result.output)
        except ValueError:
            # A non-finite float: strict JSON cannot carry it, so it is a server bug, never an output.
            raise ToolError(
                ErrorCode.OUTPUT_SCHEMA_VIOLATION,
                f"{tool.name} produced a non-finite number (NaN or Infinity), which JSON cannot carry; this "
                "is a server bug, and no result is returned",
            ) from None
        record.rows = result.rows
        record.output_bytes = output_bytes
        _check_bounds(tool, result, output_bytes)
        try:
            jsonschema.Draft202012Validator(tool.output_schema).validate(result.output)
        except jsonschema.ValidationError as exc:
            # jsonschema's message quotes the rejected value, and the instance path can hold keys taken
            # from the output, so neither is returned; the schema path is the declaration's own text.
            # ``from None`` keeps the value out of any traceback an adapter renders.
            schema_path = [str(part) for part in exc.absolute_schema_path]
            raise ToolError(
                ErrorCode.OUTPUT_SCHEMA_VIOLATION,
                f"{tool.name} produced output its own schema rejects at {'/'.join(schema_path)}; this is a "
                "server bug, and no result is returned",
                schema_path=schema_path,
            ) from None
        record.outcome = "ok"
        return result.output
    except ToolError as exc:
        record.error_code = exc.code.value
        raise
    except Exception:
        record.error_code = "internal_error"
        raise
    finally:
        record.duration_ms = round((time.monotonic() - started) * 1000)
        audit.log_call(record)


def _reset_for_tests() -> dict[str, Tool]:
    """Detach the registry so a test can register throwaway tools; returns the saved state.

    Readiness is left as it is; a test of the queue sets ``_ready`` and ``_PENDING`` itself.
    """
    saved = dict(_REGISTRY)
    _REGISTRY.clear()
    return saved


def _restore_for_tests(saved: dict[str, Tool]) -> None:
    """Put back the registry state :func:`_reset_for_tests` returned."""
    _REGISTRY.clear()
    _REGISTRY.update(saved)
