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
from django.db import InterfaceError, OperationalError

from tap.pytest_harness import make_admin_user
from tap_ai import bounds, registry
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
        assert [t["name"] for t in listed["tools"]] == [t.name for t in registry.list_tools(admin, listed=None)]

        code, described = _run("--user-id", admin_id, "describe", "grid.query")
        assert code == 0
        assert described == registry.get_tool("grid.query").describe()

        code, result = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 0
        assert result == registry.call("grid.query", QUERY, caller=admin, adapter="test", listed=None)

    @pytest.mark.spec("req-tap-ai-cli-1")
    def test_run_inspect(self, admin_id: str) -> None:
        """req-tap-ai-cli-1 for cares.run.inspect: the CLI returns the registry's answer, refusals as JSON."""
        from tap_cares.tests.run_inspect_kit import closed_job

        job = closed_job(1)
        selector = {"run_id": str(job.entity_id)}
        code, result = _run("--user-id", admin_id, "call", "cares.run.inspect", "--input", json.dumps(selector))
        admin = CallerContext(user=get_user_model().objects.get(pk=admin_id))
        assert code == 0
        assert result == registry.call("cares.run.inspect", selector, caller=admin, adapter="test", listed=None)
        assert result["runs"][0]["conclusion"] == "partial"
        missing = json.dumps({"job_id": "00000000-0000-0000-0000-000000000000"})
        code, err = _run("--user-id", admin_id, "call", "cares.run.inspect", "--input", missing)
        assert code == 1 and err["error"]["code"] == "not_found"

    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_run_inspect_reads_an_action_run(self, admin_id: str) -> None:
        """`manage.py agent_tools call cares.run.inspect` returns an action job by its job id."""
        from tap_auth.actors import acting_as
        from tap_cares.tests.action_kit import action_world

        admin = get_user_model().objects.get(pk=admin_id)
        with action_world() as world, acting_as(admin):
            job = world.run(world.configure("conf"))
        selector = json.dumps({"job_id": str(job.entity_id)})
        code, result = _run("--user-id", admin_id, "call", "cares.run.inspect", "--input", selector)
        assert code == 0
        [run] = result["runs"]
        assert (run["run_id"], run["run_type"]) == (str(job.entity_id), "action_job")
        assert (run["status"], run["conclusion"]) == ("complete", "complete") and run["report"]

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

    @pytest.mark.spec("req-tap-ai-audit-1")
    @pytest.mark.spec("req-tap-ai-cli-3")
    @pytest.mark.parametrize(
        "text",
        [
            pytest.param('{"query": "q", "params": {"n": ' + "1" * 5000 + "}}", id="int-over-digit-limit"),
            pytest.param("[" * 200_000 + "]" * 200_000, id="nested-past-recursion-limit"),
            pytest.param('{"query": "q", "params": {"n": NaN}}', id="NaN"),
            pytest.param('{"query": "q", "params": {"n": Infinity}}', id="Infinity"),
            pytest.param('{"query": "q", "params": {"n": -Infinity}}', id="-Infinity"),
            pytest.param('{"query": "q", "params": {"n": 1e999}}', id="float-overflow"),
        ],
    )
    def test_decoder_failures_are_invalid_input(
        self, admin_id: str, text: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Every input the decoder refuses, or that JSON cannot carry, is one strict JSON invalid_input error,
        exit 2, and exactly one record."""
        import logging

        from tap_ai import audit

        path = tmp_path / "in.json"
        path.write_text(text)
        caplog.set_level(logging.INFO, logger=audit.__name__)
        out = io.StringIO()
        code = 0
        try:
            call_command(
                "agent_tools", "--user-id", admin_id, "call", "grid.query", "--input-file", str(path), stdout=out
            )
        except SystemExit as exc:
            code = int(exc.code or 0)

        def _strict(token: str) -> None:
            raise ValueError(f"non-strict JSON constant {token}")

        err = json.loads(out.getvalue(), parse_constant=_strict)
        assert code == 2 and err["error"]["code"] == "invalid_input"
        records = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert len(records) == 1
        assert records[0].message_data["error_code"] == "invalid_input"  # type: ignore[attr-defined]

    @pytest.mark.spec("req-tap-ai-audit-1")
    def test_non_utf8_input_file_is_invalid_input(
        self, admin_id: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A non-UTF-8 --input-file is one JSON invalid_input error, exit 2, and exactly one record."""
        import logging

        from tap_ai import audit

        path = tmp_path / "latin1.json"
        path.write_bytes(b'{"query": "caf\xe9"}')
        caplog.set_level(logging.INFO, logger=audit.__name__)
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input-file", str(path))
        assert code == 2 and err["error"]["code"] == "invalid_input"
        records = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert len(records) == 1
        assert records[0].message_data["error_code"] == "invalid_input"  # type: ignore[attr-defined]

    @pytest.mark.spec("req-tap-ai-audit-2")
    def test_unknown_tool_name_refused_before_the_registry_is_not_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The CLI's early-refusal record carries ``<unknown>`` for an unregistered name, never the raw text."""
        import logging

        from tap_ai import audit

        caplog.set_level(logging.INFO, logger=audit.__name__)
        code, err = _run("call", "no.such\nINFO forged-line MARKER-5d2e", "--input", "{}")
        assert code == 2 and err["error"]["code"] == "missing_actor"
        (record,) = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert record.message_data["tool"] == audit.UNKNOWN_TOOL  # type: ignore[attr-defined]
        assert "MARKER-5d2e" not in record.getMessage() + json.dumps(record.message_data)  # type: ignore[attr-defined]

    @pytest.mark.spec("req-tap-ai-bounds-3")
    @pytest.mark.spec("req-tap-ai-cli-3")
    def test_stdout_is_exactly_what_the_byte_backstop_measured(
        self, admin_id: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The CLI writes the registry's canonical encoding, so a backstop equal to a response's size admits it
        and stdout is exactly that many bytes; one byte less refuses it. The backstop applies to the CLI too."""
        admin = CallerContext(user=get_user_model().objects.get(pk=admin_id))
        size = len(registry.encode(registry.call("grid.query", QUERY, caller=admin, adapter="test", listed=None)).encode("utf-8"))
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", size)
        out = io.StringIO()
        call_command(
            "agent_tools", "--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY), stdout=out
        )
        assert len(out.getvalue().encode("utf-8")) == size
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", size - 1)
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 1 and err["error"]["code"] == "result_too_large" and err["error"]["produced"] == size

    @pytest.mark.spec("req-tap-ai-registry-3")
    def test_unknown_tool_does_not_name_hidden_tools(self) -> None:
        """A user with no role lists nothing, and an unknown name in call or describe names nothing either."""
        nobody = get_user_model().objects.create_user(username="ai-cli-nobody", password="x")
        code, listed = _run("--user-id", str(nobody.pk), "list")
        assert code == 0 and listed["tools"] == []
        for args in (("call", "no.such.tool"), ("describe", "no.such.tool")):
            code, err = _run("--user-id", str(nobody.pk), *args)
            assert code == 1 and err["error"]["code"] == "unknown_tool"
            assert err["error"]["known"] == []
            assert not any(t.name in json.dumps(err) for t in registry.all_tools())

    def test_inactive_user_lists_and_describes_nothing(self, admin_id: str) -> None:
        """An inactive user's listing is empty and describe refuses, because ``policy.can`` denies it;
        a call is refused as ``inactive_actor``."""
        get_user_model().objects.filter(pk=admin_id).update(is_active=False)
        code, listed = _run("--user-id", admin_id, "list")
        assert code == 0 and listed["tools"] == []
        code, err = _run("--user-id", admin_id, "describe", "grid.query")
        assert code == 1 and err["error"]["code"] == "capability_denied"
        assert "input_schema" not in err["error"]
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 1 and err["error"]["code"] == "inactive_actor"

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


# A driver message a lost connection can carry; no refusal may repeat it.
_DRIVER_TEXT = 'connection to server at "db-host-7f3a" (10.0.0.9), port 5432 failed: role "tap"'


class _DeadConnection:
    """Stands in for the default connection inside the db probe: every cursor fails as a dead server's does."""

    def cursor(self) -> Any:
        raise OperationalError(_DRIVER_TEXT)


def _db_down(monkeypatch: pytest.MonkeyPatch, where: str, exc_type: type[Exception] = OperationalError) -> None:
    """Make the database unreachable at ``where`` (actor lookup or authorization), and to the db probe."""
    from tap_ai.management.commands.agent_tools import Command
    from tap_auth import policy

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise exc_type(_DRIVER_TEXT)

    if where == "actor":
        monkeypatch.setattr(Command, "_resolve_actor", staticmethod(fail))
    elif where == "authorize":
        monkeypatch.setattr(policy, "authorize", fail)
    else:  # listing and describe go through policy.can
        monkeypatch.setattr(policy, "can", fail)
    monkeypatch.setattr("tap_health.probes.connection", _DeadConnection())


class TestDatabaseUnavailable:
    """req-tap-ai-cli-4 (owner ruling 2026-12-04, Q43d): a dead database is a typed answer, never a traceback."""

    _PROBE = {"status": "unhealthy", "code": "db.query_failed", "detail": "OperationalError"}

    @pytest.mark.spec("req-tap-ai-cli-4")
    @pytest.mark.spec("req-tap-ai-audit-1")
    @pytest.mark.parametrize("exc_type", [OperationalError, InterfaceError])
    def test_call_when_the_actor_cannot_be_resolved(
        self, admin_id: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, exc_type: type
    ) -> None:
        import logging

        from tap_ai import audit

        _db_down(monkeypatch, "actor", exc_type)
        caplog.set_level(logging.INFO, logger=audit.__name__)
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 1 and err["error"]["code"] == "database_unavailable"
        assert err["error"]["db"] == self._PROBE
        assert "db-host-7f3a" not in json.dumps(err)
        (record,) = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        data = record.message_data  # type: ignore[attr-defined]
        assert (data["tool"], data["app"], data["error_code"]) == ("grid.query", "tap_ai", "database_unavailable")

    @pytest.mark.spec("req-tap-ai-cli-4")
    @pytest.mark.parametrize("args", [("list",), ("describe", "grid.query")], ids=["list", "describe"])
    @pytest.mark.parametrize("where", ["actor", "listing"])
    def test_list_and_describe(
        self, admin_id: str, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...], where: str
    ) -> None:
        _db_down(monkeypatch, where)
        code, err = _run("--user-id", admin_id, *args)
        assert code == 1 and err["error"]["code"] == "database_unavailable"
        assert err["error"]["db"] == self._PROBE
        assert "db-host-7f3a" not in json.dumps(err)

    @pytest.mark.spec("req-tap-ai-cli-4")
    @pytest.mark.spec("req-tap-ai-audit-1")
    def test_call_when_authorization_cannot_reach_the_database(
        self, admin_id: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The actor resolved, then the capability check lost the database: the registry's own refusal, one record."""
        import logging

        from tap_ai import audit

        _db_down(monkeypatch, "authorize")
        caplog.set_level(logging.INFO, logger=audit.__name__)
        code, err = _run("--user-id", admin_id, "call", "grid.query", "--input", json.dumps(QUERY))
        assert code == 1 and err["error"]["code"] == "database_unavailable"
        assert "authorizing" in err["error"]["message"] and err["error"]["db"] == self._PROBE
        assert "db-host-7f3a" not in json.dumps(err)
        (record,) = [r for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]
        assert record.message_data["error_code"] == "database_unavailable"  # type: ignore[attr-defined]
        assert record.message_data["actor_id"] == int(admin_id)  # type: ignore[attr-defined]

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
    """req-tap-ai-caller-3: no raw SQL, cursor, acting_as or direct Entity/Edge reads in any tool.

    Scans ``tap_ai/tools`` and the module of every registered tool's function, so a tool another
    app declares and registers (``tap_health.agent_tools``) is held to the same rule.
    """
    import sys

    tools_dir = Path(__file__).resolve().parents[1] / "tools"
    paths = set(tools_dir.glob("*.py"))
    paths |= {Path(str(sys.modules[t.fn.__module__].__file__)) for t in registry.all_tools()}
    assert any(p.name == "agent_tools.py" and p.parent.name == "tap_health" for p in paths)
    for path in sorted(paths):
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


@pytest.mark.spec("req-tap-ai-cli-3")
def test_a_stale_bounds_setting_is_one_json_error(admin_id: str, settings: Any) -> None:
    """#1834 review: an invalid TAP_AI_BOUNDS refuses the call as one JSON error document, exit non-zero."""
    settings.TAP_AI_BOUNDS = {"rows_per_result": 10}
    code, doc = _run("--user-id", admin_id, "call", "grid.schema.describe")
    assert code != 0
    assert doc["error"]["code"] == "bounds_misconfigured"
