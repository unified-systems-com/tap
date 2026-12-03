"""A batch's write identity is recorded by core when the batch opens (``req-grift-yield`` rule 1).

Only the recording is built and tested here; yielding, and refusing a write that joins a batch
under another identity, are not. GRIFT imports use ``tap_web`` panels, as the other import suites do.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pytest

from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext, get_caller_context
from tap_grid.grift import grift_import
from tap_grid.models import Batch
from tap_grid.services import create_node
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc
from tap_grid.write_identity import collector_write_scope, resolve_write_identity, same_source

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
        with collector_write_scope("some_plugin:inventory"):
            result = grift_import(_minimal_doc([_batch_container(batch_id, nodes=[_panel()])]))
        assert not result.errors, result.errors
        assert _identity(batch_id) == {"kind": "collector", "plugin": "some_plugin", "collector": "inventory"}

    @RECORDED
    def test_the_scope_ends_with_its_block(self) -> None:
        with collector_write_scope("some_plugin:inventory"):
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

        with collector_write_scope("plug:coll"):
            assert resolve_write_identity(Actor()) == {"kind": "collector", "plugin": "plug", "collector": "coll"}
        assert resolve_write_identity(Actor()) == {"kind": "user", "user": "7"}

    @RECORDED
    @pytest.mark.parametrize("key", ["", "plug", "plug:", ":coll"])
    def test_a_key_naming_no_plugin_or_no_collector_is_refused(self, key: str) -> None:
        with pytest.raises(ValueError, match="plugin slug"), collector_write_scope(key):
            pass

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


class TestTheCollectorScopeHasOneCaller:
    """Only the collector runner may open a batch as a collector; a second caller must be deliberate."""

    ALLOWED = {"tap_cares/run_context.py", "tap_grid/write_identity.py"}

    @RECORDED
    def test_only_the_runner_enters_the_scope(self) -> None:
        import tap_grid

        root = Path(tap_grid.__file__).resolve().parent.parent
        pattern = re.compile(r"\b(collector_write_scope|_COLLECTOR_RUN)\b")
        hits = set()
        apps = ("tap_grid", "tap_web", "tap_viz", "tap_api", "tap_boot", "tap_cares", "tap_plugins", "tap", "tap_auth")
        for app in apps:
            base = root / app
            if not base.is_dir():
                continue
            for path in base.rglob("*.py"):
                if "/tests/" in str(path):
                    continue
                if pattern.search(path.read_text(encoding="utf-8")):
                    hits.add(str(path.relative_to(root)))
        strays = sorted(hits - self.ALLOWED)
        assert not strays, f"the collector write scope is named outside its owners: {strays}"
