"""One subject's timeline and the history-read capability.

``req-grid-history-timeline`` (spec-grid-history.md) and ``req-grid-history-read-capability.sec``
(spec-grid-security.md). Rows use the neutral grid_fixtures ``PgNode`` and the unconstrained
``PG_LINKS`` edge. ``timeline()`` reads on the ``search_readonly`` connection, so the tests that
read through it commit their writes (``transaction=True``) for that connection to see them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.test.utils import CaptureQueriesContext
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap.db_aliases import SEARCH_READONLY
from tap_auth import capabilities as caps
from tap_auth import roles
from tap_auth.errors import UnguardedOperation
from tap_auth.models import Capability, User
from tap_grid import read_guard
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
from tap_grid.context import set_batch_id
from tap_grid.grid_tables import (
    classified_models,
    history_tables,
    history_tables_of,
    read_guarded_tables,
    search_role_grant_tables,
    search_role_granted_models,
)
from tap_grid.history import (
    CHANGE_CHANGED,
    CHANGE_CREATED,
    CHANGE_RETIRED,
    HistoryEntry,
    HistoryNotTracked,
    Timeline,
    get_history_service,
    set_history_user,
    timeline,
)
from tap_grid.models import Edge, Entity, Search
from tap_grid.services import create_edge, create_node, delete_node, patch_node, purge_node
from tap_grid.tests.test_history_scope import untracked_model  # noqa: F401 - a fixture, used by name

NODE = "grid_fixtures__node"
LINK = "PG_LINKS__grid_fixtures"
BOTH_DBS = ["default", SEARCH_READONLY]


def _ctx() -> CallerContext:
    """A write context for the bound actor, with a fresh batch."""
    bound = get_caller_context()
    return CallerContext(user=getattr(bound, "user", None), batch_id=str(uuid.uuid7()))


def _actor(name: str, *capabilities: str) -> CallerContext:
    """A context whose actor holds exactly ``capabilities``."""
    group = Group.objects.create(name=f"tl-{name}-grp")
    content_type = ContentType.objects.get_for_model(Capability)
    for capability in capabilities:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability)))
    user = User.objects.create_user(username=f"tl-{name}", password="x")
    user.groups.add(group)
    return CallerContext(user=user)


@pytest.fixture
def as_actor() -> Iterator[Any]:
    """Bind an actor for the test, restoring the harness's context afterwards."""
    saved = get_caller_context()

    def bind(name: str, *capabilities: str) -> CallerContext:
        ctx = _actor(name, *capabilities)
        set_caller_context(ctx)
        return ctx

    yield bind
    set_caller_context(saved)


def _create(name: str, **fields: Any) -> uuid.UUID:
    made = create_node(NODE, {"name": name, **fields}, caller_context=_ctx())
    assert made.success, made.errors
    return uuid.UUID(str(made.entity_id))


def _patch(entity_id: uuid.UUID, **fields: Any) -> None:
    patched = patch_node(entity_id, fields, caller_context=_ctx())
    assert patched.success, patched.errors


