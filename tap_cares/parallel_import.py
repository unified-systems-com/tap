"""Importing a phase of independent GRIFT documents in one call: ``ctx.submit_grift_batches``.

The call a component makes when a phase of its run is many single-batch documents that do not
depend on one another (req-tap-cares-collector-parallel). Core takes the documents one at a time
from the iterable, imports each exactly as ``ctx.submit_grift`` would, in its own transaction,
and returns one outcome per document it took, in input order.

This module holds the outcome types and the inline engine: with ``import_workers = 1`` the call
runs in the run's own process and thread, through the same import a serial ``submit_grift`` uses
(rule 10). Worker processes are not built yet (Issue# 1588 - tap), so a configuration that
declares more than one worker is refused, loudly, instead of being run on one.
Worker processes, when built, must carry the run's open batch provenance (`tap_grid.batch_provenance`,
owner ruling 2026-12-06, Q13c) into each worker, as `tap_cares.run_provenance` does for the run's task:
a new thread or process inherits no ContextVar.

**The run's count.** Each document's batch raises the job's ``results_written`` by the rows it
landed, through ``grift_import``'s ``on_landing`` inside the batch's own transaction (owner ruling
2026-12-05, Q78a); the inline engine gets that from ``context.import_grift``. A worker engine
passes the same counter to the import it makes in the worker
(``run_lifecycle.count_rows_written(CollectionJob, job_id, rows)``, which needs only the job's id),
so a batch is counted once, where it commits, and a worker that dies after its commit
(``committed_unreported``) has still counted it. The fold must not count an outcome again.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, overload

from tap_cares.exceptions import ParallelImportRefused

#: What became of one document core took from the iterable (rule 3).
COMMITTED = "committed"
#: The worker died after its batch committed and before it reported.
COMMITTED_UNREPORTED = "committed_unreported"
#: The batch was already in the grid, so the import wrote nothing.
SKIPPED = "skipped"
REJECTED = "rejected"
#: The worker died, and its batch is not in the grid.
CRASHED = "crashed"
#: Core took the document and the call stopped before dispatching it.
NOT_ATTEMPTED = "not_attempted"
DISPOSITIONS = (COMMITTED, COMMITTED_UNREPORTED, SKIPPED, REJECTED, CRASHED, NOT_ATTEMPTED)
#: The dispositions a caller may build a later phase on (rule 3), for a call that did not stop early.
LANDED = frozenset({COMMITTED, COMMITTED_UNREPORTED, SKIPPED})

ON_REJECTION = ("return", "abort")

#: Why a call stopped before the end of its iterable (rule 2). Empty when it did not.
STOP_REJECTION = "rejection"
STOP_WORKER_DEATH = "worker_death"
STOP_DEADLINE = "deadline_exceeded"
STOP_CANCELLED = "cancelled"
#: A document was not one batch with an entity id: a malformed call, not a rejected import.
STOP_MALFORMED = "malformed_document"
#: The iterable itself raised while core asked it for the next document.
STOP_ITERABLE = "iterable_error"
#: The import of a document raised, which a rejection never does. Whether that document's
#: batch landed is not known from here, so it gets no outcome.
STOP_IMPORT = "import_error"


@dataclass(frozen=True, slots=True)
class GriftBatchOutcome:
    """What became of one document of a ``submit_grift_batches`` call."""

    #: The document's position in the iterable, from 0.
    index: int
    disposition: str
    #: The document's batch entity id, as the document states it.
    batch_entity_id: str
    #: The import's own result, when one reached core: always for ``committed`` and ``rejected``,
    #: and for a ``skipped`` the import itself reported. None where the result died with a worker.
    result: Any = None
    #: The import's errors for a ``rejected`` document; empty otherwise.
    errors: tuple[Any, ...] = ()

    @property
    def landed(self) -> bool:
        """Whether the document's batch is in the grid: committed by this call, or already there."""
        return self.disposition in LANDED


