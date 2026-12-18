"""TAP gryphon executor — lowers a GryphonAST to ORM queries and returns a canonical envelope.

Supported patterns
------------------
Type scan (node-only):
    MATCH (c:character) RETURN c.entity_id, c.name, c.bio

Hub-and-spoke (one hop, WHERE anchor):
    MATCH (a)-[e]-(b)     WHERE a.entity_id = $var   (undirected, one hop)
    MATCH (a)-[e:T]-(b)   WHERE a.entity_id = $var   (typed edge, undirected)
    MATCH (a)-[e]->(b)    WHERE a.entity_id = $var   (outbound only)
    MATCH (a)<-[e]-(b)    WHERE a.entity_id = $var   (inbound only)

Edge-type scan (one hop, no WHERE anchor):
    MATCH (r:realm)-[e:CONTAINS]->(l:location)
    MATCH (a:character)-[e:WIELDS]->(b:artifact)

Multi-hop chain with aggregation (advanced path):
    MATCH (e)-[:HAS_FINDING]->(f:finding)-[:REFERS_TO]->(i:indicator)
    WHERE f.status = "open"
    RETURN e.entity_id AS entity_id, COUNT(f) AS count

NOT EXISTS anti-join subquery:
    MATCH (e)-[:HAS_FINDING]->(f:finding)
    NOT EXISTS { MATCH (x:exception)-[:COVERS_FINDING]->(f) WHERE x.status = "active" }
    RETURN e.entity_id AS entity_id, COUNT(f) AS count

Multiple top-level MATCH clauses are executed independently (UNION semantics) with entity_id
deduplication — advanced-path queries (NOT EXISTS, COUNT, multi-hop) require a single MATCH.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DataError, ProgrammingError
from django.db.models import BooleanField, Expression
from django.utils import timezone

from tap.db_aliases import SEARCH_READONLY
from tap_auth.capabilities import READ_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_grid.exceptions import SearchExecutionError
from tap_grid.grift.subgraph import (
    SubgraphLayer,
    batch_resolve_display,
    batch_resolve_entity_names,
    batch_resolve_icon_urls,
    batch_resolve_typed_models,
    serialize_edge_extended,
    serialize_edge_full,
    serialize_edge_lite,
    serialize_node_extended,
    serialize_node_full,
    serialize_node_lite,
)
from tap_grid.gryphon import read_scope
from tap_grid.gryphon.ast_nodes import (
    AggregateCall,
    AggregateReturnItem,
    AndPred,
    Comparison,
    DotStep,
    FieldPath,
    GryphonAST,
    InComparison,
    IsNullComparison,
    KeyStep,
    LookupClause,
    MatchClause,
    NodePattern,
    NotExistsClause,
    NotPred,
    NowRef,
    ObservationComparison,
    OrPred,
    ParamNullTest,
    ParamRef,
    PathPattern,
    Predicate,
    ReturnClause,
    ReturnItem,
    TemporalComparison,
    WhereClause,
    return_item_key,
)
from tap_grid.gryphon.capture import capture_sql, gryphon_stage
from tap_grid.gryphon.parser import GryphonParseError, parse_gryphon
from tap_grid.gryphon.read_scope import DEFAULT_SCOPE, ReadScope

if TYPE_CHECKING:
    from tap_grid.models import Search


# The read-only, least-privilege search connection. Every raw Gryphon entrypoint
# defaults to it so a caller that omits `db_alias` cannot silently run on the
# writable `default` connection (req-grid-traversal-exec-scope.sec-5). The stored-
# Search path uses the same alias via `tap_grid.search._SEARCH_DB_ALIAS`.
READONLY_DB_ALIAS = SEARCH_READONLY


def execute_gryphon(
    search: Search,
    inputs: dict[str, Any],
    *,
    db_alias: str = READONLY_DB_ALIAS,
    layer: SubgraphLayer = "full",
    clock: Callable[[], datetime] = timezone.now,
) -> dict[str, Any]:
    """Execute a gryphon-type Search and return the canonical graph envelope.

    Args:
        search: A Search instance with search_type="gryphon" and definition["query"].
        inputs: Runtime $var values; must supply all required params from the query.
        db_alias: Database alias for all queries. Defaults to the read-only search alias
            (`READONLY_DB_ALIAS`); pass a writable alias only for a deliberate, reviewed reason.
        layer: GRIFT subgraph return layer (lite, full, extended).
        clock: Supplies ``now()`` for a temporal comparison; read once per execution.

    Returns:
        ``{"nodes": [...], "edges": [...]}`` canonical envelope.

    Raises:
        SearchExecutionError: If the query is malformed, unsupported, or execution fails.
    """
    query = search.definition.get("query", "")
    if not query:
        raise SearchExecutionError("Gryphon search definition is missing 'query'.")

    return execute_gryphon_raw(query, inputs, db_alias=db_alias, layer=layer, clock=clock)


@requires_capability(READ_CAPABILITY, operation="execute_gryphon_raw")
def execute_gryphon_raw(
    query: str,
    inputs: dict[str, Any],
    *,
    db_alias: str = READONLY_DB_ALIAS,
    layer: SubgraphLayer = "full",
    scope: ReadScope = DEFAULT_SCOPE,
    clock: Callable[[], datetime] = timezone.now,
) -> dict[str, Any]:
    """Execute a raw gryphon query string and return the canonical graph envelope.

    Read enforcement (req-tap-auth-service-boundary): this is the second graph-read
    chokepoint besides execute_search — the raw-query path used by the gryphon API,
    panels, and batch_counts. It is gated on `grid.read` (resolved from the active
    CallerContext) so a raw read cannot bypass the stored-Search gate. An
    unauthorized/absent actor fails closed.

    Unlike execute_gryphon(), this does not require a stored Search entity.
    Used by the arrangement runtime and other consumers that hold inline
    gryphon query strings.

    The gate lives on this thin wrapper rather than on the impl so the
    authorization query runs *outside* any SQL-capture window opened by a
    caller (``explain_gryphon_raw`` records the executor's SQL; the cross-cutting
    permission check is not part of the query plan and must not pollute it).

    Args:
        query: A gryphon query string.
        inputs: Runtime $var values; must supply all required params from the query.
        db_alias: Database alias for all queries. Defaults to the read-only search alias
            (`READONLY_DB_ALIAS`); pass a writable alias only for a deliberate, reviewed reason.
        layer: GRIFT subgraph return layer (lite, full, extended).
        scope: What the read may see (req-grid-traversal-exec-read-scope). Defaults to
            ``LiveNow``; only the caller chooses it — no query text can widen it.
        clock: Supplies ``now()`` for a temporal comparison (``req-grid-traversal-lang-temporal-offset``).
            Read once per execution, must return an aware datetime; a fixed clock makes captured SQL
            and Gridkin past / future rows stable.

    Returns:
        ``{"nodes": [...], "edges": [...]}`` canonical envelope.

    Raises:
        SearchExecutionError: If the query is malformed, unsupported, or execution fails.
    """
    from tap_grid.live_dimensions import scope as dimension_scope

    # One currency check of the live dimension vocabulary for the whole read, not one per row
    # presented (req-grid-dimension-reference-9).
    with dimension_scope():
        return _execute_gryphon_raw_impl(query, inputs, db_alias=db_alias, layer=layer, scope=scope, clock=clock)


def _execute_gryphon_raw_impl(
    query: str,
    inputs: dict[str, Any],
    *,
    db_alias: str = READONLY_DB_ALIAS,
    layer: SubgraphLayer = "full",
    scope: ReadScope = DEFAULT_SCOPE,
    clock: Callable[[], datetime] = timezone.now,
) -> dict[str, Any]:
    """Raw-query execution body, without the read gate.

    Separated from ``execute_gryphon_raw`` so authorized callers that record the
    executor's SQL (``explain_gryphon_raw``) can gate once and then run the
    executor inside their capture window without the authorization query being
    recorded as part of the query plan. Not a public entry point — every external
    caller goes through ``execute_gryphon_raw`` (gated) or ``explain_gryphon_raw``
    (gated).
    """
    # The scope is settled first, above parsing and every dispatch fork: a scope this
    # build cannot execute is refused before anything else can happen
    # (req-grid-traversal-exec-read-scope-8).
    scope = read_scope.require_scope(scope)

    if not query:
        raise SearchExecutionError("Gryphon query string is empty.")

    # The documented contract of every execute_* entry point is "malformed query
    # raises SearchExecutionError" — but parse_gryphon raises GryphonParseError,
    # which escaped here as an unhandled exception (a 500 at the API, found by the
    # authenticated api-fuzz pass). Normalize at this chokepoint so every consumer
    # (API, panels, arrangements, batch_counts) sees a caller error, not a crash.
    try:
        ast = parse_gryphon(query)
    except GryphonParseError as exc:
        raise SearchExecutionError(str(exc)) from exc

    # Validate that all required $var names are present in inputs.
    required = ast.required_params()
    missing = required - set(inputs.keys())
    if missing:
        raise SearchExecutionError(f"Gryphon query requires inputs {sorted(missing)} but they were not provided.")

    # Input predicates (`$p IS [NOT] NULL`) are resolved against the supplied
    # inputs HERE, above every dispatch fork, and the WHERE tree is rewritten
    # with them folded out (req-grid-traversal-lang-param-null). Two reasons
    # this is a pre-pass and not a lowering:
    #   1. Correctness. `_filter_predicate_for_bindings` drops an OR whose arm
    #      it cannot scope to a variable — a field-path-less leaf reaching it
    #      would silently delete the entire optional filter, which is the
    #      accept-and-drop class GRY-ARCH-3 forbids. Folding first makes the
    #      leaf unreachable by every walker rather than teaching twelve walkers
    #      about it (GRY-ARCH-4: structural impossibility over a test).
    #   2. Construct effect. A not-supplied input must leave the plan entirely,
    #      so the widened query emits the genuinely unfiltered SQL rather than
    #      a no-op predicate.
    ast = _fold_ast_param_predicates(ast, inputs)

    # ORDER BY / LIMIT operate on row-projection results in general; the one
    # envelope-mode carve-out is a single labelled type-scan, where ORDER BY
    # by field path returns the ordered node envelope (the "latest emission of
    # kind X" panel shape, per req-grid-gryphon-order-by-envelope). Every other
    # envelope dispatch (hub-and-spoke, edge-type scan, multi-hop, bare
    # MATCH (n), multi-clause unions, queries carrying NOT EXISTS / OPTIONAL
    # MATCH) still rejects rather than silently ignore. A union has no row form
    # either (req-grid-traversal-lang-shape-12), so it gets its own message, in every
    # RETURN form, leading with its one remedy: one query per clause.
    if (ast.order_by is not None or ast.limit is not None) and len(ast.match_clauses) > 1:
        raise SearchExecutionError(
            "Run one query per MATCH clause to use ORDER BY / LIMIT. Several MATCH clauses are a union of "
            "independent scans (req-grid-traversal-lang-shape-5) with no shared row order, so ORDER BY / LIMIT "
            "are refused over a union in every RETURN form (req-grid-traversal-lang-shape-12): a row projection "
            "needs exactly one top-level MATCH clause, and envelope ordering is supported only on a single "
            "labelled type-scan (req-grid-gryphon-order-by-envelope). Without ORDER BY / LIMIT, RETURN only "
            "bare variables to get the union as a graph."
        )
    if (
        (ast.order_by is not None or ast.limit is not None)
        and _is_graph_envelope_return(ast.return_clause)
        and not _is_typescan_envelope_query(ast)
    ):
        raise SearchExecutionError(
            "ORDER BY / LIMIT require a row-projection RETURN that names field paths or "
            "aggregates. The only envelope-mode carve-out is a single labelled type-scan — "
            "e.g. MATCH (n:type) ORDER BY n.data.<field> [LIMIT n] — per "
            "req-grid-gryphon-order-by-envelope. Hub-and-spoke, edge-type scans, multi-hop, "
            "bare MATCH (n), and queries carrying NOT EXISTS or OPTIONAL MATCH each have a "
            "different 'what does row order mean here' answer and remain row-projection-only."
        )

    # Path variables: parsed since the grammar's first cut (`match_clause:
    # path_var? pattern`), consumed by nothing — the third accept-and-drop
    # instance the audit names (#247). Refused HERE, above the optional-match /
    # advanced / standard dispatch fork, so no execution path can slip past the
    # guard (`MATCH p = (t) OPTIONAL MATCH ...` never reaches _execute_ast).
    # Apply is impossible today — a bound path has no consumer (no `RETURN p`,
    # no path functions) — so the doctrine leaves refusal with a named remedy.
    # Real binding ships with variable-length paths (#259); this message is the
    # breadcrumb to it.
    for mc in ast.match_clauses:
        if mc.path_var:
            raise SearchExecutionError(
                f"Path variables are not supported yet: `{mc.path_var} =` parses but nothing "
                f"can consume the bound path (no `RETURN {mc.path_var}`, no path functions). "
                f"Remove the `{mc.path_var} =` binding and RETURN node/edge variables instead. "
                "Path binding ships with variable-length paths (tap#259)."
            )

    # A variable bound in more than one MATCH clause: each mandatory clause runs
    # on its own and the results are unioned (req-grid-traversal-lang-shape-5,
    # ruled tap#433), so the second binding would be a fresh scan — never a join
    # back to the first — and the Cypher reader's query would return a silent
    # superset. Refused HERE, above the dispatch fork, like path variables
    # (req-grid-traversal-lang-shape-8). OPTIONAL MATCH and NOT EXISTS share
    # variables with the mandatory MATCH on purpose (the left join and the
    # correlation) and are not mandatory clauses, so they are outside this walk.
    _reject_variables_bound_in_multiple_match_clauses(ast.match_clauses)

    # A WHERE leaf on a variable the ONE mandatory MATCH does not bind is refused here, for the same
    # reason (req-grid-traversal-lang-shape-10); a multi-MATCH union keeps its per-clause scoping.
    _reject_unbound_where_variables(ast)

    # A RETURN item on a variable no mandatory MATCH clause binds is refused for the same reason
    # (req-grid-traversal-lang-shape-11): the type-scan projection skipped it silently.
    _reject_unbound_return_variables(ast)

    # A row projection over several mandatory MATCH clauses is refused here, above the fork, before
    # any SQL (req-grid-traversal-lang-shape-12): each clause would project its own columns, apply its
    # own LIMIT and ORDER BY, and the rows would be concatenated ragged.
    _reject_row_projection_over_union(ast)

    # Every RETURN field path of a row projection meets the v1 projection boundary HERE, above the
    # fork and before `_prepare_temporal`'s LOOKUP reads, so a refused path runs no SQL on any shape
    # (req-grid-traversal-exec-row-materialization-16). The per-tail calls stay as backstops.
    _reject_non_projectable_return_paths(ast)

    # A temporal offset comparison (and its LOOKUPs) is validated and resolved HERE, above the
    # dispatch fork and after folding: shapes it cannot apply to are refused before any path
    # that does not know the leaf can see it, then each lookup is checked by a counting read.
    # The resolved context rides a context variable for the rest of the execution.
    temporal_ctx = _prepare_temporal(ast, inputs, db_alias=db_alias, scope=scope, clock=clock)
    token = _TEMPORAL_CTX.set(temporal_ctx)
    try:
        if ast.optional_match_clauses:
            with gryphon_stage("optional-match"):
                envelope = _execute_optional_match(ast, inputs, db_alias=db_alias, layer=layer, scope=scope)
        elif _has_advanced_features(ast):
            with gryphon_stage("advanced"):
                envelope = _execute_advanced(ast, inputs, db_alias=db_alias, layer=layer, scope=scope)
        else:
            envelope = _execute_ast(ast, inputs, db_alias=db_alias, layer=layer, scope=scope)
    except DjangoValidationError as exc:
        # A comparison value the field cannot hold — a non-UUID against `entity_id`, from a
        # literal or a $param — is refused by Django's field prep deep inside the lookup, on
        # every dispatch path, as a ValidationError the documented contract does not name
        # (req-grid-search-results-3). Normalized here, above the fork, like the parse error.
        raise SearchExecutionError(
            f"A comparison value does not fit the field it is compared with: {' '.join(exc.messages)} "
            "Check the literal or the $param input and supply a value of the field's type "
            '(entity_id takes a UUID string such as "00000000-0000-0000-0000-000000000000").'
        ) from exc
    finally:
        _TEMPORAL_CTX.reset(token)
    # `rows` is always present, even when it is `[]` (req-grid-gryphon-rows-2): set once here,
    # above every fork, so no dispatch path can omit it from a graph envelope or an empty projection.
    envelope.setdefault("rows", [])
    return envelope


@requires_capability(READ_CAPABILITY, operation="explain_gryphon_raw")
def explain_gryphon_raw(
    query: str,
    inputs: dict[str, Any],
    *,
    db_alias: str = READONLY_DB_ALIAS,
    layer: SubgraphLayer = "full",
    scope: ReadScope = DEFAULT_SCOPE,
    clock: Callable[[], datetime] = timezone.now,
) -> dict[str, Any]:
    """Execute a raw gryphon query and return both the envelope and the SQL it ran.

    TAP-IMPLEMENTS: req-grid-traversal-exec-sql-capture@31705bf323bb/e20247cce2ca (surface) — the
        read-only seam that records issued SQL; snapshot tests and `gryphon explain` read it.

    Returns ``{"envelope": <canonical envelope>, "sql": <SqlCapture>}``. The
    ``sql`` value is the ordered, stage-labelled sequence of SELECT statements
    the executor issued — the basis of the Gridkin expected-SQL snapshot (the
    explain-snapshot requirement of ``spec-gridkin-v0.md``, in the
    gryphon_playground plugin repo) and the future
    ``gryphon explain`` developer surface (Gryphon wishlist H3).

    The executor runs unchanged; the SQL is observed via a
    ``connection.execute_wrapper`` for the duration of the call. Because a
    multi-stage query feeds each stage from the prior stage's results, the
    capture happens during execution, not as a pure compile step.

    Args:
        query: A gryphon query string.
        inputs: Runtime $var values; must supply all required params.
        db_alias: Database alias for all queries.
        layer: GRIFT subgraph return layer (lite, full, extended).
        scope: What the read may see; see ``execute_gryphon_raw``.
        clock: Supplies ``now()``; see ``execute_gryphon_raw``.

    Returns:
        ``{"envelope": {...}, "sql": SqlCapture}``.

    Raises:
        SearchExecutionError: If the query is malformed, unsupported, or fails.

    .. tap:capability:: Gryphon explain / SQL capture
       :id: cap-grid-gryphon-explain
       :status: implemented
       :audience: agent; developer
       :affordance: debugging
       :covered-by: pytest:tap_grid/tests/test_gryphon_sql_capture.py

       ``explain_gryphon_raw`` runs a query and returns both the canonical
       envelope and the ordered, stage-labelled SQL the executor issued.
    """
    # Gate runs in this function's own decorator (above), so the authorization
    # query is already done before the capture window opens. Call the impl
    # directly — routing through the gated execute_gryphon_raw would record a
    # second, redundant authz query inside the capture.
    with capture_sql() as capture:
        from tap_grid.live_dimensions import scope as dimension_scope

        with dimension_scope():
            envelope = _execute_gryphon_raw_impl(
                query, inputs, db_alias=db_alias, layer=layer, scope=scope, clock=clock
            )
    return {"envelope": envelope, "sql": capture}


def _has_advanced_features(ast: GryphonAST) -> bool:
    """True if the query needs the advanced row/anti-join/multi-hop executor.

    Namely: NOT EXISTS, COUNT aggregation, a multi-hop pattern, OR a row-
    projection RETURN (field paths, not a bare graph envelope) over an
    edge-bearing pattern. The last case is load-bearing: a single-hop traversal
    with a field-projection RETURN (`MATCH (a)-[:E]->(b) RETURN a.data.x AS x`)
    would otherwise fall through to the single-hop *envelope* path, which only
    emits nodes/edges and SILENTLY IGNORES the projection (returning the wrong
    shape with no rows). Routing it here sends it through `_compute_rows` so the
    projection is actually honored — apply-or-reject, never accept-and-drop.
    """
    if ast.not_exists_clauses:
        return True
    if ast.return_clause.items is not None:
        for item in ast.return_clause.items:
            if isinstance(item, AggregateReturnItem):
                # An aggregate needs the chain machinery only when a pattern has an edge. A
                # node-only scan aggregates in the type-scan path (req-grid-gryphon-nodeonly-agg);
                # a single node-only MATCH is enforced there, the rest are refused in `_execute_ast`.
                if any(len(pattern.edges) > 0 for mc in ast.match_clauses for pattern in mc.patterns):
                    return True
    for mc in ast.match_clauses:
        for pattern in mc.patterns:
            if len(pattern.edges) > 1:
                return True
    # Row-projection RETURN over an edge-bearing (single-hop) pattern. Excluded
    # when it carries ORDER BY / LIMIT: a single-hop graph-traversal pattern
    # rejects those (only type-scan projections and aggregation queries support
    # them), and that rejection lives on the `_dispatch_pattern` single-hop path —
    # so such a query is deliberately left to fall through to it rather than
    # routed here, where `_compute_rows` would silently honor the ORDER BY.
    if ast.order_by is None and ast.limit is None and not _is_graph_envelope_return(ast.return_clause):
        for mc in ast.match_clauses:
            for pattern in mc.patterns:
                if pattern.edges:
                    return True
    return False


# ---------------------------------------------------------------------------
# AST execution
# ---------------------------------------------------------------------------


def _clause_bound_variables(mc: MatchClause) -> set[str]:
    """Every node and edge variable a single MATCH clause binds."""
    bound: set[str] = set()
    for pattern in mc.patterns:
        for node in pattern.nodes:
            if node.variable is not None:
                bound.add(node.variable)
        for edge in pattern.edges:
            if edge.variable is not None:
                bound.add(edge.variable)
    return bound


def _reject_variables_bound_in_multiple_match_clauses(match_clauses: tuple[MatchClause, ...]) -> None:
    """Refuse a variable that more than one mandatory MATCH clause binds.

    Under union (req-grid-traversal-lang-shape-5) clauses never see each other's
    bindings, so ``MATCH (a)-->(b) MATCH (b)-->(c)`` is two independent scans
    where a Cypher reader meant one joined path. Accepting it returns a
    deduplicated superset with no error — the failure class tap#196 closed for
    inline property maps. Apply is not possible (there is no join to apply), so
    the doctrine leaves refusal with a named remedy: one MATCH for one path,
    distinct names for independent scans (req-grid-traversal-lang-shape-8,
    ruled tap#433).

    Only mandatory clauses are walked. OPTIONAL MATCH shares its anchor with the
    mandatory MATCH by design (that is the left join) and NOT EXISTS shares by
    design (that is the correlation); neither is in ``match_clauses``.
    """
    if len(match_clauses) < 2:
        return
    first_seen: dict[str, int] = {}
    for idx, mc in enumerate(match_clauses, start=1):
        for var in sorted(_clause_bound_variables(mc)):
            earlier = first_seen.setdefault(var, idx)
            if earlier != idx:
                raise SearchExecutionError(
                    f"Variable '{var}' is bound in MATCH clause {earlier} and again in MATCH clause {idx}. "
                    "Gryphon executes each MATCH clause independently and unions the results "
                    "(req-grid-traversal-lang-shape-5); it does not join clauses, so the second "
                    f"binding of '{var}' would be a fresh scan rather than a reference back, and the "
                    "result a silent superset. Put the whole path in ONE MATCH — e.g. "
                    "MATCH (a)-[:X]->(b)-[:Y]->(c) — or use distinct variable names if two independent "
                    "scans are what you want. Composition is not built (tap#433, "
                    "req-grid-traversal-lang-shape-7)."
                )


def _where_leaf_variables(predicate: Predicate | None) -> list[str]:
    """Every variable a WHERE tree's leaves name, in source order (duplicates kept)."""
    if predicate is None:
        return []
    if isinstance(predicate, (AndPred, OrPred)):
        return _where_leaf_variables(predicate.left) + _where_leaf_variables(predicate.right)
    if isinstance(predicate, NotPred):
        return _where_leaf_variables(predicate.operand)
    if isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        return [predicate.field_path.variable]
    if isinstance(predicate, TemporalComparison):
        return [predicate.offset.base.variable]
    return []


def _reject_unbound_where_variables(ast: GryphonAST) -> None:
    """Refuse a WHERE leaf that names a variable NO mandatory MATCH clause binds (GRY-ARCH-3).

    ``_filter_predicate_for_bindings`` keeps only the leaves whose variable a clause binds. That is
    right for a multi-MATCH union, where one global WHERE is applied to each clause and a leaf on
    another clause's variable must not apply here (``req-grid-traversal-lang-shape-5``). A leaf that
    NO clause binds belongs to nothing: with one MATCH, or with several, the drop is a plain
    accept-and-drop — a mistyped variable turns the filter into no filter and the query answers a
    different question. Apply is impossible (there is nothing to filter on), so the leaf is refused
    with the bound variables named. A leaf some OTHER clause binds keeps the per-clause scoping.
    Only NAMED node and edge variables bind: an unnamed labelled node is not addressable by its
    label. OPTIONAL MATCH shares its anchor with the MATCH by design and keeps its own scoping, which
    already refuses an unbound variable (``req-grid-traversal-lang-shape-10``).
    """
    if ast.optional_match_clauses or ast.where_clause is None:
        return
    bound: set[str] = set()
    for mc in ast.match_clauses:
        bound |= _clause_bound_variables(mc)
    for var in _where_leaf_variables(ast.where_clause.predicate):
        if var not in bound:
            named = ", ".join(f"'{v}'" for v in sorted(bound)) or "none"
            scope = "this MATCH" if len(ast.match_clauses) == 1 else "any MATCH clause"
            raise SearchExecutionError(
                f"WHERE names variable '{var}', which {scope} does not bind (bound: {named}). "
                "Applying the filter is impossible, and dropping it would return every row the pattern "
                "matches. Name the node in the pattern, e.g. (x:label), and use that name in WHERE "
                "(req-grid-traversal-lang-shape-10)."
            )


def _reject_unbound_return_variables(ast: GryphonAST) -> None:
    """Refuse a RETURN item that names a variable NO mandatory MATCH clause binds (GRY-ARCH-3).

    The node-only type-scan projection skips a RETURN item whose variable is not the scan variable.
    With no clause binding the name that is a drop: ``MATCH (a:t) RETURN b.name`` answered a
    different question with the column missing. (Over a multi-MATCH union the same skip produced
    ragged rows; a row projection over a union is refused outright by
    ``_reject_row_projection_over_union``, req-grid-traversal-lang-shape-12.) The chain road and aggregate arguments already refuse
    this; the type scan now does too, naming the bound variables. A query with OPTIONAL MATCH keeps its own
    RETURN handling (``req-grid-traversal-lang-shape-11``).
    """
    if ast.optional_match_clauses or ast.return_clause.items is None:
        return
    bound: set[str] = set()
    for mc in ast.match_clauses:
        bound |= _clause_bound_variables(mc)
    for item in ast.return_clause.items:
        if isinstance(item, ReturnItem) and item.path.variable not in bound:
            named = ", ".join(f"'{v}'" for v in sorted(bound)) or "none"
            raise SearchExecutionError(
                f"Unknown variable '{item.path.variable}' in RETURN (bound: {named}). Returning it is "
                "impossible, and skipping it would drop the column. Name the node in the pattern, e.g. "
                "(x:label), and use that name in RETURN (req-grid-traversal-lang-shape-11)."
            )


def _reject_row_projection_over_union(ast: GryphonAST) -> None:
    """Refuse a row projection (field paths or aggregates) over more than one mandatory MATCH clause.

    TAP-IMPLEMENTS: req-grid-traversal-lang-shape@a98a3c79bd37/1932b75973de (enforcement) —
        shape-12 (a union is graph-only) has its one structural home here, above every dispatch path.

    Several MATCH clauses are a union of independent scans (req-grid-traversal-lang-shape-5),
    defined for nodes and edges only. Over a node-only type-scan union, a row projection ran each
    clause on its own: each projected only its own columns (one empty row per entity for a clause
    projecting none), applied the whole LIMIT and ORDER BY itself, and the rows were concatenated
    ragged (unified-systems-com/tap#1565). Every other path already refused, with messages that
    named no remedy. Owner ruling Q13a (2026-12-03): refuse, before any SQL. The "exactly one
    top-level MATCH" wording is the one the aggregate refusal and the advanced executor already
    use, which stay behind this as backstops. A graph-envelope RETURN (omitted, or bare variables
    only) over a union is unchanged.
    """
    if len(ast.match_clauses) < 2 or _is_graph_envelope_return(ast.return_clause):
        return
    bare = [v for mc in ast.match_clauses for v in sorted(_clause_bound_variables(mc))]
    example = f"`RETURN {', '.join(bare)}`" if bare else "bare variables"
    raise SearchExecutionError(
        f"A row projection (field paths or aggregates) needs exactly one top-level MATCH clause; this query "
        f"has {len(ast.match_clauses)}. Several MATCH clauses are a union of independent scans "
        "(req-grid-traversal-lang-shape-5), and their rows would share no columns, LIMIT or ORDER BY. "
        f"Run one query per MATCH clause, or RETURN only bare variables ({example}) to get the union as a graph."
    )


def _reject_non_projectable_return_paths(ast: GryphonAST) -> None:
    """Run the v1 RETURN-projection gate over every field-path item of a row projection, before any SQL.

    `_reject_non_projectable_return_path` is the one boundary every row tail applies, but the tails run
    after `_prepare_temporal`, which resolves each LOOKUP with a read: a single-hop query with a LOOKUP
    temporal filter and a refused RETURN path read the database before refusing. This
    pre-dispatch pass refuses first on every shape. A graph-envelope RETURN has no projections and is
    not checked; a row projection holds no bare item (refused at parse, returns-7), so every
    `ReturnItem` here carries steps. Aggregate arguments are not projections and are not gated.
    """
    if _is_graph_envelope_return(ast.return_clause):
        return
    for item in ast.return_clause.items or ():
        if isinstance(item, ReturnItem):
            _reject_non_projectable_return_path(item.path)


def _fold_param_predicates(predicate: Predicate | None, inputs: dict[str, Any]) -> Predicate | bool | None:
    """Resolve `$p IS [NOT] NULL` leaves against `inputs` and simplify the tree.

    TAP-IMPLEMENTS: req-grid-traversal-lang-param-null@483f8b1dc389/28ed1b2bb62b (derivation) — the input-null
        predicate is resolved and folded out here, before any lowering.

    Returns a `Predicate` with no `ParamNullTest` anywhere in it, or a bare
    `True`/`False` when the whole tree reduced to a constant, or `None` for a
    `None` input.

    The simplifications are Kleene-safe because the folded value is a genuine
    two-valued constant, never UNKNOWN: `TRUE AND x -> x`, `FALSE AND x ->
    FALSE`, `TRUE OR x -> TRUE`, `FALSE OR x -> x`, `NOT TRUE -> FALSE` all
    hold in 3VL when the constant side is TRUE or FALSE (GRY-SEM: the engine
    and the oracle must agree under three-valued logic).

    Absent-vs-null is settled *before* this function runs: a param named
    anywhere in the query, including in a null-test, is a required param, so an
    absent one has already raised. What reaches here is either a supplied value
    or a supplied `None`.
    """
    if predicate is None:
        return None
    if isinstance(predicate, ParamNullTest):
        # Subscript, NOT `.get`. An absent param is a caller error and is already
        # refused upstream by the required-param collection
        # (`req-grid-traversal-lang-param-null-3`), so this branch should never see
        # one. `.get` made that assumption load-bearing in the worst direction: if
        # the upstream check were ever bypassed or reordered, a missing key would
        # read as `None`, which is exactly the value that WITHDRAWS the filter — a
        # forgotten param would silently return everything instead of raising. The
        # subscript makes that same bug loud, so the backstop fails closed.
        if predicate.param not in inputs:
            raise SearchExecutionError(
                f"Input {predicate.param!r} is named in a null-test but was not supplied. "
                "An absent input is an error, not a null: absent means the caller forgot "
                "to wire the filter, while null means 'do not constrain'. Supply the input "
                "explicitly, passing null when the filter should not apply."
            )
        is_null = inputs[predicate.param] is None
        return (not is_null) if predicate.negated else is_null
    if isinstance(predicate, AndPred):
        left = _fold_param_predicates(predicate.left, inputs)
        right = _fold_param_predicates(predicate.right, inputs)
        if left is False or right is False:
            return False
        if left is True:
            return right
        if right is True:
            return left
        return AndPred(left, right)  # type: ignore[arg-type]
    if isinstance(predicate, OrPred):
        left = _fold_param_predicates(predicate.left, inputs)
        right = _fold_param_predicates(predicate.right, inputs)
        if left is True or right is True:
            return True
        if left is False:
            return right
        if right is False:
            return left
        return OrPred(left, right)  # type: ignore[arg-type]
    if isinstance(predicate, NotPred):
        inner = _fold_param_predicates(predicate.operand, inputs)
        if isinstance(inner, bool):
            return not inner
        return NotPred(inner)  # type: ignore[arg-type]
    return predicate


def _fold_where_clause(where_clause: WhereClause | None, inputs: dict[str, Any], *, context: str) -> WhereClause | None:
    """Fold one WHERE clause; `None` when it reduced to a constant TRUE.

    A constant FALSE is **refused**, not silently emptied. The honest empty
    result for a never-matching query is not one shape — it differs between a
    graph-envelope RETURN, a row projection, and an aggregate RETURN (where the
    right answer is a `COUNT` row of 0, not an absent row) — and guessing it
    would risk exactly the plausible wrong answer this language does not ship.
    Refusal with a named remedy is the sanctioned apply-or-reject outcome
    (GRY-ARCH-3); lowering it to a real empty result is named Future work on
    req-grid-traversal-lang-param-null.
    """
    if where_clause is None:
        return None
    folded = _fold_param_predicates(where_clause.predicate, inputs)
    if folded is True:
        return None
    if folded is False:
        raise SearchExecutionError(
            f"The {context} WHERE clause reduces to a constant FALSE under the supplied inputs "
            "(an input-null predicate resolved so that no row can match). Gryphon refuses this "
            "rather than guessing an empty result shape. Remedy: write the optional filter as "
            "`$p IS NULL OR <predicate>` so an unsupplied input widens the query instead of "
            "emptying it, or do not run the query when the caller already knows it cannot match "
            "(req-grid-traversal-lang-param-null)."
        )
    return WhereClause(predicate=folded)  # type: ignore[arg-type]


def _fold_ast_param_predicates(ast: GryphonAST, inputs: dict[str, Any]) -> GryphonAST:
    """Return `ast` with every WHERE tree's input predicates resolved and folded out."""
    where_clause = _fold_where_clause(ast.where_clause, inputs, context="query")
    not_exists = tuple(
        replace(
            nec,
            where_clause=_fold_where_clause(nec.where_clause, inputs, context="NOT EXISTS"),
        )
        for nec in ast.not_exists_clauses
    )
    return replace(ast, where_clause=where_clause, not_exists_clauses=not_exists)


def _execute_ast(
    ast: GryphonAST,
    inputs: dict[str, Any],
    *,
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Dispatch to the appropriate execution strategy based on AST shape.

    Supports multiple MATCH clauses (UNION semantics): each clause is executed
    independently and results are merged with entity_id deduplication. A single
    global WHERE is applied to each MATCH, scoped to the variables that clause
    binds (per ``_filter_predicate_for_bindings``).

    **This diverges from Cypher, and it diverges SILENTLY.** Cypher evaluates a
    second MATCH per row of the first and JOINS; earlier bindings stay in scope.
    Here they do not — a variable name reused in a later clause is a fresh
    binding in that clause, not a join back. Someone expecting the Cypher meaning
    gets a deduplicated superset and no error, which is the same failure class as
    the node inline-property drop of tap#196.

    Recorded in three places because readers land on different ones:
    ``req-grid-traversal-lang-shape-5`` and its *Multiple MATCH — Union, Not
    Composition* section in ``spec-grid-traversal-language.md``, the Ledger B row
    in ``docs/misc/doc-dev-gryphon-vs-cypher.md``, and here.

    **Ruled 2026-09-11 (tap#433): union IS the intended semantics** for clauses
    that bind disjoint variables — the one production consumer (git-serious's
    org picture, six per-label MATCHes onto one envelope) needs exactly that, and
    Cypher's cross product would blank it whenever any label has zero rows. The
    Cypher reader's join is made LOUD instead of silent: a variable bound in more
    than one MATCH clause is refused above the dispatch fork
    (``_reject_variables_bound_in_multiple_match_clauses``,
    req-grid-traversal-lang-shape-8). Composition stays a known gap (shape-7).
    """
    # Backstop: `_reject_row_projection_over_union` refuses every union row projection above the
    # fork (req-grid-traversal-lang-shape-12); this only fires if a caller reaches here around it.
    if len(ast.match_clauses) > 1 and not _is_graph_envelope_return(ast.return_clause):
        raise SearchExecutionError(
            "Row projection with field paths or aggregates requires exactly one top-level MATCH clause: "
            "each clause would project, aggregate and limit separately (req-grid-traversal-lang-shape-12)."
        )
    all_nodes: dict[str, dict[str, Any]] = {}
    all_edges: dict[str, dict[str, Any]] = {}
    all_rows: list[dict[str, Any]] = []
    all_warnings: dict[str, Any] = {}

    for mc in ast.match_clauses:
        if len(mc.patterns) != 1:
            raise SearchExecutionError("Unsupported gryphon pattern: each MATCH clause must have exactly one pattern.")
        pattern = mc.patterns[0]

        result = _dispatch_pattern(
            pattern,
            return_clause=ast.return_clause,
            where_clause=ast.where_clause,
            order_by=ast.order_by,
            limit=ast.limit,
            inputs=inputs,
            db_alias=db_alias,
            layer=layer,
            scope=scope,
        )

        for node in result.get("nodes", []):
            key = _node_key(node, layer)
            all_nodes.setdefault(key, node)
        for edge in result.get("edges", []):
            key = _edge_key(edge, layer)
            all_edges.setdefault(key, edge)
        # Projection rows (a type-scan in projection mode) are not graph-envelope
        # members — they carry RETURN aliases as keys and are not entity_id-
        # dedupable. Concatenate them straight through.
        all_rows.extend(result.get("rows", []))
        # Warnings (e.g. a hub-and-spoke anchor not found) must reach the caller.
        all_warnings.update(result.get("warnings", {}))

    # `rows` is always present, even when it is `[]` (req-grid-gryphon-rows-2): a projection that
    # matches nothing and a graph envelope both carry it empty (req-grid-gryphon-rows-6).
    envelope: dict[str, Any] = {"nodes": list(all_nodes.values()), "edges": list(all_edges.values()), "rows": all_rows}
    if all_warnings:
        envelope["warnings"] = all_warnings
    return envelope


def _dispatch_pattern(
    pattern: PathPattern,
    *,
    return_clause: ReturnClause,
    where_clause: Any = None,
    order_by: Any = None,
    limit: Any = None,
    inputs: dict[str, Any] | None = None,
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Route a single MATCH pattern to the appropriate execution mode."""
    # Type scan: node-only pattern (no edges). A labelless node is the bare
    # scan over every registered node type; a labelled node scans one type.
    if len(pattern.edges) == 0:
        node = pattern.nodes[0]
        if node.label is None:
            if any(isinstance(item, AggregateReturnItem) for item in (return_clause.items or ())):
                raise SearchExecutionError(
                    "An aggregate over a node-only scan needs a labelled node, e.g. MATCH (a:grid_fixtures__node) "
                    "RETURN COUNT(a) AS n: a labelless MATCH (a) scans every registered type."
                )
            with gryphon_stage("bare-type-scan"):
                return _execute_bare_type_scan(
                    node,
                    return_clause,
                    where_clause=where_clause,
                    order_by=order_by,
                    limit=limit,
                    inputs=inputs or {},
                    db_alias=db_alias,
                    layer=layer,
                    scope=scope,
                )
        with gryphon_stage("type-scan"):
            return _execute_type_scan(
                node,
                return_clause,
                where_clause=where_clause,
                order_by=order_by,
                limit=limit,
                inputs=inputs or {},
                db_alias=db_alias,
                layer=layer,
                scope=scope,
            )

    if len(pattern.edges) != 1:
        raise SearchExecutionError("Unsupported gryphon pattern: only single-hop patterns are supported.")

    # Single-hop graph traversal produces a graph envelope, not rows — ORDER BY /
    # LIMIT have nothing to act on. Reject rather than silently drop.
    if order_by is not None or limit is not None:
        raise SearchExecutionError(
            "ORDER BY / LIMIT are supported on type-scan projections and aggregation "
            "queries, not on single-hop graph-traversal patterns."
        )

    edge_pat = pattern.edges[0]
    if edge_pat.min_hops != 1 or edge_pat.max_hops != 1:
        raise SearchExecutionError("Unsupported gryphon pattern: bounded multi-hop traversal is not supported.")

    # Single-hop graph traversal. Route through the chain machinery
    # (_build_chain_queryset + _apply_predicate_to_qs + _collect_graph_envelope)
    # so the FULL WHERE is applied — every non-anchor predicate, with data-lane
    # type strictness — exactly as the multi-hop path does. This closes the
    # envelope-WHERE silent-drop defect and collapses the former hub-and-spoke
    # and edge-type-scan executors (which honored only an entity_id anchor, or no
    # WHERE at all) into one apply-or-reject code path: an entity_id anchor is now
    # an ordinary WHERE predicate, not a special dispatch case.
    with gryphon_stage("single-hop"):
        return _execute_single_hop_envelope(
            pattern,
            where_clause=where_clause,
            return_clause=return_clause,
            inputs=inputs or {},
            db_alias=db_alias,
            layer=layer,
            scope=scope,
        )


def _node_key(node: dict[str, Any], layer: SubgraphLayer) -> str:
    """Extract a dedup key from a serialized node envelope.

    Under spec-grift-envelope, entity_id is always at the top level of
    the envelope across all layers.
    """
    return str(node["entity_id"])


def _edge_key(edge: dict[str, Any], layer: SubgraphLayer) -> str:
    """Extract a dedup key from a serialized edge envelope.

    Under spec-grift-envelope, entity_id is always at the top level of
    the envelope across all layers.
    """
    return str(edge["entity_id"])


def _execute_single_hop_envelope(
    pattern: PathPattern,
    *,
    where_clause: Any,
    return_clause: ReturnClause,
    inputs: dict[str, Any],
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Execute a single-hop graph-traversal pattern as a graph envelope.

    Reuses the chain machinery that the multi-hop / aggregation path already
    uses — ``_build_chain_queryset`` + ``_filter_predicate_for_bindings`` +
    ``_apply_predicate_to_qs`` + ``_collect_graph_envelope`` — so the FULL WHERE
    is applied (every non-anchor predicate, with data-lane type strictness), not
    just an ``entity_id`` anchor. This is the fix for the envelope-WHERE
    silent-drop defect and the collapse of the former ``_execute_hub_and_spoke``
    / ``_execute_edge_type_scan`` executors into one apply-or-reject path.

    Directed hops (``->`` / ``<-``) go straight through the chain queryset. An
    undirected hop (``-[e]-``) is the one shape the chain builder rejects; it is
    handled here as the union of its two directed arms, with the WHERE applied to
    each arm independently — so an undirected single hop never silently drops a
    predicate either.
    """
    edge = pattern.edges[0]
    if edge.direction != "any":
        return _single_hop_directed(
            pattern,
            where_clause=where_clause,
            return_clause=return_clause,
            inputs=inputs,
            db_alias=db_alias,
            layer=layer,
            scope=scope,
        )

    # Undirected: union the outbound and inbound arms. Each arm is a directed
    # single hop with the same nodes; `_build_var_bindings` maps the variables to
    # the correct endpoint per direction, so the WHERE resolves correctly on both.
    out_env = _single_hop_directed(
        _redirect_single_hop(pattern, "out"),
        where_clause=where_clause,
        return_clause=return_clause,
        inputs=inputs,
        db_alias=db_alias,
        layer=layer,
        scope=scope,
    )
    in_env = _single_hop_directed(
        _redirect_single_hop(pattern, "in"),
        where_clause=where_clause,
        return_clause=return_clause,
        inputs=inputs,
        db_alias=db_alias,
        layer=layer,
        scope=scope,
    )
    return _merge_envelopes(out_env, in_env, layer)


def _single_hop_directed(
    pattern: PathPattern,
    *,
    where_clause: Any,
    return_clause: ReturnClause,
    inputs: dict[str, Any],
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Run one directed single-hop pattern through the WHERE-applying chain path."""
    bindings = _build_var_bindings(pattern)
    qs = _build_chain_queryset(pattern, db_alias, inputs, scope=scope)
    applicable_pred = _filter_predicate_for_bindings(
        where_clause.predicate if where_clause else None,
        bindings,
    )
    qs = _apply_predicate_to_qs(qs, applicable_pred, bindings, inputs)
    return _collect_graph_envelope(qs, pattern, return_clause, bindings, layer=layer, db_alias=db_alias, scope=scope)


def _redirect_single_hop(pattern: PathPattern, direction: str) -> PathPattern:
    """Return a copy of a single-hop pattern with its edge direction rewritten."""
    edge = replace(pattern.edges[0], direction=direction)
    return replace(pattern, edges=(edge,))


def _merge_envelopes(a: dict[str, Any], b: dict[str, Any], layer: SubgraphLayer) -> dict[str, Any]:
    """Union two graph envelopes, deduplicating nodes and edges by entity_id."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    for env in (a, b):
        for node in env.get("nodes", []):
            nodes.setdefault(_node_key(node, layer), node)
        for edge in env.get("edges", []):
            edges.setdefault(_edge_key(edge, layer), edge)
    return {"nodes": list(nodes.values()), "edges": list(edges.values()), "rows": []}


# ---------------------------------------------------------------------------
# Type-scan ORM execution
# ---------------------------------------------------------------------------

# Fields that live on Entity rather than the domain model.
_ENTITY_FIELDS: frozenset[str] = frozenset()  # populated lazily via _spine_field_names()


def _node_inline_prop_filters(
    node: NodePattern,
    inputs: dict[str, Any],
    resolve: Callable[[FieldPath], str],
    declared_types: Callable[[FieldPath], set[str] | None] | None = None,
) -> dict[str, Any]:
    """Translate a node's inline property map into ORM filter kwargs.

    ``(n:type {k: v})`` is sugar for ``WHERE n.data.k = v``, so every key routes
    through the SAME data-lane resolver as the WHERE spelling — the field-path
    allowlist, relation-crossing rejection and lane rules apply identically to
    both syntaxes (never a second, laxer path into the ORM). Values resolve via
    ``_resolve_value`` so ``$param`` references work as they do on edges.

    Closes the node half of the silent-drop defect (#196): the parser has always
    produced ``NodePattern.inline_props`` and, until this, no executor site read
    it — every ``{k: v}`` map was accepted and ignored, so a query like "orgs
    that do not require 2FA" returned every org. The edge half was fixed earlier
    (the inline edge-property filter in ``_build_chain_queryset``); the
    construct-has-effect suite (``test_gryphon_construct_effect.py``) now pins
    both halves mechanically.
    """
    filters: dict[str, Any] = {}
    var = node.variable or node.label or "n"
    for key, raw_value in node.inline_props.items():
        field_path = FieldPath(var, (DotStep(_DATA_LANE_PREFIX), DotStep(key)))
        orm_path = resolve(field_path)  # allowlist first — matches the WHERE path's order
        if declared_types is not None:
            # One derivation of the mismatch rules (req-tap-known-dupes would
            # forbid a re-implementation): the same _enforce_type_strictness the
            # WHERE spelling runs, over a synthetic `= value` comparison. Without
            # this, `{name: true}` on a string field slipped through to Django,
            # which stringified True into 'True' — accepted-and-wrong, while the
            # WHERE spelling of the identical predicate was rejected.
            _enforce_type_strictness(Comparison(field_path, "=", raw_value), declared_types, inputs)
        filters[orm_path] = _resolve_value(raw_value, inputs)
    return filters


def _binding_path_resolver(binding: dict[str, Any]) -> Callable[[FieldPath], str]:
    """A FieldPath→ORM-path resolver closed over one chain/optional-match binding."""

    def resolve(field_path: FieldPath) -> str:
        return _resolve_orm_path(binding, field_path)

    return resolve


def _label_declared_types(label: str) -> Callable[[FieldPath], set[str] | None]:
    """The declared-type lookup for one labelled node's model (type strictness)."""
    from tap_grid.registry import get_model_class

    model_cls = get_model_class(label)

    def declared(field_path: FieldPath) -> set[str] | None:
        return _declared_data_types(model_cls, field_path)

    return declared


def _execute_type_scan(
    node: NodePattern,
    return_clause: ReturnClause,
    *,
    where_clause: Any = None,
    order_by: Any = None,
    limit: Any = None,
    inputs: dict[str, Any] | None = None,
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Execute a node-only MATCH pattern — scan all entities of the given type.

    TAP-IMPLEMENTS: req-grid-traversal-lang-patterns@34302e62ead9/bfb53f58dc07 (derivation) — the
        labelled node/edge pattern shape executes here.

    Applies a global WHERE clause filtered to predicates that reference the
    type-scan's bound variable (per ``_filter_predicate_for_bindings``).
    Predicates referencing other variables (from other MATCH clauses in a
    UNION query) are skipped.

    Args:
        node: The single node pattern; must carry a label (entity type slug).
        return_clause: Controls output shape (projected fields vs. graph envelope).
        where_clause: Optional global WHERE clause; only variable-matching
            predicates are applied.
        inputs: Runtime parameter values for ``$param`` references in WHERE.
        db_alias: Database alias to query against.
        layer: GRIFT subgraph return layer.
        scope: The read scope every relation is built under.

    Returns:
        Canonical envelope with ``nodes`` list and empty ``edges`` list.

    .. tap:capability:: Gryphon type scan
       :id: cap-grid-gryphon-type-scan
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:type_scan-scan-returns-every-pg-node-in-the-fixture

       A node-only ``MATCH (n:entity_type)`` scans every entity of one
       registered type. A labelless ``MATCH (n)`` routes instead to the bare
       scan over every registered node type (`cap-grid-gryphon-bare-match`).

       Example::

          MATCH (n:grid_fixtures__node)
    """
    if not node.label:
        # _dispatch_pattern routes a labelless node to _execute_bare_type_scan;
        # this guard only fires if _execute_type_scan is called directly.
        raise SearchExecutionError("Unsupported gryphon pattern: type scan requires a node label, e.g. (c:character).")

    from tap_grid.registry import get_model_class

    try:
        model_cls = get_model_class(node.label)
    except KeyError:
        raise SearchExecutionError(f"Unsupported gryphon pattern: unknown entity type '{node.label}'.") from None

    qs = read_scope.node_relation(scope, model_cls, db_alias=db_alias).select_related("entity").order_by("entity__name")

    var = node.variable or node.label
    inputs = inputs or {}

    # Inline node-property map: `(n:type {k: v})` narrows the scan exactly as
    # `WHERE n.data.k = v` would (#196; req-grid-traversal-lang-filters-1).
    if node.inline_props:
        qs = qs.filter(
            **_node_inline_prop_filters(
                node,
                inputs,
                lambda fp: _typescan_orm_path(fp, model_cls),
                lambda fp: _declared_data_types(model_cls, fp),
            )
        )

    # An aggregate counts or bounds what the WHERE leaves, so a WHERE term the scan cannot apply
    # must refuse, not be scoped away (the union-clause scoping below would otherwise drop it and
    # return a count that is too high). One MATCH clause is guaranteed for an aggregate here.
    if where_clause is not None and any(isinstance(item, AggregateReturnItem) for item in (return_clause.items or ())):
        _reject_where_on_other_variables(where_clause.predicate, var)

    # Apply WHERE comparisons scoped to this variable.
    if where_clause is not None:
        scoped_pred = _filter_predicate_for_bindings(
            where_clause.predicate, {var: {"role": "typescan", "label": node.label}}
        )
        if scoped_pred is not None:
            qs = _apply_typescan_predicate(qs, scoped_pred, inputs)

    # Graph envelope mode — RETURN omitted, or RETURN names only bare variables.
    # A bare `RETURN n` requests the node itself, which is the graph envelope;
    # projection mode (projected field dicts) is for RETURN clauses that name
    # field paths. This mirrors the advanced executor's _is_graph_envelope_return
    # — without it, `MATCH (n:type) RETURN n` returned a list of empty dicts.
    if _is_graph_envelope_return(return_clause):
        qs = _apply_order_limit_typescan_envelope(qs, order_by, limit, var)
        domain_objects = list(qs)
        nodes = _serialize_typed_nodes(domain_objects, layer, db_alias)
        return {"nodes": nodes, "edges": []}

    # Projection mode — RETURN names field paths. Projected rows go in `rows`,
    # not `nodes`: they carry the RETURN aliases as keys and are row projections,
    # not graph-envelope members. This matches the advanced executor's
    # _compute_rows; putting them in `nodes` crashed _execute_ast's entity_id
    # dedup on any projection without a bare `entity_id` key.
    items = return_clause.items
    assert items is not None  # _is_graph_envelope_return is True when items is None
    from django.db.models import F

    # Build the row-materialization plan. Each projected field resolves to its ORM
    # lookup via the same `_typescan_orm_path` the WHERE clause already uses, so a
    # nested JSON scalar sub-key is projected in PostgreSQL (`data -> 'k'`) rather
    # than walked in Python — retiring the former `_project_node` tail
    # (req-grid-traversal-exec-row-materialization-4/6). Items bound to another
    # variable are skipped (a single clause binds one variable here; a union row
    # projection is refused above the fork, shape-12). A bare item cannot reach
    # this loop (refused at parse, returns-7), and every other item meets the gate.
    if any(isinstance(item, AggregateReturnItem) for item in items):
        return {
            "nodes": [],
            "edges": [],
            "rows": _typescan_aggregate_rows(qs, items, node, var, order_by=order_by, limit=limit),
        }

    group_pairs: list[tuple[str, str]] = []
    annotations: dict[str, Any] = {}
    for idx, item in enumerate(items):
        if not isinstance(item, ReturnItem) or item.path.variable != var:
            continue
        # The shared v1 RETURN-projection gate (leading dot-step, display lane,
        # bracket keys, spine walks), the same call every row tail makes. A
        # leading bracket step (`a["name"]`) used to be skipped here, dropping the
        # column silently; the gate refuses it.
        _reject_non_projectable_return_path(item.path)
        internal = f"_ts_col_{idx}"
        annotations[internal] = F(_typescan_orm_path(item.path, qs.model))
        group_pairs.append((internal, _return_item_key(item)))

    plan = MaterializationPlan(
        queryset=qs,
        pre_annotations=annotations,
        group_pairs=tuple(group_pairs),
        aggregate_annotations={},
        aggregate_pairs=(),
        order_cols=_typescan_order_cols(order_by, limit, items, var, qs.model),
        limit=limit,
    )
    return {"nodes": [], "edges": [], "rows": materialize_rows(plan)}


def _reject_where_on_other_variables(predicate: Predicate | None, var: str) -> None:
    """Refuse a WHERE leaf that names a variable other than ``var`` (aggregate over a node-only scan)."""
    if predicate is None:
        return
    if isinstance(predicate, (AndPred, OrPred)):
        _reject_where_on_other_variables(predicate.left, var)
        _reject_where_on_other_variables(predicate.right, var)
    elif isinstance(predicate, NotPred):
        _reject_where_on_other_variables(predicate.operand, var)
    elif isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        if predicate.field_path.variable != var:
            raise SearchExecutionError(
                f"WHERE names variable '{predicate.field_path.variable}', which this MATCH does not bind; "
                f"an aggregate over the scan of '{var}' cannot ignore it. Constrain '{var}' only."
            )
    elif isinstance(predicate, TemporalComparison):
        if predicate.offset.base.variable != var:
            raise SearchExecutionError(
                f"WHERE names variable '{predicate.offset.base.variable}', which this MATCH does not bind; "
                f"an aggregate over the scan of '{var}' cannot ignore it. Constrain '{var}' only."
            )


def _typescan_aggregate_rows(
    qs: Any,
    items: tuple[Any, ...],
    node: NodePattern,
    var: str,
    *,
    order_by: Any,
    limit: Any,
) -> list[dict[str, Any]]:
    """Aggregate a node-only type scan: ``MATCH (a:T) RETURN MAX(a.data.x) AS m, COUNT(a) AS n``.

    TAP-IMPLEMENTS: req-grid-gryphon-nodeonly-agg@ba484de43853/8e7f0c727452 (derivation) — COUNT / MIN / MAX over a node-only scan lower here

    Rung 1, the same mechanism the edge-chain path uses: non-aggregate RETURN items are the
    GROUP BY keys, the aggregates are ``Count`` / ``Min`` / ``Max`` over annotated columns, and
    a group-less RETURN is one group and one row (``.aggregate()`` in ``materialize_rows``).
    MIN / MAX typing and null rules are ``_extremum_aggregate``'s, unchanged. Every item must
    be on the scanned variable; anything else is refused, not skipped.

    .. tap:capability:: Gryphon aggregates over a node-only scan
       :id: cap-grid-gryphon-nodeonly-agg
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:nodeonly_agg-grouped-node-only-aggregation-one-row-per-scanner
       :limitations: Labelled single-MATCH scans only; COUNT takes a variable or one dot-step; no SUM / AVG / COUNT(DISTINCT).

       ``COUNT``, ``MIN`` and ``MAX`` over ``MATCH (a:T)`` without any edge, ungrouped
       (one row) or grouped by the non-aggregate RETURN items.

       Example::

          MATCH (a:grid_fixtures__node)
          RETURN a.data.kind AS scanner, COUNT(a) AS alerts, MAX(a.data.severity_score) AS highest
    """
    from django.db.models import Count, F

    model_cls = qs.model
    binding = {"role": "node", "label": node.label}

    def resolve(_binding: dict[str, Any], path: FieldPath) -> str:
        return _typescan_orm_path(path, model_cls)

    annotations: dict[str, Any] = {}
    group_pairs: list[tuple[str, str]] = []
    aggregate_annotations: dict[str, Any] = {}
    aggregate_pairs: list[tuple[str, str]] = []
    aggregate_postprocess: dict[str, Callable[[Any], Any]] = {}
    for idx, item in enumerate(items):
        if isinstance(item, AggregateReturnItem):
            agg = item.aggregate
            arg = agg.argument
            if arg.variable != var:
                raise SearchExecutionError(f"Unknown variable '{arg.variable}' in {agg.function.upper()}().")
            src_alias, agg_alias = f"_ts_src_{idx}", f"_ts_agg_{idx}"
            if agg.function == "count":
                if not arg.steps:
                    annotations[src_alias] = F("pk")
                elif len(arg.steps) == 1 and isinstance(arg.steps[0], DotStep):
                    annotations[src_alias] = _path_ref(_typescan_orm_path(arg, model_cls))
                else:
                    raise SearchExecutionError("COUNT argument must be a bare variable or single dot-step.")
                aggregate_annotations[agg_alias] = Count(src_alias)
            elif agg.function in ("min", "max"):
                source, factory, post = _extremum_aggregate(agg.function, binding, arg, resolve)
                annotations[src_alias] = source
                aggregate_annotations[agg_alias] = factory(src_alias)
                if post is not None:
                    aggregate_postprocess[agg_alias] = post
            else:
                raise SearchExecutionError(f"Unsupported aggregate function: {agg.function}")
            aggregate_pairs.append((agg_alias, item.alias))
            continue
        if not isinstance(item, ReturnItem) or item.path.variable != var:
            raise SearchExecutionError(
                "Aggregate RETURN over a node-only scan can only name the scanned variable "
                f"'{var}': group by '{var}.data.<field>' and aggregate '{var}'."
            )
        if not item.path.steps:
            raise SearchExecutionError(
                f"Aggregate RETURN groups by a field path, e.g. {var}.data.<field>; a bare '{var}' cannot be a group key."
            )
        # A non-dot first step (`a["name"]`) is not a bare variable: the shared gate names it.
        _reject_non_projectable_return_path(item.path)
        internal = f"_ts_col_{idx}"
        annotations[internal] = _path_ref(_typescan_orm_path(item.path, model_cls))
        group_pairs.append((internal, _return_item_key(item)))

    # ORDER BY names RETURN outputs by key. The group columns are the deterministic default
    # order and tiebreak; no per-row tiebreaker (entity_id) may join a GROUP BY.
    key_to_internal = {user: internal for internal, user in group_pairs}
    key_to_internal.update({user: internal for internal, user in aggregate_pairs})
    order_cols = tuple(_resolve_order_cols(order_by, key_to_internal, [i for i, _ in group_pairs]))
    plan = MaterializationPlan(
        queryset=qs,
        pre_annotations=annotations,
        group_pairs=tuple(group_pairs),
        aggregate_annotations=aggregate_annotations,
        aggregate_pairs=tuple(aggregate_pairs),
        order_cols=order_cols,
        limit=limit,
        aggregate_postprocess=aggregate_postprocess,
    )
    return materialize_rows(plan)


def _return_item_key(item: Any) -> str:
    """The output key a RETURN item contributes — its alias, or default name.

    Delegates to the AST's one definition (`return_item_key`), which the parser's
    duplicate-key refusal also uses, so every row shape keys its columns exactly as
    the refusal checked them (`req-grid-traversal-exec-row-materialization-15`).
    """
    return return_item_key(item)


def _typescan_order_cols(
    order_by: Any,
    limit: Any,
    items: tuple,
    var: str,
    model_cls: type | None,
) -> tuple[Any, ...]:
    """Resolve the type-scan projection ORDER BY convention into `.order_by()` columns.

    ORDER BY terms name RETURN outputs by key; each maps to the ORM lookup path of
    the projecting RETURN item, with `entity_id` (the per-model PK column) appended
    as a unique tiebreaker so the surviving rows under a LIMIT — and the captured
    SQL — stay deterministic across runs. A `LIMIT` with no `ORDER BY` keeps the
    default name order with the same tiebreaker. An empty result means "do not
    reorder": the type-scan queryset already carries `.order_by("entity__name")`.

    In projection mode, ORDER BY terms must be bare names (FieldPath with no steps)
    that match a RETURN alias; a multi-step field-path term is the envelope-mode
    surface (per req-grid-gryphon-order-by-envelope) and is rejected here.

    The resolved columns are carried on the `MaterializationPlan` and applied by
    the shared backend (`req-grid-traversal-exec-row-materialization`).
    """
    if order_by is not None:
        key_to_path: dict[str, str] = {}
        for item in items:
            if not isinstance(item, ReturnItem) or item.path.variable != var:
                continue
            key_to_path[_return_item_key(item)] = _typescan_orm_path(item.path, model_cls)
        cols: list[Any] = []
        for ob in order_by.items:
            if ob.path.steps:
                raise SearchExecutionError(
                    f"ORDER BY field-path form '{_format_field_path(ob.path)}' is "
                    f"supported in envelope-mode RETURN only in v0 (per "
                    f"req-grid-gryphon-order-by-envelope). In projection mode, ORDER "
                    f"BY names a RETURN output by alias — e.g. ORDER BY {ob.key}."
                )
            if ob.key not in key_to_path:
                raise SearchExecutionError(
                    f"ORDER BY references '{ob.key}', which is not a RETURN output of this query."
                )
            cols.append(_path_order(key_to_path[ob.key], descending=ob.descending))
        cols.append("entity_id")
        return tuple(cols)
    if limit is not None:
        # LIMIT with no ORDER BY: keep the default name order, with a unique
        # tiebreaker so which rows survive the cap stays deterministic.
        return ("entity__name", "entity_id")
    return ()


def _apply_order_limit_typescan_envelope(
    qs,
    order_by: Any,
    limit: Any,
    var: str,
):
    """Apply ORDER BY / LIMIT to a type-scan queryset in graph-envelope mode.

    TAP-IMPLEMENTS: req-grid-gryphon-order-by-envelope@088d8b23e8b0/0537d76762db (derivation) —
        ORDER BY / LIMIT on a type-scan graph envelope is applied here.

    Envelope mode has no RETURN aliases, so ORDER BY terms must carry a full
    field path rooted at the bound variable (e.g. `n.data.fetched_at`). Each
    is resolved through the same `_typescan_orm_path` machinery that backs the
    WHERE compiler, so spine fields, the `data` lane, and `dimensions.<key>`
    all reach the right ORM column. `entity_id` is appended ascending as a
    deterministic tiebreaker so the surviving rows under a LIMIT — and the
    captured SQL — are stable across runs.

    A bare-name ORDER BY in envelope mode (`ORDER BY label`) is ambiguous —
    there are no aliases — and is rejected with a clear error pointing at the
    field-path form. Per req-grid-gryphon-order-by-envelope.

    .. tap:capability:: Gryphon envelope-mode ORDER BY / LIMIT
       :id: cap-grid-gryphon-order-by-envelope
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:order_by_limit_envelope-latest-emission-by-data-field-limit-1
       :limitations: Single labelled type-scan only — hub-and-spoke, edge-type scan, multi-hop, bare MATCH (n), multi-clause unions, and queries carrying NOT EXISTS / OPTIONAL MATCH keep the rejection; a union takes no ORDER BY / LIMIT in any RETURN form (req-grid-traversal-lang-shape-12).

       A labelled type-scan returning a graph envelope accepts
       ``ORDER BY <var>.<field-path>`` and ``LIMIT n`` so the
       "latest emission of kind X" panel shape becomes a single Gryphon query.

       Example::

          MATCH (n:compliance_artifact) WHERE n.data.kind = $kind
          ORDER BY n.data.fetched_at DESC LIMIT 1
    """
    if order_by is not None:
        order_cols: list[Any] = []
        for ob in order_by.items:
            if not ob.path.steps:
                raise SearchExecutionError(
                    f"Envelope-mode ORDER BY must name a field path "
                    f"(e.g. ORDER BY {var}.data.<field>). A bare name "
                    f"'{ob.path.variable}' has no defined meaning in envelope "
                    f"mode — there are no RETURN aliases to look up against."
                )
            if ob.path.variable != var:
                raise SearchExecutionError(
                    f"ORDER BY references variable '{ob.path.variable}', which is "
                    f"not bound by this MATCH pattern (the bound variable is "
                    f"'{var}')."
                )
            col = _typescan_orm_path(ob.path, qs.model)
            order_cols.append(_path_order(col, descending=ob.descending))
        order_cols.append("entity_id")
        qs = qs.order_by(*order_cols)
    elif limit is not None:
        # LIMIT with no ORDER BY: keep the spine-name default, with the
        # entity_id tiebreaker so which rows survive the cap is deterministic.
        qs = qs.order_by("entity__name", "entity_id")

    if limit is not None:
        qs = qs[: limit.count]
    return qs


def _format_field_path(path: FieldPath) -> str:
    """Render a FieldPath as Gryphon source text for error messages."""
    out = path.variable
    for step in path.steps:
        if isinstance(step, DotStep):
            out += f".{step.name}"
        elif isinstance(step, KeyStep):
            out += f'["{step.key}"]'
    return out


def _apply_typescan_predicate(
    qs,
    predicate: Any,
    inputs: dict[str, Any],
):
    """Apply a WHERE predicate tree to a type-scan queryset as a single ``Q`` filter.

    The full AND / OR / NOT tree is compiled by :func:`_predicate_to_q`. The
    predicate reaching here is already scoped to the type-scan's variable by
    :func:`_filter_predicate_for_bindings`, so every leaf resolves through
    :func:`_typescan_orm_path`.
    """
    if predicate is None:
        return qs
    model_cls = qs.model
    return qs.filter(
        _predicate_to_q(
            predicate,
            inputs,
            lambda fp: _typescan_orm_path(fp, model_cls),
            lambda fp: _declared_data_types(model_cls, fp),
        )
    )


def _validate_data_lane_steps(model_cls: type | None, rest_steps: Sequence[Any]) -> None:
    """Allowlist the post-``data`` steps of a field path against the model's declared fields.

    The single positive rule of ``req-grid-traversal-lang-relation-guard.sec`` (the
    "Data-Lane Field-Path Allowlist"): every ``data``-lane token MUST resolve to a
    concrete declared field on the model — a scalar column, or a JSON key inside a
    declared ``JSONField``. Anything else is rejected. This one check closes the four
    confirmed manifestations of ``ROOT-1`` (the un-allowlisted ``__``-join):

    - **Relation crossing** — the first step resolving to a relation field
      (``field.is_relation``) is rejected, so ``b.data.actor.email`` /
      ``b.data.actor.password`` can no longer emit a cross-table join into ``tap_user``.
    - **Lookup / transform injection** — a Django lookup/transform token that is not a
      declared field is rejected: as a first step it is an undeclared field; after a
      scalar field it is a walk-into-scalar (``b.data.version.regex``).
    - **Undeclared field** — a token naming no declared field raises a clear
      ``SearchExecutionError`` (a 422), not an uncaught Django ``FieldError`` (a 500).
    - **Composite-token / bracket-key smuggling** — a token containing ``__``
      (``b.data.actor__password``, ``b.data["actor__password"]``) is rejected, so a
      multi-step walk cannot be smuggled through a single opaque token.

    ``rest_steps`` are the steps *after* the ``data`` prefix (dot or bracket-key), and
    the caller guarantees the list is non-empty. Called by every data-lane resolver so
    the allowlist is enforced at the shared resolution boundary, in WHERE and RETURN
    alike, before any ``__``-join reaches ``.filter()`` / ``F()``.
    """
    from django.core.exceptions import FieldDoesNotExist
    from django.db.models import JSONField

    names = [s.name if isinstance(s, DotStep) else s.key for s in rest_steps]
    for nm in names:
        if "__" in nm:
            raise SearchExecutionError(
                f"Data-lane token {nm!r} may not contain '__'. A relation/lookup separator "
                f"cannot be smuggled through a single token; address one declared field per "
                f"step (req-grid-traversal-lang-relation-guard.sec)."
            )
    first = names[0]
    if model_cls is None:
        raise SearchExecutionError(
            f"Cannot resolve data-lane path `.data.{'.'.join(names)}` without a bound model "
            f"type; add a node label so the field can be validated against the model "
            f"(req-grid-traversal-lang-relation-guard.sec)."
        )
    try:
        field = model_cls._meta.get_field(first)
    except FieldDoesNotExist:
        # `from None` deliberately suppresses the Django FieldDoesNotExist chain: converting it
        # to a clean 422 (rather than letting a FieldError surface) is manifestation 3 of the
        # fix — no error-shape/valid-field-name leak (req-grid-traversal-lang-relation-guard.sec).
        raise SearchExecutionError(
            f"{first!r} is not a declared field on {model_cls.__name__}. The data lane may only "
            f"address the model's own declared fields (req-grid-traversal-lang-relation-guard.sec)."
        ) from None
    if field.is_relation:
        raise SearchExecutionError(
            f"Data-lane path may not cross the relation {first!r} on {model_cls.__name__} into "
            f"another table. Only the entity/dimensions spine hop may cross tables "
            f"(req-grid-traversal-lang-relation-guard.sec)."
        )
    if len(names) > 1 and not isinstance(field, JSONField):
        raise SearchExecutionError(
            f"Cannot walk into the scalar field {first!r} on {model_cls.__name__}. Further steps "
            f"are valid only inside a JSON-typed field; a trailing token on a scalar is a Django "
            f"lookup/transform, which the data lane does not admit "
            f"(req-grid-traversal-lang-relation-guard.sec)."
        )


def _typescan_orm_path(field_path: FieldPath, model_cls: type | None) -> str:
    """Translate a Gryphon FieldPath to a Django ORM lookup for a type-scan queryset.

    The queryset is on the per-model class (e.g. LambdaFunction), so:

    - ``n.entity_id`` → ``entity_id`` (FK column on the per-model row)
    - ``n.<spinefield>`` → ``entity__<field>`` (cross-table join via the FK)
    - ``n.dimensions.<key>...`` → ``entity__dimensions__<key>...`` (JSON nested
      via FK; only JSON-typed spine fields can be multi-step-walked)
    - ``n.data.<x>...`` → ``<x>...`` (direct attribute on the per-model row;
      multi-step `__`-joined for JSONField nested keys)
    - ``n.display.<...>`` → rejected; computed-not-stored.

    ``model_cls`` is the bound per-model class; the ``data`` lane is validated against
    its declared fields (``_validate_data_lane_steps``, the ROOT-1 allowlist). It is
    required — a caller that cannot supply the model cannot resolve a data-lane path.
    """
    steps = field_path.steps
    if not steps or not isinstance(steps[0], DotStep):
        raise SearchExecutionError("FieldPath must start with a dot-step.")

    first = steps[0].name
    spine_fields = _spine_field_names()

    # Single-step.
    if len(steps) == 1:
        if first == "entity_id":
            return "entity_id"
        if first in spine_fields:
            return f"entity__{first}"
        if first in {_DATA_LANE_PREFIX, _DISPLAY_LANE_PREFIX}:
            raise SearchExecutionError(
                f"Bare `{first}` is not a complete path. Use `{first}.<...>` to " f"address the {first} lane."
            )
        raise SearchExecutionError(
            f"Field {first!r} is not a spine field. If it lives on the per-model "
            f"row, address it as `<var>.data.{first}` per spec-grift-envelope."
        )

    # Multi-step.
    if first == _DISPLAY_LANE_PREFIX:
        raise SearchExecutionError(
            "Cannot use the `display` lane in WHERE/RETURN paths today — display "
            "values are computed for rendering, not stored."
        )

    rest_steps = steps[1:]
    for step in rest_steps:
        if not isinstance(step, DotStep) and not isinstance(step, KeyStep):
            raise SearchExecutionError("Multi-step paths support dot-steps and bracket-key steps only.")

    def _name(step):
        return step.name if isinstance(step, DotStep) else step.key

    rest = "__".join(_name(s) for s in rest_steps)

    if first == _DATA_LANE_PREFIX:
        _validate_data_lane_steps(model_cls, rest_steps)
        return rest

    # Multi-step into a JSON-typed spine field (today: `dimensions`). A dimension key
    # is queried by bracket; a dotted path is REFUSED — see `_json_spine_inner_path`.
    if first in _JSON_TYPED_SPINE_FIELDS:
        inner = _json_spine_inner_path(rest_steps, context="Spine JSON access")
        return _LiteralKeyPath(f"entity__{first}", inner)

    if first in spine_fields:
        raise SearchExecutionError(
            f"Spine field {first!r} is a scalar; cannot walk into it. For nested "
            f"access into JSON-typed columns, use `<var>.data.<field>...` or "
            f"`<var>.dimensions.<key>` for the dimensions spine field."
        )

    raise SearchExecutionError(
        f"Unknown field path prefix {first!r}. Use a spine field, the `data` "
        f"prefix for per-model fields, or `dimensions.<key>` for dimension "
        f"scoping."
    )


def _reject_non_projectable_return_path(field_path: FieldPath) -> None:
    """Enforce the v1 RETURN-projection boundary — deliberately stricter than WHERE.

    The ONE gate for a RETURN field-path projection: every row tail (type-scan
    plain and aggregate, edge-chain ``_compute_rows``, ``_execute_optional_match``)
    calls it on each non-aggregate RETURN item before resolving the path, so a
    new row tail has one call to make and the boundary cannot hold on one shape
    and not another (`req-grid-traversal-exec-row-materialization-16`,
    unified-systems-com/tap#1558, owner ruling Q11a 2026-12-03). MIN / MAX
    arguments are not projections and are not gated here.

    The resolvers RETURN shares with WHERE (`_typescan_orm_path`,
    `_resolve_orm_path`) are intentionally permissive: they accept bracket-key
    steps and multi-step walks into JSON-typed spine fields (e.g. `dimensions`),
    both valid in a WHERE predicate. RETURN projection is narrower in v1
    (`req-grid-traversal-lang-envelope-paths`): the path starts with a dot-step,
    the `display` lane is refused with the extended-layer hint
    (`req-grid-traversal-lang-envelope-paths-3`), the `data` lane admits
    dot-steps only, and a spine field cannot be walked into. Widening RETURN to
    match WHERE is a deliberate future feature, not a side effect of sharing a
    resolver.
    """
    steps = field_path.steps
    if not steps or not isinstance(steps[0], DotStep):
        raise SearchExecutionError("RETURN field paths must start with a dot-step.")
    first = steps[0].name
    if first == _DISPLAY_LANE_PREFIX:
        # RETURN-projection context: the workaround is the extended layer, which
        # computes display values. The shared resolvers reject display with the
        # WHERE-context message, so the projection names its own workaround here.
        raise SearchExecutionError(
            "Cannot use the `display` lane in RETURN paths today — display "
            "values are computed for rendering, not stored. For display data "
            "use the `extended` return layer."
        )
    if first == _DATA_LANE_PREFIX:
        rest = steps[1:]
        if not rest:
            raise SearchExecutionError(
                "Path `<var>.data` requires at least one further step (e.g. `<var>.data.<field>`)."
            )
        for step in rest:
            if not isinstance(step, DotStep):
                raise SearchExecutionError("Inside the `data` lane only dot-steps are supported in v1.")
        return
    # Spine field (or `entity_id`): single-step only in a RETURN projection.
    if len(steps) > 1:
        raise SearchExecutionError(
            f"Spine field {first!r} cannot be walked into. For nested access "
            f"use `<var>.data.<field>...` per spec-grift-envelope."
        )


# Spine fields that are JSON-typed and therefore support multi-step walking
# into nested keys. Today only `dimensions`; future JSON-typed spine fields
# slot in here.
_JSON_TYPED_SPINE_FIELDS: frozenset[str] = frozenset({"dimensions"})


def _json_spine_inner_path(steps: Sequence[Any], *, context: str) -> str:
    """Return the ONE literal key addressed by the steps AFTER a JSON-typed spine field.

    The key is returned as itself, never `__`-joined into an ORM string: callers wrap it in
    :class:`_LiteralKeyPath`, which lowers it through `KeyTransform` so Django never
    re-splits it (`req-grid-dimension-query-form-4`, `unified-systems-com/tap#1125`).

    `Entity.dimensions` is a **flat** object by construction: `req-grid-dimension-em`
    constrains it to "a flat JSON object, not nested namespace objects" whose keys are
    "namespaced keys separated by `.`". TAP's house dimension keys are therefore dotted
    — `tap.cloud`, `git.host`, `deployment.environment.<env>`.

    In a Gryphon property path a dot means "one level deeper", so those two facts
    collide: `n.dimensions.tap.cloud` reads as a walk into a nested `tap` object that no
    conformant `dimensions` value can hold.

    **A dimension key is addressed by bracket. A multi-step path is refused.**
    `req-grid-dimension-query-form` (`spec-grid-dimension.md`) states the rule and its
    three ACIDs: the bracketed form matches, **a property path of more than one step
    after `dimensions` raises** an error naming the bracketed form, and **no query text
    is ever reinterpreted**.

    One step is legal in either spelling, because one step names one key and nothing is
    ambiguous: `dimensions.region` and `dimensions["tap.cloud"]` both work. The refusal
    begins at the second step, which under a flat object can only be a walk into
    something that is not there.

    That last clause is why this raises rather than rewrites. Silently re-reading a run
    of dot-steps as one flat key would make the two spellings synonyms and the query
    would work — but the engine would then be guessing at intent from the shape of the
    data, and a path that means "one level deeper" everywhere else in the language would
    mean something else here. Refusing keeps one meaning for a dot and puts the correct
    spelling in front of the author at the point of the mistake.

    Defect this closes (B2, `Issue# 781 - tap`): the dotted spelling previously lowered
    every step separately, emitting `dimensions #> ARRAY['tap','cloud']`. Under 3VL the
    missing path is NULL, so the query was accepted and returned a clean, alarmless zero
    rows for essentially every real TAP dimension key. It had already reached a shipped
    plugin spec before a reviewer caught it (`deployment-environment-tap#2`).

    Ruled by George on 2026-09-23; see `Issue# 784 - tap` for the spec change. The rival
    — reinterpreting the dot-run as one key — was considered and declined.
    """

    def _spelling(step: Any) -> str:
        if isinstance(step, DotStep):
            return step.name
        if isinstance(step, KeyStep):
            return step.key
        raise SearchExecutionError(f"{context} supports dot-steps and bracket-key steps only.")

    names = [_spelling(step) for step in steps]

    # `req-grid-dimension-query-form-2`: MORE THAN ONE step after `dimensions` is
    # refused. `dimensions` is flat, so a second step can only be a walk into a
    # nested object it never holds. One step — `.region` or `["tap.cloud"]` — is
    # the whole and only correct form.
    if len(names) > 1:
        suggested = ".".join(names)
        raise SearchExecutionError(
            f"{context}: a dimension key is addressed by bracket, not by a multi-step "
            f"path. `dimensions` is a flat object whose keys contain dots by house "
            f"rule, so `.{suggested}` reads as a walk into nested objects that it "
            f'never holds. Write `dimensions["{suggested}"]` instead.'
        )

    # The query names the dimension; storage may key it otherwise. One resolver maps the two
    # (req-grid-dimension-names), at compile time, so the storage flip changes no query text.
    # An ambiguous name is refused, naming every node (aws-build Q48c). An undeclared name compiles
    # to itself: no stored map holds a name key, so it matches nothing, as an absent key always has
    # (req-grid-dimension-query-form).
    from tap_grid.dimension_names import AmbiguousDimension, UnknownDimension, storage_key

    try:
        return storage_key(names[0])
    except AmbiguousDimension as error:
        raise SearchExecutionError(f"{context}: {error}") from error
    except UnknownDimension:
        return names[0]


class _LiteralKeyPath(str):
    """An ORM path to ONE literal key of a JSON column, e.g. `entity__dimensions` + `tap__cloud`.

    A dimension key is data, not ORM syntax. Spliced into an `entity__dimensions__<key>`
    string, Django re-splits it on `__` and re-reads a key spelled like a lookup (`isnull`,
    `contains`, `regex`) as that lookup, so `n.dimensions["tap__cloud"]` returned zero rows
    (`unified-systems-com/tap#1125`). This path carries the column and the key apart and
    every consumer lowers it through `KeyTransform` (`_path_ref`, `_path_q`, `_path_order`).

    The `str` value is deliberately NOT a resolvable lookup: a consumer that has not been
    taught this type fails with a Django `FieldError` instead of silently matching nothing.
    """

    column: str
    key: str

    def __new__(cls, column: str, key: str) -> _LiteralKeyPath:
        self = super().__new__(cls, f"<literal JSON key of {column}>")
        self.column = column
        self.key = key
        return self

    def expression(self) -> Any:
        """`<column> -> <key>`, and on `dimensions` one level further to the value: a stored entry is
        `{"v": ..., "src": ...}` (req-grid-dimension-reference), and a query compares the value."""
        from django.db.models import F
        from django.db.models.fields.json import KeyTransform

        ref = KeyTransform(self.key, F(self.column))
        if self.column.split("__")[-1] == "dimensions":
            ref = KeyTransform("v", ref)
        return ref


def _path_ref(path: str) -> Any:
    """A Django expression for a resolved ORM path (`F(path)`, or `KeyTransform` for a literal key)."""
    from django.db.models import F

    if isinstance(path, _LiteralKeyPath):
        return path.expression()
    return F(path)


def _path_order(path: str, *, descending: bool) -> Any:
    """An `.order_by()` term for a resolved ORM path."""
    if isinstance(path, _LiteralKeyPath):
        ref = _path_ref(path)
        return ref.desc() if descending else ref.asc()
    return f"-{path}" if descending else path


def _path_q(path: str, lookup: str, value: Any) -> Any:
    """`Q(<path>__<lookup>=value)`; a literal key is looked up on its `KeyTransform`, not re-split.

    `lookup` is Django's lookup name (`exact`, `in`, `isnull`, `regex`, `lt`, ...). For an
    ordinary path this is byte-for-byte the kwarg form the compiler always used.
    """
    from django.db.models import Q

    if isinstance(path, _LiteralKeyPath):
        return Q(_KeyLookup(path.column, path.key, lookup, value))
    return Q(**{path if lookup == "exact" else f"{path}__{lookup}": value})


class _KeyLookup(Expression):
    """A conditional expression: `<column> -> <key>` compared with `lookup` to `value`.

    It is resolved against the query being built, so the right-hand side is prepared by the
    key transform's own output field exactly as the kwarg form prepares it.
    """

    conditional = True

    def __init__(self, column: str, key: str, lookup: str, value: Any):
        super().__init__(output_field=BooleanField())
        self.column, self.key, self.lookup, self.value = column, key, lookup, value

    def resolve_expression(
        self,
        query: Any = None,
        allow_joins: bool = True,
        reuse: Any = None,
        summarize: bool = False,
        for_save: bool = False,
    ) -> Any:
        lhs = (
            _LiteralKeyPath(self.column, self.key).expression().resolve_expression(query, allow_joins, reuse, summarize)
        )
        return query.build_lookup([self.lookup], lhs, self.value)


def _predicate_field_paths(predicate: Any) -> list[FieldPath]:
    """Collect every `FieldPath` referenced anywhere in a predicate tree."""
    if predicate is None:
        return []
    if isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        return [predicate.field_path]
    if isinstance(predicate, TemporalComparison):
        # The base is the only graph field the leaf reads; the lookup path is a scalar source.
        return [predicate.offset.base]
    if isinstance(predicate, (AndPred, OrPred)):
        return _predicate_field_paths(predicate.left) + _predicate_field_paths(predicate.right)
    if isinstance(predicate, NotPred):
        return _predicate_field_paths(predicate.operand)
    return []


def _is_pure_conjunction(predicate: Any) -> bool:
    """True if the predicate tree is only comparison leaves joined by AND."""
    if predicate is None:
        return True
    if isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        return True
    if isinstance(predicate, AndPred):
        return _is_pure_conjunction(predicate.left) and _is_pure_conjunction(predicate.right)
    return False


def _bare_spine_orm_path(field_path: FieldPath) -> str:
    """ORM lookup for a spine field path against an `Entity`-rooted queryset.

    A labelless ``MATCH (n)`` with a spine-only WHERE scans the `Entity` spine
    table directly, where spine fields are columns on the row itself — unlike a
    per-model queryset, where `_typescan_orm_path` reaches them via `entity__`.
    `entity_id` is the Entity primary-key column, `id`.
    """
    steps = field_path.steps
    if not steps or not isinstance(steps[0], DotStep):
        raise SearchExecutionError("FieldPath must start with a dot-step.")
    first = steps[0].name
    if first == "entity_id":
        if len(steps) > 1:
            raise SearchExecutionError("`entity_id` is a scalar; it cannot be walked into.")
        return "id"
    if first in _spine_field_names():
        rest = steps[1:]
        if not rest:
            return first
        if first in _JSON_TYPED_SPINE_FIELDS:
            # The bare spine scan must enforce the same flat-key invariant as
            # typed scans and chain bindings; a private join bypassed B2 here.
            inner = _json_spine_inner_path(rest, context="Spine JSON access")
            return _LiteralKeyPath(first, inner)
        raise SearchExecutionError(f"Spine field {first!r} is a scalar; it cannot be walked into.")
    raise SearchExecutionError(
        f"Field {first!r} is not a spine field; address per-model fields as `<var>.data.{first}`."
    )


def _execute_bare_type_scan(
    node: NodePattern,
    return_clause: ReturnClause,
    *,
    where_clause: Any = None,
    order_by: Any = None,
    limit: Any = None,
    inputs: dict[str, Any] | None = None,
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Execute a labelless ``MATCH (n)`` — scan every registered node type, union.

    TAP-IMPLEMENTS: req-grid-traversal-lang-bare-match@aa1e2046457a/366a516d4f14 (derivation) —
        the labelless MATCH (n) all-types union scan executes here.

    A labelless node pattern is a wildcard over node entity types: it returns
    the entities of every registered type, so one labelless clause plus a WHERE
    replaces an N-clause per-type list.

    - **Spine-only WHERE** (or no WHERE): one scan of the `Entity` spine table,
      restricted to the registered node types (`entity_type__in`), so a
      spine-field predicate — `entity_type` especially — stays a single cheap
      query rather than a scan of every per-model table.
    - **Data-lane WHERE** (`<var>.data.<field>`): the predicate must be
      AND-joined; each registered node type is scanned, and a type that lacks a
      referenced data field contributes zero rows — silently, never an error.
      Matched entity ids are unioned and the entities bulk-fetched.

    Edges are not scanned — the `edge` type is excluded by entity_type; edges
    are matched by edge patterns. v0 returns a graph envelope only.

    .. tap:capability:: Gryphon bare (labelless) MATCH
       :id: cap-grid-gryphon-bare-match
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:bare_match-labelless-scan-filtered-by-an-entity-type-prefix
       :limitations: Graph-envelope result only; a data-lane WHERE must be AND-joined; ORDER BY / LIMIT unsupported (v0).

       ``MATCH (n)`` with no label scans every registered node type and unions
       the results. A type lacking a WHERE-referenced data field matches
       nothing rather than erroring, so a data-lane filter crosses types safely.

       Example::

          MATCH (n) WHERE n.data.tags.Project = "samsite"
    """
    from tap_grid.registry import get_model_class, list_entity_types

    inputs = inputs or {}
    var = node.variable or "n"

    if node.inline_props:
        # A labelless scan unions every registered type, and an inline map key
        # resolves against ONE model's declared fields — there is no model to
        # validate against. Reject rather than guess (or worse, drop): the
        # WHERE spelling per labelled type is the expressible equivalent (#196).
        raise SearchExecutionError(
            "Inline property maps require a node label — `(n {k: v})` cannot be "
            "resolved against every registered type at once. Label the node, e.g. "
            "`(n:some_type {k: v})`, or filter with WHERE on a labelled scan."
        )

    if order_by is not None or limit is not None:
        raise SearchExecutionError(
            "ORDER BY / LIMIT on a labelless MATCH (n) are not supported yet; scope the scan to a labelled type."
        )
    if not _is_graph_envelope_return(return_clause):
        raise SearchExecutionError(
            "A labelless MATCH (n) supports graph-envelope results only (RETURN omitted or naming bare "
            "variables); row projection over a bare scan is future work."
        )

    scoped_pred = None
    if where_clause is not None:
        scoped_pred = _filter_predicate_for_bindings(where_clause.predicate, {var: {}})

    # Classify the WHERE's field paths into spine vs. data lane.
    data_lane_fields: set[str] = set()
    for field_path in _predicate_field_paths(scoped_pred):
        if not field_path.steps or not isinstance(field_path.steps[0], DotStep):
            continue
        head = field_path.steps[0].name
        if head == _DISPLAY_LANE_PREFIX:
            raise SearchExecutionError(
                "Cannot use the `display` lane in a WHERE predicate — display values are computed, not stored."
            )
        if head == _DATA_LANE_PREFIX:
            if len(field_path.steps) < 2 or not isinstance(field_path.steps[1], DotStep):
                raise SearchExecutionError("A `data` lane path needs a field, e.g. `<var>.data.<field>`.")
            data_lane_fields.add(field_path.steps[1].name)

    # Node types only. `edge` is itself a registered (BaseModel-backed) type,
    # so it must be excluded by entity_type — a labelless MATCH (n) is a node
    # pattern; edges are matched by edge patterns. `registered` is the sorted
    # (entity_type, model) list of node types.
    registered: list[tuple[str, type]] = [
        (entity_type, get_model_class(entity_type))
        for entity_type in sorted(list_entity_types())
        if entity_type != "edge"
    ]

    if not data_lane_fields:
        # Spine-only (or absent) WHERE — one Entity-spine scan, scoped to the
        # registered node types so edges and unregistered rows are excluded.
        #
        # The spine relation comes from the read scope, not from a manager: the spine's
        # default manager is not live by default, which is how this scan once returned
        # tombstoned rows while the labelled spelling did not (`Issue# 802 - tap`).
        qs = read_scope.node_relation(scope, None, db_alias=db_alias).filter(
            entity_type__in=[et for et, _ in registered]
        )
        if scoped_pred is not None:
            qs = qs.filter(_predicate_to_q(scoped_pred, inputs, _bare_spine_orm_path))
        entities = list(qs)
    else:
        # Data-lane WHERE — AND-only, so a type missing a field can be skipped
        # wholesale (an unsatisfiable AND); OR / NOT would need per-type branch
        # pruning, deferred.
        if not _is_pure_conjunction(scoped_pred):
            raise SearchExecutionError(
                "A labelless MATCH (n) with a data-lane WHERE supports only AND-joined comparisons; "
                "OR / NOT over data-lane fields is not supported yet."
            )
        matched_ids: set[Any] = set()
        for _entity_type, model_cls in registered:
            model_fields = {f.name for f in model_cls._meta.get_fields()}
            if not data_lane_fields.issubset(model_fields):
                continue  # this type lacks a referenced data field — matches nothing
            model_qs = read_scope.node_relation(scope, model_cls, db_alias=db_alias).filter(
                _predicate_to_q(
                    scoped_pred,
                    inputs,
                    lambda fp, m=model_cls: _typescan_orm_path(fp, m),
                    lambda fp, m=model_cls: _declared_data_types(m, fp),
                )
            )
            matched_ids.update(model_qs.values_list("entity_id", flat=True))
        # The re-fetch applies the scope itself rather than relying on `matched_ids`
        # having come from a scoped relation: a re-hydration must never be able to
        # widen an answer (req-grid-traversal-exec-read-scope-6).
        entities = read_scope.refetch_nodes(scope, (str(pk) for pk in matched_ids), db_alias=db_alias)

    return {"nodes": _serialize_entity_nodes(entities, layer, db_alias), "edges": []}


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


def _serialize_entity_nodes(
    entities: list[Any],
    layer: SubgraphLayer,
    db_alias: str,
) -> list[dict[str, Any]]:
    """Serialize Entity objects to node dicts at the requested layer."""
    if layer == "lite":
        return [serialize_node_lite(e) for e in entities]

    typed_models = batch_resolve_typed_models(entities, db_alias)

    if layer == "full":
        return [serialize_node_full(e, typed_models.get(str(e.pk))) for e in entities]

    # extended
    slugs = {e.entity_type for e in entities if e.entity_type != "edge"}
    icon_map = batch_resolve_icon_urls(slugs)
    display_map = batch_resolve_display(slugs)

    return [
        serialize_node_extended(
            e,
            typed_models.get(str(e.pk)),
            icon_url=icon_map.get(e.entity_type, ""),
            tap_viz_hints=display_map.get(e.entity_type, {}),
        )
        for e in entities
    ]


def _serialize_typed_nodes(
    domain_objects: list[Any],
    layer: SubgraphLayer,
    db_alias: str,
) -> list[dict[str, Any]]:
    """Serialize typed model instances (with pre-fetched entity) to node dicts."""
    if layer == "lite":
        return [serialize_node_lite(obj.entity) for obj in domain_objects]

    if layer == "full":
        return [serialize_node_full(obj.entity, obj) for obj in domain_objects]

    # extended
    slugs = {obj.entity.entity_type for obj in domain_objects}
    icon_map = batch_resolve_icon_urls(slugs)
    display_map = batch_resolve_display(slugs)

    return [
        serialize_node_extended(
            obj.entity,
            obj,
            icon_url=icon_map.get(obj.entity.entity_type, ""),
            tap_viz_hints=display_map.get(obj.entity.entity_type, {}),
        )
        for obj in domain_objects
    ]


# ---------------------------------------------------------------------------
# v2: advanced executor (aggregation, NOT EXISTS, multi-hop)
# ---------------------------------------------------------------------------
#
# Routed to when the AST has any of:
#   - NOT EXISTS clause
#   - aggregate call in RETURN
#   - multi-hop MATCH pattern
#
# Builds a single Django queryset against Edge, applies WHERE and NOT EXISTS
# filters, and optionally performs GROUP BY + COUNT. Returns the canonical
# envelope with a `rows` field populated for aggregating queries.

# Whether a variable binds to the left, right, or edge of a hop.
# "from" = left endpoint of hop N, "to" = right endpoint, "edge" = the edge itself.


def _node_label_to_related(label: str | None) -> str | None:
    """Translate a gryphon node label (entity_type slug) to the Entity reverse-relation query name.

    Read from the model's own `entity` field, never derived from the class name: BaseModel's
    default `related_name="%(class)s"` gives `finding` → `finding`, but a model may set its own
    related_name (one core model does, to avoid a clash with a plugin model of the same class
    name), and a name built from the class would then join a relation that does not exist, or a
    different app's model. Returns None if the label is not registered.
    """
    if not label:
        return None
    from tap_grid.registry import get_model_class

    try:
        model_cls = get_model_class(label)
    except KeyError:
        return None
    from django.db.models import ForeignObject

    link = model_cls._meta.get_field("entity")  # type: ignore[attr-defined]  # registry returns a plain `type`
    if not isinstance(link, ForeignObject):
        raise SearchExecutionError(f"Type `{label}` has no link to the Entity spine; its data lane cannot be joined.")
    return str(link.related_query_name())


# Entity-level (spine) field names — sourced from Entity.SPINE_FIELD_NAMES,
# the canonical surface defined by spec-grid-entity (req-grid-entity-spine-surface).
# Computed lazily because importing Entity at module top would create a circular
# import.
def _spine_field_names() -> frozenset[str]:
    from tap_grid.models import Entity

    # Exclude `entity_id` from the spine-traversal set: it's a spine field for
    # the envelope but the path resolver handles it specially via the FK column
    # (`_orm_path_for_field`'s entity_id branch) rather than through a generic
    # `__entity__<field>` JOIN.
    return frozenset(Entity.SPINE_FIELD_NAMES) - {"entity_id"}


# Envelope-aware path prefixes — see spec-grid-traversal-language
# (req-grid-traversal-lang-envelope-paths). Reserved names that must not
# collide with spine field names.
_DATA_LANE_PREFIX = "data"
_DISPLAY_LANE_PREFIX = "display"


def _compute_hop_paths(pattern: PathPattern) -> list[dict[str, str]]:
    """Compute per-hop ORM path prefixes for a chain rooted at `Edge` (hop 0).

    For a chain ``(a)-[e0:R1]->(b)-[e1:R2]->(c)``:
      - hop 0: edge_path="", from_path="from_entity", to_path="to_entity"
      - hop 1: edge_path="to_entity__edges_out",
               from_path="to_entity",
               to_path="to_entity__edges_out__to_entity"

    Each subsequent hop extends the previous hop's shared-node path by one of:
      - ``__edges_out`` when the next hop is ``->``
      - ``__edges_in``  when the next hop is ``<-``

    The shared node between hop N and hop N+1 is the variable that appears on
    the right of hop N's edge — which is hop N's ``to_entity`` for ``->`` and
    ``from_entity`` for ``<-``.
    """
    if not pattern.edges:
        return []

    paths: list[dict[str, str]] = [
        {
            "edge_path": "",
            "from_path": "from_entity",
            "to_path": "to_entity",
        }
    ]

    for k in range(1, len(pattern.edges)):
        prev = paths[k - 1]
        prev_dir = pattern.edges[k - 1].direction
        cur_dir = pattern.edges[k].direction

        # Previous hop's right side — which holds the shared node between hops.
        if prev_dir == "out":
            shared = prev["to_path"]
        else:  # "in"
            shared = prev["from_path"]

        if cur_dir == "out":
            edge_path = read_scope.reverse_edge_path(shared, "out")
            from_path = shared
            to_path = f"{edge_path}__to_entity"
        else:  # "in"
            edge_path = read_scope.reverse_edge_path(shared, "in")
            to_path = shared
            from_path = f"{edge_path}__from_entity"

        paths.append(
            {
                "edge_path": edge_path,
                "from_path": from_path,
                "to_path": to_path,
            }
        )

    return paths


def _build_var_bindings(pattern: PathPattern) -> dict[str, dict[str, Any]]:
    """Map each variable in a pattern to ORM paths from the base Edge queryset.

    Each binding carries either:
      - ``role="node"`` with ``entity_path`` (path to the Edge FK that points at
        the node's Entity — e.g. ``"from_entity"``, ``"to_entity__edges_out__to_entity"``)
      - ``role="edge"`` with ``edge_path`` (path from the Edge root to the hop's
        Edge record — ``""`` for hop 0, ``"to_entity__edges_out"`` for hop 1, etc.)

    Node-only patterns (no edges) bind the lone node with ``side="lone"`` — the
    caller handles this via a domain-model scan rather than the chained Edge qs.
    """
    bindings: dict[str, dict[str, Any]] = {}

    if not pattern.edges:
        if pattern.nodes:
            n = pattern.nodes[0]
            if n.variable:
                bindings[n.variable] = {
                    "role": "node",
                    "side": "lone",
                    "label": n.label,
                }
        return bindings

    hop_paths = _compute_hop_paths(pattern)

    for hop_idx, edge in enumerate(pattern.edges):
        left = pattern.nodes[hop_idx]
        right = pattern.nodes[hop_idx + 1]
        hp = hop_paths[hop_idx]

        if edge.direction == "out":
            left_path = hp["from_path"]
            right_path = hp["to_path"]
        else:  # "in"
            left_path = hp["to_path"]
            right_path = hp["from_path"]

        for chain_node, chain_path in ((left, left_path), (right, right_path)):
            if not chain_node.variable:
                continue
            existing = bindings.get(chain_node.variable)
            if existing is None:
                bindings[chain_node.variable] = {
                    "role": "node",
                    "entity_path": chain_path,
                    "label": chain_node.label,
                }
                continue
            # A repeat occurrence of the same name. The first position stays the
            # binding — `_repeated_variable_equality_filters` has already joined
            # the two, so they are one entity and the first (shallower, always
            # single-valued for hop 0) path is the better one to resolve through.
            # A label the first occurrence lacked is still news: `(p)…(p:T)` must
            # resolve `p.data.k` against T, not fail for want of a model.
            if existing.get("role") == "node" and existing.get("label") is None:
                existing["label"] = chain_node.label
        if edge.variable and edge.variable not in bindings:
            bindings[edge.variable] = {
                "role": "edge",
                "edge_path": hp["edge_path"],
            }

    return bindings


def _orm_path_for_field(binding: dict[str, Any], field: str) -> str:
    """Build a Django ORM lookup string for a single-step ``var.field`` access.

    Handles spine-only single-step paths. Multi-step paths (the
    `data.<...>` / `display.<...>` envelope lanes) go through
    :func:`_orm_path_for_envelope_path` instead.
    """
    spine_fields = _spine_field_names()
    role = binding["role"]

    if role == "edge":
        ep = binding["edge_path"]
        prefix = f"{ep}__" if ep else ""
        if field == "entity_id":
            return f"{prefix}entity_id" if prefix else "entity_id"
        if field in spine_fields:
            return f"{prefix}entity__{field}"
        # Reserved lane-prefix names: never resolve as a spine field.
        if field in {_DATA_LANE_PREFIX, _DISPLAY_LANE_PREFIX}:
            raise SearchExecutionError(
                f"Bare `{field}` is not a complete path. Use `{field}.<...>` to " f"address the {field} lane."
            )
        # Edge model fields (edge_type, properties, batch_id, flip_map, description)
        # live in the `data` lane and require the explicit prefix.
        raise SearchExecutionError(
            f"Field {field!r} is not a spine field. If it lives on the per-edge "
            f"row (e.g. `edge_type`, `properties`), address it as "
            f"`<var>.data.{field}` per spec-grift-envelope."
        )

    # role == "node"
    # Node-only patterns bind with side="lone" and don't participate in Edge chains.
    if binding.get("side") == "lone":
        raise SearchExecutionError(
            "Node-only patterns cannot be used in predicates or RETURN paths in the advanced executor."
        )

    ep = binding["entity_path"]

    # entity_path always terminates in `from_entity` or `to_entity` (an FK on Edge).
    # Resolve entity_id via the `_id` FK column so we avoid a redundant JOIN to
    # the Entity table and sidestep the fact that Entity's primary key is `id`,
    # not `entity_id`.
    if field == "entity_id":
        return f"{ep}_id"

    if field in spine_fields:
        return f"{ep}__{field}"

    if field in {_DATA_LANE_PREFIX, _DISPLAY_LANE_PREFIX}:
        raise SearchExecutionError(
            f"Bare `{field}` is not a complete path. Use `{field}.<...>` to " f"address the {field} lane."
        )

    raise SearchExecutionError(
        f"Field {field!r} is not a spine field. If it lives on the per-model "
        f"row, address it as `<var>.data.{field}` per spec-grift-envelope."
    )


def _orm_path_for_envelope_path(binding: dict[str, Any], steps: list[Any]) -> str:
    """Build a Django ORM lookup string for an envelope-aware multi-step path.

    Per spec-grid-traversal-language § Envelope-Aware Field Paths
    (req-grid-traversal-lang-envelope-paths):

    - ``n.data.<x>...`` → join through to the per-model row and walk
      remaining steps as Django ``__``-joined lookups. Multi-step access
      into JSONField columns (e.g. ``n.data.tags.Project``) maps to
      Django's native nested JSONField lookup syntax
      (``tags__Project``).
    - ``n.display.<x>...`` → rejected; display values are computed for
      rendering, not stored. Filter via the underlying per-model fields
      instead, or use the ``extended`` return layer for display data.
    - Any other multi-step path → rejected with a message naming the
      expected envelope-lane prefix.

    The compiler only generates dot-step components when assembling the
    Django path (key-step bracket notation and wildcards stay reserved
    for the JSONPath compiler in
    ``req-grid-traversal-lang-filters-jsonpath``).
    """
    if not steps or not isinstance(steps[0], DotStep):
        raise SearchExecutionError("Multi-step field paths must start with a dot-step.")
    head = steps[0].name

    if head == _DISPLAY_LANE_PREFIX:
        raise SearchExecutionError(
            "Cannot use the `display` lane in WHERE/RETURN paths today — "
            "display values are computed for rendering, not stored. Filter on "
            "the per-model fields under `<var>.data.<x>` instead, or use the "
            "`extended` return layer when serializing for display."
        )

    # Multi-step walking into a JSON-typed spine field — today only
    # `dimensions`. Compiles to a JSONField nested-key lookup rooted on the
    # spine.
    if head in _JSON_TYPED_SPINE_FIELDS:
        # A dimension key is queried by bracket (`dimensions["tap.cloud"]`); the
        # dotted spelling is REFUSED — see `_json_spine_inner_path`. The
        # SAME helper backs the type-scan resolver, so the two spellings of one
        # dimension predicate cannot drift apart.
        inner_path = _json_spine_inner_path(steps[1:], context="Spine JSON access")
        role = binding["role"]
        if role == "edge":
            ep = binding["edge_path"]
            prefix = f"{ep}__" if ep else ""
            return _LiteralKeyPath(f"{prefix}entity__{head}", inner_path)
        ep = binding["entity_path"]
        return _LiteralKeyPath(f"{ep}__{head}", inner_path)

    if head != _DATA_LANE_PREFIX:
        raise SearchExecutionError(
            f"Unknown envelope-lane prefix {head!r}. Use a spine field "
            f"({sorted(_spine_field_names() | {'entity_id'})}), the `data` "
            f"prefix for per-model fields, `dimensions.<key>` for dimension "
            f"scoping, or `display` for computed render values (read-only)."
        )

    rest = steps[1:]
    if not rest:
        raise SearchExecutionError(
            "Path `<var>.data` requires at least one further step " "(e.g. `<var>.data.<field>`)."
        )
    for step in rest:
        if not isinstance(step, DotStep) and not isinstance(step, KeyStep):
            raise SearchExecutionError(
                "Inside the `data` lane only dot-steps and bracket-key steps "
                "are supported in v1; indexed and wildcard access via JSONPath "
                "is tracked separately (req-grid-traversal-lang-filters-jsonpath)."
            )
    inner_path = "__".join(s.name if isinstance(s, DotStep) else s.key for s in rest)

    role = binding["role"]
    if role == "edge":
        # Edges' "data" lane is the Edge model row itself — fields are
        # already on the chained Edge queryset.
        from tap_grid.models import Edge

        _validate_data_lane_steps(Edge, rest)
        ep = binding["edge_path"]
        prefix = f"{ep}__" if ep else ""
        return f"{prefix}{inner_path}"

    # role == "node"
    if binding.get("side") == "lone":
        raise SearchExecutionError(
            "Node-only patterns cannot be used in predicates or RETURN paths in the advanced executor."
        )

    ep = binding["entity_path"]
    label = binding.get("label")
    reverse = _node_label_to_related(label)
    if reverse is None or label is None:
        raise SearchExecutionError(
            f"Cannot resolve `data.{rest[0].name}` on a variable without a "
            f"node label; add a label like `(var:entity_type)` so the "
            f"executor knows which model to traverse."
        )
    from tap_grid.registry import get_model_class

    _validate_data_lane_steps(get_model_class(label), rest)
    return f"{ep}__{reverse}__{inner_path}"


def _resolve_orm_path(binding: dict[str, Any], field_path: FieldPath) -> str:
    """Single entry point: translate a Gryphon FieldPath to an ORM path.

    TAP-IMPLEMENTS: req-grid-traversal-lang-envelope-paths@6a20b9728cc6/f88ad9d8b179 (derivation)
        — envelope-shape field-path literals resolve to ORM paths here.

    Dispatches to :func:`_orm_path_for_field` for single-step spine paths
    or :func:`_orm_path_for_envelope_path` for multi-step envelope-lane
    paths. Per spec-grid-traversal-language § Envelope-Aware Field Paths.

    .. tap:capability:: Gryphon envelope-aware field paths
       :id: cap-grid-gryphon-field-paths
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:dimensions-scan-filters-pg-node-by-a-dimension-value
       :limitations: The ``display`` lane is not addressable in WHERE/RETURN; JSON access is dot/bracket-only for now.

       A field path resolves against the canonical envelope: bare spine fields,
       the ``data`` lane for per-model fields, and ``dimensions`` keys.

       Example::

          MATCH (n:grid_fixtures__node) WHERE n.dimensions.zone = "north"
    """
    steps = field_path.steps
    if not steps:
        raise SearchExecutionError("FieldPath must have at least one step.")
    if len(steps) == 1 and isinstance(steps[0], DotStep):
        return _orm_path_for_field(binding, steps[0].name)
    return _orm_path_for_envelope_path(binding, list(steps))


def _resolve_value(value: Any, inputs: dict[str, Any]) -> Any:
    """Resolve a gryphon value to a Python value (ParamRef → looked up in inputs)."""
    if isinstance(value, ParamRef):
        return inputs.get(value.name)
    return value


def _pattern_position_paths(
    pattern: PathPattern, hop_paths: list[dict[str, str]]
) -> tuple[list[str | None], list[str]]:
    """ORM path per node position and per edge hop, in pattern order.

    Node position ``i`` is the left endpoint of hop ``i`` (and, for ``i > 0``,
    the right endpoint of hop ``i-1`` — the two agree by construction, which is
    why a middle node yields one path, not two). Edge hop ``k`` yields its
    ``edge_path`` (``""`` for the root Edge).
    """
    node_paths: list[str | None] = [None] * len(pattern.nodes)
    edge_paths: list[str] = []
    for hop_idx, edge in enumerate(pattern.edges):
        hp = hop_paths[hop_idx]
        if edge.direction == "out":
            left_path, right_path = hp["from_path"], hp["to_path"]
        else:  # "in"
            left_path, right_path = hp["to_path"], hp["from_path"]
        node_paths[hop_idx] = left_path
        node_paths[hop_idx + 1] = right_path
        edge_paths.append(hp["edge_path"])
    return node_paths, edge_paths


def _node_edge_name_clash(var: str) -> SearchExecutionError:
    """The one refusal for a name used as both a node and an edge.

    Shared by the chain lowering (`_repeated_variable_equality_filters`) and the
    OPTIONAL MATCH builder, so the rule and its remedy cannot hold at one site and
    not the other (req-grid-traversal-lang-shape-9).
    """
    return SearchExecutionError(
        f"Variable '{var}' names both a node and an edge in the same pattern. "
        "A node binds an Entity and an edge binds an Edge record, so no value "
        "can be both and there is no join to apply. Use distinct names — e.g. "
        f"(...)-[{var}_edge:E]->({var})."
    )


def _repeated_variable_equality_filters(pattern: PathPattern, hop_paths: list[dict[str, str]]) -> dict[str, Any]:
    """Unify a variable that occurs at more than one position in ONE pattern.

    TAP-IMPLEMENTS: req-grid-traversal-lang-shape@a98a3c79bd37/75ae565cf150 (derivation) —
        `req-grid-traversal-lang-shape-9`: in-pattern variable reuse is a join, and this
        is the join — the one place the equality between two positions is emitted.

    ``MATCH (p)-[:X]->(o)<-[:Y]-(p)`` says "the same ``p`` on both ends". The
    lowering names each position independently (``_compute_hop_paths``) and
    ``_build_var_bindings`` keeps only the FIRST occurrence of a name
    (``if ... not in bindings``), so before this function the closing ``(p)``
    contributed no binding, no projection and — the defect — **no constraint**:
    its label filtered its own position and nothing tied that position back to
    the first. The query was accepted and answered a different question, a
    superset the size of the second position's fan-out (tap#743, reported by
    session ``highbar`` against an okta org query that wanted 1 row and got 4).

    The remedy is apply, not reject: each repeat position emits an identity
    equality against the variable's first position, folded into the SAME
    ``.filter()`` call as the structural filters so it reuses their joins and
    compiles to a plain ``a.from_entity_id = b.from_entity_id`` column
    comparison — no extra join, no subquery.

    Both roles are covered. Node positions compare the Edge's endpoint FK;
    edge hops compare the Edge row's ``pk``. A name used for BOTH a node and an
    edge is not a join anyone can mean (an Entity is never an Edge row), and it
    silently aliased under the old first-occurrence-wins binding, so it is
    refused with the remedy named.

    Keys are the LATER position's path, never the first's: a variable at three
    positions must emit two equalities, and keying on the first would let the
    second overwrite the first.
    """
    from django.db.models import F

    node_paths, edge_paths = _pattern_position_paths(pattern, hop_paths)

    first_seen: dict[str, tuple[str, str]] = {}  # var -> (role, path)
    out: dict[str, Any] = {}

    def _visit(var: str | None, role: str, path: str) -> None:
        if var is None:
            return
        seen = first_seen.setdefault(var, (role, path))
        if seen[0] != role:
            raise _node_edge_name_clash(var)
        if seen[1] == path:
            return

        # An edge hop compares Edge rows, so it addresses `pk`; the root hop's
        # path is `""` (the queryset's own model), where the key is bare `pk`.
        def _key(p: str) -> str:
            if role == "node":
                return p
            return f"{p}__pk" if p else "pk"

        out[_key(path)] = F(_key(seen[1]))

    for idx, node in enumerate(pattern.nodes):
        path = node_paths[idx]
        if path is None:  # unreachable for an edge-bearing pattern
            continue
        _visit(node.variable, "node", path)
    for hop_idx, edge in enumerate(pattern.edges):
        _visit(edge.variable, "edge", edge_paths[hop_idx])

    return out


def _build_chain_queryset(
    pattern: PathPattern,
    db_alias: str,
    inputs: dict[str, Any] | None = None,
    *,
    scope: ReadScope,
    predicate: Predicate | None = None,
    bindings: dict[str, dict[str, Any]] | None = None,
    correlation: dict[str, Any] | None = None,
):
    """Build an Edge queryset that joins all hops of a (potentially multi-hop) pattern.

    TAP-IMPLEMENTS: req-grid-gryphon-multihop@71eb89405815/326fb4559f4a (derivation) — the
        multi-hop chain join is built here.

    TAP-IMPLEMENTS: req-grid-gryphon-multihop-envelope@4f3ae2b1e7d6/326fb4559f4a (derivation) —
        the multi-hop graph-envelope return rides the same chain build.

    The queryset is rooted at hop 0's Edge and each subsequent hop is reached
    via the shared-node reverse-FK relation (``edges_out`` / ``edges_in``). Edge
    types and endpoint labels are applied as filter conditions on their
    respective hop paths.

    All hop filters are collapsed into a single ``.filter(**kwargs)`` call so
    Django composes one JOIN per unique reverse-FK path — the standard trick
    for avoiding the "multi-filter spawns separate joins" behavior.

    When ``predicate`` is given, its compiled ``Q`` is folded into that SAME
    ``.filter()`` call (``bindings`` maps its variables to ORM paths). This is
    load-bearing for a multi-hop WHERE on a node BEYOND the root edge: that
    predicate resolves through a reverse-FK path (``to_entity__edges_out__…``)
    identical to a structural hop path, so applying it in a *separate*
    ``.filter()`` made Django spawn a SECOND join for that path — one carrying
    none of the structural edge-type / label filters — which the projection then
    bound to, silently returning far nodes reached by the wrong edge type (and
    inflating COUNT). Folding it into the one call reuses the structural join, so
    the predicate constrains exactly the chain's far node.

    The read scope rides the same call (req-grid-traversal-exec-read-scope-7): the
    root edge and its endpoints come scoped from ``read_scope.edge_relation``, and
    every later hop adds its edge's and far endpoint's scope predicates to the one
    ``filter()``, so they bind to the hop's own JOIN. ``correlation`` (the NOT
    EXISTS ``OuterRef`` equalities) is folded in for the same reason: applied
    separately on a far node it bound to a second JOIN of ANY edge onto that node.

    Variable-length edges and undirected edges are rejected up front.

    .. tap:capability:: Gryphon multi-hop chain traversal
       :id: cap-grid-gryphon-multi-hop
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:multi_hop-anchored-two-hop-chain-returns-the-root-s-reachable-subgraph
       :limitations: Variable-length (``*m..n``) and undirected chain edges parse but the executor rejects them.

       A MATCH pattern with two or more edge hops joins each hop by its shared
       node, returning the reachable subgraph or a row projection.

       Example::

          MATCH (a:grid_fixtures__node)-[e1:PG_LINKS__grid_fixtures]->(b:grid_fixtures__node)-[e2:PG_LINKS__grid_fixtures]->(c:grid_fixtures__node)
          WHERE a.entity_id = $root_id
    """
    for edge in pattern.edges:
        if edge.min_hops != 1 or edge.max_hops != 1:
            raise SearchExecutionError(
                "Variable-length edge patterns (-[:E*m..n]->) are grammar-accepted but not "
                "supported by the executor; defer to a future iteration."
            )
        if edge.direction == "any":
            raise SearchExecutionError(
                "Undirected edge patterns are not supported by the aggregation executor; use -> or <-."
            )

    hop_paths = _compute_hop_paths(pattern)
    qs = read_scope.edge_relation(scope, db_alias=db_alias)

    filters: dict[str, Any] = {}

    for hop_idx, edge in enumerate(pattern.edges):
        hp = hop_paths[hop_idx]
        ep = hp["edge_path"]
        prefix = f"{ep}__" if ep else ""

        if edge.edge_type:
            filters[f"{prefix}edge_type"] = edge.edge_type

        # Inline edge-property map filter: `-[:T {key: "value"}]->` narrows the
        # queryset by JSON-key equality on Edge.properties. Per
        # req-grid-traversal-lang-filters-1; closes the silent-drop bug where
        # the parser accepted the map but the executor ignored it.
        for key, raw_value in edge.inline_props.items():
            value = _resolve_value(raw_value, inputs or {})
            filters[f"{prefix}properties__{key}"] = value

        left = pattern.nodes[hop_idx]
        right = pattern.nodes[hop_idx + 1]
        if edge.direction == "out":
            left_path, right_path = hp["from_path"], hp["to_path"]
        else:  # "in"
            left_path, right_path = hp["to_path"], hp["from_path"]

        if left.label:
            filters[f"{left_path}__entity_type"] = left.label
        if right.label:
            filters[f"{right_path}__entity_type"] = right.label

        # Hops past the root: this hop's edge and its NEW endpoint are reached through a
        # multi-valued join, so their scope goes into the same `filter()` as the hop's
        # structure. (The shared endpoint is the previous hop's, already scoped; hop 0's
        # edge and endpoints are scoped by `edge_relation`.)
        if ep:
            new_endpoint = hp["to_path"] if edge.direction == "out" else hp["from_path"]
            filters.update(read_scope.edge_scope_filters(scope, ep))
            filters.update(read_scope.node_scope_filters(scope, new_endpoint))

        # Inline node-property maps on chain nodes — same resolver as a WHERE
        # `var.data.k` reference at this position (#196). A middle node visits
        # twice (right of hop N, left of hop N+1); identical keys make the
        # second update a no-op. A labelless-with-props node rejects inside
        # `_orm_path_for_envelope_path` (the resolver cannot pick a model).
        for chain_node, chain_entity_path in ((left, left_path), (right, right_path)):
            if not chain_node.inline_props:
                continue
            node_binding = {"role": "node", "entity_path": chain_entity_path, "label": chain_node.label}
            filters.update(
                _node_inline_prop_filters(
                    chain_node,
                    inputs or {},
                    _binding_path_resolver(node_binding),
                    _label_declared_types(chain_node.label) if chain_node.label else None,
                )
            )

    filters.update(_repeated_variable_equality_filters(pattern, hop_paths))
    if correlation:
        filters.update(correlation)

    from django.db.models import Q

    pred_q = _chain_predicate_q(
        predicate,
        bindings if bindings is not None else _build_var_bindings(pattern),
        inputs or {},
    )
    # Structural filters first, then the WHERE predicate — a single `.filter()`
    # so every reverse-FK path resolves to one shared join (structural + WHERE +
    # projection alike). Order matches the former structural-then-predicate chain
    # so single-valued (root-edge / anchored) predicates compile to identical SQL.
    if pred_q is not None:
        qs = qs.filter(Q(**filters), pred_q)
    elif filters:
        qs = qs.filter(**filters)

    return qs


def _binding_is_multivalued_hop(binding: dict[str, Any]) -> bool:
    """True if a binding is reached via a reverse-FK hop (a node/edge past the root edge).

    Hop-0 nodes bind to the root Edge's own forward FKs (``from_entity`` /
    ``to_entity``, single-valued); every hop ≥ 1 node/edge is reached through a
    multi-valued reverse relation (``edges_out`` / ``edges_in``).
    """
    path = binding.get("entity_path") or binding.get("edge_path") or ""
    return read_scope.is_reverse_edge_path(path)


def _guard_negated_far_predicate(
    predicate: Predicate | None,
    bindings: dict[str, dict[str, Any]],
    *,
    negated: bool = False,
) -> None:
    """Reject a NEGATED equality/``IN`` predicate on a far (multi-valued-hop) node.

    A far node's field path resolves through a reverse-FK relation
    (``to_entity__edges_out__…``). Applied positively it is a per-row filter on
    the structurally-joined far node (correct — see :func:`_build_chain_queryset`).
    But Django compiles a *negated* comparison over a multi-valued relation
    (``~Q(reverse_path__field=…)``) as an existential anti-join subquery, which
    (a) crashes with ``operator does not exist: bigint = uuid`` — the subquery
    correlates on the model's bigint pk against the Entity uuid — and (b) even
    when it does not crash carries existential ("no reachable far node matches"),
    not per-binding ("this bound far node does not match"), semantics. Rather than
    emit invalid SQL or a silently-wrong answer, reject it: apply-or-reject.

    A leaf negates over its path when its EFFECTIVE parity is odd: the syntactic
    ``NOT`` nesting XOR the ``!=`` operator (which itself lowers to ``~Q`` — see
    :func:`_comparison_to_q`). So `c.x != v`, `NOT (c.x = v)`, and `NOT (c.x IN
    […])` all trip this on a far node, while `NOT (c.x != v)` (double negation)
    does not. ``IS NULL`` / ``IS KNOWN`` leaves lower to ``__isnull`` (negation
    flips cleanly, no subquery); positive / ``OR`` / non-negated ``IN`` forms and
    any negation over single-valued (root-edge) hops are unaffected. Row-level
    negation of a far-node predicate is a named deferred gap (it needs per-field
    ``F()`` annotation so the negation lands on the joined column, not the
    relation path).
    """
    if predicate is None:
        return
    if isinstance(predicate, (Comparison, InComparison)):
        # `!=` lowers to `~Q(...)`, so it flips the effective negation parity.
        effective = negated ^ (isinstance(predicate, Comparison) and predicate.op == "!=")
        if not effective:
            return
        binding = bindings.get(predicate.field_path.variable)
        if binding is not None and _binding_is_multivalued_hop(binding):
            raise SearchExecutionError(
                "A negated comparison (`!=` or `NOT (...)`) or negated IN on a node "
                "beyond the root edge of a multi-hop pattern (here on variable "
                f"'{predicate.field_path.variable}') is not supported: negating a "
                "predicate over a reverse-FK traversal would compile to an "
                "existential anti-join with the wrong (per-pattern, not "
                "per-binding) semantics. Express it positively (e.g. an `IN` of the "
                "allowed values, or `<`/`>` bounds), move the predicate onto the "
                "root edge's endpoints, or use `NOT EXISTS { ... }` for a true "
                "anti-join."
            )
        return
    if isinstance(predicate, (IsNullComparison, ObservationComparison)):
        return
    if isinstance(predicate, TemporalComparison):
        # The leaf's base path crosses the same relation a Comparison's does, so a negated
        # temporal leaf on a far node is refused for the same reason. v0 applies the leaf to a
        # single hop, where both ends are forward foreign keys, so this is expected not to fire.
        binding = bindings.get(predicate.offset.base.variable)
        if negated and binding is not None and _binding_is_multivalued_hop(binding):
            raise SearchExecutionError(
                "A negated temporal comparison on a node beyond the root edge of a multi-hop pattern "
                f"(here on variable '{predicate.offset.base.variable}') is not supported."
            )
        return
    if isinstance(predicate, AndPred):
        _guard_negated_far_predicate(predicate.left, bindings, negated=negated)
        _guard_negated_far_predicate(predicate.right, bindings, negated=negated)
        return
    if isinstance(predicate, OrPred):
        _guard_negated_far_predicate(predicate.left, bindings, negated=negated)
        _guard_negated_far_predicate(predicate.right, bindings, negated=negated)
        return
    if isinstance(predicate, NotPred):
        _guard_negated_far_predicate(predicate.operand, bindings, negated=not negated)
        return


def _chain_predicate_q(
    predicate: Predicate | None,
    bindings: dict[str, dict[str, Any]],
    inputs: dict[str, Any],
):
    """Compile a WHERE predicate over chain bindings into a Django ``Q`` (or None).

    The full AND / OR / NOT tree is compiled by :func:`_predicate_to_q`; each
    leaf's field path resolves against its bound variable, with data-lane type
    strictness consulted per bound node's ``FIELD_CRUD_SCHEMA``. Returns ``None``
    when there is nothing to apply so callers can fold-or-skip.

    Kept separate from application so a chain query can fold the predicate ``Q``
    into the SAME ``.filter()`` call as its structural hop filters — see
    :func:`_build_chain_queryset`.
    """
    if predicate is None:
        return None

    _guard_negated_far_predicate(predicate, bindings)

    from tap_grid.registry import get_model_class

    def _resolve(field_path: FieldPath) -> str:
        var = field_path.variable
        if var not in bindings:
            raise SearchExecutionError(f"Unknown variable '{var}' in WHERE predicate.")
        return _resolve_orm_path(bindings[var], field_path)

    def _declared(field_path: FieldPath) -> set[str] | None:
        # Resolve the bound node's model so data-lane type-strictness can consult
        # its FIELD_CRUD_SCHEMA. Skip when the leaf is on an unlabelled node or an
        # edge variable (edge properties carry no typed data-lane schema).
        binding = bindings.get(field_path.variable)
        if not binding or binding.get("role") != "node" or not binding.get("label"):
            return None
        return _declared_data_types(get_model_class(binding["label"]), field_path)

    return _predicate_to_q(predicate, inputs, _resolve, _declared, lambda leaf: _temporal_to_q(leaf, bindings, inputs))


def _apply_predicate_to_qs(
    qs,
    predicate: Predicate | None,
    bindings: dict[str, dict[str, Any]],
    inputs: dict[str, Any],
):
    """Apply a WHERE predicate tree to an already-built chain queryset.

    TAP-IMPLEMENTS: req-grid-traversal-lang-filters@6de95ee80557/7b84984d6834 (derivation) —
        WHERE field filtering lowers to the queryset here.

    TAP-IMPLEMENTS: req-grid-traversal-lang-combinators@0e5170677022/7b84984d6834 (derivation) —
        AND / OR / NOT predicate combination lowers here.

    Thin wrapper over :func:`_chain_predicate_q`, used by the single-hop envelope
    path, where every path is a root-edge FK (single-valued), so a separate
    ``.filter()`` cannot add a join. Every multi-hop chain — the advanced path and
    the ``NOT EXISTS`` inner — instead passes the predicate straight to
    :func:`_build_chain_queryset` so it lands in one ``.filter()`` (no duplicate
    join on far-node predicates).

    .. tap:capability:: Gryphon WHERE predicates
       :id: cap-grid-gryphon-where
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:combinators-parenthesized-grouping-overrides-and-or-precedence

       WHERE filters a pattern by comparisons (``= != < > <= >=``, ``IN``) over
       field paths and inline edge-property maps, combined with ``AND``, ``OR``,
       ``NOT``, and parenthesized grouping.

       Example::

          MATCH (n:grid_fixtures__node)
          WHERE n.data.kind = "neighbor"
                AND (n.data.severity_score < 15 OR n.data.severity_score > 25)
    """
    q = _chain_predicate_q(predicate, bindings, inputs)
    return qs if q is None else qs.filter(q)


def _flatten_conjunction(
    predicate: Predicate,
) -> list[Comparison | InComparison | IsNullComparison | ObservationComparison]:
    """Flatten an AND tree into a list of comparison leaves.

    A leaf is a `Comparison`, `InComparison`, or `IsNullComparison`. OR / NOT
    are rejected. Only the OPTIONAL MATCH executor uses this now — it keeps an
    AND-only WHERE so the mandatory/optional-variable split stays well-defined;
    the type-scan and multi-hop WHERE paths compile the full tree via
    :func:`_predicate_to_q`.
    """
    if isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        return [predicate]
    if isinstance(predicate, AndPred):
        return _flatten_conjunction(predicate.left) + _flatten_conjunction(predicate.right)
    if isinstance(predicate, TemporalComparison):
        raise SearchExecutionError(
            "A temporal offset comparison is not supported with OPTIONAL MATCH "
            "(req-grid-traversal-lang-temporal-offset)."
        )
    raise SearchExecutionError(
        "This WHERE clause supports only AND-joined comparisons; OR and NOT are not "
        "supported here (OPTIONAL MATCH v0 keeps an AND-only WHERE)."
    )


def _predicate_to_q(
    predicate: Predicate,
    inputs: dict[str, Any],
    resolve: Any,
    declared_types: Any = None,
    temporal: Callable[[TemporalComparison], Any] | None = None,
):
    """Compile a WHERE predicate tree into a single Django ``Q`` expression.

    ``AND`` / ``OR`` / ``NOT`` and parenthesized grouping lower to ``Q`` ``&`` /
    ``|`` / ``~``; a ``Comparison`` / ``InComparison`` leaf lowers via
    :func:`_comparison_to_q`; an ``IsNullComparison`` leaf lowers directly to
    a ``__isnull`` lookup (``Q(path__isnull=True/False)``). ``resolve`` maps a
    leaf's ``FieldPath`` to its ORM lookup path — the type-scan and chain
    executors pass different resolvers because their querysets are rooted
    differently. ``temporal`` lowers a `TemporalComparison` leaf; only the single-hop chain
    path supplies it (it holds the bindings the leaf's base is typed against), so on every
    other path the leaf is refused here rather than dropped.
    """
    if isinstance(predicate, TemporalComparison):
        if temporal is None:
            raise SearchExecutionError(
                "A temporal offset comparison is not supported on this path: v0 applies it to a single-hop "
                "pattern only (req-grid-traversal-lang-temporal-offset)."
            )
        return temporal(predicate)
    if isinstance(predicate, (Comparison, InComparison)):
        return _comparison_to_q(predicate, resolve(predicate.field_path), inputs, declared_types)
    if isinstance(predicate, IsNullComparison):
        path = resolve(predicate.field_path)
        return _path_q(path, "isnull", not predicate.negated)
    if isinstance(predicate, ObservationComparison):
        # Null axis: IS UNKNOWN -> __isnull=True, IS KNOWN -> __isnull=False.
        # Type-agnostic (req-grid-traversal-lang-observation).
        path = resolve(predicate.field_path)
        return _path_q(path, "isnull", predicate.kind == "unknown")
    if isinstance(predicate, AndPred):
        return _predicate_to_q(predicate.left, inputs, resolve, declared_types, temporal) & _predicate_to_q(
            predicate.right, inputs, resolve, declared_types, temporal
        )
    if isinstance(predicate, OrPred):
        return _predicate_to_q(predicate.left, inputs, resolve, declared_types, temporal) | _predicate_to_q(
            predicate.right, inputs, resolve, declared_types, temporal
        )
    if isinstance(predicate, NotPred):
        return ~_predicate_to_q(predicate.operand, inputs, resolve, declared_types, temporal)
    raise SearchExecutionError(f"Unsupported WHERE predicate node: {type(predicate).__name__}")


def _apply_not_exists(
    outer_qs,
    nec: NotExistsClause,
    outer_bindings: dict[str, dict[str, Any]],
    inputs: dict[str, Any],
    db_alias: str,
    *,
    scope: ReadScope,
):
    """Apply a NOT EXISTS clause to the outer queryset via a correlated Exists subquery.

    TAP-IMPLEMENTS: req-grid-gryphon-not-exists@3b83b2e9236b/966dca46d5df (derivation) — the
        correlated NOT EXISTS anti-join is applied here.

    .. tap:capability:: Gryphon NOT EXISTS anti-join
       :id: cap-grid-gryphon-not-exists
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:not_exists-not-exists-excludes-targets-that-have-a-guard-edge
       :limitations: Bare ``EXISTS`` and nested ``NOT EXISTS`` are rejected.

       ``NOT EXISTS { MATCH ... }`` keeps an outer row only when the correlated
       inner pattern has no match — a correlated anti-join.

       Example::

          MATCH (s)-[e:PG_LINKS__grid_fixtures]->(t)
          NOT EXISTS { MATCH (g)-[:PG_OPTIONAL__grid_fixtures]->(t) }
    """
    from django.db.models import Exists, F, OuterRef

    if len(nec.match_clause.patterns) != 1:
        raise SearchExecutionError("NOT EXISTS subqueries require exactly one pattern.")
    inner_pattern = nec.match_clause.patterns[0]
    if len(inner_pattern.edges) == 0:
        raise SearchExecutionError("NOT EXISTS subqueries require at least one edge in the inner pattern.")

    inner_bindings = _build_var_bindings(inner_pattern)

    # Correlation: for every variable shared between outer and inner bindings,
    # constrain the inner's ORM path to equal OuterRef of the outer's path.
    # sorted() so the correlation annotations and filters below are built in a
    # deterministic order — keeps the captured NOT EXISTS SQL stable across runs.
    shared = sorted(set(outer_bindings.keys()) & set(inner_bindings.keys()))
    if not shared:
        raise SearchExecutionError("NOT EXISTS subqueries must share at least one variable with the outer pattern.")

    # Pre-annotate outer qs with F-aliases for each shared variable's entity_id.
    # Without this, OuterRef on a multi-hop reverse-FK path (e.g. "to_entity__
    # edges_out__to_entity_id") causes Django to add a *second* JOIN rather than
    # reuse the chain's existing one — duplicating rows in the outer count.
    outer_alias_map: dict[str, str] = {}
    outer_annotations: dict[str, Any] = {}
    for var in shared:
        outer_bind = outer_bindings[var]
        outer_path = _orm_path_for_field(outer_bind, "entity_id")
        alias = f"_corr_{var}_id"
        outer_annotations[alias] = F(outer_path)
        outer_alias_map[var] = alias
    if outer_annotations:
        outer_qs = outer_qs.annotate(**outer_annotations)

    # The correlation and the inner WHERE are folded into the inner chain's ONE
    # `filter()`, with its structure and scope. Applied as separate filters (as they
    # once were), a correlated or filtered node past the inner root edge resolved
    # through a SECOND join of any edge onto it — carrying neither the hop's edge
    # type nor its liveness — so a retired or wrongly-typed edge satisfied the
    # subquery (`Issue# 811 - tap`, req-grid-traversal-exec-read-scope-5/-7).
    correlation = {
        _orm_path_for_field(inner_bindings[var], "entity_id"): OuterRef(outer_alias_map[var]) for var in shared
    }
    inner_qs = _build_chain_queryset(
        inner_pattern,
        db_alias,
        inputs,
        scope=scope,
        predicate=nec.where_clause.predicate if nec.where_clause else None,
        bindings=inner_bindings,
        correlation=correlation,
    )

    return outer_qs.filter(~Exists(inner_qs))


def _is_typescan_envelope_query(ast: GryphonAST) -> bool:
    """True when the AST is a single labelled type-scan with envelope RETURN.

    The narrow shape that `req-grid-gryphon-order-by-envelope` extends ORDER BY
    / LIMIT to in v0: exactly one MATCH clause, exactly one pattern, node-only
    (no edges) with a label, no NOT EXISTS / OPTIONAL MATCH, and a graph-
    envelope RETURN. Anything else is rejected by the top-level guard so the
    v0 boundary is legible to readers and future authors.
    """
    if not _is_graph_envelope_return(ast.return_clause):
        return False
    if len(ast.match_clauses) != 1:
        return False
    if ast.not_exists_clauses or ast.optional_match_clauses:
        return False
    mc = ast.match_clauses[0]
    if len(mc.patterns) != 1:
        return False
    pattern = mc.patterns[0]
    if pattern.edges:
        return False
    if not pattern.nodes:
        return False
    node = pattern.nodes[0]
    return bool(node.label)


def _is_graph_envelope_return(return_clause: ReturnClause) -> bool:
    """True when the RETURN clause requests a graph envelope rather than row projection.

    TAP-IMPLEMENTS: req-grid-traversal-lang-returns@69b6e2e9edfc/8aab3409a23d (derivation) — the
        envelope-vs-rows default-packaging decision for RETURN is made here.

    Graph envelope is requested when:
    - RETURN is omitted (items is None) — return all bound variables, or
    - all RETURN items are bare variables (ReturnItem with no field steps or aggregates).

    .. tap:capability:: Gryphon RETURN modes
       :id: cap-grid-gryphon-return
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:type_scan-projection-return-of-aliased-field-paths

       An omitted RETURN (or one naming only bare variables) yields a graph
       envelope; a RETURN of field paths or aggregates yields a row projection.
       A RETURN mixing the two kinds is refused at parse, naming the variable and
       the remedy (req-grid-traversal-lang-returns-7).

       Example::

          MATCH (n:grid_fixtures__node) RETURN n.entity_id AS id, n.name AS label
    """
    if return_clause.items is None:
        return True
    for item in return_clause.items:
        if isinstance(item, AggregateReturnItem):
            return False
        if not isinstance(item, ReturnItem):
            return False
        if len(item.path.steps) > 0:
            return False
    return True


def _collect_graph_envelope(
    qs,
    pattern: PathPattern,
    return_clause: ReturnClause,
    bindings: dict[str, dict[str, Any]],
    *,
    layer: SubgraphLayer,
    db_alias: str,
    scope: ReadScope,
) -> dict[str, Any]:
    """Collect a graph envelope (nodes + edges) from a multi-hop chain queryset.

    When RETURN is omitted, all bound node and edge variables are collected.
    When RETURN names bare variables, only those are collected.
    """
    # Determine which variables to collect. Order must be deterministic —
    # `bindings` is insertion-ordered (pattern order) and RETURN items keep
    # their written order — so the values_list column order, and the captured
    # SQL, are stable across runs. A set here made the advanced-envelope SQL
    # non-deterministic.
    if return_clause.items is None:
        requested_vars = list(bindings.keys())
    else:
        requested_vars = list(
            dict.fromkeys(item.path.variable for item in return_clause.items if isinstance(item, ReturnItem))
        )

    # Partition into node and edge variables and build values_list columns.
    node_columns: list[tuple[str, str]] = []  # (var_name, orm_path)
    edge_columns: list[tuple[str, str]] = []  # (var_name, orm_path)

    for var in requested_vars:
        if var not in bindings:
            raise SearchExecutionError(f"Unknown variable '{var}' in RETURN.")
        binding = bindings[var]
        if binding["role"] == "node":
            orm_path = _orm_path_for_field(binding, "entity_id")
            node_columns.append((var, orm_path))
        elif binding["role"] == "edge":
            orm_path = _orm_path_for_field(binding, "entity_id")
            edge_columns.append((var, orm_path))

    # A graph-envelope RETURN — omitted ("the whole matched subgraph") OR bare
    # variables naming only nodes — should carry the connecting edges so the
    # subgraph is useful. Collect every hop's edge via the structural hop paths,
    # which catches ANONYMOUS edges (`-[]->`, `-[:T]->`) that carry no variable
    # and so never reach `bindings`. Collecting only bound (named) edges here
    # silently dropped the connecting edge of `MATCH (a)-[]->(b) RETURN a, b`
    # (and every anonymous hop of a bare-variable multi-hop RETURN) — the model
    # oracle flagged the missing edge. The `seen_edge_paths` de-dup preserves any
    # named edge already collected from the RETURN.
    if return_clause.items is None or not edge_columns:
        seen_edge_paths = {path for _, path in edge_columns}
        for hop_idx, hop in enumerate(_compute_hop_paths(pattern)):
            edge_path = hop["edge_path"]
            orm_path = f"{edge_path}__entity_id" if edge_path else "entity_id"
            if orm_path not in seen_edge_paths:
                edge_columns.append((f"_hop{hop_idx}_edge", orm_path))
                seen_edge_paths.add(orm_path)

    all_columns = node_columns + edge_columns
    if not all_columns:
        return {"nodes": [], "edges": [], "rows": []}

    orm_paths = [path for _, path in all_columns]
    rows = qs.values_list(*orm_paths, named=False)

    # Collect distinct PKs.
    node_pks: set[str] = set()
    edge_entity_ids: set[str] = set()
    node_count = len(node_columns)

    # The main query runs when `rows` is iterated, so a stored value a temporal cast cannot hold
    # (or a second lookup row appearing after the counting read) surfaces HERE.
    with _temporal_read_errors():
        for row in rows:
            for i, val in enumerate(row):
                if val is None:
                    continue
                pk = str(val)
                if i < node_count:
                    node_pks.add(pk)
                else:
                    edge_entity_ids.add(pk)

    # Bulk re-fetch under the same scope as the chain, so the envelope can never
    # re-hydrate an element the rows did not match (req-grid-traversal-exec-read-scope-6).
    entities = read_scope.refetch_nodes(scope, node_pks, db_alias=db_alias)
    edges = read_scope.refetch_edges(scope, edge_entity_ids, db_alias=db_alias)

    nodes_out = _serialize_entity_nodes(entities, layer, db_alias)
    edges_out = _serialize_edge_list(edges, layer, db_alias)

    return {"nodes": nodes_out, "edges": edges_out, "rows": []}


def _filter_predicate_for_bindings(
    predicate: Predicate | None,
    bindings: dict[str, dict[str, Any]],
) -> Predicate | None:
    """Return only the parts of a predicate tree whose variables exist in bindings.

    Comparisons referencing unknown variables are dropped. AND nodes are
    reconstructed from surviving children; if both children are dropped the
    AND itself is dropped. OR and NOT predicates with unknown variables are
    dropped entirely (conservative — avoids incorrect disjunction scoping).
    """
    if predicate is None:
        return None
    if isinstance(predicate, (Comparison, InComparison, IsNullComparison, ObservationComparison)):
        if predicate.field_path.variable in bindings:
            return predicate
        return None
    if isinstance(predicate, TemporalComparison):
        # Scoped by the BASE field's variable: the lookup variable is not a binding.
        if predicate.offset.base.variable in bindings:
            return predicate
        return None
    if isinstance(predicate, AndPred):
        left = _filter_predicate_for_bindings(predicate.left, bindings)
        right = _filter_predicate_for_bindings(predicate.right, bindings)
        if left is not None and right is not None:
            return AndPred(left, right)
        return left or right
    # OR / NOT with unknown variables: drop to avoid incorrect semantics.
    if isinstance(predicate, OrPred):
        left = _filter_predicate_for_bindings(predicate.left, bindings)
        right = _filter_predicate_for_bindings(predicate.right, bindings)
        if left is not None and right is not None:
            return OrPred(left, right)
        return None
    if isinstance(predicate, NotPred):
        inner = _filter_predicate_for_bindings(predicate.operand, bindings)
        if inner is not None:
            return NotPred(inner)
        return None
    if isinstance(predicate, ParamNullTest):
        # Unreachable by construction: `_fold_ast_param_predicates` removes every
        # input predicate at the chokepoint, before any dispatch. Named here as a
        # tripwire rather than left to the `return None` below, because THIS
        # function's fall-through is a silent drop — the exact accept-and-drop
        # shape GRY-ARCH-3 forbids. If this ever raises, the fold was bypassed.
        raise SearchExecutionError(
            "Internal: an input predicate ($param IS [NOT] NULL) reached predicate scoping "
            "unfolded. Every execution path must route through _fold_ast_param_predicates "
            "(req-grid-traversal-lang-param-null)."
        )
    return None


def _build_clause_queryset(
    mc: MatchClause,
    ast: GryphonAST,
    inputs: dict[str, Any],
    db_alias: str,
    *,
    scope: ReadScope,
) -> tuple[Any, PathPattern, dict[str, dict[str, Any]]]:
    """Build a filtered queryset for a single advanced MATCH clause.

    WHERE predicates are filtered to include only comparisons whose variables
    exist in this clause's bindings, allowing a shared WHERE to work across
    UNION multi-hop clauses with different variable sets.

    Returns (queryset, pattern, bindings).
    """
    if len(mc.patterns) != 1:
        raise SearchExecutionError("Advanced executor requires exactly one pattern per MATCH clause.")
    pattern = mc.patterns[0]
    if len(pattern.edges) == 0:
        raise SearchExecutionError("Advanced executor requires at least one edge in the MATCH pattern.")

    bindings = _build_var_bindings(pattern)

    # Filter WHERE predicate to only include comparisons on variables bound
    # in this clause. This allows UNION queries where each MATCH clause
    # declares different variables but shares a global WHERE.
    applicable_pred = _filter_predicate_for_bindings(
        ast.where_clause.predicate if ast.where_clause else None,
        bindings,
    )
    # Fold the WHERE into the chain queryset's single `.filter()` (not a separate
    # one) so a far-node predicate reuses the structural join instead of spawning
    # a duplicate — see `_build_chain_queryset`.
    qs = _build_chain_queryset(pattern, db_alias, inputs, scope=scope, predicate=applicable_pred, bindings=bindings)

    for nec in ast.not_exists_clauses:
        qs = _apply_not_exists(qs, nec, bindings, inputs, db_alias, scope=scope)

    return qs, pattern, bindings


def _execute_advanced(
    ast: GryphonAST,
    inputs: dict[str, Any],
    *,
    db_alias: str,
    layer: SubgraphLayer = "full",
    scope: ReadScope,
) -> dict[str, Any]:
    """Route through the v2 aggregation/anti-join/multi-hop path.

    Supports multiple MATCH clauses with UNION semantics in graph envelope
    mode. Row projection (field paths / aggregates) requires a single clause.
    """
    is_envelope = _is_graph_envelope_return(ast.return_clause)

    # Row projection mode requires a single MATCH clause (bindings are clause-specific).
    if not is_envelope and len(ast.match_clauses) != 1:
        raise SearchExecutionError(
            "Row projection with field paths or aggregates requires exactly one "
            "top-level MATCH clause in the advanced executor."
        )

    # --- Graph envelope with UNION across multiple MATCH clauses ---
    if is_envelope:
        all_node_pks: set[str] = set()
        all_edge_entity_ids: set[str] = set()

        for mc in ast.match_clauses:
            qs, pattern, bindings = _build_clause_queryset(mc, ast, inputs, db_alias, scope=scope)
            envelope = _collect_graph_envelope(
                qs,
                pattern,
                ast.return_clause,
                bindings,
                layer="lite",
                db_alias=db_alias,
                scope=scope,
            )
            # Collect PKs from the lite-layer results for dedup before final serialize.
            for n in envelope["nodes"]:
                all_node_pks.add(str(n["entity_id"]))
            for e in envelope["edges"]:
                all_edge_entity_ids.add(str(e["entity_id"]))

        # Bulk-fetch and serialize at the requested layer, under the query's scope.
        entities = read_scope.refetch_nodes(scope, all_node_pks, db_alias=db_alias)
        edges = read_scope.refetch_edges(scope, all_edge_entity_ids, db_alias=db_alias)

        nodes_out = _serialize_entity_nodes(entities, layer, db_alias)
        edges_out = _serialize_edge_list(edges, layer, db_alias)

        result: dict[str, Any] = {"nodes": nodes_out, "edges": edges_out, "rows": []}

        has_unanchored_multihop = (
            any(len(mc.patterns[0].edges) > 1 for mc in ast.match_clauses if len(mc.patterns) == 1)
            and ast.where_clause is None
        )
        if has_unanchored_multihop:
            result["warnings"] = {
                "multi_hop_no_anchor": (
                    "Multi-hop MATCH has no WHERE anchor; this may scan the full graph. "
                    "Add a WHERE predicate or a LIMIT for better performance."
                )
            }
        return result

    # --- Single-clause row projection / aggregation ---
    mc = ast.match_clauses[0]
    qs, pattern, bindings = _build_clause_queryset(mc, ast, inputs, db_alias, scope=scope)

    rows = _compute_rows(qs, ast.return_clause, bindings, order_by=ast.order_by, limit=ast.limit)

    envelope: dict[str, Any] = {"nodes": [], "edges": [], "rows": rows}

    if len(pattern.edges) > 1 and ast.where_clause is None:
        envelope["warnings"] = {
            "multi_hop_no_anchor": (
                "Multi-hop MATCH has no WHERE anchor; this may scan the full graph. "
                "Add a WHERE predicate or a LIMIT for better performance."
            )
        }

    return envelope


def _resolve_order_cols(
    order_by: Any,
    key_to_internal: dict[str, str],
    default_internals: list[str],
) -> list[str]:
    """Translate an ORDER BY clause into Django `.order_by()` column args.

    TAP-IMPLEMENTS: req-grid-gryphon-order-by@c25a50797b87/85313af36f80 (derivation) — ORDER BY
        columns (including aggregated ones) resolve here.

    Each ORDER BY term names a RETURN output by key; it is mapped to that
    output's internal annotation alias, with a `-` prefix for `DESC`. Any
    group-by columns the user did not name are appended as ascending
    tiebreakers, so output order (and the captured SQL) is fully deterministic
    even when the named keys have ties. With no ORDER BY, the group-by columns
    alone are the order — identical to the executor's prior behavior.

    .. tap:capability:: Gryphon ORDER BY and LIMIT
       :id: cap-grid-gryphon-order-by-limit
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:order_by_limit-count-scoreboard-capped-with-limit-highest-degree-hub-only
       :limitations: Envelope ORDER BY / LIMIT is supported for a single labelled type-scan only; other envelope dispatches keep the rejection.

       ORDER BY orders row-projection results by RETURN outputs (ascending or
       ``DESC``, multi-key, deterministic tiebreak); LIMIT caps the row count.
       A labelled type-scan returning a graph envelope additionally accepts
       ``ORDER BY <var>.<field-path>`` and ``LIMIT n`` — the "latest emission
       of kind X" panel shape compiles to a single ``SELECT ... ORDER BY ...
       LIMIT 1`` rather than a Python-side sort.

       Example::

          MATCH (h)-[:PG_LINKS__grid_fixtures]->(n)
          RETURN h.entity_id AS source_id, COUNT(n) AS out_degree
          ORDER BY out_degree DESC LIMIT 1
    """
    if order_by is None:
        return list(default_internals)
    cols: list[str] = []
    used: set[str] = set()
    for ob in order_by.items:
        # Multi-step paths are the envelope-mode surface
        # (req-grid-gryphon-order-by-envelope); aggregation queries are
        # row-projection and continue to require a RETURN-alias key.
        if ob.path.steps:
            raise SearchExecutionError(
                f"ORDER BY field-path form '{_format_field_path(ob.path)}' is "
                f"supported in envelope-mode RETURN only in v0 (per "
                f"req-grid-gryphon-order-by-envelope). Aggregation queries are "
                f"row-projection; name a RETURN alias instead — e.g. ORDER BY "
                f"{ob.key}."
            )
        if ob.key not in key_to_internal:
            raise SearchExecutionError(f"ORDER BY references '{ob.key}', which is not a RETURN output of this query.")
        internal = key_to_internal[ob.key]
        used.add(internal)
        cols.append(f"-{internal}" if ob.descending else internal)
    for g in default_internals:
        if g not in used:
            cols.append(g)
    return cols


@dataclass(frozen=True)
class MaterializationPlan:
    """A resolved plan handed by a Layer-A shape builder to the shared row backend.

    Every field is already resolved to concrete ORM expressions / columns by the
    shape-specific builder (type-scan, edge-chain, OPTIONAL MATCH), so
    :func:`materialize_rows` never inspects pattern shape, resolves a field path,
    or reads a variable binding. This is the contract that lets one backend serve
    every shape (`req-grid-traversal-exec-row-materialization`); a looser
    ``(queryset, bindings)`` pair is insufficient because OPTIONAL MATCH's
    zero-preserving ``Count(edge_path, filter=opt_q)`` and each shape's path
    prefix are local state that only the builder can resolve.
    """

    queryset: Any
    # internal_alias -> ORM expression, annotated *before* `.values()` (group-by
    # F-aliases plus any aggregate source aliases).
    pre_annotations: dict[str, Any]
    # (internal_alias, user_alias) in RETURN order — the projected / group-by columns.
    group_pairs: tuple[tuple[str, str], ...]
    # agg_internal_alias -> aggregate expression (e.g. ``Count(...)``), annotated
    # *after* `.values()` so it aggregates over the group.
    aggregate_annotations: dict[str, Any]
    # (agg_internal_alias, user_alias) in RETURN order.
    aggregate_pairs: tuple[tuple[str, str], ...]
    # Fully-resolved `.order_by()` column args (incl. shape-specific tiebreakers).
    # Empty => do not reorder (keep the queryset's inherited ordering).
    order_cols: tuple[Any, ...]
    # LIMIT AST node (carries `.count`) or None.
    limit: Any = None
    # DISTINCT flag. Always False until `req-grid-gryphon-distinct` lands; the
    # backend is the single structural home for the DISTINCT rules. Until the
    # `.values().distinct()` application is wired, `materialize_rows` fails closed
    # on a set flag (reject, never silently no-op) rather than accepting it.
    distinct: bool = False
    # agg_internal_alias -> callable applied to that aggregate's value after the
    # query runs. MIN / MAX over a date-time or date field use it to return the
    # stored ISO-8601 string so the rows envelope stays primitives-only
    # (req-grid-gryphon-minmax-6). Empty for COUNT-only plans.
    aggregate_postprocess: dict[str, Callable[[Any], Any]] = dc_field(default_factory=dict)


def _rows_from_values(
    raw_rows: Any,
    group_pairs: tuple[tuple[str, str], ...],
    aggregate_pairs: tuple[tuple[str, str], ...],
    aggregate_postprocess: dict[str, Callable[[Any], Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build row dicts from `.values()` output — the one uuid-stringify site.

    Projected (group) column values are stringified when they are UUIDs
    (``hasattr(val, "hex")``); aggregate values pass through unchanged. Row-dict
    key order is the RETURN order within each kind: every group key, then every
    aggregate. Output keys are unique by the
    time a plan reaches here: the parser refuses a RETURN whose items share one
    (`req-grid-traversal-exec-row-materialization-15`), so no assignment below
    overwrites another column.
    """
    post = aggregate_postprocess or {}
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        row: dict[str, Any] = {}
        for internal, user in group_pairs:
            val = raw.get(internal)
            row[user] = str(val) if hasattr(val, "hex") else val
        for internal, user in aggregate_pairs:
            val = raw.get(internal)
            fmt = post.get(internal)
            row[user] = fmt(val) if fmt is not None and val is not None else val
        rows.append(row)
    return rows


def _stored_value_error() -> SearchExecutionError:
    """A stored value the declared type cannot hold, surfaced as a refusal and not a 500.

    MIN / MAX cast a text column or JSON sub-key to its declared type; the write path
    does not enforce ``format: date-time`` and accepts ``7.0`` for an ``integer``, so a
    stored ``""`` / ``"n/a"`` / ``7.0`` can fail the cast inside Postgres. The message is
    constant on purpose: the driver's text can quote the stored value or name schema
    objects, so it stays on ``__cause__`` (server-side) and never reaches the caller.
    """
    return SearchExecutionError(
        "A stored value could not be compared as its declared type (MIN / MAX cast the field to "
        "integer, number, date-time or date). Fix or remove the malformed stored value."
    )


def _has_extremum(plan: MaterializationPlan) -> bool:
    """True when the plan carries a MIN / MAX aggregate (the only casts that can fail on stored data)."""
    from django.db.models import Max, Min

    return any(isinstance(agg, (Min, Max)) for agg in plan.aggregate_annotations.values())


# ---------------------------------------------------------------------------
# Temporal offset comparison (req-grid-traversal-lang-temporal-offset)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _LookupSource:
    """One resolved ``LOOKUP``: the scoped, filtered relation and the typed expressions it serves.

    ``relation`` is the SAME queryset object the counting read and the embedded scalar
    subquery are both built from, so the two cannot drift (`...-temporal-offset-25`).
    """

    clause: LookupClause
    model_cls: type
    relation: Any


@dataclass(frozen=True)
class _TemporalContext:
    """Per-execution state a temporal leaf needs: the clock and the resolved lookups.

    Set in a context variable for the duration of one execution (the same mechanism the
    SQL-capture stage label uses), so no inputs dict is polluted and no walker signature
    grows a hidden parameter. ``now`` is read once.
    """

    now: datetime
    lookups: dict[str, _LookupSource]
    # The counting read, deferred so it runs INSIDE the dispatch stage that lowers the first temporal leaf
    # (see `_temporal_to_q`) and its statements carry that stage's existing label.
    run_checks: Callable[[], None] = lambda: None


_TEMPORAL_CTX: ContextVar[_TemporalContext | None] = ContextVar("gryphon_temporal_ctx", default=None)

# Postgres data errors a temporal cast or shift can raise: 22P02 invalid text representation (a bad cast),
# 22007 invalid datetime format, 22008 datetime field overflow, 22003 numeric value out of range.
_TEMPORAL_DATA_SQLSTATES = frozenset({"22P02", "22007", "22008", "22003"})

_TEMPORAL_ACCEPTED = "date-time (a string with format date-time)"
_HOURS_ACCEPTED = "integer"


def _temporal_leaves(predicate: Any) -> list[TemporalComparison]:
    """Every temporal leaf in a predicate tree (empty for ``None``)."""
    if predicate is None:
        return []
    if isinstance(predicate, TemporalComparison):
        return [predicate]
    if isinstance(predicate, (AndPred, OrPred)):
        return _temporal_leaves(predicate.left) + _temporal_leaves(predicate.right)
    if isinstance(predicate, NotPred):
        return _temporal_leaves(predicate.operand)
    return []


def _temporal_stored_value_error() -> SearchExecutionError:
    """A stored value the temporal cast cannot hold, or a result outside the timestamp range.

    Constant on purpose, like :func:`_stored_value_error`: the driver text can quote a stored
    value, so it stays on ``__cause__`` and never reaches the caller.
    """
    return SearchExecutionError(
        "A stored value could not be used in a temporal offset comparison, or the offset moved a date-time "
        "outside the supported range (the date-time and hours fields are cast to their declared types and "
        "the shifted result must be a valid timestamp). Check the stored values and the size of the offset."
    )


def _temporal_cardinality_error() -> SearchExecutionError:
    return SearchExecutionError(
        "A LOOKUP matched more than one row when the query ran (a row appeared after the lookup "
        "was checked). A lookup must select exactly one row; narrow its properties."
    )


def _mapped_read_error(plan: MaterializationPlan | None, exc: Exception) -> SearchExecutionError | None:
    """Map a database error from a Gryphon read to a refusal, or ``None`` to re-raise it.

    A stored value the declared type cannot hold fails MIN / MAX or a temporal cast inside
    Postgres (``DataError``); a second lookup row appearing after the counting read raises
    sqlstate 21000 (``CardinalityViolation``, wrapped by Django as ``ProgrammingError``).
    Anything else is not this module's to reinterpret.
    """
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, ProgrammingError):
        if _TEMPORAL_CTX.get() is not None and getattr(cause, "sqlstate", None) == "21000":
            return _temporal_cardinality_error()
        return None
    if isinstance(exc, DataError):
        # Only the data errors a temporal cast or shift can raise are blamed on the temporal leaf; any
        # other DataError (for example an invalid regex, 2201B) is not this feature's to relabel.
        if _TEMPORAL_CTX.get() is not None and getattr(cause, "sqlstate", None) in _TEMPORAL_DATA_SQLSTATES:
            return _temporal_stored_value_error()
        if plan is not None and _has_extremum(plan):
            return _stored_value_error()
    return None


@contextmanager
def _temporal_read_errors() -> Iterator[None]:
    """Map the temporal database errors raised inside the block (envelope path and lookup reads)."""
    try:
        yield
    except (DataError, ProgrammingError) as exc:
        mapped = _mapped_read_error(None, exc)
        if mapped is None:
            raise
        raise mapped from exc


def _require_aware(value: datetime, what: str) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise SearchExecutionError(
            f"{what} is a naive date-time. A temporal comparison needs an instant that carries a UTC offset "
            "(e.g. 2026-01-02T00:00:00Z); Gryphon does not guess a time zone."
        )
    return value


def _validate_temporal_shape(ast: GryphonAST, temporal: list[TemporalComparison]) -> None:
    """Refuse every query shape a temporal leaf cannot be applied to (GRY-ARCH-3).

    v0 applies the leaf on exactly one shape: ONE `MATCH` clause with ONE directed single-hop
    pattern, whatever RETURN form the one-hop machinery supports. Every other shape is refused
    here, ABOVE the dispatch fork, so no walker on a path that does not know the leaf can drop
    it silently (`req-grid-traversal-lang-temporal-offset-16/-23/-24`).
    """

    def refuse(what: str) -> SearchExecutionError:
        return SearchExecutionError(
            f"A temporal offset comparison is not supported with {what}. v0 applies it to ONE single-hop "
            "pattern in ONE MATCH clause, e.g. MATCH (a:x)-[:E]->(b:y) WHERE b.data.opened_at + hours(12) "
            "< now() (req-grid-traversal-lang-temporal-offset)."
        )

    if len(ast.match_clauses) != 1:
        raise refuse("more than one MATCH clause")
    if ast.optional_match_clauses:
        raise refuse("OPTIONAL MATCH")
    if ast.not_exists_clauses:
        raise refuse("NOT EXISTS")
    patterns = ast.match_clauses[0].patterns
    if len(patterns) != 1:
        raise refuse("more than one pattern in the MATCH clause")
    pattern = patterns[0]
    if not pattern.edges:
        raise refuse("a node-only scan")
    if len(pattern.edges) != 1:
        raise refuse("a multi-hop pattern")
    edge = pattern.edges[0]
    if edge.direction == "any":
        raise refuse("an undirected hop")
    if edge.min_hops != 1 or edge.max_hops != 1:
        raise refuse("a variable-length hop")

    # The leaf's base must be a NAMED node of this pattern. `_filter_predicate_for_bindings` scopes a
    # WHERE to the variables a clause binds and drops a leaf whose variable it does not (right for a
    # multi-MATCH union, a silent drop for ONE MATCH), and an unnamed labelled node binds nothing.
    named = {node.variable for node in pattern.nodes if node.variable}
    for leaf in temporal:
        base_var = leaf.offset.base.variable
        if base_var not in named:
            raise SearchExecutionError(
                f"A temporal comparison reads '{base_var}', which is not a named node variable of the MATCH "
                f"pattern (bound: {', '.join(sorted(named)) or 'none'}). Name the node and use that variable, "
                "e.g. MATCH (r:x)-[:E]->(t:y) WHERE t.data.opened_at + hours(12) < now() "
                "(req-grid-traversal-lang-temporal-offset)."
            )

    # ORDER BY / LIMIT follow what the one-hop path already allows: an aggregate RETURN routes to the
    # advanced path, which orders and limits; an envelope or plain projection refuses them. Say so here,
    # before any lookup runs.
    has_aggregate = any(isinstance(item, AggregateReturnItem) for item in (ast.return_clause.items or ()))
    if (ast.order_by is not None or ast.limit is not None) and not has_aggregate:
        raise refuse("ORDER BY / LIMIT without an aggregate RETURN")


def _prepare_temporal(
    ast: GryphonAST,
    inputs: dict[str, Any],
    *,
    db_alias: str,
    scope: ReadScope,
    clock: Callable[[], datetime],
) -> _TemporalContext | None:
    """Validate a temporal query, read the clock once and resolve every ``LOOKUP``; ``None`` if there is none.

    Runs after parameter folding (so a lookup whose only use folded away is seen as unused) and
    after the dispatch shape is validated, and BEFORE the main query: each lookup is checked by
    a counting read built from the very relation the main query embeds as a scalar subquery.
    Zero rows, more than one, or a null selected field raise, because a scalar subquery would
    yield a silent NULL for none and a null offset lowered to FALSE becomes TRUE under NOT
    (`...-temporal-offset-3/-10/-25`).
    """
    from tap_grid.registry import get_model_class

    temporal = _temporal_leaves(ast.where_clause.predicate if ast.where_clause else None)
    for nec in ast.not_exists_clauses:
        # A leaf inside NOT EXISTS must reach the shape check (which refuses NOT EXISTS), not lowering.
        if nec.where_clause is not None:
            temporal += _temporal_leaves(nec.where_clause.predicate)
    if not temporal:
        if ast.lookup_clauses:
            raise SearchExecutionError(
                f"LOOKUP variable '{ast.lookup_clauses[0].variable}' is not used by any temporal comparison "
                "(its only use was removed by an input-null predicate). An unused LOOKUP would silently "
                "select nothing; remove it or keep the comparison it serves."
            )
        return None
    _validate_temporal_shape(ast, temporal)

    used_by_var: dict[str, list[FieldPath]] = {}
    for leaf in temporal:
        if isinstance(leaf.offset.hours, FieldPath):
            used_by_var.setdefault(leaf.offset.hours.variable, []).append(leaf.offset.hours)
    for lc in ast.lookup_clauses:
        if lc.variable not in used_by_var:
            raise SearchExecutionError(
                f"LOOKUP variable '{lc.variable}' is not used by any temporal comparison (its only use was "
                "removed by an input-null predicate). An unused LOOKUP would silently select nothing."
            )

    tick = clock()
    if not isinstance(tick, datetime):
        raise SearchExecutionError(
            f"The query clock returned {type(tick).__name__}, not a date-time. A clock must return an aware datetime."
        )
    now = _require_aware(tick, "The query clock")
    lookups: dict[str, _LookupSource] = {}
    for lc in ast.lookup_clauses:
        try:
            model_cls = get_model_class(lc.label)
        except KeyError:
            raise SearchExecutionError(f"LOOKUP {lc.variable}: unknown entity type '{lc.label}'.") from None
        for key, raw in lc.props.items():
            if _resolve_value(raw, inputs) is None:
                raise SearchExecutionError(
                    f"LOOKUP {lc.variable} = (:{lc.label} ...): property '{key}' is null. A null key would match "
                    "nothing and silently turn the deadline test into 'everything' under NOT; supply a value."
                )
        node = NodePattern(variable=lc.variable, label=lc.label, inline_props=lc.props)
        resolve_path, declared = _model_path_helpers(model_cls)
        relation = read_scope.node_relation(scope, model_cls, db_alias=db_alias).filter(
            **_node_inline_prop_filters(node, inputs, resolve_path, declared)
        )
        lookups[lc.variable] = _LookupSource(clause=lc, model_cls=model_cls, relation=relation)

    done = False

    def run_checks() -> None:
        """The counting read: each lookup must select exactly one row with a non-null field.

        Runs once, at the first lowering of a temporal leaf, inside whichever dispatch stage is lowering. It deliberately carries NO stage label
        of its own: a new `gryphon_stage` literal would change the executor's stage inventory, which the
        Gridkin stage-coverage tripwire pins, and a statement with no label is itself refused there; the
        label only names statements in captured SQL snapshots.
        """
        nonlocal done
        if done:
            return
        done = True
        for var, paths in used_by_var.items():
            source = lookups[var]
            exprs = {f"_lk{i}": _lookup_value_expr(source, path) for i, path in enumerate(dict.fromkeys(paths))}
            token = _TEMPORAL_CTX.set(ctx)
            try:
                with _temporal_read_errors():
                    rows = list(source.relation.annotate(**exprs).values_list(*exprs.keys())[:2])
            finally:
                _TEMPORAL_CTX.reset(token)
            keys = ", ".join(f"{k}={_resolve_value(v, inputs)!r}" for k, v in source.clause.props.items())
            where = f"LOOKUP {var} = (:{source.clause.label} {{{keys}}})"
            if not rows:
                raise SearchExecutionError(f"{where} matched no row. A lookup must select exactly one row.")
            if len(rows) > 1:
                raise SearchExecutionError(
                    f"{where} matched more than one row. A lookup must select exactly one row; narrow its properties."
                )
            if any(value is None for value in rows[0]):
                raise SearchExecutionError(
                    f"{where} selected a row whose hours field is null. A null offset is refused, not treated "
                    "as zero or as no match."
                )

    ctx = _TemporalContext(now=now, lookups=lookups, run_checks=run_checks)
    return ctx


def _model_path_helpers(
    model_cls: type,
) -> tuple[Callable[[FieldPath], str], Callable[[FieldPath], set[str] | None]]:
    """The type-scan path resolver and declared-type lookup for one model (typed, not lambdas)."""

    def resolve_path(fp: FieldPath) -> str:
        return _typescan_orm_path(fp, model_cls)

    def declared(fp: FieldPath) -> set[str] | None:
        return _declared_data_types(model_cls, fp)

    return resolve_path, declared


def _lookup_value_expr(source: _LookupSource, path: FieldPath) -> Any:
    """The typed (integer) expression for one lookup field, over the lookup model."""
    resolve_path, _declared = _model_path_helpers(source.model_cls)

    def resolve(_binding: dict[str, Any], fp: FieldPath) -> str:
        return resolve_path(fp)

    expr, _kind = _typed_data_lane_source(
        f"hours({_format_field_path(path)})",
        "hours() reads",
        "hours(p.data.<field>) on LOOKUP p = (:<type> {...})",
        f"hours() takes only an {_HOURS_ACCEPTED} field",
        _HOURS_ACCEPTED,
        frozenset({"integer"}),
        {"role": "node", "label": source.clause.label},
        path,
        resolve,
    )
    return expr


def _temporal_to_q(leaf: TemporalComparison, bindings: dict[str, dict[str, Any]], inputs: dict[str, Any]) -> Any:
    """Lower a temporal leaf to a ``Q``: the comparison conjoined with a not-null guard on the base.

    TAP-IMPLEMENTS: req-grid-traversal-lang-temporal-offset@7531c8606d14/46caab7a343b (derivation) — the offset comparison
        lowers here: base shifted by whole hours, compared with the clock or a supplied instant.

    Rung 1: ``F``/``Cast`` of the base, plus-or-minus an ``ExpressionWrapper`` of the integer
    hours times ``Value(timedelta(hours=1))`` (Django has no integer-times-duration rule without
    the wrapper), compared through Django's own ``LessThan`` family and composed through ``Q``.
    The guard is ``IsNull(base_expr, False)`` on the CAST expression itself: a conditional
    expression gets no null guard from Django, and Django's key-path null test asks whether the key
    EXISTS, so a key holding JSON ``null`` would pass a guard placed on the key path; the cast
    (``->>``) turns that JSON null into SQL NULL, which is what the guard tests. Without the guard ``NOT`` of
    a null-based row would be UNKNOWN and dropped, which disagrees with every sibling comparison.
    """
    from django.db.models import DateTimeField, DurationField, ExpressionWrapper, Q, Subquery, Value
    from django.db.models.lookups import GreaterThan, GreaterThanOrEqual, IsNull, LessThan, LessThanOrEqual

    ctx = _TEMPORAL_CTX.get()
    if ctx is None:
        raise SearchExecutionError("Internal: a temporal comparison reached lowering without an execution context.")
    # The counting read runs at the first lowering of a temporal leaf: the queryset is lazy, so this precedes
    # the main query on every route, inside whichever existing dispatch stage is lowering (no new stage label).
    ctx.run_checks()

    base_path = leaf.offset.base
    binding = bindings.get(base_path.variable)
    if binding is None:
        raise SearchExecutionError(f"Unknown variable '{base_path.variable}' in WHERE predicate.")
    base_expr, _ = _typed_data_lane_source(
        f"{_format_field_path(base_path)} + hours(...)",
        "a temporal offset shifts",
        "t.data.<field> + hours(...) on (t:<type>)",
        f"A temporal offset takes only a {_TEMPORAL_ACCEPTED} base",
        _TEMPORAL_ACCEPTED,
        frozenset({"date-time"}),
        binding,
        base_path,
    )

    hours = leaf.offset.hours
    one_hour = Value(timedelta(hours=1), output_field=DurationField())
    if isinstance(hours, FieldPath):
        source = ctx.lookups[hours.variable]
        field_expr = _lookup_value_expr(source, hours)
        sub = source.relation.annotate(_lk=field_expr).values("_lk")
        offset: Any = ExpressionWrapper(Subquery(sub) * one_hour, output_field=DurationField())
    else:
        count = _resolve_value(hours, inputs)
        if count is None:
            raise SearchExecutionError(
                "hours(...) received a null value. A null offset is refused, not treated as zero."
            )
        if isinstance(count, bool) or not isinstance(count, int):
            raise SearchExecutionError(
                f"hours(...) takes a whole number; got {type(count).__name__} ({count!r}). Gryphon does not coerce."
            )
        try:
            offset = Value(timedelta(hours=count), output_field=DurationField())
        except OverflowError:
            raise SearchExecutionError(f"hours({count}) is outside the range an offset can hold.") from None

    operand = leaf.operand
    if isinstance(operand, NowRef):
        instant = ctx.now
    else:
        raw = _resolve_value(operand, inputs)
        if raw is None:
            raise SearchExecutionError(
                f"Input '{operand.name}' is null. A null instant is refused: a comparison with NULL would turn "
                "into 'everything' under NOT. Supply an ISO-8601 date-time with a UTC offset."
            )
        if isinstance(raw, datetime):
            instant = raw
        elif isinstance(raw, str):
            try:
                instant = datetime.fromisoformat(raw)
            except ValueError:
                raise SearchExecutionError(
                    f"Input '{operand.name}' ({raw!r}) is not an ISO-8601 date-time. Gryphon does not coerce."
                ) from None
        else:
            raise SearchExecutionError(
                f"Input '{operand.name}' must be an ISO-8601 date-time string; got {type(raw).__name__}."
            )
        instant = _require_aware(instant, f"Input '{operand.name}'")

    shifted = base_expr + offset if leaf.offset.sign == "+" else base_expr - offset
    lookup_cls = {"<": LessThan, "<=": LessThanOrEqual, ">": GreaterThan, ">=": GreaterThanOrEqual}[leaf.op]
    comparison = lookup_cls(shifted, Value(instant, output_field=DateTimeField()))
    return Q(comparison) & Q(IsNull(base_expr, False))


def _json_null_collapsed(annotations: dict[str, Any], group_internals: list[str], qs: Any) -> dict[str, Any]:
    """Make a JSON group key treat a stored JSON ``null`` and an absent key as one group.

    Specified by ``req-grid-gryphon-nodeonly-agg-9`` (the rule holds on every aggregate path).

    Grouping by a JSON sub-key (``a.data.tags.k``) groups on the extracted JSON value. A key
    stored as JSON ``null`` is the jsonb value ``null``; an absent key is SQL ``NULL``. They are
    different values to ``GROUP BY`` but both read as ``null`` in a row, so a table showed two
    look-alike rows. Only a group column whose value is JSON (the extracted sub-key of a JSON
    column) is rewritten, to ``NULLIF(value, 'null'::jsonb)``; every other group column is
    untouched, so non-JSON keys keep their type and their grouping.
    """
    from django.db.models import F, JSONField, Value
    from django.db.models.functions import Cast, NullIf

    json_null = Cast(Value("null"), output_field=JSONField())
    out = dict(annotations)
    for internal in group_internals:
        expr = out.get(internal)
        if not isinstance(expr, F):
            continue
        try:
            resolved = expr.resolve_expression(qs.query, allow_joins=True)
        except Exception:  # noqa: BLE001 - an unresolvable group key is reported by the query itself
            continue
        if isinstance(getattr(resolved, "output_field", None), JSONField):
            out[internal] = NullIf(expr, json_null)
    return out


def materialize_rows(plan: MaterializationPlan) -> list[dict[str, Any]]:
    """The shared Layer-B row backend: a resolved plan -> the ``rows`` list.

    TAP-IMPLEMENTS: req-grid-traversal-exec-row-materialization@bfa115ead1de/7c14471245c6 (derivation) —
        the requirement exists to forbid per-dispatch row tails; this function is the one
        backend every shape reaches, so a fifth row tail is a defect by construction.

    Shape-agnostic. It applies the plan's pre-resolved annotations, projects
    through ``.values()``, applies aggregates, ordering, and LIMIT, and builds the
    row dicts — reached identically by the type-scan, edge-chain, and OPTIONAL
    MATCH shapes. Collapsing the four former per-shape row tails here makes the
    "a path silently drops a row-flag" and "a per-tail ordering divergence" bug
    classes inexpressible (`req-grid-traversal-exec-row-materialization`,
    `GRY-ARCH-4`).
    """
    # req-grid-traversal-exec-row-materialization-14: DISTINCT over aggregate
    # returns is rejected here — the single structural home across every shape
    # (incl. OPTIONAL MATCH, whose plan always carries a Count).
    if plan.distinct and plan.aggregate_annotations:
        raise SearchExecutionError(
            "DISTINCT is not supported over aggregate returns; remove DISTINCT or the aggregate."
        )
    # Fail closed on the dormant flag. `plan.distinct` is always False today — no
    # Layer-A builder sets it and `ReturnClause` has no `distinct` field — but the
    # `.values().distinct()` application (and its ordering-clear) is not wired yet.
    # So a non-aggregate `plan.distinct=True` MUST reject rather than silently
    # return non-deduplicated rows: a silent no-op is the exact class this backend
    # exists to make impossible (`GRY-ARCH-3`). `req-grid-gryphon-distinct` replaces
    # this branch with the real `.values().distinct()`. Laying the edge now
    # (`GRY-SEC-4`) means a premature flag can never no-op.
    if plan.distinct:
        raise SearchExecutionError("DISTINCT is not implemented yet (req-grid-gryphon-distinct).")

    qs = plan.queryset
    pre_annotations = plan.pre_annotations
    if plan.aggregate_annotations and plan.group_pairs:
        pre_annotations = _json_null_collapsed(pre_annotations, [internal for internal, _ in plan.group_pairs], qs)
    if pre_annotations:
        qs = qs.annotate(**pre_annotations)

    group_internals = [internal for internal, _ in plan.group_pairs]
    if plan.aggregate_annotations and not group_internals:
        # An all-aggregate RETURN has no group key, so the whole match set is ONE
        # group and the answer is exactly one row (req-grid-gryphon-minmax-3). It must
        # go through `.aggregate()`: `.values()` with no columns means "every model
        # column", which grouped per row and returned one row per match (a COUNT of
        # 1 each) -- a wrong answer, not a missing feature. SQL aggregate semantics
        # also hold for an empty match set: COUNT is 0 and MIN / MAX are NULL.
        if plan.limit is not None and plan.limit.count == 0:
            return []
        try:
            totals = qs.order_by().aggregate(**plan.aggregate_annotations)
        except (DataError, ProgrammingError) as exc:
            mapped = _mapped_read_error(plan, exc)
            if mapped is None:
                raise
            raise mapped from exc
        return _rows_from_values([totals], plan.group_pairs, plan.aggregate_pairs, plan.aggregate_postprocess)
    qs = qs.values(*group_internals)
    if plan.aggregate_annotations:
        qs = qs.annotate(**plan.aggregate_annotations)
    if plan.order_cols:
        qs = qs.order_by(*plan.order_cols)
    if plan.limit is not None:
        qs = qs[: plan.limit.count]

    try:
        raw_rows = list(qs)
    except (DataError, ProgrammingError) as exc:
        mapped = _mapped_read_error(plan, exc)
        if mapped is None:
            raise
        raise mapped from exc
    return _rows_from_values(raw_rows, plan.group_pairs, plan.aggregate_pairs, plan.aggregate_postprocess)


_EXTREMUM_ACCEPTED = "integer, number, date-time (a string with format date-time) and date (a string with format date)"


def _format_temporal(value: Any) -> str:
    """Render a MIN / MAX date or date-time result as its ISO-8601 string.

    A date-time is normalised to UTC with a ``Z`` suffix (a naive value is read
    as UTC, which is what the ORM returns under ``USE_TZ``); a date is its
    ``YYYY-MM-DD`` form. Keeps the rows envelope primitives-only
    (``req-grid-gryphon-minmax-6``).
    """
    from datetime import UTC, datetime

    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return str(value.astimezone(UTC).isoformat()).replace("+00:00", "Z")
    return str(value.isoformat())


def _typed_data_lane_source(
    subject: str,
    usage: str,
    example: str,
    only: str,
    accepted: str,
    kinds: frozenset[str],
    binding: dict[str, Any],
    arg: FieldPath,
    resolve: Callable[[dict[str, Any], FieldPath], str] | None = None,
) -> tuple[Any, str]:
    """Resolve a typed data-lane field to an ORM expression cast to its declared type.

    The one derivation of "what is this field's declared scalar type and how is it read as
    that type", shared by MIN / MAX (``_extremum_aggregate``) and the temporal offset
    (``_temporal_to_q``). Returns ``(expression, kind)`` where ``kind`` is ``integer``,
    ``number``, ``date-time`` or ``date``. A JSON sub-key (``->>`` text) or a text column is
    cast to the declared type unless the stored column already has it, so it never compares as
    text. ``kinds`` narrows what the caller accepts. Anything undeclared, open, a spine field
    or an edge field is rejected, naming ``accepted``.
    """
    from django.db import models as dj_models
    from django.db.models import F
    from django.db.models.fields.json import KeyTextTransform, KeyTransform
    from django.db.models.functions import Cast

    from tap_grid.registry import get_model_class

    rendered = _format_field_path(arg)
    steps = arg.steps
    if (
        binding.get("role") != "node"
        or not binding.get("label")
        or not steps
        or not isinstance(steps[0], DotStep)
        or steps[0].name != _DATA_LANE_PREFIX
    ):
        raise SearchExecutionError(
            f"{subject} is not supported: {usage} a typed data-lane field of a labelled "
            f"node, e.g. {example}. Accepted types: {accepted}."
        )
    model_cls = get_model_class(binding["label"])
    leaf = _data_lane_leaf_schema(model_cls, arg)
    declared = _schema_type_set(leaf) if leaf is not None else None
    scalar = (declared or set()) - {"null"}
    if leaf is None or not scalar:
        raise SearchExecutionError(
            f"{subject} is not supported: {rendered} has no declared scalar type "
            f"(an undeclared field, or an open or opaque blob). Accepted types: {accepted}."
        )
    shown = ", ".join(sorted(scalar))
    fmt = leaf.get("format")
    if scalar <= {"integer"}:
        target: Any = dj_models.BigIntegerField()
        kind = "integer"
    elif scalar <= {"integer", "number"}:
        target = dj_models.FloatField()
        kind = "number"
    elif scalar == {"string"} and fmt == "date-time":
        target = dj_models.DateTimeField()
        kind = "date-time"
    elif scalar == {"string"} and fmt == "date":
        target = dj_models.DateField()
        kind = "date"
    else:
        kind = ""
    if kind not in kinds:
        raise SearchExecutionError(
            f"{subject} is not supported: {rendered} is declared {{{shown}}}"
            f"{' (format ' + str(fmt) + ')' if fmt else ''}. {only}."
        )

    # The shared resolver (and its data-lane allowlist) produces the ORM path; a JSON
    # sub-key is treated exactly as a column is, then cast to the declared type.
    # `resolve` lets the node-only type scan supply its own resolver (the queryset there is on
    # the per-model class, not the Edge chain); both run the same data-lane allowlist.
    orm_path = (resolve or _resolve_orm_path)(binding, arg)
    key_steps = len(steps) - 2  # steps after `data.<column>`
    if key_steps > 0:
        parts = orm_path.split("__")
        expr: Any = F("__".join(parts[:-key_steps]))
        keys = parts[-key_steps:]
        for key in keys[:-1]:
            expr = KeyTransform(key, expr)
        source: Any = Cast(KeyTextTransform(keys[-1], expr), target)
    else:
        column_step = steps[1]
        assert isinstance(column_step, DotStep)  # _data_lane_leaf_schema only resolves a dot-step column
        column = model_cls._meta.get_field(column_step.name)  # type: ignore[attr-defined]
        if kind in ("integer", "number"):
            native = isinstance(column, dj_models.IntegerField) or (
                kind == "number" and isinstance(column, dj_models.FloatField)
            )
        elif kind == "date-time":
            native = isinstance(column, dj_models.DateTimeField)
        else:
            native = isinstance(column, dj_models.DateField) and not isinstance(column, dj_models.DateTimeField)
        source = F(orm_path) if native else Cast(F(orm_path), target)
    return source, kind


def _extremum_aggregate(
    function: str,
    binding: dict[str, Any],
    arg: FieldPath,
    resolve: Callable[[dict[str, Any], FieldPath], str] | None = None,
) -> tuple[Any, Callable[[str], Any], Callable[[Any], Any] | None]:
    """Lower ``MIN(<field path>)`` / ``MAX(<field path>)`` to an ORM aggregate.

    TAP-IMPLEMENTS: req-grid-gryphon-minmax@191d335b158b/adcc5458701f (derivation) — MIN / MAX lower here: typed
        comparison, nulls ignored, the shared field-path resolver, ISO-string results.

    Returns ``(source_expression, aggregate_factory, postprocess)``: the expression
    to annotate before ``.values()``, a callable that builds the ``Min`` / ``Max``
    over that annotation alias, and an optional result formatter (date-time / date
    results come back as ISO-8601 strings).

    The declared schema type of the argument decides how values compare
    (``req-grid-gryphon-minmax-4``): ``integer`` and ``number`` numerically, a
    ``string`` with ``format: date-time`` / ``date`` as an instant / date. The ORM
    expression is cast to that type unless the stored column already has it, so a
    JSON sub-key (``->>`` text) or a text column never compares as text. Anything
    else -- a plain string, boolean, ``object``, ``array``, an undeclared or open
    blob, a spine field, an edge field -- is rejected naming the accepted types.
    Rung 1: ``Min`` / ``Max`` / ``Cast`` over the ORM path the shared resolver returns.

    .. tap:capability:: Gryphon MIN and MAX aggregation
       :id: cap-grid-gryphon-minmax
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:minmax-earliest-alert-time-highest-score-and-alert-count-per-vulnerability-over-a-finding-to-alert-traversal
       :limitations: Typed data-lane fields only (integer, number, date-time, date); no text, boolean, spine or edge fields; not over an OPTIONAL MATCH.

       ``MIN(var.data.field)`` / ``MAX(var.data.field)`` in RETURN take the smallest or
       largest value of a group, grouped implicitly like ``COUNT``. NULLs are ignored and
       an all-NULL group is NULL; a date-time comes back as an ISO-8601 UTC string.

       Example::

          MATCH (v:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(f:grid_fixtures__leaf)-[:PG_LINKS__grid_fixtures]->(a:grid_fixtures__node)
          RETURN v.name AS vulnerability, MIN(a.data.observed_at) AS first_seen, MAX(a.data.severity_score) AS highest
    """
    from django.db.models import Max, Min

    name = function.upper()
    source, kind = _typed_data_lane_source(
        f"{name}({_format_field_path(arg)})",
        f"{name} compares",
        f"{name}(n.data.<field>) on (n:<type>)",
        f"{name} compares only {_EXTREMUM_ACCEPTED}",
        _EXTREMUM_ACCEPTED,
        frozenset({"integer", "number", "date-time", "date"}),
        binding,
        arg,
        resolve,
    )
    postprocess = _format_temporal if kind in ("date-time", "date") else None
    agg_cls = Min if function == "min" else Max
    return source, (lambda alias: agg_cls(alias)), postprocess


def _compute_rows(
    qs,
    return_clause: ReturnClause,
    bindings: dict[str, dict[str, Any]],
    *,
    order_by: Any = None,
    limit: Any = None,
) -> list[dict[str, Any]]:
    """Execute the queryset and produce row dicts honoring RETURN aliases and aggregates.

    TAP-IMPLEMENTS: req-grid-gryphon-count@3d4f1458fd64/317d524cd381 (derivation) — COUNT
        aggregation and its implicit GROUP BY key set compute here.

    TAP-IMPLEMENTS: req-grid-gryphon-rows@77a1996c4241/317d524cd381 (derivation) — the envelope's
        rows field is populated here.

    All RETURN columns are first annotated as F-aliases on the queryset, then
    referenced by alias in ``.values()`` / ``Count(...)``. This forces Django to
    reuse the JOIN aliases established by ``_build_chain_queryset`` rather than
    adding duplicate JOINs for each references — the fix for multi-hop COUNT
    inflation.

    .. tap:capability:: Gryphon COUNT aggregation
       :id: cap-grid-gryphon-count
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:aggregation-count-of-pg-node-neighbors-per-hub
       :limitations: COUNT, MIN and MAX are the only aggregates; SUM / AVG, COUNT(*) and COUNT(DISTINCT) are not implemented.

       ``COUNT(var)`` in RETURN aggregates with an implicit GROUP BY on the
       non-aggregated columns; results land in the envelope's ``rows`` list.

       Example::

          MATCH (h:grid_fixtures__hub)-[:PG_LINKS__grid_fixtures]->(n:grid_fixtures__node)
          RETURN h.entity_id AS hub_id, COUNT(n) AS neighbor_count
    """
    from django.db.models import Count, F

    items = return_clause.items
    if items is None:
        raise SearchExecutionError("Aggregation executor requires an explicit RETURN clause.")

    # Partition into field projections and aggregates.
    field_items: list[ReturnItem] = []
    aggregate_items: list[AggregateReturnItem] = []
    for item in items:
        if isinstance(item, AggregateReturnItem):
            aggregate_items.append(item)
        elif isinstance(item, ReturnItem):
            field_items.append(item)
        else:
            raise SearchExecutionError(f"Unexpected RETURN item type: {type(item).__name__}")

    # Annotations are namespaced under internal aliases so user-facing RETURN
    # aliases (which may be any NAME including model-field names like `id`)
    # cannot collide with Django-internal annotation slots or model columns.
    group_by_pairs: list[tuple[str, str]] = []  # (internal_alias, user_alias)
    aggregate_pairs: list[tuple[str, str]] = []  # (internal_agg_alias, user_alias)
    annotations: dict[str, Any] = {}

    for idx, fi in enumerate(field_items):
        fp: FieldPath = fi.path
        if fp.variable not in bindings:
            raise SearchExecutionError(f"Unknown variable '{fp.variable}' in RETURN.")
        # The shared v1 RETURN-projection gate: `_resolve_orm_path` is the WHERE
        # resolver and accepts bracket keys and spine walks (tap#1558).
        _reject_non_projectable_return_path(fp)
        orm_path = _resolve_orm_path(bindings[fp.variable], fp)
        # The explicit AS alias, else the shared default key — the same key the parser's
        # duplicate-key refusal checked (req-grid-traversal-exec-row-materialization-15).
        user_alias = _return_item_key(fi)
        internal = f"_g_col_{idx}"
        annotations[internal] = _path_ref(orm_path)
        group_by_pairs.append((internal, user_alias))

    aggregate_annotations: dict[str, Any] = {}
    aggregate_postprocess: dict[str, Callable[[Any], Any]] = {}
    for idx, ai in enumerate(aggregate_items):
        agg: AggregateCall = ai.aggregate
        arg: FieldPath = agg.argument
        src_alias = f"_g_count_src_{idx}"
        agg_alias = f"_g_agg_{idx}"
        if agg.function in ("min", "max"):
            # req-grid-gryphon-minmax: the argument resolves through the shared
            # field-path resolver and compares by its declared schema type.
            if arg.variable not in bindings:
                raise SearchExecutionError(f"Unknown variable '{arg.variable}' in {agg.function.upper()}().")
            src_expr, agg_expr, postprocess = _extremum_aggregate(agg.function, bindings[arg.variable], arg)
            annotations[src_alias] = src_expr
            aggregate_annotations[agg_alias] = agg_expr(src_alias)
            if postprocess is not None:
                aggregate_postprocess[agg_alias] = postprocess
            aggregate_pairs.append((agg_alias, ai.alias))
            continue
        if agg.function != "count":
            raise SearchExecutionError(f"Unsupported aggregate function: {agg.function}")
        if arg.variable not in bindings:
            raise SearchExecutionError(f"Unknown variable '{arg.variable}' in COUNT().")
        if len(arg.steps) == 0:
            count_col = _orm_path_for_field(bindings[arg.variable], "entity_id")
        elif len(arg.steps) == 1 and isinstance(arg.steps[0], DotStep):
            count_col = _orm_path_for_field(bindings[arg.variable], arg.steps[0].name)
        else:
            raise SearchExecutionError("COUNT argument must be a bare variable or single dot-step.")
        annotations[src_alias] = F(count_col)
        aggregate_annotations[agg_alias] = Count(src_alias)
        aggregate_pairs.append((agg_alias, ai.alias))

    group_by_internals = [i for i, _ in group_by_pairs]

    # Map each RETURN output key to its internal annotation alias so ORDER BY
    # terms (which name RETURN outputs) can resolve to sortable columns.
    key_to_internal: dict[str, str] = {}
    for internal, user in group_by_pairs:
        key_to_internal[user] = internal
    for internal, user in aggregate_pairs:
        key_to_internal[user] = internal

    # Resolve the edge-chain ORDER BY convention into concrete columns: aggregate
    # queries always order (group-by internals as the deterministic default /
    # tiebreak); a plain projection reorders only when ORDER BY or LIMIT is present,
    # otherwise it keeps the chain queryset's inherited order.
    if aggregate_annotations or order_by is not None or limit is not None:
        order_cols = tuple(_resolve_order_cols(order_by, key_to_internal, group_by_internals))
    else:
        order_cols = ()

    plan = MaterializationPlan(
        queryset=qs,
        pre_annotations=annotations,
        group_pairs=tuple(group_by_pairs),
        aggregate_annotations=aggregate_annotations,
        aggregate_pairs=tuple(aggregate_pairs),
        order_cols=order_cols,
        limit=limit,
        aggregate_postprocess=aggregate_postprocess,
    )
    return materialize_rows(plan)


def _serialize_edge_list(
    edges: list[Any],
    layer: SubgraphLayer,
    db_alias: str,
) -> list[dict[str, Any]]:
    """Serialize Edge objects to edge dicts at the requested layer."""
    if layer == "lite":
        return [serialize_edge_lite(e) for e in edges]

    if layer == "full":
        return [serialize_edge_full(e) for e in edges]

    # extended — resolve endpoint names.
    endpoint_ids: set[str] = set()
    for edge in edges:
        endpoint_ids.add(str(edge.from_entity_id))
        endpoint_ids.add(str(edge.to_entity_id))
    name_map = batch_resolve_entity_names(endpoint_ids, db_alias)

    return [
        serialize_edge_extended(
            e,
            from_label=name_map.get(str(e.from_entity_id), ""),
            to_label=name_map.get(str(e.to_entity_id), ""),
        )
        for e in edges
    ]


# ---------------------------------------------------------------------------
# Data-lane type-strictness (req-grid-traversal-lang-type-strictness)
# ---------------------------------------------------------------------------
#
# The declared schema is the type oracle. A data-lane predicate's literal must
# match the field's declared type in the model's FIELD_CRUD_SCHEMA; Gryphon does
# not coerce across types (unlike the ORM, which would silently cast "10" -> 10
# or a number -> ::text). A type mismatch on a *declared* field is rejected, not
# silently dropped — the typed lane knows its types, so a wrong-typed literal is
# an authoring bug, surfaced rather than hidden.
#
# This is the single code path for both lanes. A bare {"type": "object"} (or any
# path that bottoms out in an un-typed JSON object / container) is the schema
# declaring an OPEN blob: the walker returns None and strictness is skipped
# there — exactly today's `n.data.tags.*`. The day a JSON field's schema gains
# real `properties`, the same walker resolves a concrete type and strictness
# lights up on that sub-path with zero change here. Tolerance is schema-declared,
# never lane-special-cased. See spec-security-posture.md "Named open edges".

_TEXT_OPS: frozenset[str] = frozenset({"starts_with", "ends_with", "contains", "regex"})


def _json_type_of_value(value: Any) -> str | None:
    """Classify a resolved literal as a JSON-Schema scalar type name.

    Returns None for ``None`` — the two-valued null operand is judged by the
    null short-circuit in :func:`_comparison_to_q`, not by type-strictness.
    ``bool`` is tested before ``int`` because ``bool`` is an ``int`` subclass.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dict):
        return "object"
    return None


def _data_lane_leaf_schema(model_cls: type, field_path: FieldPath) -> dict[str, Any] | None:
    """Walk ``model_cls.FIELD_CRUD_SCHEMA`` to the JSON-Schema node a data-lane path addresses.

    Returns the leaf schema dict, or ``None`` when the path is not a declared
    data-lane leaf: a spine / dimensions / display path, an undeclared field, a
    wildcard / index step, or a sub-key the schema does not declare (the open-blob
    case). The container check lives in the callers -- strictness skips containers,
    MIN / MAX rejects them -- so each decides what an ``object`` / ``array`` leaf means.
    """
    steps = field_path.steps
    if not steps or not isinstance(steps[0], DotStep) or steps[0].name != _DATA_LANE_PREFIX:
        return None  # spine / dimensions / display -- not the typed data lane
    if len(steps) < 2 or not isinstance(steps[1], DotStep):
        return None
    schema = getattr(model_cls, "FIELD_CRUD_SCHEMA", {}) or {}
    node = schema.get(steps[1].name)
    if not isinstance(node, dict):
        return None  # field not declared in the CRUD schema -- skip
    # Walk any remaining sub-key steps into the JSON Schema `properties`. Only
    # plain dot / bracket-key steps name a static sub-key; wildcard / index steps
    # do not resolve to one declared type, so the walk stops (returns None).
    for step in steps[2:]:
        if isinstance(step, DotStep):
            key = step.name
        elif isinstance(step, KeyStep):
            key = step.key
        else:
            return None
        props = node.get("properties")
        if not isinstance(props, dict) or not isinstance(props.get(key), dict):
            return None  # open blob / undeclared sub-key -- the walk stops here
        node = props[key]
    return node


def _schema_type_set(node: dict[str, Any]) -> set[str] | None:
    """The declared ``type`` of a JSON-Schema node as a set of names, or None when undeclared."""
    declared = node.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {t for t in declared if isinstance(t, str)}
    return None


def _declared_data_types(model_cls: type, field_path: FieldPath) -> set[str] | None:
    """Resolve the declared scalar type set for a data-lane field path, or None.

    Walks ``model_cls.FIELD_CRUD_SCHEMA`` (the per-field JSON Schema) to the leaf
    addressed by ``field_path``. Returns a set of JSON-Schema scalar type names
    when the leaf declares a concrete scalar type (or a union of them); returns
    ``None`` -- meaning "no strictness here" -- for any path that is not a typed
    data-lane scalar: spine fields, undeclared fields, or a node that bottoms out
    in an un-typed / container (``object`` / ``array``) schema (the open-blob
    case; see spec-security-posture.md "Named open edges").
    """
    node = _data_lane_leaf_schema(model_cls, field_path)
    if node is None:
        return None
    types = _schema_type_set(node)
    if types is None:
        return None  # no declared type -- skip
    scalar = types - {"null"}
    if not scalar or (scalar & {"object", "array"}):
        return None  # container / open -- strictness does not reach inside
    return types


def _admits(literal_type: str, allowed: set[str]) -> bool:
    """Whether a literal's JSON type satisfies a field's declared type set."""
    if literal_type in allowed:
        return True
    # JSON-Schema widening: an integer literal satisfies a `number` field.
    return literal_type == "integer" and "number" in allowed


def _enforce_type_strictness(
    comp: Comparison | InComparison,
    declared_types: Any,
    inputs: dict[str, Any],
) -> None:
    """Reject a data-lane predicate whose literal type contradicts the schema.

    ``declared_types`` is a callable ``FieldPath -> set[str] | None``. No-op when
    the field is open/untyped/spine (``None``), or the operand is null (the
    two-valued path handles it). Raises :class:`SearchExecutionError` on a
    concrete type mismatch — including a text operator (STARTS_WITH / ENDS_WITH /
    CONTAINS / ``=~``) applied to a non-text field.
    """
    allowed = declared_types(comp.field_path)
    if allowed is None:
        return
    rendered = _format_field_path(comp.field_path)
    shown = ", ".join(sorted(allowed))

    if isinstance(comp, Comparison):
        if comp.op in _TEXT_OPS and "string" not in allowed:
            raise SearchExecutionError(
                f"Type mismatch: {comp.op.upper()} requires a text field, but {rendered} "
                f"is declared {{{shown}}}. Gryphon does not coerce across types."
            )
        resolved = _resolve_value(comp.value, inputs)
        lit_type = _json_type_of_value(resolved)
        if lit_type is None:  # null operand — the two-valued short-circuit owns it
            return
        if not _admits(lit_type, allowed):
            raise SearchExecutionError(
                f"Type mismatch: {rendered} is declared {{{shown}}}, but the comparison "
                f"value is {lit_type} ({resolved!r}). Gryphon does not coerce across types; "
                f"supply a matching literal type."
            )
        return

    for member in comp.values:
        resolved = _resolve_value(member, inputs)
        lit_type = _json_type_of_value(resolved)
        if lit_type is None:
            continue  # a null member is simply a non-member, never an error
        if not _admits(lit_type, allowed):
            raise SearchExecutionError(
                f"Type mismatch: {rendered} is declared {{{shown}}}, but the IN list has a "
                f"{lit_type} member ({resolved!r}). Gryphon does not coerce across types; "
                f"supply matching literal types."
            )


# ---------------------------------------------------------------------------
# OPTIONAL MATCH executor (left-outer-join semantics)
# ---------------------------------------------------------------------------


def _comparison_to_q(
    comp: Comparison | InComparison | IsNullComparison | ObservationComparison,
    orm_path: str,
    inputs: dict[str, Any],
    declared_types: Any = None,
):
    """Translate a single comparison leaf into a Django ``Q`` over ``orm_path``.

    TAP-IMPLEMENTS: req-grid-traversal-lang-string-match@252cba1f51eb/4d2ba56043d6 (derivation) —
        STARTS_WITH / ENDS_WITH / CONTAINS lower to Q objects here.

    TAP-IMPLEMENTS: req-grid-traversal-lang-regex@27b99acd119d/4d2ba56043d6 (derivation) — the =~
        regex predicate lowers to a Q object here.

    The shared leaf compiler for every WHERE path: :func:`_predicate_to_q` calls
    it for each `Comparison` / `InComparison`, and ``_execute_optional_match``
    folds WHERE predicates on the optional variables into the
    ``Count(filter=...)`` clause through it. `IsNullComparison` lowers to
    Django's ``__isnull`` lookup so the OPTIONAL MATCH leaf path handles it
    too — without this branch, an ``IS [NOT] NULL`` predicate on an optional
    variable would crash the leaf-by-leaf walk.

    .. tap:capability:: Gryphon string-match predicates
       :id: cap-grid-gryphon-string-match
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:string_match-starts-with-matches-a-name-prefix
       :limitations: Case-sensitive; needle is escaped (LIKE metacharacters are literal). For regex syntax or case-insensitive matching, use ``=~`` (cap-grid-gryphon-regex).

       ``STARTS_WITH`` / ``ENDS_WITH`` / ``CONTAINS`` test a string field against
       a prefix / suffix / substring. The needle is escaped, so ``LIKE``
       metacharacters (``%`` ``_``) match literally; an empty needle matches
       every string.

       Example::

          MATCH (n:grid_fixtures__node) WHERE n.name STARTS_WITH "Neighbor"
          RETURN n.entity_id AS id ORDER BY id

    .. tap:capability:: Gryphon regex match operator
       :id: cap-grid-gryphon-regex
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:regex_match-case-insensitive-search-via-inline-i-flag
       :limitations: Search semantics (substring; anchor with ``^...$``). PostgreSQL ARE/POSIX-family regex; no PCRE-only features; no catastrophic-pattern detection in v0; no statement_timeout default.

       ``field =~ pattern`` matches the pattern *anywhere* in the field value
       (search semantics, the same shape as Postgres ``~`` and ``grep``). Full-
       string matching is the explicit shape ``=~ "^...$"``. The pattern is
       passed through to Postgres unaltered — inline flags ``(?i)``, ``(?s)``,
       ``(?m)``, ``(?x)`` reach the regex engine verbatim. The needle is NOT
       escaped — metacharacters carry regex meaning, the explicit deal of
       ``=~``. Gryphon deliberately diverges from Cypher's anchored ``=~``
       semantics; see req-grid-traversal-lang-regex Background.

       Example::

          MATCH (n:grid_fixtures__node) WHERE n.name =~ "(?i)neighbor"
          RETURN n.entity_id AS id ORDER BY id
    """
    from django.db.models import Q

    # Data-lane type-strictness: reject a wrong-typed literal before lowering,
    # so the ORM never silently coerces it (req-grid-traversal-lang-type-strictness).
    if declared_types is not None and isinstance(comp, (Comparison, InComparison)):
        _enforce_type_strictness(comp, declared_types, inputs)

    if isinstance(comp, InComparison):
        members = [_resolve_value(v, inputs) for v in comp.values]
        return _path_q(orm_path, "in", members)

    if isinstance(comp, IsNullComparison):
        return _path_q(orm_path, "isnull", not comp.negated)

    if isinstance(comp, ObservationComparison):
        # IS UNKNOWN -> __isnull=True, IS KNOWN -> __isnull=False (null axis;
        # used here so the OPTIONAL MATCH Count(filter=...) leaf path handles it).
        return _path_q(orm_path, "isnull", comp.kind == "unknown")

    value = _resolve_value(comp.value, inputs)

    # A null LITERAL operand short-circuits to a genuine FALSE for EVERY
    # comparison operator — the two-valued "unobserved operand" rule
    # (spec-grid-traversal-language.md § null semantics;
    # req-grid-traversal-lang-type-strictness-3). This deliberately includes `=`
    # and `!=`: without it Django lowers `field = null` to `IS NULL` and
    # `field != null` to `IS NOT NULL` (a `field=None` artifact), silently
    # returning the null-field / non-null-field rows the spec says a null-literal
    # comparison NEVER matches — a silent-wrong-answer on the null boundary. The
    # observational null axis is `IS NULL` / `IS UNKNOWN`, not `= null`. The
    # tautologically-false `Q` drops the row without crashing the ORM ("Cannot
    # use None as a query value" on an ordering/substring lookup).
    if value is None:
        return ~Q(pk__isnull=True) & Q(pk__isnull=True)

    if comp.op == "!=":
        return ~_path_q(orm_path, "exact", value)
    # The regex operator (req-grid-traversal-lang-regex) always lowers to
    # Django's `__regex` lookup (Postgres `~`). Inline flags `(?i)`, `(?s)`,
    # `(?m)`, `(?x)` are passed through verbatim — the executor does NOT
    # detect, strip, or rewrite any flag.
    if comp.op == "regex":
        return _path_q(orm_path, "regex", value)
    # The scalar comparison operators plus the substring operators
    # (req-grid-traversal-lang-string-match) -- all positive, single-value
    # lookups on `orm_path`.
    suffix = {
        "=": "exact",
        "<": "lt",
        ">": "gt",
        "<=": "lte",
        ">=": "gte",
        "starts_with": "startswith",
        "ends_with": "endswith",
        "contains": "contains",
    }[comp.op]
    return _path_q(orm_path, suffix, value)


def _execute_optional_match(
    ast: GryphonAST,
    inputs: dict[str, Any],
    *,
    db_alias: str,
    layer: SubgraphLayer,
    scope: ReadScope,
) -> dict[str, Any]:
    """Execute a MATCH + OPTIONAL MATCH query — left-outer-join semantics.

    TAP-IMPLEMENTS: req-grid-gryphon-optional-match@15c86aacbfad/c33fa6b11c77 (derivation) —
        OPTIONAL MATCH left-join semantics execute here.

    v0 scope: exactly one node-only mandatory MATCH (a labelled type scan
    binding ``v``), exactly one single-hop OPTIONAL MATCH anchored on ``v``, and
    a row-projection RETURN that projects ``v``'s fields and COUNTs the optional
    variable. The optional pattern compiles to a ``Count(edge, filter=Q)`` over
    a LEFT JOIN, so a mandatory row with no optional match still appears with a
    count of 0 rather than being dropped — the whole point of OPTIONAL MATCH.

    A WHERE predicate on the optional variable is folded into the ``filter=Q``,
    so it constrains the optional join and does not drop mandatory rows (the
    notorious Cypher filter-placement gotcha); a WHERE predicate on the
    mandatory variable filters the outer scan.

    .. tap:capability:: Gryphon OPTIONAL MATCH
       :id: cap-grid-gryphon-optional-match
       :status: implemented
       :audience: external-user; agent; developer
       :affordance: querying
       :covered-by: gridkin:optional_match-optional-match-keeps-zero-match-rows-count-is-0-not-absent
       :limitations: v0 -- one node-only MATCH plus one single-hop OPTIONAL MATCH; the optional variable is COUNT-only.

       OPTIONAL MATCH is a left outer join: a mandatory row with no optional
       match is kept, with ``COUNT`` of the optional variable returning 0.

       Example::

          MATCH (t:grid_fixtures__node)
          OPTIONAL MATCH (t)<-[:PG_OPTIONAL__grid_fixtures]-(g:grid_fixtures__node)
          RETURN t.entity_id AS target, COUNT(g) AS guards ORDER BY target
    """
    from django.db.models import Count, Q

    from tap_grid.registry import get_model_class

    # --- structural validation: the v0 OPTIONAL MATCH shape -----------------
    if len(ast.match_clauses) != 1:
        raise SearchExecutionError("OPTIONAL MATCH v0 requires exactly one mandatory MATCH clause.")
    mc = ast.match_clauses[0]
    if len(mc.patterns) != 1 or mc.patterns[0].edges:
        raise SearchExecutionError(
            "OPTIONAL MATCH v0 requires the mandatory MATCH to be a single node-only type scan, "
            "e.g. MATCH (t:grid_fixtures__node)."
        )
    anchor_node = mc.patterns[0].nodes[0]
    if not anchor_node.label:
        raise SearchExecutionError(
            "OPTIONAL MATCH v0 requires a label on the mandatory MATCH node, e.g. MATCH (t:grid_fixtures__node)."
        )
    v = anchor_node.variable or anchor_node.label

    if len(ast.optional_match_clauses) != 1:
        raise SearchExecutionError("OPTIONAL MATCH v0 supports exactly one OPTIONAL MATCH clause.")
    opt_clause = ast.optional_match_clauses[0]
    if len(opt_clause.patterns) != 1 or len(opt_clause.patterns[0].edges) != 1:
        raise SearchExecutionError(
            "OPTIONAL MATCH v0 requires a single-hop optional pattern, e.g. OPTIONAL MATCH (t)-[:E]->(w)."
        )
    opt_pat = opt_clause.patterns[0]
    opt_edge = opt_pat.edges[0]
    if opt_edge.min_hops != 1 or opt_edge.max_hops != 1:
        raise SearchExecutionError("OPTIONAL MATCH v0 does not support variable-length optional edges.")
    if opt_edge.direction not in ("out", "in"):
        raise SearchExecutionError("OPTIONAL MATCH v0 requires a directed optional edge (-> or <-).")
    if ast.not_exists_clauses:
        raise SearchExecutionError("OPTIONAL MATCH does not combine with NOT EXISTS in v0.")
    if _is_graph_envelope_return(ast.return_clause):
        raise SearchExecutionError(
            "OPTIONAL MATCH v0 requires a row-projection RETURN that projects the MATCH variable's "
            "fields and COUNTs the optional variable; graph-envelope OPTIONAL MATCH is future work."
        )

    left_node, w_node = opt_pat.nodes[0], opt_pat.nodes[1]
    if w_node.variable is not None and w_node.variable == v:
        # `OPTIONAL MATCH (t)-[:E]->(t)` asks to count t's self-loops. v0 binds
        # the optional node independently of the anchor and splits the WHERE by
        # variable name, so the reuse would silently become "any E out of t" —
        # accept-and-drop. Unification is real work in this executor (it is not
        # the chain builder), so refuse with the remedy named rather than lie.
        raise SearchExecutionError(
            f"OPTIONAL MATCH v0 cannot reuse the MATCH variable '{v}' as the optional node — "
            "a self-referencing optional pattern would be counted as any matching edge, not as a "
            "self-loop. Give the optional node its own name."
        )
    if left_node.variable != v:
        raise SearchExecutionError(
            f"The OPTIONAL MATCH pattern must start from the MATCH variable '{v}', e.g. OPTIONAL MATCH ({v})-[:E]->(w)."
        )

    # A name may repeat across the optional pattern only in the same role (the
    # mandatory node `v` and the pattern's left node). The edge and the optional
    # node bind into one dict below, so a node/edge clash would let one overwrite
    # the other — refuse it through the same helper the chain path uses.
    roles: dict[str, str] = {v: "node"}
    for role_var, role in ((opt_edge.variable, "edge"), (w_node.variable, "node")):
        if role_var is not None and roles.setdefault(role_var, role) != role:
            raise _node_edge_name_clash(role_var)
    if left_node.label and left_node.label != anchor_node.label:
        raise SearchExecutionError(
            f"The OPTIONAL MATCH anchor ({v}:{left_node.label}) repeats the MATCH variable with a different "
            f"label than its MATCH '{anchor_node.label}'. Drop the label or make it match."
        )

    try:
        model_cls = get_model_class(anchor_node.label)
    except KeyError:
        raise SearchExecutionError(f"Unsupported gryphon pattern: unknown entity type '{anchor_node.label}'.") from None

    # --- ORM paths from the mandatory model, through the optional edge ------
    # `->` : v is the edge's from_entity, the optional node w is to_entity.
    # `<-` : v is to_entity, w is from_entity.
    if opt_edge.direction == "out":
        edge_path = read_scope.reverse_edge_path("entity", "out")
        w_entity_path = f"{edge_path}__to_entity"
    else:
        edge_path = read_scope.reverse_edge_path("entity", "in")
        w_entity_path = f"{edge_path}__from_entity"

    # Bindings for the optional variables, rooted at the mandatory-model qs, so
    # `_resolve_orm_path` can translate WHERE predicates that reference them.
    opt_bindings: dict[str, dict[str, Any]] = {}
    if w_node.variable:
        opt_bindings[w_node.variable] = {"role": "node", "entity_path": w_entity_path, "label": w_node.label}
    if opt_edge.variable:
        opt_bindings[opt_edge.variable] = {"role": "edge", "edge_path": edge_path}

    # --- the optional-join filter Q -----------------------------------------
    # The optional pattern's own constraints (edge type, w label, inline edge
    # props) and any WHERE predicate on an optional variable all become part of
    # this Q. Folded into Count(..., filter=Q), they constrain the join — they
    # never drop a mandatory row. The read scope is part of the join too: the
    # optional edge and the optional node must both be live to count, and putting
    # their predicates in the filter (not the WHERE) keeps a zero a zero
    # (req-grid-traversal-exec-read-scope-5).
    opt_q = Q(**read_scope.edge_scope_filters(scope, edge_path), **read_scope.node_scope_filters(scope, w_entity_path))
    if opt_edge.edge_type:
        opt_q &= Q(**{f"{edge_path}__edge_type": opt_edge.edge_type})
    if w_node.label:
        opt_q &= Q(**{f"{w_entity_path}__entity_type": w_node.label})
    for key, raw_value in opt_edge.inline_props.items():
        opt_q &= Q(**{f"{edge_path}__properties__{key}": _resolve_value(raw_value, inputs)})
    # Inline props on the optional NODE constrain the join exactly as the edge
    # map above does — the node half of the same fix (#196). Resolution rides
    # the WHERE machinery's binding for w, so the allowlist applies; a labelless
    # optional node with props rejects inside the resolver.
    if w_node.inline_props:
        w_binding = {"role": "node", "entity_path": w_entity_path, "label": w_node.label}
        for orm_path, value in _node_inline_prop_filters(
            w_node,
            inputs,
            _binding_path_resolver(w_binding),
            _label_declared_types(w_node.label) if w_node.label else None,
        ).items():
            opt_q &= Q(**{orm_path: value})
    # An inline map on the repeated anchor `(t {k: v})-[...]` is a condition of
    # the optional JOIN, not of the outer scan: a row of `t` that fails it stays
    # in the result with COUNT 0 (Cypher semantics), so it joins `opt_q` and is
    # NOT applied to `qs` the way the MATCH anchor's own map is. Dropping it was
    # accept-and-drop (req-grid-traversal-lang-filters-1).
    if left_node.inline_props:
        for orm_path, value in _node_inline_prop_filters(
            left_node,
            inputs,
            lambda fp: _typescan_orm_path(fp, model_cls),
            lambda fp: _declared_data_types(model_cls, fp),
        ).items():
            opt_q &= Q(**{orm_path: value})

    # --- WHERE: v-comps filter the outer scan, opt-comps join the filter Q --
    qs = read_scope.node_relation(scope, model_cls, db_alias=db_alias)
    # The mandatory anchor is type-scan-shaped, so its inline map filters the
    # outer scan through the type-scan resolver — same as `WHERE v.data.k` (#196).
    if anchor_node.inline_props:
        qs = qs.filter(
            **_node_inline_prop_filters(
                anchor_node,
                inputs,
                lambda fp: _typescan_orm_path(fp, model_cls),
                lambda fp: _declared_data_types(model_cls, fp),
            )
        )
    where_pred = ast.where_clause.predicate if ast.where_clause else None
    if where_pred is not None:
        # The WHERE splits by variable: comparisons on `v` filter the outer
        # scan; comparisons on an optional variable join `opt_q`. OPTIONAL MATCH
        # v0 keeps an AND-only WHERE (``_flatten_conjunction`` rejects OR/NOT)
        # so this split stays well-defined.
        v_pred = _filter_predicate_for_bindings(where_pred, {v: {}})
        if v_pred is not None:
            qs = _apply_typescan_predicate(qs, v_pred, inputs)
        for comp in _flatten_conjunction(where_pred):
            var = comp.field_path.variable
            if var == v:
                continue
            if var not in opt_bindings:
                raise SearchExecutionError(
                    f"WHERE references variable '{var}', which is bound by neither the MATCH nor the "
                    f"OPTIONAL MATCH."
                )
            orm_path = _resolve_orm_path(opt_bindings[var], comp.field_path)
            opt_strict = (lambda fp: _declared_data_types(get_model_class(w_node.label), fp)) if w_node.label else None
            opt_q &= _comparison_to_q(comp, orm_path, inputs, opt_strict)

    # --- group-by columns + Count aggregates from RETURN --------------------
    items = ast.return_clause.items
    assert items is not None  # _is_graph_envelope_return is True when items is None
    group_annotations: dict[str, Any] = {}
    agg_annotations: dict[str, Any] = {}
    group_pairs: list[tuple[str, str]] = []  # (internal_alias, user_alias)
    agg_pairs: list[tuple[str, str]] = []  # (internal_alias, user_alias)

    for idx, item in enumerate(items):
        if isinstance(item, ReturnItem):
            fp = item.path
            if fp.variable != v:
                raise SearchExecutionError(
                    "OPTIONAL MATCH v0: RETURN field paths must reference the MATCH variable; the "
                    "optional variable can only be COUNTed."
                )
            # The shared v1 RETURN-projection gate, before the permissive type-scan
            # resolver (tap#1558); also gives display its extended-layer hint.
            _reject_non_projectable_return_path(fp)
            internal = f"_om_col_{idx}"
            group_annotations[internal] = _path_ref(_typescan_orm_path(fp, model_cls))
            group_pairs.append((internal, _return_item_key(item)))
        elif isinstance(item, AggregateReturnItem):
            agg = item.aggregate
            if agg.function != "count":
                raise SearchExecutionError(
                    f"OPTIONAL MATCH v0 supports only COUNT; got {agg.function.upper()}. MIN and MAX are "
                    "available on traversal and multi-hop MATCH patterns (req-grid-gryphon-minmax), not "
                    "over the optional variable of an OPTIONAL MATCH."
                )
            arg = agg.argument
            if arg.variable not in opt_bindings or arg.steps:
                raise SearchExecutionError(
                    "OPTIONAL MATCH v0: COUNT(...) must count a bare optional variable, e.g. COUNT(g)."
                )
            # COUNT over the optional variable counts matching optional edges
            # (single hop: one edge == one optional-variable binding). The LEFT
            # JOIN means a mandatory row with no match counts 0, not NULL.
            internal = f"_om_agg_{idx}"
            agg_annotations[internal] = Count(edge_path, filter=opt_q)
            agg_pairs.append((internal, item.alias))
        else:
            raise SearchExecutionError(f"Unexpected RETURN item type: {type(item).__name__}")

    if not agg_annotations:
        raise SearchExecutionError(
            "OPTIONAL MATCH v0 requires the RETURN to COUNT the optional variable, e.g. COUNT(g) AS guards."
        )

    group_internals = [i for i, _ in group_pairs]
    key_to_internal: dict[str, str] = {user: internal for internal, user in group_pairs}
    key_to_internal.update({user: internal for internal, user in agg_pairs})

    # OPTIONAL MATCH always carries a Count, so it is an aggregate plan and always
    # orders (group-by internals as the deterministic default / tiebreak). The
    # zero-preserving Count(edge_path, filter=opt_q) built above is a fully-resolved
    # aggregate descriptor — the shape-local state the shared backend cannot derive
    # from bindings alone (req-grid-traversal-exec-row-materialization-3).
    plan = MaterializationPlan(
        queryset=qs,
        pre_annotations=group_annotations,
        group_pairs=tuple(group_pairs),
        aggregate_annotations=agg_annotations,
        aggregate_pairs=tuple(agg_pairs),
        order_cols=tuple(_resolve_order_cols(ast.order_by, key_to_internal, group_internals)),
        limit=ast.limit,
    )
    return {"nodes": [], "edges": [], "rows": materialize_rows(plan)}
