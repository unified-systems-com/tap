"""Tests for the TAP gryphon language — parser, executor, Search model, and search service.

Covers spec-grid-traversal-language.md and spec-grid-traversal-execution.md.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from tap_grid.dimension_map import stamp
from tap_grid.exceptions import SearchExecutionError
from tap_grid.gryphon.ast_nodes import (
    AndPred,
    Comparison,
    DotStep,
    GryphonAST,
    KeyStep,
    LimitClause,
    NotPred,
    OrderByClause,
    OrPred,
    ParamRef,
    WildcardStep,
)
from tap_grid.gryphon.parser import GryphonParseError, parse_gryphon
from tap_grid.models import Entity, Search
from tap_grid.search import execute_search

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

HUB_SPOKE_QUERY = [
    "MATCH (hub)-[e]-(neighbor)",
    "WHERE hub.entity_id = $entity_id",
    "RETURN hub, e, neighbor",
]

HUB_SPOKE_QUERY_STR = "MATCH (hub)-[e]-(neighbor) WHERE hub.entity_id = $entity_id RETURN hub, e, neighbor"


def _gryphon_search(**kwargs):
    defaults = {
        "name": "Hub and Spoke",
        "search_type": "gryphon",
        "root": "node",
        "definition": {"query": HUB_SPOKE_QUERY},
    }
    defaults.update(kwargs)
    return Search(**defaults)


# ---------------------------------------------------------------------------
# TestGryphonParser — req-grid-traversal-lang-shape / storage / patterns / filters / combinators / params / returns
# ---------------------------------------------------------------------------


class TestGryphonParser:
    def test_hub_spoke_list_form_parses(self):
        ast = parse_gryphon(HUB_SPOKE_QUERY)
        assert isinstance(ast, GryphonAST)
        assert len(ast.match_clauses) == 1

    def test_hub_spoke_string_form_parses(self):
        ast = parse_gryphon(HUB_SPOKE_QUERY_STR)
        assert isinstance(ast, GryphonAST)
        assert len(ast.match_clauses) == 1

    @pytest.mark.spec("req-grid-traversal-lang-storage-3")
    def test_list_and_string_forms_equivalent(self):
        """req-grid-traversal-lang-storage-3: both forms normalize to the same AST."""
        ast_list = parse_gryphon(HUB_SPOKE_QUERY)
        ast_str = parse_gryphon(HUB_SPOKE_QUERY_STR)
        assert ast_list == ast_str

    def test_match_clause_structure(self):
        """req-grid-traversal-lang-patterns: node/edge variables and direction."""
        ast = parse_gryphon(HUB_SPOKE_QUERY)
        mc = ast.match_clauses[0]
        assert mc.path_var is None
        assert len(mc.patterns) == 1
        pattern = mc.patterns[0]
        assert len(pattern.nodes) == 2
        assert len(pattern.edges) == 1
        hub_node = pattern.nodes[0]
        assert hub_node.variable == "hub"
        edge = pattern.edges[0]
        assert edge.variable == "e"
        assert edge.direction == "any"

    def test_outbound_edge_direction(self):
        """req-grid-traversal-lang-patterns-3: directed outbound."""
        ast = parse_gryphon("MATCH (a)-[e]->(b) WHERE a.entity_id = $id RETURN a, e, b")
        edge = ast.match_clauses[0].patterns[0].edges[0]
        assert edge.direction == "out"

    def test_inbound_edge_direction(self):
        """req-grid-traversal-lang-patterns-3: directed inbound."""
        ast = parse_gryphon("MATCH (a)<-[e]-(b) WHERE a.entity_id = $id RETURN a, e, b")
        edge = ast.match_clauses[0].patterns[0].edges[0]
        assert edge.direction == "in"

    def test_typed_edge(self):
        """req-grid-traversal-lang-patterns-2: typed edge."""
        ast = parse_gryphon("MATCH (a)-[e:ON_HOST]-(b) WHERE a.entity_id = $id RETURN a")
        edge = ast.match_clauses[0].patterns[0].edges[0]
        assert edge.edge_type == "ON_HOST"

    def test_node_label(self):
        """req-grid-traversal-lang-patterns-1: node label."""
        ast = parse_gryphon("MATCH (h:host)-[e]-(n) WHERE h.entity_id = $id RETURN h")
        node = ast.match_clauses[0].patterns[0].nodes[0]
        assert node.label == "host"
        assert node.variable == "h"

    @pytest.mark.spec("req-grid-traversal-lang-filters-1")
    @pytest.mark.parametrize(
        "query",
        [
            'MATCH (b:batch {name: "required", name: "later"}) RETURN b',
            'MATCH (b:batch {name: "same", name: "same"}) RETURN b',
            "MATCH (b:batch {name: $required_name, name: $later_name}) RETURN b",
            'MATCH (a:batch)-[e {kind: "required", kind: "later"}]->(b:batch) RETURN a',
            'LOOKUP cfg = (:batch {name: "required", name: "later"}) MATCH (b:batch) '
            "WHERE b.data.created_at + hours(cfg.data.version) < now() RETURN b",
        ],
    )
    def test_duplicate_inline_keys_are_refused_before_reduction(self, query):
        with pytest.raises(GryphonParseError, match=r"Duplicate inline property key.*WHERE.*AND"):
            parse_gryphon(query)

    def test_same_property_key_on_distinct_patterns_is_legal(self):
        ast = parse_gryphon('MATCH (a:batch {name: "a"})-[e]->(b:batch {name: "b"}) RETURN a')
        assert ast.match_clauses[0].patterns[0].nodes[0].inline_props == {"name": "a"}
        assert ast.match_clauses[0].patterns[0].nodes[1].inline_props == {"name": "b"}

    def test_path_variable(self):
        """req-grid-traversal-lang-patterns-4: path variable binding."""
        ast = parse_gryphon("MATCH p = (a)-[e]-(b) WHERE a.entity_id = $id RETURN p")
        assert ast.match_clauses[0].path_var == "p"

    def test_where_clause_parsed(self):
        ast = parse_gryphon(HUB_SPOKE_QUERY)
        assert ast.where_clause is not None
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.field_path.variable == "hub"
        assert isinstance(pred.field_path.steps[0], DotStep)
        assert pred.field_path.steps[0].name == "entity_id"
        assert pred.op == "="
        assert isinstance(pred.value, ParamRef)
        assert pred.value.name == "entity_id"

    def test_and_predicate(self):
        """req-grid-traversal-lang-combinators-1: AND."""
        ast = parse_gryphon('MATCH (n)-[e]-(m) WHERE n.entity_id = $id AND n.name = "web01" RETURN n')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, AndPred)

    def test_or_predicate(self):
        """req-grid-traversal-lang-combinators-2: OR."""
        ast = parse_gryphon('MATCH (n)-[e]-(m) WHERE n.entity_id = $id OR n.name = "web01" RETURN n')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, OrPred)

    def test_not_predicate(self):
        """req-grid-traversal-lang-combinators-3: NOT."""
        ast = parse_gryphon('MATCH (n)-[e]-(m) WHERE NOT n.name = "excluded" RETURN n')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, NotPred)

    def test_bracket_key_access(self):
        """req-grid-traversal-lang-filters-4: keyed JSON access."""
        ast = parse_gryphon('MATCH (n)-[e]-(m) WHERE n.dimensions["tap.graph"] = "web" RETURN n')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        steps = pred.field_path.steps
        assert isinstance(steps[0], DotStep) and steps[0].name == "dimensions"
        assert isinstance(steps[1], KeyStep) and steps[1].key == "tap.graph"

    def test_array_wildcard_access(self):
        """req-grid-traversal-lang-filters-6: array wildcard [*]."""
        ast = parse_gryphon("MATCH (n)-[e]-(m) WHERE n.properties.aliases[*].name = $alias RETURN n")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        steps = pred.field_path.steps
        assert any(isinstance(s, WildcardStep) for s in steps)

    def test_return_clause_items(self):
        """req-grid-traversal-lang-returns-3: variable returns."""
        ast = parse_gryphon(HUB_SPOKE_QUERY)
        ret = ast.return_clause
        assert ret.items is not None
        assert len(ret.items) == 3
        variables = [item.path.variable for item in ret.items]
        assert "hub" in variables
        assert "e" in variables
        assert "neighbor" in variables

    def test_return_alias(self):
        """req-grid-traversal-lang-returns-5: AS alias."""
        ast = parse_gryphon("MATCH (h)-[e]-(n) WHERE h.entity_id = $id RETURN h.name AS accepted_name")
        ret = ast.return_clause
        assert ret.items is not None
        assert ret.items[0].alias == "accepted_name"

    def test_omitted_return_is_none(self):
        """req-grid-traversal-lang-returns-1: omitted RETURN → items=None → graph envelope."""
        ast = parse_gryphon("MATCH (hub)-[e]-(neighbor) WHERE hub.entity_id = $entity_id")
        assert ast.return_clause.items is None

    def test_required_params_extracted(self):
        ast = parse_gryphon(HUB_SPOKE_QUERY)
        assert ast.required_params() == frozenset({"entity_id"})

    @pytest.mark.spec("req-grid-traversal-exec-scope.sec-3")
    def test_invalid_syntax_raises_parse_error(self):
        """req-grid-traversal-exec-scope.sec-3: unsupported syntax rejected."""
        with pytest.raises(GryphonParseError):
            parse_gryphon("MATCH (")

    def test_empty_string_raises_parse_error(self):
        with pytest.raises(GryphonParseError):
            parse_gryphon("")

    def test_node_only_pattern_parses(self):
        """req-grid-traversal-lang-patterns: node-only MATCH pattern is valid syntax."""
        ast = parse_gryphon("MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.name")
        mc = ast.match_clauses[0]
        pattern = mc.patterns[0]
        assert len(pattern.nodes) == 1
        assert len(pattern.edges) == 0
        assert pattern.nodes[0].label == "grid_fixtures__constrained_source"

    def test_node_only_no_label_parses(self):
        """Node-only pattern without label is syntactically valid."""
        ast = parse_gryphon("MATCH (n) RETURN n.entity_id")
        pattern = ast.match_clauses[0].patterns[0]
        assert len(pattern.edges) == 0
        assert pattern.nodes[0].label is None


# ---------------------------------------------------------------------------
# TestGryphonExecutor — req-grid-traversal-exec-pipeline
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonExecutor:
    def test_malformed_query_is_a_caller_error_not_a_crash(self):
        """The documented contract of every execute_* entry point is that a
        malformed query raises SearchExecutionError — but GryphonParseError
        escaped the parse call and surfaced as an API 500 (authenticated
        api-fuzz finding, 2026-08-10). Pin the normalization at the chokepoint."""
        from tap_grid.gryphon.executor import execute_gryphon_raw

        with pytest.raises(SearchExecutionError, match="parse error"):
            execute_gryphon_raw("\x13ì", {})

    @pytest.mark.spec("req-grid-search-results-3")
    @pytest.mark.parametrize(
        ("query", "inputs"),
        [
            ("MATCH (h:grid_fixtures__hub) WHERE h.entity_id = $id RETURN h", {"id": "not-a-uuid"}),
            ("MATCH (h:grid_fixtures__hub) WHERE h.entity_id = $id RETURN h.name AS n", {"id": "not-a-uuid"}),
            ("MATCH (h:grid_fixtures__hub) WHERE h.entity_id IN [$id] RETURN h", {"id": "not-a-uuid"}),
            ('MATCH (h:grid_fixtures__hub) WHERE h.entity_id = "not-a-uuid" RETURN h', {}),
            ("MATCH (h) WHERE h.entity_id = $id RETURN h", {"id": "not-a-uuid"}),
            ("MATCH (h)-[e]-(n) WHERE h.entity_id = $id RETURN h, e, n", {"id": "not-a-uuid"}),
            (
                "MATCH (h:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(n:grid_fixtures__node) "
                "WHERE h.entity_id = $id RETURN n.name AS x",
                {"id": "not-a-uuid"},
            ),
            (
                "MATCH (h:grid_fixtures__hub) OPTIONAL MATCH (h)-[:PG_LINKS__grid_fixtures]->(n:grid_fixtures__node) "
                "WHERE h.entity_id = $id RETURN h.name AS x, COUNT(n) AS c",
                {"id": "not-a-uuid"},
            ),
        ],
    )
    def test_value_the_field_refuses_is_a_caller_error_not_a_crash(self, query: str, inputs: dict[str, Any]):
        """A comparison value the field cannot hold (a non-UUID against `entity_id`) escaped as
        Django's ValidationError from deep inside the ORM lookup, on every dispatch path, so a
        caller that catches the documented SearchExecutionError crashed instead. It is a caller
        error with a remedy, raised at the same chokepoint that normalizes parse errors."""
        from tap_grid.gryphon.executor import execute_gryphon_raw

        with pytest.raises(SearchExecutionError, match=r"not a valid UUID.*supply a value of the field's type"):
            execute_gryphon_raw(query, inputs)

    @pytest.mark.spec("req-grid-gryphon-rows-2")
    @pytest.mark.parametrize(
        "query",
        [
            'MATCH (a:grid_fixtures__node) WHERE a.name = "nobody" RETURN a.name AS n',
            'MATCH (a:grid_fixtures__node) WHERE a.name = "nobody" RETURN a',
            'MATCH (a:grid_fixtures__node) WHERE a.name = "nobody"',
            'MATCH (a) WHERE a.name = "nobody" RETURN a',
            "MATCH (h:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(n:grid_fixtures__node) RETURN h, n",
            "MATCH (h:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(n:grid_fixtures__node) RETURN n.name AS x",
            'MATCH (a:grid_fixtures__node) MATCH (h:grid_fixtures__hub) WHERE a.name = "nobody" RETURN a, h',
        ],
    )
    def test_rows_is_present_on_every_envelope_even_when_empty(self, query: str):
        """`rows` is always present, even when it is `[]`: a projection that matches nothing, and
        every graph envelope (req-grid-gryphon-rows-6: non-aggregating queries carry an empty
        `rows`). `_execute_ast` only added the key when it had rows or an aggregate."""
        from tap_grid.gryphon.executor import execute_gryphon_raw

        result = execute_gryphon_raw(query, {})
        assert result["rows"] == []

    def test_hub_spoke_returns_hub_and_neighbors(self):
        """Hub-and-spoke traversal returns hub + one-hop neighbors and edges."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        hub = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        neighbor = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="The Shire")
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=hub,
            to_entity=neighbor,
            edge_type="CONSTRAINED_LINK__grid_fixtures",
        )

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": HUB_SPOKE_QUERY},
        )
        result = execute_search(search, inputs={"entity_id": str(hub.pk)})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        assert str(hub.pk) in node_ids
        assert str(neighbor.pk) in node_ids
        assert len(result["edges"]) == 1

    def test_outbound_only_direction(self):
        """Outbound-only pattern excludes inbound-only neighbors."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        hub = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        outbound_neighbor = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Rivendell")
        inbound_neighbor = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Gandalf")
        edge_entity_out = Entity.objects.create(entity_type="edge")
        edge_entity_in = Entity.objects.create(entity_type="edge")
        Edge.objects.create(
            entity=edge_entity_out,
            from_entity=hub,
            to_entity=outbound_neighbor,
            edge_type="VISITED",
        )
        Edge.objects.create(
            entity=edge_entity_in,
            from_entity=inbound_neighbor,
            to_entity=hub,
            edge_type="KNOWS",
        )

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={
                "query": "MATCH (hub)-[e]->(neighbor) WHERE hub.entity_id = $entity_id RETURN hub, e, neighbor"
            },
        )
        result = execute_search(search, inputs={"entity_id": str(hub.pk)})
        node_ids = {n["entity_id"] for n in result["nodes"]}
        assert str(outbound_neighbor.pk) in node_ids
        assert str(inbound_neighbor.pk) not in node_ids

    def test_hub_not_found_returns_empty(self):
        """Missing hub entity returns empty nodes/edges with a warning."""
        import uuid

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": HUB_SPOKE_QUERY},
        )
        missing_id = str(uuid.uuid4())
        result = execute_search(search, inputs={"entity_id": missing_id})
        assert result["nodes"] == []
        assert result["edges"] == []

    @pytest.mark.spec("req-grid-traversal-exec-scope.sec-4")
    def test_missing_required_input_raises(self):
        """req-grid-traversal-exec-scope.sec-4: inputs validated before execution."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": HUB_SPOKE_QUERY},
        )
        with pytest.raises(SearchExecutionError, match="entity_id"):
            execute_search(search, inputs={})

    def test_unsupported_multi_hop_raises(self):
        """V1 rejects bounded multi-hop patterns."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": "MATCH (a)-[e*1..3]-(b) WHERE a.entity_id = $entity_id RETURN a"},
        )
        with pytest.raises(SearchExecutionError, match="[Uu]nsupported"):
            execute_search(search, inputs={"entity_id": "00000000-0000-0000-0000-000000000000"})

    def test_type_scan_returns_projected_rows(self):
        """req-grid-traversal-lang-returns-4: type scan with field projection.

        Projection results are rows, not graph-envelope nodes — they land in
        ``result["rows"]`` (consistent with the advanced executor).
        """
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        for name in ("Frodo", "Sam"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.name, c.data.description"
            },
        )
        result = execute_search(search, inputs={})

        assert "rows" in result
        assert result["nodes"] == []
        assert result["edges"] == []
        assert len(result["rows"]) >= 2
        row = result["rows"][0]
        assert "entity_id" in row
        assert "name" in row
        assert "description" in row

    def test_type_scan_envelope_when_return_omitted(self):
        """req-grid-traversal-lang-returns-1: type scan without RETURN gives graph envelope."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Gandalf")
        ConstrainedSource.objects.create(entity=entity, name="Gandalf", description="A wizard.")

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source)"},
        )
        result = execute_search(search, inputs={})

        assert "nodes" in result
        node = result["nodes"][0]
        # Graph envelope per spec-grift-envelope: spine at top, data lane below.
        assert "entity_id" in node
        assert "entity_type" in node
        assert "name" in node
        assert "data" in node

    def test_type_scan_no_label_raises(self):
        """Type scan requires a node label to know which entity type to scan."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": "MATCH (c) RETURN c.entity_id"},
        )
        with pytest.raises(SearchExecutionError, match="[Ll]abel"):
            execute_search(search, inputs={})

    def test_type_scan_unknown_label_raises(self):
        """Type scan with an unregistered entity type raises SearchExecutionError."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": "MATCH (c:nonexistent_type) RETURN c.entity_id"},
        )
        with pytest.raises(SearchExecutionError, match="[Uu]nknown"):
            execute_search(search, inputs={})


