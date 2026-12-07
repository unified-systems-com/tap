"""Request-scoped batch provenance (tap_grid.batch_provenance; owner rulings 2026-12-06, Q13a and Q13b)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tap_grid import batch_provenance as bp
from tap_grid.batch import create_batch
from tap_grid.caller_context import _reserved_batch_metadata_keys

pytestmark = pytest.mark.django_db

KEY = "test_owner.provenance"
OTHER = "other_owner.provenance"


@pytest.fixture(autouse=True)
def reserved() -> Iterator[None]:
    _reserved_batch_metadata_keys[KEY] = "test_owner"
    _reserved_batch_metadata_keys[OTHER] = "other_owner"
    try:
        yield
    finally:
        _reserved_batch_metadata_keys.pop(KEY, None)
        _reserved_batch_metadata_keys.pop(OTHER, None)


@pytest.mark.spec("req-grid-service-batch-request-provenance-1")
def test_only_the_owner_of_a_reserved_key_may_open_it() -> None:
    with pytest.raises(ValueError, match="not reserved"), bp.batch_provenance("someone_else", KEY, {"a": 1}):
        pass
    with pytest.raises(ValueError, match="not reserved"), bp.batch_provenance("test_owner", "unreserved.key", {"a": 1}):
        pass


@pytest.mark.spec("req-grid-service-batch-request-provenance-1")
def test_nested_owners_add_and_the_same_key_twice_is_refused() -> None:
    with bp.batch_provenance("test_owner", KEY, {"a": 1}), bp.batch_provenance("other_owner", OTHER, {"b": 2}):
        assert bp.current() == {KEY: {"a": 1}, OTHER: {"b": 2}}
        with pytest.raises(ValueError, match="already open"), bp.batch_provenance("test_owner", KEY, {"a": 2}):
            pass
    assert bp.current() == {}


def test_a_value_a_batch_cannot_store_is_refused() -> None:
    with pytest.raises(TypeError), bp.batch_provenance("test_owner", KEY, {"bad": object()}):
        pass


@pytest.mark.spec("req-grid-service-batch-request-provenance-2")
def test_every_batch_created_while_open_carries_it() -> None:
    with bp.batch_provenance("test_owner", KEY, {"request_id": "r1"}):
        inside = create_batch(source="test", name="inside", description="d", metadata={"note": "kept"})
    outside = create_batch(source="test", name="outside", description="d")
    assert inside.metadata == {"note": "kept", KEY: {"request_id": "r1"}}
    assert KEY not in outside.metadata


@pytest.mark.spec("req-grid-service-batch-request-provenance-3")
def test_joining_a_batch_created_without_the_same_provenance_is_refused() -> None:
    """Q13b: a credentialed request writes only into batches it creates."""
    elsewhere = create_batch(source="test", name="elsewhere", description="d")
    with bp.batch_provenance("test_owner", KEY, {"request_id": "r1"}):
        own = create_batch(source="test", name="own", description="d")
        bp.refuse_foreign_join(str(own.entity_id))  # its own batch: allowed
        bp.refuse_foreign_join("00000000-0000-0000-0000-000000000000")  # not yet created: allowed
        with pytest.raises(bp.ForeignBatchJoinError, match="Q13b"):
            bp.refuse_foreign_join(str(elsewhere.entity_id))
    with bp.batch_provenance("test_owner", KEY, {"request_id": "r2"}), pytest.raises(bp.ForeignBatchJoinError):
        bp.refuse_foreign_join(str(own.entity_id))  # another request's batch
    bp.refuse_foreign_join(str(elsewhere.entity_id))  # nothing open: no rule applies


@pytest.mark.spec("req-grid-service-batch-request-provenance-5")
def test_reopened_restores_recorded_provenance_and_skips_unreserved_keys() -> None:
    """Q13c: a worker re-opens what a run's job recorded; a key nobody reserves now opens nothing."""
    with bp.reopened({KEY: {"client_id": "c1"}, "nobody.reserved": {"x": 1}}):
        assert bp.current() == {KEY: {"client_id": "c1"}}
    assert bp.current() == {}
    with bp.reopened({}):
        assert bp.current() == {}


@pytest.mark.spec("req-grid-service-batch-request-provenance-5")
def test_reopened_runs_under_exactly_the_recorded_provenance() -> None:
    """A worker's provenance is its job's: what the surrounding request has open is set aside, then restored."""
    with bp.batch_provenance("test_owner", KEY, {"client_id": "c1"}):
        with bp.reopened({KEY: {"client_id": "c2"}}):
            assert bp.current() == {KEY: {"client_id": "c2"}}
        with bp.reopened({}):
            assert bp.current() == {}, "an unstamped job's clean-up run inline is not the request's"
        assert bp.current() == {KEY: {"client_id": "c1"}}


@pytest.mark.spec("req-grid-service-batch-request-provenance-3")
def test_a_request_joins_its_own_batch_through_write_batch_even_with_a_tuple_value() -> None:
    """The open value is held as stored, so the batch the request minted compares equal when it joins again."""
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    prior = get_caller_context()
    assert prior is not None

    def op(name: str) -> WriteOperation:
        return WriteOperation(verb="create_node", type_slug="grid_fixtures__constrained_source", payload={"name": name})

    elsewhere = create_batch(source="test", name="elsewhere", description="d")
    import sys

    # A tuple reads back as a list, and the largest float reads back from jsonb as an integer: neither
    # may make a request a stranger to its own batch.
    with bp.batch_provenance("test_owner", KEY, {"scopes": ("grid.read",), "big": sys.float_info.max}):
        first = write_batch(
            [op("A")], caller_context=CallerContext(user=prior.user, batch_name="mine", batch_description="minted")
        )
        assert first.success, first.errors
        own_id = str(first.batch_id)
        again = write_batch([op("B")], caller_context=CallerContext(user=prior.user, batch_id=own_id))
        assert again.success, again.errors
        with pytest.raises(bp.ForeignBatchJoinError, match="Q13b"):
            write_batch([op("C")], caller_context=CallerContext(user=prior.user, batch_id=str(elsewhere.entity_id)))


@pytest.mark.spec("req-grid-service-batch-request-provenance-2")
def test_what_a_caller_reads_is_detached_from_what_later_writes_carry() -> None:
    with bp.batch_provenance("test_owner", KEY, {"client": {"id": "c1"}}):
        bp.current()[KEY]["client"]["id"] = "forged"
        stamped = bp.stamp({})
        stamped[KEY]["client"]["id"] = "forged too"
        assert bp.current() == {KEY: {"client": {"id": "c1"}}}
