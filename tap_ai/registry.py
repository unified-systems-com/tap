"""The one transport-neutral agent tool registry (req-tap-ai-registry).

A tool is declared once here — name, description, described input and output schemas, the whole set of
capabilities its service calls require (req-tap-ai-tool-capabilities), class, and the function it calls — and
every adapter (the CLI now; later the planned MCP plugin, which is not core code) carries the same declarations
through :func:`call` and :func:`list_tools`. Adapters resolve the caller and format the answer; they hold no query, Search, schema, run or plugin logic
(req-tap-ai-registry-4).

The call path, in order:

1. a named actor is required (``missing_actor`` otherwise, before anything runs);
2. a bearer caller (one whose context carries a ``scope_ceiling``) must hold ``ai.delegate``, checked before
   the name is looked up, so the refusal names no tool (``capability_denied`` naming ``ai.delegate``);
3. the name is resolved within the caller's disclosure set: the adapter's ``listed`` tools (when it passes
   a list) whose every required capability the caller may use (the admitting capability and
   ``also_requires``; a capability only some inputs need, ``may_require``, hides nothing). For a bounded or bearer caller anything outside the set
   is ``unknown_tool``, except a listed tool the human holds but the token's scopes do not cover, which is
   ``insufficient_scope`` naming the missing scopes (req-tap-ai-mcp-7, -9; tap#1766 SC4). An unbounded
   session or CLI caller keeps ``capability_denied`` naming the capability (req-tap-ai-registry-3);
4. every capability in the tool's required set is authorized through ``tap_auth.policy``, once, before it runs
   (``capability_denied``; req-tap-ai-tool-capabilities). A tool that declares ``may_require`` checks what
   its input needs itself, before its first write (req-tap-ai-tool-may-require);
5. the input is validated against the tool's input schema (``invalid_input``);
6. the tool runs in-process with the caller bound as the active ``CallerContext``;
7. the result is checked against the fixed byte backstop (``result_too_large``, never cut; no row bound, Q21);
8. the result is validated against the tool's output schema (a violation is a server error);
9. one log record is written, whatever happened (req-tap-ai-audit-1).

Any app, core or plugin, registers its own tools from its own ``AppConfig.ready()`` with
:func:`register`, passing itself as ``app``; the registry records that app's label on the tool
(req-tap-ai-plugin-tools; owner ruling 2026-12-04, Q44). A registration made before ``tap_ai``'s
own ``ready()`` marks the registry ready is queued and applied then, through the same checks, so
the order of apps in ``INSTALLED_APPS`` does not matter.

TAP-IMPLEMENTS: req-tap-ai-registry@f48035272be6/9b47e1fce796 (derivation) —
    the one registry: declaration checks, capability-filtered listing, typed errors, schemas enforced both ways.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import jsonschema
from django.core.exceptions import ImproperlyConfigured
from django.db import InterfaceError, OperationalError

from tap_ai import audit, bounds
from tap_ai.errors import ErrorCode, ToolDeclarationError, ToolError
from tap_auth import capabilities as caps
from tap_auth import policy
from tap_auth.errors import AuthzError, CapabilityDenied, InactiveActor, MissingActor, ScopeDenied
from tap_auth.policy import DELEGATE_CAPABILITY
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

if TYPE_CHECKING:
    from django.apps import AppConfig

logger = logging.getLogger(__name__)


class ToolClass(StrEnum):
    """What a tool does to the grid. Both classes register (req-tap-ai-write-tools); ``list`` and ``describe``
    carry the class, so a caller can tell a write before making it."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True)
