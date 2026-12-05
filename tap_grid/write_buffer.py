"""The per-operation engine's write buffer (req-grid-service-batch-setbased rules 15 and 16).

`write_batch` runs one operation at a time. Some of the rows an operation writes are read back
by no later operation of the same batch, so they need not be written at their own operation.
The buffer holds them and writes them with one bulk call at each flush point. Today it holds the
batch events; the observe stamps and the history rows join it in their own changes.

What makes this safe is rule 16: the buffer is flushed before anything can read it, and an
operation whose type has behaviour of its own (a hook override, a save receiver) is never
buffered at all. `TAP_GRID_WRITE_ENGINE=per_row` turns the buffer off, which is the pipeline as
it was, and the reference the differential test holds the buffered pipeline to.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models.signals import post_save, pre_save

logger = logging.getLogger(__name__)

ENGINE_SETTING = "TAP_GRID_WRITE_ENGINE"
ENGINE_AUTO = "auto"
ENGINE_PER_OPERATION = "per_operation"
ENGINE_PER_ROW = "per_row"
ENGINE_SET = "set"
ENGINES = (ENGINE_AUTO, ENGINE_PER_OPERATION, ENGINE_PER_ROW, ENGINE_SET)

# The verbs whose event may wait in the buffer. A delete, a retirement and a cascade write their
# own events and history at once, and those must land after the rows of the operations before them.
BUFFERED_VERBS = frozenset({"create_node", "create_edge", "replace_node", "replace_edge", "patch_node", "patch_edge"})

# The persistence and validation hooks rule 2 names. A type that overrides one may read the grid
# from it, so it must see what the unbuffered pipeline would have written by then.
HOOKS = (
    "save",
    "delete",
    "validate",
    "clean",
    "full_validate",
    "full_clean",
    "prepare_for_write",
    "validate_unique",
    "validate_constraints",
)

_ACTIVE: ContextVar[WriteBuffer | None] = ContextVar("tap_grid_write_buffer", default=None)


def write_engine() -> str:
    """The configured engine. An unknown value is a configuration error, never a silent default."""
    value = getattr(settings, ENGINE_SETTING, ENGINE_AUTO)
    if value not in ENGINES:
        raise ImproperlyConfigured(f"{ENGINE_SETTING} must be one of {', '.join(ENGINES)}; it is {value!r}.")
    return str(value)


def _receiver_name(receiver: Any) -> str:
    module = getattr(receiver, "__module__", "") or ""
    name = getattr(receiver, "__qualname__", None) or getattr(receiver, "__name__", None) or repr(receiver)
    return f"{module}.{name}" if module else str(name)


def _is_accounted_for(receiver: Any) -> bool:
    """A receiver the pipeline accounts for itself, so it does not make a type's operations unbuffered.

    Three, each named here and nowhere else:

    - simple-history's own recorder, connected to every tracked model's `post_save`;
    - `fill_history_row`, TAP's filler for the history row the recorder builds;
    - `live_dimensions.invalidate_entity`, on the spine model. It reads nothing from the grid: it
      drops an in-process cache, and only when the row is a Dimension's, a type that is never
      buffered anyway (it overrides `validate`).

    Any other receiver, core's or a plugin's, counts.
    """
    from simple_history.models import HistoricalRecords

    from tap_grid.live_dimensions import invalidate_entity
    from tap_grid.spine_copies import fill_history_row

    if isinstance(getattr(receiver, "__self__", None), HistoricalRecords):
        return True
    return receiver is invalidate_entity or receiver is fill_history_row


def connected_receivers(signal: Any, sender: Any) -> list[str]:
    """The names of the receivers a send of `signal` from `sender` would reach, sorted.

    The receivers the pipeline accounts for itself are left out (`_is_accounted_for`).
    """
    sync, asynchronous = signal._live_receivers(sender)
    return sorted(_receiver_name(receiver) for receiver in (*sync, *asynchronous) if not _is_accounted_for(receiver))


def event_receiver() -> str | None:
    """The first receiver a per-row insert of a batch event would reach, or None.

    `bulk_create` sends neither `pre_save` nor `post_save`, so while one is connected for
    `BatchEvent` the batch is not buffered (rule 16).
    """
    from tap_grid.models import BatchEvent

    for signal in (pre_save, post_save):
        names = connected_receivers(signal, BatchEvent)
        if names:
            return names[0]
    return None


def _hook_base(model: type) -> type:
    from tap_grid.models import BaseModel, Edge

    return Edge if issubclass(model, Edge) else BaseModel


def own_behaviour(model: type) -> str | None:
    """Why operations on `model` are not buffered, or None when they may be.

    A hook rule 2 names that the type overrides, or a receiver connected for one of the rows the
    operation saves (the typed row, the spine row, the history row), runs inside the operation and
    may read the grid. Read from the class and from the connected receivers each time it is
    asked, as rule 2 reads them, not from a list kept by hand. The receivers the pipeline
    accounts for itself are the three `_is_accounted_for` names.
    """
    base = _hook_base(model)
    for hook in HOOKS:
        if getattr(model, hook, None) is not getattr(base, hook, None):
            return f"hook:{hook}"
    # The operation saves three rows, each sending signals: the typed row, its spine row and its
    # history row. A receiver on any of them runs inside the operation.
    from simple_history.signals import post_create_historical_record, pre_create_historical_record

    from tap_grid.models import Entity

    history = getattr(getattr(model, "history", None), "model", None)
    for sender in (model, Entity, history):
        if sender is None:
            continue
        for signal in (pre_save, post_save):
            names = connected_receivers(signal, sender)
            if names:
                return f"receiver:{names[0]}"
    if history is not None:
        for signal in (pre_create_historical_record, post_create_historical_record):
            names = connected_receivers(signal, history)
            if names:
                return f"receiver:{names[0]}"
    return None


class FlushFailed(Exception):
    """A pending write failed when written on its own; `index` is its operation's position."""

    def __init__(self, index: int, verb: str, entity_id: Any, cause: BaseException) -> None:
        super().__init__(f"the batch's record of {verb} on {entity_id} could not be written; nothing applied")
        self.index = index
        self.verb = verb
        self.entity_id = entity_id
        self.cause = cause


