"""``health.report`` through the registry and the CLI (req-tap-health-agent-tool).

The parity tests swap the probe registry for a fixed set (``isolated_probe_registry``) so the
report is deterministic: a healthy probe, a critical probe that fails with every rich field set,
and one that cannot tell. Real probes are exercised once, for membership and the empty liveness set.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import OperationalError

from tap import secret_masker
from tap.pytest_harness import make_admin_user
from tap_ai import audit, bounds, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_auth import roles
from tap_auth.capabilities import HEALTH_READ_CAPABILITY, get_capability
from tap_grid.caller_context import CallerContext
from tap_health.registry import health_probe_registry, register_health_probe
from tap_health.results import ProbeResult
from tap_health.selection import LIVENESS, READINESS, SELECTION_NAMES, selects
from tap_health.service import run_health

TOOL = "health.report"
# A secret value a loaded envelope registered with the masker; no output may carry it.
_LEAK_CANARY = "canary-9c1e44b7a2-must-not-escape"
# A secret's name and a path: operator detail this caller tier is trusted with.
_ENVELOPE_LABEL = "aws:boto_collector"
_ENVELOPE_FILE = "/run/tap-secrets/aws/boto.secret.json"

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin() -> CallerContext:
    return CallerContext(user=make_admin_user("health-tool-admin"))


@pytest.fixture
def viewer() -> CallerContext:
    """The human read role: grid reads, no health.read."""
    user = get_user_model().objects.create_user(username="health-tool-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return CallerContext(user=user)


@pytest.fixture
def masked_secret() -> Iterator[str]:
    """Register ``_LEAK_CANARY`` with the process-wide masker, as loading an envelope does; restore after."""
    saved = secret_masker._snapshot()
    secret_masker.register_secret_data("test.kind", {"token": _LEAK_CANARY}, source="test:health-tool")
    try:
        yield _LEAK_CANARY
    finally:
        secret_masker._restore(saved)


@pytest.fixture
def fixed_probes(isolated_probe_registry: Any) -> None:
    """Three probes with known results: healthy, critical-unhealthy with every rich field, unknown."""
    register_health_probe("alpha", lambda: ProbeResult.healthy(context={"count": 3}), sets=(READINESS,))
    register_health_probe(
        "broken",
        lambda: ProbeResult.unhealthy(
            "broken.failed",
            detail="2 thing(s) failed",
            reasoning="the broken probe always fails",
            context={"failed": [_ENVELOPE_LABEL], "path": _ENVELOPE_FILE, "free_bytes": 1024},
        ),
        sets=(READINESS,),
        group="tap_cares",
        critical=True,
    )
    register_health_probe("murky", lambda: ProbeResult.unknown("murky.indeterminate"), sets=(READINESS,))


def _call(selection: str, caller: CallerContext) -> dict[str, Any]:
    return registry.call(TOOL, {"selection": selection}, caller=caller, adapter="cli", listed=None)


def _cli(caller: CallerContext, *args: str) -> tuple[int, Any]:
    out = io.StringIO()
    code = 0
    try:
        call_command("agent_tools", "--user-id", str(caller.user.pk), *args, stdout=out)  # type: ignore[union-attr]
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(out.getvalue())


# --- registration and capability ----------------------------------------------------------------


@pytest.mark.spec("req-tap-health-agent-tool-1")
def test_registered_by_tap_health_as_a_read_tool() -> None:
    tool = registry.get_tool(TOOL)
    assert tool.app == "tap_health" and tool.fn.__module__ == "tap_health.agent_tools"
    assert tool.capability == HEALTH_READ_CAPABILITY == "health.read"
    assert tool.tool_class.value == "read"
    assert tool.input_schema["properties"]["selection"]["enum"] == list(SELECTION_NAMES)
    assert tool.input_schema["required"] == ["selection"]


@pytest.mark.spec("req-tap-health-agent-tool-2")
def test_admins_only(admin: CallerContext, viewer: CallerContext) -> None:
    """health.read is held by tap_admin (through '*') and by no other role; a viewer neither sees nor calls it."""
    holders = [key for key in roles.ROLES if HEALTH_READ_CAPABILITY in roles.role_capabilities(key)]
    assert holders == [roles.ADMIN_ROLE]
    assert TOOL in [t.name for t in registry.list_tools(admin, listed=None)]
    assert TOOL not in [t.name for t in registry.list_tools(viewer, listed=None)]
    with pytest.raises(ToolError) as info:
        _call(READINESS, viewer)
    assert (info.value.code, info.value.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, "health.read")
    code, err = _cli(viewer, "describe", TOOL)
    assert code == 1 and err["error"]["capability"] == "health.read"


# --- the same report as the service -------------------------------------------------------------


@pytest.mark.spec("req-tap-health-agent-tool-3")
@pytest.mark.parametrize("selection", SELECTION_NAMES)
def test_same_report_as_the_service_through_registry_and_cli(
    admin: CallerContext, fixed_probes: None, selection: str
) -> None:
    expected = run_health(selection=selection).agent_view()
    assert _call(selection, admin) == expected
    code, out = _cli(admin, "call", TOOL, "--input", json.dumps({"selection": selection}))
    assert code == 0 and out == expected


@pytest.mark.spec("req-tap-health-agent-tool-3")
def test_an_unhealthy_instance_is_a_normal_result(admin: CallerContext, fixed_probes: None) -> None:
    out = _call(READINESS, admin)
    assert (out["status"], out["ok"], out["selection"]) == ("unhealthy", False, READINESS)
    assert [p["name"] for p in out["probes"]] == ["alpha", "murky", "broken"]  # (group, name) order
    broken = out["probes"][2]
    assert broken == {
        "name": "broken",
        "status": "unhealthy",
        "critical": True,
        "group": "tap_cares",
        "code": "broken.failed",
        "detail": "2 thing(s) failed",
        "reasoning": "the broken probe always fails",
        "context": {"failed": [_ENVELOPE_LABEL], "path": _ENVELOPE_FILE, "free_bytes": 1024},
    }
    assert out["probes"][1] == {
        "name": "murky",
        "status": "unknown",
        "critical": False,
        "group": "core",
        "code": "murky.indeterminate",
    }


@pytest.mark.spec("req-tap-health-agent-tool-3")
def test_real_probes_every_selected_probe_and_an_empty_liveness(admin: CallerContext, settings: Any) -> None:
    """With the registered probes: every readiness member is reported, and liveness answers unknown."""
    settings.TAP_HEALTH_SELF_URL = ""  # the serving probes report unknown rather than reach a live server
    out = _call(READINESS, admin)
    members = sorted(
        name for name in health_probe_registry.keys() if selects(health_probe_registry.get(name).sets, READINESS)
    )
    assert sorted(p["name"] for p in out["probes"]) == members
    assert len(members) >= 15
    live = _call(LIVENESS, admin)
    assert (live["status"], live["ok"], live["probes"]) == ("unknown", True, [])


# --- projection: the full report, secret values withheld ----------------------------------------


@pytest.mark.spec("req-tap-health-agent-tool-4")
def test_a_secret_value_never_appears(admin: CallerContext, isolated_probe_registry: Any, masked_secret: str) -> None:
    """A registered secret value planted in every rich field (and a context key) is withheld everywhere;
    the secret's name and path stay readable."""
    register_health_probe(
        "leaky",
        lambda: ProbeResult.degraded(
            "leaky.found",
            detail=f"token {masked_secret} rejected",
            reasoning=f"the server said {masked_secret}",
            context={"failed": [_ENVELOPE_LABEL], "path": _ENVELOPE_FILE, masked_secret: {"nested": [masked_secret]}},
        ),
        sets=(READINESS,),
    )
    out = _call(READINESS, admin)
    code, cli_out = _cli(admin, "call", TOOL, "--input", json.dumps({"selection": READINESS}))
    assert code == 0 and cli_out == out
    text = registry.encode(out)
    assert masked_secret not in text
    assert "REDACTED" in out["probes"][0]["detail"] and "REDACTED" in out["probes"][0]["reasoning"]
    assert _ENVELOPE_LABEL in text and _ENVELOPE_FILE in text
    # The trusted CLI projection is unchanged: full() still carries what the probe wrote.
    assert masked_secret in json.dumps(run_health(selection=READINESS).full())


