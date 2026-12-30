"""Admission counts a run's declared import workers (req-tap-cares-collector-parallel rule 20).

One required instance setting with no default, ``TAP_IMPORT_WORKERS_TOTAL``: the import workers
every live run may hold together (maintainer ruling, make-it-fast Q175a, 2026-12-05). A run that
would take the total past it is refused when it is kicked off, and recorded, never queued. The
count is taken again when the run's task starts, at the revision the run pins: that moment is the
authoritative one (Q181b). A refused run says ``import_workers_refused`` (Q181a).
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap import serving
from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.services import create_run_configuration, run_collection
from tap_cares.tests.fakes import RECONCILE_OFF, report_summary, seed_test_configurations

SCOPE = "tap_cares.tests.importworkers"


class Workers(CollectorBase):
    """A collector that declares parallel import, with nothing else to configure."""

    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {
        "$id": "https://example.test/import-workers/v1",
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True
    PARALLEL_IMPORT: ClassVar[bool] = True
    ran: ClassVar[list[Any]] = []

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        Workers.ran.append(self.config)


@pytest.fixture
def collector(isolate_collector_registry: Any) -> Collector:
    Workers.ran.clear()
    register_collector(key="workers", cls=Workers, scope=SCOPE, name="workers", description="admission test")
    reconcile_collector_nodes()
    seed_test_configurations()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:workers"))


def _configuration(name: str, workers: int | None) -> Any:
    return create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:workers", name=name, settings={}, import_workers=workers)


def _live_run(config_id: uuid.UUID) -> uuid.UUID:
    """A run of the configuration still in flight (under ImmediateBackend real runs finish inline)."""
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        "collection_job",
        {"name": "in flight", "status": "running", "run_configuration_id": str(config_id), "run_mode": "full"},
    )
    assert result.success, result.errors
    return uuid.UUID(str(result.entity_id))


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_no_total_set_refuses_a_run_that_declares_workers(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    _configuration("four", 4)
    job = run_collection(collector)
    assert (job.status, job.refusal_reason, job.blocked_by_job_id) == ("failed", "import_workers_refused", None)
    assert "has no default" in report_summary(job) and serving.IMPORT_WORKERS_TOTAL_ENV in report_summary(job)
    assert job.task_result_id == "" and Workers.ran == []  # nothing queued, no component code ran


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_one_worker_asks_for_nothing(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """One declared worker imports in the run's own process, so it needs no room and no setting."""
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    _configuration("one", 1)
    job = run_collection(collector)
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_run_that_fits_is_admitted_and_one_that_overdraws_is_refused(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "6")
    four = _configuration("four", 4)
    admitted = run_collection(collector, run_configuration=four)
    assert (admitted.status, admitted.refusal_reason) == ("complete", ""), report_summary(admitted)

    # The same configuration while another run of it holds its four workers: 4 + 4 > 6.
    holder = _live_run(four.entity_id)
    refused = run_collection(collector, run_configuration=four)
    assert (refused.status, refused.refusal_reason, refused.blocked_by_job_id) == (
        "failed",
        "import_workers_refused",
        holder,
    )
    summary = report_summary(refused)
    assert "live runs hold 4" in summary and "is 6" in summary
    assert refused.task_result_id == ""

    # Two workers still fit beside the four: 4 + 2 <= 6.
    two = _configuration("two", 2)
    fits = run_collection(collector, run_configuration=two)
    assert (fits.status, fits.refusal_reason) == ("complete", ""), report_summary(fits)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_run_alone_larger_than_the_total_is_refused_naming_no_run(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "3")
    _configuration("four", 4)
    job = run_collection(collector)
    assert (job.refusal_reason, job.blocked_by_job_id) == ("import_workers_refused", None)


