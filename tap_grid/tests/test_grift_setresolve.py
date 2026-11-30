"""Set-based resolution answers exactly what the per-object lookups answer (``req-grid-import-grift-setresolve``).

The importer resolves a batch's ref nodes, key endpoints, ref edges and explicit ids through one call per
kind: :func:`resolve_identities`, :func:`find_by_natural_keys`, :func:`resolve_edge_identities` and
:func:`existing_entity_ids` (Issue# 1443 - tap). Each must return, for every object, what its per-object
verb returns, or the exception it raises. This file holds the two side by side over one corpus (-2),
counts the statements a set call issues as the batch grows and crosses a chunk boundary (-1), and counts
the read authorisations an import asks for (-3). The per-object verbs keep their own suites (-4).

The playground types are keyed for the length of each test, as the core identity suites key them:
``grid_fixtures__node`` by ``kind`` and ``grid_fixtures__leaf`` by the JSON path ``tags.code``, so the
typed comparison of a JSON value (``1`` is not ``"1"`` is not ``true``; ``1`` is ``1.0``) is exercised.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from tap_grid.edge_identity import _edge_identity_registry, register_edge_identity
from tap_grid.grift import grift_import
from tap_grid.models import Edge
from tap_grid.natural_key import AmbiguousIdentity
from tap_grid.service_types import EdgeIdentityLookup, IdentityLookup, WriteOperation
from tap_grid.services import (
    delete_edge_by_entity,
    delete_node,
    existing_entity_ids,
    find_by_natural_key,
    find_by_natural_keys,
    resolve_edge_identities,
    resolve_edge_identity,
    resolve_identities,
    resolve_identity,
    write_batch,
)
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

pytestmark = pytest.mark.django_db

NODE, LEAF = "grid_fixtures__node", "grid_fixtures__leaf"
PLAIN, DISCRIMINATED, KEYLESS_EDGE = (
    "PG_LINKS__grid_fixtures",
    "SCHEMA_LINK__grid_fixtures",
    "WILDCARD_LINK__grid_fixtures",
)
SPEC = {n: pytest.mark.spec(f"req-grid-import-grift-setresolve-{n}") for n in (1, 2, 3, 4)}


@pytest.fixture(autouse=True)
def keyed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from tap_grid.registry import get_model_class

    monkeypatch.setattr(get_model_class(NODE), "NATURAL_KEY", ("kind",), raising=False)
    monkeypatch.setattr(get_model_class(LEAF), "NATURAL_KEY", ("tags.code",), raising=False)
    before = _edge_identity_registry.all()
    register_edge_identity(PLAIN, {"discriminators": []})
    register_edge_identity(
        DISCRIMINATED, {"discriminators": [{"path": "proficiency", "description": "The skill level."}]}
    )
    register_edge_identity(KEYLESS_EDGE, {"keyless": {"reason": "fixture: every submission is a new edge"}})
    yield
    _edge_identity_registry._reset_for_testing(before)


def _write(*ops: WriteOperation) -> list[Any]:
    result = write_batch(list(ops))
    assert result.success, result.errors
    return [r.entity_id for r in result.results]


def _node(kind: str, entity_type: str = NODE, **fields: Any) -> WriteOperation:
    return WriteOperation(
        verb="create_node", type_slug=entity_type, payload={"name": kind or "n", "kind": kind, **fields}
    )


def _leaf(code: Any) -> WriteOperation:
    return WriteOperation(verb="create_node", type_slug=LEAF, payload={"name": "leaf", "tags": {"code": code}})


def _edge(edge_type: str, a: uuid.UUID, b: uuid.UUID, **properties: Any) -> WriteOperation:
    return WriteOperation(
        verb="create_edge", edge_type=edge_type, from_target=a, to_target=b, payload={"properties": properties}
    )


def _outcome(call: Any) -> Any:
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 — the outcome under comparison
        return exc


def _same(per_object: Any, set_based: Any) -> None:
    """One object's two answers agree: the same result, or the same failure with the same message."""
    if isinstance(per_object, Exception):
        assert type(set_based) is type(per_object), (per_object, set_based)
        candidates = getattr(per_object, "candidates", None)
        if candidates is not None:  # the per-object search names candidates in no set order
            assert sorted(map(str, cast(Any, set_based).candidates)) == sorted(map(str, candidates))
        else:
            assert str(set_based) == str(per_object)
        return
    assert not isinstance(set_based, Exception), (per_object, set_based)
    assert set_based == per_object


