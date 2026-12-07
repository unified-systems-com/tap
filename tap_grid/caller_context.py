"""CallerContext — the typed carrier for actor identity and batch scope.

Every public service-layer function accepts a CallerContext. It carries:
  - user: the acting named actor. Under the on-by-default service-boundary
    enforcement (req-tap-auth-policy), a public read/write requires a named actor;
    `user=None` is rejected (MissingActor). System-initiated work runs as a named
    program actor (tap_bootloader / tap_cares.collector / tap_cares.scheduler), never None.
    The field may be None only below the service boundary (model-level saves,
    migrations) and is resolved/inherited from the active context where possible.
  - batch_id: an existing batch scope to join (None means the service layer generates one)

A module-level ContextVar holds the active CallerContext so that BaseModel.save()
can read batch_id without requiring a signature change to Django's save() machinery.

A second ContextVar carries the deferred-hotlink-check queue used by multi-op
batches to push hotlink validation past the per-row save (where edges from the
same batch have not yet landed) to the post-loop / pre-commit consistency phase.
See req-grid-hotlink-deferred and req-grid-service-batch-precommit-consistency.

See: req-grid-service-pipeline-context
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    # Typed against Django's AbstractUser base, not the concrete tap_auth.User —
    # the grid caller context stays generic over AUTH_USER_MODEL
    # (req-tap-auth-user-model-5).
    from django.contrib.auth.models import AbstractUser

    from tap_grid.models import BaseModel

class _Inherit:
    """Sentinel: ``scope_ceiling`` was not passed, so it follows the active context for the same user."""

    def __repr__(self) -> str:
        return "<inherit>"


_INHERIT: Final = _Inherit()

_caller_context: contextvars.ContextVar[CallerContext | None] = contextvars.ContextVar(
    "caller_context",
    default=None,
)


@dataclass(frozen=True)
class CallerContext:
    """Typed carrier for actor identity and batch scope.

    Frozen to prevent accidental mutation inside the write pipeline.

    Attributes:
        user: The acting named actor. A public service read/write requires a
            non-None actor under the on-by-default enforcement; `None` is rejected
            at the boundary (system work uses a named program actor). None remains
            valid only below the service layer (model-level saves).
        batch_id: An existing batch scope to join. None means the service
            layer will generate a new batch_id for this operation.
        batch_name: The name a batch minted under this context carries, when the
            write itself passes none (req-grid-service-batch-label-required). A
            boundary that binds a context for a known purpose — the test harness,
            a program actor's scope — labels its writes once here instead of at
            every call. Ignored when the write joins an existing batch.
        batch_description: The description that goes with `batch_name`.
        batch_metadata: Keys the `metadata` of a batch minted for this context carries
            (req-grid-service-batch-caller-metadata). Read only from the context the write
            resolves: the one it was passed, or the ambient one when it was passed none. Ignored
            when the write joins an existing batch, as `batch_name` is. A key an owner has reserved
            (`reserve_batch_metadata_keys`) is refused unless that owner's
            `supplying_reserved_batch_metadata` scope is open.
        scope_ceiling: The capabilities an OAuth bearer request's token was granted, or ``None`` for
            every other caller. When set, ``tap_auth.policy`` allows a capability only if the actor
            holds it AND it is in the ceiling (req-tap-auth-oauth-scopes; owner rulings 2026-12-06,
            Q7a, and Q7b amending Q72a for exactly this one field). A context derived from another
            caller's identity carries its ceiling forward; dropping it would widen what a token reaches.
            Not passing it means *inherit*: a context built for the same user as the active context takes
            that context's ceiling, and one for any other user takes ``None``. Pass ``None`` explicitly only
            for a caller that is truly unscoped.
    """

    user: AbstractUser | None = None
    batch_id: str | None = None
    batch_name: str | None = None
    batch_description: str | None = None
    batch_metadata: Mapping[str, Any] | None = None
    scope_ceiling: frozenset[str] | None = cast("frozenset[str] | None", _INHERIT)

    def __post_init__(self) -> None:
        # A context built for the same person as the active one keeps the active one's ceiling unless a
        # ceiling is passed explicitly. Code that rebuilds a context from the caller's user (write_batch,
        # the GRIFT gate, ...) therefore cannot widen a token by forgetting to copy it; a context for a
        # different actor (a program actor) starts with none (owner rulings Q7, Q8a; SC1).
        if cast(object, self.scope_ceiling) is _INHERIT:
            object.__setattr__(self, "scope_ceiling", _ambient_ceiling_for(self.user))


def _ambient_ceiling_for(user: Any) -> frozenset[str] | None:
    """The active context's ceiling when ``user`` is the active context's user, else ``None``."""
    ambient = _caller_context.get()
    if ambient is None or user is None or ambient.user is None:
        return None
    same = ambient.user is user or (
        getattr(ambient.user, "pk", None) is not None and getattr(ambient.user, "pk", None) == getattr(user, "pk", None)
    )
    return ambient.scope_ceiling if same else None


def get_caller_context() -> CallerContext | None:
    """Return the active CallerContext for the current execution context, or None."""
    return _caller_context.get()


def set_caller_context(ctx: CallerContext | None) -> None:
    """Set the active CallerContext for the current execution context."""
    _caller_context.set(ctx)


def require_caller_context() -> CallerContext:
    """Return the active CallerContext, or raise if none is bound.

    TAP-IMPLEMENTS: req-grid-service-pipeline-context@11973e376a32/2b5d5a28e5ff (derivation) — the one
        accessor for request identity. A route consumes this rather than rebuilding a
        context from `request.user`; two definitions of "who is calling" on an
        authorization surface is how the predicates silently diverged.

    The accessor for **request-scoped** code (API routes, web views): the context
    bound by `CallerContextMiddleware` is the single source of request identity,
    so a route consumes it rather than rebuilding one from `request.user`. Four
    hand-rolled rebuilders previously did the latter with a *different*
    authenticated-vs-anonymous predicate than the middleware's — two definitions
    of "who is calling" on an authorization surface (the 2026-08 derive-the-same-
    fact-twice audit, finding #4).

    Fails closed: a real request always has a context (the middleware binds one
    for every request, `user=None` for anonymous), so an unbound context means
    the code ran outside the middleware — a wiring bug that must be loud, never
    silently papered over with an invented identity.

    Raises:
        NoCallerContextError: No CallerContext is bound in this execution context.
    """
    ctx = _caller_context.get()
    if ctx is None:
        from tap_grid.exceptions import NoCallerContextError

        raise NoCallerContextError(
            "no active CallerContext — request-scoped code must run under "
            "CallerContextMiddleware, which binds the request's identity "
            "(req-grid-service-pipeline-context)"
        )
    return ctx


# ---------------------------------------------------------------------------
# Reserved batch metadata keys (req-grid-service-batch-caller-metadata)
# ---------------------------------------------------------------------------
#
# A batch's `metadata` holds keys that are a subsystem's own statement about the batch: which run
# wrote it, under which configuration revision. The subsystem that owns such a key reserves it
# here, by name, when its app loads. The grid imports no owner. Its own keys, the ones grid code
# writes on or reads off a batch as the grid's statement, are reserved below under `tap_grid`.
#
# A `CallerContext.batch_metadata` naming a reserved key is refused, whoever the caller is, unless
# the key's owner has opened `supplying_reserved_batch_metadata` around the write. That scope is
# the same kind of door as `below_pipeline_write(name)`: a named, deliberate act in the owner's own
# code, found by a search for its name. It guards against a component setting core's key by
# mistake or by habit; it is not an anti-forgery control against code in the same process.

_reserved_batch_metadata_keys: dict[str, str] = {}

_reserved_batch_metadata_owner: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "reserved_batch_metadata_owner",
    default=None,
)


def reserve_batch_metadata_keys(owner: str, keys: Iterable[str]) -> None:
    """Reserve batch `metadata` keys for `owner`; the same owner reserving a key again changes nothing.

    Raises:
        ValueError: `owner` or a key is empty, or a key is already reserved by another owner.
    """
    if not isinstance(owner, str) or not owner:
        raise ValueError("a reserved batch metadata key needs a named owner")
    wanted = list(keys)
    for key in wanted:
        if not isinstance(key, str) or not key:
            raise ValueError(f"a reserved batch metadata key is a non-empty string; got {key!r}")
        held_by = _reserved_batch_metadata_keys.get(key)
        if held_by is not None and held_by != owner:
            raise ValueError(f"batch metadata key {key!r} is already reserved by {held_by!r}; {owner!r} cannot take it")
    for key in wanted:
        _reserved_batch_metadata_keys[key] = owner


# The grid's own batch metadata keys, reserved when this module loads. No grid code opens
# `supplying_reserved_batch_metadata(GRID_BATCH_KEYS_OWNER)`: the grid writes each of these on the
# batch row itself, below the pipeline, never through a caller context.
#
# - `write_engine`: which engine wrote the batch and why (`services._impl._record_write_engine`);
# - `candidates`, `completeness`, `verdicts`: the reconcile records (`tap_grid.candidates`,
#   `tap_grid.completeness`, `tap_grid.falsifiers` / `tap_grid.reconcile`);
# - `reconcile_config`: the run's reconcile configuration the grid reads (`reconcile.RUN_CONFIG_KEY`),
#   set by the opener of a lifecycle batch through `create_batch`;
# - `removals`: the hard-deleted rows the grid reads off a batch (`tap_grid.batch.batch_counts`).
#
# `tap_grid/tests/test_batch_caller_metadata.py` holds each module's own constant to this tuple.
GRID_BATCH_KEYS_OWNER = "tap_grid"
GRID_BATCH_METADATA_KEYS = (
    "write_engine",
    "candidates",
    "completeness",
    "verdicts",
    "reconcile_config",
    "removals",
)
reserve_batch_metadata_keys(GRID_BATCH_KEYS_OWNER, GRID_BATCH_METADATA_KEYS)


def reserved_batch_metadata_keys() -> dict[str, str]:
    """Each reserved batch `metadata` key and the owner that reserved it (a copy)."""
    return dict(_reserved_batch_metadata_keys)


@contextlib.contextmanager
def supplying_reserved_batch_metadata(owner: str) -> Iterator[None]:
    """While open, a context's `batch_metadata` may carry the keys `owner` reserved, and no other owner's.

    For the owner's own code, around the one call that mints the batch its statement belongs on.

    Raises:
        ValueError: `owner` has reserved no key.
    """
    if owner not in _reserved_batch_metadata_keys.values():
        raise ValueError(f"{owner!r} has reserved no batch metadata key; there is nothing for it to supply")
    token = _reserved_batch_metadata_owner.set(owner)
    try:
        yield
    finally:
        _reserved_batch_metadata_owner.reset(token)


# What PostgreSQL's `jsonb` refuses although Python encodes it, each observed against PostgreSQL 18
# (2026-12-05) with the encoder's own output:
#   - U+0000 in a string or a key, at any depth (the database says "\u0000 cannot be converted to text");
#   - a surrogate code point in a string or a key: in a Python `str` one is always unpaired, and
#     `jsonb` takes a surrogate escape only as half of a pair;
#   - an integer of more than 131072 digits ("value overflows numeric format": `numeric` holds
#     that many before the decimal point; 10**131072 - 1 is stored and 10**131072 is refused).
# Stored as given, also observed: other control characters, noncharacters, an astral character,
# a 400-digit integer, the smallest float, negative zero, an empty key, 900 levels of nesting.
# The largest float (1e308) is stored and reads back as the integer 10**308. This is a statement about the database's own limits, not a ceiling of TAP's.
_JSONB_NUMERIC_DIGITS = 131072
_jsonb_integer_bound: list[int] = []


def _jsonb_refusal(value: Any) -> str:
    """What in `value` (already known to encode as JSON) `jsonb` would refuse, or "" when nothing.

    Walks every mapping key, every string and every integer, at any depth, with an explicit stack.
    Names the kind of value and never the value itself.
    """
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                return "a string or key containing U+0000 (NUL)"
            if any("\ud800" <= char <= "\udfff" for char in item):
                return "a string or key containing an unpaired surrogate"
        elif isinstance(item, bool):
            continue
        elif isinstance(item, int):
            if not _jsonb_integer_bound:
                _jsonb_integer_bound.append(10**_JSONB_NUMERIC_DIGITS)
            if abs(item) >= _jsonb_integer_bound[0]:
                return f"an integer of more than {_JSONB_NUMERIC_DIGITS} digits"
        elif isinstance(item, Mapping):
            stack.extend(key for key in item if isinstance(key, str))
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return ""


def checked_batch_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A context's `batch_metadata` as a plain dict, or None when it carries none; refused if it may not be set.

    Raises:
        TypeError: the value is not a mapping with string keys, or holds a value the batch's JSON
            column cannot store: one the column's encoder refuses, or one the database's `jsonb`
            refuses although it encodes (`_jsonb_refusal`).
        ReservedBatchMetadataKeyError: it names a reserved key outside that key's owner's scope.
    """
    if metadata is None:
        return None
    if not isinstance(metadata, Mapping) or any(not isinstance(key, str) for key in metadata):
        raise TypeError("CallerContext.batch_metadata is a mapping with string keys")
    # Encoded here as the batch's own column would encode it, so a value that cannot be stored is
    # refused before anything is written, and not when the batch is minted, part-way into the
    # write. NaN and the infinities are refused too: Python's encoder emits them, and they are not
    # JSON the database accepts. No size and no depth is checked.
    import json

    from tap_grid.models import Batch

    try:
        json.dumps(dict(metadata), cls=Batch._meta.get_field("metadata").encoder, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise TypeError(
            f"CallerContext.batch_metadata holds a value a batch's metadata cannot store as JSON ({exc}); "
            "nothing was written (req-grid-service-batch-caller-metadata)"
        ) from None
    unstorable = _jsonb_refusal(metadata)
    if unstorable:
        raise TypeError(
            f"CallerContext.batch_metadata holds {unstorable}, which a batch's metadata cannot store as JSON "
            "in the database; nothing was written (req-grid-service-batch-caller-metadata)"
        )
    supplying = _reserved_batch_metadata_owner.get()
    refused = sorted(
        key
        for key in metadata
        if key in _reserved_batch_metadata_keys and _reserved_batch_metadata_keys[key] != supplying
    )
    if refused:
        from tap_grid.exceptions import ReservedBatchMetadataKeyError

        raise ReservedBatchMetadataKeyError(
            f"batch_metadata sets {', '.join(refused)}, reserved for "
            f"{', '.join(sorted({_reserved_batch_metadata_keys[key] for key in refused}))}; a caller does not set a "
            "reserved batch metadata key (req-grid-service-batch-caller-metadata)"
        )
    return dict(metadata)


# ---------------------------------------------------------------------------
# Deferred hotlink check queue (req-grid-hotlink-deferred)
# ---------------------------------------------------------------------------
#
# Carried separately from CallerContext because CallerContext is frozen. The
# queue holds BaseModel instance references — the same instances that the
# per-op pipeline validated and saved. Holding the instance (rather than just
# entity_id) lets the drain re-run validate_hotlinks() directly without an
# extra DB roundtrip and side-steps the fresh-create-id-is-unset case (the
# pipeline assigns entity_id during save, so by drain time the instance carries
# the assigned id). When the ContextVar is None the deferred mode is inactive
# and validate_hotlinks() runs inline as defined in req-grid-hotlink-validation.

_pending_hotlink_checks: contextvars.ContextVar[list[Any] | None] = contextvars.ContextVar(
    "pending_hotlink_checks",
    default=None,
)


def start_deferred_hotlink_checks() -> contextvars.Token[list[Any] | None]:
    """Activate deferred-hotlink mode for the current execution context.

    Subsequent calls to validate_hotlinks() enqueue the instance instead of
    validating inline. Returns a Token suitable for reset_deferred_hotlink_checks().
    Nested re-entry overwrites with a fresh empty queue; the returned Token
    preserves the previous queue (if any) on reset.
    """
    return _pending_hotlink_checks.set([])


def reset_deferred_hotlink_checks(token: contextvars.Token[list[Any] | None]) -> None:
    """Restore the prior deferred-hotlink state (typically: None / inactive)."""
    _pending_hotlink_checks.reset(token)


def is_deferring_hotlinks() -> bool:
    """Return True iff deferred-hotlink mode is active for this context."""
    return _pending_hotlink_checks.get() is not None


def enqueue_deferred_hotlink_check(instance: BaseModel) -> None:
    """Append an instance to the deferred-hotlink queue.

    No-op if deferred mode is not active (defensive — callers should check
    is_deferring_hotlinks() before calling, but validate_hotlinks() relies on
    this safety to keep the inline path branch-free).
    """
    queue = _pending_hotlink_checks.get()
    if queue is None:
        return
    queue.append(instance)


def drain_deferred_hotlink_checks() -> list[Any]:
    """Return the current deferred queue and deactivate deferred mode.

    The returned list is the queue's content at call time. The ContextVar is
    set to None so the deferred mode is OFF after the drain: any further
    validate_hotlinks() calls (in particular, the ones the drain itself makes
    when re-validating each instance) run inline against the now-current edge
    set rather than feeding back into the queue we just drained.

    The surrounding write_batch frame still owns the start/reset token pair,
    so reset_deferred_hotlink_checks(token) at the end restores the prior
    (typically None) state cleanly.
    """
    queue = _pending_hotlink_checks.get()
    if queue is None:
        return []
    _pending_hotlink_checks.set(None)
    return queue
