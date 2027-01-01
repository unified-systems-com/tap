"""The action run: its task, its context, and its close (spec-tap-cares-action.md).

req-tap-cares-action-execution, req-tap-cares-action-context, req-tap-cares-action-writes.

`run_action` (in `tap_cares.services.action`) admits the run, opens the `ActionJob` through
`open_run` and enqueues `run_action_job`. From then on this module's task body is the job's sole
writer, apart from the mop-up's abandon. The task, in order:

0. **claims** its start under the job's row lock, writing `task_started_at`, `deadline_at`
   (= task start + `DEADLINE`) and the code identity; a second delivery of the same task finds the
   start claimed and runs nothing;
1. **snapshots** the configuration revision (`take_snapshot`) and resolves its envelope;
2. a refusal there closes the run `failed` / `misconfigured`, before any plugin code;
3. runs the **self-test**, when the action supplies one; `not_ready` ends the run, and a
   `self_test_only` run ends here `complete`;
4. constructs the class and calls **`act(ctx)`**, with the lifecycle batch bound as the batch
   scope and stamped with the run's identity;
5. **closes** through the run's handle, sealing the report built on `ctx.report`.

The whole body runs as the `tap_cares.action` program actor, whoever started the run. The close is
sticky (req-tap-cares-run-lifecycle-3): a run the mop-up already abandoned stays abandoned.

The mop-up's abandon and the abort clean-up of an action are in `tap_cares.run_lifecycle`, beside
the collector's and the emitter's. What is here for them is the lifecycle batch: `seal_action_batch`
seals only the batch its job was created in, and `seal_closed_action_batches` is the mop-up's sweep
for a batch a closed job left open with no execution to seal it.

Not built here: the cancel members (`check_cancel`, `cancel_event`). The context carries no member
that does nothing.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from django.db import transaction
from django.tasks import task

from tap_cares import run_progress
from tap_cares.actions.base import ActionConfig
from tap_cares.exceptions import EffectInsideTransaction, GriftRejectedError
from tap_cares.models import Action, ActionJob, ActionRunMode
from tap_cares.run_context import _SKIPS_RECORDED, RunContext
from tap_cares.run_lifecycle import RunHandle
from tap_cares.run_provenance import carries_request_provenance
from tap_cares.run_report import (
    REASON_MISCONFIGURED,
    REASON_NOT_READY,
    misconfigured_report,
    seal,
    self_test_report,
)
from tap_cares.runs import FAILURE_ERROR, RunConclusion, RunStatus, attach_run
from tap_grid.write_identity import RUN_ACTION, run_write_scope

if TYPE_CHECKING:
    from tap_files.holding import HeldFile
    from tap_files.services.contract import StoredResult

logger = logging.getLogger(__name__)

LIFECYCLE_BATCH_SOURCE = "tap_cares.action"
EFFECTS_COUNT = "effects_recorded"
EFFECTS_LIST = "effects"
# Which context call announced an effect: the `via` of its entry in the job's `effects`.
VIA_RECORD_EFFECT = "record_effect"
VIA_SUBMIT_GRIFT = "submit_grift"
VIA_FILES = "files"

# Call-site tokens of the report's core diagnostics (minted via scripts/log-site-id).
_SITE_GRIFT_REJECTED = "3942"
_SITE_GRIFT_EDGES_SKIPPED = "311c"


class ActionFailed(RuntimeError):
    """An action run failed in `act` or at its seal; carries only the redacted failure text."""


# ---------------------------------------------------------------------------
# Writing the job
# ---------------------------------------------------------------------------


def _patch(job_id: str, fields: dict[str, Any]) -> None:
    """Patch the job through the trusted-internal path, under the bound action actor and batch."""
    from tap_grid.services import _patch_node_internal

    result = _patch_node_internal(  # TAP-AUTHZ-COV: the action task body, bound to the tap_cares.action program actor on the run's verified lifecycle batch; run_action authorized cares.run_actions; grid.write re-checked at the write backstop
        job_id, fields
    )
    if not result.success:
        raise RuntimeError(f"ActionJob {job_id} patch failed: {[(e.code, e.message) for e in result.errors]}")


def _locked(job_id: str) -> ActionJob:
    return cast("ActionJob", ActionJob.objects.select_for_update().get(entity_id=job_id))


def _write_if_running(job_id: str, fields: dict[str, Any], phase: str) -> bool:
    """Under the job's row lock: write `fields` if the job is still `running`; whether it was.

    A run can be closed from outside (the mop-up's abandon) at any point after its start is
    claimed. The task body calls this between its phases, so a closed job gets no further write of
    the body's own, and the body stops before it runs any more plugin code. With no `fields` it is
    the check alone.
    """
    with transaction.atomic():
        status = _locked(job_id).status
        if status != RunStatus.RUNNING.value:
            logger.warning(
                "[38f4] action job %s was closed (%s) %s; nothing more is written to it and no plugin code is "
                "started",
                job_id,
                status,
                phase,
            )
            return False
        if fields:
            _patch(job_id, fields)
    return True


def _persist_declaration(job_id: str, extra: list[Any]) -> Callable[[list[dict[str, str]]], None]:
    """The hook that writes an action's scope declaration onto its job when it is made.

    Only the declaration is persisted at declare time (owner ruling 2026-12-01, Q112a); the report
    is still written once, at the close. Written only while the job is `running`, under its row
    lock, so the mop-up's report for an abandoned run can name the scopes it declared.

    The report hands the declaration over scrubbed by the process masker. It is scrubbed here with
    `extra` too, the envelope data the run resolved, as the report's own scopes are at the seal: a
    scope kind or key is the action's own text and is stored before any seal.
    """

    def write(scopes: list[dict[str, str]]) -> None:
        with transaction.atomic():
            job = cast("ActionJob | None", ActionJob.objects.select_for_update().filter(entity_id=job_id).first())
            if job is None or job.status != RunStatus.RUNNING.value:
                logger.warning("[4e29] action job %s is not running; its scope declaration is not recorded", job_id)
                return
            _patch(job_id, {"declared_scopes": _scrubbed(scopes, extra)})

    return write


def _scrubbed(node: Any, extra: list[Any]) -> Any:
    """JSON-shaped `node` with every string scrubbed, mapping keys included, and `extra` masked too.

    `extra` is the envelope data the run resolved: the values `safe_exception_text` and the seal
    mask in what a run keeps. Each string is scrubbed on its own, so a masked value never changes
    the document's shape. Two keys that scrub to the same text both stay, the later ones numbered.
    """
    from tap.secret_masker import scrub_text

    if isinstance(node, str):
        return scrub_text(node, extra)
    if isinstance(node, list):
        return [_scrubbed(item, extra) for item in node]
    if isinstance(node, dict):
        out: dict[Any, Any] = {}
        for key, value in node.items():
            name = base = _scrubbed(key, extra)
            number = 1
            while name in out:
                number += 1
                name = f"{base} #{number}"
            out[name] = _scrubbed(value, extra)
        return out
    return node


# ---------------------------------------------------------------------------
# The action context (req-tap-cares-action-context)
# ---------------------------------------------------------------------------


class ActionContext(RunContext):
    """What `act(ctx)` is given: the report it builds, and the calls that announce and make its writes.

    A `RunContext` (req-tap-cares-run-report) that core constructs and keeps in its own frame. An
    action reads the grid through the grid's own read path as the action actor; the context adds no
    read API.

    **Every mutation is announced before it is made** (req-tap-cares-action-context-4, -5).
    `submit_grift`, `record_effect` and each `files` call begin by raising the job's
    `effects_recorded` and appending one entry to its `effects` list through the run's handle
    (`RunHandle._add_listed`): one short transaction of its own that locks the job row, refuses with
    `RunNotRunning` once the run is no longer `running`, and commits both at once.

    **Not inside a transaction the action opened** (req-tap-cares-action-context-7). There the
    announcement would be a savepoint, uncommitted when the call returns and rolled back with the
    action's transaction, so each of those calls refuses with `EffectInsideTransaction` before
    anything is counted, listed or written. Core tells by counting the atomic blocks open on the
    calling thread's connection to the job's database and comparing with the number that were open
    there when it built this context, which is before `act` is called: any more than that were
    opened by the action. A transaction already open when the context is built is core's caller's
    (a test's wrapping transaction, or the admission transaction a test's immediate task backend
    runs the task inside) and is not the action's. On another thread's connection none were open
    for core, so any transaction there is the action's own.

    An action can also hold a transaction with no atomic block, by turning the connection's
    autocommit off: the announcement's own block would then not commit either. So core records
    whether the connection was in autocommit mode when it built the context, and a call made with
    autocommit off on a connection that had it on then is refused the same way. Another thread's
    connection is taken to have had it on.
    """

    def __init__(
        self,
        run: RunHandle,
        config: ActionConfig,
        *,
        action_class: type,
        registry_key: str,
        batch_id: str,
        secret_data: Mapping[str, Any] | None = None,
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(
            owner_slug=registry_key.split(":", 1)[0] if registry_key else "",
            on_declare=on_declare,
            on_progress=on_progress,
            # Progress is masked with the envelope data the seal masks (req-tap-cares-run-progress-1).
            redact_values=[dict(secret_data or {})],
        )
        self._run = run
        self._config = config
        self._action_class = action_class
        self._registry_key = registry_key
        #: The run's job and its lifecycle batch, for calls into other core services.
        self.job_entity_id: uuid.UUID = run.run_id
        self.batch_id: str = batch_id
        # One (batch_entity_id, disposition) pair per batch this run produced; core links each to the
        # job with a PRODUCED_BATCH edge at the close (req-grid-edge-produced-batch).
        self.produced_batches: list[tuple[str, str]] = []
        # The run's identity, as every batch it submits carries it; the same for the whole run.
        self._stamp: dict[str, Any] | None = None
        # The transactions open when core built this context, before `act`, and whether the
        # connection was in autocommit mode then: core's caller's, never the action's
        # (req-tap-cares-action-context-7).
        self._core_transactions: tuple[Any, int, bool] = _open_transactions()
        # The caller context core built this context under: the `tap_cares.action` actor and the
        # run's lifecycle batch scope. Every call below runs under it, whatever is ambient when the
        # action makes the call (req-tap-cares-action-execution-1).
        from tap_grid.caller_context import get_caller_context

        self._core_caller = get_caller_context()
        #: The file store's gateway bound to this run (req-tap-cares-action-context).
        self.files = ActionFiles(self)

    def _scratch_run_id(self) -> Any:
        return self.job_entity_id

    def _scratch_run_model(self) -> Any:
        from tap_cares.models import ActionJob

        return ActionJob

    @contextmanager
    def _as_the_run(self) -> Iterator[None]:
        """Bind the caller context this run was started under for the block, then restore what was ambient.

        The action's own code may change the ambient actor (a nested `acting_as`, a helper that
        binds another user, a thread it started with no context at all). An announcement, a batch
        and a file operation made through the context are the run's, so they are made as the run's
        actor in the run's batch scope, not as whoever is ambient at the call.
        """
        from tap_grid.caller_context import get_caller_context, set_caller_context

        if self._core_caller is None or self._core_caller.user is None:
            raise RuntimeError(
                "this action context was built with no actor bound; core builds it inside the action actor's scope"
            )
        prior = get_caller_context()
        set_caller_context(self._core_caller)
        try:
            yield
        finally:
            set_caller_context(prior)

    # -- effects ---------------------------------------------------------------

    def _batch_stamp(self) -> dict[str, Any]:
        """The reserved keys every batch of this run carries; built once."""
        from tap_cares.run_record import batch_stamp

        if self._stamp is None:
            self._stamp = batch_stamp(self._config, self._action_class, self._registry_key)
        return self._stamp

    def _refuse_inside_own_transaction(self, call: str) -> None:
        """Raise `EffectInsideTransaction` if the action opened a transaction around this call."""
        connection, open_now, autocommit_now = _open_transactions()
        core_connection, core_open, core_autocommit = self._core_transactions
        if connection is not core_connection:
            # A thread the action started: core opened nothing there and left autocommit on.
            core_open, core_autocommit = 0, True
        # An atomic block the action opened, or autocommit the action turned off: either way the
        # announcement's own block would not commit when it ends.
        if open_now > core_open or (core_autocommit and not autocommit_now):
            raise EffectInsideTransaction(
                f"{call} was called inside a database transaction this action opened (an atomic block, or "
                "autocommit turned off). The effect is announced in a transaction of its own that must commit "
                "before the effect is made; inside the action's transaction it would not be committed and "
                "would roll back with it. Nothing was counted or written. Call it outside the transaction "
                "(req-tap-cares-action-context-7)."
            )

    def _announce(self, via: str, operation: str, reference: str = "") -> None:
        """Commit one more announced effect on the job, or raise and change nothing.

        One locked step (`RunHandle._add_listed`): `effects_recorded` rises by one and one entry is appended
        to `effects`, both committed before this returns. `RunNotRunning` once the run is closed;
        `EffectInsideTransaction` inside a transaction the action opened. `operation` and
        `reference` are stored scrubbed, with every leaf of the run's envelope masked. The list has
        no ceiling: every announced effect has its entry.
        """
        from tap.secret_masker import scrub_text

        self._refuse_inside_own_transaction(f"ctx.{via}" if via != VIA_FILES else f"ctx.files.{operation}")
        extra = self.report.redact_values
        entry = {
            "operation": scrub_text(operation, extra),
            "reference": scrub_text(reference, extra),
            "recorded_at": datetime.now(UTC).isoformat(),
            "via": via,
        }
        self._run._add_listed(EFFECTS_COUNT, 1, lambda row: {EFFECTS_LIST: [*(row.effects or []), entry]})

    def record_effect(self, kind: str, reference: str = "") -> None:
        """Announce a mutation this action is about to make by a means the context has no method for.

        A service-layer verb, an outbound request: call this first, then make the mutation. It
        raises the job's `effects_recorded` and appends an entry to its `effects`, committed before
        it returns, so a run killed during the mutation still shows that it left something behind,
        and what. On a run closed from outside it raises `tap_cares.runs.RunNotRunning` and counts
        nothing; do not make the mutation then. Inside a transaction the action opened it raises
        `EffectInsideTransaction`, likewise. `kind` says what sort of mutation it is and
        `reference` what it touches; both are the action's own words. They are the entry's
        `operation` and `reference`, and are written to the log. Both are scrubbed first, with
        every leaf of the run's resolved envelope masked, so neither the job nor the log record
        carries one.
        """
        from tap.secret_masker import scrub_text

        if not isinstance(kind, str) or not kind:
            raise ValueError("record_effect needs a kind: what sort of mutation is about to be made")
        if not isinstance(reference, str):
            raise ValueError(f"record_effect's reference is a string; got {type(reference).__name__}")
        with self._as_the_run():
            self._announce(VIA_RECORD_EFFECT, kind, reference)
        extra = self.report.redact_values
        logger.info(
            "[f682] action job %s: effect announced (%s) %s",
            self.job_entity_id,
            scrub_text(kind, extra),
            scrub_text(reference, extra),
        )

    # -- GRIFT -------------------------------------------------------------------

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import one GRIFT document as the action actor, as this run's write.

        In order: the document is stamped with the reserved `metadata.action` and
        `metadata.run_configuration` keys on every batch (one that sets a reserved key itself is
        refused, `ReservedBatchKeyError`, before anything is announced); the effect is announced;
        then the run's handle imports it, filling `tap_run_id` on every node of a `RunMinted` type,
        refusing a node that names another run, and raising `results_written` by the rows written
        (req-tap-cares-action-writes-1). Each batch that landed or was skipped is recorded on the
        context as produced.

        A batch GRIFT rejects writes nothing of itself. With `on_rejection="abort"` (the default,
        the collector's) the rejection records a `GRIFT_BATCH_REJECTED` error diagnostic and raises
        `GriftRejectedError`, and the run closes `failed` unless the action catches it; with
        `"return"` the caller owns `result.errors`.

        The handle takes the job's row lock inside the import's transaction: a document submitted
        after the run was closed from outside is refused whole with `RunNotRunning`, including one
        whose effect was announced just before the close. The announced count and its entry stand
        (req-tap-cares-action-context-5). The entry's `reference` names the document's batches.
        """
        from tap_cares.run_record import stamp_document

        if on_rejection not in ("abort", "return"):
            raise ValueError(f"on_rejection is 'abort' or 'return'; got {on_rejection!r}")
        stamped = stamp_document(document, self._batch_stamp())
        # Announced and imported as the run's actor, whatever actor is ambient at the call.
        with self._as_the_run():
            self._announce(VIA_SUBMIT_GRIFT, VIA_SUBMIT_GRIFT, _batch_ids(stamped))
            result = self._run.submit_grift(stamped, dangling_edge_mode=dangling_edge_mode, on_rejection="return")

        # Only a batch that landed is claimed (req-tap-cares-collector-grift-import-5): one the import
        # executed and rolled back keeps an entry for reporting, but nothing of it exists to link to.
        self.produced_batches.extend((str(b.batch_entity_id), "imported") for b in result.imported_batches if b.landed)
        self.produced_batches.extend((str(b.batch_entity_id), "skipped") for b in result.skipped_batches)

        # Edges a permissive import declined to write: each is a `skip` BatchEvent of its batch, and
        # the report names them by event id (req-grid-import-grift-edge-endpoints-8).
        skips = [skip for b in result.imported_batches if b.landed for skip in b.skips]
        if skips:
            self.report.core(
                "warn",
                _SITE_GRIFT_EDGES_SKIPPED,
                "GRIFT_EDGES_SKIPPED",
                f"{len(skips)} edge(s) were not written because an endpoint did not resolve; each is recorded as "
                "a skip event of its batch.",
                message_data={
                    "count": len(skips),
                    "skips": [
                        {
                            "event_id": s["event_id"],
                            "edge_entity_id": s["edge_entity_id"],
                            "edge_type": s["edge_type"],
                            "unresolved": s["unresolved"],
                        }
                        for s in skips[:_SKIPS_RECORDED]
                    ],
                },
            )

        # What the configuration's dimension stamp replaced, and which dropped keys stayed
        # (req-tap-cares-runconfig-stamp-dimensions-11, -12).
        from tap_cares.stamp_dimensions import report_stamp_issues

        report_stamp_issues(self.report, result)

        if result.errors and on_rejection == "abort":
            issues = "; ".join(
                f"{getattr(i, 'code', '?')}: {getattr(i, 'message', '')}"
                f" [{getattr(i, 'entity_type', None) or '?'} at {getattr(i, 'path', None) or '?'}]"
                for i in result.errors[:5]
            )
            message = f"GRIFT import rejected the batch with {len(result.errors)} error(s); nothing landed: {issues}"
            self.report.core(
                "error",
                _SITE_GRIFT_REJECTED,
                "GRIFT_BATCH_REJECTED",
                message,
                message_data={"error_count": len(result.errors), "batches_imported": result.counts.batches_imported},
            )
            raise GriftRejectedError(message)
        return result

    # -- the series ----------------------------------------------------------------

    def previous_run(self) -> ActionJob | None:
        """The previous complete `ActionJob` of this run's configuration and credential, or None.

        req-tap-cares-action-series: the same configuration's last run with `status = complete` and
        `conclusion = complete`, inside the series this run's pinned revision belongs to. Core
        carries nothing else between runs; an action that needs more reads it from what that run
        wrote to the grid.
        """
        from tap_cares.run_record import previous_action_job

        return cast("ActionJob | None", previous_action_job(self.job_entity_id))


