"""The configuration side of an action: a run configuration of one is written, read, scheduled and seeded.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-action-1, -3, -4),
tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-class-3, -secrets-1, -capabilities-2,
-capabilities-4, -schedule-3, -node-3).

The runs themselves are in `test_action_run.py` and `test_action_context.py`. Each test here reads
the action branch of one site that used to know only collectors and emitters, so it fails if that
branch is missing.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tap_auth.errors import CapabilityDenied
from tap_cares import run_configuration_status as status
from tap_cares.models import Action, ActionJob, CollectionJob, RunConfiguration, Schedule
from tap_cares.registry import reconcile_action_nodes
from tap_cares.run_configuration_consistency import component_of
from tap_cares.seed_guard import seed_problems
from tap_cares.services import create_run_configuration, create_schedule, set_schedule_enabled
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests.fakes import ACTION_CONFIG_SCHEMA, ACTION_SCOPE, FAKE_EMITTER_ENVELOPE_KIND
from tap_cares.tests.test_run_configuration_model import _errors, _operator, _write, _write_as
from tap_grid.caller_context import CallerContext
from tap_grid.models import Edge
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch

CONF = f"{ACTION_SCOPE}:conf"
FIXED = f"{ACTION_SCOPE}:fixed"
OUTBOUND = f"{ACTION_SCOPE}:outbound"
SETTINGS = {"greeting": "hello"}
CRON = "0 0 * * *"


@pytest.fixture
def nodes(actions: None) -> dict[str, Action]:
    """The three test actions, registered and materialized as `Action` nodes."""
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor

    with acting_as(get_builtin_actor(BOOTLOADER)):
        reconcile_action_nodes()
    rows = cast("list[Action]", list(Action.objects.filter(action_registry__startswith=f"{ACTION_SCOPE}:")))
    return {a.action_registry.split(":")[1]: a for a in rows}


@pytest.fixture
def envelopes() -> Iterator[None]:
    """Two loaded envelopes in the actions' scope: one of the kind `outbound` declares, one of another."""
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    saved = secret_registry.all()
    for key, kind in (("declared", FAKE_EMITTER_ENVELOPE_KIND), ("undeclared", "some_other_kind")):
        ref = SecretRef(scope=ACTION_SCOPE, key=key)
        secret = Secret(ref, kind, "test", {"token": f"tok-{key}"}, {}, Path("/dev/null"))
        secret_registry.register(key, secret, scope=ACTION_SCOPE)
    yield
    secret_registry._reset_for_testing(saved)


def _configure(**kw: Any) -> RunConfiguration:
    return create_run_configuration(component=CONF, name=kw.pop("name", "cfg"), settings=dict(SETTINGS), **kw)


def _create_ops(config_id: uuid.UUID, component: Action, **fields: Any) -> list[WriteOperation]:
    payload = {"name": "cfg", "configurability": "configurable", "settings": dict(SETTINGS), **fields}
    return [
        WriteOperation(verb="create_node", type_slug="run_configuration", entity_id=config_id, payload=payload),
        WriteOperation(
            verb="create_edge", from_target=config_id, to_target=component.entity_id, edge_type="CONFIGURES"
        ),
    ]


def _seed(component: Action, **fields: Any) -> tuple[uuid.UUID, Any]:
    """A not-configurable configuration of `component`, written under its own plugin's seed scope."""
    from tap_grid.seed_scope import plugin_seed_scope

    config_id = uuid.uuid7()
    with plugin_seed_scope(ACTION_SCOPE):
        result = _write(_create_ops(config_id, component, configurability="not_configurable", settings={}, **fields))
    return config_id, result


def _seeded(component: Action) -> RunConfiguration:
    config_id, result = _seed(component)
    assert result.success, _errors(result)
    return cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))


def _action_actor() -> Any:
    from tap_auth.actors import ACTION, get_builtin_actor

    return get_builtin_actor(ACTION)


def _job(config: RunConfiguration, **fields: Any) -> ActionJob:
    """One `ActionJob` row of `config`, written as a run would write it, with no task behind it."""
    job_id = uuid.uuid7()
    now = datetime.now(UTC).isoformat()
    payload = {
        "name": "action run",
        "status": "running",
        "started_at": now,
        "enqueued_at": now,
        "owner_job_id": str(job_id),
        "run_mode": "full",
        "run_configuration_id": str(config.entity_id),
        **fields,
    }
    result = write_batch(
        [WriteOperation(verb="create_node", type_slug="action_job", payload=payload, entity_id=job_id)],
        caller_context=CallerContext(user=_action_actor()),
        batch_name="ActionJob test",
        batch_description="One ActionJob of a configuration, for the configuration pages' reads.",
        _internal_only_bypass=True,
    )
    assert result.success, _errors(result)
    return cast("ActionJob", ActionJob.objects.get(entity_id=job_id))