class ToolResult:
    """What a tool function returns: its output, and how many rows it carries (``None``: not a row result).

    ``rows`` is recorded in the call log; it is not checked against any bound (owner ruling 2026-12-07, Q21b).

    ``batches`` is the ids of the batches a write tool landed, in the order they landed; empty for a read. The
    registry puts them on the call's record and on any refusal it raises after the tool ran, and never reads
    them out of ``output`` (req-tap-ai-write-tools rules 6 and 8).
    """

    output: dict[str, Any]
    rows: int | None = None
    batches: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tool:
    """One agent tool declaration.

    Attributes:
        name: Dotted name, e.g. ``grid.query``; the name every adapter shows.
        description: Written for a model to read: what the tool answers and when to use it.
        input_schema: JSON Schema for the input object; every property described.
        output_schema: JSON Schema for the output object; every property described.
        capability: The capability that admits the tool: the one its own service entry checks first.
        tool_class: ``read`` or ``write``.
        fn: The tool body. Takes the validated input, returns a :class:`ToolResult`. It calls the
            owning app's service functions and holds no data logic of its own.
        over_bound_remedy: What to do when a result is over the byte backstop, for a tool whose
            input is not a query (``None``: the query remedy, narrow it or add a LIMIT).
        app: The label of the app that registered the tool. A declaration leaves it ``None``;
            :func:`register` sets it from the registering app, so every registered tool has one.
        also_requires: Every other capability every call of the tool requires. With the admitting
            capability it is the *required set* (:attr:`required`): what listing, disclosure, the
            once-per-call check and the step-up run over. Empty when the admitting capability is the only one.
        may_require: Capabilities some inputs of the tool need and others do not (a GRIFT document needs
            ``grid.delete`` only if it removes something). They are in the *declared set*
            (:attr:`capabilities`), so they are in the scope vocabulary and ``describe`` shows them, and they
            are not demanded of every caller: the tool asks its service what this input needs and authorizes
            each before its first write (req-tap-ai-tool-may-require).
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
    # Last, so a declaration that passes the earlier optional fields by position keeps working (#1847 review).
    also_requires: tuple[str, ...] = ()
    may_require: tuple[str, ...] = ()

    @property
    def required(self) -> tuple[str, ...]:
        """The required set: the admitting capability, then ``also_requires`` in declaration order."""
        return (self.capability, *self.also_requires)

    @property
    def capabilities(self) -> tuple[str, ...]:
        """The whole declared set: the required set, then ``may_require``, in declaration order."""
        return (*self.required, *self.may_require)

    def describe(self) -> dict[str, Any]:
        """The tool as an adapter presents it: everything but the function, with the app that registered it."""
        return {
            "name": self.name,
            "app": self.app,
            "description": self.description,
            "capability": self.capability,
            "capabilities": list(self.capabilities),
            "also_requires": list(self.also_requires),
            "may_require": list(self.may_require),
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

    TAP-IMPLEMENTS: req-tap-ai-plugin-tools@c250be59f57d/5a1be3788cd8 (enforcement) —
        every app's registration enters here: the registering app is required and recorded; early ones queue.

    Returns:
        The registered tool, carrying ``app``; or, while queued, the declaration as given.

    Raises:
        ToolDeclarationError: As :func:`_apply`, once the registry is ready.
    """
    if not _ready:
        _PENDING.append((tool, app.label))
        return tool
    return _apply(tool, app.label)


def mark_ready() -> None:
    """Mark the registry ready and apply every queued registration, in arrival order.

    Called once from ``TapAiConfig.ready()``. Idempotent: a second call finds nothing queued.

    Raises:
        ToolDeclarationError: A queued declaration is refused; start-up fails.
    """
    global _ready
    _ready = True
    while _PENDING:
        tool, label = _PENDING.pop(0)
        _apply(tool, label)


def _apply(tool: Tool, app_label: str) -> Tool:
    """Add a tool to the registry, refusing a malformed declaration.

    A ``write``-class tool is admitted through the same checks as a ``read`` one. That its function is
    specified (its function claims, by an implements tag, the requirement that names the tool) is checked by a
    test over the registry, not here: a requirement id typed into a declaration could not be checked at start-up.

    TAP-IMPLEMENTS: req-tap-ai-write-tools@8886e6ccee72/54a82e28ed6c (enforcement) —
        every tool enters through here: both classes admitted, each declaration field checked.
    TAP-IMPLEMENTS: req-tap-ai-tool-may-require@2786afbc7b98/54a82e28ed6c (enforcement) —
        may_require is checked as the other fields are, and a capability sits in at most one of the three.

    Raises:
        ToolDeclarationError: Duplicate name, a class that is not ``read`` or ``write``, an unknown
            capability, a capability declared in two fields, an input or output schema that is not a valid
            object schema, or a property without a description (req-ai-machine-legible).
    """
    if not isinstance(tool.tool_class, ToolClass):
        raise ToolDeclarationError(f"tool {tool.name!r}: tool_class must be ToolClass.READ or ToolClass.WRITE")
    if tool.name in _REGISTRY:
        raise ToolDeclarationError(
            f"tool {tool.name!r} is already registered (by app {_REGISTRY[tool.name].app!r}); "
            f"app {app_label!r} cannot register it again"
        )
    for field_name in ("also_requires", "may_require"):
        members = getattr(tool, field_name)
        if isinstance(members, str) or not isinstance(members, tuple):
            raise ToolDeclarationError(f"tool {tool.name!r}: {field_name} must be a tuple of capability names")
        if not all(isinstance(member, str) for member in members):
            raise ToolDeclarationError(
                f"tool {tool.name!r}: every {field_name} member must be a capability name (a string)"
            )
    # One place per capability: the admitting capability, also_requires or may_require, never two of them.
    if len(set(tool.capabilities)) != len(tool.capabilities):
        raise ToolDeclarationError(f"tool {tool.name!r}: a capability is declared more than once")
    for capability in tool.capabilities:
        if not isinstance(capability, str) or caps.get_capability(capability) is None:
            raise ToolDeclarationError(f"tool {tool.name!r} requires unknown capability {capability!r}")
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


