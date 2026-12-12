"""``grid.query.help`` — the dialect help's examples cannot rot (req-tap-ai-dialect).

Every worked example in ``tap_ai/dialect/tap_ai.dialect_help.json`` is parsed and executed against a small fixture
grid and its answer shape checked (req-tap-ai-dialect-2), and every refusal's trigger is executed and
must still be refused with the quoted message, so the help cannot keep teaching text Gryphon no longer
says. The tool itself is called through the registry for the topic lookup (req-tap-ai-dialect-1).

The fixture grid uses the neutral grid_fixtures vocabulary the help's examples name:

    core-hub (hub, dimension tap.cloud=aws)
      -PG_LINKS {kind: primary}-> alpha (node, alert, severity 7, observed 2020-01-01, zone east)
      -PG_LINKS {kind: backup}->  beta  (node, alert, severity 3, never observed,       zone west)
      -PG_LINKS {kind: backup}->  gamma (node, info,  severity 1, observed an hour ago,  zone east)
    alpha -PG_NESTS-> leaf-1        beta -PG_NESTS-> leaf-2
    leaf-1 -PG_LINKS-> alpha        leaf-2 -PG_LINKS-> gamma
    policy-gold (hub, kind policy-gold, severity 24; no edges: the LOOKUP row)

Gryphon reads through the ``search_readonly`` connection, so the graph must be committed: the
database tests are transactional, like the Gryphon executor tests.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tap_ai import registry
from tap_ai.errors import ErrorCode, ToolError
from tap_ai.tools.dialect import HELP, load_help
from tap_ai.tools.envelope import from_service
from tap_grid.dimension_map import stamp
from tap_grid.exceptions import SearchExecutionError
from tap_grid.gryphon import parse_gryphon
from tap_grid.gryphon.executor import execute_gryphon_raw

DB = pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])

HELP_DOC = load_help()
EXAMPLES = HELP_DOC["examples"]
REFUSALS = HELP_DOC["refusals"]

NODE = "grid_fixtures__node"
HUB = "grid_fixtures__hub"
LEAF = "grid_fixtures__leaf"
LINKS = "PG_LINKS__grid_fixtures"
NESTS = "PG_NESTS__grid_fixtures"


@pytest.fixture
def fixture_grid() -> None:
    """Build the grid drawn in the module docstring (model-level test writes, as the Gryphon tests do)."""
    from tap_plugin.grid_fixtures.models import PgHub, PgLeaf, PgNode

    from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
    from tap_grid.models import Edge, Entity

    ambient = get_caller_context()
    assert ambient is not None
    set_caller_context(CallerContext(user=ambient.user, batch_id=str(uuid.uuid4())))

    def node(model: Any, entity_type: str, name: str, dimensions: dict[str, str] | None = None, **fields: Any) -> Any:
        # Stored dimensions are keyed by Dimension node id; stamp() resolves the names.
        entity = Entity.objects.create(entity_type=entity_type, name=name, dimensions=stamp(None, dimensions or {}))
        return model.objects.create(entity=entity, name=name, **fields)

    def edge(source: Any, target: Any, edge_type: str, **properties: str) -> None:
        Edge.objects.create(
            entity=Entity.objects.create(entity_type="edge"),
            from_entity=source.entity,
            to_entity=target.entity,
            edge_type=edge_type,
            properties=properties,
        )

    now = datetime.now(UTC)
    hub = node(PgHub, HUB, "core-hub", {"tap.cloud": "aws"}, kind="router", severity_score=5)
    node(PgHub, HUB, "policy-gold", kind="policy-gold", severity_score=24)
    alpha = node(
        PgNode,
        NODE,
        "alpha",
        kind="alert",
        severity_score=7,
        is_open=True,
        observed_at=datetime(2020, 1, 1, tzinfo=UTC),
        tags={"zone": "east"},
    )
    beta = node(PgNode, NODE, "beta", kind="alert", severity_score=3, observed_at=None, tags={"zone": "west"})
    gamma = node(
        PgNode,
        NODE,
        "gamma",
        kind="info",
        severity_score=1,
        observed_at=now - timedelta(hours=1),
        tags={"zone": "east"},
    )
    leaf_1 = node(PgLeaf, LEAF, "leaf-1")
    leaf_2 = node(PgLeaf, LEAF, "leaf-2")
    edge(hub, alpha, LINKS, kind="primary")
    edge(hub, beta, LINKS, kind="backup")
    edge(hub, gamma, LINKS, kind="backup")
    edge(alpha, leaf_1, NESTS)
    edge(beta, leaf_2, NESTS)
    edge(leaf_1, alpha, LINKS)
    edge(leaf_2, gamma, LINKS)


def _edge_type(edge: dict[str, Any]) -> str:
    """An edge's type in the full layer's GRIFT subgraph shape."""
    return str(edge["data"]["edge_type"])


@pytest.mark.spec("req-tap-ai-dialect-2")
@pytest.mark.parametrize("example", EXAMPLES, ids=[e["id"] for e in EXAMPLES])
def test_every_example_parses_without_a_database(example: dict[str, Any]) -> None:
    """Each example's text is accepted by the parser, and names exactly the params it supplies."""
    ast = parse_gryphon(example["query"])
    assert set(ast.required_params()) == set(example["params"]), example["id"]