# ---------------------------------------------------------------------------
# TestGryphonEnvelopePaths — req-grid-traversal-lang-envelope-paths
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonEnvelopePaths:
    """Explicit-only envelope-aware paths: `data` and `display` prefixes."""

    def _make_characters(self):
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        out = []
        for name, bio in (("Frodo", "A hobbit."), ("Sam", "Gardener.")):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            out.append(ConstrainedSource.objects.create(entity=entity, name=name, description=bio))
        return out

    def test_return_data_prefix_resolves_per_model_field(self):
        """req-grid-traversal-lang-envelope-paths-2: data prefix → per-model row."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.data.description"},
        )
        result = execute_search(search, inputs={})
        bios = {r["description"] for r in result["rows"]}
        assert bios == {"A hobbit.", "Gardener."}

    def test_return_unprefixed_per_model_field_rejected(self):
        """req-grid-traversal-lang-envelope-paths-6: no routing sugar.

        Bare `c.description` is rejected; error message names the explicit form.
        """
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.description"},
        )
        # Error message names the explicit form (e.g. `<var>.data.description`) so
        # the caller knows exactly what to write instead.
        with pytest.raises(SearchExecutionError, match=r"data\.description"):
            execute_search(search, inputs={})

    def test_return_display_prefix_rejected_with_extended_layer_hint(self):
        """req-grid-traversal-lang-envelope-paths-3: display rejected in v1; error names the workaround."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.display.tap_viz.shape"
            },
        )
        with pytest.raises(SearchExecutionError, match=r"extended"):
            execute_search(search, inputs={})

    def test_return_spine_field_works_unprefixed(self):
        """req-grid-traversal-lang-envelope-paths-1: spine fields resolve without prefix."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.name, c.entity_type"
            },
        )
        result = execute_search(search, inputs={})
        assert result["rows"]
        assert all("entity_id" in r and "name" in r and "entity_type" in r for r in result["rows"])

    def test_return_walking_into_spine_field_rejected(self):
        """Spine fields are scalars — `n.name.something` errors clearly."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.name.bogus"},
        )
        with pytest.raises(SearchExecutionError, match=r"data"):
            execute_search(search, inputs={})

    def test_return_walking_into_dimensions_spine_field_rejected(self):
        """RETURN projection is deliberately stricter than WHERE (v1 boundary).

        A multi-step walk into the JSON-typed `dimensions` spine field is a valid
        WHERE predicate (`WHERE c.dimensions.region = ...`), but is NOT a v1 RETURN
        projection. The row-materialization unification routes RETURN through the
        shared, more-permissive resolver; this pins that it must not silently widen
        RETURN to accept it (`req-grid-traversal-lang-envelope-paths`).
        """
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.dimensions.region"},
        )
        with pytest.raises(SearchExecutionError, match=r"walked into"):
            execute_search(search, inputs={})

    def test_return_data_lane_bracket_key_rejected(self):
        """RETURN projection admits dot-steps only in the `data` lane (v1 boundary).

        A bracket-key step (`c.data.tags["team"]`) is accepted by the shared WHERE
        resolver but must be rejected in a v1 RETURN projection — the unification
        must not silently widen it (`req-grid-traversal-lang-envelope-paths`).
        """
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": 'MATCH (c:grid_fixtures__constrained_source) RETURN c.data.tags["team"]'},
        )
        with pytest.raises(SearchExecutionError, match=r"dot-steps"):
            execute_search(search, inputs={})

    def test_return_dotted_path_default_alias_is_last_step(self):
        """When no AS alias is given, the default column name is the last dot-step."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.entity_id, c.data.description"},
        )
        result = execute_search(search, inputs={})
        row = result["rows"][0]
        # `c.data.description` → default key is `bio` (last dot-step), not `data` or `data.description`.
        assert "description" in row


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonReturnProjectionBoundaryEveryShape:
    """req-grid-traversal-exec-row-materialization-16 on every row shape (unified-systems-com/tap#1558).

    The v1 RETURN projection is narrower than WHERE: the `data` lane admits dot-steps only and
    a spine field (including the JSON-typed `dimensions`) is not walked into. Type-scan always
    refused the wider paths; the edge-chain and OPTIONAL MATCH tails resolved RETURN through the
    permissive WHERE resolvers and accepted them. Owner ruling Q11a (2026-12-03): refuse on every
    shape. The refusal fires in the projection loop, before any SQL is issued.
    """

    CHAIN = "MATCH (f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
    # (shape id, query template, variable the path is rooted on)
    SHAPES = [
        ("type-scan", "MATCH (f:grid_fixtures__leaf) RETURN {p} AS v", "f"),
        ("type-scan-aggregate", "MATCH (f:grid_fixtures__leaf) RETURN {p} AS v, COUNT(f) AS n", "f"),
        ("edge-chain-near", CHAIN + "RETURN {p} AS v", "f"),
        ("edge-chain-far", CHAIN + "RETURN {p} AS v", "a"),
        ("edge-chain-aggregate-group-key", CHAIN + "RETURN {p} AS v, COUNT(a) AS n", "f"),
        (
            "optional-match-mandatory-group-key",
            "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
            "RETURN {p} AS v, COUNT(a) AS n",
            "f",
        ),
    ]
    # A leading bracket step (`x["name"]`) was skipped silently by the plain type-scan loop (req-grid-traversal-exec-row-materialization-16).
    REFUSED_PATHS = ['{x}.data.tags["k"]', '{x}.dimensions["zone"]', "{x}.dimensions.zone", '{x}["name"]']

    def _build(self) -> None:
        """One leaf -> node link, each carrying a distinct `tags.k` (no dimensions are needed: refusals run no SQL)."""
        import uuid

        from tap_plugin.grid_fixtures.models import PgLeaf, PgNode

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge

        ambient = get_caller_context()
        assert ambient is not None
        set_caller_context(CallerContext(user=ambient.user, batch_id=str(uuid.uuid4())))
        leaf = Entity.objects.create(entity_type="grid_fixtures__leaf", name="f1")
        PgLeaf.objects.create(entity=leaf, name="f1", tags={"k": "leaf-k"})
        node = Entity.objects.create(entity_type="grid_fixtures__node", name="a1")
        PgNode.objects.create(entity=node, name="a1", tags={"k": "node-k"})
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=leaf,
            to_entity=node,
            edge_type="PG_LINKS__grid_fixtures",
        )

    @staticmethod
    def _run(query: str) -> list[dict[str, Any]]:
        search = Search(search_type="gryphon", root="node", name="ret-boundary", definition={"query": query})
        rows: list[dict[str, Any]] = execute_search(search, inputs={})["rows"]
        return rows

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-16")
    @pytest.mark.parametrize("path", REFUSED_PATHS)
    @pytest.mark.parametrize(("shape", "template", "var"), SHAPES, ids=[s[0] for s in SHAPES])
    def test_wider_than_v1_return_path_is_refused_before_sql(
        self, shape: str, template: str, var: str, path: str
    ) -> None:
        from tap_grid.gryphon import executor

        self._build()
        query = template.format(p=path.format(x=var))
        issued: list[str] = []
        real_materialize = executor.materialize_rows

        def spy(plan: Any) -> Any:
            issued.append(str(plan.queryset.query))
            return real_materialize(plan)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(executor, "materialize_rows", spy)
            with pytest.raises(SearchExecutionError, match=r"dot-step|walked into"):
                self._run(query)
        assert issued == [], f"{shape}: the refusal must fire before the row query is built and run"

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-16")
    @pytest.mark.parametrize("path", REFUSED_PATHS)
    @pytest.mark.parametrize(("shape", "template", "var"), SHAPES, ids=[s[0] for s in SHAPES])
    def test_refused_return_path_issues_no_query(self, shape: str, template: str, var: str, path: str) -> None:
        """The refusal runs above the dispatch fork: nothing reaches the read alias at all."""
        from django.db import connections
        from django.test.utils import CaptureQueriesContext

        from tap_grid.gryphon.executor import READONLY_DB_ALIAS

        self._build()
        with CaptureQueriesContext(connections[READONLY_DB_ALIAS]) as captured:
            with pytest.raises(SearchExecutionError, match=r"dot-step|walked into"):
                self._run(template.format(p=path.format(x=var)))
        assert captured.captured_queries == [], f"{shape}: {[q['sql'] for q in captured.captured_queries]}"

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-16")
    @pytest.mark.parametrize(("shape", "template", "var"), SHAPES, ids=[s[0] for s in SHAPES])
    def test_display_lane_names_the_extended_layer_on_every_shape(self, shape: str, template: str, var: str) -> None:
        """The one gate gives every shape the RETURN-context display message, not the WHERE one."""
        self._build()
        with pytest.raises(SearchExecutionError, match=r"`extended` return layer"):
            self._run(template.format(p=f"{var}.display.tap_viz.shape"))

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-16")
    @pytest.mark.parametrize(("shape", "template", "var"), SHAPES, ids=[s[0] for s in SHAPES])
    def test_dotted_data_path_is_accepted_on_every_shape(self, shape: str, template: str, var: str) -> None:
        """Positive control: the v1 spelling `x.data.tags.k` projects on every shape."""
        self._build()
        rows = self._run(template.format(p=f"{var}.data.tags.k"))
        expected = "node-k" if var == "a" else "leaf-k"
        assert rows, f"{shape}: no rows"
        assert {r["v"] for r in rows} == {expected}, rows


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonTypeScanWhere:
    """Type-scan WHERE filtering — bug fix from samsite landing investigation.

    The type-scan path (`_execute_type_scan`) previously ignored the global
    WHERE clause entirely. Now it applies variable-scoped predicates per
    `_filter_predicate_for_bindings`.
    """

    def _make_characters(self):
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        out = []
        for name, bio in (("Frodo", "A hobbit."), ("Sam", "Gardener."), ("Aragorn", "King.")):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            out.append(ConstrainedSource.objects.create(entity=entity, name=name, description=bio))
        return out

    def test_where_filter_on_spine_field(self):
        """WHERE on a spine field (n.name) filters the type-scan correctly."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": 'MATCH (c:grid_fixtures__constrained_source) WHERE c.name = "Frodo" RETURN c.entity_id, c.name'
            },
        )
        result = execute_search(search, inputs={})
        names = {r["name"] for r in result["rows"]}
        assert names == {"Frodo"}

    def test_where_filter_on_data_lane_per_model_field(self):
        """WHERE on n.data.description filters the type-scan via per-model row access."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": 'MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description = "Gardener." RETURN c.entity_id, c.name'
            },
        )
        result = execute_search(search, inputs={})
        names = {r["name"] for r in result["rows"]}
        assert names == {"Sam"}

    def test_where_with_param_binding(self):
        """WHERE with $param resolves against runtime inputs."""
        self._make_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) WHERE c.name = $target RETURN c.entity_id, c.name"
            },
        )
        result = execute_search(search, inputs={"target": "Aragorn"})
        names = {r["name"] for r in result["rows"]}
        assert names == {"Aragorn"}

    def test_where_only_applies_to_matching_variable(self):
        """In multi-MATCH, WHERE comparisons only apply to the MATCH that binds the variable.

        Reproduces the samsite-landing-page pattern: an `aws_account`-style
        MATCH using variable `account` is unaffected by a WHERE clause on
        `n.data.tags.Project`, because the WHERE references `n` (which the
        account MATCH does not bind).

        Two type-scan MATCH clauses on different entity types. The
        `realm`-targeted MATCH is unfiltered (the WHERE references `c`,
        not `r`); the `character`-targeted MATCH is filtered. Graph
        envelope return so the dedup key is reliably present.
        """
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        self._make_characters()
        # A different entity type that won't be touched by the WHERE.
        realm = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Middle-earth")
        from tap_plugin.grid_fixtures.models import NestingContainer  # noqa: PLC0415

        NestingContainer.objects.create(entity=realm, name="Middle-earth")

        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": (
                    "MATCH (r:grid_fixtures__nesting_container) "
                    "MATCH (c:grid_fixtures__constrained_source) "
                    'WHERE c.name = "Frodo"'
                )
            },
        )
        result = execute_search(search, inputs={})
        names = {n["name"] for n in result["nodes"]}
        # WHERE on `c.name = "Frodo"` filters character scan to just Frodo.
        # WHERE doesn't reference `r`, so the realm scan returns
        # Middle-earth unfiltered. Sam and Aragorn are excluded.
        assert "Frodo" in names
        assert "Middle-earth" in names
        assert "Sam" not in names
        assert "Aragorn" not in names


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonDimensionsMultiStep:
    """JSON-typed spine field multi-step access — req-grid-traversal-lang-envelope-paths.

    `dimensions` is the only JSON-typed spine field today. Multi-step access
    (`n.dimensions.<key>`) walks into the JSON via Django nested-key lookup.
    """

    def _make_characters_with_dimensions(self):
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        results = []
        for name, region in (("Frodo", "shire"), ("Sam", "shire"), ("Aragorn", "gondor")):
            entity = Entity.objects.create(
                entity_type="grid_fixtures__constrained_source", name=name, dimensions=stamp(None, {"region": region})
            )
            results.append(ConstrainedSource.objects.create(entity=entity, name=name, description=""))
        return results

    def test_dimensions_dot_access_filters(self):
        """WHERE on n.dimensions.<key> filters by spine JSON value."""
        self._make_characters_with_dimensions()
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": 'MATCH (c:grid_fixtures__constrained_source) WHERE c.dimensions.region = "shire" RETURN c.entity_id, c.name'
            },
        )
        result = execute_search(search, inputs={})
        names = {r["name"] for r in result["rows"]}
        assert names == {"Frodo", "Sam"}

    def test_dimensions_bracket_key_access_filters(self):
        """Bracket-key syntax also works for dimension keys with special chars."""
        # Add a dimension with a dotted key — common in TAP conventions
        # ("tap.graph", "tap.system", etc.).
        self._make_characters_with_dimensions()
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        entity = Entity.objects.create(
            entity_type="grid_fixtures__constrained_source",
            name="Gollum",
            dimensions=stamp(None, {"tap.graph": "web"}),
        )
        ConstrainedSource.objects.create(entity=entity, name="Gollum", description="")

        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": (
                    'MATCH (c:grid_fixtures__constrained_source) WHERE c.dimensions["tap.graph"] = "web" '
                    "RETURN c.entity_id, c.name"
                )
            },
        )
        result = execute_search(search, inputs={})
        names = {r["name"] for r in result["rows"]}
        assert names == {"Gollum"}

    # ------------------------------------------------------------------
    # B2 — a multi-step path into `dimensions` is REFUSED
    # ------------------------------------------------------------------
    #
    # TAP dimension keys ARE dotted by house convention (`tap.cloud`,
    # `git.host`, `deployment.environment.<env>`), and `Entity.dimensions`
    # is a FLAT object by construction (req-grid-dimension-em: "Flat Object
    # — use a flat JSON object, not nested namespace objects"; "Namespaced
    # Keys — use namespaced keys separated by `.`").
    #
    # A dot in a Gryphon property path means "one level deeper", so those two
    # facts collide. Previously `n.dimensions.tap.cloud` lowered to a nested
    # lookup, and under 3VL the missing path is NULL — the query was accepted
    # and returned a clean, alarmless zero rows.
    #
    # George ruled option (a) on 2026-09-23 (`Issue# 781 - tap`,
    # `req-grid-dimension-query-form`): a path of MORE THAN ONE step after
    # `dimensions` raises an error naming the bracketed form, and the dotted
    # text is NEVER reinterpreted as a whole key. One step is legal in either
    # spelling. These tests pin all three ACIDs.

    def _make_dotted_dimension_entity(self) -> None:
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        current = get_caller_context()
        assert current is not None and current.user is not None
        ctx = CallerContext(user=current.user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        entity = Entity.objects.create(
            entity_type="grid_fixtures__constrained_source",
            name="Smaug",
            dimensions=stamp(None, {"dcom": "design", "tap.cloud": "aws"}),
        )
        ConstrainedSource.objects.create(entity=entity, name="Smaug", description="")

    def _rows(self, where: str) -> set[str]:
        search = Search(
            search_type="gryphon",
            root="node",
            name="t",
            definition={
                "query": (f"MATCH (c:grid_fixtures__constrained_source) WHERE {where} " "RETURN c.entity_id, c.name")
            },
        )
        return {r["name"] for r in execute_search(search, inputs={})["rows"]}

    # --- ACID -1: the bracketed form matches --------------------------------

    @pytest.mark.spec("req-grid-dimension-query-form-1")
    def test_bracketed_dotted_key_is_not_null(self) -> None:
        """`c.dimensions["tap.cloud"] IS NOT NULL` finds the flat key."""
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions["tap.cloud"] IS NOT NULL') == {"Smaug"}

    @pytest.mark.spec("req-grid-dimension-query-form-1")
    def test_bracketed_dotted_key_equality(self) -> None:
        """`c.dimensions["tap.cloud"] = "aws"` matches the flat key."""
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions["tap.cloud"] = "aws"') == {"Smaug"}

    @pytest.mark.spec("req-grid-dimension-query-form-1")
    def test_bracketed_dotted_key_non_matching_value_is_empty(self) -> None:
        """Non-vacuity pin: the bracketed form must also be able to NOT match."""
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions["tap.cloud"] = "gcp"') == set()

    @pytest.mark.spec("req-grid-dimension-query-form-1")
    def test_absent_bracketed_key_is_null_not_an_error(self) -> None:
        """A key the entity does not carry is absent, not an error."""
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions["tap.region"] IS NOT NULL') == set()

    # --- one step stays legal in either spelling ----------------------------

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_single_dot_step_dimension_key_still_works(self) -> None:
        """One step names one key and is unambiguous, so `.dcom` keeps working.

        The refusal begins at the SECOND step. This is the boundary pin: without
        it, a fix that refused every dot-step would look correct.
        """
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions.dcom = "design"') == {"Smaug"}

    # --- ACID -2: more than one step raises, naming the bracketed form ------

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_dotted_path_raises_naming_the_bracketed_form(self) -> None:
        """`c.dimensions.tap.cloud` raises, and the message names `["tap.cloud"]`."""
        self._make_dotted_dimension_entity()
        with pytest.raises(SearchExecutionError) as excinfo:
            self._rows("c.dimensions.tap.cloud IS NOT NULL")
        message = str(excinfo.value)
        assert '["tap.cloud"]' in message, message

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_dotted_path_raises_on_equality_too(self) -> None:
        """The refusal is not predicate-specific — equality raises as well."""
        self._make_dotted_dimension_entity()
        with pytest.raises(SearchExecutionError, match=r'\["tap\.cloud"\]'):
            self._rows('c.dimensions.tap.cloud = "aws"')

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_three_segment_dotted_path_raises(self) -> None:
        """House keys go three deep (`deployment.environment.prod`) — still refused."""
        self._make_dotted_dimension_entity()
        with pytest.raises(SearchExecutionError) as excinfo:
            self._rows("c.dimensions.deployment.environment.prod IS NOT NULL")
        assert '["deployment.environment.prod"]' in str(excinfo.value)

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_multi_step_bracket_path_also_raises(self) -> None:
        """`dimensions["tap"]["cloud"]` is two steps into a flat object — refused.

        `req-grid-dimension-query-form-2` counts STEPS, not dots. `dimensions`
        holds no nested object, so a second step is meaningless whichever way it
        is spelled, and admitting the bracketed nesting while refusing the dotted
        one would just relocate the silent-zero-rows bug.
        """
        self._make_dotted_dimension_entity()
        with pytest.raises(SearchExecutionError):
            self._rows('c.dimensions["tap"]["cloud"] IS NOT NULL')

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_mixed_bracket_then_dot_path_raises(self) -> None:
        """`dimensions["tap"].cloud` is also two steps, so it is refused too."""
        self._make_dotted_dimension_entity()
        with pytest.raises(SearchExecutionError):
            self._rows('c.dimensions["tap"].cloud IS NOT NULL')

    # --- ACID -3: never reinterpreted ---------------------------------------

    @pytest.mark.spec("req-grid-dimension-query-form-3")
    def test_dotted_path_is_never_reinterpreted_as_the_whole_key(self) -> None:
        """The refused spelling must NOT fall back to the key the bracket form finds.

        This is the ACID that separates the ruling from the rival design. The
        bracketed form matches Smaug; the dotted form must raise rather than
        quietly return the same row.
        """
        self._make_dotted_dimension_entity()
        assert self._rows('c.dimensions["tap.cloud"] = "aws"') == {"Smaug"}
        with pytest.raises(SearchExecutionError):
            self._rows('c.dimensions.tap.cloud = "aws"')

    # --- both dispatch sites refuse (the strongest pin) ---------------------

    @staticmethod
    def _capture(query: str) -> list[tuple[str, str, str]]:
        from tap_grid.gryphon.executor import explain_gryphon_raw

        cap = explain_gryphon_raw(query, {})["sql"]
        assert cap.statements, "vacuous capture — no SQL emitted, so nothing is proven"
        # psycopg wraps JSON params in `Jsonb`, which has no `__eq__`; compare its repr.
        return [(st.stage, st.sql, repr(st.params)) for st in cap.statements]

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_type_scan_site_refuses_the_dotted_path(self) -> None:
        """Dispatch site 1 — the type-scan lowering raises rather than emitting SQL."""
        with pytest.raises(SearchExecutionError):
            self._capture(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.dimensions.tap.cloud = "aws" RETURN c.entity_id'
            )

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    def test_chain_site_refuses_the_dotted_path(self) -> None:
        """Dispatch site 2 — `_orm_path_for_envelope_path`, reached through a chain.

        Two independent call sites lower this path. A fix applied to one and not
        the other would leave the silent-zero-rows bug alive on the other, so
        each is pinned separately.
        """
        with pytest.raises(SearchExecutionError):
            self._capture(
                "MATCH (c:grid_fixtures__constrained_source)-[:REFERENCES]->(d) "
                'WHERE c.dimensions.tap.cloud = "aws" RETURN c.entity_id'
            )

    def test_bracketed_form_still_emits_sql_at_the_type_scan_site(self) -> None:
        """Counterpart pin: the refusal must not have broken the correct spelling."""
        captured = self._capture(
            'MATCH (c:grid_fixtures__constrained_source) WHERE c.dimensions["tap.cloud"] = "aws" RETURN c.entity_id'
        )
        from tap_grid.dimension_names import storage_key

        # The name compiles to the declared node's id (req-grid-dimension-names), then the value.
        assert any(storage_key("tap.cloud") in params for _stage, _sql, params in captured), captured


# ---------------------------------------------------------------------------
# TestSearchModelGryphon — Search.validate() gryphon branch
# ---------------------------------------------------------------------------


class TestSearchModelGryphon:
    def test_valid_gryphon_search_validates_ok(self):
        s = Search(
            name="Test",
            search_type="gryphon",
            root="node",
            definition={"query": HUB_SPOKE_QUERY},
        )
        # Should not raise.
        s.validate()

    def test_string_query_validates_ok(self):
        s = Search(
            name="Test",
            search_type="gryphon",
            root="node",
            definition={"query": HUB_SPOKE_QUERY_STR},
        )
        s.validate()

    def test_missing_query_key_raises(self):
        s = Search(
            name="Test",
            search_type="gryphon",
            root="node",
            definition={},
        )
        with pytest.raises(ValidationError) as exc_info:
            s.validate()
        assert "query" in str(exc_info.value)

    def test_invalid_query_syntax_raises(self):
        s = Search(
            name="Test",
            search_type="gryphon",
            root="node",
            definition={"query": "MATCH ("},
        )
        with pytest.raises(ValidationError) as exc_info:
            s.validate()
        assert "parse" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# TestSearchServiceGryphon — execute_search dispatch
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestSearchServiceGryphon:
    @pytest.mark.spec("req-grid-traversal-exec-pipeline-4")
    def test_gryphon_dispatch_returns_canonical_envelope(self):
        """req-grid-traversal-exec-pipeline-4: results normalized into canonical envelope."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        hub = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Bilbo")

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": HUB_SPOKE_QUERY},
        )
        result = execute_search(search, inputs={"entity_id": str(hub.pk)})

        assert "nodes" in result
        assert "edges" in result
        assert "info" in result
        assert "warnings" in result
        assert result["info"]["search_type"] == "gryphon"

    def test_unknown_search_type_raises(self):
        search = Search(
            name="Bad",
            search_type="unknown",
            root="node",
            definition={},
        )
        with pytest.raises(SearchExecutionError, match="Unknown search_type"):
            execute_search(search, inputs={})