@pytest.mark.spec("req-tap-health-agent-tool-4")
def test_a_credential_shape_is_withheld_unregistered(admin: CallerContext, isolated_probe_registry: Any) -> None:
    """A self-identifying credential no envelope registered is withheld by shape."""
    token = "ghp_" + "Ab3" * 12
    register_health_probe("shape", lambda: ProbeResult.unknown("shape.x", detail=f"saw {token}"), sets=(READINESS,))
    assert token not in registry.encode(_call(READINESS, admin))


# --- side effects, failures, bounds, audit ------------------------------------------------------


@pytest.mark.spec("req-tap-health-agent-tool-5")
def test_side_effects_are_stated() -> None:
    capability = get_capability(HEALTH_READ_CAPABILITY)
    assert capability is not None
    for text in (registry.get_tool(TOOL).description, capability.description):
        assert "cache" in text and "probe file" in text and "loopback HTTP" in text


@pytest.mark.spec("req-tap-health-agent-tool-6")
def test_database_down_is_a_typed_answer(admin: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI cannot resolve the caller with the database down: database_unavailable, with the db probe's result."""
    from tap_ai.management.commands.agent_tools import Command

    class _Dead:
        def cursor(self) -> Any:
            raise OperationalError("could not connect to server db-host-77 port 5432")

    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise OperationalError("could not connect to server db-host-77 port 5432")

    monkeypatch.setattr(Command, "_resolve_actor", staticmethod(unreachable))
    monkeypatch.setattr("tap_health.probes.connection", _Dead())
    code, err = _cli(admin, "call", TOOL, "--input", json.dumps({"selection": READINESS}))
    assert code == 1
    assert err["error"]["code"] == "database_unavailable"
    assert err["error"]["db"] == {"status": "unhealthy", "code": "db.query_failed", "detail": "OperationalError"}
    assert "db-host-77" not in json.dumps(err)


@pytest.mark.spec("req-tap-health-agent-tool-3")
def test_runner_failure_is_execution_failed(admin: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    import tap_health.service as service

    def broken(*, selection: str) -> Any:
        raise RuntimeError("internal-marker-31f0")

    monkeypatch.setattr(service, "run_health", broken)
    with pytest.raises(ToolError) as info:
        _call(READINESS, admin)
    assert info.value.code is ErrorCode.EXECUTION_FAILED
    assert "internal-marker-31f0" not in json.dumps(info.value.as_dict())
    with pytest.raises(ToolError) as info:
        registry.call(TOOL, {"selection": "everything"}, caller=admin, adapter="cli", listed=None)
    assert info.value.code is ErrorCode.INVALID_INPUT
    with pytest.raises(ToolError) as info:
        registry.call(TOOL, {}, caller=admin, adapter="cli", listed=None)
    assert info.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.spec("req-tap-health-agent-tool-8")
def test_over_the_byte_backstop_refused_whole(
    admin: CallerContext, fixed_probes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the byte backstop the report is refused whole, with the remedy (owner ruling 2026-12-07, Q21)."""
    produced = registry.encoded_size(_call(READINESS, admin))
    monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", produced - 1)
    with pytest.raises(ToolError) as info:
        _call(READINESS, admin)
    err = info.value
    assert (err.code, err.details["produced"], err.details["limit"]) == (
        ErrorCode.RESULT_TOO_LARGE,
        produced,
        produced - 1,
    )
    assert "manage.py health" in err.message


@pytest.mark.spec("req-tap-health-agent-tool-7")
def test_one_standard_record_per_call(
    admin: CallerContext, viewer: CallerContext, fixed_probes: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=audit.__name__)
    calls: list[tuple[dict[str, Any], CallerContext, str | None]] = [
        ({"selection": READINESS}, admin, None),
        ({"selection": "nope"}, admin, "invalid_input"),
        ({"selection": READINESS}, viewer, "capability_denied"),
    ]
    for inputs, caller, code in calls:
        caplog.clear()
        try:
            registry.call(TOOL, inputs, caller=caller, adapter="cli", listed=None)
        except ToolError:
            pass
        records = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert len(records) == 1, f"{code}: expected one record, got {len(records)}"
        data = records[0].message_data  # type: ignore[attr-defined]
        assert (data["tool"], data["app"], data["error_code"]) == (TOOL, "tap_health", code)
        assert data["outcome"] == ("ok" if code is None else "error")
        assert set(data) == set(audit.CallRecord.__dataclass_fields__)  # the standard record, nothing added
        assert data["rows"] == (3 if code is None else None)
