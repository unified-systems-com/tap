"""`run_action` and the action task body: admission, the requester, the phases and the close.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-entry-1..5, -job-1..4,
-execution-1..7, -capabilities-1, -deadline-5, -schedule-1, -schedule-2, -secrets-1, -shape-1).

The kit's actions (`tap_cares.tests.action_kit`) do what `kit.BODIES` says. Under the test suite's
ImmediateBackend a run is finished when `run_action` returns; a test that needs a job still
`running` holds one with `world.hold`, or captures the enqueue and calls the task itself.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from tap_auth.actors import acting_as
from tap_auth.errors import CapabilityDenied, MissingActor
from tap_cares import action_run
from tap_cares.action_run import run_action_job
from tap_cares.models import ActionJob, CollectionJob, EmissionJob
from tap_cares.runs import SELF, RunOpenRefused, open_run
from tap_cares.services import run_action
from tap_cares.tests import action_kit as kit
from tap_cares.tests.fakes import codes, report_summary
from tap_cares.tests.test_run_configuration_model import _operator
from tap_grid.caller_context import get_caller_context, set_caller_context
from tap_grid.models import Batch, BatchStatus, Edge

pytestmark = pytest.mark.django_db


def _lifecycle_batches() -> Any:
    return Batch.objects.filter(source=action_run.LIFECYCLE_BATCH_SOURCE)


def _lifecycle_batch_of(job: ActionJob) -> Batch:
    return cast("Batch", Batch.objects.get(entity_id=job.entity.last_changed_batch_id))


def _has_job_sources(job: ActionJob) -> list[uuid.UUID]:
    edges: list[Any] = list(Edge.objects.filter(edge_type="HAS_ACTION_JOB", to_entity_id=job.entity_id))
    return [edge.from_entity_id for edge in edges]


# ---------------------------------------------------------------------------
# The entry point (req-tap-cares-action-entry)
# ---------------------------------------------------------------------------


class TestEntry:
    @pytest.mark.spec("req-tap-cares-action-shape-1")
    def test_a_run_leaves_one_action_job_linked_to_its_action(self, world: kit.ActionWorld):
        config = world.configure("conf")
        job = world.run(config)
        assert (job.status, job.conclusion, job.closed_by) == ("complete", "complete", "run")
        assert ActionJob.objects.count() == 1
        assert _has_job_sources(job) == [world.actions["conf"].entity_id]
        assert kit.ACTED == [str(job.entity_id)]

    @pytest.mark.spec("req-tap-cares-action-entry-1")
    def test_only_run_action_enqueues_the_task(self):
        """A source scan: the one `run_action_job.enqueue` in running code is `run_action`'s."""
        root = Path(action_run.__file__).resolve().parent.parent
        callers = sorted(
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "/tests/" not in str(path)
            and ".venv" not in path.parts
            and "node_modules" not in path.parts
            and "run_action_job.enqueue" in path.read_text(encoding="utf-8", errors="replace")
        )
        assert callers == ["tap_cares/services/action.py"]

    @pytest.mark.spec("req-tap-cares-action-entry-1")
    def test_the_task_refuses_a_job_it_was_not_given_by_run_action(self, world: kit.ActionWorld):
        """A payload naming another batch, or another action, runs nothing and writes nothing."""
        config = world.configure("conf")
        held = world.hold(config)
        stranger = world.run(world.configure("conf", name="other"))
        foreign_batch = str(_lifecycle_batch_of(stranger).entity_id)
        kit.reset_world_state()
        # The job exists and is running, but no lifecycle batch of the action runtime carried it.
        run_action_job.func(str(world.actions["conf"].entity_id), str(held.entity_id), foreign_batch)
        # A real lifecycle batch and a real job, under an action that does not own the job.
        run_action_job.func(str(world.actions["serial"].entity_id), str(stranger.entity_id), foreign_batch)
        held.refresh_from_db()
        assert (held.status, held.task_started_at, held.action_version) == ("running", None, None)
        assert kit.CONSTRUCTED == [] and kit.ACTED == []

    @pytest.mark.spec("req-tap-cares-action-entry-2")
    @pytest.mark.spec("req-tap-cares-action-capabilities-1")
    def test_a_caller_without_the_capability_is_refused_before_any_write(self, world: kit.ActionWorld):
        config = world.configure("conf")
        batches = Batch.objects.count()
        with acting_as(_operator("cares.configure")), pytest.raises(CapabilityDenied):
            run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        assert not ActionJob.all_objects.exists()
        assert Batch.objects.count() == batches and kit.CONSTRUCTED == []

    @pytest.mark.spec("req-tap-cares-action-capabilities-1")
    def test_the_capability_alone_runs_any_configuration_of_any_action(self, world: kit.ActionWorld):
        operator = _operator("cares.run_actions")
        configured = [world.configure("conf"), world.configure("serial"), world.seeded("fixed")]
        targets = [(world.action_of(config), config) for config in configured]
        # The operator holds nothing else, not even grid.read: every read of the start is core's own.
        with acting_as(operator):
            jobs = [run_action(action, run_configuration=config, manual_run=True) for action, config in targets]
        assert [(j.status, j.conclusion) for j in jobs] == [("complete", "complete")] * 3

    @pytest.mark.spec("req-tap-cares-action-entry-3")
    def test_a_start_that_rolls_back_leaves_neither_job_nor_task(
        self, world: kit.ActionWorld, monkeypatch: pytest.MonkeyPatch
    ):
        config = world.configure("conf")
        batches = Batch.objects.count()

        class _Down:
            @staticmethod
            def enqueue(*args: str) -> Any:
                raise RuntimeError("the queue is down")

        monkeypatch.setattr("tap_cares.services.action.run_action_job", _Down)
        with pytest.raises(RuntimeError, match="the queue is down"):
            world.run(config)
        assert not ActionJob.all_objects.exists()
        assert not Edge.all_objects.filter(edge_type="HAS_ACTION_JOB").exists()
        assert Batch.objects.count() == batches

    @pytest.mark.spec("req-tap-cares-action-entry-3")
    def test_a_start_that_commits_leaves_the_job_and_its_task(self, world: kit.ActionWorld):
        job = world.run(world.configure("conf"))
        assert job.task_result_id, "the task the run was enqueued as is recorded on the job"
        assert job.enqueued_at is not None and job.task_started_at is not None

    @pytest.mark.spec("req-tap-cares-action-entry-4")
    @pytest.mark.spec("req-tap-cares-action-job-2")
    def test_a_start_at_the_limit_leaves_one_closed_job_and_no_task(self, world: kit.ActionWorld):
        config = world.configure("conf")
        held = world.hold(config)
        job = world.run(config)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "overlap_refused")
        assert (job.refusal_reason, job.blocked_by_job_id) == ("overlap_refused", held.entity_id)
        assert job.owner_job_id == job.entity_id and job.closed_by == "run"
        # It bound no revision and ran no code; it still names its configuration and its action.
        assert job.run_configuration_id == config.entity_id
        assert (job.run_configuration_history_id, job.run_configuration_version, job.action_version) == (None,) * 3
        assert _has_job_sources(job) == [world.actions["conf"].entity_id]
        assert (job.task_result_id, job.task_started_at, job.deadline_at) == ("", None, None)
        assert kit.CONSTRUCTED == []
        assert "RUN_REFUSED_AT_LIMIT" in codes(job, "warn") and str(held.entity_id) in report_summary(job)
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-entry-4")
    def test_the_across_rule_is_the_actions_own_declaration(self, world: kit.ActionWorld):
        """`serial` forbids overlap across its configurations; `conf` allows it."""
        held = world.hold(world.configure("serial", name="one"))
        refused = world.run(world.configure("serial", name="two"))
        assert (refused.refusal_reason, refused.blocked_by_job_id) == ("overlap_refused", held.entity_id)
        assert "this action's configurations is live and it forbids overlap across them" in refused.failure
        world.hold(world.configure("conf", name="one"))
        assert world.run(world.configure("conf", name="two")).status == "complete"

    @pytest.mark.spec("req-tap-cares-action-entry-5")
    def test_two_starts_with_one_idempotency_key_open_one_run(self, world: kit.ActionWorld):
        config = world.configure("conf")
        first = world.run(config, manual_run=True, idempotency_key="k-1")
        second = world.run(config, manual_run=True, idempotency_key="k-1")
        assert first.entity_id == second.entity_id
        assert ActionJob.objects.count() == 1 and len(kit.ACTED) == 1
        assert world.run(config, manual_run=True, idempotency_key="k-2").entity_id != first.entity_id

    @pytest.mark.spec("req-tap-cares-action-entry-5")
    @pytest.mark.parametrize("winner", ["finished", "still_running"])
    def test_a_start_that_loses_the_idempotency_race_returns_the_winner(
        self, world: kit.ActionWorld, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, winner: str
    ):
        """Two overlapping starts can both miss the lookup made before the admission transaction.

        The loser's insert then meets `action_job_idempotency_per_configuration`, its whole admission
        rolls back, and it returns the run the winner opened. With the winner still running the
        loser is at the overlap limit, so the insert that fails is its refused record's; with the
        winner finished it is `open_run`'s.
        """
        from tap_cares.services import action as entry

        if winner == "still_running":
            request.getfixturevalue("held_enqueue")
        config = world.configure("conf")
        first = world.run(config, manual_run=True, idempotency_key="k-1")
        assert first.status == ("running" if winner == "still_running" else "complete")
        batches, acted = _lifecycle_batches().count(), list(kit.ACTED)
        lookups: list[str] = []
        real = entry._job_for_key

        def miss_once(run_configuration_id: Any, idempotency_key: str) -> Any:
            lookups.append(idempotency_key)
            return None if len(lookups) == 1 else real(run_configuration_id, idempotency_key)

        monkeypatch.setattr(entry, "_job_for_key", miss_once)
        second = world.run(config, manual_run=True, idempotency_key="k-1")
        assert lookups == ["k-1", "k-1"], "the lookup before admission missed; the one after the refused insert did not"
        assert second.entity_id == first.entity_id
        assert ActionJob.all_objects.count() == 1 and kit.ACTED == acted
        assert Edge.all_objects.filter(edge_type="HAS_ACTION_JOB").count() == 1
        assert _lifecycle_batches().count() == batches, "the loser's lifecycle batch rolled back with its job"

    @pytest.mark.spec("req-tap-cares-action-entry-3")
    def test_the_job_edge_write_raises_and_never_returns_a_failure(self, world: kit.ActionWorld):
        """`_create_edge_internal` returns the `Edge` or raises; there is no result for `run_action` to check."""
        from tap_grid.caller_context import CallerContext
        from tap_grid.exceptions import EdgePropertyValidationError, InvalidEdgeError
        from tap_grid.services import _create_edge_internal

        job = world.run(world.configure("conf"))
        action, actor = world.actions["conf"], kit.action_actor()
        with (
            acting_as(actor, batch_name="a backwards edge", batch_description="HAS_ACTION_JOB from the job."),
            pytest.raises((InvalidEdgeError, EdgePropertyValidationError)),
        ):
            # Backwards: the topology allows HAS_ACTION_JOB from an Action to an ActionJob only.
            _create_edge_internal(
                from_entity=job.entity,
                to_entity=action.entity,
                edge_type="HAS_ACTION_JOB",
                caller_context=CallerContext(user=actor),
            )
        assert Edge.all_objects.filter(edge_type="HAS_ACTION_JOB").count() == 1

    @pytest.mark.spec("req-tap-cares-action-entry-3")
    @pytest.mark.parametrize("at_the_limit", [False, True], ids=["admitted", "refused_at_the_limit"])
    def test_a_start_whose_job_edge_is_refused_leaves_neither_job_nor_task(
        self,
        world: kit.ActionWorld,
        monkeypatch: pytest.MonkeyPatch,
        held_enqueue: list[tuple[str, ...]],
        at_the_limit: bool,
    ):
        from tap_grid.exceptions import EdgePropertyValidationError

        config = world.configure("conf")
        if at_the_limit:
            world.hold(config)
        jobs, batches = ActionJob.all_objects.count(), Batch.objects.count()

        def refuse(**kwargs: Any) -> Any:
            raise EdgePropertyValidationError("the pipeline refused the edge")

        monkeypatch.setattr("tap_cares.services.action._create_edge_internal", refuse)
        with pytest.raises(EdgePropertyValidationError, match="the pipeline refused the edge"):
            world.run(config)
        assert ActionJob.all_objects.count() == jobs and Batch.objects.count() == batches
        assert not Edge.all_objects.filter(edge_type="HAS_ACTION_JOB").exists()
        assert held_enqueue == [] and kit.CONSTRUCTED == []

    def test_a_self_test_only_run_is_refused_for_an_action_with_no_self_test(self, world: kit.ActionWorld):
        with pytest.raises(ValueError, match="NO_SELF_TEST"):
            world.run(world.configure("conf"), self_test_only=True)
        assert not ActionJob.all_objects.exists()

    def test_a_self_test_only_run_takes_no_slot_and_is_never_refused(self, world: kit.ActionWorld):
        config = world.configure("tested", secret="main", max_concurrent_runs=1)
        world.hold(config)
        probe = world.run(config, self_test_only=True)
        assert (probe.status, probe.refusal_reason, probe.run_mode) == ("complete", "", "self_test_only")
        assert world.run(config).refusal_reason == "overlap_refused"

    def test_an_action_with_two_configurations_runs_only_the_one_named(self, world: kit.ActionWorld):
        from tap_cares.run_record import RunConfigurationSelectionError

        one = world.configure("conf", name="one")
        world.configure("conf", name="two")
        with pytest.raises(RunConfigurationSelectionError, match="name the one to run"):
            run_action(world.actions["conf"])
        assert run_action(world.actions["conf"], run_configuration=one).run_configuration_id == one.entity_id


