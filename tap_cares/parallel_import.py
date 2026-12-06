"""Importing a phase of independent GRIFT documents in one call: ``ctx.submit_grift_batches``.

The call a component makes when a phase of its run is many single-batch documents that do not
depend on one another (req-tap-cares-collector-parallel). Core takes the documents one at a time
from the iterable, imports each exactly as ``ctx.submit_grift`` would, in its own transaction,
and returns one outcome per document it took, in input order.

This module holds the outcome types and the two engines. With ``import_workers = 1`` the call
runs in the run's own process and thread, through the same import a serial ``submit_grift`` uses
(rule 10). With more, each document is imported by a core-owned worker process
(``tap_cares.parallel_worker``), at most one document per worker in flight, and the outcomes are
folded onto the run's context in input order, never completion order (rules 2, 4 and 7).

Not built yet (Issue# 1588 - tap): what the spec's rules 3 and 9 do when a worker dies, when
the run reaches its deadline and when it is cancelled. Until then a worker death ends the call
with the executor's own ``BrokenProcessPool``, carrying the outcomes of the documents whose
results reached the run; the documents that lost their worker get no outcome, because whether
their batches landed is not known from here.

**The run's count.** Each document's batch raises the job's ``results_written`` by the rows it
landed, through ``grift_import``'s ``on_landing`` inside the batch's own transaction (owner ruling
2026-12-05, Q78a); the inline engine gets that from ``context.import_grift``. A batch is counted
once, where it commits. The fold never counts an outcome.
"""

from __future__ import annotations

import contextlib
import copy
import json
import multiprocessing
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from typing import Any, overload

from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused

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
#: batch landed is not known from here, so it gets no outcome. Also where the call could not
#: hand a document to its import at all: the run's context could not describe the run for a
#: worker, the pool refused the document, or the call's own thread was interrupted. That
#: document was never sent, and is `not_attempted`.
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


def start_import_workers(workers: int) -> ProcessPoolExecutor:
    """Start a run's worker processes (rule 7): a ``ProcessPoolExecutor``, by forkserver or spawn.

    Never ``fork``: the queue worker that runs the run is multithreaded, and a forked child would
    inherit its parent's database socket. Never ``multiprocessing.Pool``, which hangs when a
    worker dies. Each worker connects to the database this process is connected to.
    """
    from django.db import connections

    from tap_cares import parallel_worker

    method = "forkserver" if "forkserver" in multiprocessing.get_all_start_methods() else "spawn"
    databases = {alias: str(connections.settings[alias]["NAME"]) for alias in connections}
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context(method),
        initializer=parallel_worker.start_worker,
        initargs=(databases,),
    )


class _OutsideARun:
    """What a context declares in place of its job when it is no admitted run."""

    def __repr__(self) -> str:
        return "IMPORT_OUTSIDE_A_RUN"


#: Declared by a context that is no admitted run, so that the pool-start check has no run's count
#: to read and says so on purpose (a test of the call). A missing job is not this: it is refused.
IMPORT_OUTSIDE_A_RUN = _OutsideARun()


