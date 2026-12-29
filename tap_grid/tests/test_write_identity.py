"""A batch's write identity is recorded by core when the batch opens (``req-grift-yield`` rule 1).

The guard that pins who may enter the collector scope is with the other trust-scope guard, in
``test_dimension_migration.py`` (``TestTheTrustHatchHasOneCaller``). Only the recording is built and tested here; yielding, and refusing a write that joins a batch
under another identity, are not. GRIFT imports use ``tap_web`` panels, as the other import suites do.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext, get_caller_context
from tap_grid.grift import grift_import
from tap_grid.models import Batch
from tap_grid.services import create_node
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc
from tap_grid.write_identity import RUN_COLLECTOR, resolve_write_identity, run_write_scope, same_source

_CFG = "01a2bdec-0000-7000-8000-00000000c0f1"
_CFG2 = "01a2bdec-0000-7000-8000-00000000c0f2"


def collector_scope(key: str, configuration: str = _CFG):
    return run_write_scope(RUN_COLLECTOR, key, configuration)

RECORDED = pytest.mark.spec("req-grift-yield-13")
WEB = {"tap.graph": "web"}


def _panel(slug: str = "p") -> dict[str, Any]:
    return {
        "entity": {"entity_id": str(uuid.uuid7()), "entity_type": "panel", "name": "P", "dimensions": WEB},
        "node": {"name": "P", "slug": slug, "description": "", "view": "tap_web/panel_error.html"},
    }


def _identity(batch_id: Any) -> Any:
    return Batch.all_objects.get(entity_id=batch_id).write_identity


def _acting_user() -> Any:
    active = get_caller_context()
    assert active is not None and active.user is not None, "the harness binds a named actor"
    return active.user


@pytest.mark.django_db
class TestIdentityIsRecordedWhenTheBatchOpens:
    @RECORDED
    def test_an_import_outside_a_collector_run_is_the_acting_users(self) -> None:
        batch_id = _batch_entity_id()
        result = grift_import(_minimal_doc([_batch_container(batch_id, nodes=[_panel()])]))
        assert not result.errors, result.errors
        assert _identity(batch_id) == {"kind": "user", "user": str(_acting_user().pk)}

    @RECORDED
    def test_a_service_write_that_mints_its_batch_is_the_acting_users(self) -> None:
        ctx = CallerContext(user=_acting_user(), batch_id=str(uuid.uuid7()), batch_name="identity test")
        result = create_node(
            "panel",
            {"name": "P", "slug": "svc", "description": "", "view": "tap_web/panel_error.html"},
            caller_context=ctx,
        )
        assert result.success, result.errors
        assert _identity(ctx.batch_id) == {"kind": "user", "user": str(_acting_user().pk)}

    @RECORDED
    def test_a_batch_opened_in_a_collector_run_is_the_collectors(self) -> None:
        batch_id = _batch_entity_id()
        with collector_scope("some_plugin:inventory"):
            result = grift_import(_minimal_doc([_batch_container(batch_id, nodes=[_panel()])]))
        assert not result.errors, result.errors
        assert _identity(batch_id) == {"kind": "collector", "plugin": "some_plugin", "component": "inventory", "configuration": _CFG}

    @RECORDED
    def test_the_scope_ends_with_its_block(self) -> None:
        with collector_scope("some_plugin:inventory"):
            pass
        after = create_batch(source="after")
        assert _identity(after.entity_id) == {"kind": "user", "user": str(_acting_user().pk)}

    @RECORDED
    def test_the_document_cannot_claim_an_identity(self) -> None:
        """`source` and a carried `metadata.collector` are labels: the identity is the acting user's."""
        batch_id = _batch_entity_id()
        claimed = {
            "name": "Test batch",
            "description": "",
            "description_json": None,
            "source": "collector:some_plugin:inventory",
            "metadata": {"collector": {"registry_key": "some_plugin:inventory", "plugin_slug": "some_plugin"}},
        }
        result = grift_import(_minimal_doc([_batch_container(batch_id, nodes=[_panel()], batch_node=claimed)]))
        assert not result.errors, result.errors
        assert _identity(batch_id) == {"kind": "user", "user": str(_acting_user().pk)}

    @RECORDED
    def test_a_batch_node_naming_the_column_is_refused(self) -> None:
        batch_id = _batch_entity_id()
        node = {
            "name": "Test batch",
            "description": "",
            "description_json": None,
            "source": "test",
            "metadata": {},
            "write_identity": {"kind": "collector", "plugin": "some_plugin", "collector": "inventory"},
        }
        result = grift_import(_minimal_doc([_batch_container(batch_id, nodes=[_panel()], batch_node=node)]))
        assert result.errors
        assert not Batch.all_objects.filter(entity_id=batch_id).exists()

    @RECORDED
    def test_no_payload_can_set_it(self) -> None:
        assert "write_identity" not in Batch.FIELD_CRUD_SCHEMA
        assert "write_identity" not in Batch.PATCH_EXTRA_FIELDS

    @RECORDED
    def test_a_batch_row_with_no_recorded_identity_is_unknown_and_nobodys(self) -> None:
        """A row as the migration leaves a batch opened before it: the column is null. That is
        "unknown", which is not "no identity" and is the same source as nothing."""
        from tap_grid.models import Entity
        from tap_grid.write_guard import unguarded_write

        with unguarded_write():
            entity = Entity.objects.create(id=uuid.uuid7(), entity_type="batch", name="legacy")
            Batch.objects.create(entity=entity, name="legacy", source="before")
        legacy = _identity(entity.id)
        assert legacy is None
        recorded = _identity(create_batch(source="after").entity_id)
        assert recorded is not None and recorded != {"kind": "none"}
        assert not same_source(legacy, legacy)
        assert not same_source(legacy, recorded)


