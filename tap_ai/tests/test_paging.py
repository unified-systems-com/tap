"""Cursor paging for ``grid.query`` and ``grid.search.run`` (req-tap-ai-query-5, req-tap-ai-search-5).

Owner rulings 2026-12-07 (mcp-build): Q21a, cursor pagination for tools that can return large sets, with a
page size the tool chooses; Q22a, pages cut from the built result, the query re-run for every page. The
page target is lowered here so a handful of rows spans several pages; the rule under test is the same.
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
from django.core import signing
from django.core.management import call_command

from tap.pytest_harness import isolated_registry, make_admin_user
from tap_ai import audit, bounds, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_ai.tools import paging
from tap_grid.caller_context import CallerContext
from tap_grid.models import Search

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])

SOURCE = "grid_fixtures__constrained_source"
ORDERED = f"MATCH (n:{SOURCE}) RETURN n.entity_id AS id, n.data.description AS d ORDER BY id"
UNORDERED = f"MATCH (n:{SOURCE}) RETURN n.data.description AS d"
ENVELOPE = f"MATCH (n:{SOURCE}) RETURN n"
SMALL_TARGET = 700  # a few fixture rows per page


@pytest.fixture
def admin() -> CallerContext:
    return CallerContext(user=make_admin_user("ai-paging-admin"))


@pytest.fixture
def viewer() -> CallerContext:
    user = get_user_model().objects.create_user(username="ai-paging-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return CallerContext(user=user)


def _call(name: str, inputs: dict[str, Any], caller: CallerContext) -> dict[str, Any]:
    return registry.call(name, inputs, caller=caller, adapter="cli", listed=None)


def _refusal(name: str, inputs: dict[str, Any], caller: CallerContext) -> ToolError:
    with pytest.raises(ToolError) as info:
        _call(name, inputs, caller)
    return info.value


def _walk(name: str, inputs: dict[str, Any], caller: CallerContext) -> list[dict[str, Any]]:
    """Every page of one call, following next_cursor until a page carries none."""
    pages = [_call(name, inputs, caller)]
    while "next_cursor" in pages[-1]:
        assert len(pages) < 1000, "paging does not terminate"
        pages.append(_call(name, {**inputs, "cursor": pages[-1]["next_cursor"]}, caller))
    return pages


def _gather(pages: list[dict[str, Any]], section: str) -> list[Any]:
    return [item for page in pages for item in page[section]]


def _check_offsets(pages: list[dict[str, Any]]) -> None:
    """Each page starts where the last ended, carries the whole result's totals, and only the last has no cursor."""
    seen = 0
    total = pages[0]["page"]["total"]
    for i, page in enumerate(pages):
        assert page["page"] == {"offset": seen, "total": total}
        assert ("next_cursor" in page) is (i < len(pages) - 1)
        seen += sum(page["counts"].values())
    assert seen == sum(total.values())


# --- grid.query over committed fixture rows ------------------------------------------------------


