"""The write matrix, area B, the scenarios that are built (Issue# 1588 - tap).

``tap_cares/write_matrix/parallel_import.matrix.toml`` states each situation of
``ctx.submit_grift_batches`` as data: what happens to each document, and what the call must give
(req-tap-cares-collector-parallel). A scenario with no ``pending`` is run here, for real, through
the context and the importer. The ones still waiting are held by ``test_write_matrix_pending.py``.

Each document is built from its ``fate``: one that commits is a fresh single-batch document, one
that is rejected carries two nodes under one id, and one already present was imported before the
call. A document marked ``never_taken`` must never be drawn from the iterable, and one marked
``never_dispatched`` is drawn and never sent to a worker.

A scenario with more than one worker runs on real worker processes, so it commits for real
(``transaction=True``): a worker is another process on its own connection and cannot see a test
transaction's rows. The scenario that is refused at admission starts a real run.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import Future, wait
from pathlib import Path
from typing import Any, cast

import pytest

import tap_cares
from tap import serving
from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused
from tap_cares.parallel_import import IMPORT_OUTSIDE_A_RUN, GriftBatchOutcomes
from tap_cares.run_context import CollectionContext
from tap_cares.tests.fakes import fake_config
from tap_cares.tests.test_submit_grift_batches import _doc, _in_grid, _panel, _Parallel, _rejected_doc
from tap_grid.models import Batch, Entity
from tap_grid.write_matrix.loader import Scenario, load_corpus

CORPUS = load_corpus(Path(tap_cares.__file__).resolve().parent / "write_matrix")
BUILT = [s for s in CORPUS if s.family == "parallel_import" and s.pending is None]
#: The fates this runner can stage. A scenario that needs another is not built yet.
STAGED = {"commits", "rejected", "already_present", "never_taken", "never_dispatched"}
ITERABLES = ("list", "generator", "synchronised_generator")
RAISES = {"GriftRejectedError": GriftRejectedError, "refused": ParallelImportRefused}
#: The instance's total of import workers while a scenario runs: room for the largest call here.
ROOM = 4

pytestmark = pytest.mark.django_db


def _workers(scenario: Scenario) -> int:
    return int(scenario.raw["call"].get("workers") or 1)


def _at_admission(scenario: Scenario) -> bool:
    """Whether the scenario is a run refused when it starts, not a call."""
    return "admission" in scenario.must_hold


def _params() -> list[Any]:
    # A worker process cannot see an uncommitted row, and a real run commits as it goes.
    return [
        pytest.param(
            s,
            id=f"{s.id} {s.name}",
            marks=[pytest.mark.django_db(transaction=True)] if _workers(s) > 1 or _at_admission(s) else [],
        )
        for s in BUILT
    ]


def test_the_built_scenarios_are_ones_this_runner_can_stage() -> None:
    assert BUILT, "no parallel-import scenario is built; the runner would prove nothing"
    for scenario in BUILT:
        fates = {d["fate"] for d in scenario.raw["call"]["documents"]}
        assert fates <= STAGED, f"{scenario.id} needs {sorted(fates - STAGED)}, which this runner cannot stage"
        assert scenario.raw["call"].get("iterable", "list") in ITERABLES, scenario.id


def _context(workers: int | None, config: Any = None) -> CollectionContext:
    return CollectionContext(
        config or fake_config(),
        collector_class=_Parallel,
        registry_key="",
        run=None,
        import_workers=workers,
        # The matrix stages the call, not a queued run: there is no job for admission to have counted.
        import_job=IMPORT_OUTSIDE_A_RUN,
    )


def _stamps(documents: Any) -> list[Any]:
    """The metadata core stamped on each document's batch, in the order given."""
    ids = [str(d["batches"][0]["batch_entity"]["entity_id"]) for d in documents]
    stored = dict(cast("Any", Batch).all_objects.filter(entity_id__in=ids).values_list("entity_id", "metadata"))
    return [stored[uuid.UUID(i)] for i in ids]


