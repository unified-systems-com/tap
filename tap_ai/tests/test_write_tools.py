"""Write-class tools and input-dependent capabilities at the registry.

Covers req-tap-ai-write-tools and req-tap-ai-tool-may-require through throwaway tools in a detached registry,
so nothing here depends on what the shipped write tool imports. The shipped tool's own behaviour (a real batch,
its actor, a partly landed document) is covered in ``tap_grid/tests/test_grift_agent_tools.py``.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType

from tap_ai import audit, bounds, registry
from tap_ai.errors import ErrorCode, ToolDeclarationError, ToolError
from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth import capabilities as caps
from tap_auth import policy
from tap_auth.models import Capability
from tap_grid.caller_context import CallerContext, get_caller_context

pytestmark = pytest.mark.django_db

NAME = "test.write"
BATCH_A = "0199aaaa-0000-7000-8000-000000000001"
BATCH_B = "0199aaaa-0000-7000-8000-000000000002"

_IN = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "removes": {"type": "boolean", "description": "Whether this input needs grid.delete."},
        "lands": {"type": "integer", "minimum": 0, "description": "How many batches the call lands."},
        "pad": {"type": "string", "description": "Text echoed in the output, to size it."},
    },
}
_OUT = {
    "type": "object",
    "required": ["pad"],
    "properties": {"pad": {"type": "string", "description": "The input's pad text."}},
}


class _Ran:
    def __init__(self) -> None:
        self.actors: list[Any] = []


@pytest.fixture
def ran() -> _Ran:
    return _Ran()


def _write_tool(ran: _Ran, **overrides: Any) -> Tool:
    def fn(inputs: dict[str, Any]) -> ToolResult:
        caller = get_caller_context()
        if inputs.get("removes"):
            # What a real write tool does with its service's answer: authorize what this input needs, as the
            # caller, before the first write (req-tap-ai-tool-may-require rule 4).
            policy.authorize(caller, caps.DELETE_CAPABILITY, operation=f"agent_tool:{NAME}")
        ran.actors.append(caller.user if caller is not None else None)
        return ToolResult(
            output={"pad": inputs.get("pad", "")},
            batches=(BATCH_A, BATCH_B)[: inputs.get("lands", 0)],
        )

    fields: dict[str, Any] = {
        "name": NAME,
        "description": "A throwaway write tool: lands the requested number of batches.",
        "input_schema": _IN,
        "output_schema": _OUT,
        "capability": caps.IMPORT_GRIFT_CAPABILITY,
        "tool_class": ToolClass.WRITE,
        "fn": fn,
        "may_require": (caps.DELETE_CAPABILITY,),
    }
    fields.update(overrides)
    return Tool(**fields)


@pytest.fixture
def detached() -> Iterator[None]:
    saved = registry._reset_for_tests()
    try:
        yield
    finally:
        registry._restore_for_tests(saved)


@pytest.fixture
def tool(detached: None, ran: _Ran) -> Tool:
    return registry.register(_write_tool(ran), app=apps.get_app_config("tap_ai"))


def _holding(name: str, *capabilities: str) -> CallerContext:
    """A human whose one group grants exactly ``capabilities``."""
    group = Group.objects.create(name=f"ai-write-{name}-grp")
    content_type = ContentType.objects.get_for_model(Capability)
    for capability in capabilities:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability)))
    user = get_user_model().objects.create_user(username=f"ai-write-{name}", password="x")
    user.groups.add(group)
    return CallerContext(user=user)


def _bearer(caller: CallerContext, *scopes: str) -> CallerContext:
    return replace(caller, scope_ceiling=frozenset(scopes))


def _records(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.message_data for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]  # type: ignore[attr-defined]


IMPORT = caps.IMPORT_GRIFT_CAPABILITY
DELETE = caps.DELETE_CAPABILITY
DELEGATE = policy.DELEGATE_CAPABILITY


# --- req-tap-ai-write-tools ----------------------------------------------------------------------

_CLAIM = re.compile(r"TAP-IMPLEMENTS:\s*(req-[a-z0-9-]+)@")


def _claimed_requirements(fn: Callable[..., Any]) -> list[str]:
    """Every requirement the function's own docstring claims."""
    return _CLAIM.findall(inspect.getdoc(fn) or "")


