"""GRIFT submission as agent tools, and the three importer entries they rest on.

Covers req-grid-import-grift-required-capabilities, -preflight-only, -permission-denied and -agent-tools. The
tools are called through ``tap_ai.registry.call``, the layer every adapter calls, as a human whose one group
grants exactly the capabilities named; a bearer caller is that human's context with a scope ceiling.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext

from tap_ai import registry
from tap_ai.errors import ErrorCode, ToolError
from tap_auth import capabilities as caps
from tap_auth import policy
from tap_auth.errors import AuthzError, ScopeDenied
from tap_auth.models import Capability
from tap_grid import agent_tools
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
from tap_grid.grift import grift_import, grift_preflight, grift_required_capabilities
from tap_grid.models import Batch, Entity
from tap_grid.tests.test_grift import (
    _batch_container,
    _batch_entity_id,
    _character_node,
    _container_with_removals,
    _minimal_doc,
    _node_entity_id,
    _remove_target,
)

pytestmark = pytest.mark.django_db

# Re-exported: the registry and OAuth test modules build their documents from these.
__all__ = [
    "_adds",
    "_batch_container",
    "_batch_entity_id",
    "_deletes",
    "_minimal_doc",
    "_node_entity_id",
    "_importable_ref_node",
    "_ref_node",
]

SUBMIT = agent_tools.SUBMIT_NAME
VALIDATE = agent_tools.VALIDATE_NAME
IMPORT = caps.IMPORT_GRIFT_CAPABILITY
READ = caps.READ_CAPABILITY
DELETE = caps.DELETE_CAPABILITY
WRITE = caps.WRITE_CAPABILITY
PURGE = caps.PURGE_CAPABILITY
DELEGATE = policy.DELEGATE_CAPABILITY
NODE_TYPE = "grid_fixtures__constrained_source"
# What every import asks of its actor: the admitting capability, and the read and write backstops.
BASE = (IMPORT, READ, WRITE)


def _holding(name: str, *capabilities: str) -> CallerContext:
    """A human whose one group grants exactly ``capabilities``."""
    group = Group.objects.create(name=f"grift-agent-{name}-grp")
    content_type = ContentType.objects.get_for_model(Capability)
    for capability in capabilities:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability)))
    user = get_user_model().objects.create_user(username=f"grift-agent-{name}", password="x")
    user.groups.add(group)
    return CallerContext(user=user)


def _bearer(caller: CallerContext, *scopes: str) -> CallerContext:
    return replace(caller, scope_ceiling=frozenset(scopes))


@contextmanager
def _bound(caller: CallerContext) -> Iterator[None]:
    """Bind ``caller``, ceiling included, as the active context, as the request middleware does."""
    previous = get_caller_context()
    set_caller_context(caller)
    try:
        yield
    finally:
        set_caller_context(previous)


def _call(name: str, document: dict[str, Any], caller: CallerContext, **extra: Any) -> dict[str, Any]:
    bearer = caller.scope_ceiling is not None
    return registry.call(
        name,
        {"document": document, "dangling_edge_mode": "strict", **extra},
        caller=caller,
        adapter="mcp" if bearer else "cli",
        listed=[SUBMIT, VALIDATE] if bearer else None,
    )


def _adds(batch_id: str | None = None, node_id: str | None = None) -> dict[str, Any]:
    """One batch container that only upserts one node by entity id."""
    return _batch_container(batch_id or _batch_entity_id(), nodes=[_character_node(node_id or _node_entity_id())])


def _deletes(node_id: str, batch_id: str | None = None) -> dict[str, Any]:
    """One batch container whose only content is a ``deletes`` target."""
    section = {
        "on_missing": "error",
        "on_tombstoned": "ignore",
        "edges": [],
        "nodes": [_remove_target(node_id, NODE_TYPE, "retired")],
    }
    return _container_with_removals(batch_id or _batch_entity_id(), deletes=section)


@pytest.fixture
def seeded() -> str:
    """A live node on the grid, imported by an actor who may; returns its entity id."""
    node_id = _node_entity_id()
    with _bound(_holding("seeder", *BASE)):
        assert grift_import(_minimal_doc([_adds(node_id=node_id)])).success
    return node_id


def _live(node_id: str) -> bool:
    return Entity.objects.filter(pk=uuid.UUID(node_id), deleted_at__isnull=True).exists()


def _batch_exists(batch_id: str) -> bool:
    return Batch.objects.filter(entity_id=uuid.UUID(batch_id)).exists()


# --- req-grid-import-grift-required-capabilities -------------------------------------------------


def _ref_node() -> dict[str, Any]:
    node = _character_node(_node_entity_id())
    node["entity"] = {"ref": "frodo", "entity_type": NODE_TYPE, "name": "Frodo", "dimensions": {}}
    return node


def _importable_ref_node() -> dict[str, Any]:
    """A node named by ref of a type that declares a natural key, so the import resolves it and succeeds."""
    return {
        "entity": {"ref": "agent-panel", "entity_type": "panel", "name": "Panel", "dimensions": {"tap.graph": "web"}},
        "node": {"name": "Panel", "slug": "p-agent-panel", "description": "", "view": "tap_web/panel_error.html"},
    }


def _retired_node() -> dict[str, Any]:
    node = _character_node(_node_entity_id())
    node["retirement"] = {"retired_at": "2026-01-01T00:00:00Z", "batch_id": None, "reason": "test", "metadata": {}}
    return node


def _purging() -> dict[str, Any]:
    section = {"on_missing": "ignore", "edges": [], "nodes": [_remove_target(_node_entity_id(), NODE_TYPE)]}
    return _container_with_removals(_batch_entity_id(), purges=section)


def _identity_removal() -> dict[str, Any]:
    target = {
        "edge_type": "SCHEMA_LINK__grid_fixtures",
        "from": {"entity_id": _node_entity_id()},
        "to": {"entity_id": _node_entity_id()},
        "reason": "test",
    }
    section = {"on_missing": "ignore", "on_tombstoned": "ignore", "edges": [target], "nodes": []}
    return _container_with_removals(_batch_entity_id(), deletes=section)


def _authority_claim() -> dict[str, Any]:
    container = _adds()
    container["edge_cases"] = {"authority": [{"edge_type": "X", "anchor": {}, "direction": "out", "read": "complete"}]}
    return container


def _key_endpoint() -> dict[str, Any]:
    edge = {
        "entity": {"entity_id": _node_entity_id(), "entity_type": "edge", "dimensions": {}},
        "edge": {
            "from_entity_id": _node_entity_id(),
            "to_key": {"entity_type": NODE_TYPE, "key": {"name": "Frodo"}},
            "edge_type": "SCHEMA_LINK__grid_fixtures",
            "properties": {},
        },
    }
    return _batch_container(_batch_entity_id(), edges=[edge])


@pytest.mark.spec("req-grid-import-grift-required-capabilities-1")
@pytest.mark.parametrize(
    ("container", "expected"),
    [
        (_adds, set()),
        (lambda: _batch_container(_batch_entity_id(), nodes=[_ref_node()]), {READ}),
        (_key_endpoint, {READ}),
        (_identity_removal, {READ, DELETE}),
        (lambda: _deletes(_node_entity_id()), {DELETE}),
        (lambda: _batch_container(_batch_entity_id(), nodes=[_retired_node()]), {DELETE}),
        (_purging, {PURGE}),
        (_authority_claim, {READ}),
    ],
    ids=["adds-by-id", "ref-node", "key-endpoint", "identity-removal", "deletes", "retirement", "purges", "authority"],
)
def test_the_function_names_what_the_document_asks_for(container: Any, expected: set[str]) -> None:
    """The answer is read from declared content alone, so these documents need not be importable."""
    from tap_grid.grift.importer import _batch_required_capabilities

    assert _batch_required_capabilities(container()) == expected


@pytest.mark.spec("req-grid-import-grift-required-capabilities-1")
def test_a_whole_document_is_the_union_of_its_batches() -> None:
    answer = grift_required_capabilities(_minimal_doc([_adds(), _deletes(_node_entity_id())]))
    assert answer.issues == [] and answer.capabilities == {READ, WRITE, DELETE}
    # Every import asks for grid.read and grid.write, so a document that only adds by id names exactly those.
    assert grift_required_capabilities(_minimal_doc([_adds()])).capabilities == {READ, WRITE}


def test_a_document_that_cannot_be_read_has_no_answer() -> None:
    answer = grift_required_capabilities({"metadata": {}, "batches": "nope"})
    assert answer.capabilities == frozenset()
    assert answer.issues, "the preflight issues are reported instead"
    assert grift_required_capabilities("{not json").issues[0].phase == "parse"


@pytest.mark.spec("req-grid-import-grift-required-capabilities-3")
def test_the_function_runs_no_query() -> None:
    document = _minimal_doc(
        [_adds(), _deletes(_node_entity_id()), _batch_container(_batch_entity_id(), nodes=[_ref_node()])]
    )
    with CaptureQueriesContext(connection) as queries:
        grift_required_capabilities(document)
    assert len(queries) == 0, [q["sql"] for q in queries]


@pytest.mark.spec("req-grid-import-grift-required-capabilities-2")
@pytest.mark.parametrize("shape", ["adds", "deletes", "ref-node", "retirement", "purge"])
def test_the_importer_asks_for_nothing_the_function_omits(
    shape: str, seeded: str, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Import each shape as an actor holding everything and record what ``tap_auth.policy`` is asked.

    Each import must succeed, so the recording covers the whole path and not an early failure.
    """
    settings.DEBUG = True  # a purge executes only where DEBUG is true
    purge = {"on_missing": "error", "edges": [], "nodes": [_remove_target(seeded, NODE_TYPE)]}
    containers = {
        "adds": _adds,
        "deletes": lambda: _deletes(seeded),
        "ref-node": lambda: _batch_container(_batch_entity_id(), nodes=[_importable_ref_node()]),
        "retirement": lambda: _batch_container(_batch_entity_id(), nodes=[_retired_node()]),
        "purge": lambda: _container_with_removals(_batch_entity_id(), purges=purge),
    }
    expected_beyond_base = {"deletes": {DELETE}, "retirement": {DELETE}, "purge": {PURGE}}.get(shape, set())
    container: dict[str, Any] = containers[shape]()  # type: ignore[no-untyped-call]
    document = _minimal_doc([container])
    everything = _holding(f"all-{shape}", *(c.name for c in caps.CAPABILITIES))
    asked: set[str] = set()
    actor_pk = everything.user.pk if everything.user is not None else None
    real = policy._evaluate

    def recording(context: Any, capability: str) -> None:
        # The one evaluation authorize() and can() share, so the backstops' can() checks are recorded too.
        if getattr(getattr(context, "user", None), "pk", None) == actor_pk:
            asked.add(capability)
        real(context, capability)

    monkeypatch.setattr(policy, "_evaluate", recording)
    answer = grift_required_capabilities(document)
    with _bound(everything):
        result = grift_import(document)
    assert result.success, result.errors
    assert IMPORT in asked, "not vacuous: the import's own gate was recorded"
    assert expected_beyond_base <= asked, f"{shape}: the import never reached the check this shape is here for"
    outside = asked - {IMPORT} - answer.capabilities
    assert not outside, f"{shape}: the import authorized {sorted(outside)}, which the function did not name"


