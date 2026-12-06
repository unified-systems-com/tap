"""`results_written` counts the rows a run's committed batches landed (req-tap-cares-run-results-written).

Owner ruling 2026-12-05 (Q78a, Q78b; Issue# 1721 - tap): the field is the nodes and edges a run's
landed batches created plus updated, raised inside each batch's own transaction wherever the run's
results are imported, and the default recorded effect reads it. Before it, a collector's
`CollectionJob` always read 0, so an abandoned collector run that had landed rows looked
effect-free.

The documents are a page, its panels and their `USES_PANEL` edges, the shape `test_grift` imports
with hotlinks intact.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
from tap_cares import run_lifecycle
from tap_cares.collectors import CollectorBase
from tap_cares.models import ActionJob, CollectionJob, Collector, EmissionJob
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_context import CollectionContext
from tap_cares.runs import SELF, attach_run, open_run
from tap_cares.services import run_collection
from tap_cares.tests.fakes import NotConfigurable, fake_config, seed_test_configurations
from tap_grid.grift import grift_import
from tap_grid.models import Batch
from tap_grid.tests.test_grift import (
    _batch_container,
    _batch_entity_id,
    _character_node,
    _container_with_removals,
    _minimal_doc,
    _page_node,
    _panel_node,
    _remove_target,
    _uses_panel_edge,
)

SCOPE = "tap_cares.tests.test_results_written"


def _site(n_panels: int, *, description: str = "", ids: dict[str, Any] | None = None) -> dict[str, Any]:
    """A page and `n_panels` panels, each linked by a `USES_PANEL` edge: n_panels + 1 nodes, n_panels edges.

    `ids` fixes the entity ids, so a second document can name the same objects; `description`
    changes each panel's typed value, so a re-import of it is an update.
    """
    ids = ids if ids is not None else {}
    page_id = ids.setdefault("page", str(uuid.uuid4()))
    panels = ids.setdefault("panels", [str(uuid.uuid4()) for _ in range(n_panels)])
    edges = ids.setdefault("edges", [str(uuid.uuid4()) for _ in range(n_panels)])
    letters = [f"p{i}" for i in range(n_panels)]
    nodes = [_page_node(page_id, f"/rw-{page_id[:8]}", panel_ids=letters)]
    for panel_id in panels:
        panel = _panel_node(panel_id, f"rw-{panel_id[:8]}")
        panel["node"]["description"] = description
        nodes.append(panel)
    links = [
        _uses_panel_edge(edge_id, page_id, panel_id, letter)
        for letter, panel_id, edge_id in zip(letters, panels, edges, strict=True)
    ]
    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=nodes, edges=links)])


class _Collector(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:  # the context is driven directly
        raise NotImplementedError


class _Aborting(_Collector):
    def on_abort(self, run: Any) -> None:
        return None


def _actor() -> Any:
    return acting_as(get_builtin_actor(COLLECTOR), batch_name="results_written test", batch_description="test")


def _job() -> uuid.UUID:
    """A live `CollectionJob`, opened as `run_collection` opens one."""
    with _actor():
        return open_run(CollectionJob, owner_job_id=SELF, name="job", description="results_written").run_id


def _context(job: uuid.UUID | None, *, workers: int | None = None) -> CollectionContext:
    cls = type("_Parallel", (_Collector,), {"PARALLEL_IMPORT": True}) if workers else _Collector
    run = attach_run(CollectionJob, job) if job is not None else None
    return CollectionContext(fake_config(), collector_class=cls, registry_key="", run=run, import_workers=workers)


def _written(job: uuid.UUID) -> int:
    return int(CollectionJob.objects.get(entity_id=job).results_written)


@pytest.mark.django_db
class TestTheCount:
    @pytest.mark.spec("req-tap-cares-run-results-written-1")
    def test_a_run_that_creates_n_nodes_and_m_edges_counts_n_plus_m(self) -> None:
        job = _job()
        with _actor():
            result = _context(job).submit_grift(_site(3))  # 4 nodes, 3 edges
        assert result.success, result.errors
        (batch,) = result.imported_batches
        assert (batch.nodes_created, batch.edges_created, batch.nodes_updated, batch.edges_updated) == (4, 3, 0, 0)
        assert _written(job) == 7

    @pytest.mark.spec("req-tap-cares-run-results-written-2")
    def test_an_updates_only_run_counts_its_updates_and_has_an_effect(self) -> None:
        ids: dict[str, Any] = {}
        with _actor():
            assert grift_import(_site(2, ids=ids)).success  # the rows exist before the run
            job = _job()
            result = _context(job).submit_grift(_site(2, ids=ids, description="revised"))
        assert result.success, result.errors
        (batch,) = result.imported_batches
        # The two panels changed; the page and both edges were re-observed unchanged.
        assert (batch.nodes_created, batch.nodes_updated, batch.edges_created, batch.edges_updated) == (0, 2, 0, 0)
        assert _written(job) == 2
        assert CollectionJob.objects.get(entity_id=job).recorded_effects() is True

    @pytest.mark.spec("req-tap-cares-run-results-written-3")
    def test_an_unchanged_reimport_adds_nothing(self) -> None:
        ids: dict[str, Any] = {}
        with _actor():
            first = _site(2, ids=ids)
            assert grift_import(first).success
            job = _job()
            ctx = _context(job)
            again = ctx.submit_grift(_site(2, ids=ids))  # a new batch, every row the same
            skipped = ctx.submit_grift(first)  # the same batch again: skipped whole
        assert again.success and again.imported_batches[0].rows_written == 0
        assert skipped.skipped_batches and not skipped.imported_batches
        assert _written(job) == 0
        assert CollectionJob.objects.get(entity_id=job).recorded_effects() is False

    @pytest.mark.spec("req-tap-cares-run-results-written-4")
    def test_a_rejected_batch_adds_nothing(self) -> None:
        document = _site(1)
        twin = document["batches"][0]["nodes"][1]
        document["batches"][0]["nodes"].append({**twin, "node": {**twin["node"], "slug": "twin"}})
        job = _job()
        with _actor():
            result = _context(job).submit_grift(document, on_rejection="return")
        assert result.errors and not any(b.landed for b in result.imported_batches)
        assert _written(job) == 0

    @pytest.mark.spec("req-tap-cares-run-results-written-5")
    def test_a_bare_context_counts_nothing_and_writes_its_batch(self) -> None:
        with _actor():
            result = _context(None).submit_grift(_site(1))
        assert result.success and result.imported_batches[0].rows_written == 3


def _deleting(node_ids: list[str]) -> dict[str, Any]:
    """A removals-only document: it deletes `node_ids` and writes nothing else."""
    deletes = {
        "on_missing": "error",
        "on_tombstoned": "ignore",
        "edges": [],
        "nodes": [_remove_target(nid, "grid_fixtures__constrained_source", "gone") for nid in node_ids],
    }
    return _minimal_doc([_container_with_removals(_batch_entity_id(), deletes=deletes)])


@pytest.mark.django_db
class TestRemovals:
    @pytest.mark.spec("req-tap-cares-run-results-written-7")
    def test_a_removals_only_run_counts_its_removals_and_has_an_effect(self) -> None:
        ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        with _actor():
            seed = [_character_node(ids[0], name="Merry"), _character_node(ids[1], name="Pippin")]
            assert grift_import(_minimal_doc([_batch_container(_batch_entity_id(), nodes=seed)])).success
            job = _job()
            result = _context(job).submit_grift(_deleting(ids))
        assert result.success, result.errors
        (batch,) = result.imported_batches
        assert (batch.nodes_deleted, batch.rows_removed, batch.rows_written) == (2, 2, 2)
        assert _written(job) == 2
        assert CollectionJob.objects.get(entity_id=job).recorded_effects() is True

    @pytest.mark.spec("req-tap-cares-run-results-written-7")
    def test_a_removal_of_a_target_already_gone_adds_nothing(self) -> None:
        nid = str(uuid.uuid4())
        with _actor():
            seed = [_character_node(nid, name="Bill")]
            assert grift_import(_minimal_doc([_batch_container(_batch_entity_id(), nodes=seed)])).success
            assert grift_import(_deleting([nid])).success  # tombstoned before the run
            job = _job()
            result = _context(job).submit_grift(_deleting([nid]))  # on_tombstoned: ignore
        assert result.success, result.errors
        assert result.imported_batches[0].rows_removed == 0
        assert _written(job) == 0
        assert CollectionJob.objects.get(entity_id=job).recorded_effects() is False


@pytest.mark.django_db
class TestEveryImportPathOnce:
    @pytest.mark.spec("req-tap-cares-run-results-written-5")
    def test_a_parallel_phase_counts_each_committed_batch_once(self) -> None:
        job = _job()
        documents = [_site(1), _site(2), _site(1)]  # 3 + 5 + 3 rows
        with _actor():
            outcomes = _context(job, workers=1).submit_grift_batches(documents, on_rejection="abort")
        assert [o.disposition for o in outcomes] == ["committed"] * 3
        assert _written(job) == 11

    @pytest.mark.spec("req-tap-cares-run-results-written-5")
    def test_a_parallel_phase_counts_neither_a_skipped_nor_a_rejected_document(self) -> None:
        job = _job()
        seen = _site(1)
        with _actor():
            assert grift_import(seen).success
            rejected = _site(1)
            twin = rejected["batches"][0]["nodes"][1]
            rejected["batches"][0]["nodes"].append({**twin, "node": {**twin["node"], "slug": "twin"}})
            outcomes = _context(job, workers=1).submit_grift_batches([seen, rejected, _site(2)], on_rejection="return")
        assert [o.disposition for o in outcomes] == ["skipped", "rejected", "committed"]
        assert _written(job) == 5

    @pytest.mark.spec("req-tap-cares-run-results-written-5")
    def test_the_count_is_written_inside_the_batch_so_a_failed_count_rolls_the_batch_back(self) -> None:
        """The counter runs in the batch's own transaction: if it cannot write, the batch does not land."""
        job = _job()
        document = _site(1)
        batch_id = document["batches"][0]["batch_entity"]["entity_id"]
        ctx = _context(job)
        ctx._run = run_lifecycle.RunHandle(CollectionJob, uuid.uuid4())  # a run with no row: counting it fails
        with _actor():
            result = ctx.submit_grift(document, on_rejection="return")
        assert result.errors and not result.imported_batches[0].landed
        assert not Batch.all_objects.filter(entity_id=batch_id).exists()
        assert _written(job) == 0


