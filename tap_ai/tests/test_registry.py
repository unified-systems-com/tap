"""The tool registry's contract: declaration checks, the call path, bounds and the call log.

Covers req-tap-ai-registry, req-tap-ai-caller, req-tap-ai-bounds and req-tap-ai-audit through throwaway tools registered into a detached registry, so nothing here
depends on what the phase 1 tools read.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap.pytest_harness import make_admin_user
from tap_ai import audit, bounds, registry
from tap_ai.errors import ErrorCode, ToolDeclarationError, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_grid.caller_context import CallerContext, get_caller_context

pytestmark = pytest.mark.django_db

_ECHO_OUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["echo", "items"],
    "properties": {
        "echo": {"type": "string", "description": "The input's text."},
        "items": {"type": "array", "description": "One entry per requested row.", "items": {"type": "integer"}},
    },
}


def _echo_tool(**overrides: Any) -> Tool:
    def fn(inputs: dict[str, Any]) -> ToolResult:
        n = inputs.get("rows", 0)
        return ToolResult(output={"echo": inputs["text"], "items": list(range(n))}, rows=n)

    fields: dict[str, Any] = {
        "name": "test.echo",
        "description": "Echo the input text and return the requested number of rows.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "Text to echo."},
                "rows": {"type": "integer", "minimum": 0, "description": "How many rows to return."},
            },
        },
        "output_schema": _ECHO_OUT,
        "capability": "grid.read",
        "tool_class": ToolClass.READ,
        "fn": fn,
    }
    fields.update(overrides)
    return Tool(**fields)


def _register(tool: Tool) -> Tool:
    """Register a throwaway tool as tap_ai, the way tap_ai's own ready() registers its tools."""
    return registry.register(tool, app=apps.get_app_config("tap_ai"))


@pytest.fixture
def detached() -> Iterator[None]:
    saved = registry._reset_for_tests()
    try:
        yield
    finally:
        registry._restore_for_tests(saved)