# ---------------------------------------------------------------------------
# The requester (req-tap-cares-action-job-4)
# ---------------------------------------------------------------------------


class TestRequester:
    @pytest.mark.spec("req-tap-cares-action-job-4")
    def test_a_manual_run_records_its_operator_and_attributes_no_write_to_them(self, world: kit.ActionWorld):
        operator = _operator("cares.run_actions")
        config = world.configure("conf")
        with acting_as(operator):
            job = run_action(world.actions["conf"], run_configuration=config, manual_run=True, manual_run_source="cli")
        assert (job.requested_by, job.manual_run, job.manual_run_source) == (operator.pk, True, "cli")
        # The run's lifecycle batch, which carries the job, its edge and its close, is the action actor's.
        batch = _lifecycle_batch_of(job)
        assert batch.actor_id == kit.action_actor().pk != operator.pk
        assert not Batch.objects.filter(actor_id=operator.pk).exists()

    @pytest.mark.spec("req-tap-cares-action-job-4")
    def test_a_start_with_no_named_user_is_refused_before_any_write(self, world: kit.ActionWorld):
        config = world.configure("conf")
        batches = Batch.objects.count()
        ambient = get_caller_context()
        set_caller_context(None)
        try:
            with pytest.raises(MissingActor):
                run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        finally:
            set_caller_context(ambient)
        assert not ActionJob.all_objects.exists() and Batch.objects.count() == batches

    @pytest.mark.spec("req-tap-cares-action-job-4")
    @pytest.mark.spec("req-tap-cares-action-entry-2")
    def test_the_recorded_requester_is_the_identity_the_gate_authorized(self, world: kit.ActionWorld):
        """An explicit `caller_context` that names a user is both who is authorized and who is recorded."""
        from tap_grid.caller_context import CallerContext

        holder, other_holder = _operator("cares.run_actions"), _operator("cares.run_actions", "cares.configure")
        outsider = _operator("cares.configure")
        action, config = world.actions["conf"], world.configure("conf")
        # A holder cannot record the run as a user who could not have started it: the gate judges
        # the named user, not the ambient one.
        with acting_as(holder), pytest.raises(CapabilityDenied):
            run_action(action, run_configuration=config, caller_context=CallerContext(user=outsider))
        with acting_as(outsider):
            named = run_action(action, run_configuration=config, caller_context=CallerContext(user=other_holder))
        assert not ActionJob.all_objects.exclude(entity_id=named.entity_id).exists()
        assert named.requested_by == other_holder.pk
        # A context that carries only a batch scope names no one: the ambient user is judged and recorded.
        with acting_as(holder):
            scoped = run_action(action, run_configuration=config, caller_context=CallerContext(user=None))
        assert scoped.requested_by == holder.pk

    @pytest.mark.spec("req-tap-cares-action-job-4")
    def test_a_refused_start_records_its_requester_too(self, world: kit.ActionWorld):
        operator = _operator("cares.run_actions")
        config = world.configure("conf")
        world.hold(config)
        with acting_as(operator):
            job = run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        assert (job.refusal_reason, job.requested_by) == ("overlap_refused", operator.pk)