# ---------------------------------------------------------------------------
# TestGryphonEdgeTypeScan — edge-type scan execution mode
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonEdgeTypeScan:
    def _setup_realm_locations(self):
        """Create realm→location NESTING_LINK__grid_fixtures edges for testing."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        realm = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Middle-earth")
        mordor = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Mordor")
        gondor = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Gondor")
        frodo = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")

        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=realm,
            to_entity=mordor,
            edge_type="NESTING_LINK__grid_fixtures",
        )
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=realm,
            to_entity=gondor,
            edge_type="NESTING_LINK__grid_fixtures",
        )
        # A non-matching edge type to verify filtering.
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=frodo,
            to_entity=mordor,
            edge_type="CONSTRAINED_LINK__grid_fixtures",
        )
        return realm, mordor, gondor, frodo

    def test_edge_type_scan_returns_matching_edges(self):
        """Edge-type scan returns all edges of the given type with correct endpoints."""
        realm, mordor, gondor, _frodo = self._setup_realm_locations()

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={
                "query": "MATCH (r:grid_fixtures__nesting_container)-[e:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)"
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        assert str(realm.pk) in node_ids
        assert str(mordor.pk) in node_ids
        assert str(gondor.pk) in node_ids
        assert len(result["edges"]) == 2

    def test_edge_type_scan_filters_by_endpoint_type(self):
        """Only edges with matching endpoint types are returned."""
        _realm, _mordor, _gondor, frodo = self._setup_realm_locations()

        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={
                "query": "MATCH (r:grid_fixtures__nesting_container)-[e:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)"
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        # Frodo is not a realm or location endpoint of NESTING_LINK__grid_fixtures.
        assert str(frodo.pk) not in node_ids

    def test_edge_type_scan_inbound_direction(self):
        """Inbound edge-type scan reverses endpoint label mapping."""
        realm, mordor, gondor, _frodo = self._setup_realm_locations()

        # Inbound: left_node matches to_entity, right_node matches from_entity.
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={
                "query": "MATCH (l:grid_fixtures__constrained_target)<-[e:NESTING_LINK__grid_fixtures]-(r:grid_fixtures__nesting_container)"
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        assert str(realm.pk) in node_ids
        assert str(mordor.pk) in node_ids
        assert str(gondor.pk) in node_ids
        assert len(result["edges"]) == 2


# ---------------------------------------------------------------------------
# TestGryphonUnion — multiple MATCH clauses with UNION merge
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonUnion:
    def _setup_graph(self) -> tuple[Entity, Entity, Entity, Entity]:
        """Create a small graph with realm, locations, characters, and artifacts.

        Annotated so its callers are not untyped calls under the mypy ratchet —
        the three shape-8 tests pushed ``no-untyped-call`` past the baseline
        (PR# 437 - tap gate), and typing the helper moves the count DOWN instead.
        """
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        realm = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Middle-earth")
        mordor = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Mordor")
        frodo = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        ring = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="The One Ring")

        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=realm,
            to_entity=mordor,
            edge_type="NESTING_LINK__grid_fixtures",
        )
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=frodo,
            to_entity=mordor,
            edge_type="CONSTRAINED_LINK__grid_fixtures",
        )
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=frodo,
            to_entity=ring,
            edge_type="SCHEMA_LINK__grid_fixtures",
        )
        return realm, mordor, frodo, ring

    def test_two_match_clauses_merged(self):
        """Two MATCH clauses return merged, deduplicated results — UNION, not a join.

        Pins ``req-grid-traversal-lang-shape-5``. The two clauses here bind entirely
        disjoint variables and every node from both comes back, which is the union
        semantics Cypher would not give you: there, the second MATCH would compose
        against the first. Open question at tap#433; see *Multiple MATCH — Union, Not
        Composition* in ``spec-grid-traversal-language.md``.
        """
        realm, mordor, frodo, ring = self._setup_graph()

        query = [
            "MATCH (r:grid_fixtures__nesting_container)-[e1:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)",
            "MATCH (c:grid_fixtures__constrained_source)-[e2:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint)",
        ]
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": query},
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        assert str(realm.pk) in node_ids
        assert str(mordor.pk) in node_ids
        assert str(frodo.pk) in node_ids
        assert str(ring.pk) in node_ids
        assert len(result["edges"]) == 2

    def test_shared_nodes_deduplicated(self):
        """Nodes appearing in multiple clause results are not duplicated.

        The dedup half of ``req-grid-traversal-lang-shape-5``: the union is by
        ``entity_id``, so a node reached by two clauses appears once. tap#433.
        """
        realm, mordor, frodo, ring = self._setup_graph()

        # Both clauses will return Mordor (as location in NESTING_LINK__grid_fixtures and as target in CONSTRAINED_LINK__grid_fixtures).
        query = [
            "MATCH (r:grid_fixtures__nesting_container)-[e1:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)",
            "MATCH (c:grid_fixtures__constrained_source)-[e2:CONSTRAINED_LINK__grid_fixtures]->(l2:grid_fixtures__constrained_target)",
        ]
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": query},
        )
        result = execute_search(search, inputs={})

        node_ids = [n["entity_id"] for n in result["nodes"]]
        # Mordor should appear exactly once despite being in both results.
        assert node_ids.count(str(mordor.pk)) == 1

    def test_four_clause_saga_shape(self):
        """Full four-clause query shape matching the saga demo pattern."""
        realm, mordor, frodo, ring = self._setup_graph()

        query = [
            "MATCH (r:grid_fixtures__nesting_container)-[e1:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)",
            "MATCH (l2:grid_fixtures__constrained_target)-[e2:NESTING_LINK__grid_fixtures]->(l3:grid_fixtures__constrained_target)",
            "MATCH (c:grid_fixtures__constrained_source)-[e3:CONSTRAINED_LINK__grid_fixtures]->(loc:grid_fixtures__constrained_target)",
            "MATCH (c2:grid_fixtures__constrained_source)-[e4:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint)",
        ]
        search = Search(
            search_type="gryphon",
            root="node",
            name="test",
            definition={"query": query},
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        # All four entity types should be represented.
        assert str(realm.pk) in node_ids
        assert str(mordor.pk) in node_ids
        assert str(frodo.pk) in node_ids
        assert str(ring.pk) in node_ids

    def test_variable_bound_in_two_match_clauses_rejected(self):
        """A node variable reused across MATCH clauses is refused, not unioned.

        The fence tap#433 ruled (``req-grid-traversal-lang-shape-8``): under union
        the second ``l`` would be a fresh scan, never a join back, and a Cypher
        reader would get a silent superset. The message names the variable, both
        clauses, and the remedy.
        """
        self._setup_graph()

        query = [
            "MATCH (r:grid_fixtures__nesting_container)-[e1:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)",
            "MATCH (l:grid_fixtures__constrained_target)-[e2:NESTING_LINK__grid_fixtures]->(l3:grid_fixtures__constrained_target)",
        ]
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        with pytest.raises(SearchExecutionError, match="'l' is bound in MATCH clause 1 and again in MATCH clause 2"):
            execute_search(search, inputs={})

    def test_edge_variable_bound_in_two_match_clauses_rejected(self):
        """The fence covers edge variables too — ``e1`` in both clauses is refused."""
        self._setup_graph()

        query = [
            "MATCH (r:grid_fixtures__nesting_container)-[e1:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)",
            "MATCH (c:grid_fixtures__constrained_source)-[e1:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint)",
        ]
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        with pytest.raises(SearchExecutionError, match="'e1' is bound in MATCH clause 1 and again in MATCH clause 2"):
            execute_search(search, inputs={})

    def test_fence_does_not_reach_optional_match_or_not_exists(self):
        """OPTIONAL MATCH and NOT EXISTS share variables with the mandatory MATCH by
        design (the left join, the correlation); the fence walks mandatory clauses
        only, so BOTH still execute and reach their own dispatch. Each half runs a
        query here — a test that only named the carve-out would not pin it (Grok
        seat on PR# 437 - tap)."""
        from tap_plugin.grid_fixtures.models import ConstrainedSource

        realm, mordor, frodo, ring = self._setup_graph()
        # The union fixture creates bare Entities; OPTIONAL MATCH's mandatory half is a
        # type scan over the domain model, so Frodo needs a backing row to be found.
        ConstrainedSource.objects.create(entity=frodo, name="Frodo", description="Frodo bio")

        # OPTIONAL MATCH re-binds the mandatory anchor `c` — that IS the left join.
        optional = (
            "MATCH (c:grid_fixtures__constrained_source) "
            "OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "RETURN c.entity_id AS character, COUNT(a) AS wielded"
        )
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": optional})
        rows = {r["character"]: r["wielded"] for r in execute_search(search, inputs={})["rows"]}
        assert rows[str(frodo.pk)] == 1

        # NOT EXISTS re-binds the outer `a` — that IS the correlation.
        correlated = (
            "MATCH (c:grid_fixtures__constrained_source)-[e:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "NOT EXISTS { MATCH (x:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(a) }"
        )
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": correlated})
        result = execute_search(search, inputs={})
        assert str(ring.pk) in {n["entity_id"] for n in result["nodes"]}


# ---------------------------------------------------------------------------
# TestGryphonV2Extensions — multi-hop-aggregation spec coverage
#   - NOT EXISTS grammar and correlation
#   - COUNT aggregation + implicit GROUP BY
#   - Edge pattern without a variable: -[:TYPE]-> (regression)
#   - rows envelope field
# ---------------------------------------------------------------------------


class TestGryphonV2ParserExtensions:
    """Parser coverage for the multi-hop-aggregation extension."""

    def test_edge_pattern_without_variable_parses_as_edge_type(self):
        """-[:TYPE]-> (no variable) must bind edge_type, not variable."""
        ast = parse_gryphon("MATCH (a)-[:NESTING_LINK__grid_fixtures]->(b)")
        edge = ast.match_clauses[0].patterns[0].edges[0]
        assert edge.variable is None
        assert edge.edge_type == "NESTING_LINK__grid_fixtures"
        assert edge.direction == "out"

    def test_count_aggregate_in_return(self):
        """COUNT(var) AS alias produces an AggregateReturnItem."""
        from tap_grid.gryphon.ast_nodes import AggregateReturnItem

        ast = parse_gryphon("MATCH (a)-[:R]->(b) RETURN a.entity_id AS id, COUNT(b) AS n")
        items = ast.return_clause.items
        assert items is not None and len(items) == 2
        assert any(isinstance(i, AggregateReturnItem) for i in items)
        agg = next(i for i in items if isinstance(i, AggregateReturnItem))
        assert agg.aggregate.function == "count"
        assert agg.aggregate.argument.variable == "b"
        assert agg.alias == "n"

    def test_not_exists_clause_parses(self):
        """NOT EXISTS { MATCH ... WHERE ... } is a recognized top-level clause."""
        q = (
            "MATCH (a)-[:R1]->(b) "
            'NOT EXISTS { MATCH (c)-[:R2]->(b) WHERE c.entity_type = "grid_fixtures__constrained_source" } '
            "RETURN a.entity_id, COUNT(b) AS n"
        )
        ast = parse_gryphon(q)
        assert len(ast.not_exists_clauses) == 1
        nec = ast.not_exists_clauses[0]
        assert len(nec.match_clause.patterns) == 1
        assert nec.where_clause is not None


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonV2Executor:
    """Executor coverage for COUNT + GROUP BY, NOT EXISTS, and the rows envelope."""

    def _setup_wielders(self) -> tuple[Any, ...]:
        """Three characters wielding artifacts (some multi-wielders), for GROUP BY tests."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        frodo = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        sam = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Sam")
        aragorn = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Aragorn")

        ring = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="One Ring")
        sting = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="Sting")
        anduril = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="Anduril")

        for src, tgt in [(frodo, ring), (frodo, sting), (sam, sting), (aragorn, anduril)]:
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=src,
                to_entity=tgt,
                edge_type="SCHEMA_LINK__grid_fixtures",
            )
        return frodo, sam, aragorn, ring, sting, anduril

    def test_count_with_group_by_produces_rows(self):
        """COUNT(artifact) grouped by wielder produces one row per wielder with correct count."""
        frodo, sam, aragorn, *_ = self._setup_wielders()

        search = Search(
            search_type="gryphon",
            root="node",
            name="wielder-counts",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
                    "RETURN c.entity_id AS wielder, COUNT(a) AS count"
                )
            },
        )
        result = execute_search(search, inputs={})
        assert "rows" in result
        rows = {r["wielder"]: r["count"] for r in result["rows"]}
        assert rows[str(frodo.pk)] == 2  # ring + sting
        assert rows[str(sam.pk)] == 1  # sting
        assert rows[str(aragorn.pk)] == 1  # anduril

    def test_not_exists_excludes_correlated_rows(self):
        """NOT EXISTS filters out outer rows whose shared var matches an inner pattern."""
        frodo, sam, aragorn, ring, sting, anduril = self._setup_wielders()

        # Find characters wielding artifacts that Sam does NOT also wield.
        # Sam wields Sting. So expected: Frodo (wields ring AND sting; sting excluded → only ring)
        # and Aragorn (wields anduril, Sam doesn't). Sam himself is not returned because of
        # the anti-join — but actually the anti-join filters on shared artifact not on character.
        # Redo: the query asks "for each outer (c, a) where c wields a, exclude if Sam also
        # wields a." So Frodo-Ring stays (Sam doesn't wield ring), Frodo-Sting excluded,
        # Sam-Sting excluded, Aragorn-Anduril stays.
        # Grouped by c: Frodo=1 (ring), Aragorn=1 (anduril). Sam has no surviving artifacts.
        search = Search(
            search_type="gryphon",
            root="node",
            name="not-wielded-by-sam",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
                    "NOT EXISTS { "
                    "  MATCH (sam:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(a) "
                    '  WHERE sam.name = "Sam" '
                    "} "
                    "RETURN c.entity_id AS wielder, COUNT(a) AS count"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["wielder"]: r["count"] for r in result["rows"]}
        assert rows.get(str(frodo.pk)) == 1
        assert rows.get(str(aragorn.pk)) == 1
        # Sam is excluded entirely — his only wield (Sting) was anti-joined out.
        assert str(sam.pk) not in rows

    def test_envelope_contains_rows_key(self):
        """Aggregating queries surface the `rows` key in the canonical envelope."""
        self._setup_wielders()

        search = Search(
            search_type="gryphon",
            root="node",
            name="aggregate",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
                    "RETURN c.entity_id AS wielder, COUNT(a) AS count"
                )
            },
        )
        result = execute_search(search, inputs={})
        assert "rows" in result
        assert isinstance(result["rows"], list)
        assert all("wielder" in r and "count" in r for r in result["rows"])

    # ------------------------------------------------------------------
    # Multi-hop executor coverage — req-grid-gryphon-multihop-{1,2,3}
    # ------------------------------------------------------------------

    def _setup_three_layer_chain(self):
        """Characters own realms which contain locations — a 3-layer chain."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        frodo = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        aragorn = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Aragorn")

        shire = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Shire")
        gondor = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Gondor")
        arnor = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Arnor")

        hobbiton = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Hobbiton")
        buckland = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Buckland")
        minas_tirith = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Minas Tirith")
        annuminas = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="Annuminas")

        # ConstrainedSource OWNS realm.
        for src, tgt in [(frodo, shire), (aragorn, gondor), (aragorn, arnor)]:
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=src,
                to_entity=tgt,
                edge_type="OWNS",
            )
        # NestingContainer NESTING_LINK__grid_fixtures location.
        for src, tgt in [
            (shire, hobbiton),
            (shire, buckland),
            (gondor, minas_tirith),
            (arnor, annuminas),
        ]:
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=src,
                to_entity=tgt,
                edge_type="NESTING_LINK__grid_fixtures",
            )
        return {
            "frodo": frodo,
            "aragorn": aragorn,
            "shire": shire,
            "gondor": gondor,
            "arnor": arnor,
            "hobbiton": hobbiton,
            "buckland": buckland,
            "minas_tirith": minas_tirith,
            "annuminas": annuminas,
        }

    def test_two_hop_chain_counts_leaf_per_root(self):
        """req-grid-gryphon-multihop-1: 2-hop chain with COUNT groups correctly."""
        e = self._setup_three_layer_chain()

        # For each character, count locations reachable via owned realms.
        search = Search(
            search_type="gryphon",
            root="node",
            name="two-hop",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS]->(r:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    "RETURN c.entity_id AS character, COUNT(l) AS locations"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["character"]: r["locations"] for r in result["rows"]}
        # Frodo owns Shire (2 locations: Hobbiton, Buckland).
        # Aragorn owns Gondor (1) + Arnor (1) = 2 locations total.
        assert rows[str(e["frodo"].pk)] == 2
        assert rows[str(e["aragorn"].pk)] == 2

    def test_two_hop_chain_with_no_anchor_warning(self):
        """req-grid-gryphon-multihop: no WHERE anchor on a multi-hop emits a warning."""
        self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="no-anchor",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS]->(r:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    "RETURN c.entity_id AS id, COUNT(l) AS n"
                )
            },
        )
        result = execute_search(search, inputs={})
        # Warning attached by the advanced executor (service layer promotes via envelope).
        assert "multi_hop_no_anchor" in result.get("warnings", {})

    def test_two_hop_intermediate_label_filters(self):
        """req-grid-gryphon-multihop-3: intermediate label acts as a type filter."""
        e = self._setup_three_layer_chain()

        # Same chain but label the intermediate — results should be identical because
        # every realm-typed entity is in fact a realm. Exercises the label pass-through.
        search = Search(
            search_type="gryphon",
            root="node",
            name="labeled-middle",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS]->(r:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    'WHERE c.name = "Frodo" '
                    "RETURN c.entity_id AS character, COUNT(l) AS locations"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["character"]: r["locations"] for r in result["rows"]}
        assert rows[str(e["frodo"].pk)] == 2
        assert str(e["aragorn"].pk) not in rows

    def test_two_hop_with_mixed_directions(self):
        """req-grid-gryphon-multihop-2: each hop's direction is honored independently.

        Pattern: (l:grid_fixtures__constrained_target)<-[:NESTING_LINK__grid_fixtures]-(r:grid_fixtures__nesting_container)<-[:OWNS]-(c:grid_fixtures__constrained_source)
        Reads the same edges backwards — locations → realms → owning characters.
        """
        e = self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="mixed-dir",
            definition={
                "query": (
                    "MATCH (l:grid_fixtures__constrained_target)<-[:NESTING_LINK__grid_fixtures]-(r:grid_fixtures__nesting_container)<-[:OWNS]-(c:grid_fixtures__constrained_source) "
                    "RETURN c.entity_id AS character, COUNT(l) AS locations"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["character"]: r["locations"] for r in result["rows"]}
        assert rows[str(e["frodo"].pk)] == 2
        assert rows[str(e["aragorn"].pk)] == 2

    def test_two_hop_outer_with_not_exists_correlation(self):
        """req-grid-gryphon-not-exists: NOT EXISTS correlated on a variable from a 2-hop outer."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        e = self._setup_three_layer_chain()

        # Flag one location as "restricted" via an edge from a separate guard entity.
        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        guard = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Guard")
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=guard,
            to_entity=e["minas_tirith"],
            edge_type="RESTRICTS",
        )

        # Count per character the locations they reach via a realm — excluding any
        # location restricted by some guard character.
        search = Search(
            search_type="gryphon",
            root="node",
            name="two-hop-not-exists",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS]->(r:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    "NOT EXISTS { MATCH (g:grid_fixtures__constrained_source)-[:RESTRICTS]->(l) } "
                    "RETURN c.entity_id AS character, COUNT(l) AS locations"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["character"]: r["locations"] for r in result["rows"]}
        # Frodo: 2 (Shire contains Hobbiton, Buckland) — neither restricted.
        assert rows[str(e["frodo"].pk)] == 2
        # Aragorn: would be 2 (Minas Tirith, Annuminas) but Minas Tirith is restricted → 1.
        assert rows[str(e["aragorn"].pk)] == 1

    def test_multi_hop_inner_not_exists(self):
        """req-grid-gryphon-not-exists: NOT EXISTS inner pattern itself is multi-hop."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        e = self._setup_three_layer_chain()

        # Set up a 2-hop restriction chain: one guard → restriction → minas tirith.
        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        high_guard = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="HighGuard")
        restriction = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="Restriction Seal")
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=high_guard,
            to_entity=restriction,
            edge_type="ISSUES",
        )
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=restriction,
            to_entity=e["minas_tirith"],
            edge_type="SEALS",
        )

        # Outer single-hop: character owns realm. Inner NOT EXISTS is a 2-hop chain.
        # Want: count characters whose owned realm contains NO location that is
        # sealed via a 2-hop restriction chain.
        search = Search(
            search_type="gryphon",
            root="node",
            name="multi-hop-inner-not-exists",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS]->(r:grid_fixtures__nesting_container)-[:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    "NOT EXISTS { "
                    "  MATCH (g:grid_fixtures__constrained_source)-[:ISSUES]->(sr:grid_fixtures__nesting_container)-[:SEALS]->(l) "
                    "} "
                    "RETURN c.entity_id AS character, COUNT(l) AS locations"
                )
            },
        )
        result = execute_search(search, inputs={})
        rows = {r["character"]: r["locations"] for r in result["rows"]}
        # Frodo: 2 locations, none sealed → 2
        assert rows[str(e["frodo"].pk)] == 2
        # Aragorn: 2 locations, Minas Tirith sealed → 1
        assert rows[str(e["aragorn"].pk)] == 1

    def test_variable_length_edge_rejected(self):
        """req-grid-gryphon-multihop-4: variable-length edges parse but executor rejects."""
        self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="var-length",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[:OWNS*1..3]->(r:grid_fixtures__nesting_container) "
                    "RETURN c.entity_id AS id, COUNT(r) AS n"
                )
            },
        )
        with pytest.raises(SearchExecutionError, match="[Vv]ariable-length"):
            execute_search(search, inputs={})

    def test_two_hop_no_return_graph_envelope(self):
        """req-grid-gryphon-multihop-envelope-1: omitted RETURN returns all nodes and edges."""
        e = self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="envelope-all",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[e1:OWNS]->(r:grid_fixtures__nesting_container)-[e2:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)"
                )
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        # All 9 entities in the chain should be present.
        for name in (
            "frodo",
            "aragorn",
            "shire",
            "gondor",
            "arnor",
            "hobbiton",
            "buckland",
            "minas_tirith",
            "annuminas",
        ):
            assert str(e[name].pk) in node_ids, f"{name} missing from nodes"

        # Edges: 3 OWNS + 4 NESTING_LINK__grid_fixtures = 7
        assert len(result["edges"]) == 7
        edge_types = {edg["data"]["edge_type"] for edg in result["edges"]}
        assert edge_types == {"OWNS", "NESTING_LINK__grid_fixtures"}

        # rows should be empty for graph envelope
        assert result["rows"] == []

    def test_two_hop_bare_variable_return_graph_envelope(self):
        """req-grid-gryphon-multihop-envelope-2: RETURN with bare variables returns named entities."""
        e = self._setup_three_layer_chain()

        # Only request the character and location — skip the intermediate realm.
        search = Search(
            search_type="gryphon",
            root="node",
            name="envelope-selected",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[e1:OWNS]->(r:grid_fixtures__nesting_container)-[e2:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    "RETURN c, l"
                )
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        # Characters and locations should be present.
        assert str(e["frodo"].pk) in node_ids
        assert str(e["aragorn"].pk) in node_ids
        assert str(e["hobbiton"].pk) in node_ids
        # Realms should NOT be in nodes (not requested).
        assert str(e["shire"].pk) not in node_ids

        # Edges should still be returned (connecting edges included automatically).
        assert len(result["edges"]) == 7

    def test_two_hop_graph_envelope_with_where_anchor(self):
        """req-grid-gryphon-multihop-envelope: WHERE anchor scopes the subgraph."""
        e = self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="envelope-anchored",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[e1:OWNS]->(r:grid_fixtures__nesting_container)-[e2:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target) "
                    'WHERE c.name = "Frodo"'
                )
            },
        )
        result = execute_search(search, inputs={})

        node_ids = {n["entity_id"] for n in result["nodes"]}
        # Only Frodo's chain: Frodo, Shire, Hobbiton, Buckland
        assert str(e["frodo"].pk) in node_ids
        assert str(e["shire"].pk) in node_ids
        assert str(e["hobbiton"].pk) in node_ids
        assert str(e["buckland"].pk) in node_ids
        # Aragorn's chain should not appear.
        assert str(e["aragorn"].pk) not in node_ids
        assert str(e["gondor"].pk) not in node_ids

    def test_two_hop_graph_envelope_deduplication(self):
        """Nodes appearing at multiple positions in the chain are deduplicated."""
        self._setup_three_layer_chain()

        search = Search(
            search_type="gryphon",
            root="node",
            name="envelope-dedup",
            definition={
                "query": (
                    "MATCH (c:grid_fixtures__constrained_source)-[e1:OWNS]->(r:grid_fixtures__nesting_container)-[e2:NESTING_LINK__grid_fixtures]->(l:grid_fixtures__constrained_target)"
                )
            },
        )
        result = execute_search(search, inputs={})

        entity_ids = [n["entity_id"] for n in result["nodes"]]
        # No duplicates.
        assert len(entity_ids) == len(set(entity_ids))


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonInlineEdgePropertyFilter:
    """Regression coverage for req-grid-traversal-lang-filters-1.

    Inline edge property maps `-[:T {key: "value"}]->` must narrow the queryset
    by JSON-key equality on Edge.properties. Prior to the fix the parser
    accepted the map but the executor silently ignored it; queries with
    different filter values produced identical result sets.
    """

    def _setup_findings_with_relationship_types(self):
        """Two findings on one host, each related to the same indicator with a
        different `relationship_type` property value."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        host = Entity.objects.create(entity_type="host", name="web-1")
        f_violation = Entity.objects.create(entity_type="finding", name="violation-finding")
        f_passing = Entity.objects.create(entity_type="finding", name="passing-finding")
        indicator = Entity.objects.create(entity_type="indicator", name="ksi-test")

        # host HAS_FINDING f_violation; host HAS_FINDING f_passing
        for f in (f_violation, f_passing):
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=host,
                to_entity=f,
                edge_type="HAS_FINDING",
            )

        # f_violation -[:RELATED {relationship_type: "violation"}]-> indicator
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=f_violation,
            to_entity=indicator,
            edge_type="RELATED",
            properties={"relationship_type": "violation"},
        )
        # f_passing -[:RELATED {relationship_type: "passing"}]-> indicator
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=f_passing,
            to_entity=indicator,
            edge_type="RELATED",
            properties={"relationship_type": "passing"},
        )

        return host, f_violation, f_passing, indicator

    def test_inline_edge_property_filter_narrows_results(self):
        """Two queries differing only in the inline filter value must return
        different result sets. Pre-fix, both queries returned identical results.
        """
        host, f_violation, f_passing, indicator = self._setup_findings_with_relationship_types()

        violation_search = Search(
            search_type="gryphon",
            root="node",
            name="count-violations",
            definition={
                "query": (
                    "MATCH (h)-[:HAS_FINDING]->(f:finding)"
                    '-[:RELATED {relationship_type: "violation"}]->(i:indicator) '
                    "RETURN h.entity_id AS host, COUNT(f) AS count"
                )
            },
        )
        passing_search = Search(
            search_type="gryphon",
            root="node",
            name="count-passing",
            definition={
                "query": (
                    "MATCH (h)-[:HAS_FINDING]->(f:finding)"
                    '-[:RELATED {relationship_type: "passing"}]->(i:indicator) '
                    "RETURN h.entity_id AS host, COUNT(f) AS count"
                )
            },
        )

        v_rows = execute_search(violation_search, inputs={}).get("rows", [])
        p_rows = execute_search(passing_search, inputs={}).get("rows", [])

        v_counts = {r["host"]: r["count"] for r in v_rows}
        p_counts = {r["host"]: r["count"] for r in p_rows}

        assert v_counts == {str(host.pk): 1}, "violation filter should match exactly one finding"
        assert p_counts == {str(host.pk): 1}, "passing filter should match exactly one finding"

    def test_inline_edge_property_filter_no_match_returns_empty(self):
        """A filter value that no edge carries returns zero rows."""
        host, *_ = self._setup_findings_with_relationship_types()

        search = Search(
            search_type="gryphon",
            root="node",
            name="no-match",
            definition={
                "query": (
                    "MATCH (h)-[:HAS_FINDING]->(f:finding)"
                    '-[:RELATED {relationship_type: "informational"}]->(i:indicator) '
                    "RETURN h.entity_id AS host, COUNT(f) AS count"
                )
            },
        )
        result = execute_search(search, inputs={})
        assert result["rows"] == []


# ---------------------------------------------------------------------------
# TestGryphonOrderByLimitParser — req-grid-gryphon-order-by / req-grid-gryphon-limit
# ---------------------------------------------------------------------------


class TestGryphonOrderByLimitParser:
    """Parser coverage for the ORDER BY and LIMIT clauses."""

    def test_order_by_parses_ascending_default(self):
        """req-grid-gryphon-order-by-1/-3: a bare ORDER BY term is ascending."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS label ORDER BY label")
        assert isinstance(ast.order_by, OrderByClause)
        assert len(ast.order_by.items) == 1
        item = ast.order_by.items[0]
        # Bare-name term parses as a FieldPath with the name as variable and no
        # steps (the back-compatible projection-mode surface). `.key` reproduces
        # the original string-keyed behavior.
        assert item.path.variable == "label"
        assert item.path.steps == ()
        assert item.key == "label"
        assert item.descending is False

    def test_order_by_desc(self):
        """req-grid-gryphon-order-by-3: DESC marks a term descending."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS label ORDER BY label DESC")
        assert ast.order_by.items[0].descending is True

    def test_order_by_multi_key(self):
        """req-grid-gryphon-order-by-4: multiple terms are kept in written order."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.kind AS k, n.name AS label ORDER BY k, label DESC")
        keys = [(i.key, i.descending) for i in ast.order_by.items]
        assert keys == [("k", False), ("label", True)]

    def test_order_by_field_path_parses_envelope_form(self):
        """req-grid-gryphon-order-by-envelope-1: ORDER BY <var>.<data-lane field> parses to a FieldPath."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) ORDER BY n.data.observed_at DESC LIMIT 1")
        item = ast.order_by.items[0]
        assert item.path.variable == "n"
        assert [s.name for s in item.path.steps if isinstance(s, DotStep)] == ["data", "observed_at"]
        assert item.descending is True
        # The `.key` derived property is the last dot-step name — matches
        # `_return_item_key`'s default-alias convention for unaliased RETURN
        # items, so projection-mode lookups stay consistent.
        assert item.key == "observed_at"

    def test_order_by_spine_field_path_parses(self):
        """req-grid-gryphon-order-by-envelope-3: ORDER BY <var>.<spine field> parses."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) ORDER BY n.name LIMIT 5")
        item = ast.order_by.items[0]
        assert item.path.variable == "n"
        assert [s.name for s in item.path.steps if isinstance(s, DotStep)] == ["name"]
        assert item.descending is False

    @pytest.mark.spec("req-grid-gryphon-limit-1")
    def test_limit_parses(self):
        """req-grid-gryphon-limit-1: LIMIT captures a non-negative integer count."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS label LIMIT 7")
        assert isinstance(ast.limit, LimitClause)
        assert ast.limit.count == 7

    @pytest.mark.spec("req-grid-gryphon-limit-3")
    def test_limit_zero_parses(self):
        """req-grid-gryphon-limit-3: LIMIT 0 is a legal literal."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS label LIMIT 0")
        assert ast.limit.count == 0

    def test_order_by_and_limit_absent_by_default(self):
        """A query with neither clause leaves both AST fields None."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS label")
        assert ast.order_by is None
        assert ast.limit is None

    def test_duplicate_order_by_rejected(self):
        """Two ORDER BY clauses are a parse error, not a silent drop."""
        with pytest.raises(GryphonParseError, match="one ORDER BY"):
            parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS l ORDER BY l ORDER BY l")

    def test_duplicate_limit_rejected(self):
        """Two LIMIT clauses are a parse error, not a silent drop."""
        with pytest.raises(GryphonParseError, match="one LIMIT"):
            parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS l LIMIT 1 LIMIT 2")

    @pytest.mark.spec("req-grid-traversal-lang-shape-6")
    def test_duplicate_where_rejected(self):
        """req-grid-traversal-lang-shape-6: two WHERE clauses are a parse error, not a silent drop."""
        with pytest.raises(GryphonParseError, match="one WHERE"):
            parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.name = "a" WHERE n.kind = "b" RETURN n')

    @pytest.mark.spec("req-grid-traversal-lang-shape-6")
    def test_duplicate_return_rejected(self):
        """req-grid-traversal-lang-shape-6: two RETURN clauses are a parse error, not a silent drop."""
        with pytest.raises(GryphonParseError, match="one RETURN"):
            parse_gryphon("MATCH (n:grid_fixtures__node) RETURN n.name AS a RETURN n.name AS b")

    def test_single_where_still_parses(self):
        """A single WHERE remains valid — the rejection is for duplicates only."""
        ast = parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.name = "a" RETURN n')
        assert ast.where_clause is not None


# ---------------------------------------------------------------------------
# TestGryphonOrderByLimitExecutor — req-grid-gryphon-order-by / req-grid-gryphon-limit
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonOrderByLimitExecutor:
    """Executor coverage for ORDER BY / LIMIT — positive path plus rejection cases."""

    def _setup_characters(self):
        """Five characters with distinct bios, for ordering tests."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        for name in ("Eowyn", "Aragorn", "Denethor", "Boromir", "Celeborn"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")

    def test_order_by_limit_top_n(self):
        """req-grid-gryphon-order-by-3 / limit-2: ORDER BY DESC + LIMIT yields the top rows."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="top-n",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.name AS name ORDER BY name DESC LIMIT 2"
            },
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Eowyn", "Denethor"]

    @pytest.mark.spec("req-grid-gryphon-limit-2")
    def test_limit_caps_row_count(self):
        """req-grid-gryphon-limit-2: LIMIT caps the number of rows returned."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="cap",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.name AS name ORDER BY name LIMIT 3"
            },
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Aragorn", "Boromir", "Celeborn"]

    def test_order_by_envelope_on_typescan_returns_ordered_node(self):
        """req-grid-gryphon-order-by-envelope-1: a labelled type-scan envelope
        with ORDER BY by field path returns the right node — the panel-shape
        positive path that the helper used to do in Python."""
        self._setup_characters()
        # Order by spine `name` DESC, take 1 → "Eowyn" (lexically last).
        search = Search(
            search_type="gryphon",
            root="node",
            name="latest-character",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) ORDER BY c.name DESC LIMIT 1"},
        )
        envelope = execute_search(search, inputs={})
        assert envelope["edges"] == []
        # Envelope output is a list of one node (Eowyn). Layer defaults vary; the
        # spine `name` is canonical across layers.
        nodes = envelope["nodes"]
        assert len(nodes) == 1
        assert nodes[0]["name"] == "Eowyn"

    def test_order_by_envelope_on_data_lane_field_resolves(self):
        """req-grid-gryphon-order-by-envelope-3: ORDER BY <var>.data.<field>
        resolves through the same type-scan ORM-path machinery as WHERE."""
        self._setup_characters()
        # `bio` is a per-model field on ConstrainedSource; addressing it as `c.data.description`
        # routes through `_typescan_orm_path`. Bios sort lexically by name
        # ("Aragorn bio" < "Boromir bio" < ...); ASC LIMIT 1 → "Aragorn".
        search = Search(
            search_type="gryphon",
            root="node",
            name="lowest-bio",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) ORDER BY c.data.description ASC LIMIT 1"},
        )
        envelope = execute_search(search, inputs={})
        assert len(envelope["nodes"]) == 1
        assert envelope["nodes"][0]["name"] == "Aragorn"

    def test_order_by_envelope_no_order_clause_still_caps(self):
        """req-grid-gryphon-order-by-envelope-2: LIMIT alone on a type-scan
        envelope caps the node list deterministically (spine-name default)."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="cap-two",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) LIMIT 2"},
        )
        envelope = execute_search(search, inputs={})
        nodes = envelope["nodes"]
        assert len(nodes) == 2
        # Default order is spine `name` ascending with entity_id tiebreak.
        assert [n["name"] for n in nodes] == ["Aragorn", "Boromir"]

    def test_order_by_envelope_bare_name_rejected(self):
        """req-grid-gryphon-order-by-envelope-8: ORDER BY <bare-name> in envelope
        mode has no defined meaning (no RETURN aliases) and is rejected."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-bare",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) ORDER BY name"},
        )
        with pytest.raises(SearchExecutionError, match="Envelope-mode ORDER BY must name a field path"):
            execute_search(search, inputs={})

    def test_order_by_envelope_unknown_variable_rejected(self):
        """An ORDER BY field path rooted at an unbound variable raises a clear
        error pointing at the bound variable."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-var",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) ORDER BY x.name LIMIT 1"},
        )
        with pytest.raises(SearchExecutionError, match="not bound by this MATCH pattern"):
            execute_search(search, inputs={})

    def test_order_by_projection_mode_field_path_rejected(self):
        """The new envelope-mode field-path surface is rejected in projection
        mode in v0 — pointed at envelope mode rather than silently coerced."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-projection-path",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.name AS name ORDER BY c.data.description"
            },
        )
        with pytest.raises(SearchExecutionError, match="envelope-mode RETURN only"):
            execute_search(search, inputs={})

    def test_order_by_on_hub_and_spoke_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: hub-and-spoke envelope still
        rejects ORDER BY / LIMIT — order semantics undefined across hub/neighbors."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-hub-and-spoke",
            definition={"query": "MATCH (h)-[e]-(n) WHERE h.entity_id = $hub ORDER BY h.name"},
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={"hub": "00000000-0000-0000-0000-000000000000"})

    def test_limit_on_hub_and_spoke_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: LIMIT on hub-and-spoke envelope rejected."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-hub-limit",
            definition={"query": "MATCH (h)-[e]-(n) WHERE h.entity_id = $hub LIMIT 5"},
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={"hub": "00000000-0000-0000-0000-000000000000"})

    def test_order_by_on_edge_type_scan_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: edge-type scan envelope rejected."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-edge-scan",
            definition={
                "query": "MATCH (a:grid_fixtures__constrained_source)-[e:SCHEMA_LINK__grid_fixtures]->(b:grid_fixtures__dual_endpoint) ORDER BY a.name"
            },
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={})

    def test_order_by_on_bare_match_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: labelless MATCH (n) envelope rejected."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-bare-match",
            definition={"query": "MATCH (n) ORDER BY n.name"},
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={})

    def test_order_by_on_multihop_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: multi-hop envelope rejected."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-multihop",
            definition={
                "query": (
                    "MATCH (a:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(b:grid_fixtures__dual_endpoint)-[:FOUND_IN]->(c:grid_fixtures__constrained_target) "
                    "WHERE a.entity_id = $root ORDER BY c.name"
                )
            },
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={"root": "00000000-0000-0000-0000-000000000000"})

    def test_order_by_on_multi_clause_union_envelope_still_rejected(self):
        """req-grid-gryphon-order-by-envelope-9: multi-clause union envelope rejected
        (no canonical ordering across heterogeneous types)."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-union",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) MATCH (a:grid_fixtures__dual_endpoint) ORDER BY c.name"
            },
        )
        with pytest.raises(SearchExecutionError, match="single labelled type-scan"):
            execute_search(search, inputs={})

    def test_order_by_unknown_key_rejected(self):
        """req-grid-gryphon-order-by-2: an ORDER BY term naming no RETURN output is rejected."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-key",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) RETURN c.name AS name ORDER BY nonsuch"},
        )
        with pytest.raises(SearchExecutionError, match="not a RETURN output"):
            execute_search(search, inputs={})

    def test_order_by_on_single_hop_traversal_rejected(self):
        """ORDER BY on a single-hop graph traversal (hub-and-spoke) in projection mode is rejected."""
        search = Search(
            search_type="gryphon",
            root="node",
            name="bad-hop",
            definition={"query": "MATCH (h)-[e]-(n) RETURN h.entity_id AS id ORDER BY id"},
        )
        with pytest.raises(SearchExecutionError, match="ORDER BY / LIMIT"):
            execute_search(search, inputs={})