# ---------------------------------------------------------------------------
# req-grid-history-timeline
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True, databases=BOTH_DBS)
class TestTimeline:
    @pytest.mark.spec("req-grid-history-timeline-1")
    def test_create_change_change_retire_reads_back_in_write_order(self) -> None:
        entity_id = _create("ordered", severity_score=1)
        _patch(entity_id, severity_score=2)
        _patch(entity_id, description="later")
        assert delete_node(entity_id, reason="scope_withdrawn").success
        result = timeline(entity_id)
        assert [e.change for e in result.entries] == [CHANGE_CREATED, CHANGE_CHANGED, CHANGE_CHANGED, CHANGE_RETIRED]
        assert [e.version for e in result.entries] == [1, 2, 3, 4]
        history_ids = list(
            PgNode.history.filter(entity_id=entity_id).order_by("history_id").values_list("history_id", flat=True)
        )
        assert len(history_ids) == 4
        assert result.complete is True
        assert (result.recorded_versions, result.expected_versions) == (4, 4)
        assert result.subject_id == str(entity_id)
        assert result.entity_type == NODE

    @pytest.mark.spec("req-grid-history-timeline-2")
    def test_values_and_changed_fields(self) -> None:
        entity_id = _create("valued", severity_score=1, tags={"a": 1})
        _patch(entity_id, severity_score=5, is_open=True)
        first, second = timeline(entity_id).entries
        own = ["name", "description", "kind", "severity_score", "is_open", "observed_at", "tags"]
        assert list(first.values) == own
        assert first.changed == own
        assert first.values["severity_score"] == 1 and first.values["tags"] == {"a": 1}
        assert second.values["severity_score"] == 5 and second.values["is_open"] is True
        assert second.changed == ["severity_score", "is_open"]

    @pytest.mark.spec("req-grid-history-timeline-2")
    @pytest.mark.spec("req-grid-history-timeline-4")
    def test_a_json_type_change_is_a_change(self) -> None:
        """``1`` and ``true`` are equal in Python and different in JSON: the change is kept."""
        entity_id = _create("typed", tags={"a": 1})
        _patch(entity_id, tags={"a": True}, description="and something else")
        first, second = timeline(entity_id).entries
        assert (first.values["tags"], second.values["tags"]) == ({"a": 1}, {"a": True})
        assert "tags" in second.changed
        assert [e.version for e in timeline(entity_id, fields=["tags"]).entries] == [1, 2]

    @pytest.mark.spec("req-grid-history-timeline-3")
    def test_time_actor_batch_and_event_time(self) -> None:
        entity_id = _create("stamped")
        [entry] = timeline(entity_id).entries
        row = PgNode.history.get(entity_id=entity_id)
        assert entry.recorded_at == row.history_date
        assert entry.batch_id == (row.batch_id or None)
        assert entry.actor == row.history_user_id
        assert (entry.event_start, entry.event_end, entry.event_precision) == (
            row.event_start,
            row.event_end,
            row.event_precision,
        )
        # A version written with no batch and no user carries None for both.
        reader = get_caller_context()
        node = PgNode.objects.get(entity_id=entity_id)
        set_caller_context(CallerContext())
        set_batch_id(None)
        set_history_user(None)
        node.description = "no batch, no user"
        with read_guard.unguarded_read():  # a bare model save below the service layer
            node.save()
        set_caller_context(reader)
        bare = timeline(entity_id).entries[-1]
        assert (bare.batch_id, bare.actor) == (None, None)

    @pytest.mark.spec("req-grid-history-timeline-4")
    def test_field_filter_keeps_first_changing_and_retired_versions(self) -> None:
        entity_id = _create("filtered", severity_score=1)
        _patch(entity_id, description="v2 leaves severity alone")
        _patch(entity_id, severity_score=3)
        assert delete_node(entity_id, reason="scope_withdrawn").success
        result = timeline(entity_id, fields=["severity_score"])
        assert [e.version for e in result.entries] == [1, 3, 4]
        assert result.entries[-1].change == CHANGE_RETIRED
        with pytest.raises(ValueError, match="no_such_field"):
            timeline(entity_id, fields=["no_such_field"])

    @pytest.mark.spec("req-grid-history-timeline-5")
    def test_an_untracked_type_raises(self, untracked_model: Any) -> None:  # noqa: F811
        with pytest.raises(HistoryNotTracked):
            timeline(untracked_model(name="untracked"))

    @pytest.mark.spec("req-grid-history-timeline-6")
    def test_an_unknown_id_and_a_purged_subject_raise(self, settings: Any) -> None:
        missing = uuid.uuid4()
        with pytest.raises(LookupError, match=str(missing)):
            timeline(missing)
        entity_id = _create("purged")
        settings.DEBUG = True  # purge is a development verb (req-grid-service-purge)
        assert purge_node(entity_id, reason="test_purge").success
        with pytest.raises(LookupError, match=str(entity_id)):
            timeline(entity_id)

    @pytest.mark.spec("req-grid-history-timeline-7")
    def test_an_incomplete_history_is_stated_not_repaired(self) -> None:
        entity_id = _create("gappy")
        _patch(entity_id, description="two")
        _patch(entity_id, description="three")
        middle = PgNode.history.filter(entity_id=entity_id).order_by("history_id")[1]
        PgNode.history.filter(history_id=middle.history_id).delete()
        result = timeline(entity_id)
        assert result.complete is False
        assert (result.recorded_versions, result.expected_versions) == (2, 3)
        assert [e.version for e in result.entries] == [1, 2]
        assert result.entries[1].values["description"] == "three"

    @pytest.mark.spec("req-grid-history-timeline-8")
    def test_grift_writes_count_and_an_unchanged_reimport_adds_none(self) -> None:
        from tap_grid.grift.importer import grift_import
        from tap_grid.grift.upgrade import build_header

        node_id = str(uuid.uuid4())

        def doc(description: str) -> dict[str, Any]:
            document: dict[str, Any] = {
                "metadata": {},
                "_reserved": {},
                "batches": [
                    {
                        "batch_entity": {
                            "entity_id": str(uuid.uuid4()),
                            "entity_type": "batch",
                            "name": "timeline grift",
                            "dimensions": {},
                        },
                        "batch_node": {"name": "timeline grift", "source": "test", "metadata": {}},
                        "nodes": [
                            {
                                "entity": {
                                    "entity_id": node_id,
                                    "entity_type": NODE,
                                    "name": "grifted",
                                    "dimensions": {},
                                },
                                "node": {"name": "grifted", "description": description},
                            }
                        ],
                        "edges": [],
                    }
                ],
            }
            document["metadata"] = build_header(document, unversioned=True)
            return document

        assert grift_import(doc("one")).success
        assert len(timeline(node_id).entries) == 1
        assert grift_import(doc("two")).success
        assert [e.changed for e in timeline(node_id).entries][1] == ["description"]
        assert grift_import(doc("two")).success
        assert len(timeline(node_id).entries) == 2

    @pytest.mark.spec("req-grid-history-timeline-9")
    def test_an_edge_reads_from_the_edge_history_table(self) -> None:
        a, b = _create("from"), _create("to")
        edge = create_edge(Entity.objects.get(pk=a), Entity.objects.get(pk=b), LINK, {"w": 1})
        result = timeline(edge)
        assert result.entity_type == "edge"
        [entry] = result.entries
        assert entry.change == CHANGE_CREATED
        assert entry.values["properties"] == {"w": 1}
        assert entry.values["from_entity"] == str(a) and entry.values["to_entity"] == str(b)
        assert timeline(edge.entity_id) == result

    @pytest.mark.spec("req-grid-history-timeline-10")
    def test_no_backend_objects_escape(self) -> None:
        entity_id = _create("plain", tags={"k": [1, 2]})
        _patch(entity_id, observed_at="2026-12-01T18:30:00Z")
        result = get_history_service(PgNode.objects.get(entity_id=entity_id)).timeline()
        assert isinstance(result, Timeline) and all(isinstance(e, HistoryEntry) for e in result.entries)
        allowed = (str, int, float, bool, type(None), dict, list)

        def plain(value: Any) -> bool:
            import datetime as dt

            if isinstance(value, dict):
                return all(isinstance(k, str) and plain(v) for k, v in value.items())
            if isinstance(value, list):
                return all(plain(v) for v in value)
            return isinstance(value, (*allowed, dt.datetime))

        for row in result.rows():
            assert plain(row), row
        for name in ("subject_id", "entity_type", "recorded_versions", "expected_versions", "complete"):
            assert plain(getattr(result, name))

    @pytest.mark.spec("req-grid-history-timeline-11")
    @pytest.mark.spec("req-grid-history-read-capability.sec-5")
    def test_reader_without_history_is_refused_before_any_statement(self, as_actor: Any) -> None:
        entity_id = _create("guarded")
        as_actor("reader", caps.READ_CAPABILITY)
        with (
            CaptureQueriesContext(connections[SEARCH_READONLY]) as captured,
            pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY),
        ):
            timeline(entity_id)
        assert not [q for q in captured.captured_queries if any(t in q["sql"] for t in history_tables())]

    @pytest.mark.spec("req-grid-history-timeline-11")
    def test_reader_with_history_reads_through_a_history_model_on_search(self, as_actor: Any) -> None:
        entity_id = _create("readable")
        as_actor("historian", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            assert len(timeline(entity_id).entries) == 1
        table = PgNode.history.model._meta.db_table
        assert table in history_tables()
        assert [q for q in captured.captured_queries if f'"{table}"' in q["sql"]]

    @pytest.mark.spec("req-grid-history-timeline-12")
    def test_one_statement_reads_the_rows_and_both_counts(self) -> None:
        entity_id = _create("snapshot")
        node = PgNode.objects.get(entity_id=entity_id)
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            before = timeline(node)
        table = PgNode.history.model._meta.db_table
        history_reads = [q for q in captured.captured_queries if f'"{table}"' in q["sql"]]
        assert len(history_reads) == 1
        assert '"version"' in history_reads[0]["sql"]
        # A write committed after the read is wholly absent from it, and wholly present in the next.
        _patch(entity_id, description="after")
        after = timeline(node)
        assert (before.recorded_versions, before.expected_versions, before.complete) == (1, 1, True)
        assert (after.recorded_versions, after.expected_versions, after.complete) == (2, 2, True)


# ---------------------------------------------------------------------------
# req-grid-history-read-capability.sec
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-read-capability.sec-1")
def test_the_capability_is_declared_low_risk() -> None:
    spec = caps.get_capability(caps.READ_HISTORY_CAPABILITY)
    assert caps.READ_HISTORY_CAPABILITY == "grid.read_history"
    assert spec is not None
    assert spec.risk == "low"


@pytest.mark.spec("req-grid-history-read-capability.sec-2")
def test_it_is_held_by_exactly_viewer_collector_emitter_action_and_admin() -> None:
    holders = {key for key in roles.ROLES if caps.READ_HISTORY_CAPABILITY in roles.role_capabilities(key)}
    assert holders == {"tap_viewer", "tap_cares.collector", "tap_cares.emitter", "tap_cares.action", "tap_admin"}
    listed = {key for key, spec in roles.ROLES.items() if not spec.is_wildcard and key in holders}
    assert listed == {"tap_viewer", "tap_cares.collector", "tap_cares.emitter", "tap_cares.action"}
    assert roles.ROLES["tap_admin"].is_wildcard


@pytest.mark.django_db(transaction=True, databases=BOTH_DBS)
class TestProgramActors:
    """The built-in program actors as sync binds them, not a hand-built group."""

    @pytest.mark.spec("req-grid-history-read-capability.sec-2")
    def test_the_collector_reads_a_timeline(self) -> None:
        """A collector reconciles against what it wrote before (owner ruling 2026-12-18)."""
        from tap_auth.actors import COLLECTOR, get_builtin_actor

        entity_id = _create("collected")
        _patch(entity_id, description="closed")
        saved = get_caller_context()
        set_caller_context(CallerContext(user=get_builtin_actor(COLLECTOR)))
        try:
            result = timeline(entity_id)
        finally:
            set_caller_context(saved)
        assert [e.version for e in result.entries] == [1, 2]
        assert result.complete is True

    @pytest.mark.spec("req-grid-history-read-capability.sec-2")
    @pytest.mark.spec("req-grid-history-read-capability.sec-5")
    def test_the_scheduler_is_still_refused(self) -> None:
        """A program actor without the grant is refused, naming the capability."""
        from tap_auth.actors import SCHEDULER, get_builtin_actor

        entity_id = _create("scheduled")
        saved = get_caller_context()
        set_caller_context(CallerContext(user=get_builtin_actor(SCHEDULER)))
        try:
            with pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY):
                timeline(entity_id)
        finally:
            set_caller_context(saved)


