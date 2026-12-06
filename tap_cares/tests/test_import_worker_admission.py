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
from tap_cares.tests.fakes import report_summary, seed_test_configurations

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
    #: The job each run's context named, as the pool-start check would read it.
    jobs: ClassVar[list[Any]] = []

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        Workers.ran.append(self.config)
        Workers.jobs.append(ctx.import_job_id())


@pytest.fixture
def collector(isolate_collector_registry: Any) -> Collector:
    Workers.ran.clear()
    Workers.jobs.clear()
    register_collector(key="workers", cls=Workers, scope=SCOPE, name="workers", description="admission test")
    reconcile_collector_nodes()
    seed_test_configurations()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:workers"))


def _configuration(name: str, workers: int | None) -> Any:
    return create_run_configuration(component=f"{SCOPE}:workers", name=name, settings={}, import_workers=workers)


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
def test_the_pin_is_published_under_the_judgement(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """An edit right after the start's judgement cannot hide the workers the run is about to start.

    PR# 1715 - tap (Codex and Grok): the judgement used to release its claim before the run's
    pinned revision was written. In that window every other start counted this run at its
    configuration as it stood, so a configuration edited down then let another run in beside
    workers this one was about to start. The edit is made here at the first thing the start does
    after the judgement, and the run must already be counted at what it pinned.
    """
    from tap_cares import run_record
    from tap_cares.services import update_run_configuration

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("four", 4)
    counted: list[Any] = []
    real = run_record.code_identity

    from tap_auth.actors import acting_as
    from tap_grid.caller_context import get_caller_context

    operator = cast("Any", get_caller_context()).user

    def edited_then_counted(*args: Any, **kwargs: Any) -> Any:
        # The start runs as the collector's program actor; the edit is an operator's.
        with acting_as(operator):
            update_run_configuration(config.entity_id, import_workers=2)
        counted.append(run_record.held_import_workers())
        return real(*args, **kwargs)

    monkeypatch.setattr(run_record, "code_identity", edited_then_counted)
    job = run_collection(collector, run_configuration=config)
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)
    assert counted, "the start reached the step after the judgement"
    assert all(held == [(job.entity_id, 4)] for held in counted), (
        f"counted at the four it pinned, not the two its configuration now says: {counted}"
    )


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_database_below_the_budget_admits_no_worker(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """The total raises the connection budget; a database that was not given it is said so (Q185a)."""
    from tap_cares import parallel_import
    from tap_cares.exceptions import ParallelImportRefused

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    budget = serving.connection_budget()
    monkeypatch.setattr(serving, "database_max_connections", lambda: budget - 1)
    two, one = _configuration("two", 2), _configuration("one", 1)

    refused = run_collection(collector, run_configuration=two)
    assert (refused.status, refused.refusal_reason) == ("failed", "import_workers_refused")
    assert f"max_connections = {budget - 1}" in report_summary(refused) and str(budget) in report_summary(refused)
    with pytest.raises(ParallelImportRefused, match="max_connections"):
        parallel_import.refuse_unadmitted_workers(2)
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


@pytest.mark.parametrize("workers", [0, -1, 1, True, "2", 2.0, None])
def test_a_count_that_is_not_a_count_of_workers_is_refused_by_name(
    workers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never handed to the executor, which would raise a ValueError of its own mid-run (PR# 1715 - tap, Grok)."""
    from tap_cares import parallel_import
    from tap_cares.exceptions import ParallelImportRefused

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    with pytest.raises(ParallelImportRefused, match="not a count of workers"):
        parallel_import.refuse_unadmitted_workers(workers)


def _asking(workers: int, job: Any) -> Any:
    """A run's context as core builds it, asking for ``workers`` as the run ``job``.

    ``job`` is the id of the run the context is built with (a handle on it, as the runner holds),
    or None for a context that is no run, which is what ``run=None`` states.
    """
    from tap_cares.run_context import CollectionContext
    from tap_cares.run_lifecycle import RunHandle
    from tap_cares.tests.fakes import fake_config

    return CollectionContext(
        fake_config(),
        collector_class=Workers,
        registry_key=f"{SCOPE}:workers",
        # A handle by id, not `attach_run`: these stage runs that have ended or never existed too.
        run=RunHandle(CollectionJob, uuid.UUID(str(job))) if job is not None else None,
        import_workers=workers,
    )


@pytest.fixture
def pool_started(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record a pool the call was allowed to start, in place of starting worker processes."""
    from tap_cares import parallel_import

    started: list[int] = []

    def record(_context: Any, _documents: Any, *, workers: int, **_: Any) -> Any:
        started.append(workers)
        return parallel_import.GriftBatchOutcomes([])

    monkeypatch.setattr(parallel_import, "_pooled", record)
    return started


def _pin(job_id: uuid.UUID, config_id: uuid.UUID) -> None:
    """Pin the run to its configuration's revision as it stands now, as a run's start does."""
    from tap_cares.models import RunConfiguration

    revision = RunConfiguration.history.model.objects.filter(entity_id=config_id).order_by("-history_id").first()
    assert revision is not None
    cast("Any", CollectionJob).all_objects.filter(entity_id=job_id).update(
        run_configuration_history_id=revision.history_id
    )


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_runs_context_names_the_job_admission_counted(collector: Collector, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real path: the context core builds for a run carries that run's job (PR# 1715 - tap, Grok)."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    job = run_collection(collector, run_configuration=_configuration("two", 2))
    assert (job.status, job.refusal_reason) == ("complete", ""), report_summary(job)
    assert Workers.jobs == [job.entity_id]


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_pool_starts_with_the_count_admission_took(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, pool_started: list[int]
) -> None:
    """Through the call: the context's count is its run's pinned one and fits beside the others."""
    from tap_cares.exceptions import ParallelImportRefused

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    mine = _live_run(_configuration("two", 2).entity_id)
    _asking(2, mine).submit_grift_batches([], on_rejection="abort")
    assert pool_started == [2]
    with pytest.raises(ParallelImportRefused, match="admission counted 2"):
        _asking(4, mine).submit_grift_batches([], on_rejection="abort")
    _live_run(_configuration("three", 3).entity_id)
    with pytest.raises(ParallelImportRefused, match="other live runs hold 3"):
        _asking(2, mine).submit_grift_batches([], on_rejection="abort")
    assert pool_started == [2], "a refused call starts no pool"


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_run_admitted_with_one_worker_cannot_start_two(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, pool_started: list[int]
) -> None:
    """Pinned to one worker, then its configuration is edited to two: the run has no workers held (Codex)."""
    from tap_cares.exceptions import ParallelImportRefused
    from tap_cares.services import update_run_configuration

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("one", 1)
    mine = _live_run(config.entity_id)
    _pin(mine, config.entity_id)
    update_run_configuration(config.entity_id, import_workers=2)

    with pytest.raises(ParallelImportRefused, match="admission holds none for it"):
        _asking(2, mine).submit_grift_batches([], on_rejection="abort")
    assert pool_started == []


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_context_whose_run_is_not_live_starts_no_pool_and_one_that_is_no_run_is_judged_by_the_instance(
    collector: Collector, monkeypatch: pytest.MonkeyPatch, pool_started: list[int]
) -> None:
    from tap_cares.exceptions import ParallelImportRefused

    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")
    config = _configuration("two", 2)
    closed = run_collection(collector, run_configuration=config)
    assert closed.status == "complete", report_summary(closed)

    with pytest.raises(ParallelImportRefused, match="admission holds none for it"):
        _asking(2, closed.entity_id).submit_grift_batches([], on_rejection="abort")  # a run that has ended
    with pytest.raises(ParallelImportRefused, match="admission holds none for it"):
        _asking(2, uuid.uuid4()).submit_grift_batches([], on_rejection="abort")  # a job the grid does not hold
    assert pool_started == []

    # A context that is no run was built with `run=None`, which every caller states (the keyword
    # has no default). It gets the instance's checks and no run's count.
    _asking(2, None).submit_grift_batches([], on_rejection="abort")
    assert pool_started == [2]
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "1")
    with pytest.raises(ParallelImportRefused, match="more than this instance"):
        _asking(2, None).submit_grift_batches([], on_rejection="abort")