@pytest.fixture
def aborting_job(isolate_collector_registry: Any) -> Iterator[uuid.UUID]:
    """A live `CollectionJob` of a collector that overrides `on_abort`, linked as `run_collection` links it."""
    from tap_grid.services import _create_edge_internal

    register_collector(key="aborting", cls=_Aborting, scope=SCOPE, name="aborting", description="results_written")
    reconcile_collector_nodes()
    collector = Collector.objects.get(collector_registry=f"{SCOPE}:aborting")
    job = _job()
    with _actor():
        _create_edge_internal(
            from_entity=collector.entity,
            to_entity=CollectionJob.objects.get(entity_id=job).entity,
            edge_type="HAS_COLLECTION_JOB",
        )
    yield job


@pytest.mark.django_db
class TestAnAbandonedCollectorRun:
    @pytest.mark.spec("req-tap-cares-run-results-written-4")
    def test_an_abandoned_run_with_committed_batches_has_recorded_effects(self, aborting_job: uuid.UUID) -> None:
        with _actor():
            assert _context(aborting_job).submit_grift(_site(1)).success
        assert run_lifecycle.abandon(CollectionJob, aborting_job, "abandoned", "test: the worker died") is True
        row = CollectionJob.objects.get(entity_id=aborting_job)
        assert (row.status, row.results_written) == ("abandoned", 3)
        assert row.recorded_effects() is True
        assert row.cleanup_status == "pending", "the mop-up sees the effect and queues the collector's clean-up"

    @pytest.mark.spec("req-tap-cares-run-results-written-4")
    def test_an_abandoned_run_that_landed_nothing_has_no_effect(self, aborting_job: uuid.UUID) -> None:
        assert run_lifecycle.abandon(CollectionJob, aborting_job, "abandoned", "test: the worker died") is True
        row = CollectionJob.objects.get(entity_id=aborting_job)
        assert (row.results_written, row.recorded_effects(), row.cleanup_status) == (0, False, "")