# --- req-grid-import-grift-preflight-only --------------------------------------------------------


def _dangling() -> dict[str, Any]:
    edge = {
        "entity": {"entity_id": _node_entity_id(), "entity_type": "edge", "dimensions": {}},
        "edge": {
            "from_entity_id": _node_entity_id(),
            "to_entity_id": _node_entity_id(),
            "edge_type": "SCHEMA_LINK__grid_fixtures",
            "properties": {},
        },
    }
    return _batch_container(_batch_entity_id(), edges=[edge])


@pytest.mark.spec("req-grid-import-grift-preflight-only-1")
def test_the_preflight_reports_what_an_import_reports() -> None:
    document = _minimal_doc([_dangling()])
    with _bound(_holding("pre-1", *BASE)):
        report = grift_preflight(document, dangling_edge_mode="strict")
        imported = grift_import(document, dangling_edge_mode="strict")
    assert not report.ok and report.errors
    assert [(i.code, i.phase, i.path) for i in report.errors] == [(i.code, i.phase, i.path) for i in imported.errors]
    assert {i.phase for i in report.errors} <= {"parse", "schema", "validation", "preflight"}
    assert report.in_transaction_checks_run is False


@pytest.mark.spec("req-grid-import-grift-preflight-only-2")
def test_the_preflight_writes_nothing() -> None:
    batch_id, node_id = _batch_entity_id(), _node_entity_id()
    before = (Batch.objects.count(), Entity.objects.count())
    with _bound(_holding("pre-2", *BASE)):
        report = grift_preflight(_minimal_doc([_adds(batch_id, node_id)]), dangling_edge_mode="strict")
    assert report.ok and report.errors == []
    assert (Batch.objects.count(), Entity.objects.count()) == before
    assert not _batch_exists(batch_id)


