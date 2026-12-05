"""The per-operation engine's write buffer (req-grid-service-batch-setbased rules 15 and 16).

`write_batch` runs one operation at a time. Some of the rows an operation writes are read back
by no later operation of the same batch, so they need not be written at their own operation.
The buffer holds them and writes them with one bulk call at each flush point. It holds the batch
events, the observe stamps and the history rows.

What makes this safe is rule 16: the buffer is flushed before anything can read it, and an
operation whose type has behaviour of its own (a hook override, a save receiver) is never
buffered at all. `TAP_GRID_WRITE_ENGINE=per_row` turns the buffer off, which is the pipeline as
it was, and the reference the differential test holds the buffered pipeline to.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, models, router, transaction
from django.db.models.signals import post_save, pre_save

logger = logging.getLogger(__name__)

# The values an observe stamp sets beside the ids it names: batch, write time, window start, end.
STAMP_SET_PARAMETERS = 4

# (entity ids, batch, write time, window start, window end) -> None
StampWriter = Callable[[list[Any], Any, Any, Any, Any], None]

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


def _is_accounted_for(receiver: Any, signal: Any, sender: Any) -> bool:
    """A receiver the pipeline accounts for itself, so it does not make a type's operations unbuffered.

    Three, each named here and nowhere else, and each only where it is connected by design:

    - simple-history's own recorder, connected to every tracked model's `post_save`;
    - `fill_history_row`, TAP's filler for the history row the recorder builds, on the two
      historical-record signals only;
    - `live_dimensions.invalidate_entity`, on the spine model only. It reads nothing from the
      grid: it drops an in-process cache, and only when the row is a Dimension's, a type that is
      never buffered anyway (it overrides `validate`).

    Any other receiver counts, and so does one of these found anywhere else: `invalidate_entity`
    connected for a typed model or for `BatchEvent` is not accounted for.
    """
    from simple_history.models import HistoricalRecords
    from simple_history.signals import post_create_historical_record, pre_create_historical_record

    from tap_grid.live_dimensions import invalidate_entity
    from tap_grid.models import Entity
    from tap_grid.spine_copies import fill_history_row

    recorder = getattr(receiver, "__self__", None)
    if isinstance(recorder, HistoricalRecords):
        # TAP's one recorder (`BASE_HISTORY`, declared on the abstract `BaseModel` and inherited
        # by every type), as its own `post_save` handler, on a `BaseModel` type that has a history
        # model. Any other recorder, any other method of this one, or this one on a model that is
        # not such a type, counts.
        from tap_grid.models import BASE_HISTORY, BaseModel

        return (
            recorder is BASE_HISTORY
            and signal is post_save
            and getattr(receiver, "__func__", None) is HistoricalRecords.post_save
            and isinstance(sender, type)
            and issubclass(sender, BaseModel)
            and getattr(getattr(sender, "history", None), "model", None) is not None
        )
    if receiver is invalidate_entity:
        return sender is Entity and signal is post_save
    if receiver is fill_history_row:
        return signal is pre_create_historical_record or signal is post_create_historical_record
    return False


def connected_receivers(signal: Any, sender: Any) -> list[str]:
    """The names of the receivers a send of `signal` from `sender` would reach, sorted.

    The receivers the pipeline accounts for itself are left out (`_is_accounted_for`).
    """
    sync, asynchronous = signal._live_receivers(sender)
    return sorted(
        _receiver_name(receiver)
        for receiver in (*sync, *asynchronous)
        if not _is_accounted_for(receiver, signal, sender)
    )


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
        # A recorder that tracks many-to-many fields writes their history rows straight after
        # the history row's save, and they point at it; that save must insert, not wait.
        from tap_grid.models import BASE_HISTORY

        if BASE_HISTORY.get_m2m_fields_from_model(model):
            return "history_m2m"
    return None


class FlushFailed(Exception):
    """A pending write failed when written on its own; `index` is its operation's position."""

    def __init__(self, index: int, verb: str, kind: str, entity_id: Any, cause: BaseException) -> None:
        super().__init__(f"the batch's record of {verb} on {entity_id} could not be written; nothing applied")
        self.index = index
        self.verb = verb
        # Which write failed: "event", "stamp" or "history". The unbuffered pipeline gives a
        # failed event its own error code and any other failed write the general one, and the
        # report of a buffered failure must carry the same code (rule 16).
        self.kind = kind
        self.entity_id = entity_id
        self.cause = cause


