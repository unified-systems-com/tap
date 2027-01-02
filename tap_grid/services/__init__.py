"""
TAP Core Services — canonical mutation API for entities and edges.

Public write API:
  write_batch()        — atomic multi-op batch with dry-run support
  create_node()        — create a typed domain object by slug
  patch_node()         — partial update (PATCH semantics)
  replace_node()       — full replacement (PUT semantics)
  delete_node()        — delete a node and its Entity spine
  create_edge()        — create an Edge between two entities, returning the Edge
  patch_edge()         — partial update of edge properties
  replace_edge()       — full replacement of edge properties
  delete_edge_by_entity() — tombstone an edge

Every write goes through write_batch. The Entity-level helpers that wrote the spine directly
(create_entity, update_entity, delete_entity, update_edge_properties, delete_edge) were removed
(Issue# 957 - tap): they skipped the batch, provenance, history and the per-type gates.
"""

import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

from django.db import connection, transaction

from tap_auth.capabilities import (
    DELETE_CAPABILITY,
    DISCOVER_CAPABILITY,
    IMPORT_GRIFT_CAPABILITY,
    PURGE_CAPABILITY,
    READ_CAPABILITY,
    RECONCILE_CAPABILITY,
    WRITE_CAPABILITY,
)
from tap_auth.enforcement import (
    assert_program_actor,
    assert_write_authorized,
    gates_per_operation,
    requires_capability,
)
from tap_grid import write_buffer
from tap_grid.batch import batch_row_held
from tap_grid.batch_consistency import batch_operations_scope
from tap_grid.caller_context import (
    CallerContext,
    checked_batch_metadata,
    get_caller_context,
    reset_deferred_hotlink_checks,
    set_caller_context,
    start_deferred_hotlink_checks,
)
from tap_grid.constraints import validate_edge as _validate_edge_constraint
from tap_grid.exceptions import (
    CodedServiceValidationError,
    EdgePropertyValidationError,
    InvalidEdgeError,
    ServiceConflictError,
    ServiceConstraintError,
    ServiceNotFoundError,
    ServiceUnsupportedOperationError,
    ServiceValidationError,
    ServiceVersionConflictError,
    is_deadlock,
)
from tap_grid.identity_lock import claim_identity_keys
from tap_grid.models import BaseModel, Edge, Entity
from tap_grid.service_types import (
    BatchWriteResult,
    EdgeIdentityLookup,
    EdgeIdentityResolution,
    EdgeTypeDescription,
    EntityLiveness,
    IdentityLookup,
    IdentityResolution,
    NodeTypeDescription,
    ServiceCapabilities,
    ServiceError,
    WriteOperation,
    WriteResult,
)
from tap_grid.services import _impl
from tap_grid.services._impl import (
    _assert_debug_for_purge,
    _assert_test_or_debug,
    _CascadeState,
    _closure_cap,
    _closure_under_locks,
    _coerce_uuid,
    _discover_closure,
    _drain_hotlink_checks_into_results,
    _ensure_batch,
    _execute_write_pipeline,
    _load_entity_or_raise,
    _refuse_internal_edge_type,
    _run_registered_batch_checks_into_results,
)
from tap_grid.write_guard import below_pipeline_write, service_write_scope
from tap_grid.write_identity import BATCH_IDENTITY_MISMATCH

logger = logging.getLogger(__name__)

# The gateway's public export manifest: the reviewable list of gated operations, and
# nothing else (spec-service-layer-boundary.md req-service-boundary-contract-surface).
# Every name here is a `def` carrying @requires_capability(...) / @gates_per_operation —
# the service-boundary guard fails the build on any entry that is not gated, and on any
# ungated public function defined in this module whether or not it is listed (the union
# invariant: __all__ advertises the surface, it can never shrink what is enforced).
# Non-operation exports (WriteOperation, BatchWriteResult, the Service* types, the
# exception taxonomy) are NOT listed here — callers import those from tap_grid.service_types.
__all__ = [
    # Write API (grid.write / grid.delete / grid.purge)
    "write_batch",
    "create_node",
    "patch_node",
    "replace_node",
    "delete_node",
    "reconcile",
    "release_edge_authority_hold",
    "patch_edge",
    "replace_edge",
    "delete_edge_by_entity",
    "purge_node",
    "purge_edge",
    "resolve_identity",
    "resolve_edge_identity",
    "find_by_natural_key",
    "find_edge_by_identity",
    # Set-based resolution for a batch (req-grid-import-grift-setresolve)
    "resolve_identities",
    "resolve_edge_identities",
    "find_by_natural_keys",
    "existing_entity_ids",
    "measure_stored_name",
    # Read API (grid.read)
    "resolve_entity",
    "entity_liveness",
    "get_node",
    "get_edge",
    "get_object",
    "contained_closure",
    "contained_closure_locked",
    # Discovery API (grid.discover)
    "list_node_types",
    "describe_node_type",
    "list_edge_types",
    "describe_edge_type",
    "describe_service_capabilities",
    # The edge create that returns the Edge (grid.write)
    "create_edge",
]

# ---------------------------------------------------------------------------
# Internal sentinel for dry-run rollback
# ---------------------------------------------------------------------------


class _DryRunRollback(Exception):
    """Raised inside an atomic() block to force a rollback for dry-run mode."""