def test_a_tokens_ceiling_reaches_both_entries() -> None:
    """The entries build their own context from the actor; it inherits the bearer ceiling of the same user."""
    human = _holding("ceiling", *BASE, DELEGATE)
    document = _minimal_doc([_adds()])
    with _bound(_bearer(human, READ)):  # the human holds grid.import_grift; the token does not
        with pytest.raises(ScopeDenied):
            grift_preflight(document, dangling_edge_mode="strict")
        with pytest.raises(ScopeDenied):
            grift_import(document)
    with _bound(_bearer(human, *BASE)):
        assert grift_preflight(document, dangling_edge_mode="strict").ok


@pytest.mark.spec("req-grid-import-grift-preflight-only-3")
def test_the_preflight_requires_the_import_capability() -> None:
    with _bound(_holding("pre-3", READ)), pytest.raises(AuthzError):
        grift_preflight(_minimal_doc([_adds()]), dangling_edge_mode="strict")


# --- req-grid-import-grift-permission-denied -----------------------------------------------------


@pytest.mark.spec("req-grid-import-grift-permission-denied-1")
@pytest.mark.spec("req-grid-import-grift-permission-denied-2")
def test_a_refused_capability_is_one_typed_issue_and_the_batch_rolls_back(seeded: str) -> None:
    batch_id = _batch_entity_id()
    with _bound(_holding("denied", *BASE)):
        result = grift_import(_minimal_doc([_deletes(seeded, batch_id)]))
    denied = [i for i in result.errors if i.code == "permission_denied"]
    assert len(denied) == 1, result.errors
    assert denied[0].capability == DELETE and denied[0].phase == "execution"
    assert denied[0].batch_entity_id == batch_id
    assert not any(i.code == "execution_failed" for i in result.errors)
    # The outcome is what it was under execution_failed.
    assert not result.success
    assert _live(seeded), "the target was not tombstoned"
    assert not _batch_exists(batch_id)