def _required(tool: Tool) -> tuple[str, ...]:
    """The capabilities every call of ``tool`` requires: its required set (req-tap-ai-tool-capabilities).

    Listing (:func:`_admits`), the step-up's missing scopes (:func:`_missing_scopes`) and the once-per-call
    authorization in :func:`call` all run over this tuple. For a tool with no ``may_require`` it is the whole
    declared set, so a nested service call never needs a capability the top check did not cover. For a tool
    that declares ``may_require`` the tool's own check of what its input needs covers the rest before any write
    (req-tap-ai-tool-may-require rule 5). ``tap_auth.idp_adapter.tool_scopes()`` offers the union of every tool's
    declared set as the scope vocabulary, so a secondary or input-dependent capability can be granted as a
    token scope (tap-auth, #1796 review).

    TAP-IMPLEMENTS: req-tap-ai-tool-capabilities@5d3564afd731/c025c2e76824 (enforcement) —
        the whole declared set gates listing, the step-up and the top-of-call check.
    """
    return tool.required


def _bound(listed: Collection[str] | None, caller: CallerContext) -> frozenset[str] | None:
    """The adapter's tool list as a set, or ``None`` when the adapter is not bounded by an install list.

    A bearer caller (one with a ``scope_ceiling``) always comes through an install-bounded adapter, so for it
    ``None`` is a wiring fault, never "every tool": the operator's list is not dropped by omission.

    Raises:
        TypeError: ``listed`` is a single string, which would otherwise be read as a set of characters.
        RuntimeError: a bearer caller with no list; recorded as ``internal_error`` on the call path.
    """
    if listed is None:
        if caller.scope_ceiling is not None:
            raise RuntimeError(
                "a bearer caller reached tap_ai.registry without the install's tool list; "
                "pass listed= (tap#1766 SC4, req-tap-ai-mcp-5)"
            )
        return None
    if isinstance(listed, str):
        raise TypeError("listed must be a collection of tool names, not a string")
    return frozenset(listed)


def _admits(caller: CallerContext, tool: Tool, bound: frozenset[str] | None) -> bool:
    """Whether ``tool`` is in ``caller``'s disclosure set (req-tap-ai-mcp-7).

    It is on the adapter's list (when there is one), and policy allows every capability it requires. For a
    bearer caller policy also applies the token's ceiling and the ``ai.delegate`` gate (tap#1766 SC3, SC5).
    """
    if bound is not None and tool.name not in bound:
        return False
    return all(policy.can(caller, capability) for capability in _required(tool))


def _missing_scopes(caller: CallerContext, tool: Tool, bound: frozenset[str] | None) -> list[str]:
    """The scopes a step-up must add for ``caller`` to call ``tool``, or ``[]`` when this is no step-up.

    A step-up is a listed tool whose every required capability the human holds, while the token's ceiling
    leaves some out. Holding is judged without the ceiling (``dataclasses.replace``, so nothing else on the
    context is dropped); the missing scopes are computed here, never read back from a policy error (SC4).
    The ceiling is compared by identity with ``None``, never by truthiness: an empty ceiling grants nothing
    (SC2).
    """
    ceiling = caller.scope_ceiling
    if ceiling is None or (bound is not None and tool.name not in bound):
        return []
    holder = replace(caller, scope_ceiling=None)
    if not all(policy.can(holder, capability) for capability in _required(tool)):
        return []
    return sorted(capability for capability in _required(tool) if capability not in ceiling)