# ---------------------------------------------------------------------------
# TestGryphonInListParser — req-grid-traversal-lang-in (+ null literal fix)
# ---------------------------------------------------------------------------


class TestGryphonInListParser:
    """Parser coverage for IN-list membership and the null literal."""

    def test_in_list_parses(self):
        """req-grid-traversal-lang-in-1: `field IN [values]` parses to an InComparison."""
        from tap_grid.gryphon.ast_nodes import InComparison

        ast = parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.kind IN ["a", "b"] RETURN n.entity_id AS id')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, InComparison)
        assert pred.field_path.variable == "n"
        assert pred.values == ("a", "b")

    def test_in_empty_list_parses(self):
        """req-grid-traversal-lang-in-3: an empty IN list is legal and parses."""
        from tap_grid.gryphon.ast_nodes import InComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.kind IN [] RETURN n.entity_id AS id")
        assert isinstance(ast.where_clause.predicate, InComparison)
        assert ast.where_clause.predicate.values == ()

    def test_in_list_with_params_collected(self):
        """req-grid-traversal-lang-in-5: $param list elements are collected as required inputs."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.entity_id IN [$a, $b] RETURN n.entity_id AS id")
        assert sorted(ast.required_params()) == ["a", "b"]

    def test_in_list_with_null_member_parses(self):
        """req-grid-traversal-lang-in-4: a null element parses to None inside the list."""
        ast = parse_gryphon(
            "MATCH (n:grid_fixtures__node) WHERE n.severity_score IN [null, 20] RETURN n.entity_id AS id"
        )
        assert ast.where_clause.predicate.values == (None, 20)

    def test_in_composes_with_and(self):
        """req-grid-traversal-lang-in-6: an IN leaf combines with AND like any comparison."""
        ast = parse_gryphon(
            'MATCH (n:grid_fixtures__node) WHERE n.kind IN ["a"] AND n.severity_score > 5 RETURN n.entity_id AS id'
        )
        assert isinstance(ast.where_clause.predicate, AndPred)

    def test_null_literal_in_comparison_parses(self):
        """The null literal parses in a plain comparison — the null_val transformer fix.

        Before the fix, `null_val` did not accept the `/null/i` token lark passes
        under @v_args(inline=True), so any `= null` raised a parse error.
        """
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.observed_at = null RETURN n.entity_id AS id")
        assert isinstance(ast.where_clause.predicate, Comparison)
        assert ast.where_clause.predicate.value is None


# ---------------------------------------------------------------------------
# TestGryphonInListExecutor — req-grid-traversal-lang-in
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonInListExecutor:
    """Executor coverage for IN-list membership."""

    def _setup_characters(self):
        """Four characters with distinct bios."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        made = {}
        for name in ("Frodo", "Sam", "Merry", "Pippin"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")
            made[name] = entity
        return made

    def test_in_list_matches_listed_values(self):
        """req-grid-traversal-lang-in-2: IN returns rows whose value is a listed member."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="in-names",
            definition={
                "query": (
                    'MATCH (c:grid_fixtures__constrained_source) WHERE c.name IN ["Frodo", "Pippin"] '
                    "RETURN c.name AS name ORDER BY name"
                )
            },
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Frodo", "Pippin"]

    def test_in_empty_list_matches_nothing(self):
        """req-grid-traversal-lang-in-3: IN [] returns no rows."""
        self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="in-empty",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) WHERE c.name IN [] RETURN c.name AS name"
            },
        )
        assert execute_search(search, inputs={})["rows"] == []

    def test_in_list_with_param_elements(self):
        """req-grid-traversal-lang-in-5: $param list elements resolve at execution time."""
        made = self._setup_characters()
        search = Search(
            search_type="gryphon",
            root="node",
            name="in-params",
            definition={
                "query": "MATCH (c:grid_fixtures__constrained_source) WHERE c.entity_id IN [$a, $b] RETURN c.name AS name ORDER BY name"
            },
        )
        rows = execute_search(
            search,
            inputs={"a": str(made["Merry"].pk), "b": str(made["Sam"].pk)},
        )["rows"]
        assert [r["name"] for r in rows] == ["Merry", "Sam"]


# ---------------------------------------------------------------------------
# TestGryphonOptionalMatchParser — req-grid-gryphon-optional-match
# ---------------------------------------------------------------------------


class TestGryphonOptionalMatchParser:
    """Parser coverage for the OPTIONAL MATCH clause."""

    def test_optional_match_parses(self):
        """req-grid-gryphon-optional-match-1: OPTIONAL MATCH parses into its own clause list."""
        from tap_grid.gryphon.ast_nodes import OptionalMatchClause

        ast = parse_gryphon(
            "MATCH (t:grid_fixtures__node) OPTIONAL MATCH (t)<-[:PG_OPTIONAL__grid_fixtures]-(g:grid_fixtures__node) "
            "RETURN t.entity_id AS target, COUNT(g) AS guards"
        )
        assert len(ast.match_clauses) == 1
        assert len(ast.optional_match_clauses) == 1
        assert isinstance(ast.optional_match_clauses[0], OptionalMatchClause)
        opt_pat = ast.optional_match_clauses[0].patterns[0]
        assert opt_pat.edges[0].edge_type == "PG_OPTIONAL__grid_fixtures"
        assert opt_pat.edges[0].direction == "in"

    def test_optional_match_params_collected(self):
        """$param refs inside an OPTIONAL MATCH pattern are collected as required inputs."""
        ast = parse_gryphon(
            "MATCH (t:grid_fixtures__node) OPTIONAL MATCH (t)-[:E {tier: $tier}]->(w:grid_fixtures__node) "
            "RETURN t.entity_id AS id, COUNT(w) AS c"
        )
        assert "tier" in ast.required_params()


# ---------------------------------------------------------------------------
# TestGryphonOptionalMatchExecutor — req-grid-gryphon-optional-match
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonOptionalMatchExecutor:
    """Executor coverage for OPTIONAL MATCH — zero-preservation plus the v0 scope bounds."""

    def _setup(self) -> dict[str, Any]:
        """Three characters (with backing ConstrainedSource rows); only Frodo wields an artifact."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        chars = {}
        for n in ("Frodo", "Sam", "Merry"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=n)
            ConstrainedSource.objects.create(entity=entity, name=n, description=f"{n} bio")
            chars[n] = entity
        ring = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="One Ring")
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=chars["Frodo"],
            to_entity=ring,
            edge_type="SCHEMA_LINK__grid_fixtures",
        )
        return chars

    def _search(self, query: str) -> Search:
        return Search(search_type="gryphon", root="node", name="om", definition={"query": query})

    def test_optional_match_keeps_zero_match_rows(self):
        """req-grid-gryphon-optional-match-2/-3: every character appears; COUNT is 0 where unmatched."""
        chars = self._setup()
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "RETURN c.entity_id AS character, COUNT(a) AS wielded"
        )
        rows = {r["character"]: r["wielded"] for r in execute_search(search, inputs={})["rows"]}
        assert rows[str(chars["Frodo"].pk)] == 1
        assert rows[str(chars["Sam"].pk)] == 0
        assert rows[str(chars["Merry"].pk)] == 0

    def test_optional_anchor_map_conditions_the_join_not_the_scan(self):
        """A map on the repeated anchor `(c {name: ...})` constrains the optional JOIN: every
        mandatory row still appears, and only the matching one counts its edges."""
        chars = self._setup()
        base = (
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (c {{name: {name}}})"
            "-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "RETURN c.entity_id AS character, COUNT(a) AS wielded"
        )
        frodo = {
            r["character"]: r["wielded"]
            for r in execute_search(self._search(base.format(name='"Frodo"')), inputs={})["rows"]
        }
        assert frodo == {str(chars["Frodo"].pk): 1, str(chars["Sam"].pk): 0, str(chars["Merry"].pk): 0}
        sam = {
            r["character"]: r["wielded"]
            for r in execute_search(self._search(base.format(name='"Sam"')), inputs={})["rows"]
        }
        # Frodo owns the only edge, but the map names Sam: nobody counts, nobody is dropped.
        assert sam == {str(chars["Frodo"].pk): 0, str(chars["Sam"].pk): 0, str(chars["Merry"].pk): 0}

    def test_optional_match_multi_hop_rejected(self):
        """req-grid-gryphon-optional-match-8: a multi-hop optional pattern is rejected in v0."""
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint)-[:IN]->(r:grid_fixtures__nesting_container) "
            "RETURN c.entity_id AS id, COUNT(a) AS c"
        )
        with pytest.raises(SearchExecutionError, match="single-hop"):
            execute_search(search, inputs={})

    def test_optional_match_multiple_clauses_rejected(self):
        """req-grid-gryphon-optional-match-8: more than one OPTIONAL MATCH is rejected in v0."""
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) "
            "OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "OPTIONAL MATCH (c)-[:OWNS]->(r:grid_fixtures__nesting_container) "
            "RETURN c.entity_id AS id, COUNT(a) AS c"
        )
        with pytest.raises(SearchExecutionError, match="exactly one OPTIONAL MATCH"):
            execute_search(search, inputs={})

    def test_optional_match_graph_envelope_rejected(self):
        """req-grid-gryphon-optional-match-8: a graph-envelope RETURN is rejected in v0."""
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint)"
        )
        with pytest.raises(SearchExecutionError, match="row-projection"):
            execute_search(search, inputs={})

    def test_optional_match_unanchored_rejected(self):
        """req-grid-gryphon-optional-match-8: the optional pattern must start from the MATCH variable."""
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (x:grid_fixtures__dual_endpoint)-[:IN]->(r:grid_fixtures__nesting_container) "
            "RETURN c.entity_id AS id, COUNT(r) AS c"
        )
        with pytest.raises(SearchExecutionError, match="must start from the MATCH variable"):
            execute_search(search, inputs={})

    def test_optional_match_projecting_optional_var_rejected(self):
        """req-grid-gryphon-optional-match-8: the optional variable can only be COUNTed, not projected."""
        self._setup()
        search = self._search(
            "MATCH (c:grid_fixtures__constrained_source) OPTIONAL MATCH (c)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) "
            "RETURN c.entity_id AS id, a.entity_id AS art"
        )
        with pytest.raises(SearchExecutionError, match="optional variable can only be COUNTed"):
            execute_search(search, inputs={})


# ---------------------------------------------------------------------------
# TestGryphonCombinatorsExecutor — req-grid-traversal-lang-combinators (OR / NOT)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonCombinatorsExecutor:
    """Executor coverage for OR / NOT combinators in WHERE.

    The parser has always produced OrPred / NotPred; these confirm the executor
    now compiles the full predicate tree to a Django Q and runs it, rather than
    rejecting OR / NOT with an unsupported-feature error.
    """

    def _setup(self):
        """Four characters with backing ConstrainedSource rows."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        for name in ("Frodo", "Sam", "Merry", "Pippin"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")

    def _search(self, query):
        return Search(search_type="gryphon", root="node", name="comb", definition={"query": query})

    def test_or_predicate_executes(self):
        """req-grid-traversal-lang-combinators-2: OR returns rows matching either branch."""
        self._setup()
        search = self._search(
            'MATCH (c:grid_fixtures__constrained_source) WHERE c.name = "Frodo" OR c.name = "Pippin" '
            "RETURN c.name AS name ORDER BY name"
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Frodo", "Pippin"]

    def test_not_predicate_executes(self):
        """req-grid-traversal-lang-combinators-3: NOT negates a comparison."""
        self._setup()
        search = self._search(
            'MATCH (c:grid_fixtures__constrained_source) WHERE NOT c.name = "Frodo" RETURN c.name AS name ORDER BY name'
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Merry", "Pippin", "Sam"]

    def test_parenthesized_grouping_executes(self):
        """req-grid-traversal-lang-combinators-4: parentheses override precedence.

        ``(Frodo OR Sam) AND NOT Sam`` resolves to just Frodo; without the
        parentheses, AND would bind ``Sam AND NOT Sam`` first.
        """
        self._setup()
        search = self._search(
            'MATCH (c:grid_fixtures__constrained_source) WHERE (c.name = "Frodo" OR c.name = "Sam") AND NOT c.name = "Sam" '
            "RETURN c.name AS name ORDER BY name"
        )
        rows = execute_search(search, inputs={})["rows"]
        assert [r["name"] for r in rows] == ["Frodo"]


# ---------------------------------------------------------------------------
# TestGryphonStringMatchParser — req-grid-traversal-lang-string-match
# ---------------------------------------------------------------------------


class TestGryphonStringMatchParser:
    """Parser coverage for the STARTS_WITH / ENDS_WITH / CONTAINS operators."""

    def test_starts_with_parses(self):
        """req-grid-traversal-lang-string-match-1: STARTS_WITH parses to a Comparison."""
        ast = parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.name STARTS_WITH "Neigh" RETURN n.entity_id AS id')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.op == "starts_with"
        assert pred.value == "Neigh"

    def test_ends_with_and_contains_parse(self):
        """req-grid-traversal-lang-string-match-1: ENDS_WITH / CONTAINS parse to their ops."""
        for keyword, op in (("ENDS_WITH", "ends_with"), ("CONTAINS", "contains")):
            ast = parse_gryphon(f'MATCH (n:grid_fixtures__node) WHERE n.name {keyword} "x" RETURN n.entity_id AS id')
            assert ast.where_clause.predicate.op == op

    def test_string_op_keyword_is_case_insensitive(self):
        """The operator keyword is case-insensitive; the AST `op` normalizes to lower case."""
        ast = parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.name starts_with "x" RETURN n.entity_id AS id')
        assert ast.where_clause.predicate.op == "starts_with"

    def test_string_match_needle_may_be_param(self):
        """req-grid-traversal-lang-string-match-4: the needle may be a $param."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.name ENDS_WITH $suffix RETURN n.entity_id AS id")
        assert "suffix" in ast.required_params()


# ---------------------------------------------------------------------------
# TestGryphonStringMatchExecutor — req-grid-traversal-lang-string-match
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonStringMatchExecutor:
    """Executor coverage for the substring operators — positive path plus needle escaping."""

    def _make(self, *specs):
        """Create characters from (name, bio) tuples."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        for name, bio in specs:
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=bio)

    def _search(self, query):
        return Search(search_type="gryphon", root="node", name="sm", definition={"query": query})

    def test_starts_with_executes(self):
        """req-grid-traversal-lang-string-match-2: STARTS_WITH filters by prefix."""
        self._make(("Aragorn", "x"), ("Arwen", "x"), ("Boromir", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name STARTS_WITH "Ar" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["Aragorn", "Arwen"]

    def test_like_metacharacters_in_needle_are_literal(self):
        """req-grid-traversal-lang-string-match-5: a `%` in the needle matches literally.

        If `%` were treated as a LIKE wildcard, `NESTING_LINK__grid_fixtures "100%"` would also match
        "battery 100 then percent"; escaped, it matches only the literal "100%".
        """
        self._make(("Literal", "battery 100% charged"), ("Wildcard", "battery 100 then percent"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description CONTAINS "100%" RETURN c.name AS name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["Literal"]


# ---------------------------------------------------------------------------
# TestGryphonBareMatchExecutor — req-grid-traversal-lang-bare-match
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonBareMatchExecutor:
    """Executor coverage for labelless MATCH (n) — the bare scan over all node types."""

    def _setup(self) -> dict[str, Any]:
        """Two characters (which have a `bio` field) and two pg_node rows (which do not)."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource, PgNode

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        # Keep the harness's batch label (req-grid-service-batch-label-required): the
        # retirement below mints this batch, and a minted batch must be labelled.
        ambient = get_caller_context()
        assert ambient is not None
        set_caller_context(replace(ambient, batch_id=str(uuid.uuid4())))
        made = {}
        for name in ("Frodo", "Sam"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} the brave")
            made[name] = entity
        for name in ("Node A", "Node B"):
            entity = Entity.objects.create(entity_type="grid_fixtures__node", name=name)
            PgNode.objects.create(entity=entity, name=name, kind="island")
            made[name] = entity
        return made

    def _search(self, query: str) -> Search:
        return Search(search_type="gryphon", root="node", name="bm", definition={"query": query})

    # ------------------------------------------------------------------
    # A labelless scan must not return retired nodes (`Issue# 802 - tap`)
    # ------------------------------------------------------------------
    #
    # The spine-only branch of `_execute_bare_type_scan` built its queryset from
    # `Entity.objects`, which is `EntityManager` — it OFFERS `.live()` but is not
    # live by default, so nothing filtered `deleted_at`. The labelled path was
    # always correct because it goes through `model_cls.objects`, a `LiveManager`.
    #
    # Worst shape of wrong answer: no error, a plausible row count, and rows
    # describing things that no longer exist. Found on a dev stack by session
    # `highbar` after retiring 16 subnets — a labelless scan returned 70 where the
    # labelled scan returned 54.

    def _retire(self, entity_id) -> None:
        from tap_grid.services import delete_node

        result = delete_node(str(entity_id), reason="operator")
        assert result.success, result.errors  # a refused retirement would make the test vacuous

    def test_bare_match_with_no_where_omits_a_retired_node(self) -> None:
        """Plain `MATCH (n)` must not return a tombstoned row.

        Deliberately the no-WHERE form. The reported repro used a spine WHERE, but
        the queryset is built BEFORE the predicate is applied, so the bug never
        depended on the WHERE at all — every labelless scan carried it. Asserting
        the bare form pins the wider blast radius.
        """
        made = self._setup()
        self._retire(made["Sam"].id)
        result = execute_search(self._search("MATCH (n)"), inputs={})
        names = {node["name"] for node in result["nodes"]}
        assert "Sam" not in names, f"retired node returned by a labelless scan: {sorted(names)}"
        assert "Frodo" in names, "the live sibling must still be returned"

    def test_bare_match_with_spine_where_omits_a_retired_node(self) -> None:
        """The reported form: a labelless scan with a spine-only WHERE."""
        made = self._setup()
        self._retire(made["Node A"].id)
        result = execute_search(self._search('MATCH (n) WHERE n.entity_type = "grid_fixtures__node"'), inputs={})
        names = {node["name"] for node in result["nodes"]}
        assert "Node A" not in names, f"retired node returned: {sorted(names)}"
        assert "Node B" in names, "the live sibling of the retired node must still be returned"

    def test_labelled_scan_agrees_with_the_labelless_one(self) -> None:
        """The two spellings must return the same rows — that disagreement WAS the bug.

        This is the assertion that actually characterises the defect: before the fix
        the labelled scan was right and the labelless one was wrong, so comparing
        them catches a regression in either direction rather than pinning one number.
        """
        made = self._setup()
        self._retire(made["Node A"].id)
        labelless = execute_search(self._search('MATCH (n) WHERE n.entity_type = "grid_fixtures__node"'), inputs={})
        labelled = execute_search(self._search("MATCH (n:grid_fixtures__node)"), inputs={})
        assert {n["name"] for n in labelless["nodes"]} == {n["name"] for n in labelled["nodes"]}

    def test_a_live_only_grid_is_unchanged_by_the_fix(self) -> None:
        """Non-vacuity counterpart: with nothing retired, the scan still returns everything.

        Without this, a fix that over-filtered — say `.live()` applied to the wrong
        queryset, or a predicate that dropped rows generally — would look correct.
        """
        self._setup()
        result = execute_search(self._search("MATCH (n)"), inputs={})
        names = {node["name"] for node in result["nodes"]}
        assert {"Frodo", "Sam", "Node A", "Node B"} <= names

    def test_bare_match_unions_node_types_and_excludes_edges(self):
        """req-grid-traversal-lang-bare-match-2/-5: every node type unioned; edges excluded."""
        from tap_grid.models import Edge, Entity

        made = self._setup()
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=made["Frodo"],
            to_entity=made["Sam"],
            edge_type="KNOWS",
        )
        result = execute_search(self._search("MATCH (n)"), inputs={})
        # Every grid holds its dimension vocabulary and the batches that imported it
        # (req-grid-dimension-reference-9); set them aside.
        nodes = [node for node in result["nodes"] if node["entity_type"] not in ("dimension", "batch")]
        assert sorted({node["entity_type"] for node in nodes}) == [
            "grid_fixtures__constrained_source",
            "grid_fixtures__node",
        ]
        assert len(nodes) == 4

    def test_bare_match_field_absence_is_silently_non_matching(self):
        """req-grid-traversal-lang-bare-match-3: a type lacking the data field matches nothing, no error.

        `bio` is a ConstrainedSource field; pg_node has no `bio`. The bare scan must skip
        pg_node silently and return only the matching ConstrainedSource.
        """
        self._setup()
        result = execute_search(self._search('MATCH (n) WHERE n.data.description = "Frodo the brave"'), inputs={})
        assert sorted(node["name"] for node in result["nodes"]) == ["Frodo"]

    def test_bare_match_row_projection_rejected(self):
        """req-grid-traversal-lang-bare-match-6: row projection over a bare scan is rejected in v0."""
        with pytest.raises(SearchExecutionError, match="graph-envelope"):
            execute_search(self._search("MATCH (n) RETURN n.entity_id AS id"), inputs={})

    def test_bare_match_order_by_rejected(self):
        """req-grid-traversal-lang-bare-match-6: ORDER BY on a bare scan is rejected in v0."""
        with pytest.raises(SearchExecutionError, match="ORDER BY / LIMIT"):
            execute_search(self._search("MATCH (n) RETURN n.entity_id AS id ORDER BY id"), inputs={})

    def test_bare_match_data_lane_or_rejected(self):
        """A data-lane WHERE on a bare scan must be AND-joined; OR is rejected in v0."""
        with pytest.raises(SearchExecutionError, match="AND-joined"):
            execute_search(
                self._search('MATCH (n) WHERE n.data.kind = "island" OR n.data.kind = "hub"'),
                inputs={},
            )


