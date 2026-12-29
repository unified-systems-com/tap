"""A tool declares every capability it needs (req-tap-ai-tool-capabilities).

``-1``: ``grid.history.timeline`` declares ``grid.read_history`` and ``grid.read``, and the whole set gates its
listing and its call, for a CLI caller and, as a step-up, for a bearer caller. ``-2``: every registered tool, run as
a caller holding every capability, reaches no ``tap_auth.policy`` check outside its declared set. The spy wraps
``policy._evaluate``, the one evaluation ``authorize()`` and ``can()`` share, so a module that imported
``authorize`` by name is recorded too.

Everything is transactional: ``timeline()`` and Gryphon read on the ``search_readonly`` connection, which sees only
committed rows.
"""

from __future__ import annotations

import traceback
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import replace
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connections

from tap.db_aliases import SEARCH_READONLY
from tap_ai import registry
from tap_ai.errors import ErrorCode, ToolError
from tap_ai.tests.test_tools import searches  # noqa: F401 - a fixture, used by name
from tap_auth import capabilities as caps
from tap_auth import policy
from tap_auth.idp_adapter import tool_scopes
from tap_auth.models import Capability
from tap_cares.tests.run_inspect_kit import (  # noqa: F401 - minted_types and run_configuration_id: fixtures
    closed_job,
    mint,
    minted_types,
    run_configuration_id,
)
from tap_grid import read_guard
from tap_grid.caller_context import CallerContext, get_caller_context
from tap_grid.models import Search
from tap_grid.tests import test_grift_agent_tools as grift_docs
from tap_grid.tests.test_history_timeline import BOTH_DBS, _create, _patch

TOOL = "grid.history.timeline"

pytestmark = pytest.mark.django_db(transaction=True, databases=BOTH_DBS)


def _holding(name: str, *capabilities: str) -> CallerContext:
    """A human whose one group grants exactly ``capabilities``."""
    group = Group.objects.create(name=f"ai-capset-{name}-grp")
    content_type = ContentType.objects.get_for_model(Capability)
    for capability in capabilities:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability)))
    user = get_user_model().objects.create_user(username=f"ai-capset-{name}", password="x")
    user.groups.add(group)
    return CallerContext(user=user)


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The history tool's body, wrapped so a test can tell whether it ran."""
    calls: list[str] = []
    tool = registry.get_tool(TOOL)

    def body(inputs: dict[str, Any]) -> registry.ToolResult:
        calls.append(inputs["subject"])
        return tool.fn(inputs)

    monkeypatch.setitem(registry._REGISTRY, TOOL, replace(tool, fn=body))
    return calls


def _subject() -> uuid.UUID:
    entity_id = _create("capset", severity_score=1)
    _patch(entity_id, severity_score=2)
    return entity_id


# --- req-tap-ai-tool-capabilities-1 ---------------------------------------------------------------


@pytest.mark.spec("req-tap-ai-tool-capabilities-1")
def test_history_declares_both_and_describe_shows_them() -> None:
    tool = registry.get_tool(TOOL)
    assert tool.capabilities == (caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY)
    assert tool.describe()["capabilities"] == [caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY]


@pytest.mark.spec("req-tap-ai-tool-capabilities-1")
def test_history_alone_neither_lists_nor_runs(ran: list[str]) -> None:
    """A caller holding grid.read_history alone: absent from list, refused before the tool runs."""
    alone = _holding("history-only", caps.READ_HISTORY_CAPABILITY)
    assert TOOL not in [t.name for t in registry.list_tools(alone, listed=None)]
    subject = _subject()
    with pytest.raises(ToolError) as info:
        registry.call(TOOL, {"subject": str(subject)}, caller=alone, adapter="cli", listed=None)
    assert (info.value.code, info.value.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, caps.READ_CAPABILITY)
    assert ran == []


@pytest.mark.spec("req-tap-ai-tool-capabilities-1")
def test_holding_both_lists_and_runs(ran: list[str]) -> None:
    both = _holding("history-both", caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY)
    assert TOOL in [t.name for t in registry.list_tools(both, listed=None)]
    subject = _subject()
    out = registry.call(TOOL, {"subject": str(subject)}, caller=both, adapter="cli", listed=None)
    assert out["subject_id"] == str(subject) and len(out["entries"]) == 2
    assert ran == [str(subject)]