def _stage(scenario: Scenario, tag: str = "") -> list[tuple[str, dict[str, Any]]]:
    """Each document of the call with its fate, built so the importer will give it that fate."""
    staged: list[tuple[str, dict[str, Any]]] = []
    shared: dict[str, str] = {}
    for position, written in enumerate(scenario.raw["call"]["documents"]):
        fate = written["fate"]
        if fate == "rejected":
            document = _rejected_doc()
        elif "writes" in written:
            # Two documents of one call that write the same object: the same entity id in both,
            # against rule 1's declaration. Every other object is the document's own.
            nodes = []
            for name in written["writes"]:
                slug = f"{scenario.id}{tag}-{name}"
                own = name != "shared"
                if not own and name not in shared:
                    # The shared object is in the grid before the call, so both documents change
                    # it. Two documents that create one object at the same moment are another
                    # matter: one of them is rejected on the duplicate, until the insert-only
                    # create exists (Issue# 1071 - tap, a prerequisite the spec names).
                    shared[name] = str(uuid.uuid7())
                    seeded = _doc(_panel(f"{slug}-before-the-call", shared[name]))
                    assert _context(1).submit_grift(seeded).counts.batches_imported == 1
                entity_id = str(uuid.uuid7()) if own else shared[name]
                nodes.append(_panel(slug if own else f"{slug}-by-{written['batch']}", entity_id))
            document = _doc(*nodes)
        else:
            document = _doc(_panel(f"{scenario.id}{tag}-{position}"))
        if fate == "already_present":
            assert _context(1).submit_grift(document).counts.batches_imported == 1
        staged.append((fate, document))
    return staged


class _Counted(list[Any]):
    """A list that counts how many of its documents core has drawn."""

    drawn = 0

    def __iter__(self) -> Iterator[Any]:
        for document in list.__iter__(self):
            self.drawn += 1
            yield document


def _left(ctx: CollectionContext, outcomes: GriftBatchOutcomes | None, staged: list[tuple[str, dict[str, Any]]]) -> Any:
    """What a call left that must not depend on the worker count (rule 4)."""
    return {
        "outcomes": [o.disposition for o in outcomes or ()],
        "stopped": (outcomes.stopped_early, outcomes.stop_reason) if outcomes is not None else None,
        "produced": [disposition for _batch, disposition in ctx.produced_batches],
        "report": [
            (level, entry["message_code"]) for level in ("error", "warn", "info") for entry in ctx.report.entries(level)
        ],
        "stamps": _stamps(d for fate, d in staged if fate in ("commits", "already_present")),
        "written_as": [
            list(cast("Any", Batch).all_objects.filter(entity_id=_id(d)).values_list("actor_id", "write_identity"))
            for fate, d in staged
            if fate == "commits"
        ],
    }


def _id(document: dict[str, Any]) -> str:
    return str(document["batches"][0]["batch_entity"]["entity_id"])