def _open_transactions() -> tuple[Any, int, bool]:
    """This thread's connection to the job's database, the atomic blocks open on it, and its autocommit mode.

    Autocommit is off inside an atomic block, and also where code turned it off by hand: a
    transaction with no atomic block, which the block count alone does not show.
    """
    connection = transaction.get_connection(ActionJob.objects.db)
    return connection, len(connection.atomic_blocks), bool(connection.get_autocommit())


def _batch_ids(document: Any) -> str:
    """The entity ids of the batches a GRIFT document declares, for the effect entry; "" when none parse."""
    if not isinstance(document, dict):
        return ""
    ids: list[str] = []
    for batch in document.get("batches") or []:
        entity = batch.get("batch_entity") if isinstance(batch, dict) else None
        if isinstance(entity, dict) and entity.get("entity_id"):
            ids.append(str(entity["entity_id"]))
    return ", ".join(ids)


class ActionFiles:
    """`ctx.files`: the file store's gateway bound to one action run (req-tap-cares-action-context).

    Three calls, each the core operation of the same purpose with the run's actor and no
    `caller_context` argument: `create` is the gateway's `store_file`, `update` its
    `add_file_version`, and `hold` the holding helper's `hold_file`. Each announces its effect first
    (`ActionContext._announce`): on a run closed from outside it raises `RunNotRunning`, inside a
    transaction the action opened `EffectInsideTransaction`, and in both cases no file operation is
    started. `create` and `update` store bytes and write no grid node. `hold` also writes the
    `tap_file` node, in a batch the holding helper mints; that batch carries the run's two reserved
    metadata keys (req-tap-cares-action-context-6).
    """

    def __init__(self, ctx: ActionContext) -> None:
        self._ctx = ctx

    def create(
        self, identifier: str, name: str, stream: BinaryIO, *, reason: str = "", expected_digest: str | None = None
    ) -> StoredResult:
        """Store a new file as version 1 of the object `identifier` (`tap_files.services.store_file`)."""
        from tap_files.services import store_file

        reference = _file_reference(identifier, "an identifier")
        with self._ctx._as_the_run():
            self._ctx._announce(VIA_FILES, "create", reference)
            return store_file(  # TAP-AUTHZ-COV: store_file self-authorizes files.create as the run's action actor, bound here
                identifier, name, stream, reason=reason, expected_digest=expected_digest
            )

    def update(
        self,
        identifier: str,
        expected_version: int,
        name: str,
        stream: BinaryIO,
        *,
        reason: str = "",
        expected_digest: str | None = None,
    ) -> StoredResult:
        """Add a version on top of `expected_version` (`tap_files.services.add_file_version`)."""
        from tap_files.services import add_file_version

        reference = _file_reference(identifier, "an identifier")
        with self._ctx._as_the_run():
            self._ctx._announce(VIA_FILES, "update", reference)
            return add_file_version(  # TAP-AUTHZ-COV: add_file_version self-authorizes files.update as the run's action actor, bound here
                identifier, expected_version, name, stream, reason=reason, expected_digest=expected_digest
            )

    def hold(self, path: str, stream: BinaryIO, *, media_type: str | None = None, reason: str = "") -> HeldFile:
        """Hold the bytes in `stream` as the file at `path` (`tap_files.holding.hold_file`).

        The batch the helper mints for the file's nodes carries `metadata.action` and
        `metadata.run_configuration`: this passes the run's stamp as the caller context's
        `batch_metadata`, inside core's own scope for its reserved keys
        (req-grid-service-batch-caller-metadata). An action that calls `hold_file` itself with those
        keys is refused by the grid.
        """
        from tap_cares.run_record import BATCH_KEYS_OWNER
        from tap_files.holding import hold_file
        from tap_grid.caller_context import get_caller_context, supplying_reserved_batch_metadata

        reference = _file_reference(path, "a path")
        stamp = self._ctx._batch_stamp()
        # The run's own actor, bound here: the context the holding helper is handed is built from
        # it, never from whichever actor is ambient at the call.
        with self._ctx._as_the_run():
            bound = get_caller_context()
            if bound is None:  # `_as_the_run` has just bound it
                raise RuntimeError("ctx.files.hold: no caller context is bound inside the run's own scope")
            self._ctx._announce(VIA_FILES, "hold", reference)
            with supplying_reserved_batch_metadata(BATCH_KEYS_OWNER):
                return hold_file(  # TAP-AUTHZ-COV: hold_file self-authorizes grid.write and the file capabilities as the run's action actor, bound here
                    path,
                    stream,
                    media_type=media_type,
                    reason=reason,
                    caller_context=replace(bound, batch_metadata=stamp),
                )