@pytest.mark.spec("req-tap-ai-tool-capabilities-1")
def test_bearer_ceiling_short_of_the_set_is_a_step_up(ran: list[str]) -> None:
    """The human holds both; the token grants grid.read_history only: insufficient_scope naming grid.read."""
    human = _holding("history-bearer", caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY, policy.DELEGATE_CAPABILITY)
    bearer = replace(human, scope_ceiling=frozenset({caps.READ_HISTORY_CAPABILITY}))
    assert TOOL not in [t.name for t in registry.list_tools(bearer, listed=[TOOL])]
    with pytest.raises(ToolError) as info:
        registry.call(TOOL, {"subject": str(uuid.uuid4())}, caller=bearer, adapter="mcp", listed=[TOOL])
    assert (info.value.code, info.value.details["scopes"]) == (ErrorCode.INSUFFICIENT_SCOPE, [caps.READ_CAPABILITY])
    assert ran == []
    covered = replace(human, scope_ceiling=frozenset({caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY}))
    assert TOOL in [t.name for t in registry.list_tools(covered, listed=[TOOL])]


def test_scope_vocabulary_offers_every_declared_capability() -> None:
    """tool_scopes() is the union of the whole sets, so the history tool's grid.read can be granted."""
    offered = tool_scopes()
    assert caps.READ_HISTORY_CAPABILITY in offered and caps.READ_CAPABILITY in offered
    for tool in registry.all_tools():
        assert set(tool.capabilities) <= set(offered), tool.name


def test_a_secondary_only_capability_is_offered_as_a_scope() -> None:
    """#1847 review: a capability that only appears in some tool's also_requires is still a grantable scope."""
    from django.apps import apps

    secondary = "config.manage"  # declared by no registered tool, primary or secondary
    assert secondary not in tool_scopes()
    base = replace(registry.get_tool(TOOL), name="test.capset.secondary", app=None)
    saved = registry._reset_for_tests()
    try:
        registry.register(replace(base, also_requires=(secondary,)), app=apps.get_app_config("tap_ai"))
        assert secondary in tool_scopes()
    finally:
        registry._restore_for_tests(saved)


def test_registration_checks_every_member() -> None:
    from django.apps import apps

    from tap_ai.errors import ToolDeclarationError

    base = replace(registry.get_tool(TOOL), name="test.capset.bad", app=None)
    saved = registry._reset_for_tests()
    try:
        with pytest.raises(ToolDeclarationError, match="unknown capability 'no.such'"):
            registry.register(replace(base, also_requires=("no.such",)), app=apps.get_app_config("tap_ai"))
        with pytest.raises(ToolDeclarationError, match="more than once"):
            registry.register(
                replace(base, also_requires=(caps.READ_HISTORY_CAPABILITY,)), app=apps.get_app_config("tap_ai")
            )
        with pytest.raises(ToolDeclarationError, match="tuple"):
            registry.register(replace(base, also_requires="grid.read"), app=apps.get_app_config("tap_ai"))  # type: ignore[arg-type]
        with pytest.raises(ToolDeclarationError, match="a string"):
            registry.register(replace(base, also_requires=(["grid.read"],)), app=apps.get_app_config("tap_ai"))  # type: ignore[arg-type]
    finally:
        registry._restore_for_tests(saved)


# --- req-tap-ai-tool-capabilities-2 ---------------------------------------------------------------


@pytest.fixture
def everything() -> CallerContext:
    """A human holding every registered capability (superuser grants nothing here, req-tap-auth-policy-5)."""
    return _holding("everything", *(c.name for c in caps.CAPABILITIES))