def refuse_unadmitted_workers(workers: Any, *, job_id: Any = None) -> None:
    """Refuse a pool the instance has no room for, where the processes are about to start (rule 20).

    Admission judged the run when it started. This is the same judgement read again at the one
    place a worker is started, so a context that never went through admission, or one whose count
    is not the one admission counted, cannot start workers the instance did not provide for:

    - ``workers`` must be a count of two or more here (one is inline and starts no pool). Anything
      else is refused by name, never handed to the executor to fail on;
    - the instance must set a total, and the count must fit it;
    - the database must have the connections the total asks for (``tap.serving``);
    - the context must name its run (``job_id``), admission must hold workers for that run, the
      count must be the one it holds (the run's pinned one), and it must fit beside what every
      other live run holds. A context that names no run is refused. One that is no run, and says
      so (``IMPORT_OUTSIDE_A_RUN``: a test of the call), gets the instance's checks only.

    The context's own count is a cooperative guard, not a defence: a component runs in the queue
    worker's process and could change it (plugins inside one TAP are trusted not to, regscale
    Q150). What this refuses is the honest mistake.
    """
    from tap import serving

    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 2:
        raise ParallelImportRefused(
            f"import_workers is {workers!r}, which is not a count of workers: it is 1 for the run's own "
            "process or a whole number above 1 (req-tap-cares-collector-parallel rule 11)"
        )
    total = serving.import_workers_total()
    if total is None:
        raise ParallelImportRefused(
            f"this configuration declares import_workers = {workers}, and this instance sets no "
            f"{serving.IMPORT_WORKERS_TOTAL_ENV}; it has no default, so nothing above one worker is admitted "
            "(req-tap-cares-collector-parallel rule 20)"
        )
    if workers > total:
        raise ParallelImportRefused(
            f"this configuration declares import_workers = {workers}, more than this instance's "
            f"{serving.IMPORT_WORKERS_TOTAL_ENV} = {total} (req-tap-cares-collector-parallel rule 20)"
        )
    short = serving.import_workers_database_shortfall()
    if short:
        raise ParallelImportRefused(f"{short} (req-tap-cares-collector-parallel rule 20)")
    if job_id is IMPORT_OUTSIDE_A_RUN:
        return
    if job_id is None:
        raise ParallelImportRefused(
            f"this context asks for {workers} import workers and names no run: core cannot find the count "
            "admission took for it. A run's context is built with its job, and a context that is no run "
            "says so (import_job=IMPORT_OUTSIDE_A_RUN) (req-tap-cares-collector-parallel rule 20)"
        )
    from tap_cares.run_record import held_import_workers

    held = dict(held_import_workers())
    counted = held.pop(job_id, None)
    if counted is None:
        raise ParallelImportRefused(
            f"this run's context asks for {workers} import workers and admission holds none for it: the "
            "run is not live, or it was admitted with one worker. A run starts the workers it was admitted "
            "with (req-tap-cares-collector-parallel rule 20)"
        )
    if counted != workers:
        raise ParallelImportRefused(
            f"this run's context asks for {workers} import workers and admission counted {counted} for it; "
            "a run starts the workers it was admitted with (req-tap-cares-collector-parallel rule 20)"
        )
    others = sum(held.values())
    if others + workers > total:
        raise ParallelImportRefused(
            f"this run declares import_workers = {workers}, other live runs hold {others}, and this instance's "
            f"{serving.IMPORT_WORKERS_TOTAL_ENV} is {total} (req-tap-cares-collector-parallel rule 20)"
        )


def submit(context: Any, documents: Iterable[Any], *, on_rejection: str, dangling_edge_mode: str) -> GriftBatchOutcomes:
    """Import a phase of independent single-batch documents; one outcome each, in input order."""
    if on_rejection not in ON_REJECTION:
        raise ParallelImportRefused(
            f"on_rejection is {on_rejection!r}; it is 'return' or 'abort', and nothing defaults it"
        )
    workers = context.declared_import_workers()
    if workers == 1:
        return _inline(context, documents, on_rejection=on_rejection, dangling_edge_mode=dangling_edge_mode)
    refuse_unadmitted_workers(workers, job_id=context.import_job_id())
    return _pooled(
        context, documents, workers=workers, on_rejection=on_rejection, dangling_edge_mode=dangling_edge_mode
    )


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


def _take(document: Any, index: int) -> tuple[Any, str]:
    """Core's own copy of a document it has just taken, and the id of the batch that copy carries.

    The component's own object is copied: it may reuse it for the next document or change it from
    a thread of its own, and the pool serialises what it is handed later, on another thread, after
    the iterable has been advanced again. So the worker imports the document as it was when it was
    yielded, and the outcome names the batch that copy carries (PR# 1715 - tap, Codex). A document
    given as JSON text is parsed into an object nobody else holds, and needs no copy.

    A document that is not one batch, and one that cannot be copied, are both refused as a
    malformed call (:class:`ParallelImportRefused`), the second with the cause chained.
    """
    parsed, batch_id = single_batch_id(document, index)
    if parsed is not document:
        return parsed, batch_id
    try:
        copied = copy.deepcopy(document)
    except Exception as failure:  # noqa: BLE001 - whatever a document's own copying raises, it is the document's
        raise ParallelImportRefused(
            f"documents[{index}] could not be copied for a worker "
            f"({type(failure).__name__[:80]}); a document is plain data, or JSON text"
        ) from failure
    return single_batch_id(copied, index)


