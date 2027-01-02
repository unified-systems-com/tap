"""The action branch of the run mop-up and the abort clean-up.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-deadline-1, -2, -4, -6, and the
mop-up half of req-tap-cares-action-job-3); tap_cares/specs/spec-tap-cares-run.md
(req-tap-cares-run-mopup, req-tap-cares-run-abort-cleanup). Issue# 1701 - tap, points 3 and 4: the
lifecycle batch a closed job left open is sealed by the mop-up, and `seal_action_batch` seals only
the batch of the job it is given.

The queue is the scenario kit's ledger (`ledger_queue`): a start leaves a steady_queue `Job` row and
runs nothing, and a `Worker` claims, performs and crashes as a real process would, so the mop-up
reads the rows a real worker leaves. Three shapes of a run that ends from outside are driven here:

- past its deadline with its thread alive: the body of `act` calls the tick or the mop-up itself;
- its worker dead after the task claimed its start (`_dies_after_claiming`);
- abandoned while still queued: its task row is lost.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar, cast

import pytest

from tap_auth.actors import acting_as
from tap_cares import action_run, run_lifecycle
from tap_cares.action_run import run_action_job
from tap_cares.actions.base import NO_SELF_TEST, ActionBase, ActionConfig
from tap_cares.models import Action, ActionJob
from tap_cares.run_lifecycle import mop_up
from tap_cares.runs import RunNotRunning, open_run
from tap_cares.tests import action_kit as kit
from tap_cares.tests.fakes import (
    ACTION_CONFIG_SCHEMA,
    FAKE_EMITTER_ENVELOPE_KIND,
    FAKE_EMITTER_ENVELOPE_SCHEMA,
    codes,
)
from tap_cares.tests.scenario_kit import Queue, Worker, fresh, ledger_queue, tick
from tap_grid.caller_context import get_caller_context
from tap_grid.models import Batch, BatchStatus

pytestmark = pytest.mark.django_db

ACTION_TASK = "tap_cares.action_run.run_action_job"
PAST_AT_ONCE = timedelta(microseconds=1)

# One entry per `on_abort` call: the persisted run it was given, its config, and who it ran as.
CLEANUPS: list[dict[str, Any]] = []


class AbortingAction(kit.KitAction):
    """Names an envelope and supplies `on_abort`: its runs leave something a clean-up can undo."""

    KEY: ClassVar[str] = "aborting"
    ACTION_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRET_KINDS: ClassVar[dict[str, Any]] = {FAKE_EMITTER_ENVELOPE_KIND: FAKE_EMITTER_ENVELOPE_SCHEMA}
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def on_abort(self, run: Any) -> None:
        ambient = get_caller_context()
        CLEANUPS.append({"run": run, "config": self.config, "actor": ambient.user if ambient else None})


@pytest.fixture
def queue() -> Iterator[Queue]:
    with ledger_queue() as ledger:
        yield ledger


@pytest.fixture
def aborting(world: kit.ActionWorld) -> Iterator[kit.ActionWorld]:
    """The kit's world with one more action, `aborting`, which overrides `on_abort`."""
    from tap_auth.actors import BOOTLOADER, get_builtin_actor
    from tap_cares.registry import reconcile_action_nodes, register_action

    register_action("aborting", AbortingAction, scope=kit.SCOPE, name="kit aborting", description="action kit")
    with acting_as(get_builtin_actor(BOOTLOADER)):
        reconcile_action_nodes()
    world.actions["aborting"] = cast("Action", Action.objects.get(action_registry=f"{kit.SCOPE}:aborting"))
    CLEANUPS.clear()
    yield world
    CLEANUPS.clear()


def _task(queue: Queue) -> Any:
    """The one action task waiting in the queue."""
    rows = queue.pending(ACTION_TASK)
    assert len(rows) == 1, rows
    return rows[0]


def _batch(batch_id: Any) -> Batch:
    return cast("Batch", Batch.objects.get(entity_id=batch_id))


def _last_write(row: Any) -> Batch:
    """The batch that last changed `row`: for a run the mop-up just closed, the abandon's own."""
    row.entity.refresh_from_db()
    return _batch(row.entity.last_changed_batch_id)


class _Killed(BaseException):
    """The worker's process is gone: nothing after this point of the task runs."""


def _dies_after_claiming(queue: Queue, monkeypatch: pytest.MonkeyPatch) -> Worker:
    """A worker claims the queued action task, the task claims its start, and the process dies there.

    The job is left as a killed process leaves it: `running`, `task_started_at` set, nothing closed
    and nothing sealed. The worker is returned still heartbeating; `crash()` is the test's to call.
    """
    row = _task(queue)
    worker = Worker("doomed")
    worker.claim(row)

    def gone(*args: Any, **kwargs: Any) -> Any:
        raise _Killed

    with monkeypatch.context() as patched:
        patched.setattr(action_run, "attach_run", gone)
        worker.perform(row, record=False)
    assert [type(error) for error in worker.errors] == [_Killed]
    return worker