@pytest.fixture
def sources() -> Iterator[None]:
    from tap_plugin.grid_fixtures.models import ConstrainedSource

    for i in range(12):
        ConstrainedSource.objects.create(description=f"source {i:02d} " + "x" * 40)
    yield


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
@pytest.mark.usefixtures("sources")
class TestQueryPaging:
    """Committed data, so the read-only connection Gryphon runs on sees the fixture rows."""

    @pytest.mark.spec("req-tap-ai-query-5")
    def test_every_row_once_in_the_declared_order(self, admin: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
        """A result over one page comes back across pages, every row once, in the query's ORDER BY order."""
        from tap_grid.gryphon.executor import execute_gryphon_raw

        whole = _call("grid.query", {"query": ORDERED}, admin)
        assert "page" not in whole and "next_cursor" not in whole, "a small result is one response, as before"
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", SMALL_TARGET)
        pages = _walk("grid.query", {"query": ORDERED}, admin)
        assert len(pages) >= 3, "vacuous: the result should span several pages"
        assert _gather(pages, "rows") == execute_gryphon_raw(ORDERED, {})["rows"] == whole["rows"]
        assert all(page["columns"] == ["id", "d"] for page in pages)
        _check_offsets(pages)
        for page in pages:
            if sum(page["counts"].values()) > 1:
                assert len(registry.encode(page)) <= SMALL_TARGET

    @pytest.mark.spec("req-tap-ai-query-5")
    def test_no_order_by_pages_in_a_canonical_order(
        self, admin: CallerContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A query that declares no order is paged in a canonical one: rows by value, nodes by entity_id."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", SMALL_TARGET)
        rows = _gather(_walk("grid.query", {"query": UNORDERED}, admin), "rows")
        assert len(rows) == 12 and rows == sorted(rows, key=registry.encode)

        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 2_000)
        pages = _walk("grid.query", {"query": ENVELOPE, "layer": "lite"}, admin)
        assert len(pages) >= 2, "vacuous: the envelope should span several pages"
        ids = [n["entity_id"] for n in _gather(pages, "nodes")]
        assert len(ids) == 12 and ids == sorted(ids, key=str)
        _check_offsets(pages)

    @pytest.mark.spec("req-tap-ai-query-5")
    def test_a_cursor_continues_only_its_own_call(
        self, admin: CallerContext, viewer: CallerContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tampered cursor, or one sent with other inputs, another tool or another caller, is invalid_input."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", SMALL_TARGET)
        cursor = _call("grid.query", {"query": ORDERED}, admin)["next_cursor"]

        tampered = cursor[:-2] + ("AA" if not cursor.endswith("AA") else "BB")
        forged = signing.dumps({"v": 1, "t": "grid.query", "k": "0" * 64, "d": "0" * 64, "o": 0}, salt="elsewhere")
        for bad in (tampered, forged, "not-a-cursor"):
            err = _refusal("grid.query", {"query": ORDERED, "cursor": bad}, admin)
            assert err.code is ErrorCode.INVALID_INPUT and "altered" in err.message

        for changed in (
            {"query": ORDERED + " LIMIT 11"},
            {"query": ORDERED, "params": {"unused": 1}},
            {"query": ORDERED, "layer": "lite"},
        ):
            err = _refusal("grid.query", {**changed, "cursor": cursor}, admin)
            assert err.code is ErrorCode.INVALID_INPUT and "different grid.query call" in err.message

        err = _refusal("grid.query", {"query": ORDERED, "cursor": cursor}, viewer)
        assert err.code is ErrorCode.INVALID_INPUT, "a cursor is bound to the caller it was issued to"

        # #1851 review round 2: the readable digest is keyed by the call too, so two callers' cursors over one
        # result cannot be compared by reading them.
        theirs = _call("grid.query", {"query": ORDERED}, viewer)["next_cursor"]
        mine = signing.loads(cursor, salt=paging.CURSOR_SALT)
        assert mine["d"] != signing.loads(theirs, salt=paging.CURSOR_SALT)["d"]

        search = Search.objects.create(
            name="ai-paging ordered", search_type="gryphon", root="node", definition={"query": ORDERED}
        )
        err = _refusal("grid.search.run", {"entity_id": str(search.entity_id), "cursor": cursor}, admin)
        assert err.code is ErrorCode.INVALID_INPUT and "another tool" in err.message

    @pytest.mark.spec("req-tap-ai-query-5")
    def test_a_changed_result_is_stale_not_paged(self, admin: CallerContext, monkeypatch: pytest.MonkeyPatch) -> None:
        """When the grid changes between pages, the next page is refused cursor_stale: no repeat, no gap."""
        from tap_plugin.grid_fixtures.models import ConstrainedSource

        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", SMALL_TARGET)
        first = _call("grid.query", {"query": ORDERED}, admin)
        ConstrainedSource.objects.create(description="arrived between pages")
        err = _refusal("grid.query", {"query": ORDERED, "cursor": first["next_cursor"]}, admin)
        assert err.code is ErrorCode.CURSOR_STALE and "without a cursor" in err.message


# --- grid.search.run over module runners ---------------------------------------------------------


def _counter(search: Any, inputs: dict[str, Any], *, db_alias: str, layer: str) -> dict[str, Any]:
    width = inputs.get("width", 10)
    return {"nodes": [], "edges": [], "rows": [{"n": i, "pad": "p" * width} for i in range(inputs["n"])]}


_FLIPS = {"calls": 0}


def _unstable(search: Any, inputs: dict[str, Any], *, db_alias: str, layer: str) -> dict[str, Any]:
    """Same rows, a different order on every run: what a runner with no stable order does."""
    _FLIPS["calls"] += 1
    rows = [{"n": i, "pad": "p" * 100} for i in range(10)]
    return {"nodes": [], "edges": [], "rows": rows if _FLIPS["calls"] % 2 else rows[::-1]}