class TestResolution:
    @RECORDED
    def test_no_run_and_no_user_is_no_identity(self) -> None:
        from tap_grid.caller_context import set_caller_context

        before = get_caller_context()
        set_caller_context(None)
        try:
            assert resolve_write_identity(None) == {"kind": "none"}
        finally:
            set_caller_context(before)

    @RECORDED
    def test_a_collector_run_outranks_the_acting_user(self) -> None:
        class Actor:
            pk = 7

        with collector_scope("plug:coll"):
            assert resolve_write_identity(Actor()) == {"kind": "collector", "plugin": "plug", "component": "coll", "configuration": _CFG}
        assert resolve_write_identity(Actor()) == {"kind": "user", "user": "7"}

    @RECORDED
    @pytest.mark.parametrize("key", ["", "plug", "plug:", ":coll"])
    def test_a_key_naming_no_plugin_or_no_collector_is_refused(self, key: str) -> None:
        with pytest.raises(ValueError, match="plugin slug"), collector_scope(key):
            pass

    @RECORDED
    def test_a_held_scope_is_authoritative(self) -> None:
        """The runner's scope wins: the same collector re-enters as a no-op, another is refused."""
        with collector_scope("plug:coll"):
            with collector_scope("plug:coll"):
                assert resolve_write_identity(None)["component"] == "coll"
            # Leaving the inner entry does not end the outer one.
            assert resolve_write_identity(None) == {"kind": "collector", "plugin": "plug", "component": "coll", "configuration": _CFG}
            with pytest.raises(ValueError, match="cannot be entered inside the scope of collector plug:coll"):
                with collector_scope("other:coll"):
                    pass
            assert resolve_write_identity(None)["plugin"] == "plug"

    @RECORDED
    def test_same_source(self) -> None:
        a = {"kind": "collector", "plugin": "p", "collector": "c"}
        user = {"kind": "user", "user": "7"}
        assert same_source(a, dict(a))
        assert same_source(user, dict(user))
        assert not same_source(a, {"kind": "collector", "plugin": "p", "collector": "other"})
        assert not same_source(a, user)
        # Unknown, and no identity, are never the same source as anything, themselves included.
        assert not same_source(None, None)
        assert not same_source({"kind": "none"}, {"kind": "none"})
        assert not same_source(a, None)