def _pooled(
    context: Any, documents: Iterable[Any], *, workers: int, on_rejection: str, dangling_edge_mode: str
) -> GriftBatchOutcomes:
    """More than one worker: each document on a worker process, the outcomes folded in input order.

    Core takes the next document only when a worker is free, so at most one document per worker
    is in flight and the iterable is never read ahead (rule 2). Once the call has a reason to
    stop it takes no more, waits for what is in flight, and only then folds and returns or raises
    (rule 3). Nothing is accounted on the context until then, and then in input order (rule 4).

    One way out. Everything between the first dispatch and the fold that can raise ends the
    taking of documents and nothing else; the call then goes through the same wait and the same
    fold whatever raised, so no exit leaves a document writing that the run has not accounted
    (PR# 1715 - tap, Codex). What can raise there, and what each becomes:

    - the iterable (``next``): the component's error, ``iterable_error``, at the position asked for;
    - reading or copying the document (:func:`_take`): ``malformed_document`` at its position;
    - describing the run for the worker (``import_descriptor``) or handing the document to the
      pool (``submit``): ``import_error`` at its position, the document ``not_attempted``;
    - a dead pool at ``submit``: ``worker_death``;
    - waiting on, or reading, a document in flight (``wait``, ``result``): an import's own error
      is kept as that document's; anything that strikes the call's own thread there, such as an
      interrupt, is ``import_error`` at the position the call would have taken next.

    An interrupt during the final wait is remembered and the wait resumes: the call does not
    return while a document it dispatched is still writing. The first error to strike the
    call's own steps is the one raised, with the outcomes attached.
    """
    from tap_cares import parallel_worker

    pool = context.import_pool(workers)
    # Refuses here, before the iterable is touched, a context a worker could not import as.
    context.import_descriptor()
    source = iter(documents)
    batch_ids: dict[int, str] = {}
    results: dict[int, Any] = {}
    #: Documents whose import raised, or whose worker died: no outcome, their fate is not known here.
    errors: dict[int, BaseException] = {}
    not_attempted: set[int] = set()
    in_flight: dict[Future[Any], int] = {}
    #: Set by the first reason to stop that core observes, which depends on which import finished
    #: first. It only stops the taking of documents: what the call reports is decided after the
    #: drain, by input order (below).
    stop_reason = ""
    #: The error that ended the taking of documents and is not a document's import: the
    #: iterable's, a malformed document's, or one that struck the call's own steps. It ends the
    #: call as itself, at the position it struck.
    ended_by: BaseException | None = None
    ended_at, ended_reason = -1, ""

    def settle(done: Iterable[Future[Any]]) -> None:
        nonlocal stop_reason
        for future in done:
            index = in_flight.pop(future)
            try:
                result = future.result()
            except BrokenProcessPool as broken:
                errors[index] = broken
                stop_reason = stop_reason or STOP_WORKER_DEATH
            except BaseException as raised:  # noqa: BLE001 - an import's own error, kept to be raised unchanged
                errors[index] = raised
                stop_reason = stop_reason or STOP_IMPORT
            else:
                results[index] = result
                if result.errors and on_rejection == "abort":
                    stop_reason = stop_reason or STOP_REJECTION

    def end(raised: BaseException, at: int, reason: str) -> None:
        """Stop taking documents because of ``raised``; the first such error is the one kept."""
        nonlocal ended_by, ended_at, ended_reason, stop_reason
        if ended_by is None:
            ended_by, ended_at, ended_reason = raised, at, reason
        stop_reason = stop_reason or reason

    index = -1
    #: A document core has taken and named and has not yet dispatched or set aside.
    taken: int | None = None
    try:
        while not stop_reason:
            if len(in_flight) >= workers:
                settle(wait(in_flight, return_when=FIRST_COMPLETED).done)
                continue
            try:
                document = next(source)
            except StopIteration:
                break
            except BaseException as raised:  # noqa: BLE001 - the component's own error, raised unchanged below
                end(raised, index + 1, STOP_ITERABLE)
                break
            index += 1
            try:
                parsed, batch_ids[index] = _take(document, index)
            except BaseException as raised:  # noqa: BLE001 - a refusal, or what reading the document raised
                end(raised, index, STOP_MALFORMED)
                break
            taken = index
            # The iterable may have fetched or built for a long time. Read what finished meanwhile
            # before dispatching: a document taken after the call has a reason to stop is not sent.
            settle(wait(in_flight, timeout=0).done)
            if stop_reason:
                break
            try:
                # The descriptor is read for each document, where the document is dispatched, as
                # one worker reads the run's stamp for each document it imports: an iterable that
                # confirms the run's account or learns a value to mask while it builds documents
                # stamps and masks the later ones the same at every worker count (rule 4).
                descriptor = context.import_descriptor()
                future = pool.submit(parallel_worker.import_document, descriptor, parsed, dangling_edge_mode)
            except BrokenProcessPool as broken:
                # The pool is dead: this document went to no worker, and what became of the ones
                # that did is slice 3's to resolve. It gets no outcome, as before.
                errors[index], stop_reason, taken = broken, stop_reason or STOP_WORKER_DEATH, None
            except BaseException as raised:  # noqa: BLE001 - the context's or the pool's own error, raised unchanged below
                end(raised, index, STOP_IMPORT)
            else:
                in_flight[future], taken = index, None
    except BaseException as raised:  # noqa: BLE001 - whatever struck the call's own thread; the wait below still happens
        end(raised, index if taken is not None else index + 1, STOP_IMPORT)
    if taken is not None:
        not_attempted.add(taken)

    # The wait: nothing returns or raises while a document this call dispatched is in flight. An
    # interrupt of this thread is kept, as the error to raise if nothing came before it, and the
    # wait resumes. A worker's death ends every future of its pool, so the wait ends too.
    while in_flight:
        try:
            settle(wait(in_flight, return_when=FIRST_COMPLETED).done)
        except BaseException as raised:  # noqa: BLE001 - kept and raised after the wait
            end(raised, index + 1, STOP_IMPORT)
    if any(isinstance(e, BrokenProcessPool) for e in errors.values()):
        # A pool one worker death broke is not reused: the run's next call starts a fresh one (Q148a).
        context.discard_import_pool()

    # Why the call stopped, decided by input order and never by which import finished first: the
    # reason of the earliest document that gives one, which is what one worker would have met
    # first (rule 4). A worker death comes last: it reports only where nothing else stopped the
    # call (rule 2, Q157a).
    stop_at = -1
    if stop_reason:
        reasons = [(position, STOP_IMPORT) for position, e in errors.items() if not isinstance(e, BrokenProcessPool)]
        if on_rejection == "abort":
            reasons.extend((position, STOP_REJECTION) for position, result in results.items() if result.errors)
        if ended_by is not None:
            reasons.append((ended_at, ended_reason))
        stop_at, stop_reason = min(reasons) if reasons else (min(errors), STOP_WORKER_DEATH)

    # The fold: one document at a time, in input order, whichever import finished first.
    outcomes: list[GriftBatchOutcome] = []
    rejected: list[Any] = []
    for position in sorted(batch_ids):
        if position in results:
            try:
                result = context.account_grift(results[position])
            except BaseException as raised:  # noqa: BLE001 - the context's own error; it carries what was folded
                _attach(raised, GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=stop_reason or STOP_IMPORT))
                raise
            outcome = _outcome(position, batch_ids[position], result, outcomes, stop_reason)
            outcomes.append(outcome)
            if outcome.disposition == REJECTED:
                rejected.append(result)
        elif position in not_attempted:
            outcomes.append(
                GriftBatchOutcome(index=position, disposition=NOT_ATTEMPTED, batch_entity_id=batch_ids[position])
            )
    if not stop_reason:
        return GriftBatchOutcomes(outcomes)
    stopped = GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason=stop_reason)
    # Under `abort` every rejected document's diagnostic is recorded, in input order, whatever the
    # call then raises: a document that was in flight reports its real outcome (rule 3).
    messages = [context.record_rejection(result) for result in rejected] if on_rejection == "abort" else []
    if stop_reason == STOP_REJECTION:
        raise GriftRejectedError(messages[0], outcomes=stopped)
    # The error that ended the taking, where it is what stopped the call; else the error of the
    # document that did.
    error = ended_by if ended_by is not None and (stop_at, stop_reason) == (ended_at, ended_reason) else errors[stop_at]
    if isinstance(error, ParallelImportRefused):
        error.outcomes = stopped
    else:
        _attach(error, stopped)
    raise error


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
