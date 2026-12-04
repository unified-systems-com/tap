"""``manage.py agent_tools``: the CLI door (req-tap-ai-cli, req-tap-ai-caller-1, req-tap-ai-registry-4)."""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command

from tap.pytest_harness import make_admin_user
from tap_ai import registry
from tap_grid.caller_context import CallerContext

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])

QUERY = {"query": "MATCH (b:batch) RETURN b.name AS name ORDER BY name LIMIT 2"}


def _run(*args: str) -> tuple[int, Any]:
    """Run the command; return (exit code, the one JSON document on stdout)."""
    out = io.StringIO()
    code = 0
    try:
        call_command("agent_tools", *args, stdout=out)
    except SystemExit as exc:
        code = int(exc.code or 0)
    text = out.getvalue()
    return code, json.loads(text)  # the whole of stdout must be one JSON document


@pytest.fixture
def admin_id() -> str:
    return str(make_admin_user("ai-cli-admin").pk)


class TestCli:
    @pytest.mark.spec("req-tap-ai-cli-1")
    @pytest.mark.spec("req-tap-ai-registry-1")
    def test_list_describe_call(self, admin_id: str) -> None:
        """req-tap-ai-cli-1: list, describe and call return the registry's tools, schemas and outputs."""
        code, listed = _run("--user-id", admin_id, "list")
        assert code == 0
        admin = CallerContext(user=get_user_model().objects.get(pk=admin_id))
        assert [t["name"] for t in listed["tools"]] == [t.name for t in registry.list_tools(admin)]

        code, described = _run("--user-id", admin_id, "describe", "grid.query")
        assert code == 0
        assert described == registry.get_tool("grid.query").describe()

        code, result = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 0
        assert result == registry.call("grid.query", QUERY, caller=admin, adapter="test")

    @pytest.mark.spec("req-tap-ai-cli-1")
    def test_run_inspect(self, admin_id: str) -> None:
        """req-tap-ai-cli-1 for cares.run.inspect: the CLI returns the registry's answer, refusals as JSON."""
        from tap_cares.tests.run_inspect_kit import closed_job

        job = closed_job(1)
        selector = {"run_id": str(job.entity_id)}
        code, result = _run("--user-id", admin_id, "call", "cares.run.inspect", "--input", json.dumps(selector))
        admin = CallerContext(user=get_user_model().objects.get(pk=admin_id))
        assert code == 0
        assert result == registry.call("cares.run.inspect", selector, caller=admin, adapter="test")
        assert result["runs"][0]["conclusion"] == "partial"
        missing = json.dumps({"job_id": "00000000-0000-0000-0000-000000000000"})
        code, err = _run("--user-id", admin_id, "call", "cares.run.inspect", "--input", missing)
        assert code == 1 and err["error"]["code"] == "not_found"

    def test_input_file(self, admin_id: str, tmp_path: Path) -> None:
        path = tmp_path / "q.json"
        path.write_text(json.dumps(QUERY))
        code, result = _run("--user-id", admin_id, "call", "grid.query", "--input-file", str(path))
        assert code == 0 and result["columns"] == ["name"]

    @pytest.mark.spec("req-tap-ai-audit-1")
    def test_a_call_refused_before_the_registry_still_writes_one_record(
        self, admin_id: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """req-tap-ai-audit-1: a CLI call refused before registry.call is still logged, exactly once."""
        import logging

        from tap_ai import audit

        caplog.set_level(logging.INFO, logger=audit.__name__)
        refusals = [
            (("call", "grid.query", "--input", "{}"), "missing_actor", None),
            (("--user-id", "999999", "call", "grid.query", "--input", "{}"), "missing_actor", None),
            (("--user-id", admin_id, "call", "grid.query", "--input", "{not json"), "invalid_input", int(admin_id)),
        ]
        for args, code, actor_id in refusals:
            caplog.clear()
            exit_code, err = _run(*args)
            assert exit_code == 2 and err["error"]["code"] == code
            records = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
            assert len(records) == 1, f"{args}: expected one record, got {len(records)}"
            data = records[0].message_data  # type: ignore[attr-defined]
            assert data["tool"] == "grid.query" and data["adapter"] == "cli"
            assert data["outcome"] == "error" and data["error_code"] == code
            assert data["actor_id"] == actor_id
        # list and describe are not tool calls, so a refused one writes no call record.
        caplog.clear()
        _run("list")
        assert not [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]

    @pytest.mark.spec("req-tap-ai-cli-2")
    @pytest.mark.spec("req-tap-ai-caller-1")
    def test_no_actor_refused(self) -> None:
        """req-tap-ai-cli-2 / req-tap-ai-caller-1: no default actor."""
        code, err = _run("list")
        assert code == 2 and err["error"]["code"] == "missing_actor"
        code, err = _run("--user-id", "999999", "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 2 and err["error"]["code"] == "missing_actor"

    @pytest.mark.spec("req-tap-ai-cli-2")
    def test_email_must_match_exactly_one_user(self, admin_id: str) -> None:
        """req-tap-ai-cli-2: zero or several matches are refused; one match is the actor."""
        user_model = get_user_model()
        code, err = _run("--email", "nobody@example.invalid", "list")
        assert code == 2 and err["error"]["code"] == "missing_actor"

        user_model.objects.filter(pk=admin_id).update(email="one@example.invalid")
        code, _ = _run("--email", "ONE@example.invalid", "list")
        assert code == 0

        user_model.objects.create_user(username="ai-cli-twin", password="x", email="one@example.invalid")
        code, err = _run("--email", "one@example.invalid", "list")
        assert code == 2 and err["error"]["code"] == "ambiguous"

    @pytest.mark.spec("req-tap-ai-cli-2")
    def test_authorized_as_the_named_user(self) -> None:
        """req-tap-ai-cli-2: a viewer does not see or reach discovery tools."""
        viewer = get_user_model().objects.create_user(username="ai-cli-viewer", password="x")
        viewer.groups.add(Group.objects.get(name="tap_viewer"))
        code, listed = _run("--user-id", str(viewer.pk), "list")
        names = {t["name"] for t in listed["tools"]}
        assert "grid.query" in names and "grid.schema.describe" not in names
        code, err = _run("--user-id", str(viewer.pk), "describe", "grid.schema.describe")
        assert code == 1 and err["error"]["capability"] == "grid.discover"
        code, err = _run("--user-id", str(viewer.pk), "call", "plugins.list")
        assert code == 1 and err["error"]["code"] == "capability_denied"

    @pytest.mark.spec("req-tap-ai-cli-3")
    def test_errors_are_json_and_exit_non_zero(self, admin_id: str) -> None:
        """req-tap-ai-cli-3."""
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input", "{not json")
        assert code == 2 and err["error"]["code"] == "invalid_input"
        code, err = _run(
            "--user-id", admin_id, "call", "grid.query", "--input", json.dumps({"query": "MATCH (b:batch RETURN b"})
        )
        assert code == 1 and err["error"]["code"] == "query_rejected"
        code, err = _run("--user-id", admin_id, "call", "no.such.tool")
        assert code == 1 and err["error"]["code"] == "unknown_tool"


@pytest.mark.spec("req-tap-ai-registry-4")
def test_adapter_holds_no_tool_logic() -> None:
    """req-tap-ai-registry-4: the CLI imports no grid, Search, run or plugin module; it only calls the registry."""
    source = Path(__file__).resolve().parents[1] / "management" / "commands" / "agent_tools.py"
    imported = {
        (node.module if isinstance(node, ast.ImportFrom) else alias.name)
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    forbidden = {
        m
        for m in imported
        if m and m.startswith(("tap_grid.gryphon", "tap_grid.search", "tap_grid.models", "tap_cares", "tap_plugins"))
    }
    assert forbidden == set()


@pytest.mark.spec("req-tap-ai-caller-3")
def test_tool_functions_make_no_raw_reads() -> None:
    """req-tap-ai-caller-3: no raw SQL, cursor, acting_as or direct Entity/Edge reads in any tool."""
    tools_dir = Path(__file__).resolve().parents[1] / "tools"
    for path in tools_dir.glob("*.py"):
        text = path.read_text()
        for needle in (
            "connection.cursor",
            "cursor(",
            "acting_as",
            "Entity.objects",
            "Edge.objects",
            ".raw(",
            "RawSQL",
        ):
            assert needle not in text, f"{path.name} contains {needle!r}"