class TestRunConfigurationIdentity:
    """A CARES run's identity names the configuration it executes (owner ruling 2026-12-28, Q370)."""

    def test_two_configurations_of_one_collector_are_two_sources(self) -> None:
        with collector_scope("plug:coll", _CFG):
            first = resolve_write_identity(None)
        with collector_scope("plug:coll", _CFG2):
            second = resolve_write_identity(None)
        with collector_scope("plug:coll", _CFG):
            again = resolve_write_identity(None)
        assert first != second
        assert not same_source(first, second)
        assert same_source(first, again)

    @pytest.mark.parametrize("configuration", [None, "", "  "])
    def test_a_run_with_no_configuration_is_refused(self, configuration: Any) -> None:
        with pytest.raises(ValueError, match="names the run configuration"), run_write_scope(
            RUN_COLLECTOR, "plug:coll", configuration
        ):
            pass

    @pytest.mark.parametrize("kind", ["user", "none", "emitter", ""])
    def test_only_a_run_kind_opens_a_run_scope(self, kind: str) -> None:
        with pytest.raises(ValueError, match="kind is one of"), run_write_scope(kind, "plug:coll", _CFG):
            pass

    def test_another_configuration_cannot_enter_a_held_scope(self) -> None:
        with collector_scope("plug:coll", _CFG):
            with pytest.raises(ValueError, match="cannot be entered"), collector_scope("plug:coll", _CFG2):
                pass

    def test_an_old_shape_identity_is_never_the_same_source(self) -> None:
        # Recorded before configurations joined the identity; its data is reloaded, not mapped
        # (owner decision d, 2026-12-28).
        old = {"kind": "collector", "plugin": "plug", "collector": "coll"}
        with collector_scope("plug:coll", _CFG):
            new = resolve_write_identity(None)
        assert not same_source(old, new)
        assert not same_source(new, old)