class _BailOut(Exception):
    """Raised when a pipeline operation fails, rolling back the entire batch."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Core pipeline
# ---------------------------------------------------------------------------


class _BatchLabelRequired(Exception):
    """Raised inside write_batch's transaction when the write would mint a batch
    without a name and description (req-grid-service-batch-label-required); folded
    into the result as a `batch_label_required` error once the transaction has
    rolled back, so nothing is written."""


class _JoinedBatchRenameRefused(Exception):
    """Raised inside write_batch's transaction when a caller's batch_name /
    batch_description disagrees with the batch it joins; re-raised as ValueError
    once the transaction has rolled back (req-grid-service-batch-caller-name-4)."""


class _JoinIdentityRefused(Exception):
    """Carries `batch_identity_mismatch` out of write_batch's transaction: a join by another identity
    (req-grift-yield rule 1; Q376b). Re-raised as the coded refusal once the transaction has rolled
    back, never logged as a failure to ensure the batch."""

    def __init__(self, refusal: Exception) -> None:
        super().__init__(str(refusal))
        self.refusal = refusal


def _refuse_renaming_an_existing_batch(batch_id: str, name: str | None, description: str | None) -> None:
    """Refuse a batch name/description that disagrees with an existing batch.

    Joining an existing batch (`caller_context.batch_id`) keeps that batch's own
    name and description: they were set by whoever opened it, and a later write
    silently renaming it would rewrite history's label for every write already in
    it. Ignoring the argument would be the quieter failure — the caller would
    believe its name landed. So a value that matches is accepted and one that
    differs is refused before any operation runs (req-grid-service-batch-caller-name-4).

    Runs inside write_batch's transaction, after `_ensure_batch`, and locks the Batch
    row, so it judges the row the operations will actually land in: a batch this
    call minted matches by construction (the name compared clamped, as
    `create_batch` stored it), and a batch another writer created first — earlier,
    or concurrently — is refused.
    The refusal names only the caller's own value, never the stored one, so the error
    discloses nothing about a batch the caller merely guessed the id of.
    """
    from tap_grid.models import Batch

    # Batch.objects is typed as the BaseModel manager, so name the row type here.
    existing = cast("Batch | None", Batch.objects.select_for_update().filter(entity_id=batch_id).first())
    if existing is None:
        return
    from tap_grid.batch import _clamp_batch_name

    if name is not None and _clamp_batch_name(name) != existing.name:
        raise _JoinedBatchRenameRefused(
            f"batch_name {name!r} differs from the name of the batch this write joins; a joined batch keeps its own name"
        )
    if description is not None and description != existing.description:
        raise _JoinedBatchRenameRefused(
            "batch_description differs from the description of the batch this write joins; "
            "a joined batch keeps its own description"
        )


def _refuse_another_identity(batch_id: str, user: Any) -> None:
    """Refuse, with ``batch_identity_mismatch``, a write landing in a batch opened by another identity.

    Runs inside write_batch's transaction, after `_ensure_batch`, against the row the operations will
    land in (req-grift-yield rule 1). It takes no lock: a batch's write identity is recorded when the
    batch opens and never changes, so the row that exists now is the one to judge, and a row lock here
    would serialise every writer of a shared batch against the entity locks they take after it.
    """
    from tap_grid.models import Batch
    from tap_grid.write_identity import assert_may_join

    existing = Batch.objects.filter(entity_id=batch_id).first()
    if existing is not None:
        assert_may_join(existing, user, how="join")


# ---------------------------------------------------------------------------
# Public write API
# ---------------------------------------------------------------------------


@gates_per_operation
@service_write_scope()
def write_batch(
    operations: list[WriteOperation],
    *,
    caller_context: CallerContext | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    _internal_only_bypass: bool = False,
) -> BatchWriteResult:
    """Execute multiple write operations atomically.

    All operations share one batch_id. If any operation fails, all are rolled
    back. Dry-run mode runs the full pipeline (including DB writes) then rolls
    back, returning validation results without persisting.

    Args:
        operations: Ordered list of WriteOperation instances.
        caller_context: Optional actor identity and existing batch scope.
        dry_run: If True, validate everything but roll back all writes.
        result_mode: Controls how much detail is included in each WriteResult.
        batch_name: Human-readable name for the batch this call mints
            (req-grid-service-batch-caller-name), clamped like any other
            (req-grid-service-batch-metadata-8). Required, with `batch_description`,
            when the call mints its batch and its caller context carries no label
            (req-grid-service-batch-label-required); blank counts as absent. A call
            that joins an existing batch needs neither.
        batch_description: What the minted batch's change is, in a sentence or two.
        _internal_only_bypass: Trusted-internal callers only. When True, the
            pipeline does not reject INTERNAL_ONLY model types. Not part of the
            public API; the leading underscore signals the boundary. See
            `_create_node_internal` / `_patch_node_internal`.

    Returns:
        BatchWriteResult with per-operation results and overall success flag. A
        minting write with no name or description returns `success=False` with a
        batch-level `batch_label_required` error and writes nothing.

    Raises:
        ValueError: if `operations` is empty — see below — or if `batch_name` /
            `batch_description` differ from those of the batch the write lands in
            (joining an existing batch, explicitly or through the ambient batch
            scope, keeps that batch's own name; req-grid-service-batch-caller-name-4).
    """
    # An empty batch is a caller bug, never a legitimate operation: the single-op
    # verbs pass [op] and the GRIFT importer guards `if ops:`, so nothing in TAP
    # produces write_batch([]). Reject it loudly rather than minting an Entity+Batch
    # row for zero work (doc-auth-per-app-standards "seal empty-batch"). This is a
    # usage error orthogonal to authorization, so it precedes actor resolution and
    # the write backstop.
    if not operations:
        raise ValueError("write_batch requires at least one operation; received an empty batch")
    # The batch identities FLIP judges ownership by are read once per call and held only for it, so
    # nothing is carried from one call to the next.
    from tap_grid.flip_keys import fresh_identities

    fresh_identities()

    # Resolve the acting context: inherit the ambient request/task/test actor
    # when the caller passed no context, or passed a batch scope without an actor,
    # so the batch is always attributed to a named actor (no User=None). Mirrors
    # the decorator's _resolve_caller_context.
    if caller_context is None:
        caller_context = get_caller_context()
    elif caller_context.user is None:
        _ambient = get_caller_context()
        if _ambient is not None and _ambient.user is not None:
            caller_context = replace(caller_context, user=_ambient.user)
    user = caller_context.user if caller_context else None

    # On-by-default write backstop (req-tap-auth-policy, stateless re-check): a
    # mutation must not reach commit with an actor lacking the capability its ops
    # require. Checked per op-class — a delete op requires grid.delete specifically,
    # not merely grid.write. The decorated verbs / grift authorized() scope are the
    # primary gate (typed AuthzError on denial); this is independent defense-in-depth
    # and an unauthorized or actorless path fails closed here (UnguardedOperation).
    _delete_verbs = {"delete_node", "delete_edge"}
    _batch_verbs = {op.verb for op in operations}
    assert_write_authorized(
        caller_context,
        needs_write=bool(_batch_verbs - _delete_verbs),
        needs_delete=bool(_batch_verbs & _delete_verbs),
        delete_targets=[str(op.target) for op in operations if op.verb in _delete_verbs],
    )

    # The INTERNAL_ONLY write bypass is a program-actor-only door: the public path
    # rejects INTERNAL_ONLY node types, and the trusted-internal bypass that writes
    # them is bound to program identity by construction (a human reaching it means a
    # forgotten upstream swap). Belt-and-suspenders to the type-level gate; a future
    # refinement narrows it to which entity types each actor may create.
    if _internal_only_bypass:
        assert_program_actor(caller_context, operation="INTERNAL_ONLY write bypass")

    # A caller-supplied batch name/description only ever names a batch this call
    # mints (req-grid-service-batch-caller-name). Blank means "not supplied".
    batch_name = (batch_name or "").strip() or None
    batch_description = (batch_description or "").strip() or None
    # The label a minted batch carries: the write's own, else the one its context
    # was bound with (req-grid-service-batch-label-required). Only the write's own
    # values are held to a joined batch's label (-caller-name-4); a context label
    # is a default for minting, not a claim about a batch someone else opened.
    # A context passed explicitly without a label inherits the ambient one, the same
    # way it inherits the ambient actor above: the boundary that bound the ambient
    # context is the one that knows what the writes under it are for.
    _label_sources = [c for c in (caller_context, get_caller_context()) if c is not None]
    mint_name = batch_name or next((n for n in ((c.batch_name or "").strip() for c in _label_sources) if n), None)
    mint_description = batch_description or next(
        (d for d in ((c.batch_description or "").strip() for c in _label_sources) if d), None
    )

    # The metadata a minted batch carries (req-grid-service-batch-caller-metadata): the resolved
    # context's own, never the ambient one's when a context was passed. Checked here, before
    # anything is written and whether or not the write mints: a reserved key is refused outside its
    # owner's scope. A write that joins an existing batch then ignores it, as it ignores the
    # context's label.
    mint_metadata = checked_batch_metadata(caller_context.batch_metadata) if caller_context is not None else None

    # Resolve or create a batch_id.
    if caller_context and caller_context.batch_id:
        effective_batch_id = caller_context.batch_id
    else:
        effective_batch_id = str(uuid.uuid7())

    # Thread CallerContext so BaseModel.save() stamps batch_id on all writes.
    # The engine, chosen once per batch before any write (req-grid-service-batch-setbased rules 3,
    # 4 and 16). `per_row` writes everything at its own operation. Otherwise the batchable writes
    # are buffered, unless a receiver is connected that a bulk insert would not reach.
    configured_engine = write_buffer.write_engine()
    if configured_engine == write_buffer.ENGINE_SET:
        # The set engine takes no batch yet: steps 2 to 4 are not built. Forced, it declines.
        return BatchWriteResult(
            success=False,
            batch_id=effective_batch_id,
            dry_run=dry_run,
            results=[],
            errors=[
                ServiceError(
                    code="set_engine_declined",
                    message=f"{write_buffer.ENGINE_SETTING}=set, and the set engine is not built; nothing written",
                )
            ],
            engine="set",
            engine_reason="unbuilt",
        )
    engine_reason = "" if configured_engine == write_buffer.ENGINE_AUTO else "forced"
    buffer: write_buffer.WriteBuffer | None = None
    if configured_engine != write_buffer.ENGINE_PER_ROW:
        missed = write_buffer.event_receiver()
        if missed is None:
            buffer = write_buffer.WriteBuffer(stamp_writer=_stamp_writer)
        else:
            engine_reason = f"receiver:{missed}"

    prior_ctx = get_caller_context()
    set_caller_context(CallerContext(user=user, batch_id=effective_batch_id))

    # Activate deferred-hotlink mode for this batch scope (req-grid-hotlink-
    # deferred). Per-op pipelines that call full_validate() → validate_hotlinks()
    # will enqueue the instance instead of validating inline; the pre-commit
    # consistency phase below drains the queue once every node and edge in the
    # batch has been saved.
    defer_token = start_deferred_hotlink_checks()

    results: list[WriteResult] = []
    batch_errors: list[ServiceError] = []
    rename_refused: _JoinedBatchRenameRefused | None = None
    from tap_grid.batch_provenance import ForeignBatchJoinError

    foreign_join: ForeignBatchJoinError | None = None
    identity_refused: Exception | None = None

    try:
        with transaction.atomic():
            # Ensure the Batch entity exists inside the transaction so it
            # participates in rollback (e.g. dry_run, validation savepoints).
            # A write that mints its batch must say what the change is
            # (req-grid-service-batch-label-required). Joining a batch that already
            # exists is exempt: that batch was labelled by whoever opened it.
            if mint_name is None or mint_description is None:
                from tap_grid.models import Batch

                if not Batch.objects.filter(entity_id=effective_batch_id).exists():
                    missing = [
                        label
                        for label, value in (("batch_name", mint_name), ("batch_description", mint_description))
                        if value is None
                    ]
                    raise _BatchLabelRequired(
                        f"this write mints a new batch and must say what the change is: missing {', '.join(missing)} "
                        "(pass batch_name and batch_description, or join an existing batch via caller_context.batch_id)"
                    )
            try:
                _ensure_batch(
                    effective_batch_id,
                    user,
                    name=mint_name or "",
                    description=mint_description or "",
                    metadata=mint_metadata,
                )
            except CodedServiceValidationError as refused:
                if refused.code == BATCH_IDENTITY_MISMATCH:
                    raise _JoinIdentityRefused(refused) from None
                logger.exception("[444b] Failed to ensure Batch entity for batch_id=%s", effective_batch_id)
            except Exception:
                logger.exception("[fc60] Failed to ensure Batch entity for batch_id=%s", effective_batch_id)

            # The batch this write lands in must have been opened under this write's identity
            # (req-grift-yield rule 1). `_ensure_batch` checks a batch it finds, but one created
            # concurrently, between its lookup and a create that then failed, it never sees: so the
            # row the operations will land in is checked again here, as the label and the provenance
            # below are (review round 2). A batch this call minted matches by construction.
            try:
                _refuse_another_identity(effective_batch_id, user)
            except CodedServiceValidationError as refused:
                raise _JoinIdentityRefused(refused) from None

            # The batch this write lands in may not carry a different label from the
            # one the caller supplied (req-grid-service-batch-caller-name-4). Checked
            # AFTER _ensure_batch, against whatever row now exists, under a row lock:
            # the caller's own freshly minted batch matches by construction, while a
            # batch someone else opened — before this call, or concurrently between an
            # existence check and a create — is refused. Keyed off the effective batch
            # id, so an ambient batch scope is held to the rule as much as an explicit
            # one. Nothing has been written by an operation yet.
            if batch_name is not None or batch_description is not None:
                _refuse_renaming_an_existing_batch(effective_batch_id, batch_name, batch_description)

            # A credentialed request writes only into batches it creates (owner ruling Q13b). Checked,
            # like the label above, AFTER _ensure_batch and against whatever row now exists, under a row
            # lock: a batch this request minted carries its provenance by construction, and one another
            # writer created first, or concurrently, is refused.
            from tap_grid.batch_provenance import refuse_foreign_join

            refuse_foreign_join(effective_batch_id)  # raises ForeignBatchJoinError, handled below

            with (
                batch_operations_scope(operations),
                batch_row_held(effective_batch_id),
                write_buffer.buffering(buffer),
            ):
                for index, op in enumerate(operations):
                    if buffer is not None:
                        buffer.start_operation(index)
                    try:
                        result = _execute_write_pipeline(
                            op,
                            batch_id=effective_batch_id,
                            user=user,
                            result_mode=result_mode,
                            internal_only_bypass=_internal_only_bypass,
                        )
                    except write_buffer.FlushFailed as failed:
                        # This operation made the buffer flush (a delete, a repeated target, a
                        # type with behaviour of its own) and an earlier operation's write failed
                        # there. The failure is that operation's, as it is without a buffer.
                        _report_flush_failure(failed, operations, results, effective_batch_id)
                        raise _BailOut() from None
                    results.append(result)
                    if not result.success:
                        # A write still in the buffer could be the one the unbuffered pipeline
                        # would have failed on first, at an earlier operation: flush before this
                        # failure is reported, so the earlier one is (rule 16).
                        _flush_into_results(buffer, operations, results, effective_batch_id)
                        raise _BailOut()
                # Before the consistency phase, and before a dry run rolls back, so both meet
                # every row the unbuffered pipeline would have written (rule 16).
                if _flush_into_results(buffer, operations, results, effective_batch_id):
                    raise _BailOut()
                if engine_reason:
                    _impl._record_write_engine(effective_batch_id, "per_operation", engine_reason)

            # Pre-commit consistency phase (req-grid-service-batch-precommit-
            # consistency). Drain the deferred hotlink queue; any failure flips
            # the matching per-op result and short-circuits via _BailOut so the
            # surrounding transaction.atomic() rolls back.
            if _drain_hotlink_checks_into_results(results):
                raise _BailOut()
            # Registered cross-row checks (tap_grid.batch_consistency), the phase's second
            # consumer: same timing, attribution and rollback as hotlinks.
            if _run_registered_batch_checks_into_results(list(operations), results):
                raise _BailOut()

            if dry_run:
                raise _DryRunRollback()

    except _BatchLabelRequired as unlabelled:
        # atomic() rolled back; nothing was written. A result, not a raise: the same
        # closed shape as a refused delete reason (req-grid-service-delete-reason).
        batch_errors.append(ServiceError(code="batch_label_required", message=str(unlabelled)))
    except _JoinedBatchRenameRefused as refused:
        rename_refused = refused  # atomic() rolled back; nothing was written.
    except ForeignBatchJoinError as refused:
        foreign_join = refused  # atomic() rolled back; nothing was written (Q13b).
    except _JoinIdentityRefused as refused:
        identity_refused = refused.refusal  # atomic() rolled back; nothing was written.
    except _DryRunRollback:
        pass  # Expected; DB changes rolled back; results already collected.
    except _BailOut:
        pass  # First failure captured in results; atomic() rolled back.
    except Exception as exc:
        if is_deadlock(exc):
            # Two writers took locks in conflicting orders and the database chose a loser.
            # The whole batch rolled back; nothing was written; the caller may retry. Typed,
            # so a caller can tell "retry me" from "you are broken" (Issue# 590 - tap).
            logger.warning("[d995] write_batch rolled back on a database deadlock; batch_id=%s", effective_batch_id)
            batch_errors.append(
                ServiceError(
                    code="write_conflict",
                    message="another writer held rows this write needed (database deadlock); nothing written, retry",
                )
            )
        else:
            logger.exception("[0b64] Unexpected error in write_batch")
            batch_errors.append(ServiceError(code="internal_error", message=str(exc)))
    finally:
        reset_deferred_hotlink_checks(defer_token)
        set_caller_context(prior_ctx)

    if rename_refused is not None:
        # A usage error, like an empty batch: raised, not folded into the result.
        raise ValueError(str(rename_refused)) from None
    if foreign_join is not None:
        # Refused, like a rename: raised once the transaction has rolled back, never an internal error.
        raise foreign_join
    if identity_refused is not None:
        # Refused like a foreign join: raised once the transaction has rolled back.
        raise identity_refused

    overall_success = not batch_errors and all(r.success for r in results)
    return BatchWriteResult(
        success=overall_success,
        batch_id=effective_batch_id,
        dry_run=dry_run,
        results=results,
        errors=batch_errors,
        engine="per_operation",
        engine_reason=engine_reason,
    )


def _stamp_writer(entity_ids: list[Any], observed_by: Any, when: Any, start: Any, end: Any) -> None:
    """The pipeline's stamp UPDATE, looked up at each call so the buffer and the pipeline share one."""
    _impl._write_observe_stamp(entity_ids, observed_by, when, start, end)


def _flush_into_results(
    buffer: write_buffer.WriteBuffer | None,
    operations: list[WriteOperation],
    results: list[WriteResult],
    batch_id: str,
) -> bool:
    """Write the buffer; True when a pending write failed and `results` now ends at its operation.

    The operation whose buffered write fails carries the error, with the code the unbuffered
    pipeline gives a record that could not be written, and the results end there: the operations
    after it are not reported, as they would never have run (req-grid-service-batch-setbased
    rule 16).
    """
    if buffer is None:
        return False
    try:
        buffer.flush()
    except write_buffer.FlushFailed as failed:
        _report_flush_failure(failed, operations, results, batch_id)
        return True
    return False


def _report_flush_failure(
    failed: write_buffer.FlushFailed,
    operations: list[WriteOperation],
    results: list[WriteResult],
    batch_id: str,
) -> None:
    """End `results` at the operation whose buffered write failed, carrying that failure.

    With the code the unbuffered pipeline gives the same failure at that operation: a batch event
    that cannot be recorded is `evidence_not_recorded`; a stamp or a history row that cannot be
    written is the pipeline's general `internal_error`, with the cause's own message.
    """
    if failed.kind == "event":
        error = ServiceError(code="evidence_not_recorded", message=str(failed))
    else:
        error = ServiceError(code="internal_error", message=str(failed.cause))
    del results[failed.index :]
    results.append(
        WriteResult(success=False, batch_id=batch_id, operation=operations[failed.index].verb, errors=[error])
    )


@requires_capability(WRITE_CAPABILITY, operation="create_node")
def create_node(
    type_slug: str,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    dimensions: Mapping[str, Any] | None = None,
) -> WriteResult:
    """Create a new domain object of the given type.

    Args:
        type_slug: Registered entity type slug (e.g. "character").
        payload: Field values validated against SERVICE_CRUD_SCHEMA["create"].
        caller_context: Optional actor identity and batch scope.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).
        dimensions: The new entity's dimensions, by name; a type keyed on a dimension
            (``req-grid-entity-natural-key-28``) needs its value here.

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="create_node", type_slug=type_slug, payload=payload, dimensions=dict(dimensions) if dimensions else None
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(WRITE_CAPABILITY, operation="patch_node")
def patch_node(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
) -> WriteResult:
    """Partially update a domain object (PATCH semantics).

    Omitted fields are unchanged. JSONField values are deep-merged.

    Args:
        target: Entity UUID of the object to patch.
        payload: Field values validated against SERVICE_CRUD_SCHEMA["patch"].
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-batch-occ).
            When set, the pipeline takes a SELECT FOR UPDATE on the target
            Entity row and verifies its `version` matches before mutation.
            Mismatch → `entity_version_conflict` with detail payload.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="patch_node",
        target=target,
        payload=payload,
        entity_expected_version=entity_expected_version,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(WRITE_CAPABILITY, operation="replace_node")