def _schedule_ops(schedule_id: uuid.UUID, config: RunConfiguration) -> list[WriteOperation]:
    return [
        WriteOperation(
            verb="create_node",
            type_slug="schedule",
            entity_id=schedule_id,
            payload={"name": "nightly", "cron_expression": CRON},
        ),
        WriteOperation(
            verb="create_edge", from_target=schedule_id, to_target=config.entity_id, edge_type="SCHEDULED_TARGET"
        ),
    ]


def _as(*capability_names: str) -> Any:
    from tap_auth.actors import acting_as

    return acting_as(_operator(*capability_names))


# --- Configured like a collector --------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-action-1")
class TestConfiguredLikeACollector:
    def test_a_configurable_actions_configuration_is_created_and_stamped(self, nodes: dict[str, Action]):
        cfg = _configure()
        assert (cfg.configurability, cfg.settings) == ("configurable", SETTINGS)
        assert (cfg.schema_id, cfg.schema_version) == (ACTION_CONFIG_SCHEMA["$id"], 1)
        component = component_of(cfg)
        assert component is not None
        assert (component.entity_type, component.registry_key) == ("action", CONF)
        assert component.entity_id == nodes["conf"].entity_id
        assert component.declaration is not None and component.declaration.configurable

    def test_invalid_settings_are_refused_at_save_naming_the_field(self, nodes: dict[str, Action]):
        before = RunConfiguration.objects.count()
        with pytest.raises(RunConfigurationRefused) as refused:
            create_run_configuration(component=CONF, name="bad", settings={"greeting": ""})
        assert any(field == "settings.greeting" for field, _ in refused.value.errors)
        assert RunConfiguration.objects.count() == before

    def test_invalid_settings_are_refused_on_the_generic_write_path_too(self, nodes: dict[str, Action]):
        config_id = uuid.uuid7()
        result = _write(_create_ops(config_id, nodes["conf"], settings={"greeting": "hi", "extra": 1}))
        assert not result.success
        assert "settings" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    def test_an_unregistered_key_is_refused_naming_every_kind(self, nodes: dict[str, Action]):
        with pytest.raises(RunConfigurationRefused, match="no collector, emitter, action, workflow or receiver is registered"):
            create_run_configuration(component=f"{ACTION_SCOPE}:nobody", name="x", settings={})

    def test_it_is_selected_like_a_collectors(self, nodes: dict[str, Action]):
        from tap_cares.run_record import RunConfigurationSelectionError, configurations_of, select_configuration

        only = _configure(name="one")
        assert select_configuration(nodes["conf"], None).entity_id == only.entity_id
        second = _configure(name="two")
        assert {c.entity_id for c in configurations_of(nodes["conf"])} == {only.entity_id, second.entity_id}
        with pytest.raises(RunConfigurationSelectionError, match=f"{CONF} has 2 run configurations"):
            select_configuration(nodes["conf"], None)
        assert select_configuration(nodes["conf"], second.entity_id).entity_id == second.entity_id
        with pytest.raises(RunConfigurationSelectionError, match="does not configure"):
            select_configuration(nodes["fixed"], second.entity_id)

    def test_a_not_configurable_action_has_its_one_seeded_configuration(self, nodes: dict[str, Action]):
        cfg = _seeded(nodes["fixed"])
        assert (cfg.configurability, cfg.settings, cfg.schema_id) == ("not_configurable", {}, "")
        component = component_of(cfg)
        assert component is not None and (component.entity_type, component.registry_key) == ("action", FIXED)

    def test_a_second_configuration_of_a_not_configurable_action_is_refused(self, nodes: dict[str, Action]):
        _seeded(nodes["fixed"])
        _, second = _seed(nodes["fixed"])  # even its own plugin's seed may not add a second
        assert not second.success
        assert "not-configurable-3" in _errors(second)
        assert len(RunConfiguration.objects.filter(configurability="not_configurable")) == 1

    def test_the_service_never_writes_a_not_configurable_actions_configuration(self, nodes: dict[str, Action]):
        with pytest.raises(RunConfigurationRefused):
            create_run_configuration(component=FIXED, name="x", settings={})

    def test_a_configurable_configuration_of_a_not_configurable_action_is_refused(self, nodes: dict[str, Action]):
        result = _write(_create_ops(uuid.uuid7(), nodes["fixed"]))
        assert not result.success
        assert "configurability" in _errors(result)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-action-1")