def test_a_live_run_of_one_worker_holds_nothing(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_cares.run_record import held_import_workers

    one, three = _configuration("one", 1), _configuration("three", 3)
    _live_run(one.entity_id)
    holder = _live_run(three.entity_id)
    assert held_import_workers() == [(holder, 3)]


@pytest.mark.parametrize("raw", ["four", "-1", "1.5"])
def test_a_total_that_is_not_a_count_is_an_error_not_a_default(raw: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, raw)
    with pytest.raises(ValueError, match=serving.IMPORT_WORKERS_TOTAL_ENV):
        serving.import_workers_total()


def test_the_connection_budget_grows_by_the_total(monkeypatch: pytest.MonkeyPatch) -> None:
    """req-tap-serving-connection-budget: each in-run import worker holds one connection."""
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    without = serving.connection_budget(web_workers=3)
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "8")
    assert serving.connection_budget(web_workers=3) == without + 8
    assert serving.connection_budget(web_workers=3, import_workers=2) == without + 2


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
@pytest.mark.parametrize("total", [None, "0"], ids=["no total set", "a total of 0"])
def test_zero_and_unset_both_admit_no_parallel_import(
    total: str | None, collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0 is a valid setting: it says, on purpose, what an unset total says by omission (Q181c)."""
    if total is None:
        monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    else:
        monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, total)
    assert serving.import_workers_total() == (None if total is None else 0)
    two, one = _configuration("two", 2), _configuration("one", 1)
    refused = run_collection(collector, run_configuration=two)
    assert (refused.status, refused.refusal_reason) == ("failed", "import_workers_refused")
    inline = run_collection(collector, run_configuration=one)
    assert (inline.status, inline.refusal_reason) == ("complete", ""), report_summary(inline)


def _after_admission(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Make `change` happen between a run's admission at kickoff and its task's start."""
    from tap_cares import run_record

    real = run_record.check_admission

    def admitted_then_changed(*args: Any, **kwargs: Any) -> Any:
        refusal = real(*args, **kwargs)
        assert refusal is None, "the run must be admitted at kickoff for this test to mean anything"
        change()
        return refusal

    monkeypatch.setattr(run_record, "check_admission", admitted_then_changed)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_total_lowered_before_the_run_starts_refuses_it_at_start(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    _configuration("four", 4)
    _after_admission(monkeypatch, lambda: monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "3"))
    job = run_collection(collector)
    assert CollectionJob.objects.count() == 1
    assert (job.status, job.refusal_reason, job.failure_kind) == (
        "failed",
        "import_workers_refused",
        "import_workers_refused",
    )
    assert job.run_configuration_history_id is None, "a run refused at start pins no revision"
    assert job.task_result_id != "", "it was admitted and queued; the refusal came at its start"
    assert "RUN_REFUSED_IMPORT_WORKERS" in str(job.report) and Workers.ran == []


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_configuration_raised_before_the_run_starts_is_judged_at_the_revision_it_pins(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Admitted at two workers, edited to six before the task starts: six is what the run would use."""
    from tap_cares.services import update_run_configuration

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("two", 2)
    _after_admission(monkeypatch, lambda: update_run_configuration(config.entity_id, import_workers=6))
    job = run_collection(collector)
    assert (job.status, job.refusal_reason) == ("failed", "import_workers_refused")
    assert "import_workers = 6" in report_summary(job)
    assert Workers.ran == [], "the run is not run on fewer workers than it declares"


def test_a_run_that_still_fits_at_start_runs(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its own job is live when it starts, and is not counted against itself."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    _configuration("four", 4)
    job = run_collection(collector)
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)
    assert len(Workers.ran) == 1


def test_a_self_test_is_not_judged(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    _configuration("four", 4)
    job = run_collection(collector, run_mode="self_test_only")
    assert job.refusal_reason == "", report_summary(job)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_the_pin_is_published_in_the_transaction_that_judged_it(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start's judgement, its claim of the task and the pin are one transaction.

    PR# 1715 - tap (Codex and Grok): the judgement used to release its claim before the run's
    pinned revision was written, and then wrote the pin in a step of its own before the task's
    start was claimed. Here the judgement registers a commit hook, and the pin must be written
    before that hook fires: nothing commits between the two.
    """
    from django.db import transaction

    from tap_cares import run_record, tasks
    from tap_cares.services import update_run_configuration

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    events: list[str] = []
    judge, write = run_record.readmit_import_workers, tasks._write_task_start

    def judged(*args: Any, **kwargs: Any) -> Any:
        events.append("judged")
        transaction.on_commit(lambda: events.append("committed"))
        return judge(*args, **kwargs)

    def pinned(*args: Any, **kwargs: Any) -> Any:
        assert transaction.get_connection().in_atomic_block, "the pin is written inside the judging transaction"
        events.append("pinned")
        return write(*args, **kwargs)

    monkeypatch.setattr(run_record, "readmit_import_workers", judged)
    monkeypatch.setattr(tasks, "_write_task_start", pinned)

    from tap_auth.actors import acting_as
    from tap_grid.caller_context import get_caller_context

    operator = cast("Any", get_caller_context()).user
    counted: list[Any] = []

    def edited_then_counted(self: Any, ctx: Any) -> None:
        # The first thing the run does once it has started: an operator edits the configuration down.
        ctx.report.declare_no_scopes()
        with acting_as(operator):
            update_run_configuration(config.entity_id, import_workers=2)
        counted.append(run_record.held_import_workers())

    monkeypatch.setattr(Workers, "run", edited_then_counted)
    job = run_collection(collector, run_configuration=config)
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)
    assert events == ["judged", "pinned", "committed"], events
    assert counted == [[(job.entity_id, 4)]], (
        f"counted at the four it pinned, not the two its configuration now says: {counted}"
    )


def _deliver(collector: Collector, job: uuid.UUID) -> Any:
    """One delivery of the task's start, as the collector's program actor with the task's own label."""
    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
    from tap_cares import tasks

    with acting_as(
        get_builtin_actor(COLLECTOR),
        batch_name=f"Collection run (unscoped): job {job}",
        batch_description="Bookkeeping for a collection job run without a lifecycle batch, as the task labels it.",
    ):
        return tasks._start_collection_job(str(collector.entity_id), str(job))


_START_FIELDS = ("status", "task_started_at", "run_configuration_history_id", "run_configuration_version")


def _start_of(job: uuid.UUID) -> tuple[Any, ...]:
    row = CollectionJob.objects.get(entity_id=job)
    return tuple(getattr(row, name) for name in _START_FIELDS)


def _turned_away(caplog: pytest.LogCaptureFixture, job: uuid.UUID) -> list[str]:
    return [r.getMessage() for r in caplog.records if "[0c4f]" in r.getMessage() and str(job) in r.getMessage()]


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
@pytest.mark.spec("req-tap-cares-run-collection-job-5")
def test_a_second_delivery_writes_no_pin_before_it_claims_the_start(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A second delivery of a task whose run has started claims nothing and writes nothing.

    PR# 1715 - tap (Codex, review 4): the start used to publish the pin in a step of its own,
    before the task's start was claimed, so a second delivery lowered the count admission held
    for the live run. The pin then moved into the claim's transaction, and the claim was still
    not exclusive: a second delivery claimed again and re-pinned (Issue# 1747 - tap). Now the
    start is claimed only while `task_started_at` is empty. Two deliveries of one task, in
    order, with an edit between them: the run stays counted at what the first pinned.
    """
    import logging

    from tap_auth.actors import acting_as
    from tap_cares import run_record
    from tap_cares.services import update_run_configuration
    from tap_grid.caller_context import get_caller_context

    operator = cast("Any", get_caller_context()).user
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)

    first = _deliver(collector, job)
    assert first is not None and run_record.held_import_workers() == [(job, 4)]
    started = _start_of(job)
    assert started[1] is not None and started[2] is not None, "the first delivery's start write landed"
    with acting_as(operator):
        update_run_configuration(config.entity_id, import_workers=2)
    assert run_record.held_import_workers() == [(job, 4)], "a started run is counted at its pin, not at the edit"

    with caplog.at_level(logging.WARNING, logger="tap_cares.tasks"):
        second = _deliver(collector, job)

    assert second is None, "the start was already claimed"
    assert _start_of(job) == started, "no start time, pin or status written by the second delivery"
    assert run_record.held_import_workers() == [(job, 4)], "the reservation stands at what the first pinned"
    assert len(_turned_away(caplog, job)) == 1, [r.getMessage() for r in caplog.records]


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
def test_a_second_delivery_while_the_first_runs_does_not_enter_the_collector(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first delivery claims and runs; the second arrives while its collector is running."""
    import logging

    from tap_cares import run_record
    from tap_cares.tasks import run_collector

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    seen: list[Any] = []

    def run_and_be_delivered_again(self: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        job_id = self.config.collection_job_entity_id
        Workers.ran.append(job_id)
        if len(Workers.ran) > 1:
            return  # a second entry: counted by the assertion below, and it must not deliver again
        before = _start_of(job_id)
        # The whole task, as the queue would hand it to a second worker.
        run_collector.enqueue(str(collector.entity_id), str(job_id), "")
        seen.append((before, _start_of(job_id), run_record.held_import_workers()))

    monkeypatch.setattr(Workers, "run", run_and_be_delivered_again)
    with caplog.at_level(logging.WARNING, logger="tap_cares.tasks"):
        job = run_collection(collector, run_configuration=config)

    assert Workers.ran == [job.entity_id], "the collector's code ran once"
    ((before, after, held),) = seen
    assert before == after and before[0] == "running" and before[1] is not None
    assert held == [(job.entity_id, 4)]
    assert len(_turned_away(caplog, job.entity_id)) == 1
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
def test_a_delivery_that_reaches_the_claim_after_another_claimed_is_turned_away_there(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Two deliveries that both read the job unstarted: the row lock decides, and the loser writes nothing.

    Staged in order, with no second thread: the later delivery has read the job and taken its
    snapshot when the other one starts and claims, between that and the lock. What the later
    one found on its way (a revision the run did not pin) is dropped with it.
    """
    import logging

    from tap_auth.actors import acting_as
    from tap_cares import run_record
    from tap_cares.services import update_run_configuration
    from tap_grid.caller_context import get_caller_context

    operator = cast("Any", get_caller_context()).user
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)
    real = run_record.code_identity
    winner: list[Any] = []

    def another_delivery_claims_first(*args: Any, **kwargs: Any) -> Any:
        if not winner:
            winner.append(None)  # the other delivery passes through here too
            with acting_as(operator):
                update_run_configuration(config.entity_id, import_workers=2)
            winner[0] = (_deliver(collector, job), _start_of(job))
        return real(*args, **kwargs)

    monkeypatch.setattr(run_record, "code_identity", another_delivery_claims_first)
    with caplog.at_level(logging.WARNING, logger="tap_cares.tasks"):
        later = _deliver(collector, job)

    claimed, started = winner[0]
    assert claimed is not None and started[1] is not None, "the other delivery claimed the start"
    assert later is None
    assert _start_of(job) == started, "the pin is the claimant's revision, not the one the later delivery read"
    assert run_record.held_import_workers() == [(job, 2)], "counted at what the claimant pinned"
    assert len(_turned_away(caplog, job)) == 1


def _in_another_worker(body: Any) -> Any:
    """Run `body` to its end in a thread with its own database connection, as another worker has."""
    import threading

    from django.db import connection

    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["returned"] = body()
        except BaseException as exc:
            outcome["raised"] = exc
        finally:
            connection.close()

    thread = threading.Thread(target=work, name="another-worker")
    thread.start()
    thread.join()
    if "raised" in outcome:
        raise outcome["raised"]
    return outcome["returned"]


def _whole_row(job: uuid.UUID) -> dict[str, Any]:
    """Every column of the job's row: a delivery turned away changes none of them."""
    return cast("dict[str, Any]", CollectionJob.objects.filter(entity_id=job).values().get())


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
def test_a_delivery_whose_configuration_is_refused_after_another_claimed_closes_nothing(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The winner claims between the loser's first read and the loser's refused configuration.

    Codex on PR# 1752 - tap: the loser read `task_started_at` empty, then its `take_snapshot`
    failed, and it closed the run misconfigured before any locked check, while the winner's
    collector was running. Staged in order: the loser has read the job; another worker, on its
    own connection, delivers the task and claims; then the loser's snapshot is refused.
    """
    import logging

    from tap_cares import run_record

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)
    real = run_record.take_snapshot
    winner: list[Any] = []

    def refused_after_another_claimed(*args: Any, **kwargs: Any) -> Any:
        if winner:
            return real(*args, **kwargs)  # the winner's own snapshot
        winner.append(None)
        winner[0] = _in_another_worker(lambda: _deliver(collector, job))
        winner.append(_whole_row(job))
        raise RuntimeError("the configuration cannot be read here")

    monkeypatch.setattr(run_record, "take_snapshot", refused_after_another_claimed)
    with caplog.at_level(logging.WARNING, logger="tap_cares.tasks"):
        loser = _deliver(collector, job)

    claimed, started = winner
    assert claimed is not None and started["task_started_at"] is not None, "the other delivery claimed the start"
    assert loser is None, "turned away: it neither runs nor raises a failure that is not the run's"
    assert _whole_row(job) == started, "the winner's job is unchanged"
    assert (started["status"], started["failure"], started["finished_at"]) == ("running", "", None)
    assert run_record.held_import_workers() == [(job, 4)]
    assert len(_turned_away(caplog, job)) == 1, [r.getMessage() for r in caplog.records]


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
@pytest.mark.parametrize(
    ("total_as_the_loser_is_judged", "found"),
    [("many", "a start failure"), ("2", "an admission refusal")],
    ids=["start failure", "admission refusal"],
)
def test_a_delivery_judged_after_another_claimed_closes_nothing(
    collector: Collector,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    total_as_the_loser_is_judged: str,
    found: str,
) -> None:
    """The winner claims before the loser's judgement finds a failure or a refusal: the loser closes nothing.

    Codex on PR# 1752 - tap: a delivery that left the claim's transaction with a start failure
    or a refusal closed the run afterwards, outside that transaction. Staged in order, the
    judgement real: another worker claims the start; then the instance's total changes, so the
    loser's own judgement raises (a total that is not a count) or refuses (a total of 2 for a
    run of 4). What the loser found is its own, and is dropped under the row lock.
    """
    import logging

    from tap_cares import run_record

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)
    real = run_record.readmit_import_workers
    winner: list[Any] = []
    judged: list[Any] = []

    def judged_after_another_claimed(*args: Any, **kwargs: Any) -> Any:
        if winner:
            return real(*args, **kwargs)  # the winner's own judgement
        winner.append(None)
        winner[0] = _in_another_worker(lambda: _deliver(collector, job))
        winner.append(_whole_row(job))
        monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, total_as_the_loser_is_judged)
        try:
            judged.append(real(*args, **kwargs))
        except Exception as exc:
            judged.append(exc)
            raise
        return judged[0]

    monkeypatch.setattr(run_record, "readmit_import_workers", judged_after_another_claimed)
    with caplog.at_level(logging.WARNING, logger="tap_cares.tasks"):
        loser = _deliver(collector, job)

    claimed, started = winner
    assert claimed is not None and started["task_started_at"] is not None, "the other delivery claimed the start"
    assert len(judged) == 1 and judged[0] is not None, f"the loser's judgement found {found}"
    assert isinstance(judged[0], Exception) == (found == "a start failure"), judged
    assert loser is None
    assert _whole_row(job) == started, "the winner's job is unchanged"
    assert (started["status"], started["failure"], started["refusal_reason"]) == ("running", "", "")
    assert len(_turned_away(caplog, job)) == 1, [r.getMessage() for r in caplog.records]


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
@pytest.mark.parametrize("ending", ["misconfigured", "start failure", "admission refusal"])
def test_a_start_closes_the_run_only_under_the_lock_that_showed_it_unclaimed(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Each close a start can make is written while the job's row lock is held and its start is unclaimed.

    The interleaving Codex named (another delivery claims between the locked check and the
    close) needs the row lock to be free at the close. So at the moment of each close another
    worker, on its own connection, asks for the row lock without waiting: it is refused, and
    the row it reads is still `running` and unstarted. No delivery can claim there.
    """
    from django.db import DatabaseError, transaction

    from tap_cares import run_record, tasks

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)
    if ending == "misconfigured":

        def refused(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("the configuration cannot be read here")

        monkeypatch.setattr(run_record, "take_snapshot", refused)
    elif ending == "start failure":
        monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "many")
    else:
        monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "2")
    close = tasks._core_close
    seen: list[Any] = []

    def another_worker_asks_for_the_lock() -> Any:
        before = _start_of(job)
        try:
            with transaction.atomic():
                CollectionJob.objects.select_for_update(nowait=True).get(entity_id=job)
        except DatabaseError as exc:
            return before, type(exc).__name__
        return before, "locked it"

    def closed_under_the_lock(*args: Any, **kwargs: Any) -> Any:
        seen.append(_in_another_worker(another_worker_asks_for_the_lock))
        return close(*args, **kwargs)

    monkeypatch.setattr(tasks, "_core_close", closed_under_the_lock)
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the class differs by ending; the row is what is asserted
        _deliver(collector, job)

    assert seen == [(("running", None, None, None), "OperationalError")], (seen, raised.value)
    row = CollectionJob.objects.get(entity_id=job)
    assert (row.status, row.task_started_at, row.run_configuration_history_id) == ("failed", None, None)
    expected = {
        "misconfigured": ("misconfigured", ""),
        "start failure": ("error", ""),
        "admission refusal": ("import_workers_refused", "import_workers_refused"),
    }[ending]
    assert (row.failure_kind, row.refusal_reason) == expected, report_summary(row)
    # The run is closed: a delivery that arrives now runs nothing and writes nothing.
    closed = _whole_row(job)
    monkeypatch.setattr(tasks, "_core_close", close)
    assert _deliver(collector, job) is None
    assert _whole_row(job) == closed


@pytest.mark.spec("req-tap-cares-run-collection-job-5")
def test_a_delivery_retried_before_any_claim_starts_the_run(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """A delivery that died before it claimed left `task_started_at` empty: the retry is a first delivery."""
    from tap_cares import run_record, tasks

    class WorkerDied(BaseException):
        """Not an Exception: nothing in the start handles it, as nothing handles a killed worker."""

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    job = _live_run(config.entity_id)
    write = tasks._write_task_start

    def died(*args: Any, **kwargs: Any) -> None:
        raise WorkerDied

    monkeypatch.setattr(tasks, "_write_task_start", died)
    with pytest.raises(WorkerDied):
        _deliver(collector, job)
    assert _start_of(job) == ("running", None, None, None), "the start's transaction rolled back"

    monkeypatch.setattr(tasks, "_write_task_start", write)
    retried = _deliver(collector, job)

    assert retried is not None
    assert _start_of(job)[1] is not None and _start_of(job)[2] is not None
    assert run_record.held_import_workers() == [(job, 4)]


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_total_that_cannot_be_read_as_the_run_starts_fails_the_start(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error while judging in the start's transaction closes the run; it pins nothing and runs nothing."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    _configuration("four", 4)
    _after_admission(monkeypatch, lambda: monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "many"))
    Workers.ran.clear()
    job = run_collection(collector)
    assert (job.status, job.refusal_reason) == ("failed", ""), report_summary(job)
    assert serving.IMPORT_WORKERS_TOTAL_ENV in report_summary(job), report_summary(job)
    assert "RUN_START_FAILED" in str(job.report)
    assert (job.task_started_at, job.run_configuration_history_id) == (None, None)
    assert Workers.ran == []


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_database_below_the_budget_admits_no_worker(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """The total raises the connection budget; a database that was not given it is said so (Q185a)."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    budget = serving.connection_budget()
    monkeypatch.setattr(serving, "database_max_connections", lambda: budget - 1)
    two, one = _configuration("two", 2), _configuration("one", 1)

    refused = run_collection(collector, run_configuration=two)
    assert (refused.status, refused.refusal_reason) == ("failed", "import_workers_refused")
    assert f"max_connections = {budget - 1}" in report_summary(refused) and str(budget) in report_summary(refused)
    inline = run_collection(collector, run_configuration=one)
    assert (inline.status, inline.refusal_reason) == ("complete", ""), "one worker asks the database for nothing"

    monkeypatch.setattr(serving, "database_max_connections", lambda: budget)
    assert serving.import_workers_database_shortfall() == ""
    fits = run_collection(collector, run_configuration=two)
    assert (fits.status, fits.refusal_reason) == ("complete", ""), report_summary(fits)


def test_the_database_states_its_own_ceiling() -> None:
    """Read from the database, not from a file: the test cluster's is the development literal."""
    assert serving.database_max_connections() == serving.development_connection_budget()


def test_the_development_ceiling_does_not_move_with_the_total(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    unset = serving.development_connection_budget()
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    assert serving.development_connection_budget() == unset
    assert serving.connection_budget() == serving.connection_budget(import_workers=0) + 4


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_run_refused_for_import_workers_is_not_the_configurations_last_run(
    collector: Collector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like a run refused for an overlap it never ran: no last run, no failure streak (PR# 1715 - tap, Grok)."""
    from tap_cares.run_configuration_status import run_status_of

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("two", 2)
    ran = run_collection(collector, run_configuration=config)
    assert (ran.status, ran.refusal_reason) == ("complete", ""), report_summary(ran)
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "0")
    refused = run_collection(collector, run_configuration=config)
    assert (refused.status, refused.refusal_reason) == ("failed", "import_workers_refused")

    status = run_status_of([config])[config.entity_id]
    assert status.last_run_job_id == ran.entity_id, "the refused run is not the last run"
    assert status.failure_streak == 0