def _file_reference(value: Any, what: str) -> str:
    """The identifier or path a file call names, as its effect entry's reference; refused if it is not text."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"a ctx.files call names {what}: a non-empty string; got {value!r}")
    return value


# ---------------------------------------------------------------------------
# The lifecycle batch
# ---------------------------------------------------------------------------


def is_action_lifecycle_batch(batch_entity_id: str, job_entity_id: str) -> bool:
    """True only if `batch_entity_id` is the action runtime's batch and the job's writes rode it."""
    from tap_grid.models import Batch

    if not batch_entity_id:
        return False
    batch = cast("Batch | None", Batch.objects.filter(entity_id=batch_entity_id).first())
    job = cast("ActionJob | None", ActionJob.objects.select_related("entity").filter(entity_id=job_entity_id).first())
    if batch is None or job is None:
        return False
    return bool(batch.source == LIFECYCLE_BATCH_SOURCE and str(job.entity.last_changed_batch_id) == batch_entity_id)


def _bookkeeping_scope(operation: str) -> Any:
    """The service write scope for the task body's own records on its lifecycle batch."""
    from tap_auth.actors import ACTION, get_builtin_actor
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext

    return authorized(CallerContext(user=get_builtin_actor(ACTION)), WRITE_CAPABILITY, operation=operation)


