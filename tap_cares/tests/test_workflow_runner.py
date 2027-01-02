"""A workflow run through its real entry point: `run_workflow`, the task it enqueues, the dispatch into `act()`, the
wait, and the parent's close (req-tap-cares-workflow-entry, -nested-wait, -status, -node; tap#1894).

Every run here starts at `run_workflow` on a registered workflow with a reconciled `Workflow` node and its own run
configuration, which carries the run-configuration ids of its steps. Step runs go through the existing collector
service on the immediate task backend, so a step has closed by the time `start_run` returns, and the parent has
closed by the time `run_workflow` returns.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from tap_auth.actors import acting_as
from tap_auth.errors import CapabilityDenied, MissingActor
from tap_cares import NO_SECRETS
from tap_cares.emitters import NO_SELF_TEST
from tap_cares.workflows import runner
from tap_cares.workflows.base import WorkflowBase
from tap_cares.workflows.context import WorkflowContext
from tap_cares.workflows.runner import run_workflow_job, wait_for_step

pytestmark = pytest.mark.spec("req-tap-cares-workflow-nested-wait")


class _Model:
    """A stand-in for a job model: `all_objects.filter(...).values(...).first()` returns the scripted rows, in order."""

    __name__ = "FakeJob"

    def __init__(self, statuses: list[str | None]) -> None:
        self._statuses = list(statuses)
        self.all_objects = self

    def filter(self, **_: Any) -> _Model:
        return self

    def values(self, *_: Any) -> _Model:
        return self

    def first(self) -> dict[str, str] | None:
        status = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]
        if status is None:
            return None
        return {"status": status, "conclusion": {"running": "", "complete": "partial"}.get(status, "failed")}


class TestWait:
    def test_a_running_step_is_polled_until_it_closes(self) -> None:
        sleeps: list[float] = []
        model = _Model(["running", "running", "complete"])
        closed = wait_for_step(model, "step-1", sleep=sleeps.append, poll=0.5)
        assert closed == ("complete", "partial")  # the status and the conclusion: the first alone is not the outcome
        assert sleeps == [0.5, 0.5]

    def test_a_step_closed_at_once_is_not_polled(self) -> None:
        sleeps: list[float] = []
        assert wait_for_step(_Model(["failed"]), "step-1", sleep=sleeps.append) == ("failed", "failed")
        assert sleeps == []

    @pytest.mark.parametrize(
        ("status", "conclusion", "completed"),
        [
            ("complete", "complete", True),
            ("complete", "partial", False),
            ("complete", "failed", False),
            ("failed", "failed", False),
            ("abandoned", "", False),
            ("refused", "", False),
            ("unknown", "", False),
        ],
    )
    def test_only_a_step_that_closed_and_concluded_complete_completed(
        self, status: str, conclusion: str, completed: bool
    ) -> None:
        from tap_cares.workflows.context import Step

        assert runner.step_completed(status, conclusion) is completed
        step = Step(name="s", kind="collector", key=OK, run_id="r", status=status, conclusion=conclusion)
        assert step.completed is completed

    def test_a_missing_step_row_is_an_error_not_a_wait(self) -> None:
        with pytest.raises(LookupError, match="has no FakeJob row"):
            wait_for_step(_Model([None]), "step-1", sleep=lambda _: None)


SCOPE = "runner_fixture"
OK = f"{SCOPE}:runner_ok"
BAD = f"{SCOPE}:runner_bad"
FLOW = f"{SCOPE}:runner_flow"

# What the fixture workflow does in a test: its `act` and `on_step_failure` bodies, set per test.
BODIES: dict[str, Any] = {}

FLOW_CONFIG_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/runner_flow_config.schema.json",
    "type": "object",
    "required": ["ok", "bad"],
    "properties": {
        "ok": {"type": "string", "title": "Run configuration of the step that completes"},
        "bad": {"type": "string", "title": "Run configuration of the step that fails"},
    },
    "additionalProperties": False,
}


class RunnerFlow(WorkflowBase):
    """The fixture workflow: configurable, its configuration naming each step's own run configuration (Q498)."""

    WORKFLOW_VERSION: ClassVar[int] = 4
    DEADLINE: ClassVar[timedelta] = timedelta(hours=1)
    MANIFEST: ClassVar[Any] = frozenset([("collector", OK, (1, 5)), ("collector", BAD, (1, 5))])
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = FLOW_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def act(self, ctx: WorkflowContext) -> None:
        BODIES["act"](self, ctx)

    def on_step_failure(self, step: Any) -> None:
        BODIES.get("on_step_failure", lambda workflow, failed: None)(self, step)