class WriteBuffer:
    """One `write_batch` call's pending writes, in the order the unbuffered pipeline issues them."""

    def __init__(self, stamp_writer: StampWriter) -> None:
        # The service pipeline's own stamp UPDATE, handed in: one definition for the stamp an
        # operation issues at once and the one this buffer issues for many rows.
        self._stamp_writer = stamp_writer
        # (operation index, verb, kind, payload), kind "history", "event" or "stamp", in the
        # order the pipeline issues them: an operation's history row with its save, then its
        # event, then its stamp.
        self._pending: list[tuple[int, str, str, Any]] = []
        # One write time per group of stamps that one UPDATE will write: (batch, window) -> time.
        self._stamp_times: dict[tuple[Any, Any, Any], Any] = {}
        # Entity ids with a write still in the buffer: a later operation on one flushes first.
        self._targets: set[Any] = set()
        self._index = -1
        self._verb = ""
        self._accepting = False
        self._history_model: Any = None
        self._own_behaviour: dict[type, str | None] = {}
        self.flushes = 0

    def start_operation(self, index: int) -> None:
        self._index = index
        self._verb = ""
        self._accepting = False

    def before_load(self, target_id: Any) -> None:
        """Called before the operation loads its target: flush if that object has a write pending.

        The load reads the row, and a later operation on the same object must read what the
        unbuffered pipeline would have stored by then (rule 16).
        """
        if target_id is not None and target_id in self._targets:
            self.flush()

    def before_endpoints(self, model: type) -> None:
        """Called before a new edge locks and loads its endpoints.

        An edge keeps the endpoint rows it loaded, and a hook or receiver of its own may read
        them (an endpoint's stored collection window, for one). When the edge model has such
        behaviour its operation flushes anyway; this brings that flush ahead of the load, so the
        endpoints are read as the unbuffered pipeline would have stored them. A plain edge reads
        only an endpoint's liveness and type, which nothing buffered changes, and does not flush.
        """
        if model not in self._own_behaviour:
            self._own_behaviour[model] = own_behaviour(model)
        if self._own_behaviour[model] is not None:
            self.flush()

    def before_write(self, verb: str, model: type) -> None:
        """Called once the operation's type is known and before its hooks run.

        Flushes when this operation must see, or must land after, what is pending (rule 16), and
        settles whether this operation's own writes may wait in the buffer.
        """
        if model not in self._own_behaviour:
            self._own_behaviour[model] = own_behaviour(model)
        plain = verb in BUFFERED_VERBS and self._own_behaviour[model] is None
        if not plain:
            self.flush()
        self._verb = verb
        self._accepting = plain
        self._history_model = getattr(getattr(model, "history", None), "model", None) if plain else None

    @property
    def accepting(self) -> bool:
        return self._accepting

    def add_event(self, verb: str, event: Any) -> None:
        self._pending.append((self._index, verb, "event", event))
        self._targets.add(event.entity_id)

    def takes_history(self, row: Any) -> bool:
        """Whether this history row's insert may wait: the recorder's own, for this operation's type.

        The limits `own_behaviour` checks (receivers, many-to-many history) were checked for the
        operation's type, so only that type's history row is taken. The recorder's insert is
        known by the mark `fill_history_row` sets when the recorder sends
        `pre_create_historical_record`; a history row some other code saves has none. A row a
        database router would send anywhere but the batch's own database is not taken either.
        """
        if not self._accepting or type(row) is not self._history_model:
            return False
        if not getattr(row, "_tap_recorder_insert", False):
            return False
        return bool(router.db_for_write(type(row), instance=row) == DEFAULT_DB_ALIAS)

    def add_history(self, row: Any) -> None:
        """Hold a history row the recorder built and filled at its operation; inserted at the next flush.

        The recorder copies the object's values by reference, so a JSON value is the object's
        own dict or list. It is copied here, so the row holds what the operation gave it even
        if the object is changed in place before the flush.
        """
        for field in row._meta.concrete_fields:
            value = row.__dict__.get(field.attname)
            if isinstance(value, dict | list):
                row.__dict__[field.attname] = copy.deepcopy(value)
        self._pending.append((self._index, self._verb, "history", row))
        self._targets.add(getattr(row, "entity_id", None))

    def add_stamp(self, entity_id: Any, observed_by: Any, start: Any, end: Any) -> Any:
        """Hold the observe stamp of a re-observed-unchanged object; returns the time it will carry.

        Stamps of one batch that share a collection window are written by one `UPDATE`, so they
        share one write time, taken when the first of them is buffered. The caller puts the same
        time on the object in memory, so what an operation reports is what the row will hold.
        """
        from django.utils import timezone

        key = (observed_by, start, end)
        if key not in self._stamp_times:
            self._stamp_times[key] = timezone.now()
        when = self._stamp_times[key]
        self._pending.append((self._index, self._verb, "stamp", (entity_id, observed_by, when, start, end)))
        self._targets.add(entity_id)
        return when

    def __len__(self) -> int:
        return len(self._pending)

    def flush(self) -> None:
        """Write everything pending. Raises `FlushFailed` naming the first operation whose write fails.

        The buffers are written in bulk, events then stamps, inside one savepoint. If anything in
        it fails, the savepoint is undone and every pending write is issued on its own, in the
        order the unbuffered pipeline issues them: the first that fails names the operation. If
        none fails, the failure belonged to a bulk statement and not to any row; the rows stand,
        as `per_row` would have written them, and the bulk failure is logged (maintainer ruling
        Q153a). That pass is the only second attempt.
        """
        # Nothing is taken after a flush until the next operation's own writes begin
        # (`before_write`): a row saved between a flush and that point is written at once.
        self._accepting = False
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        self._stamp_times = {}
        self._targets = set()
        self.flushes += 1
        try:
            with transaction.atomic():
                _write_in_bulk(pending, self._stamp_writer)
            return
        except Exception as bulk_failure:
            for index, verb, kind, payload in pending:
                try:
                    with transaction.atomic():
                        _write_one(kind, payload, self._stamp_writer)
                except Exception as row_failure:
                    entity_id = payload[0] if kind == "stamp" else payload.entity_id
                    raise FlushFailed(index, verb, kind, entity_id, row_failure) from row_failure
            logger.warning(
                "[7c1e] a bulk flush of %d pending writes failed and each was then written singly: %r",
                len(pending),
                bulk_failure,
            )


