"""`CallerContext.batch_metadata`: the metadata a service write's minted batch carries.

Spec: tap_grid/specs/spec-grid-service-batch.md (req-grid-service-batch-caller-metadata).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from tap_grid import caller_context as seam
from tap_grid.batch import create_batch, get_batch
from tap_grid.caller_context import (
    CallerContext,
    get_caller_context,
    reserve_batch_metadata_keys,
    reserved_batch_metadata_keys,
    set_caller_context,
    supplying_reserved_batch_metadata,
)
from tap_grid.exceptions import ReservedBatchMetadataKeyError
from tap_grid.models import Batch, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import create_node, write_batch

pytestmark = pytest.mark.django_db

OWNER, OTHER = "test_owner", "test_other_owner"
TYPE = "grid_fixtures__constrained_source"


@pytest.fixture
def reserved(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Two owners with one key each, for this test only."""
    monkeypatch.setattr(seam, "_reserved_batch_metadata_keys", dict(seam._reserved_batch_metadata_keys))
    reserve_batch_metadata_keys(OWNER, ["owner_statement"])
    reserve_batch_metadata_keys(OTHER, ["other_statement"])
    yield


def _op(name: str = "A") -> WriteOperation:
    return WriteOperation(verb="create_node", type_slug=TYPE, payload={"name": name})


def _minting(**fields: Any) -> CallerContext:
    """A context of the test's actor that mints: no batch id, a label of its own, and `fields`."""
    prior = get_caller_context()
    assert prior is not None
    return CallerContext(user=prior.user, batch_name="metadata test", batch_description="a minted batch", **fields)


def _metadata(batch_id: str) -> dict[str, Any]:
    batch = get_batch(batch_id)
    assert batch is not None
    return dict(batch.metadata)


class TestMinted:
    @pytest.mark.spec("req-grid-service-batch-caller-metadata-1")
    def test_a_minted_batch_carries_the_contexts_metadata(self):
        given = {"purpose": "a report", "nested": {"n": 1, "list": [1, "two"]}}
        result = write_batch([_op()], caller_context=_minting(batch_metadata=given))
        assert result.success, result.errors
        assert _metadata(result.batch_id) == given
        given["purpose"] = "changed after the write"
        assert _metadata(result.batch_id)["purpose"] == "a report"

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-1")
    def test_a_context_with_none_mints_a_batch_with_no_metadata(self):
        result = write_batch([_op()], caller_context=_minting())
        assert result.success and _metadata(result.batch_id) == {}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-1")
    def test_a_single_operation_verb_carries_it_too(self):
        result = create_node(TYPE, {"name": "A"}, caller_context=_minting(batch_metadata={"purpose": "one node"}))
        assert result.success, result.errors
        assert result.entity_id is not None
        batch_id = Entity.objects.get(pk=result.entity_id).last_changed_batch_id
        assert _metadata(str(batch_id)) == {"purpose": "one node"}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-1")
    def test_the_ambient_context_is_the_writes_own_when_it_is_passed_none(self):
        prior = get_caller_context()
        assert prior is not None
        set_caller_context(replace(_minting(batch_metadata={"purpose": "ambient"}), batch_id=None))
        try:
            result = write_batch([_op()])
        finally:
            set_caller_context(prior)
        assert result.success and _metadata(result.batch_id) == {"purpose": "ambient"}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
    @pytest.mark.parametrize("key", ["job", "action", "write_engine"])
    def test_a_reserved_key_on_the_ambient_context_is_refused_when_the_write_is_passed_none(self, key: str):
        """`write_batch` takes the ambient context as its own before it checks the metadata.

        So a write passed no context is held to the same refusal, on a mint and on a join, and an
        ambient key nobody reserved is applied (the test above).
        """
        prior = get_caller_context()
        assert prior is not None
        before = Batch.objects.count()
        set_caller_context(replace(_minting(batch_metadata={key: {"entity_id": "x"}}), batch_id=None))
        try:
            with pytest.raises(ReservedBatchMetadataKeyError):
                write_batch([_op()])
        finally:
            set_caller_context(prior)
        assert Batch.objects.count() == before and not Entity.objects.filter(entity_type=TYPE).exists()
        existing = create_batch(name="opened elsewhere", description="by its owner")
        set_caller_context(
            CallerContext(user=prior.user, batch_id=str(existing.entity_id), batch_metadata={key: {"entity_id": "x"}})
        )
        try:
            with pytest.raises(ReservedBatchMetadataKeyError):
                write_batch([_op()])
        finally:
            set_caller_context(prior)
        assert _metadata(str(existing.entity_id)) == {} and not Entity.objects.filter(entity_type=TYPE).exists()

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-5")
    def test_an_explicit_context_does_not_inherit_the_ambient_metadata(self):
        prior = get_caller_context()
        assert prior is not None
        set_caller_context(replace(prior, batch_metadata={"purpose": "ambient"}))
        try:
            result = write_batch([_op()], caller_context=_minting())
        finally:
            set_caller_context(prior)
        assert result.success and _metadata(result.batch_id) == {}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-1")
    @pytest.mark.parametrize("bad", [["a"], "text", {1: "a"}])
    def test_metadata_that_is_not_a_mapping_with_string_keys_is_refused(self, bad: Any):
        before = Batch.objects.count()
        with pytest.raises(TypeError, match="mapping with string keys"):
            write_batch([_op()], caller_context=_minting(batch_metadata=bad))
        assert Batch.objects.count() == before