# ---------------------------------------------------------------------------
# TestGryphonTypelessEdgeScanExecutor — req-grid-traversal-lang-patterns-7
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonTypelessEdgeScanExecutor:
    """Executor coverage for the typeless edge scan — MATCH (a)-[e]-(b), no edge type."""

    def _setup(self):
        """Frodo SCHEMA_LINK__grid_fixtures the Ring and OWNS the Shire — two edges of different types."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        frodo = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Frodo")
        ring = Entity.objects.create(entity_type="grid_fixtures__dual_endpoint", name="One Ring")
        shire = Entity.objects.create(entity_type="grid_fixtures__nesting_container", name="The Shire")
        for src, tgt, edge_type in ((frodo, ring, "SCHEMA_LINK__grid_fixtures"), (frodo, shire, "OWNS")):
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=src,
                to_entity=tgt,
                edge_type=edge_type,
            )

    def _search(self, query):
        return Search(search_type="gryphon", root="node", name="te", definition={"query": query})

    def test_typeless_edge_scan_returns_all_edge_types(self):
        """req-grid-traversal-lang-patterns-7: a labelless edge scans edges of every type.

        Previously `MATCH (a)-[e]-(b)` with no edge type raised an unsupported-
        pattern error; it now scans every edge.
        """
        self._setup()
        result = execute_search(self._search("MATCH (a)-[e]->(b)"), inputs={})
        assert len(result["edges"]) == 2

    def test_typeless_edge_scan_honors_endpoint_labels(self):
        """A labelless edge still filters by the pattern's node labels."""
        self._setup()
        result = execute_search(
            self._search("MATCH (a:grid_fixtures__constrained_source)-[e]->(b:grid_fixtures__dual_endpoint)"), inputs={}
        )
        # The character->artifact SCHEMA_LINK__grid_fixtures edge only; the character->realm OWNS edge is excluded.
        assert len(result["edges"]) == 1


# ---------------------------------------------------------------------------
# TestGryphonIsNullParser — req-grid-traversal-lang-is-null
# ---------------------------------------------------------------------------


class TestGryphonIsNullParser:
    """Parser coverage for the IS NULL / IS NOT NULL predicate."""

    def test_is_null_parses(self):
        """req-grid-traversal-lang-is-null-1: `field IS NULL` parses to IsNullComparison."""
        from tap_grid.gryphon.ast_nodes import IsNullComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS NULL")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, IsNullComparison)
        assert pred.field_path.variable == "n"
        assert [s.name for s in pred.field_path.steps if isinstance(s, DotStep)] == ["data", "observed_at"]
        assert pred.negated is False

    def test_is_not_null_parses(self):
        """req-grid-traversal-lang-is-null-2: `field IS NOT NULL` parses with negated=True."""
        from tap_grid.gryphon.ast_nodes import IsNullComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS NOT NULL")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, IsNullComparison)
        assert pred.negated is True

    def test_is_null_composes_with_and(self):
        """req-grid-traversal-lang-is-null-3: IS NULL nests inside an AND tree like any leaf."""
        from tap_grid.gryphon.ast_nodes import IsNullComparison

        ast = parse_gryphon(
            'MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS NULL AND n.data.kind = "reading"'
        )
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, AndPred)
        # The IS NULL leaf may be on either side depending on the parser's associativity;
        # locate it by type.
        leaves = [pred.left, pred.right]
        assert any(isinstance(leaf, IsNullComparison) and leaf.negated is False for leaf in leaves)

    def test_is_null_composes_with_not(self):
        """req-grid-traversal-lang-is-null-3: NOT (foo IS NULL) is the equivalent long-form."""
        from tap_grid.gryphon.ast_nodes import IsNullComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE NOT (n.data.observed_at IS NULL)")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, NotPred)
        assert isinstance(pred.operand, IsNullComparison)
        assert pred.operand.negated is False

    def test_bare_is_rejected(self):
        """req-grid-traversal-lang-is-null-5: `field IS` (no NULL) fails parse."""
        with pytest.raises(GryphonParseError):
            parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS")

    def test_value_null_literal_still_parses(self):
        """The `_NULL_KW` terminal is shared with the `value -> null_val` rule —
        an equality comparison against `null` must continue to parse to a
        Comparison leaf with value=None, not be misread as IS NULL."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at = null")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.op == "="
        assert pred.value is None


# ---------------------------------------------------------------------------
# TestGryphonIsNullExecutor — req-grid-traversal-lang-is-null
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonIsNullExecutor:
    """Executor coverage for IS NULL / IS NOT NULL — positive paths + composition."""

    def _setup_characters_with_bios(self):
        """Five characters, one with a NULL bio — for IS NULL / IS NOT NULL filtering."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)

        # Four characters with bios.
        for name in ("Aragorn", "Boromir", "Celeborn", "Denethor"):
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")
        # One with bio set to the empty string (the model defaults to ""; null is
        # not allowed on bio, but `is_open`-style optional fields on pg_node would
        # be the cleaner null carrier — the Gridkin scenarios cover that). For
        # the executor IS NULL exec test we exercise the empty-bio path that
        # behaves like a present but empty value, plus a separately set NULL on a
        # spine-adjacent field — see is_not_null filter test below.
        entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Eowyn")
        ConstrainedSource.objects.create(entity=entity, name="Eowyn", description="")

    def test_is_not_null_filter_works(self):
        """req-grid-traversal-lang-is-null-2: IS NOT NULL filters out NULL values.
        On ConstrainedSource.description (a non-nullable TextField defaulting to ''), no row is
        ever NULL — so IS NOT NULL returns all 5 rows. The complementary IS NULL
        case returns zero. This confirms the lowering reaches the column and
        produces the right SQL, even though the model field itself can't be
        NULL — Gridkin's pg_node fixture exercises the nullable-column path."""
        self._setup_characters_with_bios()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bio-not-null",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description IS NOT NULL"},
        )
        envelope = execute_search(search, inputs={})
        assert len(envelope["nodes"]) == 5

    def test_is_null_on_non_nullable_column_returns_empty(self):
        """req-grid-traversal-lang-is-null-1: IS NULL on a non-nullable column
        returns zero rows. Defends against any silent coercion of `''` to NULL."""
        self._setup_characters_with_bios()
        search = Search(
            search_type="gryphon",
            root="node",
            name="bio-is-null",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description IS NULL"},
        )
        envelope = execute_search(search, inputs={})
        assert envelope["nodes"] == []

    def test_is_not_null_composes_with_and(self):
        """req-grid-traversal-lang-is-null-3: AND with IS NOT NULL narrows the set."""
        self._setup_characters_with_bios()
        search = Search(
            search_type="gryphon",
            root="node",
            name="and-is-not-null",
            definition={
                "query": 'MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description IS NOT NULL AND c.name = "Aragorn"'
            },
        )
        envelope = execute_search(search, inputs={})
        assert len(envelope["nodes"]) == 1
        assert envelope["nodes"][0]["name"] == "Aragorn"

    def test_is_null_composes_with_not(self):
        """req-grid-traversal-lang-is-null-3: NOT (x IS NULL) is equivalent to x IS NOT NULL."""
        self._setup_characters_with_bios()
        search = Search(
            search_type="gryphon",
            root="node",
            name="not-is-null",
            definition={"query": "MATCH (c:grid_fixtures__constrained_source) WHERE NOT (c.data.description IS NULL)"},
        )
        envelope = execute_search(search, inputs={})
        assert len(envelope["nodes"]) == 5


# ---------------------------------------------------------------------------
# TestGryphonObservationParser — req-grid-traversal-lang-observation
# ---------------------------------------------------------------------------


class TestGryphonObservationParser:
    """Parser coverage for the IS KNOWN / IS UNKNOWN observation predicates."""

    def test_is_unknown_parses(self):
        """req-grid-traversal-lang-observation-1: `field IS UNKNOWN` -> ObservationComparison(unknown)."""
        from tap_grid.gryphon.ast_nodes import ObservationComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS UNKNOWN")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, ObservationComparison)
        assert pred.kind == "unknown"
        assert [s.name for s in pred.field_path.steps if isinstance(s, DotStep)] == ["data", "observed_at"]

    def test_is_known_parses(self):
        """req-grid-traversal-lang-observation-2: `field IS KNOWN` -> ObservationComparison(known)."""
        from tap_grid.gryphon.ast_nodes import ObservationComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS KNOWN")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, ObservationComparison)
        assert pred.kind == "known"

    def test_is_unknown_composes_with_and(self):
        """req-grid-traversal-lang-observation-3: composes inside an AND tree like any leaf."""
        from tap_grid.gryphon.ast_nodes import ObservationComparison

        ast = parse_gryphon(
            'MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS UNKNOWN AND n.data.kind = "reading"'
        )
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, AndPred)
        leaves = [pred.left, pred.right]
        assert any(isinstance(leaf, ObservationComparison) and leaf.kind == "unknown" for leaf in leaves)

    def test_is_known_composes_with_not(self):
        """req-grid-traversal-lang-observation-3: NOT (x IS KNOWN) is the negated long-form."""
        from tap_grid.gryphon.ast_nodes import ObservationComparison

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE NOT (n.data.observed_at IS KNOWN)")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, NotPred)
        assert isinstance(pred.operand, ObservationComparison)
        assert pred.operand.kind == "known"

    def test_bare_is_still_rejected(self):
        """req-grid-traversal-lang-observation-4: bare `IS` (no KNOWN/UNKNOWN/NULL) fails parse."""
        with pytest.raises(GryphonParseError):
            parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS")


# ---------------------------------------------------------------------------
# TestGryphonObservationExecutor — req-grid-traversal-lang-observation
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonObservationExecutor:
    """Executor coverage for IS KNOWN / IS UNKNOWN on a real nullable column.

    Uses the neutral grid_fixtures PgNode (``grid_fixtures__node``) — whose
    ``observed_at`` is a nullable field — so this core suite exercises the genuine
    null axis without depending on any domain plugin. grid_fixtures is present in
    every profile that runs the core suite (core_dev / core_ci); the rest of this
    file already targets grid_fixtures__* types the same way. Writes go through the
    service layer (create_node), the canonical path for TAP-managed nodes."""

    _TYPE = "grid_fixtures__node"

    def _setup_nodes(self):
        """Three nodes with an observed timestamp, two with NULL (unobserved) — on the
        nullable ``observed_at`` column, exercising the genuine null axis. observed_at
        is simply omitted for the unobserved rows, so the column is NULL."""
        import uuid

        from tap_grid.caller_context import CallerContext
        from tap_grid.services import create_node

        observed = "2026-01-01T00:00:00Z"
        for i in range(3):
            create_node(
                self._TYPE,
                {"name": f"eth{i}", "kind": "nic", "observed_at": observed},
                caller_context=CallerContext(batch_id=str(uuid.uuid7())),
            )
        for name, kind in (("lo0", "loopback"), ("lo1", "tunnel")):
            create_node(
                self._TYPE,
                {"name": name, "kind": kind},
                caller_context=CallerContext(batch_id=str(uuid.uuid7())),
            )

    def _run(self, query: str) -> list:
        search = Search(search_type="gryphon", root="node", name="obs", definition={"query": query})
        return execute_search(search, inputs={})["nodes"]

    def test_is_unknown_selects_unobserved(self):
        """req-grid-traversal-lang-observation-1: IS UNKNOWN returns only the NULL rows."""
        self._setup_nodes()
        nodes = self._run("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS UNKNOWN")
        assert len(nodes) == 2

    def test_is_known_selects_observed(self):
        """req-grid-traversal-lang-observation-2: IS KNOWN returns only the non-NULL rows."""
        self._setup_nodes()
        nodes = self._run("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS KNOWN")
        assert len(nodes) == 3

    def test_known_and_unknown_partition_the_set(self):
        """The two predicates partition the null axis: |KNOWN| + |UNKNOWN| == total."""
        self._setup_nodes()
        known = self._run("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS KNOWN")
        unknown = self._run("MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS UNKNOWN")
        all_nodes = self._run("MATCH (n:grid_fixtures__node)")
        assert len(known) + len(unknown) == len(all_nodes) == 5

    def test_is_unknown_composes_with_and(self):
        """req-grid-traversal-lang-observation-3: AND with IS UNKNOWN narrows the set."""
        self._setup_nodes()
        nodes = self._run(
            'MATCH (n:grid_fixtures__node) WHERE n.data.observed_at IS UNKNOWN AND n.data.kind = "loopback"'
        )
        assert len(nodes) == 1
        assert nodes[0]["name"] == "lo0"


# ---------------------------------------------------------------------------
# TestGryphonRegexParser — req-grid-traversal-lang-regex
# ---------------------------------------------------------------------------


class TestGryphonRegexParser:
    """Parser coverage for the `=~` regex match operator."""

    def test_regex_parses_to_comparison_with_op_regex(self):
        """req-grid-traversal-lang-regex-1: `=~` parses to a Comparison with op=='regex'."""
        ast = parse_gryphon('MATCH (n:grid_fixtures__node) WHERE n.name =~ "github" RETURN n.entity_id AS id')
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.op == "regex"
        assert pred.value == "github"

    def test_regex_needle_may_be_param(self):
        """req-grid-traversal-lang-regex-8: the needle may be a $param."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.name =~ $pattern RETURN n.entity_id AS id")
        assert "pattern" in ast.required_params()

    def test_regex_composes_with_and_or_not(self):
        """req-grid-traversal-lang-regex-9: regex composes inside AND / OR / NOT trees."""
        ast = parse_gryphon(
            'MATCH (n:grid_fixtures__node) WHERE n.name =~ "(?i)token" AND NOT (n.name =~ "imposter") '
            "RETURN n.entity_id AS id"
        )
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, AndPred)
        # Left side is the positive regex comparison; right side is NOT(regex).
        # Locate them by shape (Earley associativity may flip them).
        leaves = [pred.left, pred.right]
        positive = next((leaf for leaf in leaves if isinstance(leaf, Comparison) and leaf.op == "regex"), None)
        assert positive is not None and positive.value == "(?i)token"
        negated = next((leaf for leaf in leaves if isinstance(leaf, NotPred)), None)
        assert negated is not None and isinstance(negated.operand, Comparison)
        assert negated.operand.op == "regex" and negated.operand.value == "imposter"

    def test_regex_on_data_lane_path(self):
        """req-grid-traversal-lang-regex-10: regex on a multi-step data-lane path parses cleanly."""
        ast = parse_gryphon(
            'MATCH (n:grid_fixtures__node) WHERE n.data.tags.url =~ "(?i)github" RETURN n.entity_id AS id'
        )
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.op == "regex"
        assert pred.field_path.variable == "n"
        # Three dot steps: data, tags, url.
        assert [s.name for s in pred.field_path.steps if isinstance(s, DotStep)] == ["data", "tags", "url"]


# ---------------------------------------------------------------------------
# TestGryphonRegexExecutor — req-grid-traversal-lang-regex
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonRegexExecutor:
    """Executor coverage for `=~` — crafted corners that Gridkin's shared fixture
    does not (and should not) carry: a column-NULL row (ConstrainedSource.description is a
    non-nullable TextField but the JSON-key NULL case is the Gridkin witness;
    here we exercise the executor's NULL-pattern short-circuit and the
    metacharacter-in-needle path on crafted ConstrainedSource rows)."""

    def _make(self, *specs):
        """Create characters from (name, bio) tuples."""
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity

        ctx = CallerContext(user=get_caller_context().user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        for name, bio in specs:
            entity = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=bio)

    def _search(self, query, **kwargs):
        return Search(search_type="gryphon", root="node", name="re", definition={"query": query, **kwargs})

    def test_regex_search_semantics_substring_match(self):
        """req-grid-traversal-lang-regex-2: `=~` matches the pattern anywhere in
        the value — no implicit anchoring. The pattern `"token"` matches a name
        that has `token` in the middle, not just at the start."""
        self._make(("alpha-token-1", "x"), ("just-text", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ "token" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["alpha-token-1"]

    def test_regex_explicit_anchors_force_full_match(self):
        """req-grid-traversal-lang-regex-2: `^...$` forces a full-string match;
        only the exactly-equal row matches."""
        self._make(("exact", "x"), ("exact-suffix", "x"), ("prefix-exact", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ "^exact$" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["exact"]

    def test_regex_case_insensitive_inline_flag(self):
        """req-grid-traversal-lang-regex-4: `(?i)` makes the search case-
        insensitive — Postgres consumes the inline flag unaltered (no executor-
        side rewriting)."""
        self._make(("MixedCase", "x"), ("MIXEDCASE", "x"), ("other", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ "(?i)mixedcase" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        # Case-sensitive `=~ "mixedcase"` (no flag) matches neither; with
        # `(?i)` both spellings match. The set is the assertion — sort order
        # between the two equal-modulo-case names is the collation's tiebreaker
        # and not the behavior under test.
        assert sorted(r["name"] for r in rows) == ["MIXEDCASE", "MixedCase"]

    def test_regex_needle_is_regex_text_not_escaped(self):
        """req-grid-traversal-lang-regex-7: `.` is a regex metacharacter (any
        character), not a literal dot — opposite of `NESTING_LINK__grid_fixtures`. The pattern
        `"a.b"` matches `aXb` because `.` is "any char." This is the explicit
        deal of `=~` and must be loud."""
        self._make(("aXb", "x"), ("a.b", "x"), ("axxb", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ "a.b" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        # All three names have `a` + single char + `b` somewhere — `aXb`, `a.b`,
        # `axxb` (the substring `axb`? no — axxb has `a`, `x`, `x`, `b`, so the
        # window `a.b` does NOT match `axx`; `a` then any char then `b` requires
        # exactly one char between). So axxb does NOT match. Result: aXb, a.b.
        assert [r["name"] for r in rows] == ["a.b", "aXb"]

    def test_regex_escaped_dot_forces_literal(self):
        """req-grid-traversal-lang-regex-7: `\\.` in the needle forces a literal
        dot — the same fixture row from above shows the inverse: `aXb` does not
        match `"a\\.b"`, only the literal-dot row does."""
        self._make(("aXb", "x"), ("a.b", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ "a\\.b" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["a.b"]

    def test_regex_null_pattern_returns_empty(self):
        """req-grid-traversal-lang-regex-6: a NULL needle (via `$pattern=None`)
        compiles to a tautologically-false `Q` — the row set is empty, the
        executor does not crash. This is the explicit "NULL pattern doesn't
        crash, doesn't match" contract. The envelope still carries an empty
        `rows` (req-grid-gryphon-rows-2)."""
        self._make(("alpha", "x"), ("beta", "x"))
        envelope = execute_search(
            self._search(
                "MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ $pattern RETURN c.name AS name ORDER BY name"
            ),
            inputs={"pattern": None},
        )
        assert envelope["rows"] == []

    def test_regex_param_pattern_resolves_at_execution(self):
        """req-grid-traversal-lang-regex-8: $pattern resolves at execution time."""
        self._make(("alpha", "x"), ("ALPHA", "x"), ("beta", "x"))
        rows = execute_search(
            self._search(
                "MATCH (c:grid_fixtures__constrained_source) WHERE c.name =~ $pattern RETURN c.name AS name ORDER BY name"
            ),
            inputs={"pattern": "(?i)alpha"},
        )["rows"]
        assert sorted(r["name"] for r in rows) == ["ALPHA", "alpha"]

    def test_regex_on_spine_entity_type(self):
        """req-grid-traversal-lang-regex-10: regex works on the spine
        entity_type field — a bare type-prefix match for `^character` returns
        every character row regardless of which type-scan executor path the
        query takes."""
        self._make(("aragorn", "x"), ("boromir", "x"))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.entity_type =~ "^grid_fixtures__constrained_source" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert sorted(r["name"] for r in rows) == ["aragorn", "boromir"]

    def test_regex_empty_field_value_vs_non_empty_pattern(self):
        """req-grid-traversal-lang-regex-11 (TCK-mined corner): an empty field
        value does not match a non-empty pattern. `'' ~ 'x'` is false in
        Postgres — the empty-string row is dropped. Crafted in test_gryphon
        because PgNode fixture rows all carry non-empty names; here we set
        ConstrainedSource.description to '' inline to exercise the empty-vs-non-empty corner
        without forcing a fixture row."""
        self._make(("with-content", "abc"), ("empty-bio", ""))
        rows = execute_search(
            self._search(
                'MATCH (c:grid_fixtures__constrained_source) WHERE c.data.description =~ "a" RETURN c.name AS name ORDER BY name'
            ),
            inputs={},
        )["rows"]
        assert [r["name"] for r in rows] == ["with-content"]


class TestMaterializeRowsDistinctFailClosed:
    """The shared row backend fails closed on the dormant DISTINCT flag.

    `plan.distinct` is unreachable via a query today (`ReturnClause` has no
    `distinct` field), so these pin the backend contract directly, below the
    service layer: a set flag must *reject*, never silently no-op (`GRY-ARCH-3`)
    — both over an aggregate plan (`req-grid-traversal-exec-row-materialization-14`)
    and over a non-aggregate plan (the not-yet-wired `.values().distinct()`). The
    reject fires before the queryset is touched, so no database is needed.
    """

    def _plan(self, *, distinct: bool, aggregate: bool):
        from tap_grid.gryphon.executor import MaterializationPlan

        return MaterializationPlan(
            queryset=None,
            pre_annotations={},
            group_pairs=(("_c0", "a"),),
            aggregate_annotations={"_agg": object()} if aggregate else {},
            aggregate_pairs=(),
            order_cols=(),
            distinct=distinct,
        )

    def test_distinct_over_aggregate_rejects(self):
        from tap_grid.gryphon.executor import materialize_rows

        with pytest.raises(SearchExecutionError, match=r"aggregate"):
            materialize_rows(self._plan(distinct=True, aggregate=True))

    def test_non_aggregate_distinct_fails_closed(self):
        from tap_grid.gryphon.executor import materialize_rows

        with pytest.raises(SearchExecutionError, match=r"not implemented yet"):
            materialize_rows(self._plan(distinct=True, aggregate=False))


def _start_a_fresh_batch() -> None:
    """Give the caller context a new batch id, keeping the harness actor.

    Extracted rather than inlined three times because the inline spelling
    (``get_caller_context().user``) is an Optional deref the mypy ratchet counts
    once per site; one annotated helper keeps the new class at zero new entries.
    """
    import uuid

    from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

    current = get_caller_context()
    assert current is not None, "the pytest harness sets an actor; without one nothing here can write"
    set_caller_context(CallerContext(user=current.user, batch_id=str(uuid.uuid4())))


# ---------------------------------------------------------------------------
# TestGryphonInPatternVariableReuse — tap#743, req-grid-traversal-lang-shape-9
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonInPatternVariableReuse:
    """A variable at two positions of ONE pattern is a join, and now joins.

    Reported against an okta query that asked for the people who both hold an
    application in an org AND belong to that org — ``(p)-[…]->(x)-[…]->(o)<-[…]-(p)``
    — and got the second position's fan-out back instead of the intersection.

    The reporter read the symptom as "the closing ``(p)`` binds as a FRESH
    variable, so the answer is a cross product". The lowering says otherwise, and
    the distinction is why the fix lands where it does: ``_build_var_bindings``
    kept the FIRST occurrence and skipped the rest (``if ... not in bindings``),
    so the repeat position was not a second binding — it was **no binding at
    all**, an unconstrained join position whose only contribution was its own
    label filter. Same wrong row count, different mechanism.

    The sibling shapes were already fenced — reuse across MATCH clauses raises
    (``req-grid-traversal-lang-shape-8``) and a comma join raises — which is
    exactly why this one survived: it is the only reuse the chain lowering can
    actually express, so it fell through every guard written for the ones it
    cannot.
    """

    def _setup_graph(self) -> tuple[Entity, Entity, Entity]:
        """local and foreign both link to org; only local links to it TWICE.

        The decoy is load-bearing. With one source the buggy and the fixed
        answers are the same size, and the test would pass against the defect.
        """
        from tap_grid.models import Edge

        _start_a_fresh_batch()

        local = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="local")
        foreign = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="foreign")
        org = Entity.objects.create(entity_type="grid_fixtures__constrained_target", name="org")

        def link(a: Entity, b: Entity, edge_type: str) -> None:
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=a,
                to_entity=b,
                edge_type=edge_type,
            )

        link(local, org, "CONSTRAINED_LINK__grid_fixtures")
        link(foreign, org, "CONSTRAINED_LINK__grid_fixtures")
        link(local, org, "NESTING_LINK__grid_fixtures")
        return local, foreign, org

    REUSED = (
        "MATCH (p:grid_fixtures__constrained_source)"
        "-[:CONSTRAINED_LINK__grid_fixtures]->(o:grid_fixtures__constrained_target)"
        "<-[:NESTING_LINK__grid_fixtures]-(p) "
        "RETURN p.name AS pname"
    )
    DISTINCT = (
        "MATCH (p:grid_fixtures__constrained_source)"
        "-[:CONSTRAINED_LINK__grid_fixtures]->(o:grid_fixtures__constrained_target)"
        "<-[:NESTING_LINK__grid_fixtures]-(q) "
        "RETURN p.name AS pname"
    )

    def _rows(self, query: str) -> list[str]:
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        return sorted(r["pname"] for r in execute_search(search, inputs={})["rows"])

    def test_repeated_node_variable_is_unified(self):
        """Only ``local`` satisfies BOTH legs, so only ``local`` comes back.

        Against the defect this returned ``["foreign", "local"]`` — ``foreign``
        has no NESTING_LINK at all and was admitted purely because the closing
        ``(p)`` constrained nothing.
        """
        self._setup_graph()
        assert self._rows(self.REUSED) == ["local"]

    def test_distinct_variables_still_mean_two_positions(self):
        """The control: renaming the second ``p`` to ``q`` must NOT unify.

        Without this the previous test could pass for the wrong reason (a fix
        that over-constrained every chain). ``foreign`` reappears here because
        ``q`` is genuinely a different position.
        """
        self._setup_graph()
        assert self._rows(self.DISTINCT) == ["foreign", "local"]

    def test_repeated_variable_across_a_reversed_leg(self):
        """The join also constrains when the second leg points the other way.

        ``(p)-[:C]->(o)-[:N]->(p)`` asks for a ``p`` that points at ``o`` and is
        pointed back at by it. Only ``foreign`` is, so the extra ``NESTING_LINK``
        this test adds is the whole answer — and ``local``, which reaches ``o``
        by ``C`` exactly as ``foreign`` does, is the discriminator: against the
        defect both came back.
        """
        from tap_grid.models import Edge

        _local, foreign, org = self._setup_graph()
        _start_a_fresh_batch()
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=org,
            to_entity=foreign,
            edge_type="NESTING_LINK__grid_fixtures",
        )

        query = (
            "MATCH (p:grid_fixtures__constrained_source)"
            "-[:CONSTRAINED_LINK__grid_fixtures]->(o:grid_fixtures__constrained_target)"
            "-[:NESTING_LINK__grid_fixtures]->(p) "
            "RETURN p.name AS pname"
        )
        assert self._rows(query) == ["foreign"]

    def test_self_loop_single_hop_envelope(self):
        """``(a)-[e]->(a)`` on the single-hop envelope road — the OTHER dispatch site.

        One edge, so this never reaches the advanced executor; it proves the fix
        sits in the shared chain lowering rather than on one road.
        """
        from tap_grid.models import Edge

        local, foreign, org = self._setup_graph()
        _start_a_fresh_batch()
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=local,
            to_entity=local,
            edge_type="NESTING_LINK__grid_fixtures",
        )

        query = "MATCH (a:grid_fixtures__constrained_source)" "-[e:NESTING_LINK__grid_fixtures]->(a) RETURN a, e"
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        result = execute_search(search, inputs={})
        assert {n["entity_id"] for n in result["nodes"]} == {str(local.pk)}
        assert len(result["edges"]) == 1

    def test_repeated_edge_variable_is_unified(self):
        """``e`` at two hops is ONE Edge row, not two — the edge half of the rule.

        No single edge can be both an out-edge of ``o`` and an in-edge of it on
        this graph, so the answer is empty; before the fix the second ``e`` was
        dropped and this returned ``local`` and ``foreign``.
        """
        self._setup_graph()
        query = (
            "MATCH (p:grid_fixtures__constrained_source)"
            "-[e:CONSTRAINED_LINK__grid_fixtures]->(o:grid_fixtures__constrained_target)"
            "<-[e:NESTING_LINK__grid_fixtures]-(q:grid_fixtures__constrained_source) "
            "RETURN p.name AS pname"
        )
        assert self._rows(query) == []

    def test_one_name_for_a_node_and_an_edge_is_refused(self):
        """No Entity is an Edge row, so there is no join to apply — reject, loudly.

        Under the old first-occurrence-wins binding the edge simply aliased the
        node and the query answered something no one asked for.
        """
        self._setup_graph()
        query = (
            "MATCH (a:grid_fixtures__constrained_source)"
            "-[a:CONSTRAINED_LINK__grid_fixtures]->(b:grid_fixtures__constrained_target) "
            "RETURN b.name AS n"
        )
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        with pytest.raises(SearchExecutionError, match="names both a node and an edge"):
            execute_search(search, inputs={})

    def test_label_on_a_later_occurrence_is_still_the_variable_s_label(self):
        """``(p)…(p:T)`` must resolve ``p.data.k`` against ``T``.

        The binding keeps the first position (shallower, single-valued), and the
        first position here carries no label. Since the two positions are now one
        entity, the label from the later occurrence is the variable's label —
        without this the WHERE would fail for want of a model.
        """
        from tap_plugin.grid_fixtures.models import ConstrainedSource

        local, foreign, _org = self._setup_graph()
        # `p.data.name` reads the DOMAIN row, so the bare Entities the fixture
        # creates need backing rows for the predicate to have anything to read.
        ConstrainedSource.objects.create(entity=local, name="local", description="")
        ConstrainedSource.objects.create(entity=foreign, name="foreign", description="")
        query = (
            "MATCH (p)-[:CONSTRAINED_LINK__grid_fixtures]->(o:grid_fixtures__constrained_target)"
            "<-[:NESTING_LINK__grid_fixtures]-(p:grid_fixtures__constrained_source) "
            "WHERE p.data.name = $who "
            "RETURN p.name AS pname"
        )
        search = Search(search_type="gryphon", root="node", name="test", definition={"query": query})
        rows = execute_search(search, inputs={"who": "local"})["rows"]
        assert [r["pname"] for r in rows] == ["local"]


# ---------------------------------------------------------------------------
# TestGryphonParamNullParser / Executor — req-grid-traversal-lang-param-null
#
# The optional-filter demand shape: "an optional ?x= filter; when the caller
# does not supply it, do not constrain on it." Before this construct there was
# no way to write a predicate about a PARAMETER by itself, which produced three
# different workarounds in shipped plugin code (okta-tap's type-slug sentinel,
# duo-tap + gitlab-tap's over-matching STARTS_WITH/ENDS_WITH pair, teleport-tap
# simply not parameterizing its scene searches at all).
# ---------------------------------------------------------------------------


class TestGryphonParamNullParser:
    """Parser coverage for the `$param IS [NOT] NULL` input predicate."""

    def test_param_is_null_parses(self):
        """req-grid-traversal-lang-param-null-1: `$p IS NULL` parses to ParamNullTest."""
        from tap_grid.gryphon.ast_nodes import ParamNullTest

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE $org IS NULL")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, ParamNullTest)
        assert pred.param == "org"
        assert pred.negated is False

    def test_param_is_not_null_parses(self):
        """req-grid-traversal-lang-param-null-1: `$p IS NOT NULL` parses with negated=True."""
        from tap_grid.gryphon.ast_nodes import ParamNullTest

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE $org IS NOT NULL")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, ParamNullTest)
        assert pred.negated is True

    def test_param_null_test_composes_in_or(self):
        """req-grid-traversal-lang-param-null-2: the optional-filter idiom parses as an OR tree."""
        from tap_grid.gryphon.ast_nodes import ParamNullTest

        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE $org IS NULL OR n.data.org = $org")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, OrPred)
        assert isinstance(pred.left, ParamNullTest)
        assert isinstance(pred.right, Comparison)

    def test_param_null_test_contributes_a_required_param(self):
        """req-grid-traversal-lang-param-null-3: a param named ONLY in a null-test is still
        required. Absent stays an error — the guard that catches a caller who forgot to wire
        the filter at all, which would otherwise silently return everything."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE $org IS NULL")
        assert ast.required_params() == frozenset({"org"})

    def test_bare_param_is_rejected(self):
        """req-grid-traversal-lang-param-null-6: `$p` alone is not a predicate."""
        with pytest.raises(GryphonParseError):
            parse_gryphon("MATCH (n:grid_fixtures__node) WHERE $org")

    def test_param_equality_still_parses_as_a_comparison(self):
        """The `$` param surface is shared — `n.x = $p` must not be misread as a param test."""
        ast = parse_gryphon("MATCH (n:grid_fixtures__node) WHERE n.data.org = $org")
        assert ast.where_clause is not None  # nosec B101
        pred = ast.where_clause.predicate
        assert isinstance(pred, Comparison)
        assert pred.value == ParamRef(name="org")