def _collector(short: str, *, fails: bool) -> None:
    from tap_cares.collectors import CollectorBase
    from tap_cares.registry import collector_registry, register_collector
    from tap_cares.tests.fakes import NotConfigurable

    class Step(NotConfigurable, CollectorBase):
        COLLECTOR_VERSION = 2

        def run(self, ctx: Any) -> None:
            if fails:
                raise RuntimeError("the step fails on purpose")
            ctx.report.declare_no_scopes()

    if collector_registry.get_optional(short, scope=SCOPE) is None:
        register_collector(key=short, cls=Step, scope=SCOPE, name=short, description="runner fixture")


def uuid_of(text: str) -> Any:
    import uuid

    return uuid.UUID(text)


def _cfg(key: str) -> str:
    """The step's own run configuration: the one that configures the collector registered as `key`."""
    from tap_cares.models import Collector
    from tap_cares.run_record import configurations_of

    configured = configurations_of(Collector.objects.get(collector_registry=key))
    assert len(configured) == 1, f"{key} must have exactly one seeded run configuration, has {len(configured)}"
    return str(configured[0].entity_id)


class Flow:
    """Handle on the registered fixture workflow: its node, its configurations and its starts."""

    def __init__(self, workflow: Any) -> None:
        self.workflow = workflow
        self.operator = _operator("cares.run_workflows", "cares.run_collectors")

    def configure(self, name: str = "nightly", **kw: Any) -> Any:
        from tap_cares.services import create_run_configuration

        return create_run_configuration(
            component=FLOW, name=name, settings={"ok": _cfg(OK), "bad": _cfg(BAD)}, **kw
        )

    def run(self, config: Any = None, *, user: Any = None, **kw: Any) -> Any:
        """Start the workflow as `user` (the operator by default); on return the run has closed."""
        from tap_cares.services import run_workflow

        with acting_as(user or self.operator):
            job = run_workflow(self.workflow, run_configuration=config, **kw)
        job.refresh_from_db()
        return job


def _operator(*capability_names: str) -> Any:
    from tap_cares.tests.test_run_configuration_model import _operator as operator

    return operator(*capability_names)


@pytest.fixture
def flow(transactional_db: Any) -> Iterator[Flow]:
    """Register the fixture workflow and its two step collectors, reconcile their nodes, seed the steps' configurations."""
    from tap.pytest_harness import isolated_registry
    from tap_auth.actors import BOOTLOADER, get_builtin_actor
    from tap_cares.models import Workflow
    from tap_cares.registry import collector_registry, reconcile_collector_nodes
    from tap_cares.tests.fakes import seed_test_configurations
    from tap_cares.workflows.registry import (
        _WORKFLOW_NODE_METADATA,
        reconcile_workflow_nodes,
        register_workflow,
        workflow_registry,
    )

    saved = dict(_WORKFLOW_NODE_METADATA)
    BODIES.clear()
    try:
        with isolated_registry(workflow_registry, collector_registry):
            _collector("runner_ok", fails=False)
            _collector("runner_bad", fails=True)
            register_workflow("runner_flow", RunnerFlow, scope=SCOPE, name="Runner flow")
            with acting_as(get_builtin_actor(BOOTLOADER)):
                reconcile_collector_nodes()
                assert reconcile_workflow_nodes() == {"created": 1, "updated": 0, "unchanged": 0}
            seed_test_configurations()
            yield Flow(Workflow.objects.get(workflow_registry=FLOW))
    finally:
        BODIES.clear()
        _WORKFLOW_NODE_METADATA.clear()
        _WORKFLOW_NODE_METADATA.update(saved)


def _batch_of(job: Any) -> Any:
    from tap_grid.models import Batch

    return Batch.objects.get(entity_id=runner.lifecycle_batch_id_of(job.entity_id))