class TestValues:
    """A value a batch's JSON column cannot store fails the write before anything is written."""

    @staticmethod
    def _unstorable() -> list[tuple[str, Any]]:
        from datetime import UTC, datetime

        circular: dict[str, Any] = {}
        circular["itself"] = circular
        return [
            ("an object", object()),
            ("a set", {"a", "b"}),
            ("bytes", b"raw"),
            ("a datetime", datetime(2026, 12, 5, tzinfo=UTC)),
            ("NaN", float("nan")),
            ("infinity", float("inf")),
            ("nested, in a list", {"deep": [1, {"deeper": object()}]}),
            ("a mapping keyed by a tuple", {("a", "b"): 1}),
            ("a mapping that holds itself", circular),
        ]

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    @pytest.mark.parametrize("case", range(9))
    def test_a_minting_write_is_refused_before_any_write(self, case: int):
        what, value = self._unstorable()[case]
        before = (Batch.objects.count(), Entity.objects.count())
        with pytest.raises(TypeError, match="cannot store as JSON") as refused:
            write_batch([_op()], caller_context=_minting(batch_metadata={"purpose": "fine", "bad": value}))
        assert "nothing was written" in str(refused.value), what
        assert (Batch.objects.count(), Entity.objects.count()) == before, what

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    def test_a_joining_write_is_refused_too_and_the_joined_batch_is_untouched(self):
        existing = create_batch(name="opened elsewhere", description="by its owner", metadata={"owner": "kept"})
        joining = CallerContext(
            user=_minting().user, batch_id=str(existing.entity_id), batch_metadata={"bad": object()}
        )
        with pytest.raises(TypeError, match="cannot store as JSON"):
            write_batch([_op()], caller_context=joining)
        assert _metadata(str(existing.entity_id)) == {"owner": "kept"}
        assert not Entity.objects.filter(entity_type=TYPE).exists()

    @staticmethod
    def _jsonb_refused() -> list[tuple[str, Any]]:
        """Values Python encodes and PostgreSQL's jsonb refuses (each tried against the stack's database)."""
        return [
            ("NUL in a string", "x\x00y"),
            ("NUL in a key", {"k\x00": 1}),
            ("NUL deep in a list in a mapping", {"a": [1, {"b": ["fine", "\x00"]}]}),
            ("a lone high surrogate", "\ud800"),
            ("a lone low surrogate", "tail\udc00"),
            ("a lone surrogate in a key", {"\ud800": 1}),
            ("a reversed surrogate pair", "\udc00\ud800"),
        ]

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    @pytest.mark.parametrize("case", range(7))
    def test_a_value_the_database_refuses_is_refused_before_any_write_on_a_mint_and_on_a_join(self, case: int):
        what, value = self._jsonb_refused()[case]
        before = (Batch.objects.count(), Entity.objects.count())
        with pytest.raises(TypeError, match="cannot store as JSON in the database") as refused:
            write_batch([_op()], caller_context=_minting(batch_metadata={"purpose": "fine", "bad": value}))
        assert "nothing was written" in str(refused.value), what
        assert "\x00" not in str(refused.value) and "ud800" not in str(refused.value), "the value is not echoed"
        assert (Batch.objects.count(), Entity.objects.count()) == before, what
        existing = create_batch(name="opened elsewhere", description="by its owner", metadata={"owner": "kept"})
        joining = CallerContext(user=_minting().user, batch_id=str(existing.entity_id), batch_metadata={"bad": value})
        with pytest.raises(TypeError, match="cannot store as JSON in the database"):
            write_batch([_op()], caller_context=joining)
        assert _metadata(str(existing.entity_id)) == {"owner": "kept"}, what
        assert not Entity.objects.filter(entity_type=TYPE).exists(), what

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    def test_an_integer_past_the_databases_numeric_range_is_refused_and_the_largest_it_holds_is_not(self):
        """10**131072 - 1 is stored by jsonb and 10**131072 is not: the database's bound, read off it."""
        import sys

        from tap_grid.caller_context import _jsonb_refusal

        limit = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)  # the interpreter's own conversion limit is not what is under test
        try:
            assert _jsonb_refusal({"n": [10**131072 - 1, -(10**131072 - 1)]}) == ""
            assert "131072 digits" in _jsonb_refusal({"n": {"deep": [10**131072]}})
            assert "131072 digits" in _jsonb_refusal({"n": -(10**131072)})
            before = (Batch.objects.count(), Entity.objects.count())
            with pytest.raises(TypeError, match="in the database"):
                write_batch([_op()], caller_context=_minting(batch_metadata={"n": 10**131072}))
            assert (Batch.objects.count(), Entity.objects.count()) == before
        finally:
            sys.set_int_max_str_digits(limit)
        # With the interpreter's limit in place such an integer does not even encode: refused all the same.
        with pytest.raises(TypeError, match="cannot store as JSON"):
            write_batch([_op()], caller_context=_minting(batch_metadata={"n": 10**131072}))
        assert (Batch.objects.count(), Entity.objects.count()) == before

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    def test_the_odd_values_the_database_does_hold_are_stored_as_given(self):
        metadata = {
            "control characters": "\x01\x1f\x7f",
            "noncharacters": "\uffff\ufffe",
            "astral": "\U0001f600",
            "": "an empty key",
            "big": 10**400,
            "floats": [1.5, 5e-324],
            "true is not an integer here": True,
        }
        result = write_batch([_op()], caller_context=_minting(batch_metadata=metadata))
        assert result.success and _metadata(result.batch_id) == metadata
        # The largest float is stored too. The database holds it as an exact number, so it reads
        # back as the integer of the same magnitude, not as the float that was given.
        largest = write_batch([_op("B")], caller_context=_minting(batch_metadata={"largest": 1e308}))
        assert largest.success and _metadata(largest.batch_id) == {"largest": 10**308}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
    def test_every_json_value_is_stored_as_given_whatever_its_size_or_depth(self):
        deep: Any = "leaf"
        for _ in range(60):
            deep = {"down": [deep]}
        metadata = {
            "text": "x" * 200_000,
            "number": 1.5,
            "whole": 7,
            "flag": True,
            "nothing": None,
            "list": list(range(5000)),
            "deep": deep,
        }
        result = write_batch([_op()], caller_context=_minting(batch_metadata=metadata))
        assert result.success and _metadata(result.batch_id) == metadata