def lifecycle_batch_id_of(job_entity_id: Any) -> str:
    """The id of the batch `job_entity_id` was created in, its lifecycle batch; "" when none is recorded.

    Read from the job's own history: the row its creation wrote names the batch that wrote it, and
    no later write changes that row. The spine's `last_changed_batch_id` is not used, because it
    moves with every write to the job: the mop-up's abandon rides a batch of its own.
    """
    created = (
        ActionJob.history.model.objects.filter(entity_id=job_entity_id, history_type="+")
        .order_by("history_id")
        .values_list("batch_id", flat=True)
        .first()
    )
    return str(created or "")


def seal_action_batch(batch_entity_id: str, job_entity_id: str) -> None:
    """Close the run's lifecycle batch once the job concluded `complete`, fail it once it ended any
    other way, and leave it open while the job is running.

    Only the lifecycle batch of the job it is given: a batch the job was not created in is refused,
    logged with both ids, and left as it is (Issue# 1701 - tap, point 4).
    """
    from tap_auth.actors import ACTION, acting_as, get_builtin_actor
    from tap_grid.batch import close_batch, fail_batch
    from tap_grid.models import Batch, BatchStatus

    if not batch_entity_id:
        return
    try:
        batch = cast("Batch | None", Batch.objects.filter(entity_id=batch_entity_id).first())
        job = cast("ActionJob | None", ActionJob.objects.filter(entity_id=job_entity_id).first())
        if batch is None or job is None or batch.status != BatchStatus.OPEN or batch.source != LIFECYCLE_BATCH_SOURCE:
            return
        created_in = lifecycle_batch_id_of(job_entity_id)
        if created_in != str(batch_entity_id):
            logger.error(
                "[1820] action: seal refused: batch %s is not the lifecycle batch of job %s, which was created in "
                "%s; the batch is left as it is",
                batch_entity_id,
                job_entity_id,
                created_in or "no recorded batch",
            )
            return
        if job.status == RunStatus.RUNNING.value:
            return
        with acting_as(get_builtin_actor(ACTION)), _bookkeeping_scope("tap_cares.action.seal"):
            # Keyed on the conclusion, not the status (req-tap-cares-run-conclusion-9).
            if job.status == RunStatus.COMPLETE.value and job.conclusion == RunConclusion.COMPLETE.value:
                close_batch(batch)
            else:
                fail_batch(
                    batch, f"Action run {job.status} / {job.conclusion}: {job.conclusion_reason or job.failure_kind}"
                )
    except Exception:
        logger.exception("[59f9] action: could not seal lifecycle batch %s; it stays open", batch_entity_id)