class TestSitesThatNameTheKind:
    """One read per site that switches on the component kind."""

    def test_registry_key_of_reads_an_actions_key(self, nodes: dict[str, Action]):
        from tap_cares.run_record import registry_key_of

        assert registry_key_of(nodes["conf"]) == CONF

    def test_registry_key_of_refuses_what_is_no_component(self):
        from tap_cares.run_record import registry_key_of

        with pytest.raises(TypeError, match="not a collector, an emitter, an action or a workflow"):
            registry_key_of(SimpleNamespace(name="neither"))

    def test_the_form_reads_an_actions_declaration(self, nodes: dict[str, Action]):
        from tap_cares.config_form import _declaration_of

        declaration = _declaration_of(CONF)
        assert declaration.configurable and declaration.schema == ACTION_CONFIG_SCHEMA
        assert not _declaration_of(FIXED).configurable
        with pytest.raises(LookupError, match="no collector, emitter, action or workflow"):
            _declaration_of(f"{ACTION_SCOPE}:nobody")

    def test_its_state_names_the_action(self, nodes: dict[str, Action]):
        state = status.state_of(_configure())
        assert (state.component_kind, state.component_registry_key) == ("action", CONF)
        assert state.valid and not state.component_unavailable and state.problems == ()

    def test_run_status_lists_an_actions_configuration_with_no_run(self, nodes: dict[str, Action]):
        cfg = _configure()
        summary = status.run_status_of([cfg])[cfg.entity_id]
        assert summary.component_kind == "action"
        assert (summary.last_run_job_id, summary.last_success_job_id, summary.failure_streak) == (None, None, 0)

    def test_run_status_reads_action_jobs_and_no_other_kinds(self, nodes: dict[str, Action]):
        cfg = _configure()
        done = _job(cfg, status="complete", conclusion="complete", finished_at=datetime.now(UTC).isoformat())
        failed = _job(
            cfg,
            status="failed",
            conclusion="failed",
            conclusion_reason="code_raised",
            finished_at=datetime.now(UTC).isoformat(),
        )
        _job(
            cfg, run_mode="self_test_only", status="failed", conclusion="failed", conclusion_reason="code_raised"
        )  # a probe: never a run
        listed = cast("Any", RunConfiguration.objects.filter(entity_id=cfg.entity_id))  # a queryset, as a page passes
        summary = status.run_status_of(listed)[cfg.entity_id]
        assert summary.component_kind == "action"
        assert summary.last_success_job_id == done.entity_id
        assert (summary.last_run_job_id, summary.last_run_status) == (failed.entity_id, "failed")
        assert summary.failure_streak == 1

    def test_runs_of_reads_action_jobs(self, nodes: dict[str, Action]):
        cfg = _configure()
        assert status.runs_of(cfg).model is ActionJob
        assert list(status.runs_of(cfg)) == []
        job = _job(cfg)
        assert [j.entity_id for j in status.runs_of(cfg)] == [job.entity_id]

    def test_runs_of_a_configuration_whose_edge_is_gone_still_finds_its_action_jobs(self, nodes: dict[str, Action]):
        orphan = SimpleNamespace(entity_id=uuid.uuid7())  # no CONFIGURES edge: no kind can be read
        assert status.runs_of(cast("Any", orphan)).model is CollectionJob  # no job of any kind: the empty set
        assert list(status.runs_of(cast("Any", orphan))) == []
        job = _job(cast("Any", orphan))
        found = status.runs_of(cast("Any", orphan))
        assert found.model is ActionJob and [j.entity_id for j in found] == [job.entity_id]

    def test_an_edge_to_a_type_that_is_no_component_kind_is_refused_not_read_as_a_collector(
        self, nodes: dict[str, Action], monkeypatch: pytest.MonkeyPatch
    ):
        cfg = _configure()
        monkeypatch.setattr(status, "_kinds_of", lambda ids: dict.fromkeys(ids, "receiver"))
        with pytest.raises(ValueError, match="not a collector, an emitter, an action or a workflow"):
            status.run_status_of([cfg])
        with pytest.raises(ValueError, match="not a collector, an emitter, an action or a workflow"):
            status.runs_of(cfg)

    def test_nothing_blocks_an_action_while_none_runs(self, nodes: dict[str, Action]):
        assert status.blocker_of(_configure()) is None

    def test_a_running_action_job_blocks_by_the_actions_own_rule(self, nodes: dict[str, Action]):
        """`conf` forbids overlap within a configuration and allows it across them."""
        cfg, sibling = _configure(), _configure(name="sibling")
        job = _job(cfg)
        blocker = status.blocker_of(cfg)
        assert blocker is not None and (blocker.blocking_job_id, blocker.rule) == (job.entity_id, "within")
        assert status.blocker_of(sibling) is None

    def test_a_component_of_an_unknown_kind_is_refused_by_the_blocker_and_the_schedule_target(
        self, nodes: dict[str, Action], monkeypatch: pytest.MonkeyPatch
    ):
        from tap_cares import run_configuration_consistency as consistency

        cfg = _configure()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        unknown = consistency.Component(nodes["conf"].entity_id, "receiver", CONF, None)
        monkeypatch.setattr(consistency, "component_of", lambda config: unknown)
        with pytest.raises(ValueError, match="not a collector, an emitter, an action or a workflow"):
            status.blocker_of(cfg)
        with pytest.raises(ValueError, match="not a collector, an emitter, an action or a workflow"):
            status.resolve_schedule_target(schedule)

    def test_a_schedule_resolves_to_the_action(self, nodes: dict[str, Action]):
        cfg = _configure()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        config, component, problem = status.resolve_schedule_target(schedule)
        assert problem == ""
        assert config is not None and config.entity_id == cfg.entity_id
        assert isinstance(component, Action) and component.entity_id == nodes["conf"].entity_id

    def test_a_schedules_active_runs_count_the_action_jobs_it_triggered(self, nodes: dict[str, Action]):
        cfg = _configure()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        assert status.active_runs_of(schedule) == 0
        running, probe = _job(cfg), _job(cfg, run_mode="self_test_only")
        finished = _job(cfg, status="complete", conclusion="complete")
        fire_id = uuid.uuid7()
        now = datetime.now(UTC).isoformat()
        fire = {"name": "fire", "scheduled_for": now, "fired_at": now, "missed_count": 0, "status": "TRIGGERED"}
        ops = [
            WriteOperation(verb="create_node", type_slug="schedule_fire", entity_id=fire_id, payload=fire),
            WriteOperation(
                verb="create_edge", from_target=schedule.entity_id, to_target=fire_id, edge_type="HAS_FIRED"
            ),
            *(
                WriteOperation(
                    verb="create_edge", from_target=fire_id, to_target=job.entity_id, edge_type="TRIGGERED_ACTION"
                )
                for job in (running, probe, finished)
            ),
        ]
        from tap_auth.actors import SCHEDULER, get_builtin_actor

        result = write_batch(
            ops,
            caller_context=CallerContext(user=get_builtin_actor(SCHEDULER)),
            batch_name="fire test",
            batch_description="A fire that triggered three action jobs, for the active-run count.",
            _internal_only_bypass=True,
        )
        assert result.success, _errors(result)
        assert status.active_runs_of(schedule) == 1  # the running full run; not the probe, not the finished one