def replace_node(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    absent: Literal["reset", "keep"] = "reset",
) -> WriteResult:
    """Fully replace the user-writable fields of a domain object (PUT semantics).

    All fields declared in SERVICE_CRUD_SCHEMA["replace"]["properties"] are
    replaced. Fields on the Entity spine are not affected.

    Args:
        target: Entity UUID of the object to replace.
        payload: Field values validated against SERVICE_CRUD_SCHEMA["replace"].
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-batch-occ).
            When set, the pipeline verifies `Entity.version` before mutation;
            mismatch → `entity_version_conflict`.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).
        absent: ``"reset"`` (default) resets payload-absent optional fields to their model default; ``"keep"``
            leaves them alone and replaces present fields whole (req-grid-service-write-keepabsent).

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="replace_node",
        target=target,
        payload=payload,
        entity_expected_version=entity_expected_version,
        absent=absent,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(DELETE_CAPABILITY, operation="delete_node")
def delete_node(
    target: str | uuid.UUID,
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    cascade: Literal["none", "contained"] = "none",
) -> WriteResult:
    """Tombstone a domain object and its Entity spine, ending its edges.

    Args:
        target: Entity UUID of the object to delete.
        reason: Closed-vocabulary retirement reason (req-grid-service-delete-reason);
            omitted records ``unspecified`` — never ``operator``, which asserts a
            human acted. A reason outside the vocabulary is refused before any write.
        metadata: Structured context recorded beside the reason in the tombstone's
            BatchEvent; its shape is keyed by the reason.
        cascade: ``"contained"`` also retires everything reachable from the target
            through its model's declared ``CONTAINMENT_EDGES``, recursively, in the
            same transaction — capped, cycle-safe, and rolled back whole on any
            refusal (req-grid-service-delete-cascade). Reference edges are ended
            and their far nodes left alone.
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-delete-occ).
            When set, the pipeline verifies `Entity.version` before tombstoning;
            mismatch → `entity_version_conflict`.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).

    Returns:
        WriteResult carrying the target's entity_id on success (the pipeline returns
        the target; this docstring used to say ``None``). Deleting an already-tombstoned
        target again succeeds with the same result shape and writes nothing — no
        cascade walk either — and the
        result's ``warnings`` starts with ``NOOP_ALREADY_TOMBSTONED``
        (req-grid-service-delete-tombstone-6).
    """
    op = WriteOperation(
        verb="delete_node",
        target=target,
        entity_expected_version=entity_expected_version,
        reason=reason,
        metadata=metadata,
        cascade=cascade,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(RECONCILE_CAPABILITY, operation="reconcile")
def reconcile(
    run_batch: str | uuid.UUID,
    *,
    caller_context: CallerContext | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile one run: judge its retirement candidates under the run's budget and, with the
    run's authority, apply the verdicts through the write pipeline behind the freshness fence.

    The one service-layer reconciliation verb (``req-grid-reconcile-verb``): a collector supplies
    evidence — the completeness statement and the candidate record on its lifecycle batch — and
    never decides; this verb decides, once, as the run's final phase, and there is deliberately
    no per-tier public entry point (-6). Authority and budget are the run's configuration, stamped
    on the lifecycle batch when the run was opened (``tap_grid.reconcile.run_config``) and
    read from nowhere else: a caller cannot supply them, so holding ``grid.reconcile`` licenses
    running the verb on a run, never arming it. ``grid.reconcile`` is its own capability, distinct
    from ``grid.delete``. Judging, every write and the record are one transaction.

    TAP-IMPLEMENTS: req-grid-reconcile-verb@674912741de7/c193c5ba6682 (enforcement) — reconciliation
        is this verb and nothing else; authority and budget are read from the run, never from the
        caller or the collector's code.

    Args:
        run_batch: The run's lifecycle Batch entity id, OPEN and carrying a candidate record.
        caller_context: The acting actor; must hold ``grid.reconcile``.
        extra: Non-secret run metadata handed to every falsifier, read-only.

    Returns:
        The verdict record as stored on the batch, with its ``applied`` summary.

    Raises:
        ReconcileError: ``batch_not_open`` or ``no_candidates``, before any write.
    """
    from tap_grid.models import Batch
    from tap_grid.reconcile import reconcile_run

    batch = Batch.objects.get(entity_id=run_batch)
    return reconcile_run(batch, extra=extra)


@requires_capability("cares.arm_reconcile", operation="release_edge_authority_hold")
def release_edge_authority_hold(
    run_batch: str | uuid.UUID,
    *,
    claim_event_id: str | None = None,
    caller_context: CallerContext | None = None,
) -> dict[str, Any]:
    """Release a run's held edge-authority claims: the operator's decision to let the removals a
    whole-scope hold stopped go ahead (``req-grid-reconcile-edge-authority-14``, Issue# 920 - tap).

    Releasing is the same kind of act as arming, so the caller must hold ``cares.arm_reconcile``,
    checked HERE, at the service boundary, and not ``grid.reconcile``: the collector program actor
    holds ``grid.reconcile``, and a run must not be able to release its own hold. As
    ``arm_reconcile`` does, the removals themselves are made as the collector program actor under
    ``grid.reconcile``, and the operator's name rides on the record: each released claim says who
    released it, the OS user behind the shell, and when. Each held proposal is re-locked and
    re-fenced on the way. A hold that a later complete claim over the same scope has superseded is
    not released. ``claim_event_id`` releases that one claim; None, every held claim of the run.

    Args:
        run_batch: The collection run's lifecycle Batch entity id.
        claim_event_id: One held claim's event id, or None for all of the run's held claims.
        caller_context: The operator; must hold ``cares.arm_reconcile``.

    Returns:
        ``released_claims``, ``superseded_claims``, ``counts`` of what the release did,
        ``released_by`` and ``run``.

    Raises:
        MissingActor: no named operator.
        Batch.DoesNotExist: no batch carries ``run_batch``.
    """
    import getpass
    from datetime import UTC, datetime

    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
    from tap_auth.enforcement import authorized
    from tap_auth.errors import MissingActor
    from tap_grid.models import Batch
    from tap_grid.reconcile import _release_held

    ctx = caller_context if caller_context is not None else get_caller_context()
    if ctx is None or ctx.user is None:
        raise MissingActor("release_edge_authority_hold needs a named operator; refused before any read")
    operator = getattr(ctx.user, "username", None)
    try:
        shell_user: str | None = getpass.getuser()  # the OS principal behind a shell invocation, for the audit
    except Exception:  # noqa: BLE001 — no OS identity available (a request thread, a container without passwd)
        shell_user = None
    released_by = {"operator": operator, "shell_user": shell_user, "at": datetime.now(UTC).isoformat()}
    actor = get_builtin_actor(COLLECTOR)
    with (
        acting_as(actor),
        authorized(CallerContext(user=actor), RECONCILE_CAPABILITY, operation="release_edge_authority_hold.apply"),
    ):
        run = Batch.all_objects.get(entity_id=run_batch)
        result = _release_held(
            run,
            claim_event_ids={claim_event_id} if claim_event_id is not None else None,
            released_by=released_by,
        )
    logger.warning(
        "[3e8d] edge authority hold on run %s: released by operator %r: %d claim(s), %d superseded, %s",
        run_batch,
        operator,
        len(result["released_claims"]),
        len(result["superseded_claims"]),
        result["counts"],
    )
    return {**result, "released_by": released_by, "run": str(run_batch)}


@requires_capability(WRITE_CAPABILITY, operation="patch_edge")
def patch_edge(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
) -> WriteResult:
    """Partially update an Edge's properties (PATCH semantics).

    edge_type is immutable and cannot be included in the payload.

    Args:
        target: Entity UUID of the Edge to patch.
        payload: Field values validated against Edge.SERVICE_CRUD_SCHEMA["patch"].
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-write-occ).
            When set, the pipeline verifies `Entity.version` before mutation;
            mismatch → `entity_version_conflict`.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="patch_edge",
        target=target,
        payload=payload,
        entity_expected_version=entity_expected_version,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(WRITE_CAPABILITY, operation="replace_edge")
def replace_edge(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    absent: Literal["reset", "keep"] = "reset",
) -> WriteResult:
    """Fully replace an Edge's properties (PUT semantics).

    edge_type is immutable and cannot be included in the payload.

    Args:
        target: Entity UUID of the Edge to replace.
        payload: Field values validated against Edge.SERVICE_CRUD_SCHEMA["replace"].
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-write-occ).
            When set, the pipeline verifies `Entity.version` before mutation;
            mismatch → `entity_version_conflict`.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).
        absent: ``"reset"`` (default) resets payload-absent optional fields to their model default; ``"keep"``
            leaves them alone and replaces present fields whole (req-grid-service-write-keepabsent).

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="replace_edge",
        target=target,
        payload=payload,
        entity_expected_version=entity_expected_version,
        absent=absent,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(DELETE_CAPABILITY, operation="delete_edge_by_entity")
