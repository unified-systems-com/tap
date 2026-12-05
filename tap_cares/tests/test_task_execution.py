"""Tests for the Django Tasks-backed collector execution runtime.

Covers req-tap-cares-collector-task-execution and the lifecycle-update ACIDs
on the CollectionJob (req-tap-cares-collector-job-lifecycle-2, -3, -4) that
land with the runtime.

Uses Django's ImmediateBackend (configured in tap/settings.py), so enqueue()
runs the task synchronously and the CollectionJob has its terminal state by
the time run_collection returns.
"""

from __future__ import annotations

from typing import Any

import pytest

from tap_cares.models import CollectionJob, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.runs import RunStatus
from tap_cares.services import run_collection
from tap_cares.tests.fakes import (
    BoomCollector,
    HappyCollector,
    NotConfigurable,
    fake_config,
    report_summary,
    seed_test_configurations,
)


@pytest.fixture(autouse=True)
def reset_happy_runs():
    HappyCollector.runs.clear()
    yield
    HappyCollector.runs.clear()


def _register_and_fetch(key: str, cls, scope: str, *, name: str = "Test Collector") -> Collector:
    """Register a collector and fetch the resulting on-grid Collector node.

    Replaces the v0-pre-refactor pattern of `Collector.objects.create(...)` —
    `register_collector` now performs the on-grid upsert as part of the
    dual-existence registration. Tests fetch the resulting node by its
    canonical `collector_registry` value.
    """
    register_collector(
        key=key,
        cls=cls,
        scope=scope,
        name=name,
        description="Fixture collector for tap_cares.tests.test_task_execution.",
    )
    # register_collector is read-only at runtime (ready-readonly); the on-grid node
    # is materialized by the boot reconcile step, so tests trigger it explicitly.
    reconcile_collector_nodes()
    seed_test_configurations()
    return Collector.objects.get(collector_registry=f"{scope}:{key}")


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestHappyPath:
    def test_run_succeeds_marks_job_successful(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE
        assert job.started_at is not None
        assert job.finished_at is not None
        # HappyCollector does not set self.summary, so the task body writes
        # an empty string on success.
        assert report_summary(job) == ""

    @pytest.mark.spec("req-tap-cares-run-collection-job-1")
    def test_created_as_its_own_owner_and_closed_by_its_run(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.owner_job_id == job.entity_id
        assert (job.status, job.closed_by, job.failure_kind) == (RunStatus.COMPLETE, "run", "")
        assert job.task_started_at is not None and job.started_at is not None
        assert job.started_at <= job.task_started_at

    def test_run_receives_correct_config(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        assert HappyCollector.runs == [str(job.entity_id)]

    def test_has_job_edge_created(self, isolate_collector_registry):
        from tap_grid.models import Edge

        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)

        edges = Edge.objects.filter(
            from_entity=col.entity,
            to_entity=job.entity,
            edge_type="HAS_COLLECTION_JOB",
        )
        assert edges.count() == 1


# ---------------------------------------------------------------------------
# Failure path
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestFailurePath:
    """The Django immediate backend captures task exceptions on the TaskResult
    instead of re-raising to the caller (see
    django/tasks/backends/immediate.py). `run_collection` therefore returns
    normally even when the underlying collector raises; the failure surfaces
    via CollectionJob.status and summary."""

    def test_run_raises_marks_job_failed(self, isolate_collector_registry):
        col = _register_and_fetch("boom", BoomCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.FAILED
        # BoomCollector raises without calling record_error or setting
        # self.summary, so the task body falls back to the exception message.
        assert "boom from BoomCollector" in report_summary(job)
        assert (job.closed_by, job.failure_kind) == ("run", "error")
        assert "boom from BoomCollector" in job.failure
        assert job.finished_at is not None

    @pytest.mark.spec("req-tap-cares-run-report-10")
    def test_unregistered_collector_marks_job_failed(self, isolate_collector_registry, monkeypatch):
        # Special case: a Collector node whose runner is NOT registered (the
        # "uninstalled-plugin" scenario). Under the phase-1 gate this now
        # fails via the self-test service entry point (RUNNER_UNAVAILABLE),
        # not via a phase-2 get_collector raise — so the operator gets a
        # readiness reason, not a stack-trace class name. The plugin was installed when its seed
        # gave the collector its configuration, and is gone by the time the worker runs it.
        from tap_cares.registry import collector_registry

        col = _register_and_fetch("never-registered", HappyCollector, scope="tap_cares.tests.fakes")
        scope, key = col.collector_registry.split(":", 1)
        import tap_cares.tasks as tasks

        # The class is resolved at the task's start, which `_start_collection_job` does.
        start = tasks._start_collection_job

        def stale_worker(*args: Any, **kwargs: Any) -> Any:
            del collector_registry._data[scope][key]  # the worker never loaded this plugin
            return start(*args, **kwargs)

        monkeypatch.setattr(tasks, "_start_collection_job", stale_worker)
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.FAILED
        # An unloadable class is `misconfigured`, a core-only ending (req-tap-cares-run-report-10).
        assert (job.conclusion, job.conclusion_reason, job.failure_kind) == ("failed", "misconfigured", "misconfigured")
        assert job.report["scopes_declared"] == "core"
        # Phase-1 standard failure mode: summary is the self-test summary —
        # now loud + self-diagnosing (names the likely stale-supervisor cause
        # and the one-line fix) rather than a bare "not registered". Assert
        # the actionable behavior, not the exact prose.
        assert "not registered" in report_summary(job)
        assert "scripts/dc restart web" in report_summary(job)
        assert "req-tap-cares-task-backend-deployment-3" in report_summary(job)
        # The structured readiness result is persisted on the job.
        assert job.self_test["status"] == "error"
        assert job.self_test["runnable"] is False
        assert job.self_test["checks"][0]["code"] == "RUNNER_UNAVAILABLE"
        assert job.self_test["checked_at"]

    def test_summary_capped_at_2048(self, isolate_collector_registry):
        from tap_cares.collectors import CollectorBase

        class LongBoom(NotConfigurable, CollectorBase):
            def run(self, ctx: Any) -> None:
                ctx.report.declare_no_scopes()
                raise RuntimeError("X" * 5000)

        col = _register_and_fetch("long", LongBoom, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.FAILED
        assert len(report_summary(job)) <= 2048


# ---------------------------------------------------------------------------
# task_result_id propagation
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestTaskResultIdPropagation:
    def test_task_result_id_populated(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        assert job.task_result_id != ""
        assert len(job.task_result_id) <= 128


# ---------------------------------------------------------------------------
# Lifecycle timestamps
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestLifecycleTimestamps:
    def test_enqueued_at_set_before_task(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        assert job.enqueued_at is not None

    def test_started_at_before_finished_at(self, isolate_collector_registry):
        col = _register_and_fetch("happy", HappyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.started_at is not None and job.finished_at is not None
        assert job.started_at <= job.finished_at


# ---------------------------------------------------------------------------
# JSON-safe task args (req-tap-cares-collector-task-execution-3)
# ---------------------------------------------------------------------------


class TestTaskInputContract:
    def test_collector_config_round_trips_through_json(self):
        """The two ids plus the run configuration read at start (req-tap-cares-runconfig-delivery-1)."""
        import json

        from tap_cares.collectors import CollectorConfig

        cfg = fake_config()
        assert CollectorConfig.from_dict(json.loads(json.dumps(cfg.to_dict()))) == cfg


# ---------------------------------------------------------------------------
# Phase-1 self-test gate — req-tap-cares-collector-self-test-{10,16}
# ---------------------------------------------------------------------------


from tap_cares.collectors import CollectorBase  # noqa: E402
from tap_cares.collectors.readiness import (  # noqa: E402
    CollectorReadinessStatus,
    CollectorSelfTestResult,
    check_fail,
)
from tap_cares.models import CollectionJobRunMode  # noqa: E402


class _RunCountingCollector(NotConfigurable, CollectorBase):
    """Tracks whether run() was invoked, to prove phase gating."""

    run_calls: list[str] = []

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        type(self).run_calls.append(str(self.config.collection_job_entity_id))


class HappySelfTestCollector(_RunCountingCollector):
    """Default self_test (ready); run() succeeds."""


class NotReadyCollector(_RunCountingCollector):
    """A collector whose self-test reports a non-runnable status."""

    @classmethod
    def self_test(cls, config: Any) -> CollectorSelfTestResult:
        return CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "FAKE_MISCONFIGURED",
                    "Fake collector is deliberately misconfigured for this test.",
                    readiness_status=CollectorReadinessStatus.MISCONFIGURED,
                )
            ],
            summary="Fake collector is misconfigured.",
        )


@pytest.fixture(autouse=True)
def _reset_run_counter():
    _RunCountingCollector.run_calls.clear()
    yield
    _RunCountingCollector.run_calls.clear()


@pytest.mark.django_db(transaction=True)
class TestPhaseOneGate:
    def test_full_run_persists_self_test(self, isolate_collector_registry):
        col = _register_and_fetch("happy-st", HappySelfTestCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE
        assert job.run_mode == CollectionJobRunMode.FULL
        # Phase-1 self_test rides on the successful terminal patch.
        assert job.self_test["status"] == "ready"
        assert job.self_test["runnable"] is True
        assert job.self_test["checked_at"]
        assert job.self_test["checks"][0]["code"] == "RUNNER_REGISTERED"
        assert _RunCountingCollector.run_calls == [str(job.entity_id)]

    def test_self_test_only_passes_without_collecting(self, isolate_collector_registry):
        col = _register_and_fetch("happy-sto", HappySelfTestCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col, run_mode=CollectionJobRunMode.SELF_TEST_ONLY)
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE
        assert job.run_mode == CollectionJobRunMode.SELF_TEST_ONLY
        assert report_summary(job) == "Self-test passed; no collection performed."
        assert job.self_test["status"] == "ready"
        # run() must NOT have been called — phase 1 only.
        assert _RunCountingCollector.run_calls == []

    @pytest.mark.spec("req-tap-cares-run-report-10")
    def test_non_runnable_self_test_fails_before_phase_two(self, isolate_collector_registry):
        col = _register_and_fetch("not-ready", NotReadyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col)
        job.refresh_from_db()
        assert job.status == RunStatus.FAILED
        # A core-only ending (req-tap-cares-run-report-10): not_ready, with the readiness scope.
        assert (job.conclusion, job.conclusion_reason, job.failure_kind) == ("failed", "not_ready", "not_ready")
        assert job.report["scopes_declared"] == "core"
        assert job.report["scopes"][0]["reason"] == "not_ready"
        # Standard failure mode: summary is the self-test summary.
        assert report_summary(job) == "Fake collector is misconfigured."
        assert job.self_test["status"] == "misconfigured"
        assert job.self_test["runnable"] is False
        assert job.self_test["checks"][0]["code"] == "FAKE_MISCONFIGURED"
        # No phase-2 work, no partial collection.
        assert _RunCountingCollector.run_calls == []

    def test_self_test_only_still_fails_when_not_runnable(self, isolate_collector_registry):
        col = _register_and_fetch("not-ready-sto", NotReadyCollector, scope="tap_cares.tests.fakes")
        job = run_collection(col, run_mode=CollectionJobRunMode.SELF_TEST_ONLY)
        job.refresh_from_db()
        # A self_test_only job that is not runnable still fails — the run mode
        # only changes what happens on a *passing* phase 1.
        assert job.status == RunStatus.FAILED
        assert job.self_test["runnable"] is False
        assert _RunCountingCollector.run_calls == []


# ---------------------------------------------------------------------------
# Transactional integrity — req-tap-cares-task-backend-transactional-integrity
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestTransactionalIntegrity:
    """The job and its task commit together or not at all (req-tap-cares-task-backend-transactional-integrity-1,
    req-tap-cares-runconfig-concurrency-11).

    `run_collection` enqueues inside the transaction that creates the job, so an outer
    transaction that rolls back takes the job (and, on Steady Queue, its task row) with it, and one
    that commits keeps both. Under `ImmediateBackend` the collector runs inline at `.enqueue()`, so
    its run is visible inside the block; what this guards is that nothing outlives a rollback.
    """

    def test_a_rolled_back_caller_leaves_no_job(self, isolate_collector_registry):
        from django.db import transaction

        col = _register_and_fetch("happy-txn", HappyCollector, scope="tap_cares.tests.fakes")

        class _Rollback(Exception):
            pass

        with pytest.raises(_Rollback), transaction.atomic():
            job = run_collection(col)
            assert CollectionJob.objects.filter(entity_id=job.entity_id).exists()
            raise _Rollback

        assert not CollectionJob.objects.filter(entity_id=job.entity_id).exists()

    def test_a_committed_caller_keeps_the_job_and_its_run(self, isolate_collector_registry):
        from django.db import transaction

        col = _register_and_fetch("happy-txn2", HappyCollector, scope="tap_cares.tests.fakes")
        with transaction.atomic():
            job = run_collection(col)
        job.refresh_from_db()
        assert HappyCollector.runs == [str(job.entity_id)]
        assert job.status == RunStatus.COMPLETE
        assert job.started_at is not None and job.finished_at is not None


# ---------------------------------------------------------------------------
# A collector's credential in its own exception (req-tap-cares-secrets-masker-5)
# ---------------------------------------------------------------------------

_LEAKED = "collector-tok-" + "9f8e7d6c5b4a"  # assembled: no literal credential shape in the tree


class _EchoingCollector(NotConfigurable, CollectorBase):
    """A collector whose HTTP library echoes the query-string credential into its error."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        raise RuntimeError(f"401 Client Error for url: https://api.example/v1?api_key={_LEAKED}")


class _EchoingSelfTest(NotConfigurable, CollectorBase):
    @classmethod
    def self_test(cls, config: Any) -> Any:
        raise RuntimeError(f"auth probe failed: Authorization: Bearer {_LEAKED}")

    def run(self, ctx: Any) -> None:  # pragma: no cover - phase 1 stops the run
        ctx.report.declare_no_scopes()
        raise AssertionError("not reached")


class _NotReadyEchoingEverywhere(NotConfigurable, CollectorBase):
    """A self-test that RETURNS not-ready with the credential in every free-text field (Issue# 1466 - tap)."""

    @classmethod
    def self_test(cls, config: Any) -> CollectorSelfTestResult:
        return CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "AUTH_PROBE_FAILED",
                    f"GET https://api.example/v1?api_key={_LEAKED} was refused",
                    readiness_status=CollectorReadinessStatus.MISCONFIGURED,
                    context={"request": f"Authorization: Bearer {_LEAKED}", "attempts": 2},
                )
            ],
            summary=f"probe refused for token {_LEAKED}",
            context={"probe": {"echo": [_LEAKED]}},
        )

    def run(self, ctx: Any) -> None:  # pragma: no cover - phase 1 stops the run
        ctx.report.declare_no_scopes()
        raise AssertionError("not reached")


@pytest.mark.django_db(transaction=True)
class TestCredentialEchoedInAnError:
    """C1 and C2 of the 2026-11-28 secret review: the text reached the job, the log and the queue."""

    @pytest.fixture(autouse=True)
    def _credential_loaded(self):
        from tap.secret_masker import mask_value

        mask_value(_LEAKED)  # what resolving the collector's envelope registers

    def _run_on_a_worker(self, col: Collector) -> tuple[CollectionJob, Any]:
        from steady_queue.models import FailedExecution

        from tap_cares.tests.scenario_kit import Worker, ledger_queue

        with ledger_queue() as queue:
            job = run_collection(col)
            worker = Worker("w1")
            worker.run_next(queue, "collector")
            failed = list(FailedExecution.objects.values_list("error", flat=True))
        job.refresh_from_db()
        return job, (worker, failed)

    def _assert_nowhere(self, job: CollectionJob, worker: Any, failed: list[str]) -> None:
        import json
        import traceback

        assert job.status == RunStatus.FAILED
        assert _LEAKED not in report_summary(job) and _LEAKED not in json.dumps(job.self_test, default=str)
        assert _LEAKED not in json.dumps(job.report, default=str)
        for exc in worker.errors:
            assert _LEAKED not in "".join(traceback.format_exception(exc))
        assert all(_LEAKED not in text for text in failed)

    def test_a_run_failure(self, isolate_collector_registry):
        col = _register_and_fetch("echo", _EchoingCollector, scope="tap_cares.tests.fakes")
        job, (worker, failed) = self._run_on_a_worker(col)
        self._assert_nowhere(job, worker, failed)
        assert "401 Client Error" in report_summary(job) and "***REDACTED(runtime)***" in report_summary(job)
        from tap_cares.tasks import CollectionFailed

        assert [type(e) for e in worker.errors] == [CollectionFailed]
        assert worker.errors[0].__cause__ is None and worker.errors[0].__suppress_context__

    def test_a_self_test_failure(self, isolate_collector_registry):
        col = _register_and_fetch("echo-st", _EchoingSelfTest, scope="tap_cares.tests.fakes")
        job, (worker, failed) = self._run_on_a_worker(col)
        self._assert_nowhere(job, worker, failed)
        assert job.self_test["checks"][0]["code"] == "SELF_TEST_EXCEPTION"

    def test_a_not_ready_self_test_result(self, isolate_collector_registry):
        """A self-test that returns, not raises, is masked before the job, the error and the queue
        row read it (Issue# 1466 - tap)."""
        col = _register_and_fetch("echo-st-ret", _NotReadyEchoingEverywhere, scope="tap_cares.tests.fakes")
        job, (worker, failed) = self._run_on_a_worker(col)
        assert failed, "the queue must have stored the failure, or the check below proves nothing"
        self._assert_nowhere(job, worker, failed)
        assert _LEAKED not in job.failure
        from tap_cares.exceptions import CollectorNotReadyError

        assert [type(e) for e in worker.errors] == [CollectorNotReadyError]
        check = job.self_test["checks"][0]
        assert check["code"] == "AUTH_PROBE_FAILED" and "REDACTED" in check["message"]
        assert check["context"]["attempts"] == 2  # masking touches strings only
        assert "probe refused for token" in job.self_test["summary"]


class _NotReadyEchoingSummary(NotConfigurable, CollectorBase):
    """A self-test that returns not-ready with the credential in its own summary."""

    @classmethod
    def self_test(cls, config: Any) -> CollectorSelfTestResult:
        return CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "AUTH_PROBE_FAILED",
                    "The auth probe was refused.",
                    readiness_status=CollectorReadinessStatus.MISCONFIGURED,
                )
            ],
            summary=f"probe refused for token {_LEAKED}",
        )

    def run(self, ctx: Any) -> None:  # pragma: no cover - phase 1 stops the run
        ctx.report.declare_no_scopes()
        raise AssertionError("not reached")


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-run-node-4")
def test_a_not_ready_summary_is_masked_in_the_failure(isolate_collector_registry):
    """The not-ready close stores the self-test summary as the run's `failure`; it is masked there
    as it is in the report (PR# 1459 - tap)."""
    from tap.secret_masker import mask_value

    mask_value(_LEAKED)
    col = _register_and_fetch("echo-not-ready", _NotReadyEchoingSummary, scope="tap_cares.tests.fakes")
    job = run_collection(col)
    job.refresh_from_db()
    assert (job.status, job.conclusion_reason) == (RunStatus.FAILED, "not_ready")
    assert _LEAKED not in job.failure and "REDACTED" in job.failure and "probe refused" in job.failure
    assert _LEAKED not in report_summary(job)