@pytest.mark.spec("req-tap-cares-workflow-node")
class TestWorkflowNode:
    def test_the_node_carries_what_the_class_declares(self, flow: Flow) -> None:
        node = flow.workflow
        assert (node.name, node.workflow_registry, node.workflow_version) == ("Runner flow", FLOW, 4)
        assert (node.secret_kinds, node.deadline_seconds) == ([], 3600.0)

    def test_reconcile_is_idempotent_and_patches_drift(self, flow: Flow) -> None:
        from tap_auth.actors import BOOTLOADER, get_builtin_actor
        from tap_cares.workflows.registry import _WORKFLOW_NODE_METADATA, reconcile_workflow_nodes

        with acting_as(get_builtin_actor(BOOTLOADER)):
            assert reconcile_workflow_nodes() == {"created": 0, "updated": 0, "unchanged": 1}
            _WORKFLOW_NODE_METADATA[FLOW] = {"name": "Renamed flow"}
            assert reconcile_workflow_nodes() == {"created": 0, "updated": 1, "unchanged": 0}
        flow.workflow.refresh_from_db()
        assert flow.workflow.name == "Renamed flow"

    def test_reconcile_needs_its_capability(self, flow: Flow) -> None:
        from tap_cares.workflows.registry import reconcile_workflow_nodes

        with acting_as(_operator("cares.run_workflows")), pytest.raises(CapabilityDenied):
            reconcile_workflow_nodes()

    def test_a_configuration_configures_the_workflow_node(self, flow: Flow) -> None:
        from tap_cares.run_configuration_consistency import component_of

        config = flow.configure()
        component = component_of(config)
        assert component is not None and component.entity_id == flow.workflow.entity_id
        assert runner.workflow_of(config.entity_id).entity_id == flow.workflow.entity_id