def delete_edge_by_entity(
    target: str | uuid.UUID,
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    dry_run: bool = False,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
    batch_name: str | None = None,
    batch_description: str | None = None,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> WriteResult:
    """Delete an Edge identified by its Entity UUID.

    Args:
        target: Entity UUID of the Edge to delete.
        reason: Closed-vocabulary retirement reason (req-grid-service-delete-reason);
            omitted records ``unspecified``.
        metadata: Structured context recorded beside the reason.
        caller_context: Optional actor identity and batch scope.
        entity_expected_version: Optional OCC declaration (req-grid-service-delete-occ).
            When set, the pipeline verifies `Entity.version` before tombstoning;
            mismatch → `entity_version_conflict`.
        dry_run: If True, validate but do not persist.
        result_mode: Controls WriteResult detail level.
        batch_name: Name for the batch this call mints (see ``write_batch``).
        batch_description: Description for that batch (see ``write_batch``).

    Returns:
        WriteResult carrying the edge's entity_id on success (the pipeline returns
        the target; this docstring used to say ``None``). Deleting an already-tombstoned
        edge again succeeds with the same result shape and writes nothing; the
        result's ``warnings`` starts with
        ``NOOP_ALREADY_TOMBSTONED`` (req-grid-service-delete-tombstone-6).
    """
    op = WriteOperation(
        verb="delete_edge",
        target=target,
        entity_expected_version=entity_expected_version,
        reason=reason,
        metadata=metadata,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        dry_run=dry_run,
        result_mode=result_mode,
        batch_name=batch_name,
        batch_description=batch_description,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


# ---------------------------------------------------------------------------
# Service-layer purge — DEBUG-only hard-delete
#
# req-grid-service-purge in spec-grid-service-delete.md. Narrow escape hatch
# for hard-deleting a single entity along with its touching edges and history
# rows. Default delete semantics remain tombstone; this is the explicit
# exception when an operator needs the entity gone rather than hidden.
# ---------------------------------------------------------------------------


@dataclass
class PurgeResult:
    """Outcome of a single purge_node call.

    `purged_edges` lists Entity UUIDs of Edge rows hard-deleted as part of the
    cascade. `purged_entity_id` is the Entity UUID that was the purge target.
    """

    success: bool
    purged_entity_id: str | None
    purged_entity_type: str | None
    purged_edges: list[str] = field(default_factory=list)
    error: str | None = None


@requires_capability(PURGE_CAPABILITY, operation="purge_node")
def purge_node(
    entity_id: str | uuid.UUID,
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    reason: str,
) -> PurgeResult:
    """Hard-delete an entity, its touching edges, and history rows.

    DEBUG-only. Removes the typed BaseModel row + Entity-spine row + every
    Edge row touching the entity at either end + the history rows for both
    the typed model and the edges + the BatchEvent rows referencing any of
    them. Neighbor entities at the far end of touching edges are NOT purged
    — cascade is edges-only.

    See req-grid-service-purge for the full contract. This function and
    `_apply_sweep_purge` in the GRIFT importer share the same DEBUG gate and
    the same hard-delete semantics; a future refactor will route the GRIFT
    sweep through this primitive.

    Args:
        entity_id: Entity UUID of the node to purge.
        caller_context: Optional actor identity, captured in the log line.
        entity_expected_version: Optional OCC declaration (req-grid-service-delete-occ).
            When set, the purge takes a SELECT FOR UPDATE on the Entity row
            and verifies `Entity.version` matches before the hard delete.
            Mismatch (or missing entity with OCC engaged) → ServiceVersionConflictError.
            The DEBUG gate still applies independently.
        reason: Required free-form description of why the purge is happening.
            Captured in the application log alongside the entity_id and actor.

    Returns:
        PurgeResult describing what was removed.

    Raises:
        ServiceConflictError: If `settings.DEBUG` is False.
        ServiceValidationError: If entity_id cannot be coerced, or `reason` is empty.
        ServiceNotFoundError: If no Entity with that UUID exists (only when
            entity_expected_version is None; with OCC engaged, missing-entity
            surfaces as ServiceVersionConflictError instead).
        ServiceVersionConflictError: When entity_expected_version is set and
            does not match the local `Entity.version` (or the entity is
            missing).
    """
    _assert_debug_for_purge()

    if not reason or not reason.strip():
        raise ServiceValidationError("purge_node requires a non-empty `reason`.")

    try:
        target_uuid = _coerce_uuid(entity_id)
    except (ValueError, TypeError) as exc:
        raise ServiceValidationError(f"entity_id is not a valid UUID: {entity_id!r}") from exc
    if target_uuid is None:
        raise ServiceValidationError("entity_id must be provided.")

    actor = caller_context.user if caller_context is not None else None

    from django.db.models import Q

    from tap_grid.models import BatchEvent
    from tap_grid.registry import get_model_class

    with transaction.atomic():
        # OCC guard (req-grid-service-delete-occ). When entity_expected_version
        # is declared, take SELECT FOR UPDATE on the Entity row up front and
        # verify the version; this is the only entity-row read for the
        # function and the lock holds for the rest of the transaction so the
        # subsequent cascade reads + hard deletes run on a stable view.
        if entity_expected_version is not None:
            entity = Entity.objects.select_for_update(no_key=True).filter(pk=target_uuid).first()
            if entity is None:
                raise ServiceVersionConflictError(
                    entity_expected_version=entity_expected_version,
                    actual_entity_version=None,
                    entity_id=str(target_uuid),
                )
            if entity.version != entity_expected_version:
                raise ServiceVersionConflictError(
                    entity_expected_version=entity_expected_version,
                    actual_entity_version=entity.version,
                    entity_id=str(target_uuid),
                )
        else:
            entity = Entity.objects.filter(pk=target_uuid).first()
            if entity is None:
                raise ServiceNotFoundError(f"No Entity with entity_id={target_uuid}.")
        entity_type = entity.entity_type

        if entity_type == "edge":
            # Edges have their own delete path (delete_edge_by_entity); purge is
            # scoped to node-style entities so we don't conflate purging a node
            # (which cascades to its edges) with purging an edge directly.
            raise ServiceConflictError(
                f"purge_node targets node entities; entity {target_uuid} is an edge. "
                "Purging an edge directly is not supported in v0."
            )

        # Find touching edges before we delete the spine. Both directions, including
        # tombstoned edges (Edge.all_objects), so the purge actually clears them.
        touching_edge_ids = list(
            Edge.all_objects.filter(Q(from_entity_id=target_uuid) | Q(to_entity_id=target_uuid)).values_list(
                "entity_id", flat=True
            )
        )

        try:
            model_cls = get_model_class(entity_type)
        except KeyError:
            model_cls = None

        # Order matters here: we MUST delete the Entity rows (which cascade to
        # the typed BaseModel rows via OneToOneField(on_delete=CASCADE)) BEFORE
        # sweeping history. django-simple-history's post_delete signal fires on
        # the cascade and would create a fresh "delete" history row that would
        # then survive a pre-cascade history sweep. Deleting history after the
        # cascade catches every row, including the signal-generated ones.

        # A purge removes rows the pipeline only tombstones, so it is a named below-pipeline
        # writer, open only under this function's grid.purge gate (req-tap-auth-write-batch-routing).
        with below_pipeline_write("purge"):
            # 1) Touching edges: delete Entity rows first (cascades the typed Edge).
            if touching_edge_ids:
                Entity.objects.filter(pk__in=touching_edge_ids).delete()

            # 2) The target Entity itself. Cascades the typed BaseModel row.
            Entity.objects.filter(pk=target_uuid).delete()

        # 3) Now sweep history rows for the typed model and the touching edges.
        #    django-simple-history doesn't cascade-delete history with the live
        #    row; explicit deletion is required. A type that declares
        #    TRACK_HISTORY = False has no history table, so there is nothing to
        #    sweep (req-grid-history-optout-4).
        if model_cls is not None and hasattr(model_cls, "history"):
            model_cls.history.filter(entity_id=target_uuid).delete()
        if touching_edge_ids:
            Edge.history.filter(entity_id__in=touching_edge_ids).delete()

        # 4) BatchEvent rows referencing the purged entity or edges so no
        #    orphan event rows survive.
        BatchEvent.objects.filter(entity_id=target_uuid).delete()
        if touching_edge_ids:
            BatchEvent.objects.filter(entity_id__in=touching_edge_ids).delete()

    logger.info(
        "[3240] purge_node: entity_id=%s entity_type=%s touching_edges=%d actor=%s reason=%r",
        target_uuid,
        entity_type,
        len(touching_edge_ids),
        actor,
        reason,
    )

    return PurgeResult(
        success=True,
        purged_entity_id=str(target_uuid),
        purged_entity_type=entity_type,
        purged_edges=[str(eid) for eid in touching_edge_ids],
    )


@requires_capability(PURGE_CAPABILITY, operation="purge_edge")
def purge_edge(
    entity_id: str | uuid.UUID,
    *,
    caller_context: CallerContext | None = None,
    entity_expected_version: int | None = None,
    reason: str,
) -> PurgeResult:
    """Hard-delete one Edge entity and its history/event rows.

    DEBUG-only. Removes the typed Edge row, its Entity-spine row, its
    HistoricalEdge rows, and BatchEvent rows referencing the edge. Endpoint
    nodes survive; this is the edge sibling of purge_node and does NOT
    cascade to either endpoint.

    See req-grid-service-purge-edge for the full contract.

    Args:
        entity_id: Entity UUID of the Edge to purge.
        caller_context: Optional actor identity, captured in the log line.
        entity_expected_version: Optional OCC declaration (req-grid-service-delete-occ).
            When set, the purge takes a SELECT FOR UPDATE on the Entity row
            and verifies `Entity.version` matches before the hard delete.
            Mismatch (or missing entity with OCC engaged) → ServiceVersionConflictError.
            The DEBUG gate still applies independently.
        reason: Required free-form description of why the purge is happening.
            Captured in the application log alongside the entity_id and actor.

    Returns:
        PurgeResult describing the purged edge. ``purged_edges`` is empty
        (an edge purge has no cascade — the edge itself is the target).

    Raises:
        ServiceConflictError: If ``settings.DEBUG`` is False, or if the
            target Entity is not of type "edge" (purge_edge_wrong_type).
        ServiceValidationError: If entity_id cannot be coerced, or `reason` is empty.
        ServiceNotFoundError: If no Entity with that UUID exists (only when
            entity_expected_version is None; with OCC engaged, missing-entity
            surfaces as ServiceVersionConflictError instead).
        ServiceVersionConflictError: When entity_expected_version is set and
            does not match the local `Entity.version` (or the entity is
            missing).
    """
    _assert_debug_for_purge("purge_edge")

    if not reason or not reason.strip():
        raise ServiceValidationError("purge_edge requires a non-empty `reason`.")

    try:
        target_uuid = _coerce_uuid(entity_id)
    except (ValueError, TypeError) as exc:
        raise ServiceValidationError(f"entity_id is not a valid UUID: {entity_id!r}") from exc
    if target_uuid is None:
        raise ServiceValidationError("entity_id must be provided.")

    actor = caller_context.user if caller_context is not None else None

    from tap_grid.models import BatchEvent

    with transaction.atomic():
        # OCC guard (req-grid-service-delete-occ). When declared, take
        # SELECT FOR UPDATE on the Entity row up front and verify version
        # before any reads or writes; the lock holds for the rest of the
        # transaction.
        if entity_expected_version is not None:
            entity = Entity.objects.select_for_update(no_key=True).filter(pk=target_uuid).first()
            if entity is None:
                raise ServiceVersionConflictError(
                    entity_expected_version=entity_expected_version,
                    actual_entity_version=None,
                    entity_id=str(target_uuid),
                )
            if entity.version != entity_expected_version:
                raise ServiceVersionConflictError(
                    entity_expected_version=entity_expected_version,
                    actual_entity_version=entity.version,
                    entity_id=str(target_uuid),
                )
        else:
            entity = Entity.objects.filter(pk=target_uuid).first()
            if entity is None:
                raise ServiceNotFoundError(f"No Entity with entity_id={target_uuid}.")

        if entity.entity_type != "edge":
            raise ServiceConflictError(
                f"purge_edge targets edge entities; entity {target_uuid} has "
                f"entity_type={entity.entity_type!r} (purge_edge_wrong_type). "
                "Use purge_node for node entities."
            )

        # Capture endpoints before the cascade for the log line. Use all_objects so
        # a tombstoned edge still surfaces its endpoints.
        edge_row = Edge.all_objects.filter(entity_id=target_uuid).first()
        from_id = edge_row.from_entity_id if edge_row else None
        to_id = edge_row.to_entity_id if edge_row else None

        # Delete order mirrors purge_node:
        #   1) Entity row (cascades the typed Edge row via OneToOneField CASCADE)
        #   2) Edge history rows (django-simple-history does not cascade
        #      history with the live row)
        #   3) BatchEvent rows referencing the purged edge
        with below_pipeline_write("purge"):
            Entity.objects.filter(pk=target_uuid).delete()
        Edge.history.filter(entity_id=target_uuid).delete()
        BatchEvent.objects.filter(entity_id=target_uuid).delete()

    logger.info(
        "[4a1b] purge_edge: entity_id=%s from=%s to=%s actor=%s reason=%r",
        target_uuid,
        from_id,
        to_id,
        actor,
        reason,
    )

    return PurgeResult(
        success=True,
        purged_entity_id=str(target_uuid),
        purged_entity_type="edge",
        purged_edges=[],
    )


# ---------------------------------------------------------------------------
# Trusted-internal write API
#
# These entry points run the full write pipeline (validation, name sync,
# version, history, provenance, FLIP) minus the INTERNAL_ONLY gate. They are
# the canonical path for subsystem registration helpers (e.g.
# `tap_cares.registry._ensure_collector_node`) and lifecycle managers (e.g.
# `tap_cares.services.run_collection` creating CollectionJob rows) that need
# to write INTERNAL_ONLY model types.
#
# The leading underscore signals the boundary: these functions are not part of
# the public service-layer API and must not be re-exported through
# `tap_grid.__init__`. In-process malicious code can still call them; this is a
# tripwire for accidental misuse, not a wall (see
# `tap_grid/specs/spec-grid-entity.md` `req-grid-entity-internal`).
# ---------------------------------------------------------------------------


@requires_capability(WRITE_CAPABILITY, operation="_create_node_internal")
def _create_node_internal(
    type_slug: str,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_id: str | uuid.UUID | None = None,
    dimensions: dict[str, str] | None = None,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
) -> WriteResult:
    """Trusted-internal create for INTERNAL_ONLY (or any) node type.

    Runs the full write pipeline minus the INTERNAL_ONLY gate. Accepts an
    optional `entity_id` so callers can produce deterministic identity
    (e.g. UUIDv5 from `scope:key` in the dual-existence pattern).

    Args:
        type_slug: Registered entity type slug.
        payload: Field values validated against SERVICE_CRUD_SCHEMA["create"].
        caller_context: Optional actor identity and batch scope.
        entity_id: Optional pre-specified entity_id (UUID or str).
        dimensions: Optional caller dimensions; merged over DEFAULT_DIMENSIONS.
        result_mode: Controls WriteResult detail level.

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(
        verb="create_node",
        type_slug=type_slug,
        payload=payload,
        entity_id=entity_id,
        dimensions=dimensions,
    )
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        result_mode=result_mode,
        _internal_only_bypass=True,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(WRITE_CAPABILITY, operation="_create_edge_internal")
def _create_edge_internal(
    from_entity: Entity,
    to_entity: Entity,
    edge_type: str,
    properties: dict[str, Any] | None = None,
    *,
    caller_context: CallerContext | None = None,
) -> Edge:
    """Trusted-internal create for an internal-only (or any) edge type (req-grid-edge-internal).

    ``create_edge`` minus the internal-only gate: the same pre-checks and the same pipeline, with
    the bypass ``write_batch`` grants only a program actor. For subsystem code that writes its own
    bookkeeping edges (``PRODUCED_BATCH``, ``HAS_COLLECTION_JOB``, ``HAS_FIRED``, ``TRIGGERED_JOB``).

    Raises:
        InvalidEdgeError: An endpoint is an edge, or the edge violates topology constraints.
        EdgePropertyValidationError: The pipeline refused the write.
    """
    return _create_edge(
        from_entity, to_entity, edge_type, properties, caller_context=caller_context, internal_only_bypass=True
    )


@requires_capability(WRITE_CAPABILITY, operation="_replace_edge_internal")
def _replace_edge_internal(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
) -> WriteResult:
    """Trusted-internal replace for an internal-only (or any) edge type (req-grid-edge-internal).

    ``replace_edge`` minus the internal-only gate, for subsystem code (the ``PRODUCED_BATCH`` claims
    path upgrades its own ``skipped`` edge to ``imported`` with it).
    """
    op = WriteOperation(verb="replace_edge", target=target, payload=payload)
    batch_result = write_batch([op], caller_context=caller_context, _internal_only_bypass=True)
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


@requires_capability(WRITE_CAPABILITY, operation="_patch_node_internal")
def _patch_node_internal(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
) -> WriteResult:
    """Trusted-internal patch for INTERNAL_ONLY (or any) node type.

    Runs the full write pipeline minus the INTERNAL_ONLY gate. Same semantics
    as `patch_node` for non-INTERNAL_ONLY types.

    Args:
        target: Entity UUID of the object to patch.
        payload: Field values validated against SERVICE_CRUD_SCHEMA["patch"].
        caller_context: Optional actor identity and batch scope.
        result_mode: Controls WriteResult detail level.

    Returns:
        WriteResult with entity_id populated on success.
    """
    op = WriteOperation(verb="patch_node", target=target, payload=payload)
    batch_result = write_batch(
        [op],
        caller_context=caller_context,
        result_mode=result_mode,
        _internal_only_bypass=True,
    )
    return (
        batch_result.results[0]
        if batch_result.results
        else WriteResult(success=False, batch_id=batch_result.batch_id, errors=batch_result.errors)
    )


def _create_edge_internal_for_test(
    from_entity: Entity,
    to_entity: Entity,
    edge_type: str,
    properties: dict[str, Any] | None = None,
    *,
    caller_context: CallerContext | None = None,
) -> Edge:
    """Test-only trusted-internal edge create (req-grid-edge-internal).

    Same semantics as `_create_edge_internal`, but raises `RuntimeError` unless running under
    Django test/DEBUG settings, so tests can build internal-only edges (PRODUCED_BATCH fixtures,
    for example) without going through the subsystem that owns them.
    """
    _assert_test_or_debug("_create_edge_internal_for_test")
    return (
        _create_edge_internal(  # TAP-AUTHZ-COV: test-only helper; _assert_test_or_debug makes it production-unreachable
            from_entity, to_entity, edge_type, properties, caller_context=caller_context
        )
    )


def _create_node_internal_for_test(
    type_slug: str,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    entity_id: str | uuid.UUID | None = None,
    dimensions: dict[str, str] | None = None,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
) -> WriteResult:
    """Test-only trusted-internal create.

    Same semantics as `_create_node_internal` but raises `RuntimeError` if not
    running under Django test/DEBUG settings. This keeps production policy
    clean while letting tests construct INTERNAL_ONLY entities directly when
    they need to exercise model-level behavior (validation, dimension defaults,
    display projection, etc.) without going through a subsystem helper.
    """
    _assert_test_or_debug("_create_node_internal_for_test")
    return (
        _create_node_internal(  # TAP-AUTHZ-COV: test-only helper; _assert_test_or_debug makes it production-unreachable
            type_slug,
            payload,
            caller_context=caller_context,
            entity_id=entity_id,
            dimensions=dimensions,
            result_mode=result_mode,
        )
    )


def _patch_node_internal_for_test(
    target: str | uuid.UUID,
    payload: dict[str, Any],
    *,
    caller_context: CallerContext | None = None,
    result_mode: Literal["minimal", "standard", "verbose"] = "standard",
) -> WriteResult:
    """Test-only trusted-internal patch. See `_create_node_internal_for_test`."""
    _assert_test_or_debug("_patch_node_internal_for_test")
    return (
        _patch_node_internal(  # TAP-AUTHZ-COV: test-only helper; _assert_test_or_debug makes it production-unreachable
            target,
            payload,
            caller_context=caller_context,
            result_mode=result_mode,
        )
    )


# ---------------------------------------------------------------------------
# Public read API
# ---------------------------------------------------------------------------


def _closure_of(target: str | uuid.UUID, *, lock: bool, compound_dependents: bool) -> frozenset[uuid.UUID] | None:
    """The body both closure gateways share; the cap is the configured one and nothing else.

    With ``compound_dependents`` the closure is the delete walk's whole answer: the contained
    subtree plus every middle node the compound-edge retire rule takes with it
    (``req-grid-edge-compound-6``). Without it, containment alone — what reconcile's
    contradiction check reads (``req-grid-edge-compound-7``).
    """
    from tap_grid.compound_edges import EMPTY_INDEX, dependents_index
    from tap_grid.exceptions import ServiceCascadeTooLargeError
    from tap_grid.registry import get_model_class

    root = _coerce_uuid(target)
    if root is None:
        return frozenset()
    row = Entity.objects.filter(pk=root, deleted_at__isnull=True).values("entity_type").first()
    if row is None:
        return frozenset()
    try:
        model_cls = get_model_class(row["entity_type"])
    except KeyError:
        return frozenset()
    state = _CascadeState(
        root=root,
        root_reason="read",
        cap=_closure_cap(),
        index=dependents_index() if compound_dependents else EMPTY_INDEX,
    )
    state.discovered.add(root)
    try:
        _discover_closure(root, model_cls, state)
        if lock:
            _closure_under_locks(root, model_cls, state)
    except ServiceCascadeTooLargeError:
        return None
    return frozenset(state.discovered - {root})


@requires_capability(READ_CAPABILITY, operation="contained_closure")
def contained_closure(
    target: str | uuid.UUID, *, compound_dependents: bool = True, caller_context: CallerContext | None = None
) -> frozenset[uuid.UUID] | None:
    """Every live node a contained cascade from ``target`` would retire, the root excluded — or
    ``None`` when the closure exceeds ``TAP_CASCADE_MAX_CLOSURE``, which is exactly when the
    cascade itself would refuse. The cap is the configured one; a caller cannot widen it.

    An unlocked read — a snapshot. It is the delete walk's own discovery through the declared
    ``CONTAINMENT_EDGES`` (``req-grid-service-delete-cascade-6``), so what a cascade would touch
    is derived once, not re-implemented for readers. A retired or unknown target, or a type
    that contains nothing, yields the empty set.

    By default the answer includes every compound edge's middle node the cascade would retire
    with an end in the closure (``req-grid-edge-compound-6``): it is the read that shows what a
    delete takes with it. ``compound_dependents=False`` leaves them out, and only reconcile's
    contradiction check asks for that (``req-grid-edge-compound-7``): candidate derivation
    detects a contradiction (Issue# 656 - tap) — a candidate whose closure holds a node the
    same run observed live — over containment alone.

    TAP-IMPLEMENTS: req-grid-edge-compound@3d34b80a3526/c8ec9de1ed90 (surface) — the read that
        shows the middle nodes a delete retires, from the delete walk's own discovery.
    """
    return _closure_of(target, lock=False, compound_dependents=compound_dependents)


@requires_capability(RECONCILE_CAPABILITY, operation="contained_closure_locked")
def contained_closure_locked(
    target: str | uuid.UUID, *, compound_dependents: bool = True, caller_context: CallerContext | None = None
) -> frozenset[uuid.UUID] | None:
    """``contained_closure`` as the cascade reads it before writing: the snapshot's rows are
    taken FOR UPDATE and the closure re-discovered under them until nothing new appears
    (``_closure_under_locks``, ``req-grid-service-delete-cascade-7``), so a descendant attached
    after the first pass is in the answer and a locked row can gain no edge afterwards.

    Taking row locks is not a read, so this is gated by ``grid.reconcile``, the capability of
    the one caller that acts on the answer: the reconcile verb's apply fence (Issue# 656 - tap).
    It must run inside the transaction that will act on the answer; the locks are held to its
    end. Same cap, same empty-set cases and the same ``compound_dependents`` switch as the
    unlocked read.
    """
    return _closure_of(target, lock=True, compound_dependents=compound_dependents)


@requires_capability(READ_CAPABILITY, operation="resolve_entity")
def resolve_entity(target: str | uuid.UUID, *, caller_context: CallerContext | None = None) -> Entity:
    """Return the Entity row for the given entity UUID.

    Args:
        target: Entity UUID (str or uuid.UUID).

    Returns:
        The Entity instance.

    Raises:
        ServiceNotFoundError: If no entity with that UUID exists.
        ServiceValidationError: If target cannot be coerced to a UUID.
    """
    entity_id = _coerce_uuid(target)
    if entity_id is None:
        raise ServiceValidationError("target must be a valid UUID.")
    return _load_entity_or_raise(entity_id)


@requires_capability(READ_CAPABILITY, operation="entity_liveness")
def entity_liveness(
    targets: Iterable[str | uuid.UUID], *, caller_context: CallerContext | None = None
) -> dict[uuid.UUID, EntityLiveness]:
    """Say, for each entity id, whether it is live, tombstoned or missing, in one query.

    The bulk form of asking ``resolve_entity`` about each id: a producer checking the ids it is
    about to send makes one database round trip, not one per id (Issue# 966 - tap). Every
    requested id is in the answer, so an id that never existed reads ``"missing"``: never as
    retired, and never as left out. Liveness lives on the Entity spine, so nodes and edges are
    answered alike.

    Args:
        targets: Entity UUIDs (str or uuid.UUID). Duplicates collapse.

    Returns:
        Each requested id, as a ``uuid.UUID``, mapped to ``"live"``, ``"tombstoned"`` or
        ``"missing"``. An empty input reads nothing and returns ``{}``.

    Raises:
        ServiceValidationError: If ``targets`` is a single id rather than a collection, or any
            target is not a UUID. Nothing is read.
    """
    if isinstance(targets, str | uuid.UUID):
        raise ServiceValidationError("targets must be a collection of ids, not a single id.")
    ids: set[uuid.UUID] = set()
    for position, target in enumerate(targets):
        try:
            entity_id = _coerce_uuid(target)
        except ValueError:
            entity_id = None
        if entity_id is None:
            raise ServiceValidationError(f"targets[{position}] is not a valid UUID.")
        ids.add(entity_id)
    if not ids:
        return {}
    retired_at = dict(Entity.objects.filter(pk__in=ids).values_list("pk", "deleted_at"))
    answer: dict[uuid.UUID, EntityLiveness] = {}
    for entity_id in ids:
        if entity_id not in retired_at:
            answer[entity_id] = "missing"
        elif retired_at[entity_id] is None:
            answer[entity_id] = "live"
        else:
            answer[entity_id] = "tombstoned"
    return answer


@requires_capability(WRITE_CAPABILITY, operation="resolve_identity")
@requires_capability(READ_CAPABILITY, operation="resolve_identity")
def resolve_identity(
    type_slug: str,
    payload: Mapping[str, Any],
    *,
    caller_context: CallerContext | None = None,
    provisional: str | uuid.UUID | None = None,
    dimensions: Mapping[str, Any] | None = None,
) -> IdentityResolution:
    """Find the live row a source object already has, or assign it a fresh id — under a lock.

    The gate's verb (``req-grid-entity-natural-key-9`` / ``-13``; Issue# 594 - tap). The
    type's ``NATURAL_KEY`` names the constituting properties; ``payload`` is read against
    that declaration once (``constituting_properties``, beside the sentinel) and the
    same values key a transaction-scoped advisory lock, so two writers resolving the same
    source object serialise and the second finds what the first created. Then the generated
    search runs: zero matches assigns ``provisional`` (or a fresh UUIDv7), one match returns
    that row's id, more than one raises ``AmbiguousIdentity``
    for the caller to fail its whole batch on — the search never selects.

    Must run inside the caller's transaction (the batch's), so resolution and creation
    commit together; outside one the lock would release before the write. A ``KEYLESS``
    type has nothing to find and is always assigned. An *undeclared* type is refused:
    undeclared is never keyless (``req-grid-entity-natural-key-5``).

    Args:
        type_slug: Registered entity type slug.
        payload: The node payload the batch carries for this object.
        caller_context: Actor identity and batch scope.
        provisional: The id to assign when nothing is found (the importer's preflight
            mint), so ids stay stable across preflight and execution.

    Returns:
        IdentityResolution naming the id to write under and whether a row was found.

    Raises:
        ServiceValidationError: unknown type, undeclared key, or no open transaction.
        AmbiguousIdentity: more than one live row matches.

    TAP-IMPLEMENTS: req-grid-entity-natural-key@9b6b9bbcea40/f6f844059d20 (derivation) — the one
        place a source object's declared values become the id written under: the lock, the
        generated search and the assignment on a miss all happen here, inside the caller's
        transaction (acceptance -9, -13).
    """
    return _resolve_identity(type_slug, payload, provisional=provisional, dimensions=dimensions)


def _resolve_identity(
    type_slug: str,
    payload: Mapping[str, Any],
    *,
    provisional: str | uuid.UUID | None,
    dimensions: Mapping[str, Any] | None,
) -> IdentityResolution:
    """The body of :func:`resolve_identity`, for a caller already inside its gates (:func:`resolve_identities`)."""
    from tap_grid.natural_key import (
        AmbiguousIdentity,
        Keyless,
        constituting_properties,
        identity_lock_key,
        normalized_key_values,
    )
    from tap_grid.registry import get_model_class

    try:
        model_cls = cast(type[BaseModel], get_model_class(type_slug))
    except KeyError as exc:
        raise ServiceValidationError(f"Unknown entity type {type_slug!r}.") from exc
    declared = model_cls.NATURAL_KEY
    if declared is None:
        raise ServiceValidationError(
            f"{type_slug} declares no NATURAL_KEY, so a ref to it cannot be resolved: undeclared is "
            "never keyless (req-grid-entity-natural-key-5). Declare the constituting properties, or "
            "KEYLESS with a reason."
        )
    assigned = _coerce_uuid(provisional) if provisional is not None else None
    if assigned is None:
        assigned = uuid.uuid7()
    if isinstance(declared, Keyless):
        return IdentityResolution(entity_id=assigned, found=False, keyless=True)
    if not connection.in_atomic_block:
        raise ServiceValidationError(
            "resolve_identity must run inside the caller's transaction: its lock is transaction-scoped, "
            "so resolution and the write it precedes commit together."
        )
    # The type's own spelling before the lock, so two spellings of one new key take one lock (tap#1265).
    # A dimension entry reads the writer's dimension map, as the create would store it (-28).
    key_dimensions = model_cls.writer_key_dimensions(dimensions)
    try:
        properties = normalized_key_values(model_cls, constituting_properties(declared, payload, key_dimensions))
        key = identity_lock_key(type_slug, properties)
    except LookupError as exc:  # an undeclared or ambiguous key dimension (-29)
        raise ServiceValidationError(str(exc)) from exc
    if key is not None:
        claim_identity_keys([key])
    try:
        row = model_cls.find_existing(**properties)
    except (LookupError, ValueError) as exc:
        if isinstance(exc, AmbiguousIdentity):
            raise
        raise ServiceValidationError(str(exc)) from exc  # an ineligible key dimension (-29)
    if row is None:
        return IdentityResolution(entity_id=assigned, found=False, key=key)
    return IdentityResolution(entity_id=row.entity_id, found=True, key=key)


@requires_capability(READ_CAPABILITY, operation="find_by_natural_key")
def find_by_natural_key(
    type_slug: str,
    properties: Mapping[str, Any],
    *,
    caller_context: CallerContext | None = None,
) -> uuid.UUID | None:
    """The live row a node type's declared natural key names, or None. Never creates one.

    The read half of :func:`resolve_identity`: the same generated search over live rows, with no
    lock and no assignment, because a caller naming a node by key (an edge endpoint,
    ``req-grid-import-grift-edge-endpoints``) wants the node that exists and must never mint
    one. ``properties`` carries exactly the type's declared constituting properties.

    Args:
        type_slug: Registered node type slug; it must declare a ``NATURAL_KEY``.
        properties: The declared constituting values.
        caller_context: Actor identity.

    Returns:
        The live row's entity id, or None when no live row matches.

    Raises:
        ServiceValidationError: Unknown type, or a type that declares no natural key.
        AmbiguousIdentity: More than one live row matches.
    """
    return _find_by_natural_key(type_slug, properties)


def _find_by_natural_key(type_slug: str, properties: Mapping[str, Any]) -> uuid.UUID | None:
    """The body of :func:`find_by_natural_key`, for a caller already inside its gates (:func:`find_by_natural_keys`)."""
    from tap_grid.registry import get_model_class

    try:
        model_cls = cast(type[BaseModel], get_model_class(type_slug))
    except KeyError as exc:
        raise ServiceValidationError(f"Unknown entity type {type_slug!r}.") from exc
    if not isinstance(model_cls.NATURAL_KEY, tuple):
        raise ServiceValidationError(f"{type_slug} declares no NATURAL_KEY, so nothing can be found by key.")
    # Exactly the declared names, nothing else: no ORM lookup suffix or extra field reaches the
    # filter (find_existing enforces the same; this makes it the service's refusal).
    if set(properties) != set(model_cls.NATURAL_KEY):
        raise ServiceValidationError(
            f"{type_slug} is found by exactly {list(model_cls.NATURAL_KEY)}; got {sorted(properties)}."
        )
    from tap_grid.natural_key import AmbiguousIdentity

    try:
        row = model_cls.find_existing(**properties)
    except (LookupError, ValueError) as exc:
        if isinstance(exc, AmbiguousIdentity):
            raise
        raise ServiceValidationError(str(exc)) from exc  # an undeclared or ineligible key dimension (-29)
    return None if row is None else row.entity_id


@requires_capability(WRITE_CAPABILITY, operation="resolve_edge_identity")
@requires_capability(READ_CAPABILITY, operation="resolve_edge_identity")
def resolve_edge_identity(
    edge_type: str,
    from_id: str | uuid.UUID,
    to_id: str | uuid.UUID,
    properties: Mapping[str, Any],
    *,
    caller_context: CallerContext | None = None,
    provisional: str | uuid.UUID | None = None,
) -> EdgeIdentityResolution:
    """Find the live edge a relationship already has, or assign it a fresh id — under a lock.

    The edge counterpart of :func:`resolve_identity` (``req-grid-edge-identity``). The edge
    type's declaration (``req-grid-edge-identity-declaration``) names the discriminators; their
    values are read from ``properties`` once, an incomplete key is refused, and the same values
    with the type and both endpoint ids key a transaction-scoped advisory lock taken BEFORE the
    grid is read, so two writers of one relationship serialise and the second finds the first's
    edge. Then the search runs among live edges between those two endpoint ids: zero assigns
    ``provisional`` (or a fresh UUIDv7), one returns that edge's id, more than one raises
    ``AmbiguousIdentity``. A keyless type is locked on (type, source, target) and only checked
    for an existing live edge, which raises ``KeylessEdgeExists``. An undeclared type is
    reported, not refused: whether that fails the batch is the caller's switch
    (``ENFORCE_EDGE_IDENTITY_DECLARED``, warn mode until Issue# 928 - tap).

    Must run inside the caller's transaction, so resolution and the write commit together.
    Gated on ``grid.read`` as well as ``grid.write``: it reads the grid and tells the caller what
    it found (an id, or every candidate), so a caller that may write but not read is refused here
    whoever calls it, not only when the importer remembers to ask (``req-grid-edge-identity-13``).

    TAP-IMPLEMENTS: req-grid-edge-identity@004c13324b86/cbd79ca8131a (derivation) — the one place
        a relationship's declared identity becomes the id written under: incomplete-key refusal,
        the lock before any read, the bound search among live edges and the assignment on a
        miss all happen here, inside the caller's transaction.

    Args:
        edge_type: The edge type slug.
        from_id: The resolved source entity id.
        to_id: The resolved target entity id.
        properties: The edge's properties as the batch carries them.
        caller_context: Actor identity and batch scope.
        provisional: The id to assign when nothing is found (the importer's preflight mint).

    Returns:
        EdgeIdentityResolution naming the id to write under and what was decided.

    Raises:
        ServiceValidationError: No open transaction.
        IncompleteEdgeKey: A declared discriminator is absent, null or empty.
        KeylessEdgeExists: The type is keyless and the pair already has a live edge of it.
        AmbiguousIdentity: More than one live edge matches.
    """
    return _resolve_edge_identity(edge_type, from_id, to_id, properties, provisional=provisional)


def _resolve_edge_identity(
    edge_type: str,
    from_id: str | uuid.UUID,
    to_id: str | uuid.UUID,
    properties: Mapping[str, Any],
    *,
    provisional: str | uuid.UUID | None,
) -> EdgeIdentityResolution:
    """The body of :func:`resolve_edge_identity`, for a caller already inside its gates (:func:`resolve_edge_identities`)."""
    from tap_grid.edge_identity import (
        IncompleteEdgeKey,
        KeylessEdgeExists,
        edge_identity_values,
        edge_lock_key,
        find_live_edges,
        get_edge_identity,
        incomplete_paths,
    )
    from tap_grid.natural_key import AmbiguousIdentity

    assigned = _coerce_uuid(provisional) if provisional is not None else None
    if assigned is None:
        assigned = uuid.uuid7()
    # One endpoint, one spelling: the lock key and the search both read these canonical ids, so
    # two callers spelling one endpoint differently serialise on one lock.
    try:
        source, target = _coerce_uuid(from_id), _coerce_uuid(to_id)
    except ValueError as exc:
        raise ServiceValidationError("from_id and to_id must be entity UUIDs.") from exc
    if source is None or target is None:
        raise ServiceValidationError("from_id and to_id must be entity UUIDs.")
    identity = get_edge_identity(edge_type)
    if identity is None:
        return EdgeIdentityResolution(entity_id=assigned, found=False, undeclared=True)
    if not connection.in_atomic_block:
        raise ServiceValidationError(
            "resolve_edge_identity must run inside the caller's transaction: its lock is transaction-scoped, "
            "so resolution and the write it precedes commit together."
        )
    values = edge_identity_values(identity, properties)
    holes = incomplete_paths(values)
    if holes:
        raise IncompleteEdgeKey(edge_type, holes)
    key = edge_lock_key(edge_type, source, target, values)
    claim_identity_keys([key])
    rows = find_live_edges(edge_type, source, target, values)
    if identity.keyless:
        if rows:
            raise KeylessEdgeExists(edge_type, source, target, [row.entity_id for row in rows])
        return EdgeIdentityResolution(entity_id=assigned, found=False, keyless=True, key=key)
    if len(rows) > 1:
        raise AmbiguousIdentity(
            f"edge {edge_type}", {"from": str(from_id), "to": str(to_id), **values}, [row.entity_id for row in rows]
        )
    if not rows:
        return EdgeIdentityResolution(entity_id=assigned, found=False, key=key)
    return EdgeIdentityResolution(entity_id=rows[0].entity_id, found=True, key=key)


@requires_capability(READ_CAPABILITY, operation="find_edge_by_identity")
def find_edge_by_identity(
    edge_type: str,
    from_id: str | uuid.UUID,
    to_id: str | uuid.UUID,
    discriminators: Mapping[str, Any],
    *,
    caller_context: CallerContext | None = None,
) -> uuid.UUID | None:
    """The live edge a relationship names now, or None — under the identity lock. Never creates one.

    The read half of :func:`resolve_edge_identity`, for a caller that addresses a relationship
    rather than a row: a delete by identity (``req-grid-import-grift-edge-removal``) ends
    whichever live edge matches when it runs. The same lock is taken before the grid is read, so
    a delete by identity and a concurrent write of that relationship serialise. Only a type with
    a declared plain identity can be addressed this way: a keyless type has no identity to name,
    and an undeclared one has none yet. ``discriminators`` maps exactly the declared paths to
    their values; an absent, null or empty value is refused, never looked up.

    Args:
        edge_type: The edge type slug.
        from_id: The resolved source entity id.
        to_id: The resolved target entity id.
        discriminators: Each declared discriminator path and its value.
        caller_context: Actor identity.

    Returns:
        The live edge's entity id, or None when no live edge matches.

    Raises:
        ServiceValidationError: No open transaction, a type with no plain identity, a non-UUID
            endpoint, or discriminators other than exactly the declared paths.
        IncompleteEdgeKey: A declared discriminator is null or empty.
        AmbiguousIdentity: More than one live edge matches.
    """
    from tap_grid.edge_identity import (
        IncompleteEdgeKey,
        edge_lock_key,
        find_live_edges,
        get_edge_identity,
        incomplete_paths,
    )
    from tap_grid.natural_key import AmbiguousIdentity

    identity = get_edge_identity(edge_type)
    if identity is None or identity.keyless:
        state = "is keyless" if identity is not None else "declares no identity"
        raise ServiceValidationError(f"{edge_type} {state}, so no edge of it can be found by identity.")
    if set(discriminators) != set(identity.paths):
        raise ServiceValidationError(
            f"{edge_type} is found by exactly the discriminators {list(identity.paths)}; got {sorted(discriminators)}."
        )
    try:
        source, target = _coerce_uuid(from_id), _coerce_uuid(to_id)
    except ValueError as exc:
        raise ServiceValidationError("from_id and to_id must be entity UUIDs.") from exc
    if source is None or target is None:
        raise ServiceValidationError("from_id and to_id must be entity UUIDs.")
    if not connection.in_atomic_block:
        raise ServiceValidationError(
            "find_edge_by_identity must run inside the caller's transaction: its lock is transaction-scoped, "
            "so the match and what the caller does with it commit together."
        )
    values = {path: discriminators[path] for path in identity.paths}
    holes = incomplete_paths(values)
    if holes:
        raise IncompleteEdgeKey(edge_type, holes)
    claim_identity_keys([edge_lock_key(edge_type, source, target, values)])
    rows = find_live_edges(edge_type, source, target, values)
    if len(rows) > 1:
        raise AmbiguousIdentity(
            f"edge {edge_type}", {"from": str(source), "to": str(target), **values}, [row.entity_id for row in rows]
        )
    return rows[0].entity_id if rows else None


# ---------------------------------------------------------------------------
# Batched resolution (req-grid-import-grift-setresolve)
#
# The per-object verbs above each answer one object under one authorization. A batch names
# thousands, and each of those checks is a database query, so each of these twins answers all of
# one batch's objects of a kind under one authorization per capability per call (make-it-fast Q92b).
# Each object is still answered by its per-object verb's own body, so there is one search and one
# lock path; a single-statement set search is backlogged (Issue# 1449 - tap). Each returns, at every
# object's position, what its per-object verb would have returned, or the exception it would have
# raised, as a value. The caller reports the first failure in its own order, so the failure and its
# path are the ones the per-object loop would have reported (rule 2). Grid read is checked before
# grid write, the order a caller that authorised read first and then called the per-object verb met them.
# ---------------------------------------------------------------------------


@requires_capability(READ_CAPABILITY, operation="resolve_identities")
@requires_capability(WRITE_CAPABILITY, operation="resolve_identities")
def resolve_identities(
    lookups: Sequence[IdentityLookup], *, caller_context: CallerContext | None = None
) -> list[IdentityResolution | Exception]:
    """:func:`resolve_identity` for every object of a batch, authorised once per capability.

    Each object is answered by the per-object verb's own body, in order, so there is one search
    implementation and its answers are the per-object answers by construction. What the batch form
    removes is the per-object authorisation: ``grid.read`` and ``grid.write`` are checked once, at
    this call (``req-grid-import-grift-setresolve`` rule 3, make-it-fast Q92b). A single-statement
    set search is backlogged (Issue# 1449 - tap). Must run inside the caller's transaction, as the
    per-object verb must.

    Args:
        lookups: One :class:`IdentityLookup` per object.
        caller_context: Actor identity and batch scope.

    Returns:
        At each object's position, the :class:`IdentityResolution` :func:`resolve_identity` would
        return, or the ``ServiceValidationError`` / ``AmbiguousIdentity`` (or other exception) it
        would raise.

    TAP-IMPLEMENTS: req-grid-import-grift-setresolve@4c6901c04f04/728d354e4c47 (derivation) — the node half of the
        batched resolution: per-object answers under one authorisation per capability per call
        (rules 1, 3).
    """
    answers: list[IdentityResolution | Exception] = []
    for lookup in lookups:
        try:
            answers.append(
                _resolve_identity(
                    lookup.type_slug, lookup.payload, provisional=lookup.provisional, dimensions=lookup.dimensions
                )
            )
        except Exception as exc:  # noqa: BLE001 — returned to its object, raised by the caller in order
            answers.append(exc)
    return answers


@requires_capability(READ_CAPABILITY, operation="find_by_natural_keys")
def find_by_natural_keys(
    lookups: Iterable[tuple[str, Mapping[str, Any]]], *, caller_context: CallerContext | None = None
) -> list[uuid.UUID | None | Exception]:
    """:func:`find_by_natural_key` for many ``(type_slug, properties)`` at once. Never creates a row.

    Each pair is answered by the per-object verb's own body, under one ``grid.read`` authorisation
    for the call. ``lookups`` is read only after that authorisation, so a caller may pass a
    generator that reads its input lazily, and nothing it does runs for an actor without read.

    Returns:
        At each position, the live row's entity id, ``None`` when nothing matches, or the
        ``ServiceValidationError`` / ``AmbiguousIdentity`` :func:`find_by_natural_key` would raise.

    TAP-IMPLEMENTS: req-grid-import-grift-setresolve@4c6901c04f04/d48d0dd76142 (derivation) — the key-endpoint half
        of the batched resolution: one read authorisation for the batch's endpoints.
    """
    answers: list[uuid.UUID | None | Exception] = []
    for type_slug, properties in lookups:
        try:
            answers.append(_find_by_natural_key(type_slug, properties))
        except Exception as exc:  # noqa: BLE001 — returned to its object, raised by the caller in order
            answers.append(exc)
    return answers


@requires_capability(READ_CAPABILITY, operation="resolve_edge_identities")
@requires_capability(WRITE_CAPABILITY, operation="resolve_edge_identities")
def resolve_edge_identities(
    lookups: Sequence[EdgeIdentityLookup], *, caller_context: CallerContext | None = None
) -> list[EdgeIdentityResolution | Exception]:
    """:func:`resolve_edge_identity` for every relationship of a batch, authorised once per capability.

    Each relationship is answered by the per-object verb's own body, in order: its lock before any
    read, the bound search among live edges, the assignment on a miss. ``grid.read`` and
    ``grid.write`` are checked once, at this call. Must run inside the caller's transaction.

    Returns:
        At each position, the :class:`EdgeIdentityResolution` :func:`resolve_edge_identity` would
        return, or the exception it would raise (``ServiceValidationError``, ``IncompleteEdgeKey``,
        ``KeylessEdgeExists``, ``AmbiguousIdentity``).

    TAP-IMPLEMENTS: req-grid-import-grift-setresolve@4c6901c04f04/902a71045a79 (derivation) — the edge half of the
        batched resolution: per-relationship answers under one authorisation per capability per call
        (rules 1, 3).
    """
    answers: list[EdgeIdentityResolution | Exception] = []
    for lookup in lookups:
        try:
            answers.append(
                _resolve_edge_identity(
                    lookup.edge_type, lookup.from_id, lookup.to_id, lookup.properties, provisional=lookup.provisional
                )
            )
        except Exception as exc:  # noqa: BLE001 — returned to its object, raised by the caller in order
            answers.append(exc)
    return answers


@requires_capability(IMPORT_GRIFT_CAPABILITY, operation="existing_entity_ids")
def existing_entity_ids(
    targets: Iterable[str | uuid.UUID], *, caller_context: CallerContext | None = None
) -> set[uuid.UUID]:
    """The ids among ``targets`` that have an Entity row, live or tombstoned, in one query per chunk.

    The importer's create-or-replace decision for an explicitly addressed object, for a whole batch:
    the set form of its ``Entity.objects.filter(pk=…).exists()``. Not a search: like that check it
    recognises a tombstoned id, so an explicit id naming a tombstone still reaches the tombstone
    refusal, and never selects a create (``req-grid-import-grift-setresolve`` rule 1). Gated on
    ``grid.import_grift``, the capability the per-object check ran under.

    Raises:
        ValueError: A target is not a UUID.

    TAP-IMPLEMENTS: req-grid-import-grift-setresolve@4c6901c04f04/dd02ff6477c7 (derivation) — the existence half of
        the set-based resolution: one query for a batch's explicit ids, tombstones included.
    """
    from tap_grid.set_lookup import MAX_BIND_PARAMETERS

    ids = [uuid.UUID(str(target)) for target in targets]
    present: set[uuid.UUID] = set()
    for start in range(0, len(ids), MAX_BIND_PARAMETERS):
        present.update(
            Entity.objects.filter(pk__in=ids[start : start + MAX_BIND_PARAMETERS]).values_list("pk", flat=True)
        )
    return present


@requires_capability(READ_CAPABILITY, operation="get_node")
def get_node(target: str | uuid.UUID, *, caller_context: CallerContext | None = None) -> Any:
    """Return the typed domain node instance for the given entity UUID.

    Args:
        target: Entity UUID (str or uuid.UUID).

    Returns:
        The concrete typed model instance (e.g. Character, Location).

    Raises:
        ServiceNotFoundError: If no entity with that UUID exists, or the type is unknown.
        ServiceConstraintError: If the entity is an edge, not a node.
        ServiceValidationError: If target cannot be coerced to a UUID.
    """
    from tap_grid.registry import get_model_class

    entity_id = _coerce_uuid(target)
    if entity_id is None:
        raise ServiceValidationError("target must be a valid UUID.")
    entity = _load_entity_or_raise(entity_id)
    if entity.entity_type == "edge":
        raise ServiceConstraintError(f"Entity {entity_id} is an edge, not a node.")
    try:
        model_cls = get_model_class(entity.entity_type)
    except KeyError as exc:
        raise ServiceNotFoundError(f"Unknown entity type: '{entity.entity_type}'.") from exc
    try:
        return model_cls.objects.select_related("entity").get(entity_id=entity_id)
    except model_cls.DoesNotExist as exc:
        raise ServiceNotFoundError(f"Node {entity_id} not found.") from exc


@requires_capability(READ_CAPABILITY, operation="get_edge")
def get_edge(target: str | uuid.UUID, *, caller_context: CallerContext | None = None) -> Edge:
    """Return the Edge instance for the given entity UUID.

    Args:
        target: Entity UUID (str or uuid.UUID).

    Returns:
        The Edge instance.

    Raises:
        ServiceNotFoundError: If no edge with that UUID exists.
        ServiceValidationError: If target cannot be coerced to a UUID.
    """
    entity_id = _coerce_uuid(target)
    if entity_id is None:
        raise ServiceValidationError("target must be a valid UUID.")
    try:
        return Edge.objects.select_related("entity").get(entity_id=entity_id)
    except Edge.DoesNotExist as exc:
        raise ServiceNotFoundError(f"Edge {entity_id} not found.") from exc


@requires_capability(READ_CAPABILITY, operation="get_object")
def get_object(target: str | uuid.UUID, *, caller_context: CallerContext | None = None) -> Any:
    """Return the typed domain instance for the given entity UUID (node or edge).

    Dispatches to get_edge() for edge entities and get_node() for all others.

    Args:
        target: Entity UUID (str or uuid.UUID).

    Returns:
        The typed model instance.

    Raises:
        ServiceNotFoundError: If no entity with that UUID exists.
        ServiceValidationError: If target cannot be coerced to a UUID.
    """
    entity_id = _coerce_uuid(target)
    if entity_id is None:
        raise ServiceValidationError("target must be a valid UUID.")
    entity = _load_entity_or_raise(entity_id)
    if entity.entity_type == "edge":
        return get_edge(entity_id)
    return get_node(entity_id)


# ---------------------------------------------------------------------------
# Public discovery API
# ---------------------------------------------------------------------------


@requires_capability(DISCOVER_CAPABILITY, operation="list_node_types")
def list_node_types(*, caller_context: CallerContext | None = None) -> list[str]:
    """Return all registered node type slugs, sorted."""
    from tap_grid.registry import list_entity_types

    return list_entity_types()


@requires_capability(DISCOVER_CAPABILITY, operation="describe_node_type")
def describe_node_type(type_slug: str, *, caller_context: CallerContext | None = None) -> NodeTypeDescription:
    """Return a discovery description for a registered node type.

    Args:
        type_slug: Entity type slug (e.g. "character").

    Returns:
        NodeTypeDescription with schemas, hotlinks, and constraint edge types.

    Raises:
        ServiceNotFoundError: If the type slug is not registered.
    """
    from tap_grid.constraints import WILDCARD, get_constraints
    from tap_grid.registry import get_model_class

    try:
        model_cls = get_model_class(type_slug)
    except KeyError as exc:
        raise ServiceNotFoundError(f"Unknown entity type: '{type_slug}'.") from exc

    schemas: dict[str, Any] = dict(getattr(model_cls, "SERVICE_CRUD_SCHEMA", {}))
    hotlinks: list[dict[str, Any]] = list(getattr(model_cls, "HOTLINKS", []))

    constraints = get_constraints(type_slug)
    outbound: list[str] = []
    inbound: list[str] = []
    if constraints:
        if constraints.outbound:
            outbound = sorted(k for k in constraints.outbound if constraints.outbound[k] is not WILDCARD or True)
        if constraints.inbound:
            inbound = sorted(k for k in constraints.inbound if constraints.inbound[k] is not WILDCARD or True)

    return NodeTypeDescription(
        type_slug=type_slug,
        schemas=schemas,
        hotlinks=hotlinks,
        outbound_edge_types=outbound,
        inbound_edge_types=inbound,
    )


@requires_capability(DISCOVER_CAPABILITY, operation="list_edge_types")
def list_edge_types(*, caller_context: CallerContext | None = None) -> list[str]:
    """Return all registered edge type slugs, sorted."""
    from tap_grid.constraints import list_registered_edge_types

    return list_registered_edge_types()


@requires_capability(DISCOVER_CAPABILITY, operation="describe_edge_type")
def describe_edge_type(edge_type: str, *, caller_context: CallerContext | None = None) -> EdgeTypeDescription:
    """Return a discovery description for a registered edge type.

    Args:
        edge_type: Edge type slug (e.g. "LOCATED_IN").

    Returns:
        EdgeTypeDescription with allowed sources/targets and optional property schema.

    Raises:
        ServiceNotFoundError: If the edge type is not registered.
    """
    from tap_grid.constraints import WILDCARD, get_edge_property_schema, get_edge_type_constraints

    constraints = get_edge_type_constraints(edge_type)
    if constraints is None:
        raise ServiceNotFoundError(f"Unknown edge type: '{edge_type}'.")

    def _format_constraint(val: Any) -> list[str] | str:
        if val is WILDCARD:
            return "wildcard"
        if val is None or not val:
            return "none"
        assert isinstance(val, set)
        return sorted(val)

    return EdgeTypeDescription(
        edge_type=edge_type,
        allowed_sources=_format_constraint(constraints.sources),
        allowed_targets=_format_constraint(constraints.targets),
        property_schema=get_edge_property_schema(edge_type),
    )


@requires_capability(DISCOVER_CAPABILITY, operation="describe_service_capabilities")
def describe_service_capabilities(*, caller_context: CallerContext | None = None) -> ServiceCapabilities:
    """Return a top-level discovery description of the TAP service layer."""
    return ServiceCapabilities(
        node_types=list_node_types(),
        edge_types=list_edge_types(),
        write_verbs=[
            "create_node",
            "patch_node",
            "replace_node",
            "delete_node",
            "create_edge",
            "patch_edge",
            "replace_edge",
            "delete_edge",
        ],
        read_functions=[
            "get_object",
            "get_node",
            "get_edge",
            "resolve_entity",
            "entity_liveness",
            "list_node_types",
            "describe_node_type",
            "list_edge_types",
            "describe_edge_type",
        ],
    )


@requires_capability(WRITE_CAPABILITY, operation="create_edge")
def create_edge(
    from_entity: Entity,
    to_entity: Entity,
    edge_type: str,
    properties: dict[str, Any] | None = None,
    *,
    caller_context: CallerContext | None = None,
    batch_name: str | None = None,
    batch_description: str | None = None,
) -> Edge:
    """Create an Edge between two entities.

    The backing Entity for the Edge is auto-created by Edge.save(), named from the endpoints and
    the type (``Edge.get_name``). ``batch_name`` / ``batch_description`` name the batch this call
    mints (req-grid-service-batch-caller-name). An edge's name is derived today, and the spine
    re-syncs it on every save, so the old ``name`` parameter never survived the next save and was a
    second write outside the batch; it was removed (Issue# 957 - tap). Carrying a declared edge name
    is Issue# 743 - tap, and would ride the pipeline's own write.

    Raises InvalidEdgeError if either endpoint is itself an edge, or if the
    edge violates topology constraints.
    Raises EdgePropertyValidationError (via Edge.save()) if properties fail
    the registered schema for this edge type.

    Routing: this compatibility wrapper routes through ``write_batch`` (the
    ``create_edge`` verb), so the edge lands through the one write chokepoint
    like every other mutation — single transaction, unified validation, FLIP
    propagation, and the ``link`` provenance recorded by the pipeline's
    ``_record_provenance`` (no separate best-effort BatchEvent). The topology and
    edge-constraint pre-checks below run first so the legacy ``InvalidEdgeError``
    contract is preserved for callers that catch it; the
    nono (edge-as-endpoint) check precedes constraint validation. An internal-only
    edge type is refused here (req-grid-edge-internal); subsystem code uses
    ``_create_edge_internal``.
    """
    return _create_edge(
        from_entity,
        to_entity,
        edge_type,
        properties,
        caller_context=caller_context,
        batch_name=batch_name,
        batch_description=batch_description,
    )


def _create_edge(
    from_entity: Entity,
    to_entity: Entity,
    edge_type: str,
    properties: dict[str, Any] | None = None,
    *,
    caller_context: CallerContext | None = None,
    batch_name: str | None = None,
    batch_description: str | None = None,
    internal_only_bypass: bool = False,
) -> Edge:
    """The body ``create_edge`` and ``_create_edge_internal`` share; gated by its callers."""
    # Edges cannot connect to other edges (req-grid-edge-nono) — pre-checked here
    # to raise InvalidEdgeError (the pipeline would raise ServiceConstraintError).
    if from_entity.entity_type == "edge":
        raise InvalidEdgeError("Edges cannot have other edges as endpoints (from_entity is an edge).")
    if to_entity.entity_type == "edge":
        raise InvalidEdgeError("Edges cannot have other edges as endpoints (to_entity is an edge).")
    if not internal_only_bypass:
        _refuse_internal_edge_object(edge_type, "create_edge")

    _validate_edge_constraint(from_entity.entity_type, to_entity.entity_type, edge_type)

    payload: dict[str, Any] = {}
    if properties:
        payload["properties"] = properties

    op = WriteOperation(
        verb="create_edge",
        from_target=str(from_entity.id),
        to_target=str(to_entity.id),
        edge_type=edge_type,
        payload=payload,
    )
    batch_result = write_batch(  # TAP-AUTHZ-COV: gated by create_edge / _create_edge_internal
        [op],
        caller_context=caller_context,
        batch_name=batch_name,
        batch_description=batch_description,
        _internal_only_bypass=internal_only_bypass,
    )
    result = batch_result.results[0] if batch_result.results else None
    if result is None or not result.success or result.entity_id is None:
        errors = result.errors if result is not None else batch_result.errors
        detail = "; ".join(e.message for e in errors) or "edge creation failed"
        raise EdgePropertyValidationError(detail)

    return cast(Edge, Edge.objects.select_related("entity").get(entity_id=result.entity_id))


def _refuse_internal_edge_object(edge_type: str, verb: str) -> None:
    """The internal-only edge gate for ``create_edge``, which takes and returns Edge objects
    (req-grid-edge-internal-3).

    The pipeline's refusal, raised as ``InvalidEdgeError``: the refusal ``create_edge``'s callers
    already handle, where the pipeline verbs return ``unsupported_operation``. The pipeline refuses
    the write too; raising first keeps ``create_edge``'s one error contract.
    """
    try:
        _refuse_internal_edge_type(edge_type, verb, internal_only_bypass=False)
    except ServiceUnsupportedOperationError as exc:
        raise InvalidEdgeError(str(exc)) from exc


def _stored_instance(model_cls: Any, entity_id: object) -> Any:
    """The stored row of a node target, read for measurement only (nothing is saved). None for a create."""
    try:
        key = uuid.UUID(str(entity_id))
    except ValueError:
        return None
    return model_cls.all_objects.select_related("entity").filter(entity_id=key).first()


@requires_capability(IMPORT_GRIFT_CAPABILITY, operation="measure_stored_name")
def measure_stored_name(
    entity_type: object,
    entity_id: object,
    payload: dict[str, Any],
    *,
    partial: bool,
    removals: list[list[str]] | None,
    caller_context: CallerContext | None = None,
) -> tuple[object, str | None]:
    """The ``Entity.name`` the writer stores for a node record, or why it cannot be known.

    The writer stores ``get_name()`` of the row it writes. For a target that exists, that row is the
    stored row with the record laid over it (services/_impl.py loads it, then ``_apply_replace_keep``
    sets the submitted fields, the same for ``nodes`` and ``updates``). So this loads the stored row
    read-only and runs the writer's own steps on it: the explicit-null preparation, then
    ``_apply_replace_keep``. A target that does not exist is a create, which the writer builds fresh
    from the payload's concrete fields.

    Returns ``(name, None)`` when the name is known; ``(None, exception type name)`` when it cannot be
    computed, so the caller refuses the node; ``(None, None)`` when the writer refuses the record on its
    own (a refusal the preflight already reports), or the type is not registered here.
    """
    from tap_grid.registry import get_model_class

    if not isinstance(entity_type, str):
        return None, None
    try:
        model_cls: Any = get_model_class(entity_type)
    except KeyError:
        return None, None
    stored = _stored_instance(model_cls, entity_id)
    if stored is None:
        concrete = {field.name for field in model_cls._meta.concrete_fields}
        try:
            instance = model_cls()
            for key, value in payload.items():
                if key in concrete:
                    setattr(instance, key, value)
        except Exception as error:
            return None, type(error).__name__
        return _measured_name(instance)

    from tap_grid.exceptions import ServiceValidationError
    from tap_grid.services._impl import _apply_replace_keep, _prepare_null_payload, _verb_to_schema_key

    schema = model_cls.SERVICE_CRUD_SCHEMA.get(_verb_to_schema_key("replace_node"), {})
    prepared = _prepare_null_payload(payload, schema)
    reset = frozenset(key for key in payload if key not in prepared)
    try:
        _apply_replace_keep(stored, prepared, reset, partial=partial, remove=removals)
    except ServiceValidationError:
        return None, None
    return _measured_name(stored)


def _measured_name(instance: Any) -> tuple[object, str | None]:
    """The name an instance holding the raw payload values would store, measured as the writer measures it.

    The writer does not call ``get_name()`` on the raw values. It prepares the instance, validates it, and runs
    ``full_clean`` (services/_impl.py, the node write), and Django's ``full_clean`` converts each field to its
    Python type (an ISO string becomes a datetime) before the name is read. This runs the same steps with the same
    exclusions, so the name is read from the converted values. ``full_clean`` also runs ``validate_unique``, whose
    reads happen under the same ambient caller context the writer's own reads do.

    A validation error is not measured as a refusal here: the writer reports it, and it already refuses the record.
    The name is still read, so an over-length name keeps its schema-phase refusal and a converted value still
    reaches ``get_name()``. If the name cannot be read after a validation error, the result is ``(None, None)``, so
    the writer's own validation error, which names the invalid field, is the refusal. Any other failure returns its
    type name, so the caller refuses the node.
    """
    from functools import partial

    from django.core.exceptions import ValidationError as DjangoValidationError

    from tap_grid.write_classification import SYSTEM_MANAGED_FIELDS

    try:
        instance._prepare_for_write_checked()
    except Exception as error:
        return None, type(error).__name__
    invalid = False
    for check in (instance.full_validate, partial(instance.full_clean, exclude=sorted(SYSTEM_MANAGED_FIELDS))):
        try:
            check()
        except DjangoValidationError:
            invalid = True
        except Exception as error:
            return None, type(error).__name__
    try:
        return instance.get_name(), None
    except Exception as error:
        if invalid:
            return None, None
        return None, type(error).__name__