def seal_closed_action_batches() -> list[str]:
    """Seal each open action lifecycle batch whose job is closed and has no execution left to seal it.

    The mop-up's sweep (Issue# 1701 - tap, point 3). The seal belongs to the execution that claimed
    the job's start (`run_action_job`), and two endings leave none: a job abandoned while it was
    still queued, whose late delivery runs nothing, and a job whose worker died after closing it and
    before its seal. So an open batch of the action runtime is sealed here when the one `ActionJob`
    created in it is no longer `running` and either no execution ever claimed its start or its task
    is no longer claimed by a live process (`task_still_executing`, the occupancy predicate's own
    evidence). A job whose task is still executing is left to that execution: its thread may still
    be writing on the batch.

    A batch no job was created in is left alone: it is a start being admitted, seen by its own
    transaction. One with more than one job is logged and left as it is. Returns the ids sealed.
    """
    from tap_auth.actors import ACTION, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.run_record import task_still_executing
    from tap_grid.caller_context import CallerContext
    from tap_grid.models import Batch, BatchStatus

    actor = get_builtin_actor(ACTION)
    unsealed: list[tuple[str, str]] = []
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.seal"):
        open_ids = Batch.objects.filter(source=LIFECYCLE_BATCH_SOURCE, status=BatchStatus.OPEN).values_list(
            "entity_id", flat=True
        )
        for batch_id in [str(entity_id) for entity_id in open_ids]:
            created = ActionJob.history.model.objects.filter(batch_id=batch_id, history_type="+")
            job_ids = sorted({str(entity_id) for entity_id in created.values_list("entity_id", flat=True)})
            if not job_ids:
                continue
            if len(job_ids) > 1:
                logger.error(
                    "[eb28] action: lifecycle batch %s created %d action jobs (%s), not one; it is left open",
                    batch_id,
                    len(job_ids),
                    ", ".join(job_ids),
                )
                continue
            job = cast("ActionJob | None", ActionJob.objects.filter(entity_id=job_ids[0]).first())
            if job is None or job.status == RunStatus.RUNNING.value:
                continue
            if job.task_started_at is not None and task_still_executing(job):
                continue
            unsealed.append((batch_id, job_ids[0]))
    if not unsealed:
        return []
    for batch_id, job_id in unsealed:
        seal_action_batch(batch_id, job_id)
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.seal"):
        still_open = set(
            Batch.objects.filter(entity_id__in=[b for b, _ in unsealed], status=BatchStatus.OPEN).values_list(
                "entity_id", flat=True
            )
        )
    return [batch_id for batch_id, _ in unsealed if uuid.UUID(batch_id) not in still_open]