@pytest.mark.spec("req-tap-cares-workflow-entry")
class TestEntry:
    def test_only_run_workflow_enqueues_the_task(self) -> None:
        root = Path(runner.__file__).resolve().parents[2]
        callers = sorted(
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "/tests/" not in str(path)
            and ".venv" not in path.parts
            and "node_modules" not in path.parts
            and "run_workflow_job.using(" in path.read_text(encoding="utf-8", errors="replace")
        )
        assert callers == ["tap_cares/services/workflow.py"]

    def test_a_caller_without_the_capability_is_refused_before_any_write(self, flow: Flow) -> None:
        from tap_cares.models import WorkflowJob
        from tap_grid.models import Batch

        config = flow.configure()
        batches = Batch.objects.count()
        with pytest.raises(CapabilityDenied):
            flow.run(config, user=_operator("cares.run_collectors"))
        assert not WorkflowJob.all_objects.exists() and Batch.objects.count() == batches

    def test_a_token_scoped_caller_is_refused_before_any_write(self, flow: Flow) -> None:
        """The worker cannot know a token's scopes, so it would check steps against the user's full grants."""
        from tap_cares.models import WorkflowJob
        from tap_cares.services import run_workflow
        from tap_grid.caller_context import CallerContext
        from tap_grid.models import Batch

        config = flow.configure()
        batches = Batch.objects.count()
        holder = _operator("cares.run_workflows", "cares.run_collectors", "ai.delegate")
        scoped = CallerContext(user=holder, scope_ceiling=frozenset({"cares.run_workflows"}))
        with pytest.raises(CapabilityDenied, match="scoped access token"):
            run_workflow(flow.workflow, run_configuration=config, caller_context=scoped)
        assert not WorkflowJob.all_objects.exists() and Batch.objects.count() == batches
        # The same user, unscoped, starts it.
        BODIES["act"] = lambda workflow, ctx: None
        assert flow.run(config, user=holder).status == "complete"

    def test_a_start_with_no_named_requester_is_refused_before_any_write(self, flow: Flow) -> None:
        from tap_auth.actors import WORKFLOW, get_builtin_actor
        from tap_cares.models import WorkflowJob
        from tap_cares.services import run_workflow
        from tap_grid.caller_context import get_caller_context, set_caller_context

        config = flow.configure()
        ambient = get_caller_context()
        set_caller_context(None)
        try:
            with pytest.raises(MissingActor):
                run_workflow(flow.workflow, run_configuration=config)
        finally:
            set_caller_context(ambient)
        # The workflow's own program actor is not a requester: it holds no cares.run_workflows.
        with pytest.raises(CapabilityDenied):
            flow.run(config, user=get_builtin_actor(WORKFLOW))
        assert not WorkflowJob.all_objects.exists()

    def test_a_run_records_its_requester_its_configuration_and_its_code(self, flow: Flow) -> None:
        BODIES["act"] = lambda workflow, ctx: None
        config = flow.configure()
        job = flow.run(config)
        assert (job.status, job.conclusion, job.closed_by) == ("complete", "complete", "run")
        assert job.requested_by == flow.operator.pk
        assert job.owner_job_id == job.entity_id
        assert job.run_configuration_id == config.entity_id
        assert job.run_configuration_history_id and job.run_configuration_version == 1
        assert (job.workflow_version, job.plugin_slug) == (4, SCOPE)
        assert job.task_started_at is not None and job.deadline_at == job.task_started_at + timedelta(hours=1)

    def test_the_workflow_reads_its_pinned_settings_and_cannot_change_them(self, flow: Flow) -> None:
        seen: dict[str, Any] = {}

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            seen.update(ctx.settings)
            with pytest.raises(TypeError):
                ctx.settings["ok"] = "another"  # type: ignore[index]

        BODIES["act"] = act
        job = flow.run(flow.configure())
        assert job.status == "complete", job.failure
        assert seen == {"ok": _cfg(OK), "bad": _cfg(BAD)}

    def test_the_only_configuration_is_chosen_and_one_of_two_must_be_named(self, flow: Flow) -> None:
        from tap_cares.run_record import RunConfigurationSelectionError

        BODIES["act"] = lambda workflow, ctx: None
        only = flow.configure()
        assert flow.run().run_configuration_id == only.entity_id
        flow.configure(name="weekly")
        with pytest.raises(RunConfigurationSelectionError):
            flow.run()

    def test_the_lifecycle_batch_is_the_runs_own_and_is_sealed(self, flow: Flow) -> None:
        from tap_grid.models import BatchStatus

        BODIES["act"] = lambda workflow, ctx: None
        job = flow.run(flow.configure())
        batch = _batch_of(job)
        assert (batch.source, batch.status) == (runner.LIFECYCLE_BATCH_SOURCE, BatchStatus.CLOSED)

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            raise ValueError("stop")

        BODIES["act"] = act
        failed = flow.run(flow.configure(name="weekly"))
        assert _batch_of(failed).status == BatchStatus.FAILED

    def test_a_repeated_idempotency_key_returns_the_first_run(self, flow: Flow) -> None:
        from tap_cares.models import WorkflowJob

        BODIES["act"] = lambda workflow, ctx: None
        config = flow.configure()
        first = flow.run(config, idempotency_key="fire-1")
        again = flow.run(config, idempotency_key="fire-1")
        assert again.entity_id == first.entity_id and WorkflowJob.objects.count() == 1
        assert flow.run(config, idempotency_key="fire-2").entity_id != first.entity_id

    def test_two_starts_at_once_with_one_key_make_one_run(self, flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
        """The lookup runs before the transaction, so two callers can both miss. The key's uniqueness refuses the
        second one's job, its transaction rolls back, and it is handed the run the first opened."""
        from tap_cares.models import WorkflowJob
        from tap_cares.services import workflow as service
        from tap_grid.models import Batch

        BODIES["act"] = lambda workflow, ctx: None
        config = flow.configure()
        first = flow.run(config, idempotency_key="fire-1")
        batches = Batch.objects.count()
        real, lookups = service._job_for_key, []

        def misses_once(*args: Any) -> Any:
            lookups.append(args)
            return None if len(lookups) == 1 else real(*args)

        monkeypatch.setattr(service, "_job_for_key", misses_once)
        again = flow.run(config, idempotency_key="fire-1")
        assert again.entity_id == first.entity_id and len(lookups) == 2
        assert [job.entity_id for job in WorkflowJob.all_objects.all()] == [first.entity_id]
        assert Batch.objects.count() == batches  # the second start's lifecycle batch rolled back with its job

    def test_a_start_at_the_overlap_limit_is_one_closed_refusal_and_no_task(self, flow: Flow) -> None:
        from tap_cares.models import WorkflowJob

        config = flow.configure()
        inner: list[Any] = []

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            # The parent is running: a second start of the same configuration is at its limit.
            if not inner:
                inner.append(flow.run(config))

        BODIES["act"] = act
        outer = flow.run(config)
        refused = inner[0]
        assert outer.status == "complete", outer.failure
        assert (refused.status, refused.refusal_reason, refused.conclusion_reason) == (
            "failed",
            "overlap_refused",
            "overlap_refused",
        )
        assert refused.blocked_by_job_id == outer.entity_id
        assert refused.task_started_at is None and refused.run_configuration_history_id is None
        assert WorkflowJob.objects.count() == 2

    def test_a_start_that_rolls_back_leaves_neither_job_nor_batch(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tap_cares.models import WorkflowJob
        from tap_grid.models import Batch

        config = flow.configure()
        batches = Batch.objects.count()

        class _Down:
            @staticmethod
            def using(**_: Any) -> Any:
                raise RuntimeError("the queue is down")

        monkeypatch.setattr("tap_cares.services.workflow.run_workflow_job", _Down)
        with pytest.raises(RuntimeError, match="the queue is down"):
            flow.run(config)
        assert not WorkflowJob.all_objects.exists() and Batch.objects.count() == batches

    def test_the_run_is_enqueued_on_the_workflow_queue(self, flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap import serving

        queues: list[str] = []
        real = run_workflow_job.using

        class _Spy:
            @staticmethod
            def using(**kw: Any) -> Any:
                queues.append(kw["queue_name"])
                return real(**kw)

        BODIES["act"] = lambda workflow, ctx: None
        monkeypatch.setattr("tap_cares.services.workflow.run_workflow_job", _Spy)
        assert flow.run(flow.configure()).status == "complete"
        assert queues == [serving.WORKFLOW_QUEUE]


@pytest.mark.spec("req-tap-cares-workflow-entry")
class TestTheTaskRefusesWhatItWasNotGiven:
    def _held(self, flow: Flow, monkeypatch: pytest.MonkeyPatch, name: str) -> tuple[Any, tuple[str, ...]]:
        """Admit a run without executing its task: the job, and the payload that was enqueued."""
        captured: list[tuple[str, ...]] = []

        class _Queue:
            @staticmethod
            def using(**_: Any) -> Any:
                return _Queue

            @staticmethod
            def enqueue(*args: str) -> Any:
                captured.append(args)
                return type("Queued", (), {"id": ""})()

        with monkeypatch.context() as patch:
            patch.setattr("tap_cares.services.workflow.run_workflow_job", _Queue)
            job = flow.run(flow.configure(name=name))
        return job, captured[0]

    def test_a_foreign_batch_or_another_workflow_runs_nothing(self, flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
        ran: list[str] = []
        BODIES["act"] = lambda workflow, ctx: ran.append("ran")
        held, payload = self._held(flow, monkeypatch, "held")
        other, other_payload = self._held(flow, monkeypatch, "other")
        assert held.status == "running" and payload == (str(flow.workflow.entity_id), str(held.entity_id), payload[2])
        # Another run's lifecycle batch; then a node that is not the workflow the job's configuration configures.
        run_workflow_job.func(payload[0], payload[1], other_payload[2])
        run_workflow_job.func(str(other.entity_id), payload[1], payload[2])
        held.refresh_from_db()
        assert (held.status, held.task_started_at, held.workflow_version) == ("running", None, None)
        assert ran == []
        # The payload run_workflow wrote runs; a second delivery of it does not run again.
        run_workflow_job.func(*payload)
        run_workflow_job.func(*payload)
        held.refresh_from_db()
        assert held.status == "complete" and ran == ["ran"]


    def test_a_configuration_retired_while_the_run_is_queued_closes_misconfigured(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Not left queued for the mop-up to abandon: the delivery closes it, and no workflow code runs."""
        from tap_cares.services import delete_run_configuration
        from tap_grid.models import BatchStatus

        ran: list[str] = []
        BODIES["act"] = lambda workflow, ctx: ran.append("ran")
        held, payload = self._held(flow, monkeypatch, "held")
        delete_run_configuration(held.run_configuration_id)
        run_workflow_job.func(*payload)
        held.refresh_from_db()
        assert (held.status, held.conclusion_reason) == ("failed", "misconfigured")
        assert "RUN_CONFIGURATION_INVALID" in str(held.report) and ran == []
        assert _batch_of(held).status == BatchStatus.FAILED

    def test_a_payload_naming_a_workflow_the_configuration_does_not_configure_writes_nothing(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The named node exists, and the job's configuration configures another: no claim, no code identity."""
        import uuid
        from types import SimpleNamespace

        ran: list[str] = []
        BODIES["act"] = lambda workflow, ctx: ran.append("ran")
        held, payload = self._held(flow, monkeypatch, "held")
        with monkeypatch.context() as patch:
            patch.setattr(runner, "workflow_of", lambda _: SimpleNamespace(entity_id=uuid.uuid4()))
            run_workflow_job.func(*payload)
        held.refresh_from_db()
        assert (held.status, held.task_started_at, held.workflow_version) == ("running", None, None)
        assert ran == []
        run_workflow_job.func(*payload)  # the link as it is: the same payload runs
        held.refresh_from_db()
        assert held.status == "complete" and ran == ["ran"]

    def test_a_class_not_loaded_in_the_worker_closes_misconfigured(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tap_cares.workflows.registry import workflow_registry
        from tap_grid.models import BatchStatus

        held, payload = self._held(flow, monkeypatch, "held")

        def gone(*_: Any, **__: Any) -> Any:
            raise LookupError("not registered in this worker")

        with monkeypatch.context() as patch:
            patch.setattr(workflow_registry, "get", gone)
            run_workflow_job.func(*payload)
        held.refresh_from_db()
        assert (held.status, held.conclusion_reason) == ("failed", "misconfigured")
        assert held.task_started_at is not None and held.deadline_at is None and held.workflow_version is None
        assert _batch_of(held).status == BatchStatus.FAILED

    def test_the_mop_up_abandons_a_run_past_its_deadline_and_seals_its_batch(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from datetime import UTC, datetime

        from tap_cares.models import WorkflowJob
        from tap_cares.run_lifecycle import mop_up
        from tap_grid.models import BatchStatus

        held, _ = self._held(flow, monkeypatch, "held")
        assert mop_up(WorkflowJob) == []  # queued with no task id: it waits its turn
        past: dict[str, Any] = {"deadline_at": datetime(2026, 1, 1, tzinfo=UTC)}
        WorkflowJob.objects.filter(entity_id=held.entity_id).update(**past)
        assert mop_up(WorkflowJob) == [str(held.entity_id)]
        held.refresh_from_db()
        assert (held.status, held.closed_by, held.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert _batch_of(held).status == BatchStatus.FAILED


@pytest.mark.spec("req-tap-cares-workflow-nested-wait")
class TestRunnerEndToEnd:
    def test_a_parent_closes_complete_when_its_step_completes(self, flow: Flow) -> None:
        from tap_cares.models import CollectionJob

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            row = ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])
            assert row.status == "complete"  # the call returns the step's final status

        BODIES["act"] = act
        parent = flow.run(flow.configure())
        child = CollectionJob.all_objects.get(parent_run_id=parent.entity_id)
        assert parent.status == child.status == "complete", parent.failure
        assert parent.conclusion == "complete" and parent.conclusion_reason == ""
        assert parent.report["scopes"] == [{"kind": "step", "key": "ok", "status": "complete"}]
        # The step rode its own lifecycle batch, never the parent's.
        assert str(child.entity.last_changed_batch_id) != runner.lifecycle_batch_id_of(parent.entity_id)

    @pytest.mark.spec("req-tap-cares-workflow-status")
    def test_a_step_that_fails_is_handed_to_on_step_failure_and_the_parent_closes_failed(self, flow: Flow) -> None:
        handed: list[Any] = []

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="bad", kind="collector", key=BAD, configuration=ctx.settings["bad"])

        BODIES["act"] = act
        BODIES["on_step_failure"] = lambda workflow, step: handed.append(step)
        parent = flow.run(flow.configure())
        assert [step.name for step in handed] == ["bad"]
        assert not handed[0].completed and handed[0].status != "complete"
        assert parent.status == "failed"
        assert parent.conclusion_reason == parent.failure_kind == "step_not_complete"
        assert [(s["key"], s["status"]) for s in parent.report["scopes"]] == [("bad", "failed")]

    @pytest.mark.spec("req-tap-cares-workflow-status")
    @pytest.mark.parametrize("conclusion", ["partial", "failed"])
    def test_a_step_that_closed_complete_without_concluding_complete_fails_the_parent(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch, conclusion: str
    ) -> None:
        """`status = complete` never means the step did what it was asked (req-tap-cares-run-conclusion-9)."""
        handed: list[Any] = []

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])

        BODIES["act"] = act
        BODIES["on_step_failure"] = lambda workflow, step: handed.append(step)
        real_wait = runner.wait_for_step

        def concluded(model: Any, entity_id: Any) -> tuple[str, str]:
            status, _ = real_wait(model, entity_id)
            return status, conclusion

        monkeypatch.setattr("tap_cares.workflows.context.wait_for_step", concluded)
        parent = flow.run(flow.configure())
        assert [(step.name, step.status, step.conclusion) for step in handed] == [("ok", "complete", conclusion)]
        assert (parent.status, parent.conclusion_reason) == ("failed", "step_not_complete")
        assert [(s["key"], s["status"]) for s in parent.report["scopes"]] == [("ok", "failed")]

    @pytest.mark.spec("req-tap-cares-workflow-status")
    def test_a_step_whose_wait_raised_is_counted_even_when_the_workflow_catches_the_error(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The step was admitted and its outcome could not be read: the parent cannot close complete over it."""
        from tap_cares.models import CollectionJob

        handed: list[Any] = []
        caught: list[str] = []

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            try:
                ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])
            except ConnectionError as exc:
                caught.append(str(exc))  # the workflow swallows it and returns as if all were well

        def unreadable(model: Any, entity_id: Any) -> tuple[str, str]:
            raise ConnectionError("the step's row could not be read")

        BODIES["act"] = act
        BODIES["on_step_failure"] = lambda workflow, step: handed.append(step)
        monkeypatch.setattr("tap_cares.workflows.context.wait_for_step", unreadable)
        parent = flow.run(flow.configure())
        assert caught == ["the step's row could not be read"]
        assert [(step.name, step.status, step.completed) for step in handed] == [("ok", "unknown", False)]
        steps: Any = CollectionJob.all_objects.filter(parent_run_id=parent.entity_id)
        assert [step.entity_id for step in steps] == [uuid_of(handed[0].run_id)]  # the step it counted is the one admitted
        assert (parent.status, parent.conclusion_reason) == ("failed", "step_not_complete")
        assert [(s["key"], s["status"]) for s in parent.report["scopes"]] == [("ok", "failed")]

    @pytest.mark.spec("req-tap-cares-workflow-start")
    def test_a_parent_abandoned_while_it_waited_starts_no_further_step(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The mop-up closes the parent during the first step's wait; its code goes on, and its next start is refused."""
        from tap_cares.models import CollectionJob, WorkflowJob
        from tap_cares.run_lifecycle import abandon
        from tap_cares.runs import FAILURE_ABANDONED
        from tap_cares.workflows.context import StartRefused

        seen: dict[str, Any] = {}
        real_wait = runner.wait_for_step

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            seen["parent"] = ctx.parent_run_id
            ctx.start_run(name="first", kind="collector", key=OK, configuration=ctx.settings["ok"])
            try:
                ctx.start_run(name="second", kind="collector", key=OK, configuration=ctx.settings["ok"])
            except StartRefused as exc:
                seen["refused"] = str(exc)

        def abandoned_meanwhile(model: Any, entity_id: Any) -> tuple[str, str]:
            closed = real_wait(model, entity_id)
            assert abandon(WorkflowJob, seen["parent"], FAILURE_ABANDONED, "its deadline passed while it waited")
            return closed

        BODIES["act"] = act
        monkeypatch.setattr("tap_cares.workflows.context.wait_for_step", abandoned_meanwhile)
        parent = flow.run(flow.configure())
        assert "still running" in seen["refused"]
        steps: Any = CollectionJob.all_objects.filter(parent_run_id=parent.entity_id)
        assert [step.step_name for step in steps] == ["first"]
        assert parent.status == "abandoned"

    @pytest.mark.spec("req-tap-cares-workflow-declaration")
    def test_on_step_failure_runs_once_on_the_same_instance_before_the_next_step(self, flow: Flow) -> None:
        order: list[str] = []

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            workflow.seen = []
            ctx.start_run(name="bad", kind="collector", key=BAD, configuration=ctx.settings["bad"])
            order.append(f"after bad: {workflow.seen}")
            ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])
            order.append("after ok")

        def on_failure(workflow: Any, step: Any) -> None:
            workflow.seen.append(step.name)  # the instance whose act is running: `seen` is there
            order.append(f"handed {step.name}")

        BODIES["act"] = act
        BODIES["on_step_failure"] = on_failure
        parent = flow.run(flow.configure())
        assert order == ["handed bad", "after bad: ['bad']", "after ok"]
        assert parent.status == "failed" and parent.conclusion_reason == "step_not_complete"
        assert [(s["key"], s["status"]) for s in parent.report["scopes"]] == [("bad", "failed"), ("ok", "complete")]

    def test_an_act_that_raises_closes_the_parent_failed_with_its_text(self, flow: Flow) -> None:
        def act(workflow: Any, ctx: WorkflowContext) -> None:
            raise ValueError("the workflow chose to stop")

        BODIES["act"] = act
        parent = flow.run(flow.configure())
        assert parent.status == "failed"
        assert parent.conclusion_reason == "error"
        assert "the workflow chose to stop" in (parent.failure or "")

    @pytest.mark.spec("req-tap-cares-workflow-status")
    def test_a_requester_without_the_steps_capability_fails_the_step_not_the_start(self, flow: Flow) -> None:
        from tap_cares.models import CollectionJob

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])

        BODIES["act"] = act
        parent = flow.run(flow.configure(), user=_operator("cares.run_workflows"))
        assert parent.status == "failed" and parent.requested_by is not None
        assert not CollectionJob.all_objects.filter(parent_run_id=parent.entity_id).exists()