def _overruns(
    world: kit.ActionWorld,
    queue: Queue,
    monkeypatch: pytest.MonkeyPatch,
    config: Any,
    *,
    effects: int,
) -> ActionJob:
    """Run `config`'s action past its deadline: it announces `effects`, and the mop-up closes it mid-`act`.

    The deadline abandon of a run whose thread is alive (req-tap-cares-run-mopup-4): the sweep of
    `ActionJob` runs inside `act`, as a tick on another process would while the action still works.
    """
    cls = kit.ACTIONS.get(world.action_of(config).action_registry.split(":", 1)[1], AbortingAction)
    monkeypatch.setattr(cls, "DEADLINE", PAST_AT_ONCE)

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        for part in range(effects):
            ctx.record_effect("upload", f"part {part}")
        assert mop_up(ActionJob) == [str(ctx.job_entity_id)]

    kit.BODIES[cls.KEY] = body
    job = world.run(config)
    worker = Worker("overrun")
    worker.run(_task(queue))
    assert worker.errors == []
    job = fresh(job)
    assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
    assert job.effects_recorded == effects
    return cast("ActionJob", job)


# ---------------------------------------------------------------------------
# The abandon (req-tap-cares-action-deadline-1, -2)
# ---------------------------------------------------------------------------


class TestAbandon:
    @pytest.mark.spec("req-tap-cares-action-deadline-1")
    def test_a_job_past_its_deadline_is_abandoned_by_the_next_tick_as_the_action_actor(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """The worker is alive and heartbeating, so the deadline is the only evidence the tick has."""
        monkeypatch.setattr(kit.ConfAction, "DEADLINE", PAST_AT_ONCE)
        seen: dict[str, Any] = {}

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            tick()  # the scheduler's next tick, on another process, while this thread still works
            row = ActionJob.objects.get(entity_id=ctx.job_entity_id)
            seen.update(status=row.status, finished_at=row.finished_at, report=row.report)
            with pytest.raises(RunNotRunning):
                ctx.record_effect("upload", "after the abandon")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.deadline_at) == ("running", None)
        worker = Worker("alive")
        worker.run(_task(queue))
        assert worker.errors == []
        job = fresh(job)
        assert seen["status"] == "abandoned", "the tick closed it while its thread was still in act"
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.conclusion, job.conclusion_reason) == ("failed", "deadline_exceeded")
        assert job.failure.startswith("Abandoned: it passed its deadline")
        # The report is the one core wrote at the abandon, and the task's own close changed nothing.
        assert codes(job, "error") == ["RUN_ABANDONED_NO_REPORT"]
        assert (job.finished_at, job.report) == (seen["finished_at"], seen["report"])
        assert job.effects_recorded == 0
        # Written by the action's program actor, on the mop-up's own batch.
        abandon = _last_write(job)
        assert (abandon.name, abandon.actor) == ("Run mop-up", kit.action_actor())

    @pytest.mark.spec("req-tap-cares-action-deadline-2")
    def test_a_job_whose_worker_died_is_abandoned_and_the_next_start_is_admitted(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        config = world.configure("serial")
        job = world.run(config)
        worker = _dies_after_claiming(queue, monkeypatch)
        job = fresh(job)
        assert job.status == "running" and job.task_started_at is not None and kit.CONSTRUCTED == []

        # While its process still heartbeats the job is live: it is left alone and it holds its slot.
        assert mop_up() == []
        refused = world.run(config)
        assert (refused.status, refused.refusal_reason, refused.blocked_by_job_id) == (
            "failed",
            "overlap_refused",
            job.entity_id,
        )

        worker.crash()
        assert mop_up() == [str(job.entity_id)]
        job = fresh(job)
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "abandoned")
        assert job.failure.startswith("Abandoned: its task is dead:") and "died" in job.failure
        abandon = _last_write(job)
        assert (abandon.name, abandon.actor) == ("Run mop-up", kit.action_actor())

        admitted = world.run(config)
        assert (admitted.status, admitted.refusal_reason) == ("running", "")

    @pytest.mark.spec("req-tap-cares-action-deadline-2")
    def test_a_start_sweeps_the_dead_job_itself(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """No tick in between: `run_action` mops up the type before it judges admission."""
        config = world.configure("serial")
        job = world.run(config)
        _dies_after_claiming(queue, monkeypatch).crash()
        admitted = world.run(config)
        assert (fresh(job).status, admitted.status, admitted.refusal_reason) == ("abandoned", "running", "")

    @pytest.mark.spec("req-grid-service-batch-request-provenance-2")
    def test_a_credentialed_starts_sweep_is_not_attributed_to_the_request(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """The sweep before admission is core's housekeeping, not the request's: the batch its abandon write
        mints carries no provenance, though a credentialed request started the sweep (PR# 1815 review)."""
        from tap_grid import batch_provenance as bp
        from tap_grid.caller_context import _reserved_batch_metadata_keys

        monkeypatch.setitem(_reserved_batch_metadata_keys, "test_owner.request", "test_owner")
        config = world.configure("serial")
        job = world.run(config)  # no request: its lifecycle batch carries no provenance
        _dies_after_claiming(queue, monkeypatch).crash()
        with bp.batch_provenance("test_owner", "test_owner.request", {"request_id": "r1"}):
            admitted = world.run(config)
        assert (fresh(job).status, admitted.status, admitted.refusal_reason) == ("abandoned", "running", "")
        assert admitted.request_provenance == {"test_owner.request": {"request_id": "r1"}}
        abandon = _last_write(fresh(job))
        assert abandon.name == "Run mop-up"
        assert "test_owner.request" not in (abandon.metadata or {}), "the mop-up is not the request's"


# ---------------------------------------------------------------------------
# The lifecycle batch a closed job left open (Issue# 1701 - tap, points 3 and 4)
# ---------------------------------------------------------------------------


class TestLifecycleBatch:
    def test_the_batch_of_a_job_abandoned_while_queued_is_sealed_by_the_mop_up(
        self, world: kit.ActionWorld, queue: Queue
    ):
        """Its task row is lost before any worker claims it, so no execution will ever seal the batch."""
        job = world.run(world.configure("conf"))
        row = _task(queue)
        payload = tuple(row.arguments["args"])
        batch_id = payload[2]
        assert _batch(batch_id).status == BatchStatus.OPEN
        queue.lose(row)

        assert mop_up() == [str(job.entity_id)]
        job = fresh(job)
        assert (job.status, job.task_started_at) == ("abandoned", None)
        batch = _batch(batch_id)
        assert batch.status == BatchStatus.FAILED and "abandoned" in batch.error_message
        # The abandon rode a batch of its own, so the spine no longer names the lifecycle batch; the
        # job's history still does.
        assert str(_last_write(job).entity_id) != batch_id
        assert action_run.lifecycle_batch_id_of(job.entity_id) == batch_id

        # A delivery that arrives after all (the row was only delayed) runs nothing and changes nothing.
        sealed = (batch.status, batch.closed_at, batch.error_message)
        run_action_job.func(*payload)
        batch = _batch(batch_id)
        assert (batch.status, batch.closed_at, batch.error_message) == sealed and kit.CONSTRUCTED == []

    def test_the_batch_of_a_job_whose_worker_died_after_closing_it_is_sealed_by_the_mop_up(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """The task closed the job `complete` and its process died before the seal."""
        job = world.run(world.configure("conf"))
        row = _task(queue)
        batch_id = row.arguments["args"][2]
        worker = Worker("doomed")
        worker.claim(row)
        with monkeypatch.context() as patched:
            patched.setattr(action_run, "seal_action_batch", lambda batch_entity_id, job_entity_id: None)
            worker.perform(row, record=False)
        job = fresh(job)
        assert (job.status, job.conclusion, _batch(batch_id).status) == ("complete", "complete", BatchStatus.OPEN)

        # Its task is still claimed by a live process: the seal is that execution's, not the mop-up's.
        mop_up()
        assert _batch(batch_id).status == BatchStatus.OPEN

        worker.crash()
        assert mop_up() == [], "the job is closed already; only its batch was left"
        assert _batch(batch_id).status == BatchStatus.CLOSED

    def test_a_deadline_abandoned_job_still_executing_keeps_its_batch_until_its_task_ends(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """Its thread may still write on the batch, so the mop-up leaves the seal to the task."""
        monkeypatch.setattr(kit.ConfAction, "DEADLINE", PAST_AT_ONCE)
        during: list[str] = []
        job = world.run(world.configure("conf"))
        row = _task(queue)
        batch_id = row.arguments["args"][2]

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            assert mop_up() == [str(ctx.job_entity_id)]
            during.append(_batch(batch_id).status)

        kit.BODIES["conf"] = body
        worker = Worker("alive")
        worker.run(row)
        assert worker.errors == [] and during == [BatchStatus.OPEN]
        assert (fresh(job).status, _batch(batch_id).status) == ("abandoned", BatchStatus.FAILED)

    @pytest.mark.spec("req-tap-cares-action-deadline-7")
    def test_a_deadline_abandoned_job_holds_its_slot_only_while_its_task_is_still_claimed(
        self, world: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        """Core cannot stop the thread, so the slot is the task's: held while it is claimed, free once it ends."""
        from tap_cares.run_record import live_action_jobs

        monkeypatch.setattr(kit.SerialAction, "DEADLINE", PAST_AT_ONCE)
        config = world.configure("serial")
        during: list[Any] = []
        job = world.run(config)

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            assert mop_up() == [str(ctx.job_entity_id)]
            abandoned = ActionJob.objects.get(entity_id=ctx.job_entity_id)
            during.append((abandoned.status, live_action_jobs().filter(entity_id=abandoned.entity_id).exists()))

        kit.BODIES["serial"] = body
        worker = Worker("alive")
        worker.run(_task(queue))
        assert worker.errors == [] and during == [("abandoned", True)]
        assert fresh(job).status == "abandoned"
        assert not live_action_jobs().filter(entity_id=job.entity_id).exists(), "its task has finished"
        admitted = world.run(config)
        assert (admitted.status, admitted.refusal_reason) == ("running", "")

    def test_a_running_jobs_batch_is_left_open(self, world: kit.ActionWorld, queue: Queue):
        job = world.run(world.configure("conf"))
        batch_id = _task(queue).arguments["args"][2]
        assert mop_up() == [] and action_run.seal_closed_action_batches() == []
        assert (fresh(job).status, _batch(batch_id).status) == ("running", BatchStatus.OPEN)

    def test_seal_refuses_a_batch_that_is_not_the_lifecycle_batch_of_its_job(
        self,
        world: kit.ActionWorld,
        queue: Queue,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ):
        """An open batch of the action runtime and a closed action job that do not belong together."""
        running = world.run(world.configure("conf"))
        others_batch_id = _task(queue).arguments["args"][2]
        Worker("w1").claim(_task(queue))  # claimed, so the next start's task is the one pending

        closed = world.run(world.configure("conf"))
        row = _task(queue)
        own_batch_id = row.arguments["args"][2]
        with monkeypatch.context() as patched:  # its process died before the task's own seal
            patched.setattr(action_run, "seal_action_batch", lambda batch_entity_id, job_entity_id: None)
            run_action_job.func(*row.arguments["args"])
        closed = fresh(closed)
        assert (closed.status, _batch(own_batch_id).status) == ("complete", BatchStatus.OPEN)

        action_run.seal_action_batch(others_batch_id, str(closed.entity_id))
        assert _batch(others_batch_id).status == BatchStatus.OPEN and fresh(running).status == "running"
        assert "[1820]" in caplog.text and others_batch_id in caplog.text

        action_run.seal_action_batch(own_batch_id, str(closed.entity_id))
        assert _batch(own_batch_id).status == BatchStatus.CLOSED

    def test_a_refused_start_names_the_batch_it_was_created_in(self, world: kit.ActionWorld, queue: Queue):
        """The other writer of an `ActionJob`: `run_action`'s refusal, sealed in the same transaction."""
        config = world.configure("serial")
        world.run(config)
        refused = world.run(config)
        assert refused.refusal_reason == "overlap_refused"
        batch = _batch(action_run.lifecycle_batch_id_of(refused.entity_id))
        assert (batch.source, batch.status) == (action_run.LIFECYCLE_BATCH_SOURCE, BatchStatus.FAILED)


# ---------------------------------------------------------------------------
# The clean-up hook (req-tap-cares-action-deadline-4, -6)
# ---------------------------------------------------------------------------


class TestCleanup:
    @pytest.mark.spec("req-tap-cares-action-deadline-4")
    def test_an_abandoned_run_with_an_effect_gets_one_clean_up_as_the_action_actor(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        config = aborting.configure("aborting", secret="main")
        job = _overruns(aborting, queue, monkeypatch, config, effects=2)
        # Pending in the abandon, dispatched by the same mop-up: one task, nothing called yet.
        assert job.cleanup_status == "enqueued" and len(queue.cleanup_tasks()) == 1 and CLEANUPS == []
        mop_up(ActionJob)
        assert len(queue.cleanup_tasks()) == 1, "one run never has two clean-up tasks"

        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "succeeded" and job.cleanup_started_at is not None
        assert len(CLEANUPS) == 1
        called = CLEANUPS[0]
        assert called["actor"] == kit.action_actor() and called["run"].entity_id == job.entity_id
        # The hook reads what the run announced from the run it is given (req-tap-cares-action-context-8).
        assert [(e["via"], e["operation"], e["reference"]) for e in called["run"].effects] == [
            ("record_effect", "upload", "part 0"),
            ("record_effect", "upload", "part 1"),
        ]
        # An ActionConfig built from the revision the run pinned and the credential as it now stands.
        given = called["config"]
        assert isinstance(given, ActionConfig)
        assert (given.action_entity_id, given.action_job_entity_id) == (
            aborting.actions["aborting"].entity_id,
            job.entity_id,
        )
        assert (
            given.run_configuration_entity_id,
            given.run_configuration_history_id,
            given.run_configuration_version,
        ) == (config.entity_id, job.run_configuration_history_id, job.run_configuration_version)
        assert given.run_configuration_history_id is not None
        assert (given.settings, given.secret_ref) == ({"greeting": "hello"}, f"{kit.SCOPE}:main")
        assert given.secret_data["token"] == kit.TOKEN
        # Its bookkeeping is the action actor's too.
        outcome = _last_write(job)
        assert (outcome.name, outcome.actor) == ("Run clean-up", kit.action_actor())

        mop_up(ActionJob)
        assert queue.cleanup_tasks() == [] and len(CLEANUPS) == 1, "never dispatched again"

    @pytest.mark.spec("req-tap-cares-action-deadline-4")
    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_a_run_whose_only_effect_was_a_stored_file_gets_its_clean_up(
        self,
        aborting: kit.ActionWorld,
        queue: Queue,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
        settings: Any,
    ):
        """It submitted no batch and announced nothing by hand: the held file is the whole of what it left."""
        import io

        from tap_files.models import TapFile
        from tap_files.store.local import LocalBackend

        root = tmp_path / "files"
        root.mkdir()
        LocalBackend(root).initialise()
        settings.TAP_FILES_ROOT = str(root)
        monkeypatch.setattr(AbortingAction, "DEADLINE", PAST_AT_ONCE)

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.files.hold("/reports/left-behind.txt", io.BytesIO(b"half a report"))
            assert mop_up(ActionJob) == [str(ctx.job_entity_id)]

        kit.BODIES["aborting"] = body
        job = aborting.run(aborting.configure("aborting", secret="main"))
        worker = Worker("overrun")
        worker.run(_task(queue))
        assert worker.errors == []
        job = fresh(job)
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.effects_recorded, job.results_written) == (1, 0)
        assert TapFile.objects.filter(path="/reports/left-behind.txt").exists()
        assert job.cleanup_status == "enqueued" and len(queue.cleanup_tasks()) == 1

        Worker("cleaner").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        assert [(e["via"], e["operation"], e["reference"]) for e in CLEANUPS[0]["run"].effects] == [
            ("files", "hold", "/reports/left-behind.txt")
        ]

    @pytest.mark.spec("req-tap-cares-action-deadline-4")
    def test_a_doubled_dispatch_calls_the_hook_once(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        from tap_cares.run_lifecycle import run_abort_cleanup

        job = _overruns(aborting, queue, monkeypatch, aborting.configure("aborting", secret="main"), effects=1)
        run_abort_cleanup.enqueue("tap_cares.actionjob", str(job.entity_id))  # a lost `enqueued` write's twin
        cleaner = Worker("cleaner")
        cleaner.run_next(queue, "cleanup")
        cleaner.run_next(queue, "cleanup")
        assert len(CLEANUPS) == 1 and fresh(job).cleanup_status == "succeeded"

    @pytest.mark.spec("req-tap-cares-action-deadline-4")
    @pytest.mark.parametrize(
        ("short", "effects"),
        [("aborting", 0), ("tested", 1)],
        ids=["no_effect_recorded", "class_without_the_hook"],
    )
    def test_no_clean_up_without_an_effect_or_without_the_hook(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch, short: str, effects: int
    ):
        job = _overruns(aborting, queue, monkeypatch, aborting.configure(short, secret="main"), effects=effects)
        assert job.cleanup_status == "" and queue.cleanup_tasks() == []
        mop_up()
        assert fresh(job).cleanup_status == "" and queue.cleanup_tasks() == [] and CLEANUPS == []

    @pytest.mark.spec("req-tap-cares-action-deadline-6")
    @pytest.mark.parametrize("change", ["secret_ref", "settings", "configuration_retired"])
    def test_a_changed_configuration_refuses_the_clean_up(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch, change: str
    ):
        from tap_cares.services import delete_run_configuration

        config = aborting.configure("aborting", secret="main")
        job = _overruns(aborting, queue, monkeypatch, config, effects=1)
        if change == "secret_ref":
            aborting.edit(config, secret_ref=f"{kit.SCOPE}:other")
        elif change == "settings":
            aborting.edit(config, settings={"greeting": "changed after the abandon"})
        else:
            delete_run_configuration(config.entity_id)
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "refused" and job.cleanup_failure.startswith("binding_changed")
        assert job.cleanup_started_at is None and CLEANUPS == []
        mop_up()
        assert queue.cleanup_tasks() == [] and fresh(job).cleanup_status == "refused", "a refusal is never retried"

    @pytest.mark.spec("req-tap-cares-action-deadline-6")
    @pytest.mark.spec("req-tap-cares-run-abort-cleanup-4")
    def test_a_credential_replaced_at_the_same_secret_ref_does_not_refuse_it(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        job = _overruns(aborting, queue, monkeypatch, aborting.configure("aborting", secret="main"), effects=1)
        kit.load_envelopes(main="tok-rotated-after-abandon")  # rotation: the same ref, a new credential
        Worker("cleaner").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded"
        assert [called["config"].secret_data["token"] for called in CLEANUPS] == ["tok-rotated-after-abandon"]
        assert CLEANUPS[0]["config"].secret_ref == job.secret_ref == f"{kit.SCOPE}:main"

    @pytest.mark.spec("req-tap-cares-action-deadline-6")
    @pytest.mark.spec("req-tap-cares-run-abort-cleanup-4")
    @pytest.mark.parametrize("change", ["settings", "secret_ref"])
    def test_an_edit_that_lands_after_the_binding_check_cannot_reach_the_hook(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch, change: str
    ):
        """The configuration is edited between the clean-up's binding check and its construction.

        The check saw the revision the run pinned and let the clean-up start. The hook is then built
        from that pinned revision and the envelope the job recorded, not from the configuration as
        it now stands, so it runs under the run's own settings and envelope.
        """
        from tap_grid.caller_context import set_caller_context

        config = aborting.configure("aborting", secret="main")
        job = _overruns(aborting, queue, monkeypatch, config, effects=1)
        real_refusal = run_lifecycle._refusal
        operator = get_caller_context()  # whoever the test itself acts as: the one who may configure
        edits: list[str] = []

        def checked_then_edited(run: Any, cls: Any) -> str:
            refusal = real_refusal(run, cls)
            ambient = get_caller_context()
            set_caller_context(operator)  # the operator's edit, not the clean-up task's actor
            try:
                if change == "settings":
                    aborting.edit(config, settings={"greeting": "changed after the check"})
                else:
                    aborting.edit(config, secret_ref=f"{kit.SCOPE}:other")
            finally:
                set_caller_context(ambient)
            edits.append(refusal)
            return refusal

        monkeypatch.setattr(run_lifecycle, "_refusal", checked_then_edited)
        Worker("cleaner").run_next(queue, "cleanup")
        assert edits == [""], "the check passed before the edit landed"
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        given = CLEANUPS[0]["config"]
        assert (given.settings, given.secret_ref) == ({"greeting": "hello"}, f"{kit.SCOPE}:main")
        assert given.secret_data["token"] == kit.TOKEN
        assert given.run_configuration_history_id == job.run_configuration_history_id
        # The edit is real: the configuration as it stands is no longer the run's.
        from tap_cares.models import RunConfiguration

        current = RunConfiguration.objects.get(entity_id=config.entity_id)
        assert (current.settings, current.secret_ref) != ({"greeting": "hello"}, f"{kit.SCOPE}:main")

    @pytest.mark.spec("req-tap-cares-run-abort-cleanup-8")
    def test_changed_code_refuses_the_clean_up(
        self, aborting: kit.ActionWorld, queue: Queue, monkeypatch: pytest.MonkeyPatch
    ):
        job = _overruns(aborting, queue, monkeypatch, aborting.configure("aborting", secret="main"), effects=1)
        monkeypatch.setattr("tap_cares.run_record.source_hash", lambda cls: "0" * 64)
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "refused" and job.cleanup_failure.startswith("code_changed")
        assert CLEANUPS == []


# ---------------------------------------------------------------------------
# A plugin run owned by an abandoned ActionJob (req-tap-cares-action-job-3, the mop-up half)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-action-job-3")
@pytest.mark.parametrize("swept", ["the_plugin_type_alone", "every_type"])
def test_a_plugin_run_is_closed_by_the_mop_up_that_abandons_its_action_job(
    aborting: kit.ActionWorld, action_types: tuple[Any, Any, Any], queue: Queue, swept: str
):
    """The worker dies inside `act` with a plugin run open under the job.

    Sweeping the plugin's run type alone must close the job first (nothing has swept `ActionJob`),
    and sweeping every type must close both whichever type comes first. The clean-up fires once,
    for the `ActionJob`: the plugin run wrote a result and its class overrides `on_abort`, and it
    still gets none of its own.
    """
    _result, _note, plugin_run = action_types
    inner_ids: list[uuid.UUID] = []
    closed: list[str] = []
    worker = Worker("doomed")

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.record_effect("upload", "one part")
        inner = open_run(plugin_run, owner_job_id=ctx.job_entity_id, name="inner")
        inner.submit_grift(kit.doc(kit.result_node("made by the inner run")))
        inner_ids.append(inner.run_id)
        worker.crash()  # from here the mop-up reads a dead process, as it would after a kill
        closed.extend(mop_up(plugin_run) if swept == "the_plugin_type_alone" else mop_up())

    kit.BODIES["aborting"] = body
    job = aborting.run(aborting.configure("aborting", secret="main"))
    worker.run(_task(queue))
    assert worker.errors == []

    job = fresh(job)
    inner = plugin_run.objects.get(entity_id=inner_ids[0])
    assert str(inner.entity_id) in closed
    assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "abandoned")
    assert "its task is dead" in job.failure
    assert (inner.status, inner.closed_by, inner.failure_kind) == ("abandoned", "mop_up", "abandoned")
    assert f"its owner job {job.entity_id}" in inner.failure
    assert (inner.owner_job_id, inner.results_written) == (job.entity_id, 1)
    # Both abandons are the action actor's.
    abandon = _last_write(inner)
    assert (abandon.name, abandon.actor) == ("Run mop-up", kit.action_actor())
    # One clean-up, for the job; none for the run it owned.
    mop_up(ActionJob)
    assert (fresh(job).cleanup_status, fresh(inner).cleanup_status) == ("enqueued", "")
    assert len(queue.cleanup_tasks()) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-action-job-3")
@pytest.mark.spec("req-tap-cares-action-deadline-4")
def test_one_sweep_of_the_plugin_type_alone_finishes_the_dead_action_job(
    aborting: kit.ActionWorld, action_types: tuple[Any, Any, Any], queue: Queue, monkeypatch: pytest.MonkeyPatch
):
    """The worker is killed inside `act`: no thread goes on, nothing closes the job or seals its batch.

    One `mop_up(<plugin run type>)` and nothing after it: the job and its plugin run are abandoned,
    the job's one clean-up is dispatched and its lifecycle batch is sealed, although `ActionJob`
    itself was never swept.
    """
    _result, _note, plugin_run = action_types
    inner_ids: list[uuid.UUID] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.record_effect("upload", "one part")
        inner_ids.append(open_run(plugin_run, owner_job_id=ctx.job_entity_id, name="inner").run_id)
        raise _Killed

    kit.BODIES["aborting"] = body
    job = aborting.run(aborting.configure("aborting", secret="main"))
    row = _task(queue)
    batch_id = row.arguments["args"][2]
    worker = Worker("doomed")
    worker.claim(row)
    with monkeypatch.context() as patched:  # a killed process closes nothing on its way out
        patched.setattr(run_lifecycle.RunHandle, "_close_on_exit", lambda self, exc: None)
        worker.perform(row, record=False)
    assert [type(error) for error in worker.errors] == [_Killed]
    worker.crash()
    job = fresh(job)
    assert (job.status, job.effects_recorded, _batch(batch_id).status) == ("running", 1, BatchStatus.OPEN)

    assert mop_up(plugin_run) == [str(inner_ids[0])]

    job = fresh(job)
    inner = plugin_run.objects.get(entity_id=inner_ids[0])
    assert (job.status, job.closed_by, inner.status, inner.closed_by) == ("abandoned", "mop_up", "abandoned", "mop_up")
    assert (job.cleanup_status, inner.cleanup_status) == ("enqueued", "")
    assert len(queue.cleanup_tasks()) == 1 and CLEANUPS == []
    assert _batch(batch_id).status == BatchStatus.FAILED


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-action-job-3")
def test_a_plugin_run_is_closed_in_the_pass_that_loses_its_owners_close_to_another(
    aborting: kit.ActionWorld, action_types: tuple[Any, Any, Any], queue: Queue, monkeypatch: pytest.MonkeyPatch
):
    """Another sweep closes the dead `ActionJob` just before this one takes its row lock.

    This sweep's own abandon of the owner then changes nothing and returns False; the plugin run is
    still closed by this pass, because its owner is read again and found terminal.
    """
    _result, _note, plugin_run = action_types
    inner_ids: list[uuid.UUID] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        inner_ids.append(open_run(plugin_run, owner_job_id=ctx.job_entity_id, name="inner").run_id)
        raise _Killed

    kit.BODIES["aborting"] = body
    job = aborting.run(aborting.configure("aborting", secret="main"))
    row = _task(queue)
    worker = Worker("doomed")
    worker.claim(row)
    with monkeypatch.context() as patched:
        patched.setattr(run_lifecycle.RunHandle, "_close_on_exit", lambda self, exc: None)
        worker.perform(row, record=False)
    worker.crash()

    real_abandon = run_lifecycle.abandon
    lost: list[bool] = []

    def raced(model: Any, run_id: Any, failure_kind: str, why: str) -> bool:
        if model is ActionJob:
            assert real_abandon(model, run_id, failure_kind, "another sweep got there first")
            lost.append(real_abandon(model, run_id, failure_kind, why))
            return lost[-1]
        return real_abandon(model, run_id, failure_kind, why)

    monkeypatch.setattr(run_lifecycle, "abandon", raced)
    assert mop_up(plugin_run) == [str(inner_ids[0])]
    assert lost == [False], "this sweep's abandon of the owner found it closed already"

    job = fresh(job)
    inner = plugin_run.objects.get(entity_id=inner_ids[0])
    assert (job.status, inner.status, inner.closed_by) == ("abandoned", "abandoned", "mop_up")
    assert "another sweep got there first" in job.failure
    assert inner.failure == f"Abandoned: its owner job {job.entity_id} is abandoned"


# ---------------------------------------------------------------------------
# A kind that is none of the three is refused at each site, never read as a collector
# ---------------------------------------------------------------------------


class _OtherOwnerJob:
    """An owner job type the mop-up has no branch for."""

    SELF_OWNING = True
    entity_id = uuid.UUID("00000000-0000-7000-8000-000000000001")
    status = "running"

    class _meta:  # noqa: N801 - Django's name for a model's options
        app_label = "tap_cares"
        model_name = "otherownerjob"


class _NotAComponent:
    """A class that is not a collector, an emitter or an action."""


class TestUnknownKind:
    def test_each_kind_has_its_own_program_actor(self):
        from tap_auth.actors import COLLECTOR, EMITTER, RECEIVER, get_builtin_actor

        assert run_lifecycle._actor_for("collector") == get_builtin_actor(COLLECTOR)
        assert run_lifecycle._actor_for("emitter") == get_builtin_actor(EMITTER)
        assert run_lifecycle._actor_for("action") == kit.action_actor()
        # A reception's bookkeeping is the shared receiver actor's (req-tap-cares-receiver-actor).
        assert run_lifecycle._actor_for("receiver") == get_builtin_actor(RECEIVER)
        with pytest.raises(ValueError, match="not a capability kind"):
            run_lifecycle._actor_for("watcher")

    def test_an_action_job_is_resolved_to_its_action(self, world: kit.ActionWorld):
        held = world.hold(world.configure("conf"))
        # A held job has no HAS_ACTION_JOB edge: the kind is known, the key and the class are not.
        assert run_lifecycle._capability_of(held) == ("action", "", None)

    def test_an_owner_job_of_another_type_has_no_capability(
        self, world: kit.ActionWorld, monkeypatch: pytest.MonkeyPatch
    ):
        held = world.hold(world.configure("conf"))
        monkeypatch.setattr(run_lifecycle, "_owner", lambda run: _OtherOwnerJob())
        with pytest.raises(TypeError, match="not a collection, an emission, an action, a workflow or a reception job"):
            run_lifecycle._capability_of(held)

    def test_a_run_whose_owner_job_is_of_another_type_is_not_judged(
        self, world: kit.ActionWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        held = world.hold(world.configure("conf"))
        monkeypatch.setattr(run_lifecycle, "_owner", lambda run: _OtherOwnerJob())
        with pytest.raises(TypeError, match="cannot be judged"):
            run_lifecycle._mop_up_one(ActionJob, held)
        # The sweep logs it and leaves the run running; it does not close it as a collector's.
        assert mop_up(ActionJob) == [] and fresh(held).status == "running"
        assert "[4b9e]" in caplog.text

    def test_an_owner_job_type_of_another_kind_is_bound_to_no_actor(self, caplog: pytest.LogCaptureFixture):
        with pytest.raises(TypeError, match="no program actor does its bookkeeping"):
            run_lifecycle._as_owner(_OtherOwnerJob)
        assert mop_up(_OtherOwnerJob) == []
        assert "[52c7]" in caplog.text and "tap_cares.otherownerjob" in caplog.text

    def test_on_abort_is_read_off_the_three_base_classes_only(self):
        assert run_lifecycle._overrides_on_abort(None) is False
        assert run_lifecycle._overrides_on_abort(AbortingAction) is True
        assert run_lifecycle._overrides_on_abort(kit.ConfAction) is False
        assert issubclass(kit.ConfAction, ActionBase)
        with pytest.raises(TypeError, match="not a collector, an emitter, an action or a workflow class"):
            run_lifecycle._overrides_on_abort(_NotAComponent)

    def test_nothing_is_constructed_for_an_unknown_kind(self, world: kit.ActionWorld):
        held = world.hold(world.configure("conf"))
        # Refused before the envelope is resolved, and again where the class would be built.
        with pytest.raises(ValueError, match="nothing is constructed"):
            run_lifecycle._envelope("receiver", held)
        with pytest.raises(ValueError, match="nothing is constructed"):
            run_lifecycle._construct("receiver", _NotAComponent, (None, None, "", {}))
