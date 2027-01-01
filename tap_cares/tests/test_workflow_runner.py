"""The workflow runner: the task body, the dispatch into act(), the wait, and cycle refusal (req-tap-cares-workflow-nested-wait,
req-tap-cares-workflow-status; tap#1894, PR 5b-2b).

The parent is a hand-written `WorkflowJob` row, as the start-call tests write theirs: the start call and the job's
schema wait for Q498. Step runs go through the existing collector service on the immediate task backend, so a step has
closed by the time `start_run` returns.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tap_cares.workflows import context as context_module
from tap_cares.workflows.context import StartRefused, WorkflowContext
from tap_cares.workflows.runner import active_keys, dispatching, run_workflow_job, wait_for_step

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
        return None if status is None else {"status": status}


class TestWait:
    def test_a_running_step_is_polled_until_it_closes(self) -> None:
        sleeps: list[float] = []
        model = _Model(["running", "running", "complete"])
        status = wait_for_step(model, "step-1", sleep=sleeps.append, poll=0.5)
        assert status == "complete"
        assert sleeps == [0.5, 0.5]

    def test_a_step_closed_at_once_is_not_polled(self) -> None:
        sleeps: list[float] = []
        assert wait_for_step(_Model(["failed"]), "step-1", sleep=sleeps.append) == "failed"
        assert sleeps == []

    def test_a_missing_step_row_is_an_error_not_a_wait(self) -> None:
        with pytest.raises(LookupError, match="has no FakeJob row"):
            wait_for_step(_Model([None]), "step-1", sleep=lambda _: None)


class TestDispatchAndCycle:
    def test_the_chain_names_the_workflow_while_it_runs(self) -> None:
        assert active_keys() == ()
        with dispatching("scope:outer"):
            with dispatching("scope:inner"):
                assert active_keys() == ("scope:outer", "scope:inner")
            assert active_keys() == ("scope:outer",)
        assert active_keys() == ()

    def test_a_workflow_that_starts_a_workflow_already_on_the_chain_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(context_module, "_parent_exists", lambda parent_run_id: True)
        ctx = WorkflowContext(
            workflow_cls=type("Outer", (), {"WORKFLOW_VERSION": 1, "DEADLINE": timedelta(hours=1), "MANIFEST": frozenset()}),
            parent_run_id="11111111-1111-7111-8111-111111111111",
        )
        with dispatching("scope:outer"):
            with pytest.raises(StartRefused, match="would be a cycle"):
                ctx.start_run(name="again", kind="workflow", key="scope:outer", configuration="cfg")



def _collector(key: str, scope: str, *, fails: bool) -> Any:
    from tap_cares.collectors import CollectorBase
    from tap_cares.models import Collector
    from tap_cares.registry import collector_registry, reconcile_collector_nodes, register_collector
    from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

    class Step(NotConfigurable, CollectorBase):
        COLLECTOR_VERSION = 2

        def run(self, ctx: Any) -> None:
            if fails:
                raise RuntimeError("the step fails on purpose")
            ctx.report.declare_no_scopes()

    if collector_registry.get_optional(key, scope=scope) is None:
        register_collector(key=key, cls=Step, scope=scope, name=key, description="runner fixture")
    reconcile_collector_nodes()
    seed_test_configurations()
    return Collector.objects.get(collector_registry=f"{scope}:{key}")


def _parent() -> str:
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        "workflow_job",
        {"status": "running", "workflow_version": 1, "plugin_slug": "runner_fixture", "requested_by": 1},
    )
    assert result.success, result.errors
    return str(result.entity_id)


def _workflow_cls(act: Any, *, on_failure: Any = None) -> type[Any]:
    return type(
        "RunnerFixture",
        (),
        {
            "WORKFLOW_VERSION": 1,
            "DEADLINE": timedelta(hours=1),
            "MANIFEST": frozenset([("collector", "runner_fixture:runner_ok", (1, 5)), ("collector", "runner_fixture:runner_bad", (1, 5))]),
            "act": act,
            "on_step_failure": on_failure or (lambda self, step: None),
        },
    )


def _run(monkeypatch: pytest.MonkeyPatch, cls: type[Any], parent: str) -> None:
    from tap_auth.actors import get_builtin_actor
    from tap_auth.sync import ACTOR_TEST
    from tap_grid.caller_context import CallerContext

    requester = CallerContext(user=get_builtin_actor(ACTOR_TEST))
    monkeypatch.setattr("tap_cares.workflows.runner._requester_context", lambda job: requester)
    monkeypatch.setattr("tap_cares.workflows.registry.workflow_registry.get_optional", lambda bare, scope: cls)
    run_workflow_job.func("runner_fixture:runner_flow", parent)


@pytest.mark.django_db(transaction=True)
class TestRunnerEndToEnd:
    def test_a_parent_closes_complete_when_its_step_completes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap_cares.models import CollectionJob, WorkflowJob

        _collector("runner_ok", "runner_fixture", fails=False)
        parent = _parent()

        def act(self: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="ok", kind="collector", key="runner_fixture:runner_ok", configuration=_cfg())

        _run(monkeypatch, _workflow_cls(act), parent)
        child = CollectionJob.all_objects.get(parent_run_id=parent)
        assert WorkflowJob.all_objects.get(entity_id=parent).status == child.status == "complete"

    def test_a_step_that_fails_is_handed_to_on_step_failure_and_the_parent_closes_failed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap_cares.models import WorkflowJob

        _collector("runner_bad", "runner_fixture", fails=True)
        parent = _parent()
        handed: list[Any] = []

        def act(self: Any, ctx: WorkflowContext) -> None:
            ctx.start_run(name="bad", kind="collector", key="runner_fixture:runner_bad", configuration=_cfg())

        def on_failure(self: Any, step: Any) -> None:
            handed.append(step)

        _run(monkeypatch, _workflow_cls(act, on_failure=on_failure), parent)
        assert [step.name for step in handed] == ["bad"]
        assert handed[0].status != "complete"
        assert WorkflowJob.all_objects.get(entity_id=parent).status == "failed"

    def test_an_act_that_raises_closes_the_parent_failed_with_its_text(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap_cares.models import WorkflowJob

        parent = _parent()

        def act(self: Any, ctx: WorkflowContext) -> None:
            raise ValueError("the workflow chose to stop")

        _run(monkeypatch, _workflow_cls(act), parent)
        row = WorkflowJob.all_objects.get(entity_id=parent)
        assert row.status == "failed"
        assert "the workflow chose to stop" in (row.failure or "")


def _cfg() -> str:
    from tap_cares.models import RunConfiguration

    row = RunConfiguration.objects.first()
    assert row is not None, "seed_test_configurations() must have made a run configuration"
    return str(row.entity_id)