# ---------------------------------------------------------------------------
# The phases (req-tap-cares-action-execution)
# ---------------------------------------------------------------------------


class TestPhases:
    @pytest.mark.spec("req-tap-cares-action-execution-1")
    def test_the_body_runs_as_the_action_actor_on_the_lifecycle_batch(self, world: kit.ActionWorld):
        seen: dict[str, Any] = {}

        def body(action: Any, ctx: Any) -> None:
            ambient = get_caller_context()
            assert ambient is not None
            seen.update(user=ambient.user, batch=str(ambient.batch_id), ctx_batch=ctx.batch_id, job=ctx.job_entity_id)
            ctx.report.declare_no_scopes()

        kit.BODIES["conf"] = body
        operator = _operator("cares.run_actions")
        config = world.configure("conf")
        with acting_as(operator):
            job = run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        batch = _lifecycle_batch_of(job)
        assert seen["user"].tap_builtin_key == "tap_cares.action" and seen["user"].pk != operator.pk
        assert seen["batch"] == seen["ctx_batch"] == str(batch.entity_id)
        assert seen["job"] == job.entity_id
        assert batch.status == BatchStatus.CLOSED

    @pytest.mark.spec("req-tap-cares-action-job-1")
    @pytest.mark.spec("req-tap-cares-action-job-2")
    def test_a_run_records_the_four_parts_and_owns_itself(self, world: kit.ActionWorld):
        from tap_cares.models import RunConfiguration

        config = world.configure("conf")
        job = world.run(config)
        latest = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("-history_id")[0]
        assert job.owner_job_id == job.entity_id
        assert job.run_configuration_id == config.entity_id
        assert (job.run_configuration_history_id, job.run_configuration_version) == (latest.history_id, 1)
        assert _has_job_sources(job) == [world.actions["conf"].entity_id]
        assert (job.action_version, job.plugin_slug) == (kit.ConfAction.ACTION_VERSION, kit.SCOPE)
        assert len(job.source_hash) == 64

    @pytest.mark.spec("req-tap-cares-action-class-4")
    def test_the_action_is_given_a_frozen_complete_config(self, world: kit.ActionWorld):
        seen: dict[str, Any] = {}

        def body(action: Any, ctx: Any) -> None:
            seen["config"] = action.config
            ctx.report.declare_no_scopes()

        kit.BODIES["tested"] = body
        config = world.configure("tested", greeting="hi", secret="main")
        job = world.run(config)
        given = seen["config"]
        assert (given.action_entity_id, given.action_job_entity_id) == (
            world.actions["tested"].entity_id,
            job.entity_id,
        )
        assert (given.run_configuration_entity_id, given.run_configuration_history_id) == (
            config.entity_id,
            job.run_configuration_history_id,
        )
        assert (given.settings, given.secret_ref) == ({"greeting": "hi"}, f"{kit.SCOPE}:main")
        assert given.secret_data["token"] == kit.TOKEN and kit.TOKEN not in repr(given)
        with pytest.raises(AttributeError):
            given.settings = {}
        assert job.secret_ref == f"{kit.SCOPE}:main"

    @pytest.mark.spec("req-tap-cares-action-execution-2")
    @pytest.mark.spec("req-tap-cares-action-secrets-1")
    @pytest.mark.spec("req-tap-cares-action-job-2")
    @pytest.mark.parametrize("fault", ["missing", "undeclared_kind"])
    def test_a_bad_envelope_ends_misconfigured_before_any_plugin_code(self, world: kit.ActionWorld, fault: str):
        config = world.configure("tested", secret="main")
        if fault == "missing":
            kit.unload_envelope("main")
        else:
            kit.load_envelopes("some_other_kind", main=kit.TOKEN)
        job = world.run(config)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "misconfigured")
        assert job.failure_kind == "misconfigured" and "RUN_CONFIGURATION_INVALID" in codes(job, "error")
        assert kit.CONSTRUCTED == [] and kit.SELF_TESTED == [] and kit.ACTED == []
        assert kit.TOKEN not in str(job.report) + job.failure
        # The task started, so the code that would have run is recorded; no revision was bound
        # (req-tap-cares-action-job-2, the misconfigured case).
        assert job.action_version == kit.TestedAction.ACTION_VERSION and job.source_hash
        assert (job.run_configuration_history_id, job.run_configuration_version) == (None, None)
        assert job.task_started_at is not None and job.deadline_at is not None
        assert job.run_configuration_id == config.entity_id
        assert Edge.objects.filter(edge_type="HAS_ACTION_JOB", to_entity_id=job.entity_id).count() == 1
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-execution-2")
    def test_a_configuration_that_no_longer_validates_ends_misconfigured(
        self, world: kit.ActionWorld, monkeypatch: pytest.MonkeyPatch
    ):
        config = world.configure("conf")
        stricter = {**kit.ConfAction.CONFIG_SCHEMA, "required": ["greeting", "audience"]}
        stricter["properties"] = {**stricter["properties"], "audience": {"type": "string"}}
        monkeypatch.setattr(kit.ConfAction, "CONFIG_SCHEMA", stricter)
        job = world.run(config)
        assert (job.status, job.conclusion_reason) == ("failed", "misconfigured")
        assert "do not validate" in job.failure and kit.CONSTRUCTED == []

    @pytest.mark.spec("req-tap-cares-action-execution-2")
    @pytest.mark.spec("req-tap-cares-action-job-2")
    def test_a_class_this_worker_cannot_load_ends_misconfigured(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        from tap_cares.registry import action_registry

        config = world.configure("conf")
        job = world.run(config)
        action_registry._reset_for_testing({})
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert (job.status, job.conclusion_reason) == ("failed", "misconfigured")
        assert "RUNNER_UNAVAILABLE" in codes(job, "error")
        assert job.task_started_at is not None and (job.deadline_at, job.action_version) == (None, None)
        # No code identity could be read and no revision was bound; the job still names its
        # configuration and its action (req-tap-cares-action-job-2, the misconfigured case).
        assert (job.source_hash, job.run_configuration_history_id, job.run_configuration_version) == ("", None, None)
        assert job.run_configuration_id == config.entity_id
        assert Edge.objects.filter(edge_type="HAS_ACTION_JOB", to_entity_id=job.entity_id).count() == 1

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    def test_a_self_test_that_reports_not_runnable_closes_not_ready(self, world: kit.ActionWorld):
        kit.SELF_TESTS["tested"] = kit.not_runnable
        job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "not_ready")
        assert kit.SELF_TESTED == [str(job.entity_id)] and kit.CONSTRUCTED == [] and kit.ACTED == []
        assert job.self_test["runnable"] is False

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    def test_a_self_test_that_raises_is_a_failed_check_with_its_secret_masked(self, world: kit.ActionWorld):
        def leak(config: Any) -> Any:
            raise RuntimeError(f"401 for token {config.secret_data['token']}")

        kit.SELF_TESTS["tested"] = leak
        job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.conclusion_reason) == ("failed", "not_ready")
        assert kit.TOKEN not in str(job.self_test) + str(job.report) + job.failure and kit.ACTED == []

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    def test_a_self_test_that_returns_a_failed_check_has_its_envelope_values_masked(
        self, world: kit.ActionWorld, caplog: pytest.LogCaptureFixture
    ):
        """A failed result the hook returns is scrubbed as one it raises is: with the run's envelope data.

        The token is a value the process masker knows. `base_url` is one its kind's schema marks not
        secret, so only the run's own resolved values mask it, as they do in the exception text and
        in the sealed report.
        """
        from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult, check_fail

        def leak(config: Any) -> Any:
            token, url = config.secret_data["token"], config.secret_data["base_url"]
            return CollectorSelfTestResult.from_checks(
                [
                    check_fail(
                        "AUTH",
                        f"401 from {url} for token {token}",
                        readiness_status=CollectorReadinessStatus.MISCONFIGURED,
                        context={"sent": token, "to": [url], token: "the token as a key"},
                    )
                ],
                summary=f"the destination {url} refused token {token}",
            )

        kit.SELF_TESTS["tested"] = leak
        with caplog.at_level("DEBUG"):
            job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.conclusion_reason) == ("failed", "not_ready")
        assert job.self_test["runnable"] is False and job.self_test["checks"][0]["code"] == "AUTH"
        for kept in (str(job.self_test), str(job.report), job.failure, caplog.text):
            assert kit.TOKEN not in kept, kept
            assert "destination.invalid" not in kept, kept
        assert "401 from" in job.self_test["checks"][0]["message"] and kit.ACTED == []

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    @pytest.mark.spec("req-tap-cares-action-deadline-3")
    def test_a_run_abandoned_during_its_self_test_never_starts_act(self, world: kit.ActionWorld):
        """The self-test reports runnable, but the run was closed from outside while it ran.

        The class is not constructed, `act` is not called, and the task writes nothing to the closed
        job: not the self-test's result, and no close of its own.
        """
        from tap_cares import run_lifecycle
        from tap_cares.collectors.readiness import CollectorSelfTestResult, check_pass

        closed: dict[str, Any] = {}

        def slow(config: Any) -> Any:
            job_id = config.action_job_entity_id
            assert run_lifecycle.abandon(ActionJob, job_id, "deadline_exceeded", "test: past its deadline")
            row = ActionJob.objects.get(entity_id=job_id)
            closed.update(report=row.report, self_test=row.self_test, finished_at=row.finished_at)
            return CollectorSelfTestResult.from_checks([check_pass("READY", "nothing stands in the way")])

        kit.SELF_TESTS["tested"] = slow
        job = world.run(world.configure("tested", secret="main"))
        assert kit.SELF_TESTED == [str(job.entity_id)] and kit.CONSTRUCTED == [] and kit.ACTED == []
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.report, job.self_test, job.finished_at) == (
            closed["report"],
            closed["self_test"],
            closed["finished_at"],
        )
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-deadline-3")
    @pytest.mark.parametrize("closed", ["while_the_configuration_is_read", "after_the_revision_is_pinned"])
    def test_a_run_with_no_self_test_abandoned_before_act_never_starts_it(
        self,
        world: kit.ActionWorld,
        monkeypatch: pytest.MonkeyPatch,
        held_enqueue: list[tuple[str, ...]],
        closed: str,
    ):
        """`conf` declares `NO_SELF_TEST`: nothing between the claim and `act` is plugin code.

        Closed while its configuration is read, the job gets no write from the task at all, the
        pinned revision included. Closed after that, while the lifecycle batch is stamped, it keeps
        the revision it pinned while running. Either way the class is not constructed.
        """
        from tap_cares import run_lifecycle, run_record

        phase = "take_snapshot" if closed == "while_the_configuration_is_read" else "stamp_lifecycle_batch"
        real = getattr(run_record, phase)
        seen: dict[str, Any] = {}

        def then_closed(*args: Any, **kwargs: Any) -> Any:
            result = real(*args, **kwargs)
            job_id = ActionJob.objects.get().entity_id
            assert run_lifecycle.abandon(ActionJob, job_id, "deadline_exceeded", "test: past its deadline")
            row = ActionJob.objects.get(entity_id=job_id)
            seen.update(report=row.report, finished_at=row.finished_at, version=row.entity.version)
            return result

        monkeypatch.setattr(run_record, phase, then_closed)
        job = world.run(world.configure("conf"))
        run_action_job.func(*held_enqueue[0])  # the task alone, so every write after the abandon is its own
        job.refresh_from_db()
        job.entity.refresh_from_db()
        assert kit.CONSTRUCTED == [] and kit.ACTED == []
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.report, job.finished_at, job.entity.version) == (
            seen["report"],
            seen["finished_at"],
            seen["version"],
        ), "the task wrote nothing to the job after the abandon"
        pinned = job.run_configuration_history_id is not None
        assert pinned is (closed == "after_the_revision_is_pinned")

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    def test_a_self_test_only_run_calls_no_act(self, world: kit.ActionWorld):
        job = world.run(world.configure("tested", secret="main"), self_test_only=True)
        assert (job.status, job.conclusion, job.run_mode) == ("complete", "complete", "self_test_only")
        assert kit.SELF_TESTED == [str(job.entity_id)] and kit.CONSTRUCTED == [] and kit.ACTED == []
        assert job.self_test["runnable"] is True

    @pytest.mark.spec("req-tap-cares-action-execution-3")
    def test_a_passing_self_test_lets_the_run_go_on(self, world: kit.ActionWorld):
        job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.conclusion) == ("complete", "complete")
        assert kit.SELF_TESTED == kit.ACTED == [str(job.entity_id)]

    @pytest.mark.spec("req-tap-cares-action-execution-4")
    @pytest.mark.spec("req-tap-cares-action-context-3")
    def test_an_exception_in_act_closes_failed_with_what_the_context_recorded(self, world: kit.ActionWorld):
        class Refused(RuntimeError):
            failure_kind = "invalid_output"

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.report.warn("ab12", "HALF_DONE", "one step finished before the failure")
            action.note = "core never reads this"
            raise Refused(f"the destination said: bad token {action.config.secret_data['token']}")

        kit.BODIES["tested"] = body
        job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.conclusion, job.failure_kind) == ("failed", "failed", "invalid_output")
        assert "the destination said" in job.failure and kit.TOKEN not in job.failure + str(job.report)
        assert codes(job, "warn") == ["HALF_DONE"]
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-execution-4")
    def test_the_task_raises_a_scrubbed_exception_in_place_of_the_actions_own(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """What reaches the queue carries the redacted text only, and does not chain the original."""

        class Refused(RuntimeError):
            failure_kind = "invalid_output"

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            raise Refused(f"the destination said: bad token {action.config.secret_data['token']}")

        kit.BODIES["tested"] = body
        job = world.run(world.configure("tested", secret="main"))
        with pytest.raises(action_run.ActionFailed) as raised:
            run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        error = raised.value
        assert not isinstance(error, Refused) and str(error) == job.failure
        assert "the destination said" in str(error) and kit.TOKEN not in str(error)
        assert error.__cause__ is None and error.__suppress_context__
        assert (job.status, job.failure_kind) == ("failed", "invalid_output")

    @pytest.mark.spec("req-tap-cares-action-execution-4")
    def test_an_exception_with_no_failure_kind_is_an_error(self, world: kit.ActionWorld):
        def body(action: Any, ctx: Any) -> None:
            raise RuntimeError("boom")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.failure_kind, job.conclusion_reason) == ("failed", "error", "error")

    @pytest.mark.spec("req-tap-cares-action-execution-5")
    def test_an_act_that_declares_nothing_about_scopes_fails(self, world: kit.ActionWorld):
        kit.BODIES["conf"] = lambda action, ctx: None
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "scopes_undeclared")

    def test_declared_scopes_give_the_conclusion(self, world: kit.ActionWorld):
        from tap_cares.run_report import Scope

        def body(action: Any, ctx: Any) -> None:
            good, bad = Scope("period", "2026-11"), Scope("period", "2026-12")
            ctx.report.declare_scopes([good, bad])
            ctx.report.scope_done(good, "complete")
            ctx.report.scope_done(bad, "failed", reason="scope_failed")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("complete", "partial")
        assert job.declared_scopes == [{"kind": "period", "key": "2026-11"}, {"kind": "period", "key": "2026-12"}]
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-execution-6")
    def test_nothing_runs_a_failed_action_again(self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]):
        from tap_cares.run_lifecycle import mop_up

        def body(action: Any, ctx: Any) -> None:
            raise RuntimeError("boom")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        with pytest.raises(action_run.ActionFailed):
            run_action_job.func(*held_enqueue[0])
        mop_up()
        job.refresh_from_db()
        assert job.status == "failed" and len(held_enqueue) == 1 and ActionJob.objects.count() == 1

    @pytest.mark.spec("req-tap-cares-action-execution-7")
    def test_a_task_delivered_twice_executes_once(self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]):
        """The second delivery arrives while the first is still inside `act`, and again after it."""
        job = world.run(world.configure("conf"))
        assert job.status == "running" and kit.CONSTRUCTED == []
        payload = held_enqueue[0]

        def body(action: Any, ctx: Any) -> None:
            run_action_job.func(*payload)  # the queue hands the same task to a second worker
            ctx.report.declare_no_scopes()

        kit.BODIES["conf"] = body
        run_action_job.func(*payload)
        run_action_job.func(*payload)  # and a third time, after the run closed
        job.refresh_from_db()
        assert (job.status, job.conclusion) == ("complete", "complete")
        assert kit.CONSTRUCTED == kit.ACTED == [str(job.entity_id)]

    @pytest.mark.spec("req-tap-cares-action-execution-7")
    def test_a_second_delivery_does_not_seal_the_batch_the_first_has_yet_to_seal(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
    ):
        """The first delivery has closed the job and not yet sealed its lifecycle batch."""
        kit.BODIES["conf"] = lambda action, ctx: ctx.report.declare_no_scopes()
        job = world.run(world.configure("conf"))
        payload = held_enqueue[0]
        with monkeypatch.context() as patched:
            patched.setattr(action_run, "seal_action_batch", lambda batch_id, job_id: None)
            run_action_job.func(*payload)
        job.refresh_from_db()
        batch = _lifecycle_batch_of(job)
        assert (job.status, batch.status) == ("complete", BatchStatus.OPEN)
        before = (batch.status, batch.closed_at, batch.entity.version)
        run_action_job.func(*payload)  # the queue hands the same task to a second worker
        batch.refresh_from_db()
        batch.entity.refresh_from_db()
        assert (batch.status, batch.closed_at, batch.entity.version) == before
        assert kit.ACTED == [str(job.entity_id)]
        # The seal is the first delivery's: it closes the batch when it gets there.
        action_run.seal_action_batch(str(batch.entity_id), str(job.entity_id))
        batch.refresh_from_db()
        assert batch.status == BatchStatus.CLOSED

    @pytest.mark.spec("req-tap-cares-action-execution-7")
    def test_the_only_delivery_of_a_job_closed_before_its_claim_seals_its_batch(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
    ):
        """The job is closed between the task's check of its payload and its claim of the start.

        No execution claimed the start, so nothing else would fail the lifecycle batch: this
        delivery does, and runs nothing.
        """
        from tap_cares import run_lifecycle

        job = world.run(world.configure("conf"))
        batch = _lifecycle_batch_of(job)
        is_job_of = action_run._is_job_of

        def verified_then_closed(action_entity_id: str, job_entity_id: str) -> bool:
            verified = is_job_of(action_entity_id, job_entity_id)
            assert run_lifecycle.abandon(ActionJob, job_entity_id, "abandoned", "test: closed before the claim")
            return verified

        monkeypatch.setattr(action_run, "_is_job_of", verified_then_closed)
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        batch.refresh_from_db()
        assert (job.status, job.task_started_at) == ("abandoned", None) and kit.CONSTRUCTED == []
        assert batch.status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-deadline-5")
    def test_the_deadline_counts_from_the_tasks_start_not_the_enqueue(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        job = world.run(world.configure("conf"))
        assert (job.status, job.task_started_at, job.deadline_at) == ("running", None, None)
        before = datetime.now(UTC)
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert job.task_started_at >= before >= job.enqueued_at
        assert job.deadline_at - job.task_started_at == kit.DEADLINE


# ---------------------------------------------------------------------------
# An ActionJob as the owner of plugin runs (req-tap-cares-action-job-3)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-action-job-3")
def test_a_live_action_job_owns_a_plugin_run_and_a_closed_one_does_not(
    world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
):
    """The mop-up half of the criterion (a plugin run abandoned with its job) is in `test_action_mop_up.py`."""
    _result, _note, plugin_run = action_types
    opened: list[uuid.UUID] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        with open_run(plugin_run, owner_job_id=ctx.job_entity_id, name="inner") as inner:
            inner.report.declare_no_scopes()
            opened.append(inner.run_id)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert (job.status, job.conclusion) == ("complete", "complete")
    row = plugin_run.objects.get(entity_id=opened[0])
    assert (row.status, row.owner_job_id) == ("complete", job.entity_id)
    with acting_as(kit.action_actor(), batch_name="late", batch_description="a late open"):
        with pytest.raises(RunOpenRefused, match="live owner job"):
            open_run(plugin_run, owner_job_id=job.entity_id, name="late")
        with pytest.raises(RunOpenRefused, match="not SELF_OWNING"):
            open_run(plugin_run, owner_job_id=SELF, name="self")


# ---------------------------------------------------------------------------
# Scheduling (req-tap-cares-action-schedule): the dispatch branch only
# ---------------------------------------------------------------------------


def _tick() -> list[Any]:
    from tap_cares.services import evaluate_tick

    return evaluate_tick(now=datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1))