@pytest.mark.spec("req-grid-import-grift-permission-denied-3")
def test_the_kind_of_refusal_is_carried(seeded: str) -> None:
    without = _holding("kind-capability", *BASE)
    with _bound(without):
        lacking = grift_import(_minimal_doc([_deletes(seeded)]))
    holder = _holding("kind-scope", *BASE, DELETE, DELEGATE)
    with _bound(_bearer(holder, *BASE)):
        capped = grift_import(_minimal_doc([_deletes(seeded)]))
    (by_capability,) = [i for i in lacking.errors if i.code == "permission_denied"]
    (by_scope,) = [i for i in capped.errors if i.code == "permission_denied"]
    assert (by_capability.capability, by_capability.refusal_kind) == (DELETE, "capability")
    assert (by_scope.capability, by_scope.refusal_kind) == (DELETE, "scope")
    assert _live(seeded)


def test_other_issues_carry_neither_field() -> None:
    with _bound(_holding("other", *BASE)):
        result = grift_import(_minimal_doc([_dangling()]))
    assert result.errors and all(i.capability is None and i.refusal_kind is None for i in result.errors)
    # On the wire both keys are there with no value: a caller tests the value, not the key's presence.
    answer = _call(VALIDATE, _minimal_doc([_dangling()]), _holding("other-wire", *BASE))
    issues = answer["errors"] + answer["warnings"]
    assert issues and all(i["capability"] is None and i["refusal_kind"] is None for i in issues)