# --- Secrets ------------------------------------------------------------------------------------


@pytest.mark.django_db
class TestSecretRefAtSave:
    @pytest.mark.spec("req-tap-cares-action-class-3")
    def test_a_secret_ref_on_a_no_secrets_action_is_refused(self, nodes: dict[str, Action], envelopes: None):
        with pytest.raises(RunConfigurationRefused) as refused:
            _configure(secret_ref=f"{ACTION_SCOPE}:declared")
        assert any(f == "secret_ref" and "declares no SECRET_KINDS" in m for f, m in refused.value.errors)
        assert not RunConfiguration.objects.exists()

    @pytest.mark.spec("req-tap-cares-action-class-3")
    def test_a_no_secrets_actions_configuration_carries_an_empty_ref(self, nodes: dict[str, Action]):
        assert _configure().secret_ref == ""
        assert nodes["conf"].secret_kinds == []

    @pytest.mark.spec("req-tap-cares-action-secrets-1")
    def test_an_envelope_of_an_undeclared_kind_is_refused(self, nodes: dict[str, Action], envelopes: None):
        config_id, result = _seed(nodes["outbound"], secret_ref=f"{ACTION_SCOPE}:undeclared")
        assert not result.success
        assert "is of kind 'some_other_kind'" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    @pytest.mark.spec("req-tap-cares-action-secrets-1")
    def test_an_envelope_of_a_declared_kind_is_accepted(self, nodes: dict[str, Action], envelopes: None):
        config_id, result = _seed(nodes["outbound"], secret_ref=f"{ACTION_SCOPE}:declared")
        assert result.success, _errors(result)
        assert RunConfiguration.objects.get(entity_id=config_id).secret_ref == f"{ACTION_SCOPE}:declared"


# --- Never armed --------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-action-3")
class TestNeverArmed:
    def test_a_create_that_sets_an_arming_field_is_refused(self, nodes: dict[str, Action]):
        config_id = uuid.uuid7()
        result = _write(_create_ops(config_id, nodes["conf"], send_authority=True))
        assert not result.success
        assert "written only by arm_emitter" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    @pytest.mark.parametrize(
        "patch",
        [
            {"send_authority": True},
            {"armed_version": 3},
            {"armed_history_id": 7},
            {"armed_emitter_version": "1"},
            {"armed_source_hash": "a" * 64},
            {"armed_secret_ref": f"{ACTION_SCOPE}:declared"},
        ],
    )
    def test_no_patch_sets_an_arming_field(self, nodes: dict[str, Action], patch: dict[str, Any]):
        cfg = _configure()
        result = _write([WriteOperation(verb="patch_node", target=cfg.entity_id, payload=patch)])
        assert not result.success
        assert "written only by arm_emitter" in _errors(result)
        stored = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        assert not stored.send_authority and stored.armed_version is None and stored.armed_secret_ref == ""

    def test_the_service_has_no_arming_parameter(self, nodes: dict[str, Action]):
        from tap_cares.services import update_run_configuration

        cfg = _configure()
        with pytest.raises(TypeError):
            update_run_configuration(cfg.entity_id, send_authority=True)  # type: ignore[call-arg]

    def test_arm_emitter_refuses_an_actions_configuration(self, nodes: dict[str, Action]):
        from tap_cares.services import arm_emitter
        from tap_cares.services.emission import ArmingRefused

        cfg = _configure()
        operator = _operator("cares.arm_emitters")
        with pytest.raises(ArmingRefused, match="does not configure an emitter"):
            arm_emitter(cfg.entity_id, on=True, caller_context=CallerContext(user=operator))
        stored = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        assert not stored.send_authority and stored.armed_history_id is None

    def test_a_seed_that_arms_is_refused_by_the_seed_guard(self, actions: None, tmp_path: Path):
        fixed, outbound = str(uuid.uuid7()), str(uuid.uuid7())
        armed = _seed_node(fixed) | {"node": {"configurability": "not_configurable", "send_authority": True}}
        plugin = _plugin(
            tmp_path,
            nodes=[armed, _seed_node(outbound)],
            edges=[_seed_configures(fixed, FIXED), _seed_configures(outbound, OUTBOUND)],
        )
        [problem] = seed_problems([plugin])
        assert fixed in problem and "seeding never arms" in problem