class WriteBuffer:
    """One `write_batch` call's pending writes, in operation order."""

    def __init__(self) -> None:
        # (operation index, verb, unsaved BatchEvent)
        self._events: list[tuple[int, str, Any]] = []
        # Entity ids with a write still in the buffer: a later operation on one flushes first.
        self._targets: set[Any] = set()
        self._index = -1
        self._accepting = False
        self._own_behaviour: dict[type, str | None] = {}
        self.flushes = 0

    def start_operation(self, index: int) -> None:
        self._index = index
        self._accepting = False

    def before_write(self, verb: str, model: type, target_id: Any) -> None:
        """Called once the operation's type and target are known and before its hooks run.

        Flushes when this operation must see, or must land after, what is pending (rule 16), and
        settles whether this operation's own event may wait in the buffer.
        """
        if model not in self._own_behaviour:
            self._own_behaviour[model] = own_behaviour(model)
        plain = verb in BUFFERED_VERBS and self._own_behaviour[model] is None
        if not plain or (target_id is not None and target_id in self._targets):
            self.flush()
        self._accepting = plain

    @property
    def accepting(self) -> bool:
        return self._accepting

    def add_event(self, verb: str, event: Any) -> None:
        self._events.append((self._index, verb, event))
        self._targets.add(event.entity_id)

    def __len__(self) -> int:
        return len(self._events)

    def flush(self) -> None:
        """Write everything pending. Raises `FlushFailed` naming the first operation whose write fails.

        One bulk insert, inside a savepoint. If it fails, the savepoint is undone and the pending
        rows are written one at a time in operation order: the first that fails names the
        operation. If none fails, the failure belonged to the bulk statement and not to any row;
        the rows stand, as `per_row` would have written them, and the bulk failure is logged
        (maintainer ruling Q153a). That pass is the only second attempt.
        """
        if not self._events:
            return
        from tap_grid.models import BatchEvent
        from tap_grid.set_lookup import MAX_BIND_PARAMETERS

        pending, self._events = self._events, []
        self._targets = set()
        self.flushes += 1
        events = [event for _index, _verb, event in pending]
        # Chunked under the bind-parameter bound, one value per column per row.
        per_statement = MAX_BIND_PARAMETERS // len(BatchEvent._meta.concrete_fields)
        try:
            with transaction.atomic():
                BatchEvent.objects.bulk_create(events, batch_size=per_statement)
            return
        except Exception as bulk_failure:
            for index, verb, event in pending:
                try:
                    with transaction.atomic():
                        event.save(force_insert=True)
                except Exception as row_failure:
                    raise FlushFailed(index, verb, event.entity_id, row_failure) from row_failure
            logger.warning(
                "[7c1e] a bulk insert of %d batch events failed and every row was then written singly: %r",
                len(pending),
                bulk_failure,
            )


def active() -> WriteBuffer | None:
    return _ACTIVE.get()


class buffering:
    """Context manager: make `buffer` the active one for the operations run inside it."""

    def __init__(self, buffer: WriteBuffer | None) -> None:
        self._buffer = buffer
        self._token: Any = None

    def __enter__(self) -> WriteBuffer | None:
        self._token = _ACTIVE.set(self._buffer)
        return self._buffer

    def __exit__(self, *exc_info: object) -> None:
        _ACTIVE.reset(self._token)