def _events_per_statement() -> int:
    """Rows per insert: under the bind-parameter bound, one value per column per row."""
    from tap_grid.models import BatchEvent
    from tap_grid.set_lookup import MAX_BIND_PARAMETERS

    return max(1, MAX_BIND_PARAMETERS // len(BatchEvent._meta.concrete_fields))


def _write_in_bulk(pending: list[tuple[int, str, str, Any]], stamp_writer: StampWriter) -> None:
    from tap_grid.models import BatchEvent
    from tap_grid.set_lookup import MAX_BIND_PARAMETERS

    events = [payload for _index, _verb, kind, payload in pending if kind == "event"]
    if events:
        BatchEvent.objects.bulk_create(events, batch_size=_events_per_statement())
    # One UPDATE per (batch, collection window, write time), and per chunk of ids under the bound.
    groups: dict[tuple[Any, Any, Any, Any], list[Any]] = {}
    for _index, _verb, kind, payload in pending:
        if kind == "stamp":
            entity_id, observed_by, when, start, end = payload
            groups.setdefault((observed_by, when, start, end), []).append(entity_id)
    # The statement also binds the four values it sets, so a chunk of ids leaves room for them.
    ids_per_statement = max(1, MAX_BIND_PARAMETERS - STAMP_SET_PARAMETERS)
    for (observed_by, when, start, end), entity_ids in groups.items():
        for first in range(0, len(entity_ids), ids_per_statement):
            stamp_writer(entity_ids[first : first + ids_per_statement], observed_by, when, start, end)
    # History rows last, one insert per history model (and per chunk), in operation order within
    # each. The rows were built and filled at their own operations; nothing is derived here.
    by_model: dict[Any, list[Any]] = {}  # history model class -> its rows
    for _index, _verb, kind, payload in pending:
        if kind == "history":
            by_model.setdefault(type(payload), []).append(payload)
    for model, rows in by_model.items():
        per_statement = max(1, MAX_BIND_PARAMETERS // len(model._meta.concrete_fields))
        # On the database the rows were admitted for (`takes_history`), named, so that a router
        # asked again without a row cannot send them outside the batch's transaction.
        model._default_manager.using(DEFAULT_DB_ALIAS).bulk_create(rows, batch_size=per_statement)


def _write_one(kind: str, payload: Any, stamp_writer: StampWriter) -> None:
    if kind == "event":
        payload.save(force_insert=True)
    elif kind == "history":
        # Past the buffer: the stock insert, as the recorder would have issued it.
        models.Model.save(payload, force_insert=True, using=DEFAULT_DB_ALIAS)
    else:
        entity_id, observed_by, when, start, end = payload
        stamp_writer([entity_id], observed_by, when, start, end)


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
