"""A batch a worker process commits is counted on the run once, where it commits.

``results_written`` is the rows a run's landed batches created, updated or removed, raised
inside each batch's own transaction (req-tap-cares-run-results-written; owner ruling
2026-12-05, Q78a). With one import worker that transaction is in the run's own process. With
more it is in a worker process, which holds no handle of the run: the descriptor carries the
job's id, and the worker's import calls the run's counter with it
(req-tap-cares-collector-parallel rule 8). The run's process then folds the outcomes onto its
context and must not count them again.

Real worker processes and a real job row: the count is read from the row afterwards.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tap import serving
from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
from tap_cares.models import CollectionJob, Collector
from tap_cares.run_context import CollectionContext
from tap_cares.runs import attach_run
from tap_cares.tests.fakes import fake_config
from tap_cares.tests.test_import_worker_admission import (  # noqa: F401 - `collector` is a fixture
    SCOPE,
    Workers,
    _configuration,
    _live_run,
    collector,
)
from tap_cares.tests.test_submit_grift_batches import _doc, _panel, _rejected_doc

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def room(monkeypatch: pytest.MonkeyPatch) -> None:
    """An instance that states room for four import workers."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")


def _as_the_collector() -> Any:
    """The collector actor in a labelled batch scope, as a run's own process is bound while it runs.

    The count on the job's row is a service write beside the import's own batch; in a run it joins
    the run's lifecycle batch. Here it joins this label, in the run's process and in a worker alike.
    """
    return acting_as(get_builtin_actor(COLLECTOR), batch_name="parallel count test", batch_description="test")


@pytest.fixture
def run_with(room: None, collector: Collector) -> Iterator[Any]:  # noqa: F811 - the imported fixture
    """A live job of a configuration that declares ``workers``, and the context core would build for it."""
    made: list[CollectionContext] = []

    def build(workers: int) -> tuple[uuid.UUID, CollectionContext]:
        job = _live_run(_configuration(f"counting-{workers}-{uuid.uuid4().hex[:6]}", workers).entity_id)
        ctx = CollectionContext(
            fake_config(),
            collector_class=Workers,
            registry_key=f"{SCOPE}:workers",
            run=attach_run(CollectionJob, job),
            import_workers=workers,
        )
        made.append(ctx)
        return job, ctx

    yield build
    for ctx in made:
        ctx.close_import_pool()


def _submit(ctx: CollectionContext, documents: list[dict[str, Any]], *, on_rejection: str) -> Any:
    """The call, made as a run makes it: bound to the collector actor in a labelled batch scope."""
    with _as_the_collector():
        return ctx.submit_grift_batches(documents, on_rejection=on_rejection)


def _written(job: uuid.UUID) -> int:
    return int(CollectionJob.objects.get(entity_id=job).results_written)


def _three_documents(tag: str) -> list[dict[str, Any]]:
    """Three independent documents of two panels each: six rows in all."""
    return [_doc(_panel(f"{tag}-{d}-a"), _panel(f"{tag}-{d}-b")) for d in range(3)]


@pytest.mark.spec("req-tap-cares-collector-parallel-5")
@pytest.mark.parametrize("workers", [1, 2, 4])
def test_results_written_is_the_rows_landed_at_every_worker_count(run_with: Any, workers: int) -> None:
    job, ctx = run_with(workers)

    outcomes = _submit(ctx, _three_documents(f"count-{workers}"), on_rejection="abort")

    assert outcomes.all_landed and [o.disposition for o in outcomes] == ["committed"] * 3
    landed = sum(b.nodes_created + b.edges_created for o in outcomes for b in o.result.imported_batches)
    assert landed == 6
    assert _written(job) == 6, "each batch counted once, in the transaction that committed it"
    # The fold saw every outcome too, and accounted the batches on the context without counting.
    assert [kind for _batch, kind in ctx.produced_batches] == ["imported"] * 3


@pytest.mark.spec("req-tap-cares-collector-parallel-5")
def test_a_second_call_adds_only_what_it_lands(run_with: Any) -> None:
    """The count is raised per batch, not set per call: two calls of one run add up."""
    job, ctx = run_with(2)
    _submit(ctx, _three_documents("first-call"), on_rejection="abort")
    assert _written(job) == 6
    _submit(ctx, _three_documents("second-call"), on_rejection="abort")
    assert _written(job) == 12


@pytest.mark.spec("req-tap-cares-collector-parallel-5")
@pytest.mark.parametrize("workers", [1, 2])
def test_a_rejected_or_skipped_document_adds_nothing(run_with: Any, workers: int) -> None:
    job, ctx = run_with(workers)
    landed = _doc(_panel(f"lands-once-{workers}"))
    assert _submit(ctx, [landed], on_rejection="abort").all_landed
    assert _written(job) == 1

    # The same batch again is skipped whole, and a batch the importer rejects lands nothing.
    outcomes = _submit(ctx, [landed, _rejected_doc()], on_rejection="return")

    assert [o.disposition for o in outcomes] == ["skipped", "rejected"]
    assert _written(job) == 1


@pytest.mark.spec("req-tap-cares-collector-parallel-5")
def test_a_context_that_is_no_run_counts_on_no_job(room: None, collector: Collector) -> None:  # noqa: F811
    """``run=None`` is the declaration that there is no job: the import lands and nothing is counted."""
    bystander = _live_run(_configuration("bystander", 2).entity_id)
    ctx = CollectionContext(
        fake_config(), collector_class=Workers, registry_key=f"{SCOPE}:workers", run=None, import_workers=2
    )
    try:
        with _as_the_collector():
            assert ctx.import_descriptor().job_id is None
        assert _submit(ctx, _three_documents("no-run"), on_rejection="abort").all_landed
    finally:
        ctx.close_import_pool()
    assert _written(bystander) == 0