class TestParamNullFoldCoversEveryWhereSlot:
    """Structural pin: the fold must reach EVERY `where_clause` the AST can carry.

    `_fold_ast_param_predicates` rewrites exactly two slots — `GryphonAST.where_clause`
    and each `NotExistsClause.where_clause` — and `_filter_predicate_for_bindings` raises
    if a `ParamNullTest` survives into it. That tripwire fails closed, but it only covers
    the one walker it lives in; a predicate reaching a DIFFERENT walker that drops
    silently would recreate the accept-and-drop that GRY-ARCH-3 forbids, and the symptom
    would be a filter quietly withdrawing itself rather than an error.

    Today the two slots are the complete set: no other AST dataclass declares a
    `where_clause`, and `optional_match_clause` in the grammar takes patterns only, with
    no WHERE to carry. That is a fact about the current AST shape, not a guarantee — so
    this test asserts it structurally rather than leaving it to a reviewer's grep.

    If this fails, the AST grew a WHERE the fold does not visit. Add the slot to
    `_fold_ast_param_predicates` FIRST, then add the class here. Do not simply widen the
    expected set: that would record the drift instead of fixing it.

    Written because two independent reviewers raised the same question about fold
    coverage and each closed it with "unverifiable from my view" — evidence that lives
    only in a review thread has to be re-derived by every later reader, and this does
    not.
    """

    def test_only_two_ast_types_declare_a_where_clause(self) -> None:
        import dataclasses
        import inspect

        from tap_grid.gryphon import ast_nodes

        carriers = {
            name
            for name, obj in inspect.getmembers(ast_nodes, inspect.isclass)
            if dataclasses.is_dataclass(obj)
            and obj.__module__ == ast_nodes.__name__
            and any(f.name == "where_clause" for f in dataclasses.fields(obj))
        }
        assert carriers == {"GryphonAST", "NotExistsClause"}, (  # nosec B101
            "The AST grew a `where_clause` the param-null fold may not visit: "
            f"{sorted(carriers)}. Teach `_fold_ast_param_predicates` to rewrite it "
            "before widening this assertion."
        )

    def test_the_fold_itself_refuses_an_absent_input(self) -> None:
        """Defence in depth: the fold must not treat a MISSING key as null.

        `req-grid-traversal-lang-param-null-3` makes an absent input an error, and the
        required-param collection enforces it upstream — so this branch should never see
        one. That is exactly why it matters which way it fails if it ever does: `None` is
        the value that WITHDRAWS the filter, so reading a missing key as `None` would turn
        a caller who forgot to wire the filter into a query that silently returns
        everything.

        Called directly rather than through `execute_search`, deliberately: going through
        the front door only re-tests the upstream check, and the whole point is what this
        function does if that check is ever bypassed or reordered.
        """
        from tap_grid.gryphon.ast_nodes import ParamNullTest
        from tap_grid.gryphon.executor import _fold_param_predicates

        with pytest.raises(SearchExecutionError, match="was not supplied"):
            _fold_param_predicates(ParamNullTest(param="org", negated=False), {})

    def test_the_fold_still_treats_an_explicit_none_as_null(self) -> None:
        """Counterpart: a SUPPLIED null must still fold to true, or the refusal overreached."""
        from tap_grid.gryphon.ast_nodes import ParamNullTest
        from tap_grid.gryphon.executor import _fold_param_predicates

        assert _fold_param_predicates(ParamNullTest(param="org", negated=False), {"org": None}) is True  # nosec B101
        assert _fold_param_predicates(ParamNullTest(param="org", negated=False), {"org": "x"}) is False  # nosec B101

    def test_the_fold_rewrites_both_of_them(self) -> None:
        """Non-vacuity counterpart: naming the slots is worthless if the fold skips one."""
        import inspect

        from tap_grid.gryphon.executor import _fold_ast_param_predicates

        source = inspect.getsource(_fold_ast_param_predicates)
        assert "ast.where_clause" in source  # nosec B101
        assert "not_exists_clauses" in source  # nosec B101


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonParamNullExecutor:
    """Executor coverage: absent vs null vs empty-string, and the fold's construct effect."""

    OPTIONAL_FILTER = "MATCH (c:grid_fixtures__constrained_source) " "WHERE $org IS NULL OR c.name = $org"

    def _setup(self, names: tuple[str, ...] = ("Aragorn", "Boromir", "Celeborn", "Denethor", "Eowyn")) -> None:
        import uuid

        from tap_plugin.grid_fixtures.models import ConstrainedSource

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Entity as _Entity

        current = get_caller_context()
        assert current is not None  # nosec B101
        ctx = CallerContext(user=current.user, batch_id=str(uuid.uuid4()))
        set_caller_context(ctx)
        for name in names:
            entity = _Entity.objects.create(entity_type="grid_fixtures__constrained_source", name=name)
            ConstrainedSource.objects.create(entity=entity, name=name, description=f"{name} bio")

    def _run(self, query: str, inputs: dict[str, Any]) -> dict[str, Any]:
        search = Search(search_type="gryphon", root="node", name="param-null", definition={"query": query})
        return execute_search(search, inputs=inputs)

    def test_absent_param_is_still_an_error(self):
        """req-grid-traversal-lang-param-null-3: ABSENT != NULL. A param named in the query
        and not supplied at all remains a loud caller error, exactly as before this construct."""
        self._setup()
        with pytest.raises(SearchExecutionError, match="requires inputs"):
            self._run(self.OPTIONAL_FILTER, inputs={})

    def test_null_param_widens_to_everything(self):
        """req-grid-traversal-lang-param-null-4: an explicitly NULL input means 'do not
        constrain on this' — the whole optional filter drops out and every row is returned."""
        self._setup()
        envelope = self._run(self.OPTIONAL_FILTER, inputs={"org": None})
        assert len(envelope["nodes"]) == 5

    def test_supplied_param_filters_exactly(self):
        """req-grid-traversal-lang-param-null-4: a supplied input constrains normally, with an
        EXACT match — no sentinel, no STARTS_WITH/ENDS_WITH over-match."""
        self._setup()
        envelope = self._run(self.OPTIONAL_FILTER, inputs={"org": "Aragorn"})
        assert [n["name"] for n in envelope["nodes"]] == ["Aragorn"]

    def test_empty_string_is_a_value_not_an_absence(self):
        """req-grid-traversal-lang-param-null-5: '' is an ordinary supplied value. It is NOT
        null and NOT absent — it constrains, and matches only a literally-empty name. A caller
        wiring a blank `?org=` query-string value must map it to None itself."""
        self._setup()
        envelope = self._run(self.OPTIONAL_FILTER, inputs={"org": ""})
        assert envelope["nodes"] == []

    def test_kills_the_starts_with_ends_with_over_match(self):
        """The duo-tap / gitlab-tap workaround (`name STARTS_WITH $x AND name ENDS_WITH $x`)
        selects 'ababa' when asked for 'aba'. The param-null idiom does not."""
        self._setup(names=("aba", "ababa"))
        over = self._run(
            "MATCH (c:grid_fixtures__constrained_source) " "WHERE c.name STARTS_WITH $x AND c.name ENDS_WITH $x",
            inputs={"x": "aba"},
        )
        assert sorted(n["name"] for n in over["nodes"]) == ["aba", "ababa"]  # the defect, pinned
        exact = self._run(self.OPTIONAL_FILTER, inputs={"org": "aba"})
        assert [n["name"] for n in exact["nodes"]] == ["aba"]

    def test_constant_false_where_is_refused_not_silently_emptied(self):
        """req-grid-traversal-lang-param-null-7: a WHERE that folds to constant FALSE under the
        supplied inputs is refused loudly with a named remedy rather than guessing an empty
        result shape (which differs between envelope, row and aggregate RETURNs)."""
        self._setup()
        with pytest.raises(SearchExecutionError, match="constant FALSE"):
            self._run(
                "MATCH (c:grid_fixtures__constrained_source) WHERE $org IS NOT NULL AND c.name = $org",
                inputs={"org": None},
            )

    def test_widened_query_emits_the_unfiltered_sql(self):
        """Construct effect (GRY-ARCH-3): when the input is NULL the predicate must actually
        LEAVE the plan, not be lowered as a no-op. The emitted SQL is byte-identical to the
        same query written without any WHERE clause."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._setup()
        widened = explain_gryphon_raw(self.OPTIONAL_FILTER, {"org": None})
        unfiltered = explain_gryphon_raw("MATCH (c:grid_fixtures__constrained_source)", {})
        assert [s.sql for s in widened["sql"].statements] == [s.sql for s in unfiltered["sql"].statements]

    def test_supplied_param_keeps_the_filter_in_the_plan(self):
        """The other half of the construct-effect pair: a supplied input must reach the SQL."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._setup()
        filtered = explain_gryphon_raw(self.OPTIONAL_FILTER, {"org": "Aragorn"})
        unfiltered = explain_gryphon_raw("MATCH (c:grid_fixtures__constrained_source)", {})
        assert [s.sql for s in filtered["sql"].statements] != [s.sql for s in unfiltered["sql"].statements]


# ---------------------------------------------------------------------------
# MIN / MAX aggregates -- req-grid-gryphon-minmax
# ---------------------------------------------------------------------------


class TestGryphonMinMaxParser:
    """req-grid-gryphon-minmax-1/-2/-9: MIN / MAX parse as aggregate items; the rest stay refused."""

    def test_min_and_max_parse_as_aggregate_items(self):
        """req-grid-gryphon-minmax-1: both functions, any letter case, carry the field path."""
        from tap_grid.gryphon.ast_nodes import AggregateReturnItem

        ast = parse_gryphon(
            "MATCH (a)-[:R]->(b) RETURN a.entity_id AS id, MIN(b.data.score) AS lo, max(b.data.seen_at) AS hi, COUNT(b) AS n"
        )
        assert ast.return_clause.items is not None
        aggs = [i for i in ast.return_clause.items if isinstance(i, AggregateReturnItem)]
        assert [(a.aggregate.function, a.alias) for a in aggs] == [("min", "lo"), ("max", "hi"), ("count", "n")]
        assert aggs[0].aggregate.argument.variable == "b"
        assert [getattr(s, "name", None) for s in aggs[0].aggregate.argument.steps] == ["data", "score"]

    @pytest.mark.parametrize("fn", ["MIN", "MAX"])
    def test_alias_is_mandatory(self, fn):
        """req-grid-gryphon-minmax-1: like COUNT, an aggregate without AS is a parse error."""
        with pytest.raises(GryphonParseError):
            parse_gryphon(f"MATCH (a)-[:R]->(b) RETURN {fn}(b.data.score)")

    @pytest.mark.parametrize("fn", ["MIN", "MAX"])
    def test_bare_variable_argument_names_the_field_path_form(self, fn):
        """req-grid-gryphon-minmax-2: MIN(n) is refused, and the message names the accepted form."""
        with pytest.raises(GryphonParseError) as exc:
            parse_gryphon(f"MATCH (a)-[:R]->(b) RETURN {fn}(b) AS x")
        msg = str(exc.value)
        assert f"{fn}(b)" in msg and f"{fn}(b.data.<field>)" in msg
        assert "Error trying to process rule" not in msg  # lark's wrapper is unwrapped

    @pytest.mark.parametrize(
        "ret, named",
        [
            ("SUM(b.data.score) AS x", "SUM is not a supported aggregate"),
            ("sum (b.data.score) AS x", "SUM is not a supported aggregate"),
            ("AVG(b.data.score) AS x", "AVG is not a supported aggregate"),
            ("AVERAGE(b.data.score)", "AVERAGE is not a supported aggregate"),
            ("COUNT(*) AS x", r"COUNT\(\*\) is not supported"),
            ("COUNT(DISTINCT b) AS x", r"COUNT\(DISTINCT \.\.\.\) is not supported"),
            ("a.data.k AS k, SUM(b.data.score) AS x", "SUM is not a supported aggregate"),
        ],
    )
    def test_other_aggregates_still_rejected(self, ret, named):
        """req-grid-gryphon-minmax-9 (amends count-5): SUM / AVG / COUNT(*) / COUNT(DISTINCT) stay refused,
        by name, and the message lists the supported aggregates."""
        with pytest.raises(GryphonParseError, match=named) as exc:
            parse_gryphon(f"MATCH (a)-[:R]->(b) RETURN {ret}")
        assert "COUNT, MIN and MAX" in str(exc.value)
        assert "No terminal matches" not in str(exc.value)

    def test_field_named_like_an_unsupported_aggregate_still_parses(self):
        """A field called `sum` or `avg` is an ordinary field path; only a call `SUM(` is refused."""
        ast = parse_gryphon("MATCH (a)-[:R]->(b) RETURN b.data.sum AS s, b.data.avg")
        assert ast.return_clause.items is not None and len(ast.return_clause.items) == 2