def _run(scenario: Scenario, workers: int, config: Any, tag: str = "") -> Any:
    """Stage the scenario's documents and make its call at ``workers``; what happened, for the asserts."""
    call = scenario.raw["call"]
    staged = _stage(scenario, tag)
    kind = call.get("iterable", "list")
    ctx = _context(workers, config)
    # Where each import ran, for inline mode; and every future a pool was handed, for a generator
    # that must wait on one.
    ran_in: list[tuple[int, int]] = []
    futures: list[Future[Any]] = []
    real_import, real_pool = ctx.import_grift, ctx.import_pool

    def recording_import(document: Any, *, dangling_edge_mode: str) -> Any:
        ran_in.append((os.getpid(), threading.get_ident()))
        return real_import(document, dangling_edge_mode=dangling_edge_mode)

    # For a synchronised generator, what core is handed is a future the runner completes: the
    # worker's real result reaches core only when the scenario says it has. That is how "in
    # flight when the rejection is observed" is staged without depending on which worker is faster.
    real_futures: list[Future[Any]] = []
    released: list[threading.Event] = []

    class _Shown(Future):  # type: ignore[type-arg]
        """A future that says when core reads its result: the moment core has observed it."""

        on_read: Any = None

        def result(self, timeout: float | None = None) -> Any:
            if self.on_read is not None:
                self.on_read()
            return super().result(timeout)

    class _Pool:
        def __init__(self, pool: Any) -> None:
            self._pool = pool

        def submit(self, *args: Any, **kwargs: Any) -> Any:
            real = self._pool.submit(*args, **kwargs)
            if kind != "synchronised_generator":
                futures.append(real)
                return real
            shown: Future[Any] = _Shown()
            gate = threading.Event()

            def hand_over() -> None:
                gate.wait()
                try:
                    shown.set_result(real.result())
                except BaseException as raised:  # noqa: BLE001 - whatever the worker raised is what core must see
                    shown.set_exception(raised)

            threading.Thread(target=hand_over, daemon=True).start()
            real_futures.append(real)
            released.append(gate)
            futures.append(shown)
            return shown

    def release_all() -> None:
        for gate in released:
            gate.set()

    ctx.import_grift = recording_import  # type: ignore[method-assign]
    ctx.import_pool = lambda count: _Pool(real_pool(count))  # type: ignore[method-assign,assignment,return-value]

    counted = _Counted(document for _fate, document in staged)
    advanced = 0

    def generated() -> Iterator[dict[str, Any]]:
        nonlocal advanced
        for position, (fate, document) in enumerate(staged):
            if kind == "synchronised_generator" and fate == "never_dispatched":
                # Core is asking for this document while the ones before it are on workers. Hand
                # it over only once the rejection has reached this process, so core has a reason
                # to stop by the time it would dispatch.
                rejected = next(i for i, (f, _d) in enumerate(staged) if f == "rejected")
                assert position > rejected
                wait([real_futures[rejected]])
                released[rejected].set()
                wait([futures[rejected]])
                # Every other document is still in flight as far as core can tell. Their results
                # are handed over when core reads the rejection, which it does before it would
                # dispatch this document: no clock decides it, and the drain that follows can finish.
                cast("Any", futures[rejected]).on_read = release_all
            advanced += 1
            yield document

    outcomes: GriftBatchOutcomes | None = None
    raised: BaseException | None = None
    try:
        outcomes = ctx.submit_grift_batches(
            counted if kind == "list" else generated(), on_rejection=call["on_rejection"]
        )
    except (GriftRejectedError, ParallelImportRefused) as exc:
        raised, outcomes = exc, exc.outcomes  # type: ignore[assignment]
    finally:
        release_all()
        ctx.close_import_pool()
    return {
        "ctx": ctx,
        "staged": staged,
        "outcomes": outcomes,
        "raised": raised,
        "advanced": counted.drawn if kind == "list" else advanced,
        "ran_in": ran_in,
        "futures": futures,
        "left": _left(ctx, outcomes, staged),
    }


@pytest.mark.parametrize("scenario", _params())
def test_scenario(scenario: Scenario, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    report = f"{scenario.id} {scenario.name}\n  must hold: {scenario.must_hold}"
    if _at_admission(scenario):
        _refused_at_admission(scenario, request, monkeypatch, report)
        return
    call, expected = scenario.raw["call"], scenario.raw["outcome"]
    workers = call.get("workers")
    if workers is not None and workers > 1:
        monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, str(ROOM))
    one_run = fake_config()
    ran = _run(scenario, workers, one_run)
    ctx, staged, outcomes, raised = ran["ctx"], ran["staged"], ran["outcomes"], ran["raised"]

    wanted = expected.get("raises")
    assert (type(raised) if raised else None) is (RAISES[wanted] if wanted else None), report
    if "outcomes" in expected:
        assert outcomes is not None, report
        assert [o.disposition for o in outcomes] == expected["outcomes"], report
        assert outcomes.stopped_early is expected["stopped_early"], report
        assert outcomes.stop_reason == expected.get("stop_reason", ""), report
        assert [o.index for o in outcomes] == list(range(len(outcomes))), f"{report}\n  not in input order"
    if "generator_advanced" in expected:
        assert ran["advanced"] == expected["generator_advanced"], report
    for fate, document in staged:
        if fate in ("never_taken", "never_dispatched", "rejected"):
            assert not _in_grid(document), f"{report}\n  a {fate} document left a batch in the grid"
        else:
            assert _in_grid(document), f"{report}\n  a document that {fate} left no batch in the grid"
    if workers == 1:
        assert set(ran["ran_in"]) <= {(os.getpid(), threading.get_ident())}, f"{report}\n  an import ran off the run's thread"
        assert ran["futures"] == [], f"{report}\n  a worker process was started for one worker"
    elif workers is not None:
        assert ran["ran_in"] == [], f"{report}\n  with workers, no document is imported in the run's own process"
        dispatched = sum(1 for fate, _d in staged if fate not in ("never_taken", "never_dispatched"))
        assert len(ran["futures"]) == dispatched, f"{report}\n  a document that must not be dispatched was"
    if any("writes" in d for d in call["documents"]):
        _each_write_is_whole(staged, report)
    compare = call.get("compare_with", "")
    if compare.startswith("submit_grift on each document"):
        # Rule 10: the same phase, one document at a time, leaves the same batches, stamps and report.
        serial = _context(1, one_run)
        again = [_doc(_panel(f"{scenario.id}-serial-{i}")) for i in range(len(staged))]
        for document in again:
            serial.submit_grift(document)
        assert [d for _b, d in serial.produced_batches] == [d for _b, d in ctx.produced_batches], report
        assert _stamps(d for _f, d in staged) == _stamps(again), f"{report}\n  the batch stamps differ"
        assert [len(serial.report.entries(level)) for level in ("error", "warn", "info")] == [
            len(ctx.report.entries(level)) for level in ("error", "warn", "info")
        ], report
    elif "workers" in compare:
        # Rule 4: the same documents at another worker count leave the same report, batches and
        # stamps. Only time differs.
        for other in sorted({int(n) for n in compare.replace("and", " ").split() if n.isdigit()}):
            again_ran = _run(scenario, other, one_run, tag=f"-at{other}")
            assert again_ran["left"] == ran["left"], f"{report}\n  at {other} worker(s) the call left something else"


