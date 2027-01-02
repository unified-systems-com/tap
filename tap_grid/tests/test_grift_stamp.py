"""A run's dimension stamp, applied by the importer (req-grid-import-grift-run-stamp, Issue# 907 - tap).

The stamp is held by the run's write scope and by nothing else, so each test enters a collector
run's scope with the stamp it wants, as the CARES runner does. Two sources are two configurations
of one collector (`req-grift-yield` rule 1). Uses the neutral grid_fixtures PgNode.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap_grid.dimension_names import declared
from tap_grid.flip_keys import SPINE_DIMENSIONS
from tap_grid.grift import grift_import
from tap_grid.grift.run_stamp import (
    OVERRIDE_OPERATION,
    STAMP_KEY_KEPT_BY_OWNER,
    STAMP_OVERRODE_COMPONENT,
    STAMP_OVERWROTE_OTHER_SOURCE,
)
from tap_grid.grift.upgrade import build_header
from tap_grid.models import Batch, BatchEvent, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch
from tap_grid.write_identity import (
    RUN_COLLECTOR,
    outside_run_scope,
    run_stamp,
    run_stamp_dropped,
    run_write_scope,
)

_TYPE = "grid_fixtures__node"
_REGION = "stamptest.region"
_OWNER = "stamptest.owner"
_STAMP_CODES = {STAMP_OVERRODE_COMPONENT, STAMP_OVERWROTE_OTHER_SOURCE, STAMP_KEY_KEPT_BY_OWNER}


@pytest.fixture
def dims() -> dict[str, str]:
    """Two declared dimensions, by name, with their node ids."""
    out = {}
    for name in (_REGION, _OWNER):
        result = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="dimension",
                    payload={"name": name, "usable_in_keys": False},
                    dimensions={"tap.graph": "web"},
                )
            ]
        )
        assert result.success, result.errors
        out[name] = declared(name).id
    return out


def _config(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"stamptest:{name}")


def _scope(configuration: str, stamp: dict[str, str] | None, dropped: dict[str, str] | None = None) -> Any:
    return run_write_scope(RUN_COLLECTOR, "stamptest:scan", _config(configuration), stamp=stamp, stamp_dropped=dropped)


def _node(entity_id: str, dimensions: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "entity": {"entity_id": entity_id, "entity_type": _TYPE, "name": "n", "dimensions": dimensions or {}},
        "node": {"name": "n"},
    }


def _doc(batch_id: str, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {"entity_id": batch_id, "entity_type": "batch", "name": "b", "dimensions": {}},
                "batch_node": {"name": "b", "description": "", "description_json": None, "source": "t", "metadata": {}},
                "nodes": nodes,
                "edges": [],
            }
        ],
    }
    document["metadata"] = build_header(document, unversioned=True)
    return document


def _import(
    configuration: str | None,
    stamp: dict[str, str] | None,
    nodes: list[dict[str, Any]],
    dropped: dict[str, str] | None = None,
    actor: Any = None,
) -> tuple[Any, str]:
    batch_id = str(uuid.uuid4())
    if configuration is None:
        result = grift_import(_doc(batch_id, nodes), actor=actor)
    else:
        with _scope(configuration, stamp, dropped):
            result = grift_import(_doc(batch_id, nodes), actor=actor)
    assert result.success, result.errors
    return result, batch_id


def _stored(entity_id: str) -> dict[str, Any]:
    return cast("dict[str, Any]", Entity.objects.get(pk=uuid.UUID(entity_id)).dimensions)


def _stamp_issues(result: Any) -> list[Any]:
    return [issue for issue in result.warnings if issue.code in _STAMP_CODES]


@pytest.mark.django_db
class TestStampedFromTheScope:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-1")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-3")
    def test_every_written_record_gets_every_member(self, dims: dict[str, str]) -> None:
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        stamp = {dims[_REGION]: "eu", dims[_OWNER]: "ops"}
        result, _ = _import("a", stamp, [_node(first), _node(second)])
        for entity_id in (first, second):
            stored = _stored(entity_id)
            assert stored[dims[_REGION]]["v"] == "eu"
            assert stored[dims[_OWNER]]["v"] == "ops"
        assert _stamp_issues(result) == []

    @pytest.mark.spec("req-grid-import-grift-run-stamp-1")
    def test_outside_a_run_scope_nothing_is_stamped(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        result, _ = _import(None, None, [_node(nid)])
        assert dims[_REGION] not in _stored(nid)
        assert _stamp_issues(result) == []

    @pytest.mark.spec("req-grid-import-grift-run-stamp-1")
    def test_an_empty_stamp_stamps_nothing(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        result, _ = _import("a", {}, [_node(nid)])
        assert dims[_REGION] not in _stored(nid)
        assert _stamp_issues(result) == []

    @pytest.mark.spec("req-grid-import-grift-run-stamp-2")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-5")
    def test_the_batch_node_is_not_stamped(self, dims: dict[str, str]) -> None:
        _, batch_id = _import("a", {dims[_REGION]: "eu"}, [_node(str(uuid.uuid4()))])
        assert dims[_REGION] not in (Entity.objects.get(pk=uuid.UUID(batch_id)).dimensions or {})

    @pytest.mark.spec("req-grid-import-grift-run-stamp-3")
    def test_the_stamped_key_is_owned_by_the_run(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _, batch_id = _import("a", {dims[_REGION]: "eu"}, [_node(nid)])
        row = PgNode.objects.get(entity_id=uuid.UUID(nid))
        assert row.flip_map[SPINE_DIMENSIONS][dims[_REGION]] == batch_id

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-7")
    def test_a_dropped_key_comes_off_what_the_configuration_writes(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("a", {dims[_REGION]: "eu"}, [_node(nid)])
        result, _ = _import("a", {}, [_node(nid)], dropped={dims[_REGION]: "eu"})
        assert dims[_REGION] not in _stored(nid)
        assert _stamp_issues(result) == []


@pytest.mark.django_db
class TestTheStampWins:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-4")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-4")
    def test_a_component_value_is_replaced_and_reported_once_per_batch(self, dims: dict[str, str]) -> None:
        ids = [str(uuid.uuid4()) for _ in range(3)]
        nodes = [_node(ids[0], {_REGION: "us"}), _node(ids[1], {_REGION: "us"}), _node(ids[2])]
        result, batch_id = _import("a", {dims[_REGION]: "eu"}, nodes)
        for entity_id in ids:
            assert _stored(entity_id)[dims[_REGION]]["v"] == "eu"
        [issue] = _stamp_issues(result)
        assert issue.code == STAMP_OVERRODE_COMPONENT
        assert issue.level == "warn"
        assert issue.batch_entity_id == batch_id
        assert issue.data == {"key": _REGION, "old": "us", "new": "eu", "other_owner": None, "count": 2}

    @pytest.mark.spec("req-grid-import-grift-run-stamp-4")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-4")
    def test_each_replaced_value_is_on_an_event_of_its_record(self, dims: dict[str, str]) -> None:
        replaced, untouched = str(uuid.uuid4()), str(uuid.uuid4())
        _, batch_id = _import("a", {dims[_REGION]: "eu"}, [_node(replaced, {_REGION: "us"}), _node(untouched)])
        events = BatchEvent.objects.filter(
            batch__entity_id=uuid.UUID(batch_id), metadata__grift_operation=OVERRIDE_OPERATION
        )
        [event] = list(events)
        assert event.entity_id == uuid.UUID(replaced)
        assert event.metadata["replaced_dimensions"] == {_REGION: "us"}
        assert event.metadata["stamped_dimensions"] == {_REGION: "eu"}

    @pytest.mark.spec("req-grid-import-grift-run-stamp-4")
    def test_the_same_value_from_the_component_is_no_override(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        result, batch_id = _import("a", {dims[_REGION]: "eu"}, [_node(nid, {_REGION: "eu"})])
        assert _stamp_issues(result) == []
        assert not BatchEvent.objects.filter(
            batch__entity_id=uuid.UUID(batch_id), metadata__grift_operation=OVERRIDE_OPERATION
        ).exists()


@pytest.mark.django_db
class TestAnotherSourcesValue:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-11")
    def test_replacing_another_sources_value_warns_and_names_it(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("a", None, [_node(nid, {_REGION: "us"})])
        result, _ = _import("b", {dims[_REGION]: "eu"}, [_node(nid)])
        assert _stored(nid)[dims[_REGION]]["v"] == "eu"
        [issue] = _stamp_issues(result)
        assert issue.code == STAMP_OVERWROTE_OTHER_SOURCE
        assert issue.level == "warn"
        assert issue.data["key"] == _REGION
        assert (issue.data["old"], issue.data["new"], issue.data["count"]) == ("us", "eu", 1)
        assert issue.data["other_owner"]["configuration"] == str(_config("a"))

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-11")
    def test_two_configurations_each_report_on_their_own_run(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("a", {dims[_REGION]: "us"}, [_node(nid)])
        second, _ = _import("b", {dims[_REGION]: "eu"}, [_node(nid)])
        third, _ = _import("a", {dims[_REGION]: "us"}, [_node(nid)])
        assert [i.code for i in _stamp_issues(second)] == [STAMP_OVERWROTE_OTHER_SOURCE]
        assert [i.code for i in _stamp_issues(third)] == [STAMP_OVERWROTE_OTHER_SOURCE]
        assert _stored(nid)[dims[_REGION]]["v"] == "us"

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    def test_an_equal_value_reports_nothing_and_keeps_its_owner(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _, first = _import("a", None, [_node(nid, {_REGION: "eu"})])
        result, _ = _import("b", {dims[_REGION]: "eu"}, [_node(nid)])
        assert _stamp_issues(result) == []
        row = PgNode.objects.get(entity_id=uuid.UUID(nid))
        assert row.flip_map[SPINE_DIMENSIONS][dims[_REGION]] == first

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    def test_the_same_sources_own_changed_value_is_no_overwrite(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("a", {dims[_REGION]: "us"}, [_node(nid)])
        result, _ = _import("a", {dims[_REGION]: "eu"}, [_node(nid)])
        assert _stored(nid)[dims[_REGION]]["v"] == "eu"
        assert _stamp_issues(result) == []


@pytest.mark.django_db
class TestADroppedKeyThatStays:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-6")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-12")
    def test_a_key_the_component_still_sends_is_reported_as_info(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("a", {dims[_REGION]: "eu"}, [_node(nid)])
        # The stamp was cleared to empty, and the component sends the key itself.
        result, _ = _import("a", {}, [_node(nid, {_REGION: "us"})], dropped={dims[_REGION]: "eu"})
        assert _stored(nid)[dims[_REGION]]["v"] == "us"
        [issue] = _stamp_issues(result)
        assert issue.code == STAMP_KEY_KEPT_BY_OWNER
        assert issue.level == "info"
        assert issue.data == {"key": _REGION, "old": "eu", "new": "us", "other_owner": None, "count": 1}

    @pytest.mark.spec("req-grid-import-grift-run-stamp-6")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-12")
    def test_a_key_another_source_owns_is_reported_with_its_owner(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", None, [_node(nid, {_REGION: "us"})])
        result, _ = _import("a", {dims[_OWNER]: "ops"}, [_node(nid)], dropped={dims[_REGION]: "eu"})
        assert _stored(nid)[dims[_REGION]]["v"] == "us"
        [issue] = _stamp_issues(result)
        assert issue.code == STAMP_KEY_KEPT_BY_OWNER
        assert issue.data["other_owner"]["configuration"] == str(_config("b"))

    @pytest.mark.spec("req-grid-import-grift-run-stamp-6")
    def test_no_dropped_key_reports_nothing(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", None, [_node(nid, {_REGION: "us"})])
        result, _ = _import("a", {}, [_node(nid)])
        assert _stamp_issues(result) == []


@pytest.mark.django_db
class TestNeverAFailure:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-7")
    def test_an_import_that_reports_every_issue_still_lands(self, dims: dict[str, str]) -> None:
        theirs, mine = str(uuid.uuid4()), str(uuid.uuid4())
        _import("b", None, [_node(theirs, {_REGION: "us", _OWNER: "sec"})])
        result, batch_id = _import(
            "a",
            {dims[_REGION]: "eu"},
            [_node(theirs), _node(mine, {_REGION: "ap"})],
            dropped={dims[_OWNER]: "ops"},
        )
        assert result.success and not result.errors
        assert {i.code for i in _stamp_issues(result)} == _STAMP_CODES
        assert Batch.all_objects.get(entity_id=uuid.UUID(batch_id)).status == "closed"
        assert _stored(theirs)[dims[_REGION]]["v"] == "eu"
        assert _stored(mine)[dims[_REGION]]["v"] == "eu"


def _caller(*capability_names: str) -> Any:
    """A human holding exactly the named capabilities."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    from tap_auth import capabilities as caps
    from tap_auth.models import Capability

    user = get_user_model().objects.create_user(
        username="stamp-" + "-".join(c.split(".")[-1] for c in capability_names)
    )
    group = Group.objects.create(name=f"grp-{user.username}")
    content_type = ContentType.objects.get_for_model(Capability)
    for name in capability_names:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(name)))
    user.groups.add(group)
    return user