# --- Capabilities -------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-action-capabilities-2")
class TestExistingGatesCoverAnAction:
    def test_writing_its_configuration_needs_configure(self, nodes: dict[str, Action]):
        with pytest.raises(CapabilityDenied):
            _configure(caller_context=CallerContext(user=_operator("grid.read", "grid.write")))
        config_id = uuid.uuid7()
        refused = _write_as(
            _operator("grid.read", "grid.write", "cares.run_actions"), _create_ops(config_id, nodes["conf"])
        )
        assert not refused.success
        assert "needs cares.configure" in _errors(refused)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    def test_configure_is_enough_to_write_it(self, nodes: dict[str, Action]):
        config_id = uuid.uuid7()
        holder = _operator("grid.read", "grid.write", "cares.configure")
        result = _write_as(holder, _create_ops(config_id, nodes["conf"]))
        assert result.success, _errors(result)

    def test_scheduling_it_needs_manage_schedules_and_not_schedule_emitters(self, nodes: dict[str, Action]):
        cfg = _configure()
        with _as("cares.schedule_emitters", "cares.toggle_schedules"), pytest.raises(CapabilityDenied) as denied:
            create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        assert "cares.manage_schedules" in str(denied.value)
        assert not Schedule.objects.exists()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        assert Edge.objects.filter(
            from_entity_id=schedule.entity_id, to_entity_id=cfg.entity_id, edge_type="SCHEDULED_TARGET"
        ).exists()

    def test_pausing_it_needs_toggle_schedules_and_not_schedule_emitters(self, nodes: dict[str, Action]):
        cfg = _configure()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        with _as("cares.schedule_emitters", "cares.manage_schedules"), pytest.raises(CapabilityDenied) as denied:
            set_schedule_enabled(schedule, False)
        assert "cares.toggle_schedules" in str(denied.value)
        assert Schedule.objects.get(entity_id=schedule.entity_id).enabled
        with _as("cares.toggle_schedules"):
            set_schedule_enabled(schedule, False)
        assert not Schedule.objects.get(entity_id=schedule.entity_id).enabled

    def test_the_gate_chosen_for_an_action_is_the_collectors(self, nodes: dict[str, Action]):
        from tap_cares.schedule_consistency import configures_an_emitter, schedule_capability

        cfg = _configure()
        assert not configures_an_emitter(cfg.entity_id)
        assert schedule_capability(cfg.entity_id, "cares.manage_schedules") == "cares.manage_schedules"
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        assert schedule_capability(schedule, "cares.toggle_schedules") == "cares.toggle_schedules"

    def test_the_generic_write_path_holds_the_same_gates(self, nodes: dict[str, Action]):
        cfg = _configure()
        base = ("grid.read", "grid.write")
        refused_id = uuid.uuid7()
        refused = _write_as(_operator(*base, "cares.schedule_emitters"), _schedule_ops(refused_id, cfg))
        assert not refused.success
        assert "needs cares.manage_schedules" in _errors(refused)
        assert not Schedule.all_objects.filter(entity_id=refused_id).exists()

        schedule_id = uuid.uuid7()
        created = _write_as(_operator(*base, "cares.manage_schedules"), _schedule_ops(schedule_id, cfg))
        assert created.success, _errors(created)

        pause = [WriteOperation(verb="patch_node", target=schedule_id, payload={"enabled": False})]
        not_paused = _write_as(_operator(*base, "cares.schedule_emitters", "cares.configure"), pause)
        assert not not_paused.success
        assert "needs cares.toggle_schedules" in _errors(not_paused)
        paused = _write_as(_operator(*base, "cares.toggle_schedules"), pause)
        assert paused.success, _errors(paused)
        assert not Schedule.objects.get(entity_id=schedule_id).enabled


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-action-capabilities-4")
class TestControlRecordsStayClosedToTheActionActor:
    """Each batch is written as `tap_cares.action`, which holds `grid.write`, and is refused whole."""

    @staticmethod
    def _harmless() -> WriteOperation:
        """A write the action actor may make alone; in a refused batch it must not survive."""
        return WriteOperation(
            verb="create_node",
            type_slug="action_job",
            entity_id=uuid.uuid7(),
            payload={"name": "rides along", "status": "running", "run_mode": "full"},
        )

    def _refused_whole(self, ops: list[WriteOperation], needle: str) -> None:
        jobs_before = ActionJob.all_objects.count()
        result = write_batch(
            [*ops, self._harmless()],
            caller_context=CallerContext(user=_action_actor()),
            batch_name="action actor test",
            batch_description="A batch the action actor may not write.",
            _internal_only_bypass=True,
        )
        assert not result.success
        assert needle in _errors(result), _errors(result)
        assert ActionJob.all_objects.count() == jobs_before, "a refused batch leaves nothing behind"

    def test_the_actor_holds_grid_write_and_none_of_the_control_capabilities(self):
        from tap_auth import policy

        ctx = CallerContext(user=_action_actor())
        assert policy.can(ctx, "grid.write")
        for capability in (
            "cares.configure",
            "cares.manage_schedules",
            "cares.toggle_schedules",
            "cares.schedule_emitters",
            "cares.arm_emitters",
        ):
            assert not policy.can(ctx, capability), capability

    def test_creating_a_schedule_is_refused(self, nodes: dict[str, Action]):
        schedule_id = uuid.uuid7()
        create = WriteOperation(
            verb="create_node",
            type_slug="schedule",
            entity_id=schedule_id,
            payload={"name": "self-made", "cron_expression": CRON},
        )
        self._refused_whole([create], "needs cares.manage_schedules")
        assert not Schedule.all_objects.filter(entity_id=schedule_id).exists()

    def test_changing_a_schedule_is_refused(self, nodes: dict[str, Action]):
        cfg = _configure()
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        retime = WriteOperation(verb="patch_node", target=schedule.entity_id, payload={"cron_expression": "* * * * *"})
        self._refused_whole([retime], "needs cares.manage_schedules")
        pause = WriteOperation(verb="patch_node", target=schedule.entity_id, payload={"enabled": False})
        self._refused_whole([pause], "needs cares.toggle_schedules")
        stored = Schedule.objects.get(entity_id=schedule.entity_id)
        assert (stored.cron_expression, stored.enabled) == (CRON, True)

    def test_writing_a_scheduled_target_edge_is_refused(self, nodes: dict[str, Action]):
        cfg, other = _configure(name="one"), _configure(name="two")
        with _as("cares.manage_schedules"):
            schedule = create_schedule(name="nightly", cron_expression=CRON, run_configuration=cfg)
        retarget = WriteOperation(
            verb="create_edge", from_target=schedule.entity_id, to_target=other.entity_id, edge_type="SCHEDULED_TARGET"
        )
        self._refused_whole([retarget], "needs cares.manage_schedules")
        targets = Edge.objects.filter(from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET")
        found = targets.values_list("to_entity_id", flat=True)  # type: ignore[misc]  # django-stubs: BaseModel manager
        assert list(found) == [cfg.entity_id]

    def test_writing_a_run_configuration_and_its_configures_edge_is_refused(self, nodes: dict[str, Action]):
        config_id = uuid.uuid7()
        self._refused_whole(_create_ops(config_id, nodes["conf"]), "needs cares.configure")
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()
        assert not Edge.all_objects.filter(from_entity_id=config_id, edge_type="CONFIGURES").exists()

    def test_editing_a_run_configuration_is_refused(self, nodes: dict[str, Action]):
        cfg = _configure()
        edit = WriteOperation(verb="patch_node", target=cfg.entity_id, payload={"settings": {"greeting": "mine"}})
        self._refused_whole([edit], "needs cares.configure")
        assert RunConfiguration.objects.get(entity_id=cfg.entity_id).settings == SETTINGS

    def test_setting_an_arming_field_is_refused(self, nodes: dict[str, Action]):
        cfg = _configure()
        arm = WriteOperation(verb="patch_node", target=cfg.entity_id, payload={"send_authority": True})
        self._refused_whole([arm], "written only by arm_emitter")
        assert not RunConfiguration.objects.get(entity_id=cfg.entity_id).send_authority


# --- The seed guard -----------------------------------------------------------------------------


def _plugin(tmp_path: Path, *, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> Any:
    doc = {"metadata": {}, "_reserved": {}, "batches": [{"nodes": nodes, "edges": edges}]}
    (tmp_path / "seed.grift.json").write_text(json.dumps(doc))
    manifest = SimpleNamespace(
        slug=ACTION_SCOPE, plugin_root=tmp_path, grift=[SimpleNamespace(name="seed", path="seed.grift.json")]
    )
    return SimpleNamespace(manifest=manifest)


def _seed_node(config_id: str, configurability: str = "not_configurable") -> dict[str, Any]:
    return {
        "entity": {"entity_id": config_id, "entity_type": "run_configuration"},
        "node": {"configurability": configurability},
    }


def _seed_configures(config_id: str, key: str, **endpoint: Any) -> dict[str, Any]:
    endpoint = endpoint or {"to_key": {"entity_type": "action", "key": {"action_registry": key}}}
    return {"edge": {"edge_type": "CONFIGURES", "from_entity_id": config_id, **endpoint}}


def _seed_schedule(target: str) -> dict[str, Any]:
    return {"edge": {"edge_type": "SCHEDULED_TARGET", "from_entity_id": str(uuid.uuid7()), "to_entity_id": target}}


class TestSeedGuard:
    """The `actions` fixture registers one configurable action and two not-configurable ones."""

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_one_seed_for_each_not_configurable_action_passes(self, actions: None, tmp_path: Path):
        fixed, outbound = str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound)],
            edges=[_seed_configures(fixed, FIXED), _seed_configures(outbound, OUTBOUND)],
        )
        assert seed_problems([plugin]) == []

    @pytest.mark.spec("req-tap-cares-action-schedule-3")
    def test_a_bundle_schedule_on_an_actions_seeded_configuration_passes(self, actions: None, tmp_path: Path):
        fixed, outbound = str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound)],
            edges=[
                _seed_configures(fixed, FIXED),
                _seed_configures(outbound, OUTBOUND),
                _seed_schedule(fixed),
                _seed_schedule(outbound),
            ],
        )
        assert seed_problems([plugin]) == []

    @pytest.mark.spec("req-tap-cares-action-schedule-3")
    def test_the_refusal_of_a_bundle_schedule_stays_the_emitters(self, tmp_path: Path):
        """The same bundle shape, naming an emitter, is still refused; naming an action it is not."""
        key, cid = f"{ACTION_SCOPE}:sender", str(uuid.uuid7())
        as_emitter = {"to_key": {"entity_type": "emitter", "key": {"emitter_registry": key}}}
        emitter = _plugin(
            tmp_path, nodes=[_seed_node(cid)], edges=[_seed_configures(cid, key, **as_emitter), _seed_schedule(cid)]
        )
        assert any("emitter's run configuration" in p for p in seed_problems([emitter], registered=[key]))
        action = _plugin(tmp_path, nodes=[_seed_node(cid)], edges=[_seed_configures(cid, key), _seed_schedule(cid)])
        assert seed_problems([action], registered=[key]) == []

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_a_not_configurable_action_with_no_seed_is_refused(self, actions: None, tmp_path: Path):
        outbound = str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_seed_node(outbound)], edges=[_seed_configures(outbound, OUTBOUND)])
        [problem] = seed_problems([plugin])
        assert FIXED in problem and "exactly one" in problem and "seed 0" in problem

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_a_not_configurable_action_with_two_seeds_is_refused(self, actions: None, tmp_path: Path):
        a, b, outbound = str(uuid.uuid7()), str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(a), _seed_node(b), _seed_node(outbound)],
            edges=[_seed_configures(a, FIXED), _seed_configures(b, FIXED), _seed_configures(outbound, OUTBOUND)],
        )
        [problem] = seed_problems([plugin])
        assert FIXED in problem and "seed 2" in problem

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_a_configurable_action_with_any_seed_is_refused(self, actions: None, tmp_path: Path):
        fixed, outbound, conf = str(uuid.uuid7()), str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound), _seed_node(conf, "configurable")],
            edges=[
                _seed_configures(fixed, FIXED),
                _seed_configures(outbound, OUTBOUND),
                _seed_configures(conf, CONF),
            ],
        )
        [problem] = seed_problems([plugin])
        assert CONF in problem and "is configurable" in problem and conf in problem

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_a_seed_naming_an_action_no_plugin_registers_is_refused(self, actions: None, tmp_path: Path):
        fixed, outbound, stray = str(uuid.uuid7()), str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound), _seed_node(stray)],
            edges=[
                _seed_configures(fixed, FIXED),
                _seed_configures(outbound, OUTBOUND),
                _seed_configures(stray, f"{ACTION_SCOPE}:nobody"),
            ],
        )
        [problem] = seed_problems([plugin])
        assert "names action" in problem and "no installed plugin registers" in problem

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_an_action_is_judged_from_the_action_registry_not_a_collectors(self, actions: None, tmp_path: Path):
        """A seed that names an action's key as a collector does not count as the action's seed."""
        fixed, outbound = str(uuid.uuid7()), str(uuid.uuid7())
        as_collector = {"to_key": {"entity_type": "collector", "key": {"collector_registry": FIXED}}}
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound)],
            edges=[_seed_configures(fixed, FIXED, **as_collector), _seed_configures(outbound, OUTBOUND)],
        )
        problems = seed_problems([plugin])
        # The endpoint itself is refused: the key is no collector's, whatever else is registered under it.
        assert any(f"names collector {FIXED!r}" in p and "registered as action" in p for p in problems)
        # And the action is still short of its one seed.
        assert any(FIXED in p and "seed 0" in p for p in problems)

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_an_endpoint_naming_a_collectors_key_as_an_action_is_refused(self, actions: None, tmp_path: Path):
        """A key registered only as a collector does not make an `action` endpoint resolve."""
        from tap.pytest_harness import isolated_registry
        from tap_cares.registry import collector_registry
        from tap_cares.tests.fakes import HappyCollector

        fixed, outbound, stray = str(uuid.uuid7()), str(uuid.uuid7()), str(uuid.uuid7())
        with isolated_registry(collector_registry):
            collector_registry.register("only_a_collector", HappyCollector, scope=ACTION_SCOPE)
            plugin = _plugin(
                tmp_path,
                nodes=[_seed_node(fixed), _seed_node(outbound), _seed_node(stray)],
                edges=[
                    _seed_configures(fixed, FIXED),
                    _seed_configures(outbound, OUTBOUND),
                    _seed_configures(stray, f"{ACTION_SCOPE}:only_a_collector"),
                ],
            )
            problems = seed_problems([plugin])
        assert any("names action" in p and "registers as a action" in p and "registered as collector" in p for p in problems)

    @pytest.mark.spec("req-tap-cares-action-node-3")
    def test_a_seeded_edge_naming_an_action_by_entity_id_is_refused(self, actions: None, tmp_path: Path):
        fixed, outbound = str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(
            tmp_path,
            nodes=[_seed_node(fixed), _seed_node(outbound)],
            edges=[
                _seed_configures(fixed, FIXED, to_entity_id=str(uuid.uuid7())),
                _seed_configures(outbound, OUTBOUND),
            ],
        )
        problems = seed_problems([plugin])
        by_id = [p for p in problems if "natural key" in p]
        assert len(by_id) == 1
        assert '"action_registry"' in by_id[0] and "req-tap-cares-action-node-3" in by_id[0]
        assert any(FIXED in p and "exactly one" in p for p in problems), "and the action is left with no seed"

    @pytest.mark.spec("req-tap-cares-runconfig-action-4")
    def test_the_guard_says_what_it_checks_for_an_action(self):
        from tap_cares.guards.schedule_grift import ScheduleGriftTargetsGuard

        assert "collector, emitter or action" in ScheduleGriftTargetsGuard.description
        assert "a collector or an action" in ScheduleGriftTargetsGuard.description


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-action-1")
def test_a_due_schedule_on_an_action_starts_an_action_run_and_no_other_kind(nodes: dict[str, Action]):
    """A due slot on an action's configuration goes down the action's own path, never another kind's."""
    from tap_cares.models import EmissionJob, ScheduleFire
    from tap_cares.services import evaluate_tick

    cfg = _configure()
    with _as("cares.manage_schedules"):
        create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=cfg)
    fires = evaluate_tick(now=datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1))
    assert not CollectionJob.all_objects.exists()
    assert not EmissionJob.all_objects.exists()
    assert [ScheduleFire.objects.get(entity_id=f.entity_id).status for f in fires] == ["TRIGGERED"]
    job = cast("ActionJob", ActionJob.objects.get())
    assert job.run_configuration_id == cfg.entity_id
    assert Edge.objects.filter(edge_type="TRIGGERED_ACTION", to_entity_id=job.entity_id).count() == 1
    # The test action's `act` declares nothing about its scopes, so its run fails by the run report's
    # own rule; the fire still triggered it.
    assert (job.status, job.conclusion_reason) == ("failed", "scopes_undeclared")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-action-node-4")
