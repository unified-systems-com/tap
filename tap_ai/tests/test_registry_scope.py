"""The registry's install bound and token ceiling: ``listed=`` and ``CallerContext.scope_ceiling``.

Covers req-tap-ai-mcp-5, -7 and -9 at the registry, the layer the MCP plugin calls (tap#1766 SC1-SC5). The
bearer caller is a stub: a ``CallerContext`` built with ``scope_ceiling`` set, as ``CallerContextMiddleware``
binds one for an ``oauth_bearer`` request. No token, route or plugin is involved.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap_ai import audit, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

pytestmark = pytest.mark.django_db

_OUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean", "description": "Always true."}},
}
_IN = {"type": "object", "additionalProperties": False, "properties": {}}

READ = "test.read"  # grid.read: held by the agent reader
DISCOVER = "test.discover"  # grid.discover: held by the agent reader
WRITE_CAP = "test.needs_write"  # grid.write: not held by the agent reader
OTHER = "test.unlisted"  # grid.read, but never on the install's list
LISTED = (READ, DISCOVER, WRITE_CAP)


class _Ran:
    def __init__(self) -> None:
        self.names: list[str] = []


@pytest.fixture
def ran() -> _Ran:
    return _Ran()


@pytest.fixture
def tools(ran: _Ran) -> Iterator[None]:
    saved = registry._reset_for_tests()
    try:
        for name, capability in (
            (READ, "grid.read"),
            (DISCOVER, "grid.discover"),
            (WRITE_CAP, "grid.write"),
            (OTHER, "grid.read"),
        ):

            def fn(inputs: dict[str, Any], _name: str = name) -> ToolResult:
                ran.names.append(_name)
                return ToolResult(output={"ok": True})

            registry.register(
                Tool(
                    name=name,
                    description=f"A throwaway tool requiring {capability}.",
                    input_schema=_IN,
                    output_schema=_OUT,
                    capability=capability,
                    tool_class=ToolClass.READ,
                    fn=fn,
                ),
                app=apps.get_app_config("tap_ai"),
            )
        yield
    finally:
        registry._restore_for_tests(saved)


def _human(username: str, role: str | None) -> CallerContext:
    user = get_user_model().objects.create_user(username=username, password="x")
    if role is not None:
        user.groups.add(Group.objects.get(name=role))
    return CallerContext(user=user)


@pytest.fixture
def reader() -> CallerContext:
    """A human in tap_agent_reader: grid.read, grid.discover, plugins.read, ai.delegate. No ceiling yet."""
    return _human("ai-agent-reader", "tap_agent_reader")


@pytest.fixture
def viewer() -> CallerContext:
    """A human in tap_viewer: grid.read, and no ai.delegate."""
    return _human("ai-scope-viewer", "tap_viewer")


def _bearer(caller: CallerContext, *scopes: str) -> CallerContext:
    """The stub bearer caller: the human's context with the token's ceiling, derived, never rebuilt."""
    return replace(caller, scope_ceiling=frozenset(scopes))


def _call(name: str, caller: CallerContext, listed: Any = LISTED) -> dict[str, Any]:
    return registry.call(name, {}, caller=caller, adapter="mcp", listed=listed, client="claude-code")


def _refusal(name: str, caller: CallerContext, listed: Any = LISTED) -> ToolError:
    with pytest.raises(ToolError) as info:
        _call(name, caller, listed)
    return info.value


def _names(caller: CallerContext, listed: Any = LISTED) -> list[str]:
    return [t.name for t in registry.list_tools(caller, listed=listed)]


class TestInstallBound:
    """req-tap-ai-mcp-5: only the install's listed tools are listed or called."""

    @pytest.mark.spec("req-tap-ai-mcp-5")
    def test_listing_and_calls_are_bounded_by_listed(self, tools: None, reader: CallerContext, ran: _Ran) -> None:
        caller = _bearer(reader, "grid.read", "grid.discover", "grid.write")
        assert _names(caller) == [DISCOVER, READ]
        assert _call(READ, caller) == {"ok": True}
        refused = _refusal(OTHER, caller)
        assert refused.code is ErrorCode.UNKNOWN_TOOL
        assert refused.details["known"] == [DISCOVER, READ]
        assert ran.names == [READ]

    def test_an_empty_list_admits_nothing(self, tools: None, reader: CallerContext) -> None:
        caller = _bearer(reader, "grid.read")
        assert _names(caller, listed=()) == []
        assert _refusal(READ, caller, listed=()).code is ErrorCode.UNKNOWN_TOOL

    def test_a_bare_string_is_refused(self, tools: None, reader: CallerContext) -> None:
        """A string is a collection of characters; reading one as a tool list would be a silent mistake."""
        with pytest.raises(TypeError):
            registry.list_tools(reader, listed=READ)

    def test_listed_bounds_a_caller_with_no_ceiling(self, tools: None, reader: CallerContext) -> None:
        """A bounded adapter gets one disclosure set even for a session caller: a held unlisted tool is unknown."""
        assert _names(reader) == [DISCOVER, READ]
        assert _refusal(OTHER, reader).code is ErrorCode.UNKNOWN_TOOL