@pytest.mark.django_db
class TestACallerThatMayNotRead:
    """Rule 8: a stored value and its owner are a read of the grid, so they go only to a caller that may read."""

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    def test_nothing_stored_is_read_or_reported_without_grid_read(self, dims: dict[str, str]) -> None:
        # Judged at the finding step: today an import inside a run's write scope by a caller without
        # grid.read is refused earlier, by the batch's own identity check, so no import reaches here.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from tap_grid.grift.run_stamp import RunStamp

        theirs = str(uuid.uuid4())
        _import("b", None, [_node(theirs, {_REGION: "us", _OWNER: "sec"})])
        container = {"nodes": [_node(theirs), _node(str(uuid.uuid4()), {_OWNER: "dev"})], "edges": []}
        state = RunStamp(stamp={dims[_REGION]: "eu"}, dropped={dims[_OWNER]: "ops"})
        with CaptureQueriesContext(connection) as queries:
            findings = state.before_write(container, str(uuid.uuid4()), None, may_read=False)
        stored_reads = [q["sql"] for q in queries if "tap_grid_entity" in q["sql"] or "flip_map" in q["sql"]]
        assert stored_reads == [], "no stored row is read"
        # Only the dropped key a record itself sends is reported, from the document alone.
        assert list(findings) == [(STAMP_KEY_KEPT_BY_OWNER, dims[_OWNER], "ops", "dev", "")]

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    def test_the_same_import_by_a_caller_that_may_read_reports_all_three(self, dims: dict[str, str]) -> None:
        theirs, mine = str(uuid.uuid4()), str(uuid.uuid4())
        _import("b", None, [_node(theirs, {_REGION: "us", _OWNER: "sec"})])
        reader = _caller("grid.write", "grid.import_grift", "grid.read")
        result, _ = _import(
            "a",
            {dims[_REGION]: "eu"},
            [_node(theirs), _node(mine, {_REGION: "ap"})],
            dropped={dims[_OWNER]: "ops"},
            actor=reader,
        )
        assert {i.code for i in _stamp_issues(result)} == _STAMP_CODES