class TestScheduledStart:
    @pytest.mark.spec("req-tap-cares-action-schedule-1")
    @pytest.mark.spec("req-tap-cares-action-job-4")
    def test_a_due_schedule_starts_one_action_job_requested_by_the_scheduler(self, world: kit.ActionWorld):
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.models import ScheduleFire
        from tap_cares.services import create_schedule

        config = world.configure("conf")
        create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        scheduler = get_builtin_actor(SCHEDULER)
        with acting_as(scheduler):
            fires = _tick()
        fire = ScheduleFire.objects.get(entity_id=fires[0].entity_id)
        job = ActionJob.objects.get()
        assert fire.status == "TRIGGERED", fire.summary
        assert (job.status, job.manual_run, job.requested_by) == ("complete", False, scheduler.pk)
        triggered = Edge.objects.get(edge_type="TRIGGERED_ACTION", to_entity_id=job.entity_id)
        assert triggered.from_entity_id == fire.entity_id
        # Written in the fire's one batch, beside the fire itself.
        assert triggered.entity.last_changed_batch_id == fire.entity.last_changed_batch_id
        assert not CollectionJob.all_objects.exists() and not EmissionJob.all_objects.exists()
        assert not Edge.objects.filter(edge_type__in=("TRIGGERED_JOB", "TRIGGERED_EMISSION")).exists()

    @pytest.mark.spec("req-tap-cares-action-schedule-2")
    def test_a_fire_at_the_overlap_limit_is_skipped_naming_the_blocking_run(self, world: kit.ActionWorld):
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.models import ScheduleFire
        from tap_cares.services import create_schedule

        config = world.configure("conf")
        create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        held = world.hold(config)
        with acting_as(get_builtin_actor(SCHEDULER)):
            fires = _tick()
        fire = ScheduleFire.objects.get(entity_id=fires[0].entity_id)
        assert fire.status == "SKIPPED" and str(held.entity_id) in fire.summary
        refused = cast("ActionJob", ActionJob.objects.exclude(entity_id=held.entity_id).get())
        assert refused.refusal_reason == "overlap_refused"
        assert not Edge.objects.filter(edge_type="TRIGGERED_ACTION").exists() and kit.ACTED == []

    @pytest.mark.spec("req-tap-cares-action-capabilities-1")
    @pytest.mark.spec("req-tap-cares-action-capabilities-2")
    def test_an_operator_who_may_schedule_but_not_run_schedules_an_action_and_cannot_start_one(
        self, world: kit.ActionWorld
    ):
        """Creating an action's schedule is `cares.manage_schedules`; a start by hand is `cares.run_actions`.

        The scheduler holds the one `cares.run_actions` a scheduled run needs, and is its requester.
        """
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.services import create_schedule

        operator = _operator("cares.manage_schedules")
        config = world.configure("conf")
        with acting_as(operator):
            with pytest.raises(CapabilityDenied) as denied:
                run_action(world.actions["conf"], run_configuration=config, manual_run=True)
            create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=config)
        assert "cares.run_actions" in str(denied.value)
        assert not ActionJob.all_objects.exists()
        scheduler = get_builtin_actor(SCHEDULER)
        with acting_as(scheduler):
            _tick()
        job = ActionJob.objects.get()
        assert (job.status, job.manual_run, job.requested_by) == ("complete", False, scheduler.pk)
        assert job.requested_by != operator.pk
        with acting_as(operator), pytest.raises(CapabilityDenied):
            run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        assert ActionJob.all_objects.count() == 1

    @pytest.mark.spec("req-tap-cares-action-capabilities-1")
    @pytest.mark.spec("req-tap-cares-action-capabilities-2")
    def test_an_operator_who_may_only_toggle_enables_an_actions_schedule_and_cannot_start_one(
        self, world: kit.ActionWorld
    ):
        from tap_auth.actors import SCHEDULER, get_builtin_actor
        from tap_cares.services import create_schedule, set_schedule_enabled

        config = world.configure("conf")
        schedule = create_schedule(
            name="every minute", cron_expression="* * * * *", run_configuration=config, enabled=False
        )
        scheduler = get_builtin_actor(SCHEDULER)
        with acting_as(scheduler):
            _tick()
        assert not ActionJob.all_objects.exists(), "a disabled schedule starts nothing"
        with acting_as(_operator("cares.manage_schedules")), pytest.raises(CapabilityDenied) as denied:
            set_schedule_enabled(schedule, True)
        assert "cares.toggle_schedules" in str(denied.value)
        toggler = _operator("cares.toggle_schedules")
        with acting_as(toggler):
            set_schedule_enabled(schedule, True)
            with pytest.raises(CapabilityDenied):
                run_action(world.actions["conf"], run_configuration=config, manual_run=True)
        with acting_as(scheduler):
            _tick()
        job = ActionJob.objects.get()
        assert (job.status, job.requested_by) == ("complete", scheduler.pk)