@DB
@pytest.mark.spec("req-tap-ai-dialect-2")
@pytest.mark.parametrize("example", EXAMPLES, ids=[e["id"] for e in EXAMPLES])
def test_every_example_executes_with_its_answer_shape(fixture_grid: None, example: dict[str, Any]) -> None:
    """Each example runs on the fixture grid and answers in the shape the help promises.

    A non-empty answer is required so the shape check is never vacuous: the fixture grid is built so
    every example has at least one row, node or edge to show.
    """
    try:
        envelope = execute_gryphon_raw(example["query"], dict(example["params"]))
    except SearchExecutionError as exc:
        pytest.fail(f"{example['id']} is refused by Gryphon: {exc}")
    output, _ = from_service(envelope)
    answer = example["answer"]
    if answer["shape"] == "rows":
        assert output["rows"], f"{example['id']}: no rows; the shape check would be vacuous"
        assert output["columns"] == answer["columns"], example["id"]
        assert all(list(row) == answer["columns"] for row in output["rows"]), example["id"]
        assert output["nodes"] == [] and output["edges"] == [], example["id"]
    else:
        assert output["nodes"], f"{example['id']}: no nodes; the shape check would be vacuous"
        assert output["rows"] == [], example["id"]
        assert sorted({n["entity_type"] for n in output["nodes"]}) == sorted(answer["node_types"]), example["id"]
        assert sorted({_edge_type(e) for e in output["edges"]}) == sorted(answer["edge_types"]), example["id"]


@DB
@pytest.mark.spec("req-tap-ai-dialect-1")
@pytest.mark.parametrize("refusal", REFUSALS, ids=[r["id"] for r in REFUSALS])
def test_every_refusal_is_still_refused_with_its_message(fixture_grid: None, refusal: dict[str, Any]) -> None:
    """Each refusal's trigger is refused, and the message still carries the fragment the help quotes."""
    trigger = refusal["trigger"]
    with pytest.raises(SearchExecutionError) as caught:
        execute_gryphon_raw(trigger["query"], dict(trigger["params"]))
    assert refusal["message"] in str(caught.value), f"{refusal['id']}: Gryphon now says {caught.value}"


def _call(inputs: dict[str, Any]) -> dict[str, Any]:
    from tap_grid.caller_context import get_caller_context

    caller = get_caller_context()
    assert caller is not None
    return registry.call(HELP.name, inputs, caller=caller, adapter="test", listed=None)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-ai-dialect-1")
class TestHelpTool:
    def test_whole_help_carries_notes_cypher_refusals_and_examples(self) -> None:
        output = _call({})
        assert output["source"]["spec"] == "tap_grid/specs/spec-grid-traversal-language.md"
        kinds = {topic["kind"] for topic in output["topics"]}
        assert {"clause", "operator", "path", "cypher"} <= kinds
        assert output["refusals"] and output["examples"]
        indexed = {entry["id"] for entry in output["index"]}
        assert indexed == {e["id"] for section in ("topics", "refusals", "examples") for e in output[section]}

    @pytest.mark.parametrize(
        ("topic", "section"),
        [
            ("match", "topics"),
            ("differs-from-cypher", "topics"),
            ("refusal.type-mismatch", "refusals"),
            ("example.optional-count", "examples"),
        ],
    )
    def test_a_topic_returns_that_entry_alone(self, topic: str, section: str) -> None:
        output = _call({"topic": topic})
        assert [entry["id"] for entry in output[section]] == [topic]
        assert all(output[other] == [] for other in ("topics", "refusals", "examples") if other != section)
        assert "index" not in output

    def test_an_unknown_topic_is_refused_with_the_known_ids(self) -> None:
        with pytest.raises(ToolError) as caught:
            _call({"topic": "no-such-topic"})
        assert caught.value.code is ErrorCode.NOT_FOUND
        assert "match" in caught.value.details["known"]
        assert "example.optional-count" in caught.value.details["known"]


def test_the_tool_is_a_discover_read_tool() -> None:
    """grid.discover, read class, and registered: the CLI and /mcp carry it from the same registry."""
    from tap_auth.capabilities import DISCOVER_CAPABILITY

    assert HELP.capability == DISCOVER_CAPABILITY
    assert HELP.tool_class is registry.ToolClass.READ
    # The registry holds the declaration stamped with the app that registered it (req-tap-ai-plugin-tools-6).
    registered = registry.get_tool("grid.query.help")
    assert registered.fn is HELP.fn and registered.app == "tap_ai"
    assert dataclasses.replace(registered, app=None) == HELP