class _Spy:
    """What ``tap_auth.policy`` grants the call's caller during a call, and the part the tool's own body reached."""

    def __init__(self, caller: CallerContext) -> None:
        self.user_pk = getattr(caller.user, "pk", None)
        self.call: list[str] = []
        self.body: list[str] = []
        self.in_body = False

    def clear(self) -> None:
        self.call.clear()
        self.body.clear()
        # A grant memoized by the last call would hide this one's read-guard checks.
        read_guard._read_grant_memo.set(None)
        read_guard._history_grant_memo.set(None)

    def record(self, context: Any, capability: str) -> None:
        if getattr(getattr(context, "user", None), "pk", None) != self.user_pk:
            return  # a check on another context (the test's own bound actor), not the call's caller
        self.call.append(capability)
        if self.in_body:
            self.body.append(capability)


def _from_read_guard() -> bool:
    return any(frame.filename.endswith("tap_grid/read_guard.py") for frame in traceback.extract_stack())


@pytest.fixture
def authorized(monkeypatch: pytest.MonkeyPatch, everything: CallerContext) -> Iterator[_Spy]:
    """Every capability ``tap_auth.policy`` grants ``everything`` while the spy is installed.

    Two sources, so the record holds what binds and nothing that merely probes:

    - ``policy._evaluate``, the one evaluation ``authorize()`` and ``can()`` share, so a module that imported
      ``authorize`` by name is recorded too. A ``can()`` made by the read guard is left to the second source: its
      statement wrapper asks ``can(grid.read)`` before every statement, eagerly and memoized, though only a read of
      a guarded table depends on the answer.
    - A statement wrapper on every connection, which records what the read guard would require of the statement:
      ``grid.read`` for a read of a guarded table, and ``grid.read`` with ``grid.read_history`` for a history-table
      read on ``search_readonly`` (``tap_grid/read_guard.py``'s two predicates, applied to each statement).

    Each registered tool's body is wrapped too, so the checks its service calls make are told apart from the
    registry's own top-of-call checks (which are the declared set by construction).
    """
    spy = _Spy(everything)
    real = policy._evaluate

    def evaluate(caller_context: Any, capability: str) -> None:
        real(caller_context, capability)
        if not _from_read_guard():
            spy.record(caller_context, capability)

    def statement(execute: Any, sql: Any, params: Any, many: bool, context: dict[str, Any]) -> Any:
        bound = get_caller_context()
        if bound is not None and isinstance(sql, str):
            connection = context["connection"]
            if connection.alias == SEARCH_READONLY and read_guard._history_tables_in(sql):
                spy.record(bound, caps.READ_CAPABILITY)
                spy.record(bound, caps.READ_HISTORY_CAPABILITY)
            if not read_guard._read_guard_bypass.get() and read_guard._is_guarded_read(sql):
                spy.record(bound, caps.READ_CAPABILITY)
        return execute(sql, params, many, context)

    def wrapped(fn: Callable[[dict[str, Any]], registry.ToolResult]) -> Callable[[dict[str, Any]], registry.ToolResult]:
        def body(inputs: dict[str, Any]) -> registry.ToolResult:
            spy.in_body = True
            try:
                return fn(inputs)
            finally:
                spy.in_body = False

        return body

    monkeypatch.setattr(policy, "_evaluate", evaluate)
    for tool in registry.all_tools():
        monkeypatch.setitem(registry._REGISTRY, tool.name, replace(tool, fn=wrapped(tool.fn)))
    with ExitStack() as stack:
        for alias in BOTH_DBS:
            stack.enter_context(connections[alias].execute_wrapper(statement))
        yield spy