def list_tools(caller: CallerContext, *, listed: Collection[str] | None) -> list[Tool]:
    """The tools ``caller`` may call: a tool whose capability it lacks is absent (req-tap-ai-registry-3).

    ``listed`` is the adapter's outer bound, the install's tool list for ``/api/mcp/`` (req-tap-ai-mcp-5). It is
    required so no adapter is unbounded by omission; an adapter with no such list (the CLI) passes ``None``.
    For a bearer caller the set is also narrowed by the token's ceiling, and is empty without ``ai.delegate``
    (req-tap-ai-mcp-7, -9).
    """
    _check_ambient_ceiling(caller)
    bound = _bound(listed, caller)
    return [tool for tool in all_tools() if _admits(caller, tool, bound)]


def get_tool(name: str, caller: CallerContext | None = None) -> Tool:
    """The tool named ``name``.

    The ``unknown_tool`` error lists, as ``known``, the tools ``caller`` may list, so a guessed bad
    name reveals nothing the capability-filtered listing hides (req-tap-ai-registry-3). With no
    caller there is no listing to give, so ``known`` is omitted. It is the in-container (CLI) lookup: it applies
    no install list, so a bearer caller is refused here and resolves tools only through :func:`call` and
    :func:`list_tools`.

    Raises:
        ToolError: ``unknown_tool``.
        RuntimeError: ``caller``, or the context bound for the request, is a bearer caller (it carries a
            ``scope_ceiling``).
    """
    ambient = get_caller_context()
    if (caller is not None and caller.scope_ceiling is not None) or (
        ambient is not None and ambient.scope_ceiling is not None
    ):
        raise RuntimeError(
            "get_tool is the in-container lookup; a bearer caller resolves tools through call() and "
            "list_tools() with the install's list (req-tap-ai-mcp-7)"
        )
    tool = _REGISTRY.get(name) if isinstance(name, str) else None
    if tool is not None:
        return tool
    details: dict[str, Any] = {}
    if caller is not None:
        details["known"] = [t.name for t in list_tools(caller, listed=None)]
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


def _authorize(caller: CallerContext, capability: str, *, operation: str, needed_by: str) -> None:
    """Authorize one capability, turning a policy denial into the typed tool error."""
    try:
        policy.authorize(caller, capability, operation=operation)
    except MissingActor as exc:
        raise ToolError(ErrorCode.MISSING_ACTOR, str(exc)) from exc
    except InactiveActor as exc:
        raise ToolError(ErrorCode.INACTIVE_ACTOR, str(exc)) from exc
    except ScopeDenied as exc:
        raise ToolError(
            ErrorCode.INSUFFICIENT_SCOPE,
            f"the token's scopes do not cover {capability!r}, which {needed_by} requires",
            scopes=[capability],
        ) from exc
    except CapabilityDenied as exc:
        raise ToolError(
            ErrorCode.CAPABILITY_DENIED,
            f"the caller lacks capability {capability!r}, which {needed_by} requires",
            capability=capability,
        ) from exc


def _resolve(name: Any, caller: CallerContext, bound: frozenset[str] | None) -> Tool:
    """The tool ``name`` names, within ``caller``'s disclosure set; raises the refusal otherwise.

    An unbounded caller with no ceiling (the CLI) keeps req-tap-ai-registry-3: a registered tool it lacks the
    capability for is found here and refused ``capability_denied`` by the authorize step. A bounded or bearer
    caller gets one disclosure set (req-tap-ai-mcp-7): everything outside it is ``unknown_tool`` with the same
    ``known`` list, except the step-up (req-tap-ai-mcp-9).

    Raises:
        ToolError: ``unknown_tool`` or ``insufficient_scope``.
    """
    tool = _REGISTRY.get(name) if isinstance(name, str) else None
    one_set = bound is not None or caller.scope_ceiling is not None
    if tool is not None and (not one_set or _admits(caller, tool, bound)):
        return tool
    if tool is not None:
        missing = _missing_scopes(caller, tool, bound)
        if missing:
            raise ToolError(
                ErrorCode.INSUFFICIENT_SCOPE,
                # Names what is missing and nothing about how to get it: an OAuth client can re-authorize, an
                # idp_jwt caller cannot, and the registry does not know which it is. `scopes` is the offer.
                f"the token's scopes do not cover {', '.join(missing)}, which {tool.name!r} requires; "
                "the person holds them and the token's scopes omit them",
                scopes=missing,
            )
    known = [t.name for t in list_tools(caller, listed=bound)]
    raise ToolError(ErrorCode.UNKNOWN_TOOL, f"no tool named {name!r}", known=known)


