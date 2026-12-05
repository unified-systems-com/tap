"""The harness's baseline is committed once per test database, not re-seeded in each test (tap#1280).

The auth bootstrap and the dimension vocabulary are baseline data every DB test inherits. Written
once, as the test database is set up, they are committed rows any connection can see. Written
lazily by ``default_caller_context`` inside the test's own transaction (what happened while the
session ``django_db_setup`` override was shadowed by pytest-django's), they are visible only to the
test's connection and are rolled back with it, so every DB test paid ~1.6 s to seed them again.

So the probe is a second connection: it sees committed rows only.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap.pytest_harness import _CORE_TAP_META, _tap_test_key


@pytest.fixture
def outside_connection() -> Iterator[Any]:
    """A fresh connection to the test database, outside the test's transaction."""
    from django.db import DEFAULT_DB_ALIAS, connections

    connection = connections.create_connection(DEFAULT_DB_ALIAS)
    try:
        yield connection
    finally:
        connection.close()


def _committed(connection: Any, model: Any, **where: Any) -> bool:
    from psycopg import sql

    clauses = sql.SQL(" AND ").join(
        sql.SQL("{} = %s").format(sql.Identifier(model._meta.get_field(k).column)) for k in where
    )
    query = sql.SQL("SELECT 1 FROM {} WHERE {} LIMIT 1").format(sql.Identifier(model._meta.db_table), clauses)
    with connection.cursor() as cursor:
        cursor.execute(query, list(where.values()))  # nosemgrep  # nosec B608 — names quoted by psycopg.sql.Identifier
        return cursor.fetchone() is not None


@pytest.mark.django_db
@pytest.mark.spec("req-tap-test-fixtures-5")
class TestBaselineIsCommittedOnce:
    def test_dimension_vocabulary_is_committed_outside_the_test(self, outside_connection):
        from tap_grid.models import Dimension

        assert Dimension.all_objects.filter(entity_id=_CORE_TAP_META).exists()  # the test sees it either way
        assert _committed(outside_connection, Dimension, entity_id=_CORE_TAP_META), (
            "the dimension vocabulary exists only inside this test's transaction: the once-per-database "
            "seed did not run, and default_caller_context re-seeded it for this test (tap#1280)"
        )

    def test_test_actor_is_committed_outside_the_test(self, outside_connection):
        from django.contrib.auth import get_user_model

        assert _committed(outside_connection, get_user_model(), tap_builtin_key=_tap_test_key()), (
            "the tap_test actor exists only inside this test's transaction: the once-per-database "
            "auth bootstrap did not run (tap#1280)"
        )


@pytest.mark.spec("req-tap-test-fixtures-5")
def test_the_seed_rides_setup_databases_not_a_shadowable_fixture():
    """The seed is attached to the call that makes the test databases, so no fixture can shadow it."""
    import django.test.utils as test_utils

    assert getattr(test_utils.setup_databases, "tap_seeded", False)


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-test-fixtures-5")
class TestTheTypeCatalogSurvivesAFlush:
    """A transactional test's flush empties the type catalog with every other table.

    The once-per-database seed registers core's types before any batch exists. The per-test heal
    put back the actor and the dimension vocabulary (which writes a batch) but not the catalog, so
    for the rest of that worker's session a type declared above version 1 had no catalog row and
    rows of its own: the comparison a skipped start owes read ``batch`` as version 1 and refused
    it. Under xdist a flushing test can run before a non-transactional one, so which test failed
    depended on how the tests were shared out.
    """

    def test_a_transactional_test_runs_and_its_flush_follows(self) -> None:
        from tap_grid.models import EntityType

        assert EntityType.objects.filter(slug="batch").exists()

    def test_the_next_test_finds_core_types_registered_at_their_declared_versions(self) -> None:
        from tap_grid import model_version as mv
        from tap_grid.models import Batch

        assert mv.applied_version("batch") == mv.declared_version(Batch)
        mv._start_incomplete = True
        try:
            assert [d.type_slug for d in mv.disagreements(["batch"])] == []
        finally:
            mv._start_incomplete = False
            mv._pending.pop("batch", None)