class _MinMaxFixture:
    """Executor coverage for MIN / MAX over a vulnerability -> finding -> alert graph.

    Built from generic grid_fixtures nodes shaped like the motivating query: hubs stand
    in for vulnerabilities, leaves for findings, nodes for alerts. The alert fields used
    are ``severity_score`` (integer column), ``observed_at`` (date-time column), ``kind``
    (the scanner) and ``tags`` (a JSON column, given a typed sub-key schema where a test
    needs one).
    """

    ONE_HOP = "MATCH (f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
    TWO_HOP = (
        "MATCH (v:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(f:grid_fixtures__leaf)"
        "-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
    )

    def _build(self) -> None:
        """Vulnerabilities A, B, C -> findings -> alerts; B's alerts are all unobserved (NULL)."""
        import uuid
        from datetime import datetime

        from tap_plugin.grid_fixtures.models import PgHub, PgLeaf, PgNode

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ambient = get_caller_context()
        assert ambient is not None
        set_caller_context(CallerContext(user=ambient.user, batch_id=str(uuid.uuid4())))

        def make(model: Any, entity_type: str, name: str, **fields: Any) -> Any:
            entity = Entity.objects.create(entity_type=entity_type, name=name)
            model.objects.create(entity=entity, name=name, **fields)
            return entity

        def link(src: Any, dst: Any) -> None:
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=src,
                to_entity=dst,
                edge_type="PG_LINKS__grid_fixtures",
            )

        def t(iso: str | None) -> datetime | None:
            return datetime.fromisoformat(iso) if iso else None

        vulns = {n: make(PgHub, "grid_fixtures__hub", n) for n in ("CVE-A", "CVE-B", "CVE-C")}
        findings = {n: make(PgLeaf, "grid_fixtures__leaf", n) for n in ("f1", "f2", "f3", "f4")}
        # (name, severity, observed_at, scanner, finding)
        alerts = [
            ("a1", 5, "2026-03-02T10:00:00+00:00", "scanner-x", "f1"),
            ("a2", 9, "2026-03-01T09:00:00+00:00", "scanner-y", "f1"),
            ("a3", 7, "2026-03-05T00:00:00+00:00", "scanner-x", "f2"),
            ("a4", 3, None, "scanner-y", "f3"),
            ("a5", 4, None, "scanner-y", "f3"),
            ("a6", 8, "2026-03-10T12:00:00+00:00", "scanner-x", "f4"),
        ]
        for name, sev, seen, scanner, fnd in alerts:
            alert = make(PgNode, "grid_fixtures__node", name, severity_score=sev, observed_at=t(seen), kind=scanner)
            link(findings[fnd], alert)
        for vuln, fnds in (("CVE-A", ("f1", "f2")), ("CVE-B", ("f3",)), ("CVE-C", ("f4",))):
            for fnd in fnds:
                link(vulns[vuln], findings[fnd])

    def _rows(self, query: str, inputs: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        search = Search(search_type="gryphon", root="node", name="minmax", definition={"query": query})
        rows: list[dict[str, Any]] = execute_search(search, inputs=inputs or {})["rows"]
        return rows


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonMinMaxExecutor(_MinMaxFixture):
    """Executor coverage for MIN / MAX over the vulnerability -> finding -> alert graph."""

    # -- the motivating shape ------------------------------------------------

    def test_earliest_alert_and_highest_score_per_vulnerability(self):
        """The motivating query: earliest created/observed time and highest score per vulnerability,
        over a finding -> alert traversal, mixed with COUNT under one implicit GROUP BY (minmax-3/-5/-6)."""
        self._build()
        rows = self._rows(
            self.TWO_HOP + "RETURN v.name AS vulnerability, MIN(a.data.observed_at) AS first_seen, "
            "MAX(a.data.severity_score) AS highest, COUNT(a) AS alerts ORDER BY vulnerability"
        )
        assert rows == [
            {"vulnerability": "CVE-A", "first_seen": "2026-03-01T09:00:00Z", "highest": 9, "alerts": 3},
            # every alert of CVE-B is unobserved: NULL is ignored, an all-NULL group is NULL (minmax-5)
            {"vulnerability": "CVE-B", "first_seen": None, "highest": 4, "alerts": 2},
            {"vulnerability": "CVE-C", "first_seen": "2026-03-10T12:00:00Z", "highest": 8, "alerts": 1},
        ]

    def test_last_report_per_scanner(self):
        """MAX of a date-time per group: the most recent report per scanner (NULLs ignored)."""
        self._build()
        rows = self._rows(
            self.ONE_HOP + "RETURN a.data.kind AS scanner, MAX(a.data.observed_at) AS last_report ORDER BY scanner"
        )
        assert rows == [
            {"scanner": "scanner-x", "last_report": "2026-03-10T12:00:00Z"},
            {"scanner": "scanner-y", "last_report": "2026-03-01T09:00:00Z"},
        ]

    def test_all_aggregate_return_is_one_row(self):
        """req-grid-gryphon-minmax-3: with no group key the whole match set is one group, one row."""
        self._build()
        rows = self._rows(
            self.ONE_HOP + "RETURN MIN(a.data.severity_score) AS lo, MAX(a.data.severity_score) AS hi, "
            "MIN(a.data.observed_at) AS first, COUNT(a) AS n"
        )
        assert rows == [{"lo": 3, "hi": 9, "first": "2026-03-01T09:00:00Z", "n": 6}]

    def test_integer_result_is_a_number_not_a_string(self):
        """req-grid-gryphon-minmax-6: numeric fields return numbers."""
        self._build()
        (row,) = self._rows(self.ONE_HOP + "RETURN MAX(a.data.severity_score) AS hi")
        assert row["hi"] == 9 and isinstance(row["hi"], int)

    def test_order_by_an_aggregate_column(self):
        """MIN / MAX columns are ordinary RETURN outputs: ORDER BY and LIMIT apply to them."""
        self._build()
        rows = self._rows(
            self.TWO_HOP + "RETURN v.name AS vulnerability, MAX(a.data.severity_score) AS highest "
            "ORDER BY highest DESC LIMIT 2"
        )
        assert [(r["vulnerability"], r["highest"]) for r in rows] == [("CVE-A", 9), ("CVE-C", 8)]

    # -- typing (minmax-4) ----------------------------------------------------

    @pytest.mark.parametrize(
        "field, declared",
        [
            ("name", "string"),
            ("is_open", "boolean"),
            ("tags", "object"),
            ("tags.anything", "an open blob"),
            ("not_a_declared_field", "an undeclared field"),
        ],
    )
    @pytest.mark.parametrize("fn", ["MIN", "MAX"])
    def test_untyped_argument_is_rejected_naming_the_accepted_types(self, fn, field, declared):
        """req-grid-gryphon-minmax-4: a plain string, boolean, object, array or opaque blob raises."""
        self._build()
        with pytest.raises(SearchExecutionError) as exc:
            self._rows(self.ONE_HOP + f"RETURN {fn}(a.data.{field}) AS x")
        assert f"{fn}(a.data.{field})" in str(exc.value) or "has no declared scalar type" in str(exc.value)
        assert "date-time" in str(exc.value) and "integer" in str(exc.value)

    def test_array_argument_is_rejected(self, monkeypatch):
        """req-grid-gryphon-minmax-4: a declared array is not comparable."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode

        self._build()
        monkeypatch.setattr(PgNode, "FIELD_CRUD_SCHEMA", {**PgNode.FIELD_CRUD_SCHEMA, "tags": {"type": "array"}})
        with pytest.raises(SearchExecutionError, match="no declared scalar type|declared"):
            self._rows(self.ONE_HOP + "RETURN MIN(a.data.tags) AS x")

    def test_spine_and_edge_arguments_are_rejected(self):
        """Only a typed data-lane field of a labelled node is comparable (spine / edge / unlabelled refused)."""
        self._build()
        for arg in ("a.name", "a.created_at", "a.entity_id"):
            with pytest.raises(SearchExecutionError, match=r"typed data-lane field"):
                self._rows(self.ONE_HOP + f"RETURN MIN({arg}) AS x")
        with pytest.raises(SearchExecutionError, match=r"typed data-lane field"):
            self._rows(
                "MATCH (f:grid_fixtures__leaf)-[e:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
                "RETURN MIN(e.data.edge_type) AS x"
            )
        with pytest.raises(SearchExecutionError, match=r"typed data-lane field"):
            self._rows("MATCH (f)-[:PG_LINKS__grid_fixtures]->(a) RETURN MIN(a.data.severity_score) AS x")

    def test_unknown_variable_is_rejected(self):
        self._build()
        with pytest.raises(SearchExecutionError, match="Unknown variable 'zz'"):
            self._rows(self.ONE_HOP + "RETURN MIN(zz.data.severity_score) AS x")

    def test_number_declared_field_compares_numerically(self, monkeypatch):
        """A `number` field returns the stored value, compared numerically."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode

        self._build()
        monkeypatch.setattr(
            PgNode, "FIELD_CRUD_SCHEMA", {**PgNode.FIELD_CRUD_SCHEMA, "severity_score": {"type": "number"}}
        )
        (row,) = self._rows(self.ONE_HOP + "RETURN MIN(a.data.severity_score) AS lo, MAX(a.data.severity_score) AS hi")
        assert row == {"lo": 3, "hi": 9}

    def test_date_time_text_column_compares_as_an_instant_not_as_text(self, monkeypatch):
        """req-grid-gryphon-minmax-4: a text column declared `date-time` compares as an instant.

        As text "2026-03-01T09:00:00+02:00" < "2026-03-01T08:30:00+00:00" would be false even
        though it is the earlier instant (07:00Z vs 08:30Z) -- the pair that text comparison gets wrong.
        """
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode

        self._build()
        PgNode.objects.filter(name="a1").update(description="2026-03-01T09:00:00+02:00")  # 07:00Z
        PgNode.objects.filter(name="a2").update(description="2026-03-01T08:30:00+00:00")  # 08:30Z
        PgNode.objects.filter(name="a3").update(description="2026-03-01T08:45:00Z")  # 08:45Z
        PgNode.objects.filter(name__in=["a4", "a5", "a6"]).update(description="2026-03-02T00:00:00+00:00")
        monkeypatch.setattr(
            PgNode,
            "FIELD_CRUD_SCHEMA",
            {**PgNode.FIELD_CRUD_SCHEMA, "description": {"type": "string", "format": "date-time"}},
        )
        (row,) = self._rows(self.ONE_HOP + "RETURN MIN(a.data.description) AS lo, MAX(a.data.description) AS hi")
        assert row == {"lo": "2026-03-01T07:00:00Z", "hi": "2026-03-02T00:00:00Z"}

    def test_date_format_returns_iso_date(self, monkeypatch):
        """`format: date` compares as a date and returns YYYY-MM-DD."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode

        self._build()
        for name, day in (("a1", "2026-03-09"), ("a2", "2026-03-10"), ("a3", "2026-02-28")):
            PgNode.objects.filter(name=name).update(description=day)
        PgNode.objects.filter(name__in=["a4", "a5", "a6"]).update(description="2026-03-01")
        monkeypatch.setattr(
            PgNode,
            "FIELD_CRUD_SCHEMA",
            {**PgNode.FIELD_CRUD_SCHEMA, "description": {"type": "string", "format": "date"}},
        )
        (row,) = self._rows(self.ONE_HOP + "RETURN MIN(a.data.description) AS lo, MAX(a.data.description) AS hi")
        assert row == {"lo": "2026-02-28", "hi": "2026-03-10"}

    # -- JSON scalar sub-key parity (minmax-7) --------------------------------

    def test_json_sub_key_matches_the_column_answer(self, monkeypatch):
        """req-grid-gryphon-minmax-7: a typed JSON scalar sub-key answers exactly as the column does."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode

        self._build()
        for node in PgNode.objects.all():
            node.tags = {
                "score": node.severity_score,
                "seen": node.observed_at.isoformat() if node.observed_at else None,
                "nested": {"score": node.severity_score},
            }
            node.save()
        monkeypatch.setattr(
            PgNode,
            "FIELD_CRUD_SCHEMA",
            {
                **PgNode.FIELD_CRUD_SCHEMA,
                "tags": {
                    "type": "object",
                    "properties": {
                        "score": {"type": "integer"},
                        "seen": {"type": ["string", "null"], "format": "date-time"},
                        "nested": {"type": "object", "properties": {"score": {"type": "integer"}}},
                    },
                },
            },
        )
        column = self._rows(
            self.ONE_HOP + "RETURN a.data.kind AS scanner, MIN(a.data.severity_score) AS lo, "
            "MAX(a.data.observed_at) AS hi ORDER BY scanner"
        )
        sub_key = self._rows(
            self.ONE_HOP + "RETURN a.data.kind AS scanner, MIN(a.data.tags.score) AS lo, "
            "MAX(a.data.tags.seen) AS hi ORDER BY scanner"
        )
        bracket = self._rows(
            self.ONE_HOP + 'RETURN a.data.kind AS scanner, MIN(a.data.tags["score"]) AS lo, '
            'MAX(a.data.tags["seen"]) AS hi ORDER BY scanner'
        )
        nested = self._rows(
            self.ONE_HOP + "RETURN a.data.kind AS scanner, MIN(a.data.tags.nested.score) AS lo ORDER BY scanner"
        )
        assert column == sub_key == bracket
        assert [r["lo"] for r in nested] == [r["lo"] for r in column]
        assert column[0]["hi"] == "2026-03-10T12:00:00Z"

    def test_json_sub_key_with_undeclared_type_is_rejected(self):
        """The JSON column's schema declares no sub-key types today, so the sub-key is an opaque blob."""
        self._build()
        with pytest.raises(SearchExecutionError, match="no declared scalar type"):
            self._rows(self.ONE_HOP + "RETURN MIN(a.data.tags.score) AS x")

    # -- every aggregate path applies or rejects (minmax-8) -------------------

    def test_optional_match_rejects_min_and_max(self):
        """req-grid-gryphon-minmax-8: the OPTIONAL MATCH scoreboard names COUNT as its only aggregate."""
        self._build()
        for fn in ("MIN", "MAX"):
            with pytest.raises(SearchExecutionError, match=rf"supports only COUNT; got {fn}"):
                self._rows(
                    "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
                    f"RETURN f.entity_id AS id, {fn}(a.data.severity_score) AS x"
                )

    def test_where_filters_before_the_aggregate(self):
        """MIN / MAX see only the rows that survive WHERE."""
        self._build()
        (row,) = self._rows(
            self.ONE_HOP + 'WHERE a.data.kind = "scanner-y" RETURN MAX(a.data.severity_score) AS hi, COUNT(a) AS n'
        )
        assert row == {"hi": 9, "n": 3}

    def test_result_is_primitives_only(self):
        """req-grid-gryphon-minmax-6 / rows-5: every cell of a MIN / MAX row is JSON-serialisable."""
        import json

        self._build()
        rows = self._rows(
            self.TWO_HOP + "RETURN v.name AS v, MIN(a.data.observed_at) AS t, MAX(a.data.severity_score) AS s"
        )
        json.dumps(rows)  # raises on a datetime / Decimal / UUID

    # -- the all-aggregate defect found while building this (GRY-TEST-7) -------

    @pytest.mark.spec("req-grid-gryphon-count-4")
    def test_all_aggregate_count_alone_is_one_row(self):
        """Regression: `RETURN COUNT(a)` with no group key answered one row PER MATCH (count 1 each).

        Found while building req-grid-gryphon-minmax-3: `.values()` with no columns grouped by every
        model column. It predates MIN / MAX and affects COUNT alone, so it is pinned without them.
        """
        self._build()
        assert self._rows(self.ONE_HOP + "RETURN COUNT(a) AS n") == [{"n": 6}]
        assert self._rows(self.TWO_HOP + "RETURN COUNT(a) AS n") == [{"n": 6}]

    def test_all_aggregate_over_no_matches_is_one_row_of_zero_and_null(self):
        """SQL aggregate semantics for an empty match set: COUNT is 0, MIN / MAX are NULL (unobserved)."""
        self._build()
        rows = self._rows(
            self.ONE_HOP + 'WHERE a.data.kind = "no-such-scanner" '
            "RETURN COUNT(a) AS n, MIN(a.data.severity_score) AS lo, MAX(a.data.observed_at) AS hi"
        )
        assert rows == [{"n": 0, "lo": None, "hi": None}]

    def test_grouped_aggregate_over_no_matches_has_no_rows(self):
        """With a group key an empty match set has no groups, hence no rows (unchanged)."""
        self._build()
        rows = self._rows(
            self.ONE_HOP
            + 'WHERE a.data.kind = "no-such-scanner" RETURN a.data.kind AS k, MIN(a.data.severity_score) AS lo'
        )
        assert rows == []

    def test_all_aggregate_limit_zero_is_empty(self):
        self._build()
        assert self._rows(self.ONE_HOP + "RETURN MIN(a.data.severity_score) AS lo LIMIT 0") == []

    def test_min_and_max_lower_to_sql_aggregates(self):
        """Construct effect (GRY-ARCH-3): the aggregates reach the SQL, they are not dropped."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._build()
        sql = " ".join(
            s.sql
            for s in explain_gryphon_raw(
                self.ONE_HOP
                + "RETURN a.data.kind AS k, MIN(a.data.severity_score) AS lo, MAX(a.data.observed_at) AS hi",
                {},
            )["sql"].statements
        )
        assert "MIN(" in sql and "MAX(" in sql and "GROUP BY" in sql

    # -- review findings: malformed stored values, type-scan shape, OPTIONAL MATCH ---

    def test_malformed_stored_value_is_a_refusal_not_a_500(self, monkeypatch):
        """A text column declared `date-time` holding "n/a" fails the Postgres cast; the caller gets a
        SearchExecutionError (a 422), never a raw DataError (the write path does not enforce `format`)."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode
        self._build()
        PgNode.objects.filter(name="a1").update(description="n/a")
        monkeypatch.setattr(
            PgNode,
            "FIELD_CRUD_SCHEMA",
            {**PgNode.FIELD_CRUD_SCHEMA, "description": {"type": "string", "format": "date-time"}},
        )
        with pytest.raises(SearchExecutionError, match="stored value could not be compared"):
            self._rows(self.ONE_HOP + "RETURN MIN(a.data.description) AS lo")
        with pytest.raises(SearchExecutionError, match="stored value could not be compared") as exc:
            self._rows(self.ONE_HOP + "RETURN a.data.kind AS k, MAX(a.data.description) AS hi")
        assert "n/a" not in str(exc.value)  # the driver's text (it quotes the value) stays server-side

    def test_count_alone_over_optional_match_is_one_total_row(self):
        """`RETURN COUNT(w)` with no group key over an OPTIONAL MATCH is one group: one total row."""
        self._build()
        rows = self._rows(
            "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
            "RETURN COUNT(a) AS alerts"
        )
        assert rows == [{"alerts": 6}]

    def test_unsupported_aggregate_is_a_422_on_the_search_path(self):
        """The refusal reaches the caller as SearchExecutionError (the API's 422), naming the aggregate."""
        self._build()
        for ret, named in (
            ("SUM(a.data.severity_score) AS x", "SUM is not a supported aggregate"),
            ("AVG(a.data.severity_score) AS x", "AVG is not a supported aggregate"),
            ("COUNT(*) AS x", "COUNT(*) is not supported"),
            ("COUNT(DISTINCT a) AS x", "COUNT(DISTINCT ...) is not supported"),
        ):
            with pytest.raises(SearchExecutionError, match=re.escape(named)) as exc:
                self._rows(self.ONE_HOP + f"RETURN {ret}")
            assert "COUNT, MIN and MAX" in str(exc.value)


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonNodeOnlyAggregates(_MinMaxFixture):
    """req-grid-gryphon-nodeonly-agg: COUNT / MIN / MAX over a labelled node-only scan.

    Reuses the MinMax fixture builder (6 alerts: severity 5/9/7/3/4/8, three unobserved) but
    asks every question of `MATCH (a:grid_fixtures__node)` with no edge.
    """

    SCAN = "MATCH (a:grid_fixtures__node) "

    def test_count_over_a_node_only_scan(self):
        """nodeonly-agg-1: COUNT(a) is the number of live matching nodes, WHERE narrows first."""
        self._build()
        assert self._rows(self.SCAN + "RETURN COUNT(a) AS n") == [{"n": 6}]
        assert self._rows(self.SCAN + 'WHERE a.data.kind = "scanner-x" RETURN COUNT(a) AS n') == [{"n": 3}]
        assert self._rows('MATCH (a:grid_fixtures__node {kind: "scanner-y"}) RETURN COUNT(a) AS n') == [{"n": 3}]

    def test_count_excludes_soft_deleted_nodes(self):
        from tap_grid.models import Entity

        self._build()
        Entity.objects.filter(name="a1").update(deleted_at="2026-03-20T00:00:00Z")
        assert self._rows(self.SCAN + "RETURN COUNT(a) AS n") == [{"n": 5}]

    def test_min_and_max_over_a_node_only_scan(self):
        """nodeonly-agg-2/-3: typed MIN / MAX, nulls ignored, one row."""
        self._build()
        assert self._rows(
            self.SCAN + "RETURN MIN(a.data.severity_score) AS lo, MAX(a.data.severity_score) AS hi, "
            "MIN(a.data.observed_at) AS first, MAX(a.data.observed_at) AS last, COUNT(a) AS n"
        ) == [{"lo": 3, "hi": 9, "first": "2026-03-01T09:00:00Z", "last": "2026-03-10T12:00:00Z", "n": 6}]

    def test_empty_match_is_one_row_of_zero_and_null(self):
        self._build()
        assert self._rows(
            self.SCAN + "WHERE a.data.severity_score > 100 RETURN COUNT(a) AS n, MAX(a.data.severity_score) AS m"
        ) == [{"n": 0, "m": None}]

    def test_all_null_field_is_null(self):
        self._build()
        assert self._rows(self.SCAN + "WHERE a.data.severity_score < 5 RETURN MIN(a.data.observed_at) AS t") == [
            {"t": None}
        ]

    def test_grouped_node_only_aggregate_with_order_and_limit(self):
        """nodeonly-agg-4: group keys, ORDER BY an alias, LIMIT; groups are not split by a tiebreaker."""
        self._build()
        rows = self._rows(
            self.SCAN + "RETURN a.data.kind AS scanner, COUNT(a) AS n, MAX(a.data.severity_score) AS hi "
            "ORDER BY scanner"
        )
        assert rows == [
            {"scanner": "scanner-x", "n": 3, "hi": 8},
            {"scanner": "scanner-y", "n": 3, "hi": 9},
        ]
        top = self._rows(
            self.SCAN + "RETURN a.data.kind AS scanner, MAX(a.data.severity_score) AS hi ORDER BY hi DESC LIMIT 1"
        )
        assert top == [{"scanner": "scanner-y", "hi": 9}]
        assert self._rows(self.SCAN + "RETURN COUNT(a) AS n LIMIT 0") == []

    def test_agrees_with_the_traversal_path(self):
        """The two lowerings answer the same question the same way (equivalence pin)."""
        self._build()
        node_only = self._rows(self.SCAN + "RETURN MAX(a.data.severity_score) AS hi, MIN(a.data.observed_at) AS t")
        via_edges = self._rows(self.ONE_HOP + "RETURN MAX(a.data.severity_score) AS hi, MIN(a.data.observed_at) AS t")
        assert node_only == via_edges

    def test_json_sub_key_and_cast_paths_work_without_an_edge(self, monkeypatch):
        """nodeonly-agg-2 / minmax-7: the type scan's resolver feeds the same cast machinery."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode
        self._build()
        for node in PgNode.objects.all():
            node.tags = {"score": node.severity_score}
            node.description = node.observed_at.isoformat() if node.observed_at else "2026-04-01T00:00:00+00:00"
            node.save()
        monkeypatch.setattr(
            PgNode,
            "FIELD_CRUD_SCHEMA",
            {
                **PgNode.FIELD_CRUD_SCHEMA,
                "tags": {"type": "object", "properties": {"score": {"type": "integer"}}},
                "description": {"type": "string", "format": "date-time"},
            },
        )
        assert self._rows(self.SCAN + "RETURN MIN(a.data.tags.score) AS lo, MAX(a.data.tags.score) AS hi") == [
            {"lo": 3, "hi": 9}
        ]
        assert self._rows(self.SCAN + "RETURN MAX(a.data.description) AS d") == [{"d": "2026-04-01T00:00:00Z"}]

    @pytest.mark.parametrize(
        "query, message",
        [
            ("MATCH (a) RETURN COUNT(a) AS n", "needs a labelled node"),
            (
                "MATCH (a:grid_fixtures__node) MATCH (b:grid_fixtures__leaf) RETURN COUNT(a) AS n",
                "exactly one top-level MATCH",
            ),
            ("MATCH (a:grid_fixtures__node) RETURN COUNT(b) AS n", "Unknown variable 'b'"),
            ("MATCH (a:grid_fixtures__node) RETURN MAX(b.data.severity_score) AS n", "Unknown variable 'b'"),
            # Refused at parse since returns-7 (tap#1562); nodeonly-agg-7's executor message is the backstop.
            ("MATCH (a:grid_fixtures__node) RETURN a, COUNT(a) AS n", "whole variable 'a'.*cannot be a group key"),
            (
                "MATCH (a:grid_fixtures__node) RETURN a.data.tags AS t, COUNT(a.data.tags.x) AS n",
                "COUNT argument must be",
            ),
            ("MATCH (a:grid_fixtures__node) RETURN COUNT(a.data.kind) AS n", "COUNT argument must be"),
            ("MATCH (a:grid_fixtures__node) RETURN MIN(a.name) AS n", "typed data-lane field"),
            ("MATCH (a:grid_fixtures__node) RETURN MAX(a.data.kind) AS n", "declared {string}"),
            ("MATCH (a:grid_fixtures__node) RETURN MAX(a.data.is_open) AS n", "declared {boolean}"),
            ("MATCH (a:grid_fixtures__node) RETURN a.display.x AS d, COUNT(a) AS n", "display"),
            ("MATCH (a:grid_fixtures__node) RETURN SUM(a.data.severity_score) AS n", "not a supported aggregate"),
            ("MATCH (a:grid_fixtures__node) RETURN COUNT(*) AS n", "COUNT\\(\\*\\) is not supported"),
            ("MATCH (a:grid_fixtures__node) RETURN COUNT(a) AS n ORDER BY nothing", "not a RETURN output"),
        ],
    )
    def test_out_of_scope_shapes_are_refused_not_skipped(self, query, message):
        """nodeonly-agg-5/-6/-7 and minmax-4: every refusal names its remedy."""
        self._build()
        with pytest.raises(SearchExecutionError, match=message):
            self._rows(query)

    def test_where_on_an_unbound_variable_is_refused_not_scoped_away(self):
        """A WHERE term the scan cannot apply must not be dropped: the count would be too high."""
        self._build()
        for where in (
            'x.data.kind = "scanner-x"',
            'a.data.kind = "scanner-x" OR z.data.severity_score = 1',
            'NOT (z.data.kind = "q")',
        ):
            with pytest.raises(SearchExecutionError, match="does not bind"):
                self._rows(self.SCAN + f"WHERE {where} RETURN COUNT(a) AS n")

    def test_grouped_aggregate_over_no_matches_has_empty_rows_not_an_envelope(self):
        """Zero groups answers `rows: []` (strict key), so it is distinguishable from a graph envelope."""
        self._build()
        assert self._rows(self.SCAN + 'WHERE a.data.kind = "none" RETURN a.data.kind AS k, COUNT(a) AS n') == []

    def test_not_exists_with_a_node_only_pattern_is_still_refused(self):
        """nodeonly-agg-8: NOT EXISTS keeps the chain path, which needs an edge, so it refuses."""
        self._build()
        with pytest.raises(SearchExecutionError, match="at least one edge"):
            self._rows(
                self.SCAN + "NOT EXISTS { MATCH (b:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a) } "
                "RETURN COUNT(a) AS n"
            )

    def test_traversal_aggregation_is_unchanged(self):
        """nodeonly-agg-8: edge patterns still take the chain path and keep their answers."""
        self._build()
        assert self._rows(self.ONE_HOP + "RETURN COUNT(a) AS n") == [{"n": 6}]
        with pytest.raises(SearchExecutionError, match="supports only COUNT"):
            self._rows(
                "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
                "RETURN f.entity_id AS id, MAX(a.data.severity_score) AS x"
            )

    def test_aggregate_reaches_the_sql(self):
        """Construct effect (GRY-ARCH-3): the aggregates and the GROUP BY are in the emitted SQL."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._build()
        sql = " ".join(
            s.sql
            for s in explain_gryphon_raw(
                self.SCAN + "RETURN a.data.kind AS k, MAX(a.data.severity_score) AS hi, COUNT(a) AS n", {}
            )["sql"].statements
        )
        assert "MAX(" in sql and "COUNT(" in sql and "GROUP BY" in sql

    # -- JSON group key: a stored JSON null and an absent key are one group (nodeonly-agg-9) --

    def _tag_alerts(self) -> None:
        """a1 stores the key as JSON null, a2 omits it, a3/a4 hold 'x', a5 holds 2, a6 omits it."""
        from tap_plugin.grid_fixtures.models import PgNode as _PgNode

        PgNode: Any = _PgNode
        self._build()
        values: dict[str, Any] = {
            "a1": {"k": None},
            "a2": {},
            "a3": {"k": "x"},
            "a4": {"k": "x"},
            "a5": {"k": 2},
            "a6": {"other": 1},
        }
        for name, tags in values.items():
            PgNode.objects.filter(name=name).update(tags=tags)

    @pytest.mark.spec("req-grid-gryphon-nodeonly-agg-9")
    def test_json_null_and_absent_key_are_one_group(self):
        self._tag_alerts()
        rows = self._rows(self.SCAN + "RETURN a.data.tags.k AS k, COUNT(a) AS n ORDER BY n DESC")
        assert sorted(rows, key=lambda r: (r["k"] is None, str(r["k"]))) == [
            {"k": 2, "n": 1},
            {"k": "x", "n": 2},
            {"k": None, "n": 3},
        ]

    @pytest.mark.spec("req-grid-gryphon-nodeonly-agg-9")
    def test_json_group_key_keeps_its_type_and_order_by_works(self):
        """The rewrite must not turn a number into text, and ORDER BY / LIMIT still apply to the group."""
        self._tag_alerts()
        rows = self._rows(self.SCAN + "RETURN a.data.tags.k AS k, COUNT(a) AS n ORDER BY k LIMIT 1")
        assert len(rows) == 1 and rows[0]["n"] in (1, 2)
        assert isinstance(rows[0]["k"], int) or rows[0]["k"] == "x"
        two = [r for r in self._rows(self.SCAN + "RETURN a.data.tags.k AS k, COUNT(a) AS n") if r["k"] == 2]
        assert two == [{"k": 2, "n": 1}] and isinstance(two[0]["k"], int)

    @pytest.mark.spec("req-grid-gryphon-nodeonly-agg-9")
    def test_a_column_group_key_is_grouped_as_before(self):
        self._tag_alerts()
        assert self._rows(self.SCAN + "RETURN a.data.kind AS k, COUNT(a) AS n ORDER BY k") == [
            {"k": "scanner-x", "n": 3},
            {"k": "scanner-y", "n": 3},
        ]

    @pytest.mark.spec("req-grid-gryphon-nodeonly-agg-9")
    def test_the_traversal_path_collapses_it_too(self):
        self._tag_alerts()
        rows = self._rows(self.ONE_HOP + "RETURN a.data.tags.k AS k, COUNT(a) AS n")
        assert sorted(((r["k"] is None, str(r["k"]), r["n"]) for r in rows)) == [
            (False, "2", 1),
            (False, "x", 2),
            (True, "None", 3),
        ]


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonBareDimensionsMultiStep:
    """The labelless spine scan obeys the same flat-key rule as typed scans."""

    @staticmethod
    def _fixture() -> str:
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        result = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="grid_fixtures__node",
                    payload={"name": "flat-dimension-target", "kind": "fixture"},
                    dimensions=stamp(None, {"tap.cloud": "aws", "dcom": "design"}),
                )
            ],
            batch_name="Gryphon bare dimension regression",
            batch_description="Seed one flat-dimension node through the public write service.",
        )
        assert result.success, result
        return str(result.results[0].entity_id)

    @pytest.mark.spec("req-grid-dimension-query-form-2")
    @pytest.mark.parametrize(
        "path",
        ["n.dimensions.tap.cloud", 'n.dimensions["tap"]["cloud"]', 'n.dimensions["tap"].cloud'],
    )
    @pytest.mark.parametrize("predicate", ["IS NOT NULL", '= "aws"', 'IN ["aws"]'])
    def test_bare_multi_step_dimension_is_refused(self, path: str, predicate: str) -> None:
        from tap_grid.gryphon import execute_gryphon_raw

        self._fixture()
        with pytest.raises(SearchExecutionError, match=r'\["tap\.cloud"\]'):
            execute_gryphon_raw(f"MATCH (n) WHERE {path} {predicate} RETURN n", {})

    @pytest.mark.spec("req-grid-dimension-query-form-1")
    @pytest.mark.parametrize(
        ("path", "value", "matches"),
        [
            ('n.dimensions["tap.cloud"]', "aws", True),
            ('n.dimensions["tap.cloud"]', "gcp", False),
            ('n.dimensions["tap.region"]', "aws", False),
            ("n.dimensions.dcom", "design", True),
        ],
    )
    def test_bare_single_step_dimension_keeps_its_answer(self, path: str, value: str, matches: bool) -> None:
        from tap_grid.gryphon import explain_gryphon_raw

        entity_id = self._fixture()
        capture = explain_gryphon_raw(f'MATCH (n) WHERE {path} = "{value}" RETURN n', {})
        assert capture["sql"].statements, "empty answer must still execute real SQL"
        result_ids = {str(node["entity_id"]) for node in capture["envelope"]["nodes"]}
        assert (entity_id in result_ids) is matches


