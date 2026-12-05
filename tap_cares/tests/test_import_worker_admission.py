"""Admission counts a run's declared import workers (req-tap-cares-collector-parallel rule 20).

One required instance setting with no default, ``TAP_IMPORT_WORKERS_TOTAL``: the import workers
every live run may hold together (maintainer ruling, make-it-fast Q175a, 2026-12-05). A run that
would take the total past it is refused when it starts, and recorded, never queued.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap import serving
from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector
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
    assert (job.status, job.refusal_reason, job.blocked_by_job_id) == ("failed", "overlap_refused", None)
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
    assert (refused.status, refused.refusal_reason, refused.blocked_by_job_id) == ("failed", "overlap_refused", holder)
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
    assert (job.refusal_reason, job.blocked_by_job_id) == ("overlap_refused", None)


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