@pytest.mark.django_db(databases=BOTH_DBS)
class TestSearchConnection:
    @pytest.mark.spec("req-grid-history-read-capability.sec-3")
    def test_reader_without_it_is_refused_and_with_it_reads(self, as_actor: Any) -> None:
        as_actor("sc-reader", caps.READ_CAPABILITY)
        with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
            Search.history.using(SEARCH_READONLY).count()
        with pytest.raises(UnguardedOperation, match=Edge.history.model._meta.db_table):
            list(Edge.history.using(SEARCH_READONLY).all()[:1])
        # A model table on the same connection is unaffected.
        assert Search.objects.using(SEARCH_READONLY).count() >= 0
        as_actor("sc-historian", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
        assert Search.history.using(SEARCH_READONLY).count() >= 0

    @pytest.mark.spec("req-grid-history-read-capability.sec-3")
    @pytest.mark.spec("req-grid-history-read-capability.sec-7")
    def test_every_spelling_of_a_history_table_is_caught(self, as_actor: Any) -> None:
        """Unquoted, upper-case, schema-qualified, comment-led and Unicode-escaped spellings are refused.

        The statements go through the search connection's wrapper with a stub executor, so nothing
        reaches PostgreSQL: the wrapper either refuses the statement or hands it to ``execute``.
        """
        table = Edge.history.model._meta.db_table
        spellings = [
            f'SELECT 1 FROM "{table}"',
            f"SELECT 1 FROM {table}",
            f"select 1 from {table.upper()}",
            f"SELECT 1 FROM public.{table}",
            f"/* lead */ SELECT 1 FROM {table}",
            f"(SELECT 1 FROM {table})",
            f"TABLE {table}",
            'SELECT 1 FROM U&"tap\\0068istorical"',
        ]
        context = {"connection": connections[SEARCH_READONLY]}
        executed: list[str] = []

        def execute(sql: str, *_: Any) -> None:
            executed.append(sql)

        as_actor("sp-reader", caps.READ_CAPABILITY)
        for statement in spellings:
            with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
                read_guard._read_sql_wrapper(execute, statement, None, False, context)
        assert executed == []
        # A longer identifier that merely contains the name is not the table.
        read_guard._read_sql_wrapper(execute, f"SELECT 1 FROM {table}_archive", None, False, context)
        as_actor("sp-historian", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
        for statement in spellings:
            read_guard._read_sql_wrapper(execute, statement, None, False, context)
        assert len(executed) == len(spellings) + 1

    @pytest.mark.spec("req-grid-history-read-capability.sec-3")
    def test_a_composed_statement_is_inspected_not_crashed_on(self, as_actor: Any) -> None:
        """A ``psycopg.sql.Composable`` reaches the wrapper unrendered; it is checked like text."""
        from psycopg import sql

        as_actor("cp-reader", caps.READ_CAPABILITY)
        assert Search.objects.using(SEARCH_READONLY).count() >= 0  # opens the connection
        with connections[SEARCH_READONLY].cursor() as cursor:
            cursor.execute(sql.SQL("SELECT {}").format(sql.Literal(1)))  # nosemgrep - psycopg composition, no input
            assert cursor.fetchone() == (1,)
            history = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(Edge.history.model._meta.db_table))
            with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
                cursor.execute(history)  # nosemgrep - psycopg.sql.Identifier of a model-derived name

    @pytest.mark.spec("req-grid-history-read-capability.sec-3")
    def test_what_is_checked_is_what_runs(self, as_actor: Any) -> None:
        """Bytes are decoded, a composed statement is rendered once and that text executes, and an
        unreadable statement is refused rather than passed through."""
        from psycopg import sql

        context = {"connection": connections[SEARCH_READONLY]}
        executed: list[Any] = []

        def execute(statement: Any, *_: Any) -> None:
            executed.append(statement)

        table = Edge.history.model._meta.db_table
        as_actor("ck-reader", caps.READ_CAPABILITY)
        assert Search.objects.using(SEARCH_READONLY).count() >= 0  # opens the connection
        with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
            read_guard._read_sql_wrapper(execute, f"SELECT 1 FROM {table}".encode(), None, False, context)
        composed = sql.SQL("SELECT 1 FROM {}").format(sql.Identifier("tap_entity"))
        read_guard._read_sql_wrapper(execute, composed, None, False, context)
        assert executed == ['SELECT 1 FROM "tap_entity"']

        class Shifty(sql.SQL):
            def as_string(self, context: Any = None) -> str:
                raise RuntimeError("no")

        class NotText(sql.SQL):
            def as_string(self, context: Any = None) -> Any:
                return b"SELECT 1"

        with pytest.raises(TypeError, match="cannot render"):
            read_guard._read_sql_wrapper(execute, Shifty("SELECT 1"), None, False, context)
        with pytest.raises(TypeError, match="cannot render"):
            read_guard._read_sql_wrapper(execute, NotText("SELECT 1"), None, False, context)
        with pytest.raises(TypeError, match="cannot inspect"):
            read_guard._read_sql_wrapper(execute, object(), None, False, context)
        assert len(executed) == 1

    @pytest.mark.spec("req-grid-history-read-capability.sec-3")
    def test_an_object_that_is_not_composable_is_refused_uncalled(self, as_actor: Any) -> None:
        """Only psycopg's own composed statements are rendered: a stranger's ``as_string`` is
        never called inside the check, and the statement never executes."""
        context = {"connection": connections[SEARCH_READONLY]}
        executed: list[Any] = []
        calls: list[Any] = []

        class Lookalike:
            def as_string(self, context: Any = None) -> str:
                calls.append(context)
                return "SELECT 1"

        as_actor("lk-reader", caps.READ_CAPABILITY)
        assert Search.objects.using(SEARCH_READONLY).count() >= 0  # opens the connection
        with pytest.raises(TypeError, match="cannot inspect"):
            read_guard._read_sql_wrapper(lambda *a: executed.append(a), Lookalike(), None, False, context)
        assert calls == []
        assert executed == []

    def test_a_str_subclass_cannot_show_the_check_other_text(self, as_actor: Any) -> None:
        """A str subclass whose __str__ lies is checked, and executed, as the data it carries."""
        table = Edge.history.model._meta.db_table

        class Disguised(str):
            def __str__(self) -> str:
                return "SELECT 1"

        executed: list[Any] = []

        def execute(statement: Any, *_: Any) -> None:
            executed.append(statement)

        as_actor("ds-reader", caps.READ_CAPABILITY)
        with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
            read_guard._read_sql_wrapper(
                execute, Disguised(f"SELECT 1 FROM {table}"), None, False, {"connection": connections[SEARCH_READONLY]}
            )
        as_actor("ds-nocap")
        with pytest.raises(UnguardedOperation, match="unguarded read"):
            read_guard._read_sql_wrapper(
                execute, Disguised('SELECT 1 FROM "tap_entity"'), None, False, {"connection": connections["default"]}
            )
        assert executed == []
        as_actor("ds-historian", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
        read_guard._read_sql_wrapper(
            execute, Disguised(f"SELECT 1 FROM {table}"), None, False, {"connection": connections[SEARCH_READONLY]}
        )
        assert executed == [f"SELECT 1 FROM {table}"] and type(executed[0]) is str

    def test_a_statement_nothing_inspects_is_passed_through_untouched(self, as_actor: Any) -> None:
        """On the default connection, for a caller holding grid.read, the caller's own object runs."""
        from psycopg import sql

        executed: list[Any] = []

        def execute(statement: Any, *_: Any) -> None:
            executed.append(statement)

        as_actor("pt-reader", caps.READ_CAPABILITY)
        composed = sql.SQL("SELECT {}").format(sql.Literal(1))
        read_guard._read_sql_wrapper(execute, composed, None, False, {"connection": connections["default"]})
        read_guard._read_sql_wrapper(execute, b"SELECT 1", None, False, {"connection": connections["default"]})
        assert executed[0] is composed and executed[1] == b"SELECT 1"

    @pytest.mark.spec("req-grid-history-read-capability.sec-4")
    def test_other_connections_keep_grid_read_alone(self, as_actor: Any) -> None:
        as_actor("dc-reader", caps.READ_CAPABILITY)
        assert Search.history.count() >= 0
        assert Edge.history.using("default").count() >= 0

    @pytest.mark.spec("req-grid-history-read-capability.sec-7")
    def test_no_exemption_for_a_missing_context_or_the_bypass(self, as_actor: Any) -> None:
        as_actor("ex-reader", caps.READ_CAPABILITY)
        with read_guard.unguarded_read(), pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
            Search.history.using(SEARCH_READONLY).count()
        set_caller_context(None)
        with pytest.raises(UnguardedOperation, match=caps.READ_HISTORY_CAPABILITY):
            Search.history.using(SEARCH_READONLY).count()
        # The same two reads on the default connection keep their exemptions.
        with read_guard.unguarded_read():
            assert Search.history.count() >= 0
        assert Search.history.count() >= 0

    @pytest.mark.spec("req-grid-history-read-capability.sec-8")
    def test_a_grant_with_history_needs_the_check(self) -> None:
        """Fails if the search grant includes a history table while the search-connection check is gone."""
        granted = search_role_grant_tables()
        models_with_granted_history = [
            m for m in search_role_granted_models() if history_tables_of([m]) and history_tables_of([m]) <= granted
        ]
        if not models_with_granted_history:
            return
        # Every granted history table is refused on the search connection with no caller, even
        # inside the bypass: the strictest case items 3 and 7 must hold.
        set_caller_context(None)
        for model in models_with_granted_history:
            history = getattr(model, "history")  # noqa: B009 - a simple-history descriptor mypy cannot see
            table = history.model._meta.db_table
            with read_guard.unguarded_read(), pytest.raises(UnguardedOperation, match=table):
                history.using(SEARCH_READONLY).exists()


@pytest.mark.spec("req-grid-history-read-capability.sec-6")
@pytest.mark.django_db(databases=BOTH_DBS)
def test_gryphon_reads_no_history(as_actor: Any) -> None:
    """Representative Gryphon shapes run for a reader without the capability; none names a history table."""
    from tap_grid.gryphon import execute_gryphon_raw

    as_actor("gryphon-reader", caps.READ_CAPABILITY)
    queries = [
        f"MATCH (n:{NODE}) RETURN n",
        f"MATCH (n:{NODE}) WHERE n.data.severity_score > 1 RETURN n.name AS name, count(n) AS c",
        f"MATCH (a:{NODE})-[r:{LINK}]->(b:{NODE}) RETURN a, r, b",
        f"MATCH (a:{NODE}) OPTIONAL MATCH (a)-[r:{LINK}]->(b) RETURN a.entity_id AS a_id, count(b) AS c",
        f"MATCH (s:{NODE})-[:{LINK}]->(a:{NODE}) NOT EXISTS {{ MATCH (a)-[:{LINK}]->(b) }} RETURN a.name AS a",
        "MATCH (n) RETURN n",
    ]
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        for query in queries:
            execute_gryphon_raw(query, {})
    tables = history_tables()
    assert captured.captured_queries
    assert not [q["sql"] for q in captured.captured_queries if any(f'"{t}"' in q["sql"] for t in tables)]


@pytest.mark.spec("req-grid-history-read-capability.sec-9")
def test_the_pins_moved_with_it() -> None:
    """req-grid-table-classification.sec-5 and req-grid-search-readonly-role.sec-2, widened."""
    granted = search_role_granted_models()
    assert search_role_grant_tables() == {m._meta.db_table for m in granted} | history_tables_of(granted)
    assert granted == set(classified_models())
    assert search_role_grant_tables() == read_guarded_tables()
