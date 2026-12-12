"""The phase 1 read tools against a real grid, through the registry.

Covers req-tap-ai-query, req-tap-ai-search, req-tap-ai-schema, req-tap-ai-run-inspect,
req-tap-ai-plugins and req-tap-ai-caller-2. Uses the core-registered ``batch`` type for graph rows
(every test grid has batches) and the ``grid_fixtures`` plugin the core tier installs.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap.pytest_harness import isolated_registry, make_admin_user
from tap_ai import bounds, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_cares.models import CollectionJob
from tap_cares.tests.run_inspect_kit import (
    MINTED_TYPE,
    PROBE_RUN_TYPE,
    TRANSACTIONAL,
    closed_job,
    mint,
    minted_types,
    run_configuration_id,
)
from tap_grid.caller_context import CallerContext
from tap_grid.models import Search

__all__ = ["minted_types", "run_configuration_id"]  # fixtures, used by name

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])

BATCH_QUERY = "MATCH (b:batch) RETURN b.entity_id AS id, b.name AS name ORDER BY name"


@pytest.fixture
def admin() -> CallerContext:
    return CallerContext(user=make_admin_user("ai-tools-admin"))


@pytest.fixture
def viewer() -> CallerContext:
    user = get_user_model().objects.create_user(username="ai-tools-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return CallerContext(user=user)


@pytest.fixture
def nobody() -> CallerContext:
    return CallerContext(user=get_user_model().objects.create_user(username="ai-tools-nobody", password="x"))


def _call(name: str, inputs: dict[str, Any], caller: CallerContext) -> dict[str, Any]:
    return registry.call(name, inputs, caller=caller, adapter="cli", listed=None)


def _refusal(name: str, inputs: dict[str, Any], caller: CallerContext) -> ToolError:
    with pytest.raises(ToolError) as info:
        _call(name, inputs, caller)
    return info.value


# --- grid.query ----------------------------------------------------------------------------------


class TestQuery:
    @pytest.mark.spec("req-tap-ai-query-1")
    def test_rows_match_the_executor(self, admin: CallerContext) -> None:
        """req-tap-ai-query-1: the same rows Gryphon's executor returns, all of them; within the page target, in one
        response with no page or next_cursor (paging across pages: test_paging)."""
        from tap_grid.gryphon.executor import execute_gryphon_raw

        out = _call("grid.query", {"query": BATCH_QUERY}, admin)
        expected = execute_gryphon_raw(BATCH_QUERY, {})["rows"]
        assert expected, "vacuous: the test grid has no batches"
        assert out["rows"] == expected
        assert out["columns"] == ["id", "name"]
        assert out["counts"]["rows"] == len(expected)
        assert "page" not in out and "next_cursor" not in out

    def test_parameters_pass_through(self, admin: CallerContext) -> None:
        first = _call("grid.query", {"query": BATCH_QUERY}, admin)["rows"][0]
        out = _call(
            "grid.query",
            {"query": "MATCH (b:batch) WHERE b.entity_id = $id RETURN b.name AS name", "params": {"id": first["id"]}},
            admin,
        )
        assert out["rows"] == [{"name": first["name"]}]

    @pytest.mark.spec("req-tap-ai-query-3")
    def test_gryphon_refusal_passed_through(self, admin: CallerContext) -> None:
        """req-tap-ai-query-3: Gryphon's own error comes back, and nothing executes."""
        err = _refusal("grid.query", {"query": "MATCH (b:batch RETURN b"}, admin)
        assert err.code is ErrorCode.QUERY_REJECTED
        assert "parse error" in err.message.lower()
        assert "grid.query.help" in err.details["remedy"]

    def test_same_rows_for_every_reader_and_denied_without_read(
        self, admin: CallerContext, viewer: CallerContext, nobody: CallerContext
    ) -> None:
        """A viewer gets the admin's rows; a user without grid.read is refused.

        Not req-tap-ai-caller-2 on its own: that criterion compares the tool with the UI's Search
        path, which ``TestSameAnswerAsTheUi`` does.
        """
        assert (
            _call("grid.query", {"query": BATCH_QUERY}, viewer)["rows"]
            == _call("grid.query", {"query": BATCH_QUERY}, admin)["rows"]
        )
        err = _refusal("grid.query", {"query": BATCH_QUERY}, nobody)
        assert (err.code, err.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, "grid.read")

    @pytest.mark.spec("req-tap-ai-query-4")
    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_over_the_byte_backstop_refused_and_limit_succeeds(
        self, admin: CallerContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """req-tap-ai-query-4: a page over the byte backstop is refused, no rows; the same query with a LIMIT gets
        under it. The result is within the page target, so its one page is the whole result."""
        whole = _call("grid.query", {"query": BATCH_QUERY}, admin)
        total, size = whole["counts"]["rows"], registry.encoded_size(whole)
        assert total >= 2, "vacuous: need at least two batches"
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", size - 1)
        err = _refusal("grid.query", {"query": BATCH_QUERY}, admin)
        assert (err.code, err.details["bound"], err.details["produced"]) == (
            ErrorCode.RESULT_TOO_LARGE,
            "bytes_per_response",
            size,
        )
        assert "LIMIT" in err.message
        limited = _call("grid.query", {"query": f"{BATCH_QUERY} LIMIT {total - 1}"}, admin)
        assert limited["counts"]["rows"] == total - 1


FIXTURE_QUERY = (
    "MATCH (n:grid_fixtures__constrained_source) RETURN n.entity_id AS id, n.data.description AS d ORDER BY id"
)


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestSameAnswerAsTheUi:
    """Committed data, so the read-only connection sees what the default connection wrote."""

    @pytest.mark.spec("req-tap-ai-query-2")
    def test_query_runs_on_the_read_only_connection(self, admin: CallerContext) -> None:
        """The executor's SQL runs on search_readonly, and that connection refuses a write."""
        from django.db import InternalError, connections
        from django.test.utils import CaptureQueriesContext

        readonly = connections["search_readonly"]
        with CaptureQueriesContext(readonly) as on_readonly:
            _call("grid.query", {"query": FIXTURE_QUERY}, admin)
        assert any("tap_entity" in q["sql"] for q in on_readonly.captured_queries), "no Gryphon SQL on search_readonly"
        try:
            with pytest.raises(InternalError), readonly.cursor() as cursor:
                cursor.execute("DELETE FROM tap_entity WHERE 1=0")  # a write, refused before touching a row
        finally:
            readonly.close()

    @pytest.mark.spec("req-tap-ai-caller-2")
    def test_same_rows_as_the_search_api_and_both_deny_without_read(
        self, admin: CallerContext, viewer: CallerContext, nobody: CallerContext
    ) -> None:
        """The same Gryphon text, as the same user, through grid.query and through the UI's Search
        endpoint (``POST /api/tap_grid/searches/<id>/execute``) gives the same rows; without grid.read,
        both refuse."""
        from django.test import Client
        from tap_plugin.grid_fixtures.models import ConstrainedSource

        for text in ("alpha", "beta"):
            ConstrainedSource.objects.create(description=text)
        search = Search.objects.create(
            name="ai-test same answer", search_type="gryphon", root="node", definition={"query": FIXTURE_QUERY}
        )
        url = f"/api/tap_grid/searches/{search.entity_id}/execute"
        for caller in (viewer, admin):
            client = Client()
            client.force_login(caller.user)  # type: ignore[arg-type]  # the fixtures always bind a user
            response = client.post(url, data={}, content_type="application/json")
            assert response.status_code == 200
            via_tool = json.loads(
                json.dumps(_call("grid.query", {"query": FIXTURE_QUERY}, caller)["rows"], default=str)
            )
            assert len(via_tool) == 2, "vacuous: expected the two fixture rows"
            assert response.json()["rows"] == via_tool

        client = Client()
        client.force_login(nobody.user)  # type: ignore[arg-type]
        assert client.post(url, data={}, content_type="application/json").status_code == 403
        err = _refusal("grid.query", {"query": FIXTURE_QUERY}, nobody)
        assert (err.code, err.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, "grid.read")


# --- grid.schema.describe ------------------------------------------------------------------------


class TestSchema:
    @pytest.mark.spec("req-tap-ai-schema-1")
    def test_lists_types_with_kind_and_plugin(self, admin: CallerContext) -> None:
        """req-tap-ai-schema-1 (listing)."""
        types = {t["slug"]: t for t in _call("grid.schema.describe", {}, admin)["types"]}
        assert types["batch"]["kind"] == "node"
        assert types["grid_fixtures__node"]["plugin"] == "grid_fixtures"
        assert types["CONSTRAINED_LINK__grid_fixtures"]["kind"] == "edge"
        assert "edge" not in types, "the edge spine is not a node type"

    @pytest.mark.spec("req-tap-ai-schema-1")
    def test_lists_every_registered_type(self, admin: CallerContext) -> None:
        """Every registered node type and every edge type that registers constraints is listed, each
        with a description and owning-plugin field."""
        from tap_grid.constraints import list_registered_edge_types
        from tap_grid.models import Edge
        from tap_grid.registry import get_model_class, list_entity_types

        listed = {t["slug"]: t for t in _call("grid.schema.describe", {}, admin)["types"]}
        nodes = {s for s in list_entity_types() if not issubclass(get_model_class(s), Edge)}
        edges = set(list_registered_edge_types())
        assert nodes and edges, "vacuous registry"
        assert nodes - edges <= {s for s, t in listed.items() if t["kind"] == "node"}
        assert edges <= {s for s, t in listed.items() if t["kind"] == "edge"}
        assert all({"description", "plugin"} <= set(t) for t in listed.values())

    @pytest.mark.spec("req-tap-ai-schema-1")
    def test_describes_a_node_type(self, admin: CallerContext) -> None:
        """req-tap-ai-schema-1 (one type): fields, natural key, edges, default dimensions."""
        node = _call("grid.schema.describe", {"type": "search"}, admin)["type"]
        assert node["kind"] == "node"
        fields = {f["name"]: f for f in node["fields"]}
        assert fields["name"]["required"] is True and fields["description"]["required"] is False
        assert node["identity"]["keyless"] is True and node["identity"]["reason"]
        assert {"outbound_edge_types", "inbound_edge_types", "default_dimensions"} <= set(node)

    @pytest.mark.spec("req-tap-ai-schema-1")
    def test_describes_an_edge_type(self, admin: CallerContext) -> None:
        edge = _call("grid.schema.describe", {"type": "CONSTRAINED_LINK__grid_fixtures"}, admin)["type"]
        assert edge["kind"] == "edge"
        assert {"allowed_sources", "allowed_targets", "property_schema"} <= set(edge)

    def test_unknown_type(self, admin: CallerContext) -> None:
        assert _refusal("grid.schema.describe", {"type": "no_such_type"}, admin).code is ErrorCode.NOT_FOUND

    @pytest.mark.spec("req-tap-ai-schema-2")
    def test_discovery_only(self, viewer: CallerContext) -> None:
        """req-tap-ai-schema-2: grid.read alone does not reach it; it needs grid.discover."""
        assert "grid.schema.describe" not in [t.name for t in registry.list_tools(viewer, listed=None)]
        assert _refusal("grid.schema.describe", {}, viewer).details["capability"] == "grid.discover"


# --- stored Searches -----------------------------------------------------------------------------


def _module_runner(search: Any, inputs: dict[str, Any], *, db_alias: str, layer: str) -> dict[str, Any]:
    return {"nodes": [], "edges": [], "rows": [{"greeting": f"hello {inputs.get('who', 'world')}"}]}


@pytest.fixture
def searches() -> Iterator[dict[str, Search]]:
    from tap_grid.registry import register_search_runner, search_runner_registry

    with isolated_registry(search_runner_registry):
        register_search_runner("tap_ai_test_greeter", _module_runner, scope="tap_ai.tests")
        made = {
            "gryphon": Search.objects.create(
                name="ai-test batches by name",
                description="Batches whose name contains a fragment.",
                search_type="gryphon",
                root="node",
                definition={
                    "query": "MATCH (b:batch) WHERE $fragment IS NULL OR b.name CONTAINS $fragment "
                    "RETURN b.entity_id AS id, b.name AS name ORDER BY name"
                },
                input_schema={
                    "type": "object",
                    "properties": {"fragment": {"type": ["string", "null"], "default": None}},
                },
            ),
            "orm": Search.objects.create(
                name="ai-test batches",
                search_type="orm",
                root="node",
                definition={"filters": {"entity_type": "batch"}},
            ),
            "module": Search.objects.create(
                name="ai-test greeter",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_test_greeter"},
                input_schema={"type": "object", "properties": {"who": {"type": "string", "default": "agent"}}},
            ),
        }
        yield made


class TestSearches:
    def test_list_and_filter(self, admin: CallerContext, searches: dict[str, Search]) -> None:
        listed = {s["name"]: s for s in _call("grid.search.list", {"text": "ai-test"}, admin)["searches"]}
        assert set(listed) == {s.name for s in searches.values()}
        assert listed["ai-test greeter"]["mode"] == "module"
        only_orm = _call("grid.search.list", {"text": "ai-test", "mode": "orm"}, admin)["searches"]
        assert [s["name"] for s in only_orm] == ["ai-test batches"]

    @pytest.mark.spec("req-tap-ai-search-1")
    def test_describe_without_code(self, admin: CallerContext, searches: dict[str, Search]) -> None:
        """req-tap-ai-search-1: description, input_schema with defaults."""
        out = _call("grid.search.describe", {"name": "ai-test greeter"}, admin)
        assert out["input_schema"]["properties"]["who"]["default"] == "agent"
        assert out["mode"] == "module" and out["entity_id"] == str(searches["module"].entity_id)
        described = _call("grid.search.describe", {"entity_id": str(searches["gryphon"].entity_id)}, admin)
        assert described["description"] == "Batches whose name contains a fragment."
        assert described["input_schema"]["properties"]["fragment"]["default"] is None
        assert "returns" in described  # the declared result shape; null when the Search declares none

    @pytest.mark.parametrize("mode", ["gryphon", "orm", "module"])
    @pytest.mark.spec("req-tap-ai-search-4")
    def test_every_mode_through_the_cli(self, admin: CallerContext, searches: dict[str, Search], mode: str) -> None:
        """Through ``manage.py agent_tools``, each mode runs and returns its rows; none is refused for its mode."""
        import io

        from django.core.management import call_command

        out = io.StringIO()
        selector = json.dumps({"entity_id": str(searches[mode].entity_id)})
        call_command(
            "agent_tools",
            "--user-id",
            str(admin.user.pk),  # type: ignore[union-attr]  # the fixture always binds a user
            "call",
            "grid.search.run",
            "--input",
            selector,
            stdout=out,
        )
        result = json.loads(out.getvalue())
        assert result["search"]["mode"] == mode
        assert result["counts"]["rows"] + result["counts"]["nodes"] > 0, f"vacuous {mode} result"

    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_over_the_byte_backstop_refused_whole(
        self, admin: CallerContext, searches: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """grid.search.run is under the same bound rule as grid.query: a page over the backstop returns no rows,
        and the remedy. The result is within the page target, so its one page is the whole result."""
        whole = _call("grid.search.run", {"name": "ai-test batches"}, admin)
        assert whole["counts"]["nodes"] >= 2, "vacuous: need at least two batches"
        produced = registry.encoded_size(whole)
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", produced - 1)
        err = _refusal("grid.search.run", {"name": "ai-test batches"}, admin)
        assert (err.code, err.details["produced"], err.details["limit"]) == (
            ErrorCode.RESULT_TOO_LARGE,
            produced,
            produced - 1,
        )
        assert "Narrow the Search's inputs" in err.message

    @pytest.mark.parametrize("mode", ["gryphon", "orm", "module"])
    @pytest.mark.spec("req-tap-ai-search-2")
    def test_every_mode_returns_the_page_rows(
        self, admin: CallerContext, searches: dict[str, Search], mode: str
    ) -> None:
        """req-tap-ai-search-2 / -4: each mode runs, with the rows the Search service gives a page, defaults included."""
        from tap_grid.search import execute_search

        search = searches[mode]
        out = _call("grid.search.run", {"entity_id": str(search.entity_id)}, admin)
        page = execute_search(search, {})
        assert out["rows"] == page.get("rows", [])
        assert [n["entity_id"] for n in out["nodes"]] == [n["entity_id"] for n in page["nodes"]]
        assert out["search"]["mode"] == mode
        assert out["counts"]["rows"] + out["counts"]["nodes"] > 0, f"vacuous {mode} result"

    @pytest.mark.spec("req-tap-ai-search-2")
    def test_module_default_filled(self, admin: CallerContext, searches: dict[str, Search]) -> None:
        assert _call("grid.search.run", {"name": "ai-test greeter"}, admin)["rows"] == [{"greeting": "hello agent"}]
        out = _call("grid.search.run", {"name": "ai-test greeter", "inputs": {"who": "george"}}, admin)
        assert out["rows"] == [{"greeting": "hello george"}]

    @pytest.mark.spec("req-tap-ai-search-3")
    def test_inputs_validated_before_the_runner(self, admin: CallerContext, searches: dict[str, Search]) -> None:
        """req-tap-ai-search-3."""
        err = _refusal("grid.search.run", {"name": "ai-test greeter", "inputs": {"who": 7}}, admin)
        assert err.code is ErrorCode.INVALID_INPUT

    def test_ambiguous_name_refused_with_ids(self, admin: CallerContext, searches: dict[str, Search]) -> None:
        twin = Search.objects.create(
            name="ai-test greeter", search_type="module", root="node", definition={"runner_key": "tap_ai_test_greeter"}
        )
        err = _refusal("grid.search.run", {"name": "ai-test greeter"}, admin)
        assert err.code is ErrorCode.AMBIGUOUS
        assert str(twin.entity_id) in err.details["entity_ids"]

    @pytest.mark.spec("req-tap-ai-search-2")
    def test_max_limit_refuses_a_larger_result_whole(self, admin: CallerContext) -> None:
        """req-tap-ai-search-2 (Q16): over the Search's declared max_limit the run is refused, never cut;
        at the limit, or with no max_limit, every row comes back."""
        from tap_grid.registry import register_search_runner, search_runner_registry

        def counter(search: Any, inputs: dict[str, Any], *, db_alias: str, layer: str) -> dict[str, Any]:
            return {"nodes": [], "edges": [], "rows": [{"n": i} for i in range(inputs["n"])]}

        with isolated_registry(search_runner_registry):
            register_search_runner("tap_ai_test_counter", counter, scope="tap_ai.tests")
            schema = {"type": "object", "properties": {"n": {"type": "integer", "default": 3}}}
            capped = Search.objects.create(
                name="ai-test capped",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_test_counter"},
                input_schema=schema,
                default_limit=1,  # a page size, not a cap: never applied to a whole run
                max_limit=2,
            )
            err = _refusal("grid.search.run", {"name": "ai-test capped", "inputs": {"n": 3}}, admin)
            assert err.code is ErrorCode.RESULT_TOO_LARGE
            assert (err.details["bound"], err.details["limit"], err.details["produced"]) == ("max_limit", 2, 3)
            assert "grid.query" in err.message and str(capped.entity_id) in err.message
            assert "rows" not in err.details

            at_limit = _call("grid.search.run", {"name": "ai-test capped", "inputs": {"n": 2}}, admin)
            assert at_limit["rows"] == [{"n": 0}, {"n": 1}]

            Search.objects.create(
                name="ai-test uncapped",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_test_counter"},
                input_schema=schema,
                default_limit=1,
            )
            whole = _call("grid.search.run", {"name": "ai-test uncapped", "inputs": {"n": 5}}, admin)
            assert whole["counts"]["rows"] == 5

    def test_not_found_and_selector_required(self, admin: CallerContext) -> None:
        assert _refusal("grid.search.describe", {"name": "no such search"}, admin).code is ErrorCode.NOT_FOUND
        assert _refusal("grid.search.describe", {}, admin).code is ErrorCode.INVALID_INPUT


# --- plugins.list --------------------------------------------------------------------------------


class TestPlugins:
    @pytest.mark.spec("req-tap-ai-plugins-1")
    def test_lists_loaded_plugins(self, admin: CallerContext) -> None:
        """req-tap-ai-plugins-1."""
        from tap_plugins.report import build_report

        out = {p["slug"]: p for p in _call("plugins.list", {}, admin)["plugins"]}
        report = {p["slug"]: p for p in build_report()["plugins"]}
        assert set(out) == set(report)
        for slug, plugin in out.items():  # release and commit as the install registry records them
            assert (plugin["release"], plugin["commit"]) == (report[slug]["version"], report[slug]["commit"]), slug
        fixtures = out["grid_fixtures"]
        assert fixtures["loaded"] is True and fixtures["registers"]["models"]["declared"] > 0

    def test_needs_plugins_read(self, viewer: CallerContext) -> None:
        assert _refusal("plugins.list", {}, viewer).details["capability"] == "plugins.read"


# --- cares.run.inspect ---------------------------------------------------------------------------


class TestRunInspect:
    """req-tap-ai-run-inspect. The run-minted type and plugin run type come from ``run_inspect_kit``."""

    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-ai-run-inspect-1")
    @pytest.mark.spec("req-tap-ai-run-inspect-2")
    def test_sealed_report_and_minted_nodes(self, admin: CallerContext, minted_types: Any) -> None:
        """-1 / -2: status, conclusion, reason and the report byte-for-byte; exactly the nodes carrying its run_id."""
        job, other = closed_job(1), closed_job(2)
        mine = {mint(job.entity_id, "f1"), mint(job.entity_id, "f2")}
        mint(other.entity_id, "f3")
        out = _call("cares.run.inspect", {"run_id": str(job.entity_id)}, admin)
        [run] = out["runs"]
        stored = CollectionJob.objects.get(entity_id=job.entity_id)
        assert (run["status"], run["conclusion"], run["conclusion_reason"]) == ("complete", "partial", "scope_partial")
        assert json.dumps(run["report"], sort_keys=True) == json.dumps(stored.report, sort_keys=True)
        assert [s["status"] for s in run["report"]["scopes"]] == ["complete", "failed"]
        assert {n["entity_id"] for n in run["minted"]["nodes"]} == mine
        assert run["minted"]["by_type"] == {MINTED_TYPE: 2}
        assert out["counts"] == {"runs": 1, "minted": 2}

    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-ai-run-inspect-2")
    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_over_the_byte_backstop_refused_whole(
        self, admin: CallerContext, minted_types: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """req-tap-ai-bounds-3: one byte over the backstop refuses the run and its minted nodes whole, with this
        tool's remedy rather than the query remedy."""
        job = closed_job(1)
        mint(job.entity_id, "f1")
        mint(job.entity_id, "f2")
        produced = registry.encoded_size(_call("cares.run.inspect", {"run_id": str(job.entity_id)}, admin))
        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", produced - 1)
        err = _refusal("cares.run.inspect", {"run_id": str(job.entity_id)}, admin)
        assert (err.code, err.details["produced"], err.details["limit"]) == (
            ErrorCode.RESULT_TOO_LARGE,
            produced,
            produced - 1,
        )
        assert "fewer runs" in err.message and "tighter WHERE" not in err.message

    @TRANSACTIONAL
    def test_by_job_with_its_plugin_run(self, admin: CallerContext, minted_types: Any) -> None:
        _, probe_model = minted_types
        job = closed_job(1)
        probe = probe_model.objects.create(name="probe", status="running", owner_job_id=job.entity_id)
        mint(probe.entity_id, "p1")
        runs = _call("cares.run.inspect", {"job_id": str(job.entity_id)}, admin)["runs"]
        assert [(r["run_type"], r["minted"]["count"]) for r in runs] == [("collection_job", 0), (PROBE_RUN_TYPE, 1)]
        assert runs[1]["owner_job_id"] == str(job.entity_id) and runs[1]["report"] == {}

    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    @pytest.mark.spec("req-tap-ai-run-inspect-1")
    def test_an_action_run_is_read_as_a_collector_or_emitter_run_is(self, admin: CallerContext) -> None:
        """An action run by run id, by job id and by configuration: status, conclusion and the stored report."""
        from tap_auth.actors import acting_as
        from tap_cares.models import ActionJob
        from tap_cares.tests.action_kit import action_world

        assert admin.user is not None
        with action_world() as world, acting_as(admin.user):
            config = world.configure("conf")
            job = world.run(config)
        stored = ActionJob.objects.get(entity_id=job.entity_id)
        selectors: list[dict[str, Any]] = [
            {"run_id": str(job.entity_id)},
            {"job_id": str(job.entity_id)},
            {"run_configuration_id": str(config.entity_id), "count": 1},
        ]
        for selector in selectors:
            [run] = _call("cares.run.inspect", selector, admin)["runs"]
            assert (run["run_id"], run["run_type"]) == (str(job.entity_id), "action_job"), selector
            assert run["owner_job_id"] == str(job.entity_id), selector
            assert (run["status"], run["conclusion"], run["conclusion_reason"]) == ("complete", "complete", "")
            assert json.dumps(run["report"], sort_keys=True) == json.dumps(stored.report, sort_keys=True)
            assert run["report"]["schema_version"] and run["minted"]["count"] == 0
            assert stored.run_configuration_history_id is not None, "the run pinned a revision"
            assert (run["run_configuration_history_id"], run["run_configuration_version"]) == (
                stored.run_configuration_history_id,
                stored.run_configuration_version,
            ), selector

    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-ai-run-inspect-5")
    def test_the_pinned_revision_of_each_job_and_null_for_a_run_that_pins_none(
        self, admin: CallerContext, minted_types: Any
    ) -> None:
        """-5: the job's own revision fields, null where none was pinned, and both declared in the closed schema."""
        _, probe_model = minted_types
        job = closed_job(1, run_configuration_history_id=41, run_configuration_version=3)
        probe_model.objects.create(name="probe", status="running", owner_job_id=job.entity_id)
        unpinned = closed_job(2)
        runs = _call("cares.run.inspect", {"job_id": str(job.entity_id)}, admin)["runs"]
        assert [(r["run_type"], r["run_configuration_history_id"], r["run_configuration_version"]) for r in runs] == [
            ("collection_job", 41, 3),
            (PROBE_RUN_TYPE, None, None),
        ]
        [bare] = _call("cares.run.inspect", {"run_id": str(unpinned.entity_id)}, admin)["runs"]
        assert (bare["run_configuration_history_id"], bare["run_configuration_version"]) == (None, None)
        run_schema = registry.get_tool("cares.run.inspect").output_schema["properties"]["runs"]["items"]
        assert run_schema["additionalProperties"] is False
        for name in ("run_configuration_history_id", "run_configuration_version"):
            assert name in run_schema["required"]
            assert run_schema["properties"][name]["type"] == ["integer", "null"]

    def test_the_declaration_names_every_kind(self) -> None:
        described = registry.get_tool("cares.run.inspect").describe()
        text = json.dumps(described)
        assert "collector, emitter, action or receiver run" in described["description"]
        for kind in ("collection", "emission", "action", "reception"):
            assert kind in described["input_schema"]["properties"]["job_id"]["description"]
            assert f"{kind}_job" in text

    @pytest.mark.spec("req-tap-ai-run-inspect-3")
    def test_by_configuration(self, admin: CallerContext, run_configuration_id: Any) -> None:
        """-3: that many of the configuration's most recent runs, newest first."""
        jobs = [closed_job(m, configuration=run_configuration_id) for m in (1, 2, 3)]
        out = _call("cares.run.inspect", {"run_configuration_id": str(run_configuration_id), "count": 2}, admin)
        assert [r["run_id"] for r in out["runs"]] == [str(jobs[2].entity_id), str(jobs[1].entity_id)]

    def test_selectors_one_at_a_time_and_count_required(self, admin: CallerContext) -> None:
        some = str(uuid.uuid4())
        for bad in (
            {},
            {"run_id": some, "job_id": some},
            {"run_configuration_id": some},
            {"run_id": some, "count": 1},
            {"run_id": some, "run_configuration_id": some, "count": 1},
        ):
            assert _refusal("cares.run.inspect", bad, admin).code is ErrorCode.INVALID_INPUT, bad

    def test_not_found(self, admin: CallerContext) -> None:
        for selector in ({"run_id": str(uuid.uuid4())}, {"job_id": str(uuid.uuid4())}):
            assert _refusal("cares.run.inspect", selector, admin).code is ErrorCode.NOT_FOUND
        missing = {"run_configuration_id": str(uuid.uuid4()), "count": 1}
        assert _refusal("cares.run.inspect", missing, admin).code is ErrorCode.NOT_FOUND

    def test_needs_grid_read(self, viewer: CallerContext, nobody: CallerContext) -> None:
        job = closed_job(1)
        assert _call("cares.run.inspect", {"run_id": str(job.entity_id)}, viewer)["runs"][0]["run_id"] == str(
            job.entity_id
        )
        err = _refusal("cares.run.inspect", {"run_id": str(job.entity_id)}, nobody)
        assert (err.code, err.details["capability"]) == (ErrorCode.CAPABILITY_DENIED, "grid.read")

    @pytest.mark.spec("req-tap-ai-run-inspect-4")
    def test_no_persistent_history_field(self) -> None:
        """-4: the output schema has no field for created, re-observed or retired persistent entities."""

        def names(schema: Any) -> set[str]:
            found: set[str] = set()
            if isinstance(schema, dict):
                for key, sub in (schema.get("properties") or {}).items():
                    found |= {key} | names(sub)
                found |= names(schema.get("items"))
            return found

        declared = names(registry.get_tool("cares.run.inspect").output_schema)
        assert {"report", "minted", "nodes"} <= declared
        assert not {n for n in declared if any(w in n for w in ("created", "observed", "retired"))}