def _check_ambient_ceiling(caller: CallerContext) -> None:
    """Refuse a caller that dropped the request's scope ceiling.

    A request's ceiling reaches the registry through the context ``CallerContextMiddleware`` bound. A context
    built for the same user inherits it (``tap_grid.caller_context``), so only one built with an explicit
    ``scope_ceiling`` (``None`` or another set) can differ; that would change what the token reaches, so a call
    whose bound context carries a ceiling must carry the same one (tap#1766 SC1).

    The caller must also be the request's own human: a ceiling is the token's grant to that human, so the same
    scopes evaluated against another user's grants would be a different authorization.

    Raises:
        RuntimeError: The ambient ceiling and the caller's differ, or the caller is not the bound request's
            user; recorded as ``internal_error``.
    """
    ambient = get_caller_context()
    if ambient is None or ambient.scope_ceiling is None:
        return
    if caller.scope_ceiling != ambient.scope_ceiling:
        raise RuntimeError(
            "the caller passed to tap_ai.registry.call does not carry the request's scope ceiling; "
            "derive it with dataclasses.replace instead of rebuilding it (tap#1766 SC1)"
        )
    if getattr(caller.user, "pk", None) != getattr(ambient.user, "pk", None):
        raise RuntimeError(
            "the caller passed to tap_ai.registry.call is not the bound request's user; a token's ceiling "
            "applies only to the human it was granted for (tap#1766 SC1)"
        )


def _check_bounds(tool: Tool, output_bytes: int) -> None:
    """Refuse a result over the fixed byte backstop; never return part of it (req-tap-ai-bounds-3).

    There is no row bound (owner ruling 2026-12-07, Q21b): ``ToolResult.rows`` is recorded, not
    checked. The byte backstop is a constant, not a setting, and applies to every adapter (Q21c).
    """
    limit = bounds.BYTES_PER_RESPONSE_BACKSTOP
    if output_bytes > limit:
        raise ToolError(
            ErrorCode.RESULT_TOO_LARGE,
            f"{tool.name} produced {output_bytes} bytes, over the backstop of {limit}; nothing is returned. "
            + (tool.over_bound_remedy or "Narrow the query (fewer RETURN columns, a tighter WHERE) or add a LIMIT."),
            bound=bounds.BYTES_PER_RESPONSE,
            limit=limit,
            produced=output_bytes,
        )