def test_a_key_held_by_two_kinds_is_refused_not_resolved_to_the_first(nodes: dict[str, Action]):
    """The service never picks one of two components that share a registry key."""
    from tap_cares.models import Collector
    from tap_cares.services.run_configuration import _component

    twin = Collector(name="twin", description="", collector_registry=CONF)
    with pytest.MonkeyPatch.context() as patch:
        real = Collector.objects.filter

        def also_a_collector(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("collector_registry") == CONF:
                return SimpleNamespace(first=lambda: twin)
            return real(*args, **kwargs)

        patch.setattr(Collector.objects, "filter", also_a_collector)
        with pytest.raises(RunConfigurationRefused) as raised:
            _component(CONF)
    assert "more than one kind" in str(raised.value)


@pytest.mark.spec("req-tap-cares-action-node-4")
def test_the_form_refuses_a_key_two_kinds_hold(actions: None):
    from tap.pytest_harness import isolated_registry
    from tap_cares.config_form import _declaration_of
    from tap_cares.registry import collector_registry
    from tap_cares.tests.fakes import HappyCollector

    with isolated_registry(collector_registry):
        collector_registry.register("conf", HappyCollector, scope=ACTION_SCOPE)
        with pytest.raises(LookupError) as raised:
            _declaration_of(CONF)
    assert "more than one kind" in str(raised.value)



@pytest.mark.spec("req-tap-cares-runconfig-action-4")
def test_the_seed_guard_reads_a_one_shot_registered_iterable_once(actions: None, tmp_path: Path):
    fixed = str(uuid.uuid7())
    plugin = _plugin(tmp_path, nodes=[_seed_node(fixed)], edges=[_seed_configures(fixed, FIXED)])
    assert seed_problems([plugin], registered=iter([FIXED])) == seed_problems([plugin], registered=[FIXED])