class GriftBatchOutcomes(Sequence[GriftBatchOutcome]):
    """One outcome per document core took from the iterable, in input order (rule 3).

    A sequence of ``GriftBatchOutcome``, with what a count of outcomes cannot say: whether the call
    stopped before the end of its iterable, and why (rule 2). A generator's length is unknown, so
    a caller never has to infer an early stop from how many outcomes came back.
    """

    def __init__(self, outcomes: Iterable[GriftBatchOutcome], *, stopped_early: bool = False, stop_reason: str = ""):
        self._outcomes = tuple(outcomes)
        self.stopped_early = stopped_early
        self.stop_reason = stop_reason

    @overload
    def __getitem__(self, item: int) -> GriftBatchOutcome: ...
    @overload
    def __getitem__(self, item: slice) -> Sequence[GriftBatchOutcome]: ...
    def __getitem__(self, item: int | slice) -> GriftBatchOutcome | Sequence[GriftBatchOutcome]:
        return self._outcomes[item]

    def __len__(self) -> int:
        return len(self._outcomes)

    def __iter__(self) -> Iterator[GriftBatchOutcome]:
        return iter(self._outcomes)

    def __repr__(self) -> str:
        # Each document by position, disposition and batch id: this is what an error's note
        # carries when the outcomes cannot ride on it as an attribute, so it must name the batches.
        stop = f", stopped early: {self.stop_reason}" if self.stopped_early else ""
        listed = ", ".join(f"{o.index}: {o.disposition} {o.batch_entity_id}" for o in self._outcomes)
        return f"<GriftBatchOutcomes [{listed}]{stop}>"

    @property
    def all_landed(self) -> bool:
        """The gate for a later phase, both parts of it (rule 3).

        True only when the call read its iterable to the end and every document's batch is in the
        grid. The outcomes alone are not enough: a call that stopped early can hold nothing but
        committed outcomes while the rest of the iterable was never read.
        """
        return not self.stopped_early and all(outcome.landed for outcome in self._outcomes)


def single_batch_id(document: Any, index: int) -> tuple[Any, str]:
    """The document as a mapping, and the entity id of its one batch.

    One document is one batch is one transaction (rules 1 and 6): core never splits a document,
    so one that carries no batch, or several, or a batch with no entity id, is refused before
    anything of it is imported. That is a malformed call, not a rejected import: it ends the call
    under either ``on_rejection``, and the refusal carries the outcomes of the documents before it.
    """
    parsed = document
    if isinstance(document, (str, bytes)):
        try:
            parsed = json.loads(document)
        except ValueError as exc:
            raise ParallelImportRefused(f"documents[{index}] is not valid JSON: {exc}") from None
    batches = parsed.get("batches") if isinstance(parsed, dict) else None
    if not isinstance(batches, list) or len(batches) != 1 or not isinstance(batches[0], dict):
        found = len(batches) if isinstance(batches, list) else 0
        raise ParallelImportRefused(
            f"documents[{index}] carries {found} batch(es); submit_grift_batches takes single-batch documents, "
            "and ordered or dependent work is separate calls (req-tap-cares-collector-parallel rule 1)"
        )
    entity = batches[0].get("batch_entity")
    batch_id = entity.get("entity_id") if isinstance(entity, dict) else None
    if not batch_id:
        raise ParallelImportRefused(f"documents[{index}] names no batch entity id")
    return parsed, str(batch_id)


def disposition_of(result: Any) -> str:
    """What an import's own result says became of its one batch."""
    if result.errors:
        return REJECTED
    if any(batch.landed for batch in result.imported_batches):
        return COMMITTED
    if result.skipped_batches:
        return SKIPPED
    raise RuntimeError("a GRIFT import reported no error, no imported batch and no skipped batch")