@contextmanager
def _action_scope(batch_id: str) -> Iterator[None]:
    """Bind the `tap_cares.action` program actor and the run's lifecycle batch for the task body."""
    from tap_auth.actors import ACTION, acting_as, get_builtin_actor

    with acting_as(get_builtin_actor(ACTION), batch_id=batch_id):
        yield


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------


def _run_identity_of(action_entity_id: str, job_entity_id: str) -> tuple[str, Any]:
    """The action's registry key and the job's configuration: what the run's write scope is built from."""
    from tap_cares.models import Action

    registry = Action.objects.values_list("action_registry", flat=True).get(entity_id=action_entity_id)
    configuration_id = ActionJob.objects.values_list("run_configuration_id", flat=True).get(entity_id=job_entity_id)
    return str(registry), configuration_id


def _is_job_of(action_entity_id: str, job_entity_id: str) -> bool:
    """Whether `run_action` wrote this job for this action: its one `HAS_ACTION_JOB` edge says so."""
    from tap_grid.models import Edge

    return bool(
        Edge.objects.filter(
            from_entity_id=action_entity_id, to_entity_id=job_entity_id, edge_type="HAS_ACTION_JOB"
        ).exists()
    )


@task()
@carries_request_provenance(ActionJob, "action_job_entity_id")
def run_action_job(action_entity_id: str, action_job_entity_id: str, lifecycle_batch_entity_id: str) -> None:
    """Execute one action run as the `tap_cares.action` program actor (req-tap-cares-action-execution).

    Enqueued only by `run_action` (req-tap-cares-action-entry-1), with JSON-safe ids. The task
    refuses a job it did not create: the payload must name a job whose `HAS_ACTION_JOB` edge comes
    from the named action and whose writes rode the named lifecycle batch, which must be the action
    runtime's own. A payload that does not verify runs nothing and writes nothing. That differs from
    a collector or an emitter, which run such a payload unscoped: an action's direct grid writes
    land on its lifecycle batch (req-tap-cares-action-context-6), so there is no unscoped form of
    its run.
    """
    from tap_auth.actors import ACTION, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext

    actor = get_builtin_actor(ACTION)
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.verify"):
        verified = is_action_lifecycle_batch(lifecycle_batch_entity_id, action_job_entity_id) and _is_job_of(
            action_entity_id, action_job_entity_id
        )
        identity = _run_identity_of(action_entity_id, action_job_entity_id) if verified else None
    if not verified:
        logger.error(
            "[449e] action: job %s is not a job run_action created for action %s on lifecycle batch %s; "
            "nothing was run",
            action_job_entity_id,
            action_entity_id,
            lifecycle_batch_entity_id,
        )
        return
    if identity is None:  # read with the verification, which returned above when it failed
        raise RuntimeError(f"action job {action_job_entity_id} verified with no run identity read")
    registry, configuration_id = identity
    # The lifecycle batch was opened inside this run's write scope (Q371a), and a run's record is
    # written under the identity its lifecycle batch was opened with: every write of the task body
    # into it (the claim, the close, the seal) is made inside the same scope, rebuilt from the job.
    with _action_scope(lifecycle_batch_entity_id), run_write_scope(RUN_ACTION, registry, configuration_id):
        claimed: _Claimed | None = None
        try:
            claimed = _claim_start(action_entity_id, action_job_entity_id)
            if claimed is not None:
                # The run kickoff opened (`open_run`, req-tap-cares-run-helper), closed here.
                with attach_run(ActionJob, action_job_entity_id) as run:
                    _run_action_job(run, lifecycle_batch_entity_id, claimed)
        finally:
            # The seal belongs to the execution that claimed the start. A delivery that lost the
            # claim to another execution writes nothing (req-tap-cares-action-execution-7), the
            # lifecycle batch included: the winner may have closed the job and not sealed yet. A job
            # no execution ever started (closed before its task claimed it) is sealed here, since
            # nothing else will.
            if claimed is not None or not _started_elsewhere(action_job_entity_id):
                seal_action_batch(lifecycle_batch_entity_id, action_job_entity_id)


class _Claimed:
    """What the claim hands the run: the rows it read and the class it resolved, or why it did not."""

    __slots__ = ("action", "cls", "deadline_at", "identity", "job", "unloaded")

    def __init__(self, action: Action, job: ActionJob) -> None:
        self.action = action
        self.job = job
        self.cls: Any = None
        self.unloaded = ""
        self.identity: dict[str, Any] = {}
        self.deadline_at: datetime | None = None