def encode(payload: Any) -> str:
    """The one canonical JSON encoding: what the byte backstop and the log measure, and what adapters emit.

    Compact, keys sorted, ASCII-only (``ensure_ascii``), so its length in characters is its length in
    UTF-8 bytes. An adapter writes this string as the whole response, so the size the backstop admitted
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
    listed: Collection[str] | None,
    delegator: str | None = None,
    client: str | None = None,
) -> dict[str, Any]:
    """Run one tool for ``caller`` and return its output, or raise :class:`ToolError`.

    TAP-IMPLEMENTS: req-tap-ai-caller@8eb4ec03530e/bc0abaa6f770 (enforcement) —
        every adapter's call path: no named actor is missing_actor before anything runs, and the caller
        is bound as the CallerContext the service layer authorizes against.

    Args:
        name: The tool's dotted name.
        inputs: The input object, validated against the tool's input schema here.
        caller: The bound caller. The adapter resolves it; the registry never invents one.
        adapter: Which door the call came through (``cli``, ``mcp``), for the log.
        listed: The adapter's outer bound: the install's tool list for ``/api/mcp/`` (req-tap-ai-mcp-5).
            Required, so no adapter is unbounded by omission; the CLI, which has no such list, passes ``None``.
            The token's scopes are not a parameter: they are read from ``caller.scope_ceiling`` (tap#1766 SC1).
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
        batches=[],
    )
    try:
        if user is None:
            raise ToolError(ErrorCode.MISSING_ACTOR, "no named actor is bound; every tool call runs as a named user")
        # A stale or invalid TAP_AI_BOUNDS (a retired name, a non-positive value) fails every call loudly,
        # CLI included, even though only the route enforces the four remaining bounds (req-tap-ai-bounds). It is
        # a typed refusal, so the CLI's one-JSON-document contract holds (req-tap-ai-cli-3).
        try:
            bounds.configured()
        except ImproperlyConfigured as exc:
            # The reason quotes the rejected value, which could be anything an operator pasted, so it goes to the
            # server log only; the caller, who may not yet be authorized, learns only that nothing ran.
            logger.error("[b7c1] TAP_AI_BOUNDS is invalid; tool calls are refused: %s", exc)
            raise ToolError(
                ErrorCode.BOUNDS_MISCONFIGURED,
                "the instance's agent tool bounds (TAP_AI_BOUNDS) are invalid, so nothing ran; an operator can "
                "read the reason in the server log",
            ) from None
        _check_ambient_ceiling(caller)
        bound = _bound(listed, caller)
        with database_reachable("authorizing the call"):
            if caller.scope_ceiling is not None:
                _authorize(
                    caller,
                    DELEGATE_CAPABILITY,
                    operation="agent_tool:delegate",
                    needed_by="every call through a delegated token",
                )
            tool = _resolve(name, caller, bound)
            for capability in _required(tool):
                _authorize(caller, capability, operation=f"agent_tool:{tool.name}", needed_by=repr(tool.name))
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
        except ScopeDenied as exc:
            if exc.capability in tool.may_require:
                # The input needs a capability the tool declares as input-dependent, the human holds it and
                # the token's scopes omit it: the same answer as a missing required scope, naming it, so an
                # OAuth client registered for it can step up (req-tap-ai-tool-may-require rules 4 and 6).
                raise ToolError(
                    ErrorCode.INSUFFICIENT_SCOPE,
                    # No re-authorization is named (rule 4): only an OAuth client can do that, and the
                    # registry does not know the credential kind. `scopes` carries the offer for an adapter.
                    f"the token's scopes do not cover {exc.capability!r}, which this input to {tool.name!r} "
                    "requires; the person holds it and the token's scopes omit it",
                    scopes=[exc.capability],
                ) from exc
            # A nested service call needed a capability the tool does not declare, and the token does not
            # grant it. That is a declaration defect (req-tap-ai-tool-capabilities), not something the client
            # should fix by asking for more access, so it is a server error and never a step-up: step-up is
            # computed only from the declared set (req-tap-ai-mcp-9).
            raise ToolError(
                ErrorCode.EXECUTION_FAILED,
                f"{tool.name} needed a capability it does not declare ({exc.capability!r}); this is a server "
                "bug in the tool's declaration, and nothing is returned",
                undeclared_capability=exc.capability,
            ) from exc
        except AuthzError as exc:
            # A service function's own gate refused (a capability beyond the tool's own).
            raise ToolError(ErrorCode.CAPABILITY_DENIED, str(exc), capability=getattr(exc, "capability", None)) from exc
        finally:
            set_caller_context(previous)

        # What a write landed goes on the record before anything below can refuse the call, the encoding
        # of its output included, and every refusal raised from here on carries it: the grid changed, and
        # the caller is told which batches (req-tap-ai-write-tools rule 8).
        landed = list(result.batches)
        record.batches = landed
        try:
            output_bytes = encoded_size(result.output)
        except (ValueError, TypeError) as exc:
            # A non-finite float (ValueError), or an object whose keys cannot be ordered (TypeError):
            # strict JSON cannot carry it, so it is a server bug, never an output. Both are typed, so a
            # write's refusal names what landed whichever the encoder raised.
            what = (
                "a non-finite number (NaN or Infinity)"
                if isinstance(exc, ValueError)
                else "an object whose keys cannot be ordered"
            )
            raise ToolError(
                ErrorCode.OUTPUT_SCHEMA_VIOLATION,
                f"{tool.name} produced {what}, which JSON cannot carry; this is a server bug, and no result "
                "is returned",
                **({"landed_batches": landed} if landed else {}),
            ) from None
        except Exception:
            # Anything else the encoder raises (a structure too deep to walk, say). After a write that is
            # still a typed refusal naming what landed, never a bare server error (rule 8).
            if not landed:
                raise
            raise ToolError(
                ErrorCode.OUTPUT_SCHEMA_VIOLATION,
                f"{tool.name}'s output could not be encoded; this is a server bug, and no result is returned",
                landed_batches=landed,
            ) from None
        record.rows = result.rows
        record.output_bytes = output_bytes
        try:
            _check_bounds(tool, output_bytes)
        except ToolError as exc:
            if landed:
                exc.details["landed_batches"] = landed
            raise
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
                **({"landed_batches": landed} if landed else {}),
            ) from None
        except Exception:
            # The validator itself failed (a schema reference that does not resolve, say). After a write
            # that is still a typed refusal naming what landed, never a bare server error (rule 8).
            if not landed:
                raise
            raise ToolError(
                ErrorCode.OUTPUT_SCHEMA_VIOLATION,
                f"{tool.name}'s output could not be checked against its schema; this is a server bug, and no "
                "result is returned",
                landed_batches=landed,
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