# --- req-grid-import-grift-agent-tools -----------------------------------------------------------


def test_the_declarations() -> None:
    submit, validate = registry.get_tool(SUBMIT), registry.get_tool(VALIDATE)
    assert (submit.tool_class.value, validate.tool_class.value) == ("write", "read")
    assert submit.capability == validate.capability == IMPORT
    assert submit.also_requires == (READ, WRITE) and submit.may_require == (DELETE, PURGE)
    assert validate.also_requires == (READ,) and validate.may_require == ()
    assert submit.app == validate.app == "tap_grid"


@pytest.mark.spec("req-grid-import-grift-agent-tools-1")
def test_submit_imports_as_the_caller() -> None:
    caller = _holding("submit-1", *BASE)
    batch_id = _batch_entity_id()
    output = _call(SUBMIT, _minimal_doc([_adds(batch_id)]), caller)
    assert output["success"] is True
    assert [(b["batch_entity_id"], b["landed"]) for b in output["imported_batches"]] == [(batch_id, True)]
    assert Batch.objects.get(entity_id=uuid.UUID(batch_id)).actor == caller.user


@pytest.mark.spec("req-tap-ai-write-tools-2")
def test_a_bearer_callers_batch_is_written_as_the_tokens_human() -> None:
    human = _holding("submit-bearer", *BASE, DELEGATE)
    batch_id = _batch_entity_id()
    _call(SUBMIT, _minimal_doc([_adds(batch_id)]), _bearer(human, *BASE))
    assert Batch.objects.get(entity_id=uuid.UUID(batch_id)).actor == human.user


@pytest.mark.spec("req-grid-import-grift-agent-tools-2")
def test_a_document_the_caller_may_not_import_is_refused_whole(seeded: str) -> None:
    first, second = _batch_entity_id(), _batch_entity_id()
    document = _minimal_doc([_adds(first), _deletes(seeded, second)])
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, document, _holding("submit-2", *BASE))
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == DELETE
    assert not _batch_exists(first) and not _batch_exists(second)
    assert _live(seeded)


@pytest.mark.spec("req-tap-auth-oauth-scopes-14")
def test_a_token_granted_the_scope_for_one_tool_reaches_the_other() -> None:
    """Both tools are admitted by grid.import_grift: a scope is a capability, not a tool."""
    caller = _bearer(_holding("both", *BASE, DELEGATE), *BASE)
    assert {t.name for t in registry.list_tools(caller, listed=[SUBMIT, VALIDATE])} == {SUBMIT, VALIDATE}
    document = _minimal_doc([_adds()])
    assert _call(VALIDATE, document, caller)["ok"] is True
    assert _call(SUBMIT, document, caller)["success"] is True


@pytest.mark.spec("req-tap-auth-oauth-scopes-14")
def test_a_token_granted_for_validation_does_not_reach_submission() -> None:
    """The admitting scope is shared; the required sets are not. Import and read validate, and do not submit."""
    caller = _bearer(_holding("validate-only", *BASE, DELEGATE), IMPORT, READ)
    document = _minimal_doc([_adds()])
    assert _call(VALIDATE, document, caller)["ok"] is True
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, document, caller)
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert refused.value.details["scopes"] == [WRITE]