def _each_write_is_whole(staged: list[tuple[str, dict[str, Any]]], report: str) -> None:
    """Two documents that wrote one object were serialised: the object holds one of the two writes whole."""
    written = [node["entity"] for _fate, document in staged for node in document["batches"][0]["nodes"]]
    by_id: dict[str, list[str]] = {}
    for entity in written:
        by_id.setdefault(entity["entity_id"], []).append(entity["name"])
    shared = {entity_id: names for entity_id, names in by_id.items() if len(names) > 1}
    assert shared, f"{report}\n  the scenario stages no shared object"
    for entity_id, names in shared.items():
        stored = Entity.objects.get(pk=entity_id)
        assert stored.name in names, f"{report}\n  the shared object holds neither document's write"
        from tap_web.models import Panel

        # One history row for the object's creation and one for each document's change: neither
        # document's write is lost or merged with the other's.
        kept = list(Panel.history.filter(entity_id=entity_id).order_by("history_id").values_list("name", flat=True))
        assert sorted(kept[1:]) == sorted(names), f"{report}\n  the object's history is {kept}"
        assert kept[-1] == stored.name, f"{report}\n  the object does not hold its last write"


def _refused_at_admission(
    scenario: Scenario, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, report: str
) -> None:
    """A run whose declared workers do not fit the instance's total is refused when it starts (rule 20)."""
    from tap_cares.registry import reconcile_collector_nodes, register_collector
    from tap_cares.services import create_run_configuration, run_collection
    from tap_cares.tests.fakes import report_summary, seed_test_configurations
    from tap_cares.tests.test_import_worker_admission import SCOPE, Workers

    request.getfixturevalue("isolate_collector_registry")
    register_collector(key="matrix", cls=Workers, scope=SCOPE, name="matrix workers", description="write matrix")
    reconcile_collector_nodes()
    seed_test_configurations()
    from tap_cares.models import Collector

    collector = Collector.objects.get(collector_registry=f"{SCOPE}:matrix")
    wanted = scenario.raw["call"]["workers"]
    create_run_configuration(component=f"{SCOPE}:matrix", name="matrix", settings={}, import_workers=wanted)
    # Room for fewer than the run declares.
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, str(wanted - 1))
    Workers.ran.clear()
    job = run_collection(collector)
    assert (job.status, job.refusal_reason) == ("failed", "import_workers_refused"), report
    assert serving.IMPORT_WORKERS_TOTAL_ENV in report_summary(job), f"{report}\n  the record does not say why"
    assert job.task_result_id == "", f"{report}\n  a task was queued for a refused run"
    assert Workers.ran == [], f"{report}\n  the refused run's code ran"
