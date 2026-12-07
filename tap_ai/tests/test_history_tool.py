"""``grid.history.timeline`` through the registry and the CLI (req-tap-ai-history).

The rows use the neutral grid_fixtures ``PgNode`` that ``tap_grid/tests/test_history_timeline.py`` uses,
written through the service layer. ``timeline()`` reads on the ``search_readonly`` connection, so these
tests commit their writes (``transaction=True``) for that connection to see them.
"""

from __future__ import annotations

import io
import json
import logging
import uuid
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command

from tap_ai import audit, bounds, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_auth import capabilities as caps
from tap_auth.models import Capability
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
from tap_grid.history import timeline
from tap_grid.services import delete_node, purge_node
from tap_grid.tests.test_history_scope import untracked_model  # noqa: F401 - a fixture, used by name
from tap_grid.tests.test_history_timeline import BOTH_DBS, NODE, _create, _patch

TOOL = "grid.history.timeline"
# A value stored on the subject that no refusal may carry back (req-tap-ai-history-4).
STORED_MARKER = "stored-value-4b1e9c"

pytestmark = pytest.mark.django_db(transaction=True, databases=BOTH_DBS)


@pytest.fixture
def viewer() -> CallerContext:
    """The human read role, which holds grid.read and grid.read_history."""
    user = get_user_model().objects.create_user(username="ai-history-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return CallerContext(user=user)


@pytest.fixture
def reader() -> CallerContext:
    """A user holding grid.read and nothing else: no history."""
    group = Group.objects.create(name="ai-history-reader-grp")
    content_type = ContentType.objects.get_for_model(Capability)
    codename = caps.codename_for(caps.READ_CAPABILITY)
    group.permissions.add(Permission.objects.get(content_type=content_type, codename=codename))
    user = get_user_model().objects.create_user(username="ai-history-reader", password="x")
    user.groups.add(group)
    return CallerContext(user=user)


def _call(inputs: dict[str, Any], caller: CallerContext) -> dict[str, Any]:
    return registry.call(TOOL, inputs, caller=caller, adapter="cli", listed=None)


def _refusal(inputs: dict[str, Any], caller: CallerContext) -> ToolError:
    with pytest.raises(ToolError) as info:
        _call(inputs, caller)
    return info.value


def _expected(caller: CallerContext, subject: uuid.UUID, fields: list[str] | None = None) -> dict[str, Any]:
    """``timeline()`` for ``caller``, as the tool's JSON: the datetimes as ISO 8601, nothing else changed."""
    saved = get_caller_context()
    set_caller_context(caller)
    try:
        result = timeline(subject, fields=fields)
    finally:
        set_caller_context(saved)

    def iso(value: Any) -> Any:
        return value.isoformat() if value is not None else None

    entries = [
        {**row, **{k: iso(row[k]) for k in ("recorded_at", "event_start", "event_end")}} for row in result.rows()
    ]
    return {
        "subject_id": result.subject_id,
        "entity_type": result.entity_type,
        "recorded_versions": result.recorded_versions,
        "expected_versions": result.expected_versions,
        "complete": result.complete,
        "entries": entries,
    }


def _subject() -> uuid.UUID:
    """A node created, changed twice and retired: four versions."""
    entity_id = _create("historied", severity_score=1, description=STORED_MARKER)
    _patch(entity_id, severity_score=2)
    _patch(entity_id, description=f"{STORED_MARKER} later")
    assert delete_node(entity_id, reason="scope_withdrawn").success
    return entity_id


@pytest.mark.spec("req-tap-ai-history-2")
def test_viewer_gets_the_same_timeline_as_the_service(viewer: CallerContext) -> None:
    entity_id = _subject()
    out = _call({"subject": str(entity_id)}, viewer)
    assert out == _expected(viewer, entity_id)
    assert [e["change"] for e in out["entries"]] == ["created", "changed", "changed", "retired"]
    assert [e["version"] for e in out["entries"]] == [1, 2, 3, 4]
    assert (out["entity_type"], out["complete"]) == (NODE, True)
    assert all(isinstance(e["recorded_at"], str) for e in out["entries"])
    json.loads(registry.encode(out))  # strict JSON, no NaN


@pytest.mark.spec("req-tap-ai-history-2")
def test_through_the_cli(viewer: CallerContext) -> None:
    entity_id = _subject()
    selector = json.dumps({"subject": str(entity_id)})
    out = io.StringIO()
    call_command(
        "agent_tools",
        "--user-id",
        str(viewer.user.pk),  # type: ignore[union-attr]  # the fixture always binds a user
        "call",
        TOOL,
        "--input",
        selector,
        stdout=out,
    )
    assert json.loads(out.getvalue()) == _expected(viewer, entity_id)


@pytest.mark.spec("req-tap-ai-history-1")
@pytest.mark.spec("req-tap-ai-registry-3")
def test_listed_only_under_the_history_capability(viewer: CallerContext, reader: CallerContext) -> None:
    assert registry.get_tool(TOOL).capability == caps.READ_HISTORY_CAPABILITY
    assert TOOL in [t.name for t in registry.list_tools(viewer, listed=None)]
    listed = [t.name for t in registry.list_tools(reader, listed=None)]
    assert TOOL not in listed and "grid.query" in listed
    entity_id = _create("guarded")
    err = _refusal({"subject": str(entity_id)}, reader)
    assert (err.code, err.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, caps.READ_HISTORY_CAPABILITY)


@pytest.mark.spec("req-tap-ai-history-3")
def test_field_filter(viewer: CallerContext) -> None:
    entity_id = _subject()
    out = _call({"subject": str(entity_id), "fields": ["severity_score"]}, viewer)
    assert out == _expected(viewer, entity_id, ["severity_score"])
    assert [e["version"] for e in out["entries"]] == [1, 2, 4]


@pytest.mark.spec("req-tap-ai-history-4")
def test_unknown_purged_and_malformed_ids(viewer: CallerContext, settings: Any) -> None:
    missing = uuid.uuid4()
    err = _refusal({"subject": str(missing)}, viewer)
    assert err.code is ErrorCode.NOT_FOUND and str(missing) in err.message

    entity_id = _create("purged", description=STORED_MARKER)
    settings.DEBUG = True  # purge is a development verb (req-grid-service-purge)
    assert purge_node(entity_id, reason="test_purge").success
    err = _refusal({"subject": str(entity_id)}, viewer)
    assert err.code is ErrorCode.NOT_FOUND and STORED_MARKER not in json.dumps(err.as_dict())

    err = _refusal({"subject": "not-a-uuid"}, viewer)
    assert (err.code, err.details["path"]) == (ErrorCode.INVALID_INPUT, ["subject"])


@pytest.mark.spec("req-tap-ai-history-4")
def test_untracked_type(
    viewer: CallerContext, untracked_model: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A subject whose type declares TRACK_HISTORY = False: the tool says so, as invalid_input."""
    from tap_grid import registry as grid_registry

    entity_id = _create("untracked", description=STORED_MARKER)
    real = grid_registry.get_model_class
    monkeypatch.setattr(grid_registry, "get_model_class", lambda slug: untracked_model if slug == NODE else real(slug))
    err = _refusal({"subject": str(entity_id)}, viewer)
    assert err.code is ErrorCode.INVALID_INPUT
    assert "does not track history" in err.message
    assert err.details["entity_type"] == untracked_model.ENTITY_TYPE
    assert STORED_MARKER not in json.dumps(err.as_dict())


@pytest.mark.spec("req-tap-ai-history-4")
def test_unknown_field_is_named(viewer: CallerContext) -> None:
    entity_id = _subject()
    err = _refusal({"subject": str(entity_id), "fields": ["severity_score", "no_such_field"]}, viewer)
    assert err.code is ErrorCode.INVALID_INPUT
    assert "no_such_field" in err.message and "severity_score" not in err.message
    assert STORED_MARKER not in json.dumps(err.as_dict())


@pytest.mark.spec("req-tap-ai-history-4")
def test_service_denial_maps_to_capability_denied(viewer: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """timeline()'s own PermissionDenied (a caller that lost grid.read) comes back as capability_denied."""
    from tap_auth import policy

    entity_id = _create("lost-read")
    real = policy.can
    original_authorize = policy.authorize

    def without_read(caller: Any, capability: str, **kwargs: Any) -> Any:
        if capability == caps.READ_CAPABILITY and kwargs.get("operation") == "history timeline":
            from tap_auth.errors import CapabilityDenied

            raise CapabilityDenied(capability)
        return original_authorize(caller, capability, **kwargs)

    monkeypatch.setattr(policy, "authorize", without_read)
    monkeypatch.setattr(policy, "can", lambda caller, cap: cap != caps.READ_CAPABILITY and real(caller, cap))
    err = _refusal({"subject": str(entity_id)}, viewer)
    assert (err.code, err.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, caps.READ_CAPABILITY)
    assert err.message == (
        f"a history timeline needs both {caps.READ_HISTORY_CAPABILITY} and {caps.READ_CAPABILITY}; "
        f"the caller lacks {caps.READ_CAPABILITY}"
    )


@pytest.mark.spec("req-tap-ai-history-4")
@pytest.mark.parametrize("fault", [KeyError("internal"), IndexError("internal")])
def test_an_internal_lookup_fault_is_not_reported_as_missing(
    viewer: CallerContext, monkeypatch: pytest.MonkeyPatch, fault: Exception
) -> None:
    """KeyError and IndexError are LookupErrors, but a fault inside the read is execution_failed, not not_found."""
    import tap_grid.history as history

    entity_id = _create("internal-fault")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise fault

    monkeypatch.setattr(history, "timeline", broken)
    err = _refusal({"subject": str(entity_id)}, viewer)
    assert err.code == ErrorCode.EXECUTION_FAILED
    assert "internal" not in err.message


@pytest.mark.spec("req-tap-ai-bounds-3")
def test_over_the_byte_backstop_refused_whole(viewer: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the byte backstop the timeline is refused whole, and the remedy (a fields filter) gets under it."""
    entity_id = _subject()
    whole = registry.encoded_size(_call({"subject": str(entity_id)}, viewer))
    narrowed = _call({"subject": str(entity_id), "fields": ["severity_score"]}, viewer)
    assert len(narrowed["entries"]) == 3 and registry.encoded_size(narrowed) < whole - 1, "vacuous: no narrower answer"
    monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", whole - 1)
    err = _refusal({"subject": str(entity_id)}, viewer)
    assert (err.code, err.details["produced"], err.details["limit"]) == (ErrorCode.RESULT_TOO_LARGE, whole, whole - 1)
    assert "fields" in err.message
    assert _call({"subject": str(entity_id), "fields": ["severity_score"]}, viewer) == narrowed


@pytest.mark.spec("req-tap-ai-audit-1")
def test_one_record_per_call(viewer: CallerContext, reader: CallerContext, caplog: pytest.LogCaptureFixture) -> None:
    entity_id = _create("audited")
    caplog.set_level(logging.INFO, logger=audit.__name__)
    calls: list[tuple[dict[str, Any], CallerContext, str | None]] = [
        ({"subject": str(entity_id)}, viewer, None),
        ({"subject": str(uuid.uuid4())}, viewer, "not_found"),
        ({"subject": str(entity_id)}, reader, "capability_denied"),
    ]
    for inputs, caller, code in calls:
        caplog.clear()
        try:
            _call(inputs, caller)
        except ToolError:
            pass
        records = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert len(records) == 1, f"{code}: expected one record, got {len(records)}"
        data = records[0].message_data  # type: ignore[attr-defined]
        assert data["tool"] == TOOL and data["error_code"] == code
        assert data["outcome"] == ("ok" if code is None else "error")