@pytest.mark.django_db
class TestAYieldingRecord:
    """Rule 7: a record that yields to another source leaves that source's value stored."""

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    @pytest.mark.spec("req-grid-import-grift-run-stamp-6")
    def test_the_findings_describe_what_stays_stored(self, dims: dict[str, str]) -> None:
        from tap_grid.caller_context import get_caller_context
        from tap_grid.grift.importer import _SECTION_KEY
        from tap_grid.grift.run_stamp import RunStamp

        nid = str(uuid.uuid4())
        _import("b", None, [_node(nid, {_REGION: "us", _OWNER: "sec"})])
        # No import writes a yielding record yet (`on_other_source: yield` is not built), so the
        # record is given to the finding step as the importer will hand it one.
        record = _node(nid, {_REGION: "eu", _OWNER: "dev"})
        record[_SECTION_KEY] = {"on_missing": "create", "on_other_source": "yield"}
        active = get_caller_context()
        assert active is not None
        state = RunStamp(stamp={dims[_REGION]: "eu"}, dropped={dims[_OWNER]: "ops"})
        with _scope("a", {dims[_REGION]: "eu"}, {dims[_OWNER]: "ops"}):
            findings = state.before_write({"nodes": [record], "edges": []}, str(uuid.uuid4()), active.user)
        [(code, key, was, now, owner)] = list(findings)
        # The stamped key reports no overwrite: the other source's value stays. The dropped key the
        # record sends is reported with the value that stays and the source that owns it.
        assert (code, key, was, now) == (STAMP_KEY_KEPT_BY_OWNER, dims[_OWNER], "ops", "sec")
        assert str(_config("b")) in owner