@pytest.fixture
def grid() -> dict[str, Any]:
    """Rows the corpus finds, misses, finds twice, and finds only as a tombstone."""
    found, twin_a, twin_b, gone, empty = _write(
        _node("k-found"), _node("k-twin"), _node("k-twin"), _node("k-gone"), _node("")
    )
    assert delete_node(gone, reason="operator").success
    s1, s2, s3, f1 = _write(_leaf("1"), _leaf(1), _leaf(True), _leaf(2.5))
    a, b, c, d = _write(_node("a"), _node("b"), _node("c"), _node("d"))
    src, dst = _write(_node("src", "grid_fixtures__constrained_source"), _node("dst", "grid_fixtures__dual_endpoint"))
    plain_ab, twin1, twin2, plain_gone, keyless_ab, novice = _write(
        _edge(PLAIN, a, b),
        _edge(PLAIN, a, c),
        _edge(PLAIN, a, c),
        _edge(PLAIN, b, c),
        _edge(KEYLESS_EDGE, a, b),
        _edge(DISCRIMINATED, src, dst, proficiency="novice"),
    )
    assert delete_edge_by_entity(plain_gone, reason="operator").success
    return {
        "found": found,
        "twins": {twin_a, twin_b},
        "gone": gone,
        "empty": empty,
        "leaves": (s1, s2, s3, f1),
        "nodes": (a, b, c, d),
        "pair": (src, dst),
        "edges": {"ab": plain_ab, "twins": {twin1, twin2}, "gone": plain_gone, "keyless": keyless_ab, "novice": novice},
    }


def _node_corpus() -> list[IdentityLookup]:
    keyless_type = _a_keyless_type()
    lookups = [
        IdentityLookup(NODE, {"kind": "k-found"}),
        IdentityLookup(NODE, {"kind": "k-missing"}),
        IdentityLookup(NODE, {"kind": "k-twin"}),  # ambiguous
        IdentityLookup(NODE, {"kind": "k-gone"}),  # matches only a tombstone: not found
        IdentityLookup(NODE, {"kind": ""}),  # observed-empty is a value, and is searched
        IdentityLookup(NODE, {}),  # a hole: nothing to find by
        IdentityLookup(NODE, {"kind": "k-found"}),  # the same key twice in one call
        IdentityLookup(LEAF, {"tags": {"code": "1"}}),
        IdentityLookup(LEAF, {"tags": {"code": 1}}),
        IdentityLookup(LEAF, {"tags": {"code": True}}),
        IdentityLookup(LEAF, {"tags": {"code": 1.0}}),  # jsonb compares numbers by value
        IdentityLookup(LEAF, {"tags": {"code": 2.5}}),
        IdentityLookup(LEAF, {"tags": {"code": False}}),
        IdentityLookup(LEAF, {"tags": {"code": ["1"]}}),
        IdentityLookup(LEAF, {"tags": "not an object"}),  # a missing parent is a hole
        IdentityLookup("grid_fixtures__dual_endpoint", {"name": "x"}),  # undeclared: refused
        IdentityLookup("no_such_type", {}),
        IdentityLookup(keyless_type, {}),
    ]
    return [IdentityLookup(lk.type_slug, lk.payload, provisional=uuid.uuid7()) for lk in lookups]


def _a_keyless_type() -> str:
    from tap_grid.natural_key import Keyless
    from tap_grid.registry import get_model_class, list_entity_types

    return next(
        slug for slug in list_entity_types() if isinstance(cast(Any, get_model_class(slug)).NATURAL_KEY, Keyless)
    )