def _requirement_text(rid: str, app: str | None) -> str:
    """The section of requirement ``rid`` in ``app``'s own specs, from its ``RID:`` line to the next one.

    Only the owning app's specs are searched: rule 2 wants a write tool specified by a requirement in the app
    that owns the data it writes, so a claim on another app's requirement finds no text here.
    """
    if app is None:
        return ""
    marker = f"RID: `{rid}`"
    for path in sorted((Path(settings.BASE_DIR) / app / "specs").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        start = text.find(marker)
        if start != -1:
            end = text.find("\nRID: `", start + len(marker))
            return text[start : end if end != -1 else len(text)]
    return ""


def _is_specified(tool: Tool) -> bool:
    """Whether ``tool``'s function claims a requirement, in its own app's specs, whose text names it (rule 2)."""
    return any(f"`{tool.name}`" in _requirement_text(rid, tool.app) for rid in _claimed_requirements(tool.fn))


@pytest.mark.spec("req-tap-ai-write-tools-1")
def test_a_write_class_tool_registers(tool: Tool) -> None:
    assert registry.get_tool(NAME).tool_class is ToolClass.WRITE


@pytest.mark.spec("req-tap-ai-write-tools-1")
def test_every_registered_write_tool_is_specified() -> None:
    """Each shipped write tool's function claims the requirement that names it. Not vacuous: one is shipped."""
    writes = [t for t in registry.all_tools() if t.tool_class is ToolClass.WRITE]
    assert [t.name for t in writes] == ["grid.grift.submit"]
    unspecified = [t.name for t in writes if not _is_specified(t)]
    assert not unspecified, f"write tools whose function claims no requirement naming them: {unspecified}"


@pytest.mark.spec("req-tap-ai-write-tools-1")
def test_the_walk_fails_an_unclaimed_and_an_unrelated_claim(ran: _Ran) -> None:
    def unclaimed(inputs: dict[str, Any]) -> ToolResult:
        """No claim at all."""
        return ToolResult(output={"pad": ""})

    def unrelated(inputs: dict[str, Any]) -> ToolResult:
        return ToolResult(output={"pad": ""})

    # Built here, not written as a docstring, so the claim scanner does not count it as a real claim.
    unrelated.__doc__ = "TAP-" + "IMPLEMENTS: req-tap-ai-registry@f48035272be6/53f498527612 (derivation)"

    def wrong_app(inputs: dict[str, Any]) -> ToolResult:
        return ToolResult(output={"pad": ""})

    # The registry's own requirement names grid.grift.submit, but it is not the owning app's requirement.
    wrong_app.__doc__ = "TAP-" + "IMPLEMENTS: req-tap-ai-write-tools@000000000000/000000000000 (enforcement)"

    assert _requirement_text("req-tap-ai-registry", "tap_ai"), "the unrelated requirement must exist"
    assert "`grid.grift.submit`" in _requirement_text("req-tap-ai-write-tools", "tap_ai"), "it does name the tool"
    assert not _is_specified(_write_tool(ran, fn=unclaimed, app="tap_ai"))
    assert not _is_specified(_write_tool(ran, fn=unrelated, app="tap_ai"))
    assert not _is_specified(_write_tool(ran, fn=wrong_app, name="grid.grift.submit", app="tap_grid"))


@pytest.mark.spec("req-tap-ai-write-tools-2")
def test_the_human_is_the_actor_and_a_caller_without_the_capability_is_refused(tool: Tool, ran: _Ran) -> None:
    human = _holding("actor", IMPORT, DELEGATE)
    registry.call(NAME, {"lands": 1}, caller=_bearer(human, IMPORT), adapter="mcp", listed=[NAME])
    assert ran.actors == [human.user]

    stranger = _holding("stranger")
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"lands": 1}, caller=stranger, adapter="cli", listed=None)
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == IMPORT
    assert ran.actors == [human.user], "the tool did not run for the refused caller"


@pytest.mark.spec("req-tap-ai-write-tools-3")
def test_list_and_describe_carry_the_class(tool: Tool, ran: _Ran) -> None:
    registry.register(
        _write_tool(ran, name="test.read", tool_class=ToolClass.READ, may_require=()),
        app=apps.get_app_config("tap_ai"),
    )
    caller = _holding("lister", IMPORT)
    listed = {t.name: t.describe()["class"] for t in registry.list_tools(caller, listed=None)}
    assert listed == {NAME: "write", "test.read": "read"}
    assert registry.get_tool(NAME).describe()["class"] == "write"


@pytest.mark.spec("req-tap-ai-write-tools-4")
def test_both_batches_are_on_the_one_record_and_the_input_is_not(tool: Tool, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=audit.__name__)
    canary = "input-canary-7f3a"
    registry.call(NAME, {"lands": 2, "pad": canary}, caller=_holding("two", IMPORT), adapter="cli", listed=None)
    (record,) = _records(caplog)
    assert record["batches"] == [BATCH_A, BATCH_B]
    assert record["outcome"] == "ok"
    assert canary not in repr(record) and canary not in caplog.text


@pytest.mark.spec("req-tap-ai-write-tools-6")
def test_a_partly_landed_call_is_a_result_with_its_batch_on_the_record(
    tool: Tool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=audit.__name__)
    output = registry.call(NAME, {"lands": 1}, caller=_holding("part", IMPORT), adapter="cli", listed=None)
    assert output == {"pad": ""}
    (record,) = _records(caplog)
    assert record["batches"] == [BATCH_A] and record["error_code"] is None


