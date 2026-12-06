"""The Action node, its reconcile, and the ActionJob run record.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-node, -job, -capabilities-5),
spec-tap-cares-run.md (req-tap-cares-run-node-6).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from tap_cares.models import Action, ActionJob, ActionRunMode
from tap_cares.registry import _ACTION_NODE_METADATA, reconcile_action_nodes
from tap_cares.tests.fakes import (
    ACTION_SCOPE,
    FAKE_EMITTER_ENVELOPE_KIND,
    ConfigurableAction,
    FixedAction,
)
from tap_cares.tests.run_inspect_kit import TRANSACTIONAL, minted_types  # noqa: F401 - a fixture
from tap_grid.dimension_names import view
from tap_grid.models import Batch, Entity

KEYS = {f"{ACTION_SCOPE}:conf", f"{ACTION_SCOPE}:fixed", f"{ACTION_SCOPE}:outbound"}


def _bootloader() -> Any:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor

    return acting_as(get_builtin_actor(BOOTLOADER))


def _operator(*capability_names: str) -> Any:
    from tap_cares.tests.test_run_configuration_model import _operator as operator

    return operator(*capability_names)


def _action(key: str) -> Any:
    return Action.objects.get(action_registry=f"{ACTION_SCOPE}:{key}")


def _mentions_internal(result: Any) -> bool:
    errors = [*result.errors, *(e for r in getattr(result, "results", []) for e in r.errors)]
    return any("internal" in e.code.lower() or "internal" in e.message.lower() for e in errors)


@pytest.mark.django_db
class TestReconcile:
    @pytest.mark.spec("req-tap-cares-action-node-1")
    def test_registration_alone_writes_no_node(self, actions: None):
        assert not Action.all_objects.filter(action_registry__in=KEYS).exists()
        assert not Entity.objects.filter(entity_type="action").exists()

    @pytest.mark.spec("req-tap-cares-action-node-1")
    def test_each_registered_key_gets_one_node_with_the_tables_fields(self, actions: None):
        with _bootloader():
            assert reconcile_action_nodes() == {"created": 3, "updated": 0, "unchanged": 0}
        found: list[Any] = list(Action.objects.all())
        rows = {a.action_registry: a for a in found}
        assert set(rows) == KEYS
        assert all(a.entity_id.version == 7 for a in rows.values()), "the id is assigned, never derived"

        fixed = rows[f"{ACTION_SCOPE}:fixed"]
        assert (fixed.name, fixed.description) == ("Fixed", "d")
        assert (fixed.action_version, fixed.deadline_seconds, fixed.secret_kinds) == (2, 300.0, [])
        outbound = rows[f"{ACTION_SCOPE}:outbound"]
        assert (outbound.action_version, outbound.deadline_seconds) == (1, 60.0)
        assert outbound.secret_kinds == [FAKE_EMITTER_ENVELOPE_KIND]
        assert view(fixed.entity.dimensions) == {"tap.cares": "action"}
        assert fixed.entity.name == "Fixed"

    @pytest.mark.spec("req-tap-cares-action-node-2")
    def test_a_second_reconcile_writes_nothing(self, actions: None):
        with _bootloader():
            reconcile_action_nodes()
            versions = dict(Entity.objects.filter(entity_type="action").values_list("id", "version"))
            batches = Batch.objects.count()
            assert reconcile_action_nodes() == {"created": 0, "updated": 0, "unchanged": 3}
        assert dict(Entity.objects.filter(entity_type="action").values_list("id", "version")) == versions
        assert Batch.objects.count() == batches, "an unchanged reconcile opens no batch"

    @pytest.mark.spec("req-tap-cares-action-node-2")
    def test_a_changed_name_deadline_or_version_updates_the_one_row(self, actions: None, monkeypatch: Any):
        with _bootloader():
            reconcile_action_nodes()
            before = _action("conf").entity_id
            monkeypatch.setitem(_ACTION_NODE_METADATA[f"{ACTION_SCOPE}:conf"], "name", "Renamed")
            monkeypatch.setattr(ConfigurableAction, "DEADLINE", timedelta(minutes=9))
            monkeypatch.setattr(ConfigurableAction, "ACTION_VERSION", 3)
            assert reconcile_action_nodes() == {"created": 0, "updated": 1, "unchanged": 2}
        row = _action("conf")
        assert (row.entity_id, row.name, row.deadline_seconds, row.action_version) == (before, "Renamed", 540.0, 3)
        assert row.entity.name == "Renamed"
        assert Action.objects.filter(action_registry=f"{ACTION_SCOPE}:conf").count() == 1

    @pytest.mark.spec("req-tap-cares-action-node-2")
    def test_changed_secret_kinds_update_the_row(self, actions: None, monkeypatch: Any):
        with _bootloader():
            reconcile_action_nodes()
            monkeypatch.delattr(FixedAction.__mro__[1], "SECRETS")
            monkeypatch.setattr(FixedAction, "SECRET_KINDS", {"zeta_kind": None, "alpha_kind": None}, raising=False)
            assert reconcile_action_nodes()["updated"] == 1
        assert _action("fixed").secret_kinds == ["alpha_kind", "zeta_kind"]


@pytest.mark.django_db
class TestReconcileIsGated:
    @pytest.mark.spec("req-tap-cares-action-capabilities-5")
    def test_refused_without_the_capability(self, actions: None):
        from tap_auth.actors import acting_as
        from tap_auth.errors import CapabilityDenied

        with acting_as(_operator("grid.write", "grid.read", "cares.run_actions")), pytest.raises(CapabilityDenied):
            reconcile_action_nodes()
        assert not Action.objects.exists()

    @pytest.mark.spec("req-tap-cares-action-capabilities-5")
    def test_the_bootloader_can_and_the_action_actor_cannot(self, actions: None):
        from tap_auth.actors import ACTION, acting_as, get_builtin_actor
        from tap_auth.errors import CapabilityDenied

        with acting_as(get_builtin_actor(ACTION)), pytest.raises(CapabilityDenied):
            reconcile_action_nodes()
        assert not Action.objects.exists()
        with _bootloader():
            assert reconcile_action_nodes()["created"] == 3


@pytest.mark.django_db
class TestActionIsInternalOnly:
    @pytest.mark.spec("req-tap-cares-action-node-3")
    def test_natural_key_is_the_registry_key(self):
        assert Action.NATURAL_KEY == ("action_registry",)
        assert Action.INTERNAL_ONLY is True
        assert Action._meta.get_field("action_registry").unique

    @pytest.mark.spec("req-tap-cares-action-node-3")
    def test_a_user_cannot_create_one_through_the_service(self, actions: None):
        from tap_auth.actors import acting_as
        from tap_grid.services import create_node

        payload = {
            "name": "Forged",
            "action_registry": f"{ACTION_SCOPE}:conf",
            "secret_kinds": [],
            "deadline_seconds": 1,
            "action_version": 1,
        }
        with acting_as(_operator("grid.write", "grid.read")):
            result = create_node("action", payload, batch_name="Forge an action", batch_description="test")
        assert not result.success and _mentions_internal(result), result.errors
        assert not Action.objects.exists()

    @pytest.mark.spec("req-tap-cares-action-node-3")
    def test_a_user_cannot_edit_one_through_the_service(self, actions: None):
        from tap_auth.actors import acting_as
        from tap_grid.services import patch_node

        with _bootloader():
            reconcile_action_nodes()
        target = _action("fixed")
        with acting_as(_operator("grid.write", "grid.read")):
            result = patch_node(
                target.entity_id, {"action_version": 99}, batch_name="Edit an action", batch_description="test"
            )
        assert not result.success and _mentions_internal(result), result.errors
        assert _action("fixed").action_version == 2

    @pytest.mark.parametrize("bad", ["shortkey", "bad scope:key", "scope:"])
    def test_the_registry_key_is_scope_and_key(self, bad: str):
        action = Action(name="a", action_registry=bad, secret_kinds=[], deadline_seconds=1, action_version=1)
        with pytest.raises(ValidationError) as raised:
            action.validate()
        assert "action_registry" in raised.value.message_dict


def _create_job_as_the_action_actor(job_id: uuid.UUID, owner_job_id: uuid.UUID) -> Any:
    """One trusted-internal write of an ActionJob, as `run_action` will make it."""
    from tap_auth.actors import ACTION, get_builtin_actor
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    now = datetime.now(UTC).isoformat()
    payload = {
        "name": f"Fixed {now}",
        "status": "running",
        "started_at": now,
        "enqueued_at": now,
        "owner_job_id": str(owner_job_id),
        "run_mode": "full",
        "manual_run": True,
        "manual_run_source": "test",
        "requested_by": 41,
        "run_configuration_id": str(uuid.uuid7()),
        "idempotency_key": "k-1",
    }
    return write_batch(
        [WriteOperation(verb="create_node", type_slug="action_job", payload=payload, entity_id=job_id)],
        caller_context=CallerContext(user=get_builtin_actor(ACTION)),
        batch_name="ActionJob test",
        batch_description="One ActionJob created in one write, naming itself as its owner job.",
        _internal_only_bypass=True,
    )


@pytest.mark.django_db
class TestActionJob:
    @pytest.mark.spec("req-tap-cares-action-job-1")
    def test_carries_run_mixin_and_every_field_of_the_table(self):
        from tap_cares.runs import RunMixin

        assert issubclass(ActionJob, RunMixin)
        assert (ActionJob.SELF_OWNING, ActionJob.HAS_DEADLINE, ActionJob.INTERNAL_ONLY) == (True, True, True)
        assert ActionJob.NATURAL_KEY_REASON == "a run: an act of this grid"
        own = {
            "action_version",
            "source_hash",
            "plugin_slug",
            "plugin_release",
            "plugin_commit",
            "run_configuration_id",
            "run_configuration_history_id",
            "run_configuration_version",
            "secret_ref",
            "idempotency_key",
            "refusal_reason",
            "blocked_by_job_id",
            "manual_run",
            "manual_run_source",
            "requested_by",
            "run_mode",
            "self_test",
            "deadline_at",
            "task_result_id",
            "enqueued_at",
            "task_started_at",
            "effects_recorded",
            "effects",
        }
        mixin = {f.name for f in RunMixin._meta.get_fields()}
        declared = {f.name for f in ActionJob._meta.get_fields() if hasattr(f, "attname")}
        assert own | mixin <= declared
        # Every field the trusted-internal patch path must be able to write is in the service schema.
        assert own | mixin <= set(ActionJob.FIELD_CRUD_SCHEMA)
        assert {m.value for m in ActionRunMode} == {"full", "self_test_only"}
        # No emitter-only field came across with the mirror.
        assert not declared & {
            "sends",
            "outcome",
            "dry_run",
            "dry_run_reason",
            "delivery_conclusion",
            "account_identity",
        }

    @pytest.mark.spec("req-tap-cares-action-job-1")
    @pytest.mark.spec("req-tap-cares-run-node-6")
    def test_created_in_one_write_owning_itself(self):
        job_id = uuid.uuid7()
        result = _create_job_as_the_action_actor(job_id, owner_job_id=job_id)
        assert result.success, [(e.code, e.message) for r in result.results for e in r.errors]
        job = ActionJob.objects.get(entity_id=job_id)
        assert job.owner_job_id == job.entity_id == job_id
        assert (job.status, job.run_mode, job.requested_by, job.effects_recorded) == ("running", "full", 41, 0)
        assert job.effects == [], "a new job lists no effect"
        assert (job.action_version, job.run_configuration_history_id, job.deadline_at) == (None, None, None)
        assert view(job.entity.dimensions) == {"tap.cares": "action_job"}

    @pytest.mark.spec("req-tap-cares-action-job-1")
    def test_a_user_cannot_create_one_through_the_service(self):
        from tap_auth.actors import acting_as
        from tap_grid.services import create_node

        with acting_as(_operator("grid.write", "grid.read")):
            result = create_node(
                "action_job", {"name": "forged"}, batch_name="Forge an action job", batch_description="test"
            )
        assert not result.success and _mentions_internal(result), result.errors
        assert not ActionJob.objects.exists()

    def test_an_effect_is_a_mutation_the_run_announced(self):
        job = ActionJob(name="j", results_written=5)
        assert job.recorded_effects() is False
        job.effects_recorded = 1
        assert job.recorded_effects() is True

    def test_one_run_per_idempotency_key_within_a_configuration(self):
        names = {c.name for c in ActionJob._meta.constraints}
        assert names == {"action_job_idempotency_per_configuration"}


class TestOnlyOwnerJobsOwnThemselves:
    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-cares-run-node-6")
    def test_another_run_type_naming_itself_is_still_refused(self, minted_types: tuple[type[Any], type[Any]]):  # noqa: F811
        from tap_cares.runs import refuse_foreign_self_owner

        _, probe_run_type = minted_types
        assert probe_run_type.SELF_OWNING is False
        probe = probe_run_type(name="probe")
        probe.entity_id = probe.owner_job_id = uuid.uuid7()
        with pytest.raises(ValidationError) as raised:
            refuse_foreign_self_owner(probe_run_type, probe)
        assert "owner_job_id" in raised.value.message_dict
        assert "ActionJob" in str(raised.value)

        job = ActionJob(name="j")
        job.entity_id = job.owner_job_id = uuid.uuid7()
        refuse_foreign_self_owner(ActionJob, job)  # the third owner job: passes