@pytest.mark.spec("req-grid-import-grift-agent-tools-2")
def test_a_document_with_no_answer_never_reaches_the_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule 5: when the capability check has no answer, the import is not started."""

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the import was started without the whole-document check")

    monkeypatch.setattr("tap_grid.grift.grift_import", never)
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, {"metadata": {}, "batches": "nope"}, _holding("unreadable", *BASE))
    assert refused.value.code is ErrorCode.INVALID_INPUT
    assert refused.value.details["issues"], "the issues that left it without an answer are returned"


@pytest.mark.spec("req-tap-auth-oauth-scopes-12")
def test_a_token_lacking_the_scope_stays_refused() -> None:
    """A token whose scopes predate the write tool (read scopes only) is refused it, as a step-up."""
    caller = _bearer(_holding("old-token", *BASE, DELEGATE), READ)
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, _minimal_doc([_adds()]), caller)
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert refused.value.details["scopes"] == sorted([IMPORT, WRITE])


@pytest.mark.spec("req-grid-import-grift-agent-tools-3")
def test_a_tokens_scopes_cap_the_submission(seeded: str) -> None:
    human = _holding("submit-3", *BASE, DELETE, DELEGATE)
    first, second = _batch_entity_id(), _batch_entity_id()
    document = _minimal_doc([_adds(first), _deletes(seeded, second)])
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, document, _bearer(human, *BASE))
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert refused.value.details["scopes"] == [DELETE]
    assert not _batch_exists(first) and not _batch_exists(second) and _live(seeded)
    # A ceiling that omits the admitting capability refuses the tool before it runs.
    with pytest.raises(ToolError) as before:
        _call(SUBMIT, document, _bearer(human, READ, WRITE, DELETE))
    assert before.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert before.value.details["scopes"] == [IMPORT]
    assert not _batch_exists(first)


@pytest.mark.spec("req-grid-import-grift-agent-tools-4")
@pytest.mark.spec("req-tap-ai-tool-may-require-1")
def test_an_add_only_document_needs_no_delete() -> None:
    caller = _holding("submit-4", *BASE)  # no grid.delete, no grid.purge
    assert SUBMIT in [t.name for t in registry.list_tools(caller, listed=None)]
    assert _call(SUBMIT, _minimal_doc([_adds()]), caller)["success"] is True


@pytest.mark.spec("req-grid-import-grift-agent-tools-5")
@pytest.mark.spec("req-tap-ai-write-tools-6")
def test_a_failed_second_batch_is_reported_and_the_first_stays() -> None:
    first, second = _batch_entity_id(), _batch_entity_id()
    missing = _deletes(_node_entity_id(), second)  # its target does not exist: fails in its transaction
    output = _call(SUBMIT, _minimal_doc([_adds(first), missing]), _holding("submit-5", *BASE, DELETE))
    assert output["success"] is False
    landed = {b["batch_entity_id"]: b["landed"] for b in output["imported_batches"]}
    assert landed == {first: True, second: False}
    assert any(e["batch_entity_id"] == second for e in output["errors"])
    assert _batch_exists(first) and not _batch_exists(second)


def _without_precheck(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the pre-check find nothing, so a refusal can only come from inside a batch."""
    from tap_grid.grift import importer

    empty = importer.GriftRequiredCapabilities(frozenset(), [])
    monkeypatch.setattr("tap_grid.grift.grift_required_capabilities", lambda document: empty)