def _tick() -> list[Any]:
    from datetime import UTC, datetime

    from tap_cares.services import evaluate_tick

    return evaluate_tick(now=datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1))


@pytest.mark.spec("req-tap-cares-workflow-schedule")
class TestScheduledStart:
    @pytest.mark.spec("req-tap-cares-workflow-schedule-1")
    def test_a_due_schedule_starts_one_workflow_job_requested_by_the_scheduler(self, flow: Flow) -> None:
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.models import CollectionJob, ScheduleFire, WorkflowJob
        from tap_cares.run_configuration_status import active_runs_of
        from tap_cares.services import create_schedule
        from tap_grid.models import Edge

        def act(workflow: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="ok", kind="collector", key=OK, configuration=ctx.settings["ok"])

        BODIES["act"] = act
        config = flow.configure()
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        scheduler = get_builtin_actor(SCHEDULER)
        with acting_as(scheduler):
            fires = _tick()
        fire = ScheduleFire.objects.get(entity_id=fires[0].entity_id)
        job = WorkflowJob.objects.get()
        assert fire.status == "TRIGGERED", fire.summary
        assert (job.status, job.requested_by) == ("complete", scheduler.pk), job.failure
        triggered = Edge.objects.get(edge_type="TRIGGERED_WORKFLOW", to_entity_id=job.entity_id)
        assert triggered.from_entity_id == fire.entity_id
        # Written in the fire's one batch, beside the fire itself.
        assert triggered.entity.last_changed_batch_id == fire.entity.last_changed_batch_id
        # The step was started on the scheduler's authority (Q69a) and is the run's child, not the fire's.
        child = CollectionJob.all_objects.get(parent_run_id=job.entity_id)
        assert child.status == "complete"
        assert not Edge.objects.filter(edge_type__in=("TRIGGERED_JOB", "TRIGGERED_ACTION")).exists()
        assert active_runs_of(schedule) == 0  # a closed run holds no slot

    @pytest.mark.spec("req-tap-cares-workflow-schedule-2")
    def test_a_fire_at_the_overlap_limit_is_skipped_naming_the_blocking_run(
        self, flow: Flow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.models import ScheduleFire, WorkflowJob
        from tap_cares.services import create_schedule
        from tap_grid.models import Edge

        ran: list[str] = []
        BODIES["act"] = lambda workflow, ctx: ran.append("ran")
        config = flow.configure()

        class _Queue:
            @staticmethod
            def using(**_: Any) -> Any:
                return _Queue

            @staticmethod
            def enqueue(*args: str) -> Any:
                return type("Queued", (), {"id": ""})()

        with monkeypatch.context() as patch:  # a run admitted and never executed: it holds the slot
            patch.setattr("tap_cares.services.workflow.run_workflow_job", _Queue)
            held = flow.run(config)
        create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        with acting_as(get_builtin_actor(SCHEDULER)):
            fires = _tick()
        fire = ScheduleFire.objects.get(entity_id=fires[0].entity_id)
        assert fire.status == "SKIPPED" and str(held.entity_id) in fire.summary
        refused: Any = WorkflowJob.objects.exclude(entity_id=held.entity_id).get()
        assert refused.refusal_reason == "overlap_refused"
        assert not Edge.objects.filter(edge_type="TRIGGERED_WORKFLOW").exists() and ran == []

    def test_the_blocker_and_the_schedule_target_read_a_workflow_configuration(self, flow: Flow) -> None:
        from tap_cares.run_configuration_status import blocker_of, resolve_schedule_target
        from tap_cares.services import create_schedule

        config = flow.configure()
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        assert blocker_of(config) is None
        found_config, component, problem = resolve_schedule_target(schedule)
        assert problem == "" and found_config is not None and found_config.entity_id == config.entity_id
        assert component.entity_id == flow.workflow.entity_id