@pytest.mark.django_db
@pytest.mark.spec("req-grift-yield-12")
class TestJoiningABatch:
    """A batch is joined only by the identity it was opened with (req-grift-yield rule 1; Q376b).

    And by no write at all once it was opened before the cutover (Q373b): its identity is unknown.
    """

    @pytest.fixture
    def writer(self, django_user_model: Any) -> Any:
        """A user who holds `grid.write`, so a refusal is the join rule and never a missing grant."""
        from django.contrib.auth.models import Group, Permission
        from django.contrib.contenttypes.models import ContentType

        from tap_auth import capabilities as caps
        from tap_auth import sync
        from tap_auth.models import Capability

        sync.sync_auth()
        group = Group.objects.create(name="join-writers")
        content_type = ContentType.objects.get_for_model(Capability)
        for capability in (caps.READ_CAPABILITY, caps.WRITE_CAPABILITY):
            group.permissions.add(
                Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability))
            )

        def make(username: str) -> Any:
            user = django_user_model.objects.create_user(username=username)
            user.groups.add(group)
            return user

        return make

    def _join(self, user: Any, batch: Batch) -> Any:
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        return write_batch(
            [WriteOperation(verb="create_node", type_slug="grid_fixtures__node", payload={"name": "j", "kind": "j"})],
            caller_context=CallerContext(user=user, batch_id=str(batch.entity_id)),
        )

    def test_the_opener_joins_and_another_user_is_refused(self, writer: Any) -> None:
        from tap_grid.exceptions import CodedServiceValidationError

        opener = writer("join-opener")
        other = writer("join-other")
        batch = create_batch(name="joined", source="test", actor=opener)

        assert self._join(opener, batch).success
        with pytest.raises(CodedServiceValidationError, match="cannot land in it") as refused:
            self._join(other, batch)
        assert refused.value.code == "batch_identity_mismatch"
        assert _identity(batch.entity_id) == {"kind": "user", "user": str(opener.pk)}  # never restamped

    def test_a_batch_created_concurrently_is_checked_where_the_write_lands(
        self, writer: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `_ensure_batch`'s lookup misses, another writer opens the batch first, and the create then
        # fails: the failure is only logged, so the identity is checked again on the row the write
        # lands in (review round 2).
        import tap_grid.services as services
        from tap_grid.exceptions import CodedServiceValidationError

        opener = writer("race-opener")
        other = writer("race-other")
        batch_id = str(uuid.uuid4())

        def lost_the_race(entity_id: str, user: Any, **_: Any) -> None:
            create_batch(entity_id=uuid.UUID(entity_id), name="theirs", source="test", actor=opener)
            raise RuntimeError("duplicate key value violates unique constraint")

        monkeypatch.setattr(services, "_ensure_batch", lost_the_race)
        with pytest.raises(CodedServiceValidationError, match="cannot land in it") as refused:
            self._join(other, Batch(entity_id=uuid.UUID(batch_id)))
        assert refused.value.code == "batch_identity_mismatch"

    @pytest.mark.spec("req-grift-yield-15")
    def test_a_batch_opened_before_the_cutover_is_joined_by_no_write(self, writer: Any) -> None:
        from tap_grid.exceptions import CodedServiceValidationError
        from tap_grid.tests.test_grift import _mark_opened_before_cutover

        opener = writer("pre-cutover-opener")
        batch = create_batch(name="before", source="test", actor=opener)
        _mark_opened_before_cutover(str(batch.entity_id))

        with pytest.raises(CodedServiceValidationError, match="opened before the cutover") as refused:
            self._join(opener, batch)
        assert refused.value.code == "batch_identity_mismatch"
        # A batch the same writer opens after the cutover is joined as before.
        fresh = create_batch(name="after", source="test", actor=opener)
        assert self._join(opener, fresh).success


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-grift-yield-12")
class TestABatchCreatedConcurrently:
    """Case (1) of the round-2 review of PR# 2166 - tap, on two real connections: a write's lookup of
    its batch misses because another writer has opened the batch and not yet committed; the write's
    own create waits on the batch id's row, and fails when that writer commits. The failure aborts the
    write's transaction, so the write lands nothing in the other writer's batch: it fails closed."""

    @staticmethod
    def _writer(username: str) -> Any:
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group, Permission
        from django.contrib.contenttypes.models import ContentType

        from tap_auth import capabilities as caps
        from tap_auth import sync
        from tap_auth.models import Capability

        sync.sync_auth()
        group, _ = Group.objects.get_or_create(name="concurrent-join-writers")
        content_type = ContentType.objects.get_for_model(Capability)
        for capability in (caps.READ_CAPABILITY, caps.WRITE_CAPABILITY):
            group.permissions.add(
                Permission.objects.get(content_type=content_type, codename=caps.codename_for(capability))
            )
        user = get_user_model().objects.create_user(username=username)
        user.groups.add(group)
        return user

    def test_the_losing_create_fails_the_write_closed(self) -> None:
        import threading

        from django.db import transaction

        from tap_grid.cascade_corpus.timing import JOIN_SECONDS, finish, in_thread, wait_until_blocked_by
        from tap_grid.models import Entity
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        opener = self._writer("concurrent-opener")
        other = self._writer("concurrent-other")
        batch_id = str(uuid.uuid4())
        held, go = threading.Event(), threading.Event()

        def open_and_hold() -> None:
            with transaction.atomic():
                create_batch(entity_id=uuid.UUID(batch_id), name="theirs", source="test", actor=opener)
                held.set()
                if not go.wait(JOIN_SECONDS):
                    raise AssertionError("the test never released the opener")

        def write_into_it() -> Any:
            try:
                return write_batch(
                    [
                        WriteOperation(
                            verb="create_node", type_slug="grid_fixtures__node", payload={"name": "race", "kind": "r"}
                        )
                    ],
                    caller_context=CallerContext(user=other, batch_id=batch_id),
                )
            except Exception as raised:  # the outcome is judged below, raised or returned
                return raised

        holder = in_thread(open_and_hold)
        assert held.wait(JOIN_SECONDS), "the opener never opened its batch"
        contender = in_thread(write_into_it)
        try:
            wait_until_blocked_by(contender[1], holder[1])
        finally:
            go.set()
        finish(holder, contender)

        outcome = contender[1].value
        assert isinstance(outcome, Exception) or not outcome.success, outcome
        assert not Entity.objects.filter(entity_type="grid_fixtures__node", name="race").exists()
        assert _identity(uuid.UUID(batch_id)) == {"kind": "user", "user": str(opener.pk)}