@pytest.mark.spec("req-tap-ai-write-tools-7")
def test_a_refusal_after_the_write_names_what_landed(
    tool: Tool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger=audit.__name__)
    monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", 40)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"lands": 1, "pad": "x" * 200}, caller=_holding("big", IMPORT), adapter="cli", listed=None)
    assert refused.value.code is ErrorCode.RESULT_TOO_LARGE
    assert refused.value.details["landed_batches"] == [BATCH_A]
    (record,) = _records(caplog)
    assert record["batches"] == [BATCH_A] and record["error_code"] == "result_too_large"


@pytest.mark.spec("req-tap-ai-write-tools-7")
@pytest.mark.parametrize(
    "defect",
    ["non-finite number", "unorderable keys", "schema", "validator", "encoder"],
    ids=["non-finite", "keys", "schema", "validator", "encoder"],
)
def test_an_output_defect_after_the_write_names_what_landed(
    detached: None, ran: _Ran, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    """A landed batch is on the error and the record even when the output itself cannot be returned."""

    def fn(inputs: dict[str, Any]) -> ToolResult:
        outputs: dict[str, dict[Any, Any]] = {
            "non-finite number": {"pad": float("nan")},
            "unorderable keys": {"pad": "", 1: "an int key beside a str key cannot be sorted"},
            "schema": {"pad": 7},
            "validator": {"pad": ""},
            "encoder": {"pad": ""},
        }
        output = outputs[defect]
        if defect == "encoder":
            # Broken from here on, after the input was measured: the encoder fails with something that is
            # neither of the two errors strict JSON raises.
            def too_deep(payload: Any) -> int:
                raise RecursionError("maximum recursion depth exceeded")

            monkeypatch.setattr(registry, "encoded_size", too_deep)
        if defect == "validator":
            # Broken from here on, after the input was validated: the output validator itself fails, with
            # something other than a ValidationError.
            def broken(self: Any, instance: Any) -> None:
                raise RuntimeError("the schema could not be resolved")

            monkeypatch.setattr(jsonschema.Draft202012Validator, "validate", broken)
        return ToolResult(output=output, batches=(BATCH_A,))

    registry.register(_write_tool(ran, fn=fn, may_require=()), app=apps.get_app_config("tap_ai"))
    caplog.set_level(logging.INFO, logger=audit.__name__)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {}, caller=_holding(f"defect-{defect[:3]}", IMPORT), adapter="cli", listed=None)
    assert refused.value.code is ErrorCode.OUTPUT_SCHEMA_VIOLATION
    assert refused.value.details["landed_batches"] == [BATCH_A]
    (record,) = _records(caplog)
    assert record["batches"] == [BATCH_A] and record["error_code"] == "output_schema_violation"


def test_a_refused_read_carries_no_landed_batches(tool: Tool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The landed list is added only when something landed, so a read's refusal is unchanged."""
    monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", 40)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"lands": 0, "pad": "x" * 200}, caller=_holding("none", IMPORT), adapter="cli", listed=None)
    assert "landed_batches" not in refused.value.details


@pytest.mark.spec("req-tap-ai-write-tools-5")
def test_a_write_tool_the_install_does_not_list_is_not_exposed(tool: Tool, ran: _Ran) -> None:
    caller = _bearer(_holding("unlisted", IMPORT, DELEGATE), IMPORT)
    assert registry.list_tools(caller, listed=[]) == []
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"lands": 1}, caller=caller, adapter="mcp", listed=[])
    assert refused.value.code is ErrorCode.UNKNOWN_TOOL
    assert ran.actors == []


# --- req-tap-ai-tool-may-require -----------------------------------------------------------------


@pytest.mark.spec("req-tap-ai-tool-may-require-1")
@pytest.mark.spec("req-tap-auth-oauth-scopes-2")
def test_a_may_require_capability_is_not_demanded_up_front(tool: Tool, ran: _Ran) -> None:
    caller = _holding("adds", IMPORT)
    assert [t.name for t in registry.list_tools(caller, listed=None)] == [NAME]
    registry.call(NAME, {"lands": 1}, caller=caller, adapter="cli", listed=None)
    assert ran.actors == [caller.user]
    description = tool.describe()
    assert description["capabilities"] == [IMPORT, DELETE]
    assert description["also_requires"] == [] and description["may_require"] == [DELETE]


@pytest.mark.spec("req-tap-ai-tool-may-require-2")
@pytest.mark.spec("req-tap-auth-oauth-scopes-2")
def test_an_input_that_needs_it_is_refused_before_any_write(tool: Tool, ran: _Ran) -> None:
    with pytest.raises(ToolError) as refused:
        registry.call(
            NAME, {"removes": True, "lands": 1}, caller=_holding("no-del", IMPORT), adapter="cli", listed=None
        )
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == DELETE
    assert ran.actors == [], "nothing was written"