def _attach(raised: BaseException, outcomes: GriftBatchOutcomes) -> None:
    """Put the outcomes so far on an error that is not core's own, as ``submit_grift_batches_outcomes``.

    An exception type that refuses a new attribute, in whatever way, keeps the outcomes in a note
    instead; one that refuses even that loses them. Nothing here may raise: the error being
    annotated is the one that must escape.
    """
    try:
        raised.submit_grift_batches_outcomes = outcomes  # type: ignore[attr-defined]
    except BaseException:  # noqa: BLE001 - whatever the type does on assignment, the original error must escape
        # BaseException, not Exception: a hook that raises a KeyboardInterrupt or a SystemExit of
        # its own would otherwise leave in place of the error being annotated (PR# 1694 - tap, Codex).
        with contextlib.suppress(BaseException):
            raised.add_note(f"submit_grift_batches had these outcomes when this was raised: {outcomes!r}")


def submit(context: Any, documents: Iterable[Any], *, on_rejection: str, dangling_edge_mode: str) -> GriftBatchOutcomes:
    """Import a phase of independent single-batch documents; one outcome each, in input order."""
    if on_rejection not in ON_REJECTION:
        raise ParallelImportRefused(
            f"on_rejection is {on_rejection!r}; it is 'return' or 'abort', and nothing defaults it"
        )
    workers = context.declared_import_workers()
    if workers != 1:
        raise ParallelImportRefused(
            f"this configuration declares import_workers = {workers}, and worker processes are not built yet "
            "(Issue# 1588 - tap); import_workers = 1 imports the phase in the run's own process"
        )
    return _inline(context, documents, on_rejection=on_rejection, dangling_edge_mode=dangling_edge_mode)


def _outcome(index: int, batch_id: str, result: Any, outcomes: list[GriftBatchOutcome], stop_reason: str) -> GriftBatchOutcome:
    """The outcome an import's own result gives its document.

    A result that names neither an error, an imported batch nor a skipped one is a defect in the
    importer. Its error carries the outcomes of the documents before it, like any other error of
    an import (PR# 1694 - tap, Grok).
    """
    try:
        disposition = disposition_of(result)
    except RuntimeError as raised:
        _attach(raised, GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=stop_reason or STOP_IMPORT))
        raise
    return GriftBatchOutcome(
        index=index, disposition=disposition, batch_entity_id=batch_id, result=result, errors=tuple(result.errors)
    )


def _inline(
    context: Any, documents: Iterable[Any], *, on_rejection: str, dangling_edge_mode: str
) -> GriftBatchOutcomes:
    """One worker: the run's own process and thread, each document through ``submit_grift``'s import.

    The iterable is advanced only when the document before it has its outcome, so a rejection
    under ``abort`` takes no further document (rule 2), and nothing is ever in flight when the call
    returns or raises (rule 3).
    """
    outcomes: list[GriftBatchOutcome] = []
    source = iter(documents)
    index = -1
    while True:
        try:
            document = next(source)
        except StopIteration:
            break
        except BaseException as raised:
            # The iterable is the component's own code and may fetch or build as it goes. Its
            # error is the component's and propagates unchanged; it carries the outcomes of the
            # documents already imported, so a caller does not lose track of what landed.
            _attach(raised, GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=STOP_ITERABLE))
            raise
        index += 1
        try:
            parsed, batch_id = single_batch_id(document, index)
        except ParallelImportRefused as refused:
            refused.outcomes = GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=STOP_MALFORMED)
            raise
        except BaseException as raised:
            # Not a refusal: reading the document itself raised (a mapping of the component's own).
            # It carries the outcomes of the documents before it, like every other way out.
            _attach(raised, GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=STOP_MALFORMED))
            raise
        try:
            result = context.import_grift(parsed, dangling_edge_mode=dangling_edge_mode)
        except BaseException as raised:
            # Not a rejection, which comes back in the result. The error propagates unchanged and
            # carries the outcomes of the documents before this one. This document gets none:
            # whether its batch landed cannot be told from an exception, and core does not guess.
            _attach(raised, GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=STOP_IMPORT))
            raise
        outcomes.append(_outcome(index, batch_id, result, outcomes, STOP_IMPORT))
        if outcomes[-1].disposition == REJECTED and on_rejection == "abort":
            context.reject_grift(
                result, outcomes=GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=STOP_REJECTION)
            )
    return GriftBatchOutcomes(outcomes)