@pytest.mark.spec("req-grid-import-grift-agent-tools-9")
def test_a_late_refusal_after_a_landed_batch_is_a_result(seeded: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _without_precheck(monkeypatch)
    caller = _holding("submit-9", *BASE)
    first, second = _batch_entity_id(), _batch_entity_id()
    output = _call(SUBMIT, _minimal_doc([_adds(first), _deletes(seeded, second)]), caller)
    assert output["success"] is False
    assert {b["batch_entity_id"]: b["landed"] for b in output["imported_batches"]} == {first: True, second: False}
    (denied,) = [e for e in output["errors"] if e["code"] == "permission_denied"]
    assert (denied["capability"], denied["refusal_kind"]) == (DELETE, "capability")
    assert _batch_exists(first) and _live(seeded)
    # With one batch nothing landed, so the tool raises the pre-check's own refusal.
    only = _batch_entity_id()
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, _minimal_doc([_deletes(seeded, only)]), caller)
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED and refused.value.details["capability"] == DELETE
    assert not _batch_exists(only) and _live(seeded)


@pytest.mark.spec("req-grid-import-grift-agent-tools-10")
def test_an_undeclared_capability_after_a_landed_batch_is_reported_not_offered(
    seeded: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_precheck(monkeypatch)
    narrowed = replace(registry.get_tool(SUBMIT), may_require=(PURGE,))
    monkeypatch.setitem(registry._REGISTRY, SUBMIT, narrowed)
    monkeypatch.setattr(agent_tools, "SUBMIT", narrowed)
    human = _holding("submit-10", *BASE, DELETE, DELEGATE)
    caller = _bearer(human, *BASE)
    first, second = _batch_entity_id(), _batch_entity_id()
    output = _call(SUBMIT, _minimal_doc([_adds(first), _deletes(seeded, second)]), caller)
    assert output["success"] is False and _batch_exists(first)
    (denied,) = [e for e in output["errors"] if e["code"] == "permission_denied"]
    assert (denied["capability"], denied["refusal_kind"]) == (DELETE, "scope")
    # One batch, nothing landed: a declaration defect, never a step-up to a scope the tool does not declare.
    with pytest.raises(ToolError) as refused:
        _call(SUBMIT, _minimal_doc([_deletes(seeded)]), caller)
    assert refused.value.code is ErrorCode.EXECUTION_FAILED
    assert refused.value.details["undeclared_capability"] == DELETE
    assert "scopes" not in refused.value.details
    assert _live(seeded)


@pytest.mark.spec("req-grid-import-grift-agent-tools-6")
def test_validate_writes_nothing() -> None:
    caller = _holding("validate-6", *BASE)
    batch_id = _batch_entity_id()
    before = (Batch.objects.count(), Entity.objects.count())
    clean = _call(VALIDATE, _minimal_doc([_adds(batch_id)]), caller)
    assert clean["ok"] is True and clean["errors"] == [] and clean["in_transaction_checks_run"] is False
    assert (Batch.objects.count(), Entity.objects.count()) == before
    broken = _call(VALIDATE, _minimal_doc([_dangling()]), caller)
    assert broken["ok"] is False and broken["errors"]
    assert (Batch.objects.count(), Entity.objects.count()) == before


@pytest.mark.spec("req-grid-import-grift-agent-tools-7")
@pytest.mark.parametrize("knob", ["force_batches", "sweep_strict", "purge"])
@pytest.mark.parametrize("name", [SUBMIT, VALIDATE])
def test_the_reimport_knobs_are_not_inputs(name: str, knob: str) -> None:
    with pytest.raises(ToolError) as refused:
        _call(name, _minimal_doc([_adds()]), _holding(f"knob-{knob}-{name[-6:]}", *BASE), **{knob: True})
    assert refused.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.spec("req-grid-import-grift-agent-tools-8")
def test_a_purge_is_refused_outside_debug(settings: Any) -> None:
    settings.DEBUG = False
    everything = _holding("purge-8", *(c.name for c in caps.CAPABILITIES))
    document = _minimal_doc([_purging()])
    before = Batch.objects.count()
    output = _call(SUBMIT, document, everything)
    assert output["success"] is False
    assert "grift_purge_refused_production" in [e["code"] for e in output["errors"]]
    assert Batch.objects.count() == before