@pytest.mark.django_db
class TestABatchThatDoesNotLand:
    """Rules 8 and 9: a stamp issue is about a write, so a write that did not happen reports none."""

    @pytest.mark.spec("req-grid-import-grift-run-stamp-4")
    def test_a_batch_that_fails_at_its_close_returns_no_stamp_issue(self, dims: dict[str, str]) -> None:
        from unittest import mock

        nid = str(uuid.uuid4())
        batch_id = str(uuid.uuid4())
        with (
            _scope("a", {dims[_REGION]: "eu"}),
            mock.patch("tap_grid.grift.importer.close_batch", side_effect=RuntimeError("the close failed")),
        ):
            try:
                result = grift_import(_doc(batch_id, [_node(nid, {_REGION: "us"})]))
            except RuntimeError:
                result = None
        assert not Entity.objects.filter(pk=uuid.UUID(nid)).exists(), "the batch rolled back"
        if result is not None:
            assert not result.success
            assert _stamp_issues(result) == []

    @pytest.mark.spec("req-grid-import-grift-run-stamp-5")
    def test_a_record_the_batch_skips_is_not_reported(self, dims: dict[str, str]) -> None:
        from tap_grid.caller_context import get_caller_context
        from tap_grid.grift.run_stamp import RunStamp

        nid = str(uuid.uuid4())
        _import("b", None, [_node(nid, {_REGION: "us"})])
        active = get_caller_context()
        assert active is not None
        state = RunStamp(stamp={dims[_REGION]: "eu"}, dropped={})
        container = {"nodes": [_node(nid)], "edges": []}
        with _scope("a", {dims[_REGION]: "eu"}):
            reported = state.before_write(container, str(uuid.uuid4()), active.user)
            skipped = state.before_write(container, str(uuid.uuid4()), active.user, skipped=frozenset({nid}))
        assert [code for code, *_ in reported] == [STAMP_OVERWROTE_OTHER_SOURCE]
        assert list(skipped) == []