class _SiteCollector(NotConfigurable, CollectorBase):
    """Imports a page with two panels and their edges through its context: 3 nodes, 2 edges."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.submit_grift(_site(2))


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-run-results-written-1")
def test_the_runner_counts_a_collector_run_end_to_end(isolate_collector_registry: Any) -> None:
    """Through `run_collection`, as every collector runs: the job the runner opened is the one counted."""
    register_collector(key="site", cls=_SiteCollector, scope=SCOPE, name="site", description="results_written")
    reconcile_collector_nodes()
    seed_test_configurations()
    job = run_collection(Collector.objects.get(collector_registry=f"{SCOPE}:site"))
    job.refresh_from_db()
    assert (job.status, job.results_written) == ("complete", 5), job.failure


@pytest.mark.spec("req-tap-cares-run-results-written-6")
def test_emitter_and_action_runs_keep_their_own_effect() -> None:
    """Rows written are not an emitter's or an action's effect: each keeps its own record."""
    assert EmissionJob(name="e", results_written=5, sends=[]).recorded_effects() is False
    assert EmissionJob(name="e", results_written=0, sends=[{"proceeded": True}]).recorded_effects() is True
    assert ActionJob(name="a", results_written=5).recorded_effects() is False
    assert ActionJob(name="a", results_written=0, effects_recorded=1).recorded_effects() is True