def _started_elsewhere(job_id: str) -> bool:
    """Whether an execution has claimed this job's start; asked only by one that did not."""
    return bool(ActionJob.objects.filter(entity_id=job_id, task_started_at__isnull=False).exists())


def _claim_start(action_entity_id: str, job_id: str) -> _Claimed | None:
    """Phase 0: claim the task's start under the job's row lock; None when there is nothing to run.

    The queue can hand one task to a second worker, and admission's idempotency key does not cover
    that: this claim is what makes one job execute once (req-tap-cares-action-execution-7). The
    first claim wins and writes `task_started_at`, `deadline_at` (task start + `DEADLINE`, so time
    spent in the queue does not count, req-tap-cares-action-deadline-5) and the code identity, in
    one write. The class is resolved before the lock is taken; one that does not load leaves the
    deadline and the identity unwritten, and the run then ends `misconfigured`.

    A cancel request on the job is read here once cancellation is built
    (`req-tap-cares-cancel-queued`); `ActionJob` carries no such field yet.
    """
    from tap.secret_masker import safe_exception_text
    from tap_cares.registry import get_action
    from tap_cares.run_record import code_identity

    action = cast("Action", Action.objects.get(entity_id=action_entity_id))
    cls: Any = None
    unloaded = ""
    try:
        cls = get_action(action.action_registry)
    except Exception as exc:
        unloaded = safe_exception_text(exc)
    started = datetime.now(UTC)
    with transaction.atomic():
        job = _locked(job_id)
        if job.status != RunStatus.RUNNING.value:
            logger.warning("[967b] action job %s is %s before its task started; nothing to run", job_id, job.status)
            return None
        if job.task_started_at is not None:
            logger.warning(
                "[a2e7] action job %s already started at %s in another execution; not run again",
                job_id,
                job.task_started_at.isoformat(),
            )
            return None
        claimed = _Claimed(action, job)
        claimed.cls, claimed.unloaded = cls, unloaded
        fields: dict[str, Any] = {"task_started_at": started.isoformat()}
        if cls is not None:
            claimed.identity = code_identity(cls, action.action_registry, version_attr="ACTION_VERSION")
            claimed.deadline_at = started + cls.DEADLINE
            fields.update({"deadline_at": claimed.deadline_at.isoformat(), **claimed.identity})
        _patch(job_id, fields)
    return claimed


def _close_core(run: RunHandle, status: str, *, reason: str, report: dict[str, Any], failure: str = "") -> bool:
    """Close with a report core wrote alone (req-tap-cares-run-report, "Endings core writes alone")."""
    complete = status == RunStatus.COMPLETE.value and not reason
    return run.close(
        status,
        conclusion=RunConclusion.COMPLETE.value if complete else RunConclusion.FAILED.value,
        conclusion_reason="" if complete else reason,
        report=report,
        failure_kind="" if complete else reason,
        failure=failure,
    )


def _self_test_passes(cls: Any, registry: str, run: RunHandle, config: ActionConfig) -> bool:
    """Run phase 3 and record it; False when the run was closed because the action is not runnable.

    An action that declares `NO_SELF_TEST` has no self-test and its run goes on. An exception from
    the hook is a failed check, stored as scrubbed text (req-tap-cares-secrets-masker-5). A result
    the hook returns is scrubbed with the same values: the process masker's and the run's envelope data.

    A self-test takes time, and the run can be closed from outside while it runs. The result is
    written under the job's row lock and only while the job is still `running`
    (`_write_if_running`); on a closed job nothing is written and the answer is False, whatever the
    self-test reported.
    """
    from tap.secret_masker import safe_exception_text, scrub_text
    from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult, check_fail
    from tap_cares.registry import action_has_self_test

    if not action_has_self_test(cls):
        return True
    job_id = str(run.run_id)
    problem: str | None = None
    try:
        result = cls.self_test(config)
    except Exception as exc:
        problem = f"Action self-test failed with {safe_exception_text(exc, [config.secret_data])}"
    else:
        if not isinstance(result, CollectorSelfTestResult):
            problem = f"self_test returned {type(result).__name__}, not a CollectorSelfTestResult"
    if problem is not None:
        result = CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "SELF_TEST_EXCEPTION",
                    problem,
                    readiness_status=CollectorReadinessStatus.ERROR,
                    context={"action_registry": registry},
                )
            ],
        )
    result = result.with_collector_registry(registry).with_checked_at(datetime.now(UTC))
    # The result's text is the action's; scrub it as stored, like any text a run keeps.
    extra = [config.secret_data]
    stored = _scrubbed(json.loads(json.dumps(result.to_dict(), default=str)), extra)
    if not _write_if_running(job_id, {"self_test": stored}, "during its self-test"):
        return False
    if result.runnable:
        return True
    failure = scrub_text(f"self-test {result.status.value}: {result.summary}", extra)
    _close_core(
        run,
        RunStatus.FAILED.value,
        reason=REASON_NOT_READY,
        report=self_test_report(passed=False, summary=failure),
        failure=failure,
    )
    return False