@pytest.mark.django_db
class TestPreflightOnly:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-3")
    def test_a_preflight_only_run_validates_the_stamped_envelope(self, dims: dict[str, str]) -> None:
        from tap_grid.grift import grift_preflight

        created = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="dimension",
                    payload={"name": "stamptest.tier", "usable_in_keys": False, "values": ["gold", "silver"]},
                    dimensions={"tap.graph": "web"},
                )
            ]
        )
        assert created.success, created.errors
        tier = str(declared("stamptest.tier").id)
        nid = str(uuid.uuid4())

        def document() -> dict[str, Any]:
            return _doc(str(uuid.uuid4()), [_node(nid)])

        assert grift_preflight(document(), dangling_edge_mode="strict").ok
        with _scope("a", {tier: "gold"}):
            assert grift_preflight(document(), dangling_edge_mode="strict").ok
        # A value the dimension does not allow is refused by the preflight alone, as the import
        # refuses it: both read the stamped envelope.
        with _scope("b", {tier: "bronze"}):
            report = grift_preflight(document(), dangling_edge_mode="strict")
            imported = grift_import(document())
        assert not report.ok and not imported.success
        assert {i.code for i in report.errors} == {i.code for i in imported.errors}
        assert not Entity.objects.filter(pk=uuid.UUID(nid)).exists()


class TestTheScopeHoldsTheStamp:
    @pytest.mark.spec("req-grid-import-grift-run-stamp-1")
    def test_the_stamp_is_read_inside_the_scope_and_gone_outside(self) -> None:
        assert run_stamp() == {}
        with _scope("a", {"d": "eu"}, {"e": "ops"}):
            assert run_stamp() == {"d": "eu"}
            assert run_stamp_dropped() == {"e": "ops"}
            with outside_run_scope():
                assert run_stamp() == {} and run_stamp_dropped() == {}
        assert run_stamp() == {} and run_stamp_dropped() == {}

    def test_what_is_read_is_a_copy(self) -> None:
        with _scope("a", {"d": "eu"}):
            run_stamp()["d"] = "changed"
            assert run_stamp() == {"d": "eu"}

    def test_a_nested_entry_that_states_nothing_keeps_the_stamp(self) -> None:
        with _scope("a", {"d": "eu"}), _scope("a", None):
            assert run_stamp() == {"d": "eu"}

    def test_a_scope_not_given_a_stamp_takes_one_from_a_nested_entry(self) -> None:
        with _scope("a", None), _scope("a", {"d": "eu"}):
            assert run_stamp() == {"d": "eu"}

    def test_entering_again_with_a_different_stamp_is_refused(self) -> None:
        with _scope("a", {"d": "eu"}), pytest.raises(ValueError, match="stamp"), _scope("a", {"d": "us"}):
            pass

    @pytest.mark.parametrize("bad", [{"d": ""}, {"d": 1}, {1: "eu"}, ["d"]])
    def test_a_stamp_that_is_not_key_to_text_is_refused(self, bad: Any) -> None:
        with pytest.raises(ValueError), _scope("a", bad):
            pass

    def test_a_key_in_the_stamp_is_not_also_dropped(self) -> None:
        with _scope("a", {"d": "eu"}, {"d": "us", "e": "ops"}):
            assert run_stamp_dropped() == {"e": "ops"}