class TestCeiling:
    """req-tap-ai-mcp-7 and -9: one disclosure set, with step-up the one named exception (tap#1766 SC2, SC4)."""

    @pytest.mark.spec("req-tap-ai-mcp-9")
    @pytest.mark.spec("req-tap-auth-oauth-scopes-2")
    def test_step_up_names_the_missing_scope_and_does_not_run(
        self, tools: None, reader: CallerContext, ran: _Ran
    ) -> None:
        caller = _bearer(reader, "grid.read")
        assert DISCOVER not in _names(caller)
        refused = _refusal(DISCOVER, caller)
        assert refused.code is ErrorCode.INSUFFICIENT_SCOPE
        assert refused.details == {"scopes": ["grid.discover"]}
        assert ran.names == []

    @pytest.mark.spec("req-tap-ai-mcp-7")
    @pytest.mark.spec("req-tap-ai-mcp-9")
    @pytest.mark.spec("req-tap-auth-oauth-scopes-2")
    def test_everything_outside_the_set_is_the_same_unknown(self, tools: None, reader: CallerContext) -> None:
        """A tool the human lacks, an unlisted tool and an unregistered name: same code, same known list."""
        caller = _bearer(reader, "grid.read", "grid.discover", "grid.write")
        listing = _names(caller)
        for name in (WRITE_CAP, OTHER, "no.such.tool"):
            refused = _refusal(name, caller)
            assert refused.code is ErrorCode.UNKNOWN_TOOL, name
            assert refused.details["known"] == listing, name

    def test_a_scope_for_a_capability_the_human_lacks_grants_nothing(self, tools: None, reader: CallerContext) -> None:
        """The ceiling caps the human's rights; it never adds one (grid.write is in scope, not held)."""
        caller = _bearer(reader, "grid.write")
        assert WRITE_CAP not in _names(caller)
        assert _refusal(WRITE_CAP, caller).code is ErrorCode.UNKNOWN_TOOL

    def test_an_empty_ceiling_grants_nothing(self, tools: None, reader: CallerContext) -> None:
        """SC2: frozenset() is not "no ceiling". Every held listed tool is a step-up; nothing is listed."""
        caller = _bearer(reader)
        assert _names(caller) == []
        refused = _refusal(READ, caller)
        assert refused.code is ErrorCode.INSUFFICIENT_SCOPE
        assert refused.details == {"scopes": ["grid.read"]}

    def test_no_ceiling_is_not_an_empty_ceiling(self, tools: None, reader: CallerContext) -> None:
        assert reader.scope_ceiling is None
        assert _call(READ, reader) == {"ok": True}


class TestDelegateGate:
    """req-tap-ai-mcp-9: a bearer caller without ai.delegate is refused before any name is looked up."""

    @pytest.mark.spec("req-tap-ai-mcp-9")
    def test_the_same_refusal_whatever_the_name(self, tools: None, viewer: CallerContext, ran: _Ran) -> None:
        caller = _bearer(viewer, "grid.read")
        assert _names(caller) == []
        answers = []
        for name in (READ, OTHER, "no.such.tool"):
            refused = _refusal(name, caller)
            answers.append((refused.code, refused.message, refused.details))
        assert answers[0] == answers[1] == answers[2]
        code, _, details = answers[0]
        assert code is ErrorCode.CAPABILITY_DENIED
        assert details == {"capability": "ai.delegate"}
        assert ran.names == []


class TestCeilingIsNotDropped:
    """tap#1766 SC1: a caller rebuilt without the request's ceiling is refused, never widened."""

    def test_a_caller_that_drops_the_bound_ceiling_is_refused(
        self, tools: None, reader: CallerContext, ran: _Ran
    ) -> None:
        bound = _bearer(reader, "grid.read")
        previous = get_caller_context()
        set_caller_context(bound)  # as CallerContextMiddleware binds a bearer request
        try:
            # A context built for the same user inherits the bound ceiling (tap_grid.caller_context), so it runs.
            assert CallerContext(user=reader.user).scope_ceiling == bound.scope_ceiling
            # One that explicitly drops it is refused, never widened.
            with pytest.raises(RuntimeError, match="scope ceiling"):
                _call(READ, CallerContext(user=reader.user, scope_ceiling=None))
            with pytest.raises(RuntimeError, match="scope ceiling"):
                registry.list_tools(CallerContext(user=reader.user, scope_ceiling=None), listed=LISTED)
            assert _call(READ, bound) == {"ok": True}
        finally:
            set_caller_context(previous)
        assert ran.names == [READ]