@pytest.mark.spec("req-tap-auth-oauth-scopes-2")
def test_a_bearer_caller_lacking_only_a_may_require_capability_sees_the_tool_and_is_refused_by_name(
    tool: Tool, ran: _Ran
) -> None:
    """The same two facts for a bearer caller, through the install's tool list. The token carries the scope;
    the person does not hold the capability, so the answer is `capability_denied`, never a step-up, and the
    tool is not hidden."""
    human = _holding("bearer-no-del", IMPORT, DELEGATE)
    caller = _bearer(human, IMPORT, DELETE)
    assert [t.name for t in registry.list_tools(caller, listed=[NAME])] == [NAME]
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"removes": True, "lands": 1}, caller=caller, adapter="mcp", listed=[NAME])
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == DELETE
    assert ran.actors == [], "nothing was written"
    registry.call(NAME, {"lands": 1}, caller=caller, adapter="mcp", listed=[NAME])
    assert ran.actors == [human.user]


def test_a_missing_scope_is_refused_as_a_scope_and_is_the_step_up_offer(tool: Tool, ran: _Ran) -> None:
    """The registry half of may-require `-3`. Unmarked on purpose: `-3` also wants the MCP route's `403` form
    (the MCP plugin's, tested there from mcp-tap v0.1.4) and an end-to-end walk of re-consent and of an
    `idp_jwt` refusal (tap#2241), so this test must not put `-3` in the evidence table as verified."""
    human = _holding("holder", IMPORT, DELETE, DELEGATE)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"removes": True, "lands": 1}, caller=_bearer(human, IMPORT), adapter="mcp", listed=[NAME])
    # The first refusal is itself the offer: the same code and the same `scopes` field a missing required scope
    # gets, so an adapter turns both into the one step-up answer.
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert refused.value.details["scopes"] == [DELETE]
    assert ran.actors == []
    # The wording names no re-authorization, so it is true for an idp_jwt caller too (rule 4).
    message = str(refused.value).lower()
    assert "granted" not in message and "authoriz" not in message, message
    # With the scope granted the same call runs.
    registry.call(
        NAME, {"removes": True, "lands": 1}, caller=_bearer(human, IMPORT, DELETE), adapter="mcp", listed=[NAME]
    )
    assert ran.actors == [human.user]


def test_a_missing_required_scope_gets_the_same_shape(tool: Tool) -> None:
    """The comparison `-3` rests on: the top-of-call step-up names its scope in the same field."""
    human = _holding("req", IMPORT, DELEGATE)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {}, caller=_bearer(human), adapter="mcp", listed=[NAME])
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert refused.value.details["scopes"] == [IMPORT]


def test_an_undeclared_nested_scope_refusal_stays_a_declaration_defect(detached: None, ran: _Ran) -> None:
    """Rule 6: outside the declared set a nested scope refusal is execution_failed, never a step-up."""
    registry.register(_write_tool(ran, may_require=()), app=apps.get_app_config("tap_ai"))
    human = _holding("undeclared", IMPORT, DELETE, DELEGATE)
    with pytest.raises(ToolError) as refused:
        registry.call(NAME, {"removes": True}, caller=_bearer(human, IMPORT), adapter="mcp", listed=[NAME])
    assert refused.value.code is ErrorCode.EXECUTION_FAILED
    assert refused.value.details["undeclared_capability"] == DELETE


@pytest.mark.spec("req-tap-ai-tool-may-require-5")
@pytest.mark.parametrize(
    "fields",
    [
        {"may_require": (IMPORT,)},
        {"also_requires": (DELETE,), "may_require": (DELETE,)},
        {"may_require": (DELETE, DELETE)},
    ],
    ids=["admitting-and-may", "also-and-may", "twice-in-may"],
)
def test_a_capability_in_two_fields_is_refused_at_start_up(detached: None, ran: _Ran, fields: dict[str, Any]) -> None:
    with pytest.raises(ToolDeclarationError, match="declared more than once"):
        registry.register(_write_tool(ran, **fields), app=apps.get_app_config("tap_ai"))


def test_may_require_is_checked_like_the_other_fields(detached: None, ran: _Ran) -> None:
    with pytest.raises(ToolDeclarationError, match="unknown capability"):
        registry.register(_write_tool(ran, may_require=("grid.nonsense",)), app=apps.get_app_config("tap_ai"))
    with pytest.raises(ToolDeclarationError, match="may_require must be a tuple"):
        registry.register(_write_tool(ran, may_require="grid.delete"), app=apps.get_app_config("tap_ai"))