class TestJoined:
    @pytest.mark.spec("req-grid-service-batch-caller-metadata-2")
    def test_a_write_that_joins_an_existing_batch_ignores_the_metadata(self):
        existing = create_batch(name="opened elsewhere", description="by its owner", metadata={"owner": "kept"})
        joining = replace(_minting(batch_metadata={"purpose": "ignored", "owner": "overwritten?"}), batch_id=None)
        joining = replace(joining, batch_id=str(existing.entity_id), batch_name=None, batch_description=None)
        result = write_batch([_op()], caller_context=joining)
        assert result.success and result.batch_id == str(existing.entity_id)
        assert _metadata(result.batch_id) == {"owner": "kept"}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
    def test_a_reserved_key_is_refused_on_a_join_as_well(self, reserved: None):
        existing = create_batch(name="opened elsewhere", description="by its owner")
        joining = CallerContext(
            user=_minting().user, batch_id=str(existing.entity_id), batch_metadata={"owner_statement": "forged"}
        )
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([_op()], caller_context=joining)
        assert _metadata(str(existing.entity_id)) == {} and not Entity.objects.filter(entity_type=TYPE).exists()


class TestReserved:
    @pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
    def test_a_caller_setting_a_reserved_key_is_refused_and_nothing_is_written(self, reserved: None):
        before = Batch.objects.count()
        with pytest.raises(ReservedBatchMetadataKeyError) as refused:
            write_batch(
                [_op()], caller_context=_minting(batch_metadata={"owner_statement": "forged", "purpose": "fine"})
            )
        assert "owner_statement" in str(refused.value) and OWNER in str(refused.value)
        assert "forged" not in str(refused.value)
        assert Batch.objects.count() == before and not Entity.objects.filter(entity_type=TYPE).exists()

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
    @pytest.mark.parametrize(
        "key",
        [
            "action",
            "run_configuration",
            "collector",
            "job",
            "emitter",
            "receiver",
            "reception",
            "arm_reconcile",
            "schedule_write",
        ],
    )
    def test_the_run_identity_keys_are_reserved_when_the_apps_load(self, key: str):
        """`tap_cares` reserves them at `ready()`: no test fixture put them there.

        `job`, `emitter`, `receiver` and `reception` are reserved ahead of the code that writes them, so no
        caller can set one in the meantime, on a batch it mints or on one it joins. `arm_reconcile`
        is the arming's audit record, which core writes on a batch of its own.
        """
        from tap_cares import run_record, services

        assert set(run_record.RESERVED_BATCH_KEYS) == {
            "action",
            "run_configuration",
            "collector",
            "job",
            "emitter",
            "receiver",
            "reception",
            "arm_reconcile",
            "schedule_write",
        }, "this test's list is the whole tuple"
        assert run_record.ARM_RECONCILE_KEY == services.ARM_RECONCILE_AUDIT_KEY
        assert reserved_batch_metadata_keys()[key] == "tap_cares"
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([_op()], caller_context=_minting(batch_metadata={key: {"entity_id": "x"}}))
        existing = create_batch(name="opened elsewhere", description="by its owner")
        joining = CallerContext(
            user=_minting().user, batch_id=str(existing.entity_id), batch_metadata={key: {"entity_id": "x"}}
        )
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([_op()], caller_context=joining)
        assert _metadata(str(existing.entity_id)) == {}
        # The owner's own scope still supplies it: how core's stamp will, when its writer is built.
        with supplying_reserved_batch_metadata("tap_cares"):
            result = write_batch([_op("C")], caller_context=_minting(batch_metadata={key: {"entity_id": "x"}}))
        assert result.success and _metadata(result.batch_id) == {key: {"entity_id": "x"}}

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-6")
    @pytest.mark.parametrize("key", seam.GRID_BATCH_METADATA_KEYS)
    def test_the_grids_own_keys_are_reserved_and_a_caller_cannot_set_one(self, key: str):
        """No fixture reserves them: `tap_grid.caller_context` does, when it loads."""
        assert reserved_batch_metadata_keys()[key] == "tap_grid"
        before = Batch.objects.count()
        with pytest.raises(ReservedBatchMetadataKeyError) as refused:
            write_batch([_op()], caller_context=_minting(batch_metadata={key: {"engine": "forged"}, "purpose": "x"}))
        assert key in str(refused.value) and "tap_grid" in str(refused.value)
        assert Batch.objects.count() == before and not Entity.objects.filter(entity_type=TYPE).exists()

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-6")
    def test_a_batch_the_default_engine_wrote_carries_no_write_engine_of_a_callers(self):
        """The grid records `write_engine` only with a reason; without one the key is absent, never a caller's."""
        result = write_batch([_op()], caller_context=_minting(batch_metadata={"purpose": "fixture load"}))
        assert result.success and _metadata(result.batch_id) == {"purpose": "fixture load"}
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([_op("B")], caller_context=_minting(batch_metadata={"write_engine": {"engine": "buffered"}}))

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-6")
    def test_every_key_a_grid_module_names_for_a_batch_is_in_the_reserved_list(self):
        """The list is written out in one place; each module's own constant is held to it here."""
        from tap_grid import candidates, completeness, falsifiers, reconcile

        named = {
            candidates.METADATA_KEY,
            completeness.METADATA_KEY,
            falsifiers.METADATA_KEY,
            reconcile.RUN_CONFIG_KEY,
            "write_engine",  # services._impl._record_write_engine, a keyword of its JSON object
            "removals",  # tap_grid.batch.batch_counts
        }
        assert named == set(seam.GRID_BATCH_METADATA_KEYS)

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
    def test_a_key_one_owner_holds_cannot_be_reserved_by_another(self, reserved: None):
        with pytest.raises(ValueError, match="already reserved by 'test_owner'"):
            reserve_batch_metadata_keys(OTHER, ["fresh_key", "owner_statement"])
        assert "fresh_key" not in reserved_batch_metadata_keys(), "a refused reservation reserves nothing"
        reserve_batch_metadata_keys(OWNER, ["owner_statement"])  # the same owner again changes nothing
        assert reserved_batch_metadata_keys()["owner_statement"] == OWNER
        for bad_owner, bad_keys in (("", ["k"]), (OWNER, [""]), (OWNER, [None])):
            with pytest.raises(ValueError):
                reserve_batch_metadata_keys(bad_owner, bad_keys)  # type: ignore[arg-type]

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-4")
    def test_the_owner_supplies_its_own_keys_inside_its_scope_and_only_there(self, reserved: None):
        own = _minting(batch_metadata={"owner_statement": {"run": 7}, "purpose": "fine"})
        with supplying_reserved_batch_metadata(OWNER):
            result = write_batch([_op("A")], caller_context=own)
            with pytest.raises(ReservedBatchMetadataKeyError, match=OTHER):
                write_batch([_op("B")], caller_context=_minting(batch_metadata={"other_statement": "not this owner's"}))
        assert result.success and _metadata(result.batch_id) == {"owner_statement": {"run": 7}, "purpose": "fine"}
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([_op("C")], caller_context=own)
        assert list(Entity.objects.filter(entity_type=TYPE).values_list("name", flat=True)) == ["A"]

    @pytest.mark.spec("req-grid-service-batch-caller-metadata-4")
    def test_a_name_that_reserved_nothing_opens_no_scope(self, reserved: None):
        with pytest.raises(ValueError, match="has reserved no batch metadata key"):
            with supplying_reserved_batch_metadata("nobody"):
                pass