_WARNS = {"calls": 0}


def _warning_flips(search: Any, inputs: dict[str, Any], *, db_alias: str, layer: str) -> dict[str, Any]:
    """The same rows in the same order on every run, but a warning that changes between runs."""
    _WARNS["calls"] += 1
    rows = [{"n": i, "pad": "p" * 100} for i in range(10)]
    return {"nodes": [], "edges": [], "rows": rows, "warnings": {"note": f"run {_WARNS['calls']}"}}


@pytest.fixture
def runners() -> Iterator[dict[str, Search]]:
    from tap_grid.registry import register_search_runner, search_runner_registry

    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer", "default": 3}, "width": {"type": "integer", "default": 10}},
    }
    with isolated_registry(search_runner_registry):
        register_search_runner("tap_ai_paging_counter", _counter, scope="tap_ai.tests")
        register_search_runner("tap_ai_paging_unstable", _unstable, scope="tap_ai.tests")
        register_search_runner("tap_ai_paging_warns", _warning_flips, scope="tap_ai.tests")
        yield {
            "counter": Search.objects.create(
                name="ai-paging counter",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_paging_counter"},
                input_schema=schema,
            ),
            "capped": Search.objects.create(
                name="ai-paging capped",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_paging_counter"},
                input_schema=schema,
                default_limit=2,  # a page size for the UI; never the tool's page
                max_limit=20,
            ),
            "unstable": Search.objects.create(
                name="ai-paging unstable",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_paging_unstable"},
            ),
            "warns": Search.objects.create(
                name="ai-paging warns",
                search_type="module",
                root="node",
                definition={"runner_key": "tap_ai_paging_warns"},
            ),
        }


