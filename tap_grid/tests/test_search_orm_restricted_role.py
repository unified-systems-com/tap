"""ORM and Gryphon searches run through the least-privilege search role (req-grid-search-orm-8).

The suite runs ``search_readonly`` as the app role (tap/test_settings.py), so an ORM search
that reaches a non-TAP table passes here and is denied only on a real deployment, where the
alias authenticates as ``tap_search_ro``. These tests close that gap: they set the role on the
search connection with ``SET ROLE``, run the searches the way the executor runs them, and assert
that the routes into non-TAP tables are denied by PostgreSQL while a TAP-only search still runs.

A denial here is SQLSTATE 42501 from PostgreSQL, the same denial the broad permission-denied
Flaw watches for (tap_grid.db_permission_guard).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.conf import settings
from django.db import ProgrammingError, connections

from tap_grid.gryphon import execute_gryphon_raw
from tap_grid.models import Search
from tap_grid.orm_compiler import compile_orm_query
from tap_grid.search_role import provision_search_role, search_role_name

_SEARCH_ALIAS = "search_readonly"


def _provision() -> None:
    conn = connections["default"]
    provision_search_role(
        conn,
        password=settings.SEARCH_READONLY_PASSWORD,
        database=conn.settings_dict["NAME"],
        gucs=settings.SEARCH_ROLE_GUCS,
    )


@contextmanager
def _as_search_role() -> Iterator[None]:
    """Run the enclosed searches on the search alias as the restricted role, then restore."""
    conn = connections[_SEARCH_ALIAS]
    with conn.cursor() as cur:
        # set_config is SET ROLE for the session, with the role name bound as a parameter.
        cur.execute("SELECT set_config('role', %s, false)", [search_role_name()])
    try:
        yield
    finally:
        with conn.cursor() as cur:
            cur.execute("RESET ROLE")


def _orm(root: str, definition: dict[str, Any]) -> Search:
    return Search(name="restricted-role proof", search_type="orm", root=root, definition=definition)


@pytest.mark.spec("req-grid-search-orm-8")
@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestNonTapRoutesDeniedByTheRole:
    """Each route into a non-TAP table fails under the restricted role, at the database."""

    @pytest.fixture(autouse=True)
    def _role(self):
        _provision()

    def test_filter_through_batch_into_the_user_table_is_denied(self):
        with _as_search_role(), pytest.raises(ProgrammingError, match="permission denied"):
            compile_orm_query(
                _orm("node", {"filters": {"batch__actor__username": "nobody"}}), _SEARCH_ALIAS, limit=10, offset=0
            )

    def test_order_by_into_the_user_table_is_denied(self):
        with _as_search_role(), pytest.raises(ProgrammingError, match="permission denied"):
            compile_orm_query(
                _orm("node", {"filters": {}, "order_by": ["batch__actor__password"]}),
                _SEARCH_ALIAS,
                limit=10,
                offset=0,
            )

    def test_hop_endpoint_filter_into_the_user_table_is_denied(self):
        # The endpoint query runs only when the hop reaches an endpoint, so the test makes one:
        # a root with a LINKS_TO edge to a second node. (With no endpoints, Django never sends
        # the endpoint query, so no denial would be possible and none would be a pass.)
        from tap_plugin.grid_fixtures.models import Unconstrained

        from tap_grid.tests.test_search_orm import _make_edge

        root = Unconstrained.objects.create(description="hop root")
        target = Unconstrained.objects.create(description="hop target")
        _make_edge(root.entity, target.entity, edge_type="LINKS_TO")
        hop = {"direction": "out", "edge_type": "LINKS_TO", "target_filters": {"batch__actor__is_staff": True}}
        definition = {"filters": {"entity_type": "grid_fixtures__unconstrained"}, "hops": [hop]}
        with _as_search_role(), pytest.raises(ProgrammingError, match="permission denied"):
            compile_orm_query(_orm("node", definition), _SEARCH_ALIAS, limit=10, offset=0)

    def test_edge_root_through_the_endpoint_into_the_user_table_is_denied(self):
        with _as_search_role(), pytest.raises(ProgrammingError, match="permission denied"):
            compile_orm_query(
                _orm("edge", {"filters": {"from_entity__batch__actor__email__isnull": False}}),
                _SEARCH_ALIAS,
                limit=10,
                offset=0,
            )

    def test_filter_through_batch_into_batch_events_is_denied(self):
        with _as_search_role(), pytest.raises(ProgrammingError, match="permission denied"):
            compile_orm_query(
                _orm("node", {"filters": {"batch__events__id__isnull": False}}), _SEARCH_ALIAS, limit=10, offset=0
            )


@pytest.mark.spec("req-grid-search-orm-8")
@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestTapOnlyRoutesRunUnderTheRole:
    """The control: a TAP-only search still runs as the restricted role, so the denials are real."""

    @pytest.fixture(autouse=True)
    def _role(self):
        _provision()

    def test_tap_only_orm_search_runs(self):
        with _as_search_role():
            result = compile_orm_query(
                _orm("node", {"filters": {"batch__entity__entity_type": "grid_fixtures__constrained_source"}}),
                _SEARCH_ALIAS,
                limit=10,
                offset=0,
            )
        assert "nodes" in result

    def test_tap_only_gryphon_query_runs(self):
        with _as_search_role():
            result = execute_gryphon_raw("MATCH (n:grid_fixtures__node) RETURN n.name AS label", {})
        assert "nodes" in result