@pytest.fixture
def viewer() -> CallerContext:
    """A human in tap_viewer: grid.read only, no grid.discover, no plugins.read."""
    user = get_user_model().objects.create_user(username="ai-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return CallerContext(user=user)


@pytest.fixture
def nobody() -> CallerContext:
    """A human with no role at all."""
    return CallerContext(user=get_user_model().objects.create_user(username="ai-nobody", password="x"))


@pytest.fixture
def admin() -> CallerContext:
    return CallerContext(user=make_admin_user("ai-admin"))


# --- declarations --------------------------------------------------------------------------------


class TestDeclarations:
    """req-tap-ai-registry-1, req-tap-ai-write-tools-1."""

    @pytest.mark.spec("req-tap-ai-write-tools-1")
    def test_write_class_registers_through_the_same_checks(self, detached: None) -> None:
        """req-tap-ai-write-tools-1: a write-class tool registers; a malformed one is refused like a read."""
        assert _register(_echo_tool(tool_class=ToolClass.WRITE)).describe()["class"] == "write"
        with pytest.raises(ToolDeclarationError, match="unknown capability"):
            _register(_echo_tool(name="test.bad", tool_class=ToolClass.WRITE, capability="grid.nonsense"))
        with pytest.raises(ToolDeclarationError, match="tool_class must be"):
            _register(_echo_tool(name="test.classless", tool_class="write"))

    @pytest.mark.spec("req-tap-ai-registry-1")
    def test_undescribed_property_refused(self, detached: None) -> None:
        items: dict[str, Any] = _ECHO_OUT["properties"]["items"]  # type: ignore[index]
        bad = dict(_ECHO_OUT, properties={"echo": {"type": "string"}, "items": items})
        with pytest.raises(ToolDeclarationError, match=r"output\.echo"):
            _register(_echo_tool(output_schema=bad))

    def test_unknown_capability_refused(self, detached: None) -> None:
        with pytest.raises(ToolDeclarationError, match="unknown capability"):
            _register(_echo_tool(capability="grid.nonsense"))

    def test_duplicate_name_refused(self, detached: None) -> None:
        _register(_echo_tool())
        with pytest.raises(ToolDeclarationError, match="already registered"):
            _register(_echo_tool())

    @pytest.mark.spec("req-tap-ai-registry-1")
    def test_shipped_tools_declared_once_with_their_class(self) -> None:
        """req-tap-ai-registry-1: the shipped tools are each declared once, schemas described; one is a write."""
        names = [t.name for t in registry.all_tools()]
        assert len(names) == len(set(names))
        assert {
            "grid.query",
            "grid.schema.describe",
            "grid.search.list",
            "grid.search.describe",
            "grid.search.run",
            "cares.run.inspect",
            "plugins.list",
            "grid.history.timeline",
            "health.report",
            "grid.grift.submit",
            "grid.grift.validate",
        } <= set(names)
        writes = [t.name for t in registry.all_tools() if t.tool_class is ToolClass.WRITE]
        assert writes == ["grid.grift.submit"]


# --- app-declared tools --------------------------------------------------------------------------


class TestAppDeclaredTools:
    """req-tap-ai-plugin-tools-5/-6/-7: any app registers its own tools, in any order, and is recorded."""

    @pytest.mark.spec("req-tap-ai-plugin-tools-5")
    def test_a_core_app_other_than_tap_ai_registers_its_own_tool(self) -> None:
        """health.report is registered by tap_health's own ready(), through the same checks."""
        tool = registry.get_tool("health.report")
        assert tool.app == "tap_health"
        assert tool.fn.__module__ == "tap_health.agent_tools"
        assert tool.tool_class is ToolClass.READ

    @pytest.mark.spec("req-tap-ai-plugin-tools-5")
    def test_a_duplicate_name_is_refused_naming_both_apps(self, detached: None) -> None:
        _register(_echo_tool())
        with pytest.raises(ToolDeclarationError, match="already registered") as info:
            registry.register(_echo_tool(), app=apps.get_app_config("tap_health"))
        assert "'tap_ai'" in str(info.value) and "'tap_health'" in str(info.value)
        assert registry.get_tool("test.echo").app == "tap_ai"

    @pytest.mark.spec("req-tap-ai-plugin-tools-6")
    def test_every_registered_tool_shows_its_app(self) -> None:
        """Every tool carries the label of the app that registered it, and describe() shows it."""
        by_name = {t.name: t for t in registry.all_tools()}
        assert all(t.app for t in by_name.values()), [t.name for t in by_name.values() if not t.app]
        assert by_name["grid.query"].app == "tap_ai"  # the tools still in tap_ai (Q44c follow-up)
        assert by_name["health.report"].app == "tap_health"
        for tool in by_name.values():
            assert tool.describe()["app"] == tool.app

    @pytest.mark.spec("req-tap-ai-plugin-tools-6")
    def test_the_call_record_names_the_app(
        self, detached: None, admin: CallerContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        registry.register(_echo_tool(), app=apps.get_app_config("tap_health"))
        caplog.set_level(logging.INFO, logger=audit.__name__)
        registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)
        with pytest.raises(ToolError):
            registry.call("no.such.tool", {}, caller=admin, adapter="cli", listed=None)
        known, unknown = (r.message_data for r in _records(caplog))  # type: ignore[attr-defined]
        assert (known["tool"], known["app"]) == ("test.echo", "tap_health")
        assert (unknown["tool"], unknown["app"]) == (audit.UNKNOWN_TOOL, None)

    @pytest.mark.spec("req-tap-ai-plugin-tools-7")
    @pytest.mark.parametrize("probe_first", [True, False], ids=["probe-before-tap_ai", "tap_ai-before-probe"])
    def test_registration_order_does_not_matter(
        self, detached: None, monkeypatch: pytest.MonkeyPatch, probe_first: bool
    ) -> None:
        """A test app ordered before tap_ai queues its tool and lands it at tap_ai's ready(); after, at once."""
        from django.apps.registry import Apps

        from tap_ai.tests import order_probe_app

        monkeypatch.setattr(registry, "_ready", False)
        monkeypatch.setattr(registry, "_PENDING", [])
        monkeypatch.setattr(order_probe_app.OrderProbeConfig, "registry_was_ready", None)
        probe = "tap_ai.tests.order_probe_app.OrderProbeConfig"
        Apps(installed_apps=[probe, "tap_ai"] if probe_first else ["tap_ai", probe])

        assert order_probe_app.OrderProbeConfig.registry_was_ready is (not probe_first)
        assert registry._PENDING == []
        tool = registry.get_tool(order_probe_app.TOOL_NAME)
        assert tool.app == "ai_order_probe"
        assert tool.describe()["app"] == "ai_order_probe"

    @pytest.mark.spec("req-tap-ai-plugin-tools-7")
    def test_a_queued_declaration_meets_the_same_checks(self, detached: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """Queued while the registry is not ready, a refused declaration still fails start-up when it lands."""
        monkeypatch.setattr(registry, "_ready", False)
        monkeypatch.setattr(registry, "_PENDING", [])
        _register(_echo_tool(capability="grid.nonsense"))
        assert registry.all_tools() == []
        with pytest.raises(ToolDeclarationError, match="unknown capability"):
            registry.mark_ready()


# --- the call path -------------------------------------------------------------------------------


class TestCallPath:
    """req-tap-ai-registry-2/-3, req-tap-ai-caller-1."""

    @pytest.mark.spec("req-tap-ai-caller-1")
    def test_missing_actor_refused_before_the_tool_runs(self, detached: None) -> None:
        """req-tap-ai-caller-1."""
        ran: list[bool] = []

        def fn(inputs: dict[str, Any]) -> ToolResult:
            ran.append(True)
            return ToolResult(output={})

        _register(_echo_tool(fn=fn))
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x"}, caller=CallerContext(user=None), adapter="cli", listed=None)
        assert info.value.code is ErrorCode.MISSING_ACTOR
        assert ran == []

    @pytest.mark.spec("req-tap-ai-registry-3")
    def test_listing_follows_capability(self, detached: None, viewer: CallerContext, nobody: CallerContext) -> None:
        """req-tap-ai-registry-3: a tool whose capability the caller lacks is absent, and calling it names the capability."""
        _register(_echo_tool())
        _register(_echo_tool(name="test.discover", capability="grid.discover"))
        assert [t.name for t in registry.list_tools(viewer, listed=None)] == ["test.echo"]
        assert registry.list_tools(nobody, listed=None) == []
        with pytest.raises(ToolError) as info:
            registry.call("test.discover", {"text": "x"}, caller=viewer, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.CAPABILITY_DENIED
        assert info.value.details["capability"] == "grid.discover"

    @pytest.mark.spec("req-tap-ai-registry-2")
    def test_input_refused_before_the_tool_runs(self, detached: None, admin: CallerContext) -> None:
        """req-tap-ai-registry-2 (input half)."""
        ran: list[bool] = []

        def fn(inputs: dict[str, Any]) -> ToolResult:
            ran.append(True)
            return ToolResult(output={})

        _register(_echo_tool(fn=fn))
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": 3}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.INVALID_INPUT
        assert ran == []

    @pytest.mark.spec("req-tap-ai-registry-2")
    def test_output_schema_violation_is_a_server_error(self, detached: None, admin: CallerContext) -> None:
        """req-tap-ai-registry-2 (output half): a malformed result is never returned, not even inside the error.

        jsonschema's own message quotes the rejected value, so the error carries a generic message
        and the schema path only.
        """
        marker = "MARKER-7f3c-rejected-value"
        _register(_echo_tool(fn=lambda i: ToolResult(output={"echo": [marker], "items": []})))
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.OUTPUT_SCHEMA_VIOLATION
        rendered = json.dumps(info.value.as_dict())
        assert marker not in rendered
        assert info.value.details["schema_path"] == ["properties", "echo", "type"]
        assert info.value.__cause__ is None and info.value.__suppress_context__

    def test_caller_bound_for_the_call_and_restored(self, detached: None, admin: CallerContext) -> None:
        seen: list[Any] = []

        def fn(inputs: dict[str, Any]) -> ToolResult:
            seen.append(get_caller_context())
            return ToolResult(output={"echo": "x", "items": []})

        before = get_caller_context()
        _register(_echo_tool(fn=fn))
        registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)
        assert seen == [admin]
        assert get_caller_context() is before

    def test_unknown_tool(self, admin: CallerContext) -> None:
        with pytest.raises(ToolError) as info:
            registry.call("no.such.tool", {}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.UNKNOWN_TOOL

    @pytest.mark.spec("req-tap-ai-registry-3")
    def test_unknown_tool_names_only_what_the_caller_may_list(
        self, detached: None, viewer: CallerContext, nobody: CallerContext
    ) -> None:
        """req-tap-ai-registry-3: the unknown_tool error's ``known`` is the caller's own listing, so a
        guessed bad name does not reveal tools the capability-filtered list hides."""
        _register(_echo_tool())
        _register(_echo_tool(name="test.discover", capability="grid.discover"))
        for caller, expected in ((nobody, []), (viewer, ["test.echo"])):
            with pytest.raises(ToolError) as info:
                registry.call("no.such.tool", {}, caller=caller, adapter="cli", listed=None)
            assert info.value.code is ErrorCode.UNKNOWN_TOOL
            assert info.value.details["known"] == expected == [t.name for t in registry.list_tools(caller, listed=None)]
            assert "test.discover" not in json.dumps(info.value.as_dict())
        with pytest.raises(ToolError) as info:
            registry.get_tool("no.such.tool")
        assert "known" not in info.value.details

    def test_non_finite_number_in_output_is_a_server_error(self, detached: None, admin: CallerContext) -> None:
        """JSON has no NaN: an output holding one is refused as a server error, never emitted as invalid JSON."""
        out = dict(_ECHO_OUT, properties={**_ECHO_OUT["properties"], "echo": {"description": "Anything."}})  # type: ignore[dict-item]
        _register(_echo_tool(output_schema=out, fn=lambda i: ToolResult(output={"echo": float("nan"), "items": []})))
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.OUTPUT_SCHEMA_VIOLATION
        with pytest.raises(ValueError):
            registry.encode({"x": float("inf")})

    def test_non_finite_number_in_input_is_invalid_input(self, detached: None, admin: CallerContext) -> None:
        """An in-process caller that hands the registry a NaN is refused as invalid_input, and still logged once."""
        free = {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo."},
                "params": {"type": "object", "description": "Free-form, like grid.query's params."},
            },
        }
        _register(_echo_tool(input_schema=free))
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x", "params": {"n": float("nan")}}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.INVALID_INPUT

    @pytest.mark.spec("req-tap-ai-registry-3")
    def test_inactive_actor_lists_nothing_and_is_refused(self, detached: None, admin: CallerContext) -> None:
        """An inactive user sees no tool (``policy.can`` denies it) and a call is refused as ``inactive_actor``."""
        _register(_echo_tool())
        user = admin.user
        user.is_active = False  # type: ignore[union-attr]
        user.save(update_fields=["is_active"])  # type: ignore[union-attr]
        inactive = CallerContext(user=user)
        assert registry.list_tools(inactive, listed=None) == []
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x"}, caller=inactive, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.INACTIVE_ACTOR


# --- bounds --------------------------------------------------------------------------------------


class TestBounds:
    """req-tap-ai-bounds-1/-3."""

    @pytest.mark.spec("req-tap-ai-bounds-1")
    def test_no_bound_set_in_code(self, settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """req-tap-ai-bounds-1: every bound is unset until the owner sets it; neither retired bound is one.

        The owner sets them in the boot profile's ``ai.bounds`` (req-boot-ai-section); with no profile
        block and no environment variable, nothing in code supplies a value.
        """
        from tap_ai.boot import BOUND_KEYS, bounds_from_section

        for name in BOUND_KEYS:
            monkeypatch.delenv(f"TAP_BOOT_AI__BOUNDS__{name.upper()}", raising=False)
        resolved = bounds_from_section(None)
        assert resolved["bounds"] == {} and set(resolved["source"].values()) == {"default"}
        settings.TAP_AI_BOUNDS = resolved["bounds"] or None
        assert bounds.missing() == list(bounds.BOUND_NAMES)
        assert bounds.BOUND_NAMES == ("requests_per_window", "window_seconds", "concurrent_calls", "statement_timeout_ms")

    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_backstop_is_sixteen_mib(self) -> None:
        """req-tap-ai-bounds-3: the byte backstop is a constant in code, 16 MiB (owner ruling 2026-12-07, Q21c)."""
        assert bounds.BYTES_PER_RESPONSE_BACKSTOP == 16_777_216

    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_no_row_bound(self, detached: None, admin: CallerContext, settings: Any) -> None:
        """req-tap-ai-bounds-3: a large row count is not refused, whatever is set (owner ruling 2026-12-07, Q21b)."""
        settings.TAP_AI_BOUNDS = dict.fromkeys(bounds.BOUND_NAMES, 1)
        _register(_echo_tool())
        out = registry.call("test.echo", {"text": "x", "rows": 5000}, caller=admin, adapter="cli", listed=None)
        assert len(out["items"]) == 5000

    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_byte_backstop_refuses_whole_result(
        self, detached: None, admin: CallerContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """req-tap-ai-bounds-3: over the backstop, refused with the bound, the size and a remedy; nothing returned."""
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", 40)
        _register(_echo_tool())
        assert registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)["echo"] == "x"
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x" * 100}, caller=admin, adapter="cli", listed=None)
        err = info.value
        assert err.code is ErrorCode.RESULT_TOO_LARGE
        assert (err.details["bound"], err.details["limit"]) == ("bytes_per_response", 40)
        assert err.details["produced"] > 40
        assert "LIMIT" in err.message

    def test_malformed_bound_fails_loud(self, settings: Any) -> None:
        from django.core.exceptions import ImproperlyConfigured

        settings.TAP_AI_BOUNDS = {bounds.CONCURRENT_CALLS: 0}
        with pytest.raises(ImproperlyConfigured):
            bounds.configured()
        settings.TAP_AI_BOUNDS = {"page_size": 10}
        with pytest.raises(ImproperlyConfigured, match="unknown bound"):
            bounds.configured()

    @pytest.mark.parametrize("retired", ["rows_per_result", "bytes_per_response"])
    def test_retired_bound_fails_loud(self, settings: Any, retired: str) -> None:
        """A stale setting naming a retired bound is refused as unknown, naming the ruling, never ignored."""
        from django.core.exceptions import ImproperlyConfigured

        settings.TAP_AI_BOUNDS = {bounds.CONCURRENT_CALLS: 4, retired: 10}
        with pytest.raises(ImproperlyConfigured, match=r"unknown bound.*Q21"):
            bounds.configured()

    def test_a_call_refuses_a_stale_setting(self, detached: None, admin: CallerContext, settings: Any) -> None:
        """#1834 review: the call path validates TAP_AI_BOUNDS, so a stale name fails the call (CLI included)."""
        _register(_echo_tool())
        settings.TAP_AI_BOUNDS = {"rows_per_result": 10}
        with pytest.raises(ToolError) as info:
            registry.call("test.echo", {"text": "x"}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.BOUNDS_MISCONFIGURED
        assert "rows_per_result" not in json.dumps(info.value.as_dict())  # the reason stays in the server log


# --- the call log --------------------------------------------------------------------------------


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]


class TestCallLog:
    """req-tap-ai-audit-1/-2."""

    @pytest.mark.spec("req-tap-ai-audit-1")
    def test_one_record_per_call_allowed_or_refused(
        self, detached: None, admin: CallerContext, viewer: CallerContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        """req-tap-ai-audit-1."""
        _register(_echo_tool())
        _register(_echo_tool(name="test.discover", capability="grid.discover"))
        caplog.set_level(logging.INFO, logger=audit.__name__)
        registry.call("test.echo", {"text": "x", "rows": 2}, caller=admin, adapter="cli", listed=None)
        with pytest.raises(ToolError):
            registry.call("test.discover", {"text": "x"}, caller=viewer, adapter="cli", listed=None)
        ok, denied = (r.message_data for r in _records(caplog))  # type: ignore[attr-defined]
        assert (ok["tool"], ok["adapter"], ok["actor"], ok["outcome"], ok["rows"]) == (
            "test.echo",
            "cli",
            "ai-admin",
            "ok",
            2,
        )
        assert ok["output_bytes"] > 0 and ok["input_bytes"] > 0 and ok["duration_ms"] >= 0
        assert set(ok) >= {"delegator", "client", "correlation_id"}
        assert (denied["outcome"], denied["error_code"]) == ("error", "capability_denied")

    @pytest.mark.spec("req-tap-ai-audit-2")
    def test_unknown_tool_name_is_not_logged(
        self, detached: None, admin: CallerContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An unregistered name is caller text: the record carries the ``<unknown>`` sentinel, so neither
        the text nor a forged log line (a newline in the name) reaches the log."""
        name = "no.such\nINFO forged-line MARKER-91ab"
        caplog.set_level(logging.INFO, logger=audit.__name__)
        with pytest.raises(ToolError) as info:
            registry.call(name, {}, caller=admin, adapter="cli", listed=None)
        assert info.value.code is ErrorCode.UNKNOWN_TOOL
        (record,) = _records(caplog)
        assert record.message_data["tool"] == audit.UNKNOWN_TOOL == "<unknown>"  # type: ignore[attr-defined]
        rendered = record.getMessage() + json.dumps(record.message_data)  # type: ignore[attr-defined]
        assert "MARKER-91ab" not in rendered and "\n" not in record.getMessage()

    @pytest.mark.spec("req-tap-ai-audit-2")
    def test_no_content_and_no_hash_of_it(
        self, detached: None, admin: CallerContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        """req-tap-ai-audit-2: a secret-shaped input appears in the log neither as itself nor as its SHA-256."""
        secret = "ghp_" + "Zx9" * 12
        _register(_echo_tool())
        caplog.set_level(logging.INFO, logger=audit.__name__)
        registry.call("test.echo", {"text": secret}, caller=admin, adapter="cli", listed=None)
        (record,) = _records(caplog)
        rendered = record.getMessage() + json.dumps(record.message_data)  # type: ignore[attr-defined]
        assert record.message_data["tool"] == "test.echo"  # type: ignore[attr-defined]
        for needle in (
            secret,
            hashlib.sha256(secret.encode()).hexdigest(),
            hashlib.sha256(json.dumps({"text": secret}).encode()).hexdigest(),
        ):
            assert needle not in rendered