class TestSearchPaging:
    @pytest.mark.spec("req-tap-ai-search-5")
    def test_every_row_once_in_the_runners_order(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Search result over one page comes back across pages, every row once, in the runner's order;
        a cursor issued for a selection by name continues a selection by entity id."""
        small = _call("grid.search.run", {"name": "ai-paging counter", "inputs": {"n": 3}}, admin)
        assert small["rows"] == [{"n": i, "pad": "p" * 10} for i in range(3)]
        assert "page" not in small and "next_cursor" not in small

        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 1_000)
        inputs = {"name": "ai-paging counter", "inputs": {"n": 40, "width": 60}}
        first = _call("grid.search.run", inputs, admin)
        by_id = {"entity_id": str(runners["counter"].entity_id), "inputs": inputs["inputs"]}
        pages = [first, *_walk("grid.search.run", {**by_id, "cursor": first["next_cursor"]}, admin)]
        assert len(pages) >= 3
        assert [r["n"] for r in _gather(pages, "rows")] == list(range(40))
        assert all(page["search"]["name"] == "ai-paging counter" for page in pages)
        _check_offsets(pages)

        err = _refusal(
            "grid.search.run", {**inputs, "inputs": {"n": 41, "width": 60}, "cursor": first["next_cursor"]}, admin
        )
        assert err.code is ErrorCode.INVALID_INPUT

    @pytest.mark.spec("req-tap-ai-search-5")
    @pytest.mark.spec("req-tap-ai-search-2")
    def test_max_limit_is_a_cap_and_paging_happens_within_it(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Over max_limit the run is refused whole, never paged; within it, it pages, and default_limit is no page."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 1_000)
        err = _refusal("grid.search.run", {"name": "ai-paging capped", "inputs": {"n": 21, "width": 60}}, admin)
        assert (err.code, err.details["bound"], err.details["produced"]) == (
            ErrorCode.RESULT_TOO_LARGE,
            "max_limit",
            21,
        )
        pages = _walk("grid.search.run", {"name": "ai-paging capped", "inputs": {"n": 20, "width": 60}}, admin)
        assert len(pages) >= 2 and len(_gather(pages, "rows")) == 20
        assert all(len(page["rows"]) > 2 for page in pages[:-1]), "default_limit was applied as the page"

    @pytest.mark.spec("req-tap-ai-search-5")
    @pytest.mark.spec("req-tap-ai-bounds-3")
    def test_a_row_over_the_target_is_a_page_of_its_own(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A row larger than the page target still pages, one row at a time; one over the backstop is refused."""
        inputs = {"name": "ai-paging counter", "inputs": {"n": 3, "width": paging.PAGE_TARGET_CHARS + 1}}
        pages = _walk("grid.search.run", inputs, admin)
        assert [len(page["rows"]) for page in pages] == [1, 1, 1]
        assert [r["n"] for r in _gather(pages, "rows")] == [0, 1, 2]

        monkeypatch.setattr(bounds, "BYTES_PER_RESPONSE_BACKSTOP", paging.PAGE_TARGET_CHARS)
        err = _refusal("grid.search.run", inputs, admin)
        assert (err.code, err.details["bound"]) == (ErrorCode.RESULT_TOO_LARGE, "bytes_per_response")

    @pytest.mark.spec("req-tap-ai-search-5")
    def test_an_unstable_order_is_stale_never_repeated(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A runner whose order changes between runs is refused cursor_stale on the next page, never mis-paged."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 500)
        _FLIPS["calls"] = 0
        first = _call("grid.search.run", {"name": "ai-paging unstable"}, admin)
        err = _refusal("grid.search.run", {"name": "ai-paging unstable", "cursor": first["next_cursor"]}, admin)
        assert err.code is ErrorCode.CURSOR_STALE

    def test_changed_warnings_are_stale(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1851 review: what every page repeats (warnings, columns, the Search summary) is part of the digest."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 500)
        _WARNS["calls"] = 0
        first = _call("grid.search.run", {"name": "ai-paging warns"}, admin)
        err = _refusal("grid.search.run", {"name": "ai-paging warns", "cursor": first["next_cursor"]}, admin)
        assert err.code is ErrorCode.CURSOR_STALE

    def test_a_bad_cursor_is_invalid_before_the_search_lookup(
        self, admin: CallerContext, runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1851 review: a forged cursor with a Search name that does not exist is invalid_input, not not_found."""
        err = _refusal("grid.search.run", {"name": "no such search", "cursor": "forged"}, admin)
        assert err.code is ErrorCode.INVALID_INPUT
        # #1851 review round 3: a genuine cursor with a selector that no longer names one Search is invalid_input too.
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 500)
        genuine = _call("grid.search.run", {"name": "ai-paging counter", "inputs": {"n": 40}}, admin)["next_cursor"]
        err = _refusal("grid.search.run", {"name": "no such search", "cursor": genuine}, admin)
        assert err.code is ErrorCode.INVALID_INPUT and "start over" in err.message

    @pytest.mark.spec("req-tap-ai-search-5")
    def test_each_page_is_one_record_of_its_own_rows(
        self,
        admin: CallerContext,
        runners: dict[str, Search],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Each page call writes one tap_ai.tool_call record, whose rows are that page's rows."""
        monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 1_000)
        caplog.set_level(logging.INFO, logger=audit.__name__)
        pages = _walk("grid.search.run", {"name": "ai-paging counter", "inputs": {"n": 30, "width": 60}}, admin)
        records = [r.message_data for r in caplog.records if getattr(r, "message_code", None) == audit.MESSAGE_CODE]  # type: ignore[attr-defined]
        assert [r["rows"] for r in records] == [len(page["rows"]) for page in pages]
        assert all(r["outcome"] == "ok" for r in records)


@pytest.mark.spec("req-tap-ai-search-5")
@pytest.mark.spec("req-tap-ai-cli-3")
def test_the_cli_prints_one_document_per_page(runners: dict[str, Search], monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the CLI each page is one JSON document on stdout, and its cursor fetches the next."""
    monkeypatch.setattr(paging, "PAGE_TARGET_CHARS", 1_000)
    user_id = str(make_admin_user("ai-paging-cli").pk)
    inputs: dict[str, Any] = {"name": "ai-paging counter", "inputs": {"n": 30, "width": 60}}
    rows: list[Any] = []
    for _ in range(100):
        out = io.StringIO()
        call_command(
            "agent_tools", "--user-id", user_id, "call", "grid.search.run", "--input", json.dumps(inputs), stdout=out
        )
        doc = json.loads(out.getvalue())  # the whole of stdout is one JSON document
        rows += doc["rows"]
        if "next_cursor" not in doc:
            break
        inputs["cursor"] = doc["next_cursor"]
    assert [r["n"] for r in rows] == list(range(30))
    assert "cursor" in inputs, "vacuous: the result should have paged"