def _run_action_job(run: RunHandle, batch_id: str, claimed: _Claimed) -> None:
    """The claimed run, inside its handle's block: every ending goes through `run`'s conditional
    close, and anything that escapes, a shutdown included, is closed on the way out
    (req-tap-cares-run-helper, step 5)."""
    from tap.secret_masker import safe_exception_text
    from tap_cares.run_record import batch_stamp, stamp_lifecycle_batch, take_snapshot
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret
    from tap_cares.tasks import _link_produced_batches, _record_unlinked_claims

    action, job, cls = claimed.action, claimed.job, claimed.cls
    job_id = str(run.run_id)
    registry = action.action_registry

    # 2. Readiness, first half: the class this worker could not load.
    if cls is None:
        _close_core(
            run,
            RunStatus.FAILED.value,
            reason=REASON_MISCONFIGURED,
            report=misconfigured_report(
                summary=claimed.unloaded,
                code="RUNNER_UNAVAILABLE",
                message="The action's class is not loaded in this worker.",
                site="6da2",
            ),
            failure=claimed.unloaded,
        )
        return

    # 1. The configuration revision, read under its row lock and released before any plugin code,
    # and its envelope. 2. A refusal ends the run misconfigured; the class is never constructed.
    secret_data: dict[str, Any] = {}
    refused = ""
    snapshot: Any = None
    try:
        if job.run_configuration_id is None:
            raise RuntimeError(
                f"action job {job_id} names no run configuration; every run has one "
                "(req-tap-cares-runconfig-selection-2)"
            )
        snapshot = take_snapshot(job.run_configuration_id, action)
        if snapshot.secret_ref:
            scope, _, key = snapshot.secret_ref.partition(":")
            secret_data = dict(resolve_secret(SecretRef(scope=scope, key=key)).data)
    except Exception as exc:
        refused = safe_exception_text(exc, [secret_data])
    if refused or snapshot is None:
        _close_core(
            run,
            RunStatus.FAILED.value,
            reason=REASON_MISCONFIGURED,
            report=misconfigured_report(
                summary=refused,
                code="RUN_CONFIGURATION_INVALID",
                message="The run's configuration or envelope was refused before the action was constructed.",
                site="6e91",
            ),
            failure=refused,
        )
        return

    pinned = {
        "run_configuration_history_id": snapshot.history_id,
        "run_configuration_version": snapshot.version,
        "secret_ref": snapshot.secret_ref,
    }
    if not _write_if_running(job_id, pinned, "while its configuration and envelope were read"):
        return
    config = ActionConfig(
        action_entity_id=action.entity_id,
        action_job_entity_id=uuid.UUID(job_id),
        run_configuration_entity_id=snapshot.entity_id,
        run_configuration_history_id=snapshot.history_id,
        run_configuration_version=snapshot.version,
        settings=snapshot.settings,
        secret_ref=snapshot.secret_ref,
        secret_data=secret_data,
        stamp_dimensions=dict(snapshot.stamp_dimensions),
    )
    # The lifecycle batch was opened at kickoff, before any class was loaded or revision pinned;
    # stamp it now, in place (req-tap-cares-action-context-1, -6). A direct grid write inside `act`
    # lands on this batch, so it carries the two reserved keys too.
    with _bookkeeping_scope("tap_cares.action.stamp_lifecycle_batch"):
        stamp_lifecycle_batch(batch_id, batch_stamp(config, cls, registry))

    # 3. The self-test; a self_test_only run stops here.
    if not _self_test_passes(cls, registry, run, config):
        return
    if job.run_mode == ActionRunMode.SELF_TEST_ONLY.value:
        _close_core(
            run,
            RunStatus.COMPLETE.value,
            reason="",
            report=self_test_report(passed=True, summary="Self-test passed; the action was not run."),
        )
        return

    # 4. The plugin's work. One last look at the job under its row lock, on every path here (a
    # self-test or none): a run closed from outside since its start was claimed constructs nothing
    # and calls no `act`. The lock is not held across `act`; a close that lands later is what the
    # context's own checks refuse (req-tap-cares-action-context-5).
    if not _write_if_running(job_id, {}, "before its action was constructed"):
        return
    # The action reports through its context; core seals the report and reads nothing off the
    # instance (req-tap-cares-action-context-3).
    ctx = ActionContext(
        run,
        config,
        action_class=cls,
        registry_key=registry,
        batch_id=batch_id,
        secret_data=secret_data,
        on_declare=_persist_declaration(job_id, [secret_data]),
        on_progress=run_progress.publisher(job_id),
    )
    # The handle seals this report if anything escapes the block: a shutdown (a BaseException)
    # closes the run failed / cancelled, masked with the envelope data, and propagates as itself.
    run.report = ctx.report
    failure: str | None = None
    failure_kind = FAILURE_ERROR
    try:
        # Every batch the action's code opens from here is its configuration's, from `submit_grift` or a
        # service call of its own; a direct write in no batch of its own lands on the lifecycle batch,
        # opened in this same scope at kickoff (req-grift-yield rule 1, Q371a).
        # The scope is given the pinned revision's dimension stamp here, before the action is built,
        # so nothing the action does to its config changes it (req-grid-import-grift-run-stamp rule 1).
        from tap_cares.stamp_dimensions import scope_stamp

        with run_write_scope(RUN_ACTION, registry, config.run_configuration_entity_id, **scope_stamp(config)):
            cls(config).act(ctx)
    except Exception as exc:
        # Only the scrubbed text leaves the handler; the close happens below, outside it, so an error
        # there cannot chain the action's exception into the queue's traceback.
        failure = safe_exception_text(exc, [secret_data])
        failure_kind = str(getattr(exc, "failure_kind", "") or FAILURE_ERROR)

    # 5. The close. Each batch the run produced is linked to its job first, on both paths, so a
    # failed run's partial progress stays visible; a claim that did not link is a core diagnostic.
    _record_unlinked_claims(ctx.report, _link_produced_batches(cast("Any", job), ctx.produced_batches))
    if failure is not None:
        run.close_sealed(
            seal(ctx.report, raised=True, raised_kind=failure_kind, failure=failure, extra_values=[secret_data])
        )
        # Raised so the queue records the task failed, but scrubbed and without the original as its
        # cause: the queue logs a traceback and stores the text, and the action's own message may echo
        # its credential (req-tap-cares-secrets-masker-5).
        raise ActionFailed(failure) from None
    sealed = seal(ctx.report, extra_values=[secret_data])
    run.close_sealed(sealed)
    if sealed.status != RunStatus.COMPLETE.value:
        # An invalid report or undeclared scopes: the run failed without its code raising.
        raise ActionFailed(sealed.failure or sealed.conclusion_reason) from None