def _search_run(mode: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """The input that runs the ``mode`` Search the ``searches`` fixture made."""
    return lambda ctx: {"entity_id": str(ctx["searches"][mode].entity_id)}


# How each registered tool is run. A tool registered without an entry here fails the test, so a new tool cannot
# go unexercised. A tool that dispatches to several implementations has one entry per path (tap#1718, point 3).
_RUNS: dict[str, list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]]] = {
    "grid.query": [("query", lambda ctx: {"query": "MATCH (b:batch) RETURN b.entity_id AS id LIMIT 5"})],
    "grid.query.help": [("whole help", lambda ctx: {})],
    "grid.schema.describe": [("catalog", lambda ctx: {}), ("one type", lambda ctx: {"type": "batch"})],
    "grid.search.list": [("list", lambda ctx: {"text": "ai-test"})],
    "grid.search.describe": [("describe", lambda ctx: {"name": "ai-test greeter"})],
    "grid.search.run": [(f"{mode} Search", _search_run(mode)) for mode in ("gryphon", "orm", "module")],
    "cares.run.inspect": [
        ("by run", lambda ctx: {"run_id": str(ctx["job"])}),
        ("by job", lambda ctx: {"job_id": str(ctx["job"])}),
        ("by run configuration", lambda ctx: {"run_configuration_id": str(ctx["configuration"]), "count": 1}),
    ],
    "plugins.list": [("list", lambda ctx: {})],
    "health.report": [("all probes", lambda ctx: {"selection": "all"})],
    "grid.history.timeline": [("timeline", lambda ctx: {"subject": str(ctx["subject"])})],
    # One run per input shape (req-tap-ai-tool-may-require-4): what a document asks for depends on its content.
    "grid.grift.submit": [
        ("adds by id", lambda ctx: _grift_input(grift_docs._adds())),
        ("deletes", lambda ctx: _grift_input(grift_docs._deletes(str(ctx["grift_target"])))),
        ("ref node", lambda ctx: _grift_input(grift_docs._batch_container(grift_docs._batch_entity_id(), nodes=[grift_docs._importable_ref_node()]))),
    ],
    "grid.grift.validate": [("adds by id", lambda ctx: _grift_input(grift_docs._adds()))],
}


def _grift_input(container: dict[str, Any]) -> dict[str, Any]:
    return {"document": grift_docs._minimal_doc([container]), "dangling_edge_mode": "strict"}


def _grift_target(caller: CallerContext) -> str:
    """A live node for the submit tool's ``deletes`` run to end."""
    node_id = grift_docs._node_entity_id()
    registry.call(
        "grid.grift.submit",
        _grift_input(grift_docs._adds(node_id=node_id)),
        caller=caller,
        adapter="cli",
        listed=None,
    )
    return node_id


@pytest.mark.spec("req-tap-ai-tool-capabilities-2")
@pytest.mark.spec("req-tap-ai-tool-may-require-4")
def test_no_capability_outside_the_declared_set(
    everything: CallerContext,
    searches: dict[str, Search],  # noqa: F811 - the imported fixture
    minted_types: Any,  # noqa: F811 - the imported fixture
    authorized: _Spy,
    run_configuration_id: uuid.UUID,  # noqa: F811 - the imported fixture
) -> None:
    job = closed_job(1, configuration=run_configuration_id)
    mint(job.entity_id, "capset-minted")
    context = {
        "searches": searches,
        "job": job.entity_id,
        "configuration": run_configuration_id,
        "subject": _subject(),
        "grift_target": _grift_target(everything),
    }
    assert sorted(_RUNS) == sorted(t.name for t in registry.all_tools()), "every registered tool needs a run here"
    reached: dict[str, set[str]] = {}
    for tool in registry.all_tools():
        for path, inputs in _RUNS[tool.name]:
            authorized.clear()
            registry.call(tool.name, inputs(context), caller=everything, adapter="cli", listed=None)
            outside = sorted(set(authorized.call) - set(tool.capabilities))
            assert not outside, f"{tool.name} ({path}) authorized {outside} outside its set {tool.capabilities}"
            reached.setdefault(tool.name, set()).update(authorized.body)
    # Not vacuous: the history tool's body reaches its second capability, the one the declared set adds.
    assert reached[TOOL] == {caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY}
    print({name: sorted(found) for name, found in sorted(reached.items())})  # the evidence, under -s


def test_positional_optional_fields_keep_their_meaning() -> None:
    """#1847 review: also_requires is the last field, so a plugin passing over_bound_remedy by position still works."""
    t = registry.get_tool(TOOL)
    positional = registry.Tool(
        t.name, t.description, t.input_schema, t.output_schema, t.capability, t.tool_class, t.fn, "narrow it"
    )
    assert positional.over_bound_remedy == "narrow it" and positional.also_requires == ()
