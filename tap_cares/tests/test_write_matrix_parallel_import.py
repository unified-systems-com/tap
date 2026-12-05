"""The write matrix, area B, the scenarios that are built (Issue# 1588 - tap).

``tap_cares/write_matrix/parallel_import.matrix.toml`` states each situation of
``ctx.submit_grift_batches`` as data: what happens to each document, and what the call must give
(req-tap-cares-collector-parallel). A scenario with no ``pending`` is run here, for real, through
the context and the importer. The ones still waiting are held by ``test_write_matrix_pending.py``.

Each document is built from its ``fate``: one that commits is a fresh single-batch document, one
that is rejected carries two nodes under one id, and one already present was imported before the
call. A document marked ``never_taken`` must never be drawn from the iterable.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

import tap_cares
from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused
from tap_cares.parallel_import import GriftBatchOutcomes
from tap_cares.run_context import CollectionContext
from tap_cares.tests.fakes import fake_config
from tap_cares.tests.test_submit_grift_batches import _doc, _in_grid, _panel, _Parallel, _rejected_doc
from tap_grid.models import Batch
from tap_grid.write_matrix.loader import Scenario, load_corpus

CORPUS = load_corpus(Path(tap_cares.__file__).resolve().parent / "write_matrix")
BUILT = [s for s in CORPUS if s.family == "parallel_import" and s.pending is None]
#: The fates the inline engine can stage. A scenario that needs another is not built yet.
STAGED = {"commits", "rejected", "already_present", "never_taken"}
RAISES = {"GriftRejectedError": GriftRejectedError, "refused": ParallelImportRefused}

pytestmark = pytest.mark.django_db


def _params() -> list[Any]:
    return [pytest.param(s, id=f"{s.id} {s.name}") for s in BUILT]


def test_the_built_scenarios_are_ones_this_runner_can_stage() -> None:
    assert BUILT, "no parallel-import scenario is built; the runner would prove nothing"
    for scenario in BUILT:
        fates = {d["fate"] for d in scenario.raw["call"]["documents"]}
        assert fates <= STAGED, f"{scenario.id} needs {sorted(fates - STAGED)}, which this runner cannot stage"
        assert scenario.raw["call"].get("iterable", "list") in ("list", "generator"), scenario.id


def _context(workers: int | None, config: Any = None) -> CollectionContext:
    return CollectionContext(
        config or fake_config(), collector_class=_Parallel, registry_key="", run=None, import_workers=workers
    )


def _stamps(documents: Any) -> list[Any]:
    """The metadata core stamped on each document's batch, in the order given."""
    ids = [str(d["batches"][0]["batch_entity"]["entity_id"]) for d in documents]
    stored = dict(cast("Any", Batch).all_objects.filter(entity_id__in=ids).values_list("entity_id", "metadata"))
    return [stored[uuid.UUID(i)] for i in ids]


def _stage(scenario: Scenario) -> list[tuple[str, dict[str, Any]]]:
    """Each document of the call with its fate, built so the importer will give it that fate."""
    staged: list[tuple[str, dict[str, Any]]] = []
    for position, written in enumerate(scenario.raw["call"]["documents"]):
        fate = written["fate"]
        document = _rejected_doc() if fate == "rejected" else _doc(_panel(f"{scenario.id}-{position}"))
        if fate == "already_present":
            assert _context(1).submit_grift(document).counts.batches_imported == 1
        staged.append((fate, document))
    return staged


@pytest.mark.parametrize("scenario", _params())
def test_scenario(scenario: Scenario) -> None:
    call, expected = scenario.raw["call"], scenario.raw["outcome"]
    staged = _stage(scenario)
    advanced = 0

    def documents() -> Iterator[dict[str, Any]]:
        nonlocal advanced
        for _fate, document in staged:
            advanced += 1
            yield document

    one_run = fake_config()
    ctx = _context(call.get("workers"), one_run)
    # Inline mode is the run's own process and thread (rule 10): record where each import runs.
    ran_in: list[tuple[int, int]] = []
    real_import = ctx.import_grift

    def recording_import(document: Any, *, dangling_edge_mode: str) -> Any:
        ran_in.append((os.getpid(), threading.get_ident()))
        return real_import(document, dangling_edge_mode=dangling_edge_mode)

    ctx.import_grift = recording_import  # type: ignore[method-assign]
    outcomes: GriftBatchOutcomes | None = None
    raised: BaseException | None = None
    try:
        outcomes = ctx.submit_grift_batches(documents(), on_rejection=call["on_rejection"])
    except (GriftRejectedError, ParallelImportRefused) as exc:
        raised, outcomes = exc, exc.outcomes  # type: ignore[assignment]

    report = f"{scenario.id} {scenario.name}\n  must hold: {scenario.must_hold}"
    wanted = expected.get("raises")
    assert (type(raised) if raised else None) is (RAISES[wanted] if wanted else None), report
    if "outcomes" in expected:
        assert outcomes is not None, report
        assert [o.disposition for o in outcomes] == expected["outcomes"], report
        assert outcomes.stopped_early is expected["stopped_early"], report
        assert outcomes.stop_reason == expected.get("stop_reason", ""), report
    if "generator_advanced" in expected:
        assert advanced == expected["generator_advanced"], report
    for fate, document in staged:
        if fate in ("never_taken", "rejected"):
            assert not _in_grid(document), f"{report}\n  a {fate} document left a batch in the grid"
        else:
            assert _in_grid(document), f"{report}\n  a document that {fate} left no batch in the grid"
    if call.get("workers") == 1:
        assert set(ran_in) <= {(os.getpid(), threading.get_ident())}, f"{report}\n  an import ran off the run's thread"
    if call.get("compare_with", "").startswith("submit_grift on each document"):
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