@SPEC[2]
class TestSameAnswers:
    def test_ref_nodes(self, grid: dict[str, Any]) -> None:
        corpus = _node_corpus()
        with transaction.atomic():
            per_object = [
                _outcome(
                    lambda lk=lk: resolve_identity(
                        lk.type_slug, lk.payload, provisional=lk.provisional, dimensions=lk.dimensions
                    )
                )
                for lk in corpus
            ]
            set_based: list[Any] = resolve_identities(corpus)
        assert len(set_based) == len(corpus)
        for one, other in zip(per_object, set_based, strict=True):
            _same(one, other)
        assert set_based[0].found and set_based[0].entity_id == grid["found"]
        assert not set_based[3].found, "a tombstone is never found"
        assert {str(c) for c in set_based[2].candidates} == {str(t) for t in grid["twins"]}
        s1, s2, s3, _ = grid["leaves"]
        assert [set_based[i].entity_id for i in (7, 8, 9, 10)] == [s1, s2, s3, s2]

    def test_more_than_eleven_candidates_name_the_same_eleven(self) -> None:
        """Codex on PR# 1446 - tap: both searches cap candidates at eleven, so both must pick the same eleven."""
        ids = _write(*(_node("k-crowd") for _ in range(13)))
        lookup = IdentityLookup(NODE, {"kind": "k-crowd"}, provisional=uuid.uuid7())
        with transaction.atomic():
            per_object = _outcome(lambda: resolve_identity(NODE, lookup.payload, provisional=lookup.provisional))
            (set_based,) = resolve_identities([lookup])
        assert isinstance(per_object, AmbiguousIdentity) and isinstance(set_based, AmbiguousIdentity)
        assert per_object.candidates == set_based.candidates == sorted(ids)[:11]
        assert str(per_object) == str(set_based)

    def test_scalar_boundaries_match_as_the_column_compares(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Codex on PR# 1446 - tap: an overlong string is not truncated into a match, and an integer outside
        its column's range matches nothing without failing the other objects' answers."""
        from tap_grid.registry import get_model_class

        monkeypatch.setattr(get_model_class(LEAF), "NATURAL_KEY", ("severity_score",), raising=False)
        longest = "x" * 255  # grid_fixtures__node.kind is varchar(255)
        (exact,) = _write(_node(longest))
        _write(
            *(
                WriteOperation(verb="create_node", type_slug=LEAF, payload={"name": "s", "severity_score": n})
                for n in (7, 7, 9)
            )
        )
        corpus = [
            IdentityLookup(NODE, {"kind": longest + "x"}),  # truncated to varchar(255) it would equal `longest`
            IdentityLookup(NODE, {"kind": longest}),
            IdentityLookup(LEAF, {"severity_score": 7}),  # ambiguous
            IdentityLookup(LEAF, {"severity_score": 2147483648}),  # above integer's range
            IdentityLookup(LEAF, {"severity_score": -2147483649}),  # below it
            IdentityLookup(LEAF, {"severity_score": 9}),
        ]
        corpus = [IdentityLookup(lk.type_slug, lk.payload, provisional=uuid.uuid7()) for lk in corpus]
        with transaction.atomic():
            per_object = [
                _outcome(lambda lk=lk: resolve_identity(lk.type_slug, lk.payload, provisional=lk.provisional))
                for lk in corpus
            ]
            set_based: list[Any] = resolve_identities(corpus)
        for one, other in zip(per_object, set_based, strict=True):
            _same(one, other)
        assert not set_based[0].found and set_based[1].entity_id == exact
        assert isinstance(set_based[2], AmbiguousIdentity)
        assert not set_based[3].found and not set_based[4].found and set_based[5].found

    def test_an_overlong_endpoint_key_attaches_to_nothing(self, grid: dict[str, Any]) -> None:
        """An edge-only import naming an endpoint one character past a stored key: no match, so strict mode refuses."""
        longest = "y" * 255
        (exact,) = _write(_node(longest))
        edge = {
            "entity": {"ref": "e", "entity_type": "edge", "dimensions": {}},
            "edge": {
                "edge_type": PLAIN,
                "from_entity_id": str(grid["found"]),
                "to_key": {"entity_type": NODE, "key": {"kind": longest + "y"}},
                "properties": {},
            },
        }
        result = grift_import(_minimal_doc([_batch_container(_batch_entity_id(), edges=[edge])]))
        assert not result.success and {e.code for e in result.errors} == {"dangling_edge"}
        assert not Edge.objects.filter(edge_type=PLAIN, to_entity_id=exact).exists()

    def test_key_endpoints(self, grid: dict[str, Any]) -> None:
        corpus: list[tuple[str, dict[str, Any]]] = [
            (NODE, {"kind": "k-found"}),
            (NODE, {"kind": "k-missing"}),
            (NODE, {"kind": "k-twin"}),
            (NODE, {"kind": "k-gone"}),
            (NODE, {"kind": None}),
            (NODE, {"kind": "k-found", "name": "extra"}),  # not exactly the declared names: refused
            (NODE, {}),
            (LEAF, {"tags.code": 1}),
            (LEAF, {"tags.code": "1"}),
            ("grid_fixtures__dual_endpoint", {"name": "x"}),
            ("no_such_type", {"kind": "x"}),
        ]
        with transaction.atomic():
            per_object = [_outcome(lambda t=t, p=p: find_by_natural_key(t, p)) for t, p in corpus]
            set_based = find_by_natural_keys(corpus)
        for one, other in zip(per_object, set_based, strict=True):
            _same(one, other)
        assert set_based[0] == grid["found"] and set_based[3] is None

    def test_ref_edges(self, grid: dict[str, Any]) -> None:
        a, b, c, d = grid["nodes"]
        src, dst = grid["pair"]
        corpus = [
            EdgeIdentityLookup(PLAIN, a, b, {}),  # found
            EdgeIdentityLookup(PLAIN, str(a).upper(), str(b), {}),  # one endpoint, another spelling
            EdgeIdentityLookup(PLAIN, a, d, {}),  # not found
            EdgeIdentityLookup(PLAIN, a, c, {}),  # ambiguous
            EdgeIdentityLookup(PLAIN, b, c, {}),  # only a tombstone between them: not found
            EdgeIdentityLookup(PLAIN, b, a, {}),  # the reverse direction is another relationship
            EdgeIdentityLookup(KEYLESS_EDGE, a, b, {}),  # a keyless duplicate
            EdgeIdentityLookup(KEYLESS_EDGE, a, d, {}),
            EdgeIdentityLookup(DISCRIMINATED, src, dst, {"proficiency": "novice"}),
            EdgeIdentityLookup(DISCRIMINATED, src, dst, {"proficiency": "expert"}),
            EdgeIdentityLookup(DISCRIMINATED, src, dst, {}),  # an incomplete key
            EdgeIdentityLookup(DISCRIMINATED, src, dst, {"proficiency": ""}),
            EdgeIdentityLookup("ALT_LINK__grid_fixtures", a, b, {}),  # undeclared
            EdgeIdentityLookup(PLAIN, "not-a-uuid", b, {}),
        ]
        corpus = [EdgeIdentityLookup(lk.edge_type, lk.from_id, lk.to_id, lk.properties, uuid.uuid7()) for lk in corpus]
        with transaction.atomic():
            per_object = [
                _outcome(
                    lambda lk=lk: resolve_edge_identity(
                        lk.edge_type, lk.from_id, lk.to_id, lk.properties, provisional=lk.provisional
                    )
                )
                for lk in corpus
            ]
            set_based: list[Any] = resolve_edge_identities(corpus)
        for one, other in zip(per_object, set_based, strict=True):
            _same(one, other)
        assert set_based[0].found and set_based[0].entity_id == grid["edges"]["ab"]
        assert set_based[8].found and set_based[8].entity_id == grid["edges"]["novice"]
        assert not set_based[4].found

    def test_explicit_ids_recognise_tombstones(self, grid: dict[str, Any]) -> None:
        missing = uuid.uuid7()
        assert existing_entity_ids([grid["found"], grid["gone"], missing, grid["edges"]["gone"]]) == {
            grid["found"],
            grid["gone"],
            grid["edges"]["gone"],
        }

    def test_an_explicit_id_naming_a_tombstone_is_refused_as_before(self, grid: dict[str, Any]) -> None:
        for expected_version in (None, 1):
            envelope: dict[str, Any] = {"entity_id": str(grid["gone"]), "entity_type": NODE, "name": "k-gone"}
            if expected_version is not None:
                envelope["entity_expected_version"] = expected_version
            node = {"entity": {**envelope, "dimensions": {}}, "node": {"name": "k-gone", "kind": "k-gone"}}
            result = grift_import(_minimal_doc([_batch_container(_batch_entity_id(), nodes=[node])]))
            assert not result.success, "a tombstone is never revived by an explicit id"
            missing = "absent"
            assert not any(
                e.code == "entity_version_conflict" and getattr(e, "actual_entity_version", missing) is None
                for e in result.errors
            ), f"the tombstone exists, so it is never reported as no entity: {result.errors}"


def _count(call: Any) -> int:
    with transaction.atomic(), CaptureQueriesContext(connection) as captured:
        call()
    return len(captured.captured_queries)


@SPEC[1]
class TestOneQueryPerType:
    def _nodes(self, n: int) -> list[IdentityLookup]:
        return [IdentityLookup(NODE, {"kind": f"n-{i}"}, provisional=uuid.uuid7()) for i in range(n)]

    def _edges(self, n: int, a: uuid.UUID) -> list[EdgeIdentityLookup]:
        return [EdgeIdentityLookup(PLAIN, a, uuid.uuid7(), {}, uuid.uuid7()) for _ in range(n)]

    def test_the_count_does_not_grow_with_the_batch(self, grid: dict[str, Any]) -> None:
        a = grid["nodes"][0]
        for verb, make in (
            (resolve_identities, self._nodes),
            (lambda lks: find_by_natural_keys([(lk.type_slug, lk.payload) for lk in lks]), self._nodes),
            (resolve_edge_identities, lambda n: self._edges(n, a)),
        ):
            assert _count(lambda verb=verb, make=make: verb(make(10))) == _count(
                lambda verb=verb, make=make: verb(make(1000))
            )

    def test_one_statement_per_type_however_many_objects(self, grid: dict[str, Any]) -> None:
        """The values travel as one array per entry, so 10, 1,000 and 1,001 objects cost the same statements."""
        a = grid["nodes"][0]
        for n in (10, 1000, 1001):
            assert _count(lambda n=n: resolve_identities(self._nodes(n))) == _count(
                lambda: resolve_identities(self._nodes(10))
            )
            assert _count(lambda n=n: resolve_edge_identities(self._edges(n, a))) == _count(
                lambda: resolve_edge_identities(self._edges(10, a))
            )

    def test_a_crowded_key_returns_eleven_rows_from_the_database(self) -> None:
        """Codex and Grok on PR# 1446 - tap: the cap is in the statement, not applied after a full fetch."""
        _write(*(_node("k-many") for _ in range(30)))
        with transaction.atomic(), CaptureQueriesContext(connection) as captured:
            (answer,) = resolve_identities([IdentityLookup(NODE, {"kind": "k-many"}, provisional=uuid.uuid7())])
        assert isinstance(answer, AmbiguousIdentity) and len(answer.candidates) == 11
        (search_sql,) = [q["sql"] for q in captured.captured_queries if "LATERAL" in q["sql"]]
        assert "LIMIT 11" in search_sql and "ORDER BY" in search_sql


@SPEC[3]
class TestOneReadAuthorisationPerKind:
    def test_an_import_asks_for_read_once_per_kind_of_lookup(
        self, grid: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tap_auth import policy
        from tap_auth.capabilities import READ_CAPABILITY

        real_authorize = policy.authorize
        reads: Counter[str] = Counter()

        def record(ctx: Any, capability: str, *args: Any, **kwargs: Any) -> Any:
            if capability == READ_CAPABILITY:
                reads[kwargs.get("operation", "")] += 1
            return real_authorize(ctx, capability, *args, **kwargs)

        nodes, edges = [], []
        for i in range(25):
            nodes.append(
                {
                    "entity": {"ref": f"n{i}", "entity_type": NODE, "name": f"n{i}", "dimensions": {}},
                    "node": {"name": f"n{i}", "kind": f"auth-{i}"},
                }
            )
            edges.append(
                {
                    "entity": {"ref": f"e{i}", "entity_type": "edge", "dimensions": {}},
                    "edge": {
                        "edge_type": PLAIN,
                        "from_ref": f"n{i}",
                        "to_key": {"entity_type": NODE, "key": {"kind": "k-found"}},
                        "properties": {},
                    },
                }
            )
        monkeypatch.setattr(policy, "authorize", record)
        result = grift_import(_minimal_doc([_batch_container(_batch_entity_id(), nodes=nodes, edges=edges)]))
        assert result.success, result.errors
        assert reads == Counter({"resolve_identities": 1, "find_by_natural_keys": 1, "resolve_edge_identities": 1})
        assert Edge.objects.filter(edge_type=PLAIN, to_entity_id=grid["found"]).count() == 25

    def test_a_read_refusal_comes_before_any_endpoint_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Codex on PR# 1446 - tap: the endpoint keys are read only after grid.read is authorised."""
        from tap_auth import policy
        from tap_auth.capabilities import READ_CAPABILITY
        from tap_grid.grift import importer

        real_authorize, real_in_batch = policy.authorize, importer._node_key_in_batch
        refused: list[bool] = []
        read: list[str] = []

        def refuse_read(ctx: Any, capability: str, *args: Any, **kwargs: Any) -> Any:
            if capability == READ_CAPABILITY and kwargs.get("operation") == "find_by_natural_keys":
                refused.append(True)
                raise PermissionError("grid.read refused for this test")
            return real_authorize(ctx, capability, *args, **kwargs)

        def record(entity_type: str, *args: Any) -> Any:
            read.append(entity_type)
            return real_in_batch(entity_type, *args)

        monkeypatch.setattr(policy, "authorize", refuse_read)
        monkeypatch.setattr(importer, "_node_key_in_batch", record)
        edge = {
            "entity": {"ref": "e", "entity_type": "edge", "dimensions": {}},
            "edge": {
                "edge_type": PLAIN,
                "from_key": {"entity_type": NODE, "key": {"kind": "a"}},
                "to_key": {"entity_type": NODE, "key": {"kind": "b"}},
                "properties": {},
            },
        }
        result = grift_import(_minimal_doc([_batch_container(_batch_entity_id(), edges=[edge])]))
        assert not result.success and refused == [True]
        assert read == [], "no endpoint is read before the read refusal"


@SPEC[2]
def test_lookup_values_travel_as_unbounded_types() -> None:
    """A bounded cast would truncate or round a value into equality; the transport type has no modifier."""
    from types import SimpleNamespace

    from django.db.models import CharField, DecimalField, IntegerField

    from tap_grid.set_lookup import _transport_type

    char = SimpleNamespace(db_type=lambda connection: "char(2)")
    assert _transport_type(CharField(max_length=3)) == "varchar"
    assert _transport_type(DecimalField(max_digits=5, decimal_places=2)) == "numeric"
    assert _transport_type(IntegerField()) == "integer"
    assert _transport_type(char) == "bpchar"
    with connection.cursor() as cursor:
        cursor.execute("SELECT (%s::varchar[])[1], (%s::numeric[])[1]", [["abcd"], ["1.005"]])
        assert cursor.fetchone() == ("abcd", __import__("decimal").Decimal("1.005"))


@SPEC[4]
def test_the_per_object_verbs_keep_their_signatures() -> None:
    import inspect

    assert list(inspect.signature(resolve_identity).parameters) == [
        "type_slug",
        "payload",
        "caller_context",
        "provisional",
        "dimensions",
    ]
    assert list(inspect.signature(resolve_edge_identity).parameters) == [
        "edge_type",
        "from_id",
        "to_id",
        "properties",
        "caller_context",
        "provisional",
    ]
    assert list(inspect.signature(find_by_natural_key).parameters) == ["type_slug", "properties", "caller_context"]