class TestCallerIsTheRequestsHuman:
    """tap#1766 SC1: the ceiling binds to the token's human; another user with the same scopes is refused."""

    def test_a_different_user_with_the_same_ceiling_is_refused(
        self, tools: None, reader: CallerContext, viewer: CallerContext, ran: _Ran
    ) -> None:
        bound = _bearer(reader, "grid.read")
        previous = get_caller_context()
        set_caller_context(bound)
        try:
            other = CallerContext(user=viewer.user, scope_ceiling=bound.scope_ceiling)
            with pytest.raises(RuntimeError, match="not the bound request's user"):
                _call(READ, other)
            with pytest.raises(RuntimeError, match="not the bound request's user"):
                registry.list_tools(other, listed=LISTED)
            assert _call(READ, bound) == {"ok": True}
        finally:
            set_caller_context(previous)
        assert ran.names == [READ]


class TestBearerNeedsTheInstallList:
    """req-tap-ai-mcp-5: a bearer caller is never unbounded by a missing install list."""

    def test_no_list_is_a_fault_not_every_tool(
        self, tools: None, reader: CallerContext, ran: _Ran, caplog: pytest.LogCaptureFixture
    ) -> None:
        caller = _bearer(reader, "grid.read", "grid.discover")
        with pytest.raises(RuntimeError, match="install's tool list"):
            registry.list_tools(caller, listed=None)
        caplog.set_level(logging.INFO, logger=audit.__name__)
        with pytest.raises(RuntimeError, match="install's tool list"):
            _call(READ, caller, listed=None)
        records = [r.message_data for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]  # type: ignore[attr-defined]
        assert [r["error_code"] for r in records] == ["internal_error"]
        assert ran.names == []


class TestNestedScopeDenialIsAServerError:
    """req-tap-ai-mcp-9: step-up comes only from the declared set; an undeclared nested need is a server bug."""

    def test_an_undeclared_nested_capability_is_not_a_step_up(self, reader: CallerContext) -> None:
        from tap_auth import policy
        from tap_grid.caller_context import require_caller_context

        saved = registry._reset_for_tests()
        try:

            def needs_plugins_read(inputs: dict[str, Any]) -> ToolResult:
                policy.authorize(require_caller_context(), "plugins.read", operation="nested")
                return ToolResult(output={"ok": True})

            registry.register(
                Tool(
                    name="test.underdeclared",
                    description="Declares grid.read but its service also needs plugins.read.",
                    input_schema=_IN,
                    output_schema=_OUT,
                    capability="grid.read",
                    tool_class=ToolClass.READ,
                    fn=needs_plugins_read,
                ),
                app=apps.get_app_config("tap_ai"),
            )
            refused = _refusal("test.underdeclared", _bearer(reader, "grid.read"), listed=["test.underdeclared"])
        finally:
            registry._restore_for_tests(saved)
        assert refused.code is ErrorCode.EXECUTION_FAILED
        assert refused.details == {"undeclared_capability": "plugins.read"}


class TestGetToolIsTheInContainerLookup:
    def test_a_bearer_caller_is_refused(self, tools: None, reader: CallerContext) -> None:
        with pytest.raises(RuntimeError, match="in-container lookup"):
            registry.get_tool(READ, _bearer(reader, "grid.read"))
        assert registry.get_tool(READ, reader).name == READ
        previous = get_caller_context()
        set_caller_context(_bearer(reader, "grid.read"))  # a bearer request bound, no caller passed
        try:
            with pytest.raises(RuntimeError, match="in-container lookup"):
                registry.get_tool(READ)
        finally:
            set_caller_context(previous)


class TestOneRecordPerRefusal:
    """req-tap-ai-audit-1 through the MCP adapter: every refusal on identity, capability or scope is recorded."""

    def test_each_refusal_writes_one_record(
        self, tools: None, reader: CallerContext, viewer: CallerContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger=audit.__name__)
        for name, caller in (
            (DISCOVER, _bearer(reader, "grid.read")),
            (OTHER, _bearer(reader, "grid.read")),
            (READ, _bearer(viewer, "grid.read")),
        ):
            with pytest.raises(ToolError):
                _call(name, caller)
        records = [r.message_data for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]  # type: ignore[attr-defined]
        assert [(r["tool"], r["adapter"], r["client"], r["error_code"]) for r in records] == [
            (DISCOVER, "mcp", "claude-code", "insufficient_scope"),
            (OTHER, "mcp", "claude-code", "unknown_tool"),
            (READ, "mcp", "claude-code", "capability_denied"),
        ]