# ---------------------------------------------------------------------------
# Paging keeps the page's edges (req-grid-search-exec-8)
# ---------------------------------------------------------------------------


def _edge(eid: str, frm: str, to: str, *, lite: bool = False) -> dict[str, Any]:
    spine = {"entity_id": eid, "entity_type": "edge"}
    if lite:
        return spine
    return {**spine, "data": {"entity_id": eid, "from_entity_id": frm, "to_entity_id": to, "edge_type": "LINKS"}}


def _paging_search() -> Search:
    return Search(name="Hub and Spoke", search_type="gryphon", root="node", definition={"query": HUB_SPOKE_QUERY})


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonPagingKeepsEdges:
    @pytest.mark.spec("req-grid-search-exec-8")
    def test_a_paged_real_search_returns_its_edges(self):
        """Through the real executor: a page holding every node keeps every edge between them."""
        import uuid

        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge

        current = get_caller_context()
        assert current is not None
        set_caller_context(CallerContext(user=current.user, batch_id=str(uuid.uuid4())))
        hub = Entity.objects.create(entity_type="grid_fixtures__constrained_source", name="Hub")
        for name in ("North", "South"):
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=hub,
                to_entity=Entity.objects.create(entity_type="grid_fixtures__constrained_target", name=name),
                edge_type="CONSTRAINED_LINK__grid_fixtures",
            )
        page = execute_search(_paging_search(), inputs={"entity_id": str(hub.pk)}, limit=10)["results"]
        assert len(page["nodes"]) == 3
        assert len(page["edges"]) == 2

    @pytest.mark.spec("req-grid-search-exec-8")
    def test_node_paging_keeps_edges_whose_endpoints_are_on_the_page(self, monkeypatch):
        import tap_grid.search as search_module

        nodes = [{"entity_id": n} for n in ("a", "b", "c")]
        edges = [_edge("e1", "a", "b"), _edge("e2", "b", "c"), _edge("e3", "a", "a", lite=True)]
        monkeypatch.setattr(
            search_module, "_dispatch", lambda *_a, **_k: {"nodes": nodes, "edges": edges, "info": {}, "warnings": {}}
        )
        result = execute_search(_paging_search(), inputs={"entity_id": "a"}, limit=2)
        page = result["results"]
        assert [n["entity_id"] for n in page["nodes"]] == ["a", "b"]
        assert [e["entity_id"] for e in page["edges"]] == ["e1"]
        assert page["info"]["total_count"] == 3

    @pytest.mark.spec("req-grid-search-exec-8")
    def test_the_data_lane_wins_over_a_conflicting_top_level_key(self, monkeypatch):
        import tap_grid.search as search_module

        nodes = [{"entity_id": n} for n in ("a", "b", "c")]
        mixed = {**_edge("e1", "a", "b"), "from_entity_id": None, "to_entity_id": "c"}
        monkeypatch.setattr(
            search_module, "_dispatch", lambda *_a, **_k: {"nodes": nodes, "edges": [mixed], "info": {}, "warnings": {}}
        )
        page = execute_search(_paging_search(), inputs={"entity_id": "a"}, limit=2)["results"]
        assert [e["entity_id"] for e in page["edges"]] == ["e1"]

    @pytest.mark.spec("req-grid-search-exec-8")
    def test_unpaged_search_keeps_every_edge(self, monkeypatch):
        import tap_grid.search as search_module

        nodes = [{"entity_id": n} for n in ("a", "b", "c")]
        edges = [_edge("e1", "a", "b"), _edge("e2", "b", "c")]
        monkeypatch.setattr(
            search_module, "_dispatch", lambda *_a, **_k: {"nodes": nodes, "edges": edges, "info": {}, "warnings": {}}
        )
        result = execute_search(_paging_search(), inputs={"entity_id": "a"})
        assert [e["entity_id"] for e in result["edges"]] == ["e1", "e2"]


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonDuplicateReturnKeys(_MinMaxFixture):
    """req-grid-traversal-exec-row-materialization-15: two RETURN items sharing one output key
    are refused at parse, naming the key and the AS remedy (owner ruling Q8a, 2026-12-03).

    Before the ruling the row dict kept whichever item came last and silently dropped the other
    column. The refusal covers explicit `AS` aliases, the implicit key of an unaliased path (its
    last dot-step name), and aggregate aliases, on every row shape.
    """

    REFUSED = [
        # explicit alias twice
        "MATCH (a:grid_fixtures__node) RETURN a.name AS n, a.data.kind AS n",
        # implicit key twice: the same path, and two paths ending in the same step
        "MATCH (a:grid_fixtures__node) RETURN a.name, a.name",
        "MATCH (f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) RETURN f.name, a.name",
        # implicit key against an explicit alias
        "MATCH (a:grid_fixtures__node) RETURN a.name, a.data.kind AS name",
        # a group key and an aggregate sharing an alias, on each row shape
        "MATCH (a:grid_fixtures__node) RETURN a.data.kind AS n, COUNT(a) AS n",
        "MATCH (f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
        "RETURN f.name AS n, COUNT(a) AS n",
        "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
        "RETURN f.name AS c, COUNT(a) AS c",
        # two aggregates sharing an alias
        "MATCH (a:grid_fixtures__node) RETURN COUNT(a) AS n, MAX(a.data.severity_score) AS n",
    ]

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-15")
    @pytest.mark.parametrize("query", REFUSED)
    def test_duplicate_output_key_is_refused_at_parse(self, query: str) -> None:
        with pytest.raises(GryphonParseError, match=r"output column '\w+' more than once.*with AS"):
            parse_gryphon(query)

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-15")
    @pytest.mark.parametrize("query", REFUSED)
    def test_duplicate_output_key_is_refused_on_execute(self, query: str) -> None:
        """Every execute entry point surfaces the parse refusal as the documented caller error,
        and nothing runs: the refusal fires before any dispatch path builds a row."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._build()
        with pytest.raises(SearchExecutionError, match=r"output column '\w+' more than once"):
            self._rows(query)
        with pytest.raises(SearchExecutionError, match=r"more than once"):
            explain_gryphon_raw(query, {})

    def test_refusal_names_the_duplicated_key(self) -> None:
        with pytest.raises(GryphonParseError, match=r"output column 'kind' more than once"):
            parse_gryphon("MATCH (a:grid_fixtures__node) RETURN a.data.kind, a.name AS kind")

    @pytest.mark.spec("req-grid-traversal-exec-row-materialization-15")
    def test_distinct_keys_keep_every_column(self) -> None:
        """The not-refused side: distinct keys, explicit or implicit, each keep their own column."""
        self._build()
        rows = self._rows('MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a.name AS n, a.data.kind AS k')
        assert rows == [{"n": "a1", "k": "scanner-x"}]
        rows = self._rows('MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a.name, a.data.kind')
        assert rows == [{"name": "a1", "kind": "scanner-x"}]
        rows = self._rows(
            self.ONE_HOP + 'WHERE a.name = "a1" RETURN f.name AS finding, a.name, COUNT(a) AS alerts ORDER BY finding'
        )
        assert rows == [{"finding": "f1", "name": "a1", "alerts": 1}]
        assert list(rows[0]) == ["finding", "name", "alerts"]
        # Key order is RETURN order within each kind: group keys, then aggregates
        # (req-grid-traversal-exec-row-materialization-15).
        rows = self._rows(self.ONE_HOP + 'WHERE a.name = "a1" RETURN COUNT(a) AS alerts, f.name AS finding')
        assert list(rows[0]) == ["finding", "alerts"]

    def test_bare_variable_envelope_is_not_a_row_projection(self) -> None:
        """A RETURN of bare variables is a graph envelope: it has no row keys, so naming a variable
        twice drops nothing and is not refused."""
        self._build()
        search = Search(
            search_type="gryphon",
            root="node",
            name="dup-envelope",
            definition={"query": 'MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a, a'},
        )
        result = execute_search(search, inputs={})
        assert [n["name"] for n in result["nodes"]] == ["a1"]
        assert result["rows"] == []


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonMixedReturn(_MinMaxFixture):
    """req-grid-traversal-lang-returns-7: a RETURN mixing a bare variable with a field path or an
    aggregate is refused at parse, on every dispatch shape, naming the variable and the remedy
    (owner ruling Q12a, 2026-12-03, unified-systems-com/tap#1562).

    Before the ruling the node-only type scan skipped the bare item and answered the other columns
    alone, and a multi-MATCH union of type scans emitted one empty row per entity of the bare clause:
    both silent drops (GRY-ARCH-3). Every other shape refused with an internal message naming no
    remedy. A RETURN of bare variables only (duplicates included) and a RETURN of field paths and
    aggregates only are unchanged.
    """

    CHAIN_E = "MATCH (f:grid_fixtures__leaf)-[e:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
    OPTIONAL = "MATCH (f:grid_fixtures__leaf) OPTIONAL MATCH (f)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node) "
    # (shape id, query, the bare variable the refusal must name)
    SHAPES = [
        # the silent drops: node-only type scan without an aggregate or ORDER BY, and the union
        ("type-scan-bare-last", "MATCH (a:grid_fixtures__node) RETURN a.name AS n, a", "a"),
        ("type-scan-bare-first", "MATCH (a:grid_fixtures__node) RETURN a, a.name AS n", "a"),
        ("type-scan-limit", "MATCH (a:grid_fixtures__node) RETURN a.name AS n, a LIMIT 2", "a"),
        ("type-scan-where", 'MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a.name AS n, a', "a"),
        ("type-scan-aliased-bare", "MATCH (a:grid_fixtures__node) RETURN a AS whole, a.name AS n", "a"),
        ("union", "MATCH (f:grid_fixtures__leaf) MATCH (a:grid_fixtures__node) RETURN f.name AS fn, a", "a"),
        # the shapes that refused already, with a message naming no remedy
        ("type-scan-order-by", "MATCH (a:grid_fixtures__node) RETURN a.name AS n, a ORDER BY n", "a"),
        ("type-scan-aggregate", "MATCH (a:grid_fixtures__node) RETURN a, COUNT(a) AS c", "a"),
        ("labelless-scan", "MATCH (a) RETURN a.name AS n, a", "a"),
        ("edge-chain", _MinMaxFixture.ONE_HOP + "RETURN f.name AS n, a", "a"),
        ("edge-chain-bare-edge", CHAIN_E + "RETURN e, a.name AS n", "e"),
        ("edge-chain-limit", _MinMaxFixture.ONE_HOP + "RETURN f.name AS n, a LIMIT 2", "a"),
        ("edge-chain-aggregate", _MinMaxFixture.ONE_HOP + "RETURN f, COUNT(a) AS c", "f"),
        ("multi-hop", _MinMaxFixture.TWO_HOP + "RETURN v.name AS n, a", "a"),
        ("multi-hop-aggregate", _MinMaxFixture.TWO_HOP + "RETURN v, COUNT(a) AS c", "v"),
        ("optional-match-aggregate", OPTIONAL + "RETURN f, COUNT(a) AS c", "f"),
        ("optional-match-mixed", OPTIONAL + "RETURN f.name AS n, f, COUNT(a) AS c", "f"),
        ("path-variable", "MATCH p = (f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a) RETURN p, a.name", "p"),
    ]
    IDS = [s[0] for s in SHAPES]

    def _run_capturing(self, query: str) -> tuple[Any, list[str]]:
        """Run through `execute_search`; return (result or the raised exception, SQL issued on the read alias)."""
        from django.db import connections
        from django.test.utils import CaptureQueriesContext

        from tap_grid.gryphon.executor import READONLY_DB_ALIAS

        with CaptureQueriesContext(connections[READONLY_DB_ALIAS]) as captured:
            try:
                outcome: Any = execute_search(
                    Search(search_type="gryphon", root="node", name="mixed", definition={"query": query}), inputs={}
                )
            except SearchExecutionError as exc:
                outcome = exc
        return outcome, [q["sql"] for q in captured.captured_queries]

    @pytest.mark.spec("req-grid-traversal-lang-returns-7")
    @pytest.mark.parametrize(("shape", "query", "var"), SHAPES, ids=IDS)
    def test_mixed_return_is_refused_at_parse(self, shape: str, query: str, var: str) -> None:
        with pytest.raises(GryphonParseError, match=rf"RETURN mixes the whole variable '{var}' with field paths"):
            parse_gryphon(query)

    @pytest.mark.spec("req-grid-traversal-lang-returns-7")
    @pytest.mark.parametrize(("shape", "query", "var"), SHAPES, ids=IDS)
    def test_mixed_return_is_refused_before_any_sql(self, shape: str, query: str, var: str) -> None:
        """Every execute entry point refuses with the named remedy, and no query reaches the read alias."""
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._build()
        outcome, sql = self._run_capturing(query)
        assert isinstance(outcome, SearchExecutionError), f"{shape}: accepted, answered {outcome!r}"
        message = str(outcome)
        assert f"RETURN mixes the whole variable '{var}'" in message
        if shape == "path-variable":
            # Neither generic remedy runs for a path binding (refused before dispatch).
            assert "is a path variable" in message and "named node or edge" in message
            assert f"`{var}.entity_id AS {var}_id`" not in message
        else:
            assert f"`{var}.entity_id AS {var}_id`" in message and f"`RETURN {var}`" in message
        assert sql == [], f"{shape}: the refusal must fire before any SQL runs; issued {sql}"
        with pytest.raises(SearchExecutionError, match=r"RETURN mixes the whole variable"):
            explain_gryphon_raw(query, {})

    def test_refusal_names_every_bare_variable(self) -> None:
        with pytest.raises(
            GryphonParseError, match=r"the whole variables 'f', 'a' with field paths.*`f.entity_id AS f_id`"
        ):
            parse_gryphon(self.ONE_HOP + "RETURN f, a, f.name AS n")

    @pytest.mark.spec("req-grid-traversal-lang-returns-7")
    def test_capture_is_not_vacuous(self) -> None:
        """The no-SQL assertion above means something: an accepted query on the same alias does issue SQL."""
        self._build()
        outcome, sql = self._run_capturing("MATCH (a:grid_fixtures__node) RETURN a.name AS n")
        assert not isinstance(outcome, Exception) and len(outcome["rows"]) == 6
        assert sql, "the capture saw no SQL for an accepted query, so an empty capture proves nothing"

    @pytest.mark.spec("req-grid-traversal-lang-returns-7")
    def test_all_bare_return_is_unchanged(self) -> None:
        """Positive control: bare variables only, duplicates included (owner ruling Q10a), is a graph."""
        self._build()
        for query, names in (
            ("MATCH (a:grid_fixtures__node) RETURN a", {"a1", "a2", "a3", "a4", "a5", "a6"}),
            ('MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a, a', {"a1"}),
            ("MATCH (f:grid_fixtures__leaf) MATCH (a:grid_fixtures__node) RETURN f, a", None),
            (self.ONE_HOP + 'WHERE a.name = "a1" RETURN f, a', {"f1", "a1"}),
        ):
            outcome, _ = self._run_capturing(query)
            assert not isinstance(outcome, Exception), f"{query}: {outcome}"
            assert outcome["rows"] == []
            got = {n["name"] for n in outcome["nodes"]}
            assert got == (names if names is not None else {"f1", "f2", "f3", "f4", "a1", "a2", "a3", "a4", "a5", "a6"})

    @pytest.mark.spec("req-grid-traversal-lang-returns-7")
    def test_all_projection_return_is_unchanged(self) -> None:
        """Positive control: field paths and aggregates only answer rows, as before."""
        self._build()
        assert self._rows('MATCH (a:grid_fixtures__node) WHERE a.name = "a1" RETURN a.name AS n') == [{"n": "a1"}]
        rows = self._rows(self.ONE_HOP + 'WHERE a.name = "a1" RETURN f.name AS fn, a.name AS an')
        assert rows == [{"fn": "f1", "an": "a1"}]
        rows = self._rows(self.ONE_HOP + "RETURN f.name AS n, COUNT(a) AS c ORDER BY n")
        assert rows == [{"n": "f1", "c": 2}, {"n": "f2", "c": 1}, {"n": "f3", "c": 2}, {"n": "f4", "c": 1}]
        assert self._rows("MATCH (a:grid_fixtures__node) RETURN COUNT(a) AS c") == [{"c": 6}]


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonUnionRowProjection(_MinMaxFixture):
    """req-grid-traversal-lang-shape-12: a row projection (field paths or aggregates) over more than
    one mandatory MATCH clause is refused above the dispatch fork, before any SQL, naming the remedy
    (owner ruling Q13a, 2026-12-03, unified-systems-com/tap#1565).

    Before the ruling a node-only type-scan union ran the projection once per clause: each clause
    projected only its own columns (ragged rows, and one empty `{}` row per entity of a clause that
    projected nothing), applied the whole LIMIT itself, and ORDER BY was refused with a false
    "not a RETURN output" message. A union with a graph-envelope RETURN is unchanged.
    """

    LEAF_NODE = "MATCH (f:grid_fixtures__leaf) MATCH (a:grid_fixtures__node) "
    # (shape id, query, what the unfixed executor did)
    SHAPES = [
        ("ragged-rows", LEAF_NODE + "RETURN f.name AS fn, a.name AS an", "4 {fn} rows then 6 {an} rows"),
        ("empty-rows", LEAF_NODE + "RETURN f.name AS fn", "4 {fn} rows then 6 {} rows"),
        ("limit-per-clause", LEAF_NODE + "RETURN f.name AS fn, a.name AS an LIMIT 1", "2 rows for LIMIT 1"),
        ("order-by", LEAF_NODE + "RETURN f.name AS fn, a.name AS an ORDER BY fn", "false 'not a RETURN output'"),
        (
            "three-clauses",
            "MATCH (v:grid_fixtures__hub) " + LEAF_NODE + "RETURN v.name AS vn, f.name AS fn, a.name AS an",
            "3 + 4 + 6 ragged rows",
        ),
        (
            "same-type-twice",
            "MATCH (a:grid_fixtures__node) MATCH (b:grid_fixtures__node) RETURN a.name AS an, b.name AS bn",
            "6 {an} rows then 6 {bn} rows",
        ),
        ("where", LEAF_NODE + 'WHERE f.name = "f1" RETURN f.name AS fn, a.name AS an', "1 {fn} then 6 {an}"),
        ("unaliased", LEAF_NODE + "RETURN f.name, a.data.kind", "ragged {name} / {kind}"),
        ("aggregate", LEAF_NODE + "RETURN COUNT(a) AS n", "refused, no remedy named"),
    ]
    IDS = [s[0] for s in SHAPES]

    @staticmethod
    def _run_capturing(query: str) -> tuple[Any, list[str]]:
        """Run through `execute_search`; return (result or the raised exception, SQL issued on the read alias)."""
        from django.db import connections
        from django.test.utils import CaptureQueriesContext

        from tap_grid.gryphon.executor import READONLY_DB_ALIAS

        with CaptureQueriesContext(connections[READONLY_DB_ALIAS]) as captured:
            try:
                outcome: Any = execute_search(
                    Search(search_type="gryphon", root="node", name="union-rows", definition={"query": query}),
                    inputs={},
                )
            except SearchExecutionError as exc:
                outcome = exc
        return outcome, [q["sql"] for q in captured.captured_queries]

    @pytest.mark.spec("req-grid-traversal-lang-shape-12")
    @pytest.mark.parametrize(("shape", "query", "before"), SHAPES, ids=IDS)
    def test_union_row_projection_is_refused_before_any_sql(self, shape: str, query: str, before: str) -> None:
        from tap_grid.gryphon.executor import explain_gryphon_raw

        self._build()
        outcome, sql = self._run_capturing(query)
        assert isinstance(outcome, SearchExecutionError), f"{shape} (was: {before}): accepted, answered {outcome!r}"
        message = str(outcome)
        assert "exactly one top-level MATCH" in message
        assert "Run one query per MATCH clause" in message and "RETURN only bare variables" in message
        assert sql == [], f"{shape}: the refusal must fire before any SQL runs; issued {sql}"
        with pytest.raises(SearchExecutionError, match=r"Run one query per MATCH clause"):
            explain_gryphon_raw(query, {})

    @pytest.mark.spec("req-grid-traversal-lang-shape-12")
    @pytest.mark.parametrize(
        "tail",
        [
            "ORDER BY f.name",
            "LIMIT 2",
            "RETURN f, a ORDER BY f.name",
            "RETURN f, a LIMIT 2",
            "RETURN f.name AS fn, a.name AS an ORDER BY fn",
            "RETURN f.name AS fn, a.name AS an LIMIT 1",
        ],
    )
    def test_union_order_by_and_limit_lead_with_the_remedy(self, tail: str) -> None:
        """A union's ORDER BY / LIMIT refusal opens with its one remedy, in every RETURN form (req-grid-traversal-lang-shape-12)."""
        self._build()
        outcome, sql = self._run_capturing(self.LEAF_NODE + tail)
        assert isinstance(outcome, SearchExecutionError), outcome
        message = str(outcome).removeprefix("Gryphon search execution failed: ")
        assert message.startswith("Run one query per MATCH clause to use ORDER BY / LIMIT."), message
        # Phrases other pins rely on: order-by-envelope-9's tests and this class's shape table.
        assert "single labelled type-scan" in message and "exactly one top-level MATCH" in message
        assert sql == []

    def test_refusal_names_each_clauses_variables(self) -> None:
        self._build()
        outcome, _ = self._run_capturing(self.LEAF_NODE + "RETURN f.name AS fn, a.name AS an")
        assert "this query has 2" in str(outcome) and "`RETURN f, a`" in str(outcome), outcome

    @pytest.mark.spec("req-grid-traversal-lang-shape-12")
    def test_capture_is_not_vacuous(self) -> None:
        """An accepted union on the same alias does issue SQL, so the empty capture above means something."""
        self._build()
        outcome, sql = self._run_capturing(self.LEAF_NODE + "RETURN f, a")
        assert not isinstance(outcome, Exception), outcome
        assert sql

    @pytest.mark.spec("req-grid-traversal-lang-shape-12")
    def test_union_graph_envelope_is_unchanged(self) -> None:
        """Positive control: a union with bare variables, or with RETURN omitted, is still a graph."""
        self._build()
        names = {"f1", "f2", "f3", "f4", "a1", "a2", "a3", "a4", "a5", "a6"}
        for query in (self.LEAF_NODE + "RETURN f, a", self.LEAF_NODE.strip()):
            outcome, _ = self._run_capturing(query)
            assert not isinstance(outcome, Exception), f"{query}: {outcome}"
            assert outcome["rows"] == []
            assert {n["name"] for n in outcome["nodes"]} == names

    @pytest.mark.spec("req-grid-traversal-lang-shape-12")
    def test_single_match_row_projection_is_unchanged(self) -> None:
        """Positive control: one MATCH clause projects rows exactly as before, LIMIT and ORDER BY included."""
        self._build()
        rows = self._rows("MATCH (f:grid_fixtures__leaf) RETURN f.name AS fn ORDER BY fn DESC LIMIT 2")
        assert rows == [{"fn": "f4"}, {"fn": "f3"}]
        rows = self._rows(self.ONE_HOP + 'WHERE a.name = "a1" RETURN f.name AS fn, a.name AS an')
        assert rows == [{"fn": "f1", "an": "a1"}]


@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestGryphonIntegerEntityIdNotRefused(_MinMaxFixture):
    """An integer compared with `entity_id` must be refused, not coerced (unified-systems-com/tap#1552).

    Today Django's `UUIDField.to_python` turns `5` into `UUID(int=5)`: the query runs and answers
    zero rows. Registered, not fixed; strict, so this flips red the day the refusal lands.
    """

    @pytest.mark.xfail(
        strict=True,
        reason="unified-systems-com/tap#1552: an integer against entity_id is coerced to UUID(int=n), not refused",
    )
    @pytest.mark.spec("req-grid-search-results-3")
    @pytest.mark.parametrize(
        ("query", "inputs"),
        [
            ("MATCH (a:grid_fixtures__node) WHERE a.entity_id = $id RETURN a.name AS n", {"id": 5}),
            ("MATCH (a:grid_fixtures__node) WHERE a.entity_id = 5 RETURN a.name AS n", {}),
            ("MATCH (a:grid_fixtures__node) WHERE a.entity_id IN [$id] RETURN a.name AS n", {"id": 5}),
        ],
    )
    def test_integer_entity_id_is_refused(self, query: str, inputs: dict[str, Any]) -> None:
        self._build()
        # Any refusal flips this: a message-match here would keep the xfail quietly "expected"
        # if the fix words its refusal differently. The fix asserts its own message.
        with pytest.raises(SearchExecutionError):
            self._rows(query, inputs)
