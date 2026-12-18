"""TAP History service — minimal plumbing for the history system.

History is a standalone capability independent of FLIP and perspective.
It records durable change timelines for domain objects.

Architecture notes:
- Every concrete BaseModel subclass gets history tracking via the
  TapHistoricalRecords manager declared on the abstract BaseModel, unless the
  type opts out with ``TRACK_HISTORY = False`` (req-grid-history-optout).
- Actor information is threaded through the history user context here;
  call set_history_user(user) at the start of request handling.
- One subject's timeline (``timeline()``, req-grid-history-timeline) and many
  subjects' timelines (``timelines()``, req-grid-history-timelines) are built,
  and both take the time bounds and filters of req-grid-history-query as
  keyword arguments (``as_of``, ``recorded_after``, ``event_window``,
  ``actors``, ``batch_ids``) rather than through separate functions.

History Scope Configuration:
  Per-model enablement is built (req-grid-history-optout): a type that declares
  ``TRACK_HISTORY = False`` gets no Historical<Type> model, table, manager or
  signal handlers. Retention policy (revision-count and time-based) and any
  per-app or grid-wide setting remain backlogged under req-grid-history-scope.
"""

from __future__ import annotations

import contextvars
import copy
import datetime as dt
import decimal
import json
import uuid
import weakref
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django.db import models
from simple_history.models import HistoricalRecords

from tap_grid.event_time import EVENT_PRECISIONS, overlaps

if TYPE_CHECKING:
    # Generic over AUTH_USER_MODEL — not the concrete tap_auth.User
    # (req-tap-auth-user-model-5).
    from django.contrib.auth.models import AbstractUser


_history_user: contextvars.ContextVar[AbstractUser | None] = contextvars.ContextVar(
    "history_user",
    default=None,
)


def _get_history_user(instance: object = None, **kwargs: object) -> AbstractUser | None:
    """Return the current history user from context.

    Signature matches django-simple-history's get_user callback:
        get_user(instance, **kwargs)

    Args:
        instance: The model instance being saved (passed by DSH).
        **kwargs: Additional kwargs from DSH (ignored).
    """
    return _history_user.get()


def get_history_user() -> AbstractUser | None:
    """Return the current history user from context.

    Public getter for application code (e.g. batch service) that needs the
    current actor without going through the DSH callback signature.
    """
    return _history_user.get()


def set_history_user(user: AbstractUser | None) -> None:
    """Set the current user for history context.

    Call this at the start of authenticated request handling so that
    history entries carry actor identity. Clear (set to None) on teardown.
    """
    _history_user.set(user)


class HistoryNotTracked(LookupError):
    """Raised when history is asked of a type that declares ``TRACK_HISTORY = False``.

    A type without history has no timeline, which is not the same as an empty one: an
    empty result would read as "never changed". Consumers that can answer without
    history check :func:`is_history_enabled` first; consumers that cannot raise this
    (req-grid-history-optout-4).
    """

    def __init__(self, model_class: type) -> None:
        name = getattr(model_class, "ENTITY_TYPE", model_class.__name__)
        super().__init__(f"no history for this type: {name} declares TRACK_HISTORY = False (req-grid-history-optout).")
        self.model_class = model_class


class HistoricalBatchRecord(models.Model):
    """The base every history model is built on: the batch that produced each history row.

    Until Issue# 1288 - tap a history row's ``batch_id`` was copied from the typed row's own
    ``batch_id``, which every save stamped. The typed column is gone (the spine's batch pointers
    replaced it, ``req-grid-entity-batch-pointers``), and the pointers name only the last writer,
    so the version-to-batch association lives on the history row alone (Issue# 896 - tap). The
    field is declared exactly as the copied one was, so the history tables keep their column and
    their rows, and no history migration changes. It is set when the row is written, from the
    batch in the caller's context (``tap_grid.spine_copies.fill_history_row``); empty where a write
    ran with no batch.

    It also carries the event time each version had (``req-grid-history-event-time``, Issue# 1374 -
    tap): the spine keeps no history, so without these columns a history row could not say what the
    event time was at its version. They are history-only, declared as on ``Entity``
    (``req-grid-entity-event-time``), set by the same receiver, and never copied onto a typed row.
    """

    batch_id = models.CharField(
        max_length=36,
        blank=True,
        default="",
        db_index=True,
        help_text="UUIDv7 of the batch this change was included in.",
    )
    # Indexed as on Entity, for window search (req-grid-history-event-time rule 7). The kind is the
    # `tap.time` entry of the row's `spine_dimensions`.
    event_start = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        db_index=True,
        help_text="When the thing happened, or began to hold, at this version. Inclusive. Empty when no time was derived.",
    )
    event_end = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When it stopped holding, at this version. Exclusive. Equal to `event_start` for an exact moment; "
            "empty when no end was derived."
        ),
    )
    event_precision = models.CharField(  # noqa: DJ001
        max_length=8,
        null=True,
        blank=True,
        editable=False,
        choices=[(level, level) for level in EVENT_PRECISIONS],
        help_text=(
            "How exact the source value was at this version: year, month, day or second. Coarser than second "
            "means the stored pair is the interval the unit covers."
        ),
    )

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Insert the history row, or hand it to the write buffer when one is taking this operation's rows.

        simple-history's recorder builds the row at the operation that saved the object, sends
        ``pre_create_historical_record`` (so ``fill_history_row`` has set its copies, event time and
        batch) and then calls this. Inside a buffered ``write_batch`` operation the insert waits:
        the buffer writes the batch's history rows together, each still holding the values, the
        history date and the copies its own operation gave it
        (``req-grid-service-batch-setbased`` rule 15). Everywhere else, and for a save that names a
        database, this is the stock save.
        """
        from tap_grid import write_buffer

        buffer = write_buffer.active()
        # Only the recorder's plain insert of the operation's own history row waits. A save
        # that names a database or passes anything else, a row some other code saves, and a
        # row of any other model are written at once, as they would be with no buffer.
        plain = not args and not {key for key, value in kwargs.items() if value is not None}
        if buffer is not None and plain and self._state.adding and buffer.takes_history(self):
            buffer.add_history(self)
            return
        super().save(*args, **kwargs)


#: Which builder made each history model, kept outside the generated class's namespace so a field
#: of any name can never be shadowed by the mark (req-grid-history-fields-1).
_HISTORY_BUILDERS: weakref.WeakKeyDictionary[type, HistoricalRecords] = weakref.WeakKeyDictionary()


def history_builder(history_model: Any) -> HistoricalRecords | None:
    """The builder that made ``history_model``, or ``None`` when TAP's builder did not make it."""
    try:
        return _HISTORY_BUILDERS.get(history_model)
    except TypeError:
        return None


class TapHistoricalRecords(HistoricalRecords):
    """``HistoricalRecords`` that honours a per-model ``TRACK_HISTORY`` declaration.

    Declared once on the abstract ``BaseModel`` with ``inherit=True``, simple-history
    builds a ``Historical<Type>`` model for every concrete subclass when that subclass's
    ``class_prepared`` signal fires (``HistoricalRecords.finalize``). simple-history has
    no per-subclass exclusion for an inherited manager, so this skips ``finalize`` for a
    subclass whose ``TRACK_HISTORY`` is false: no history model, no table in the
    migration state, no ``history`` descriptor and no save/delete signal handlers. Every
    other sender goes through the stock ``finalize`` unchanged, so a type that does not
    opt out gets exactly the history model it had before (req-grid-history-optout-2).
    """

    def finalize(self, sender: type, **kwargs: Any) -> None:
        """Build ``sender``'s history model unless it declares ``TRACK_HISTORY = False``.

        TAP-IMPLEMENTS: req-grid-history-optout@a19446d5c253/d68de3c234c5 (derivation) — the one place a type's history model is built or withheld
        """
        if sender is not self.cls and not getattr(sender, "TRACK_HISTORY", True):
            return
        super().finalize(sender, **kwargs)

    def create_history_model(self, model: Any, inherited: bool) -> Any:
        """Build the history model and record on it which builder built it (req-grid-history-fields-1).

        The reserved names :func:`history_reserved_names` reads are this builder's, so the field
        check applies them only to a history model that carries this mark.
        """
        history_model = super().create_history_model(model, inherited)
        _HISTORY_BUILDERS[history_model] = self
        return history_model


def is_history_enabled(model_class: type) -> bool:
    """Return True if history tracking is enabled for a model class.

    History is determined by the presence of a django-simple-history
    HistoricalRecords manager (``history`` attribute) on the class. Every
    concrete BaseModel subclass has one unless it declares
    ``TRACK_HISTORY = False`` (req-grid-history-optout), in which case
    TapHistoricalRecords never attaches it.
    """
    return hasattr(model_class, "history")


# ---------------------------------------------------------------------------
# Agreement check (req-grid-history-optout-9)
# ---------------------------------------------------------------------------

#: The three places a node type's history status is visible, as named in a disagreement.
_DECLARED = "class"  # the model class's TRACK_HISTORY — the authority
_RECORDED = "row"  # EntityType.track_history — a record stamped at registration
_BUILT = "model"  # a Historical<Type> model exists (is_history_enabled)


@dataclass(frozen=True)
class HistoryAgreementProblem:
    """One node type whose class, catalog row and history model do not agree.

    ``recorded`` is ``None`` when the type has no ``EntityType`` row: the in-code registry and
    the catalog are different populations (see ``tap_grid.health``), so a missing row is not a
    disagreement and never produces a problem on its own.
    """

    entity_type: str
    declared: bool
    recorded: bool | None
    has_history_model: bool
    disagreements: tuple[str, ...]

    def __str__(self) -> str:
        pairs = ", ".join(self.disagreements)
        return (
            f"{self.entity_type}: TRACK_HISTORY={self.declared}, "
            f"EntityType.track_history={self.recorded}, Historical model "
            f"{'present' if self.has_history_model else 'absent'} ({pairs})"
        )


def history_agreement_problems(*, recorded: Mapping[str, bool] | None = None) -> list[HistoryAgreementProblem]:
    """Every registered node type whose history status disagrees between its three homes.

    For each concrete type in the entity-model registry, compares the class's
    ``TRACK_HISTORY`` (the declaration), its ``EntityType.track_history`` (the record
    registration stamps from the class), and whether a ``Historical<Type>`` model exists
    (:func:`is_history_enabled`, what every history consumer actually checks). Returns the
    mismatches, sorted by type; an empty list means all three agree everywhere.

    ``recorded`` maps slug to ``track_history`` for the catalog rows; ``None`` reads them from
    ``EntityType``. The read is an ordinary ORM read: a caller with no actor (the health
    probe) wraps the call in ``unguarded_read()``.

    TAP-IMPLEMENTS: req-grid-history-optout@a19446d5c253/780f543f2798 (enforcement) — the one comparison of class, catalog row and history model
    """
    from tap_grid.models import EntityType, EntityTypeKind
    from tap_grid.registry import get_model_class, list_entity_types

    if recorded is None:
        recorded = dict(EntityType.objects.exclude(kind=EntityTypeKind.EDGE).values_list("slug", "track_history"))

    problems: list[HistoryAgreementProblem] = []
    for slug in list_entity_types():
        cls = get_model_class(slug)
        meta = getattr(cls, "_meta", None)
        if meta is not None and meta.abstract:
            continue
        declared = bool(getattr(cls, "TRACK_HISTORY", True))
        row = recorded.get(slug)
        built = is_history_enabled(cls)
        disagreements: list[str] = []
        if declared != built:
            disagreements.append(f"{_DECLARED} vs {_BUILT}")
        if row is not None and row != declared:
            disagreements.append(f"{_RECORDED} vs {_DECLARED}")
        if row is not None and row != built:
            disagreements.append(f"{_RECORDED} vs {_BUILT}")
        if disagreements:
            problems.append(
                HistoryAgreementProblem(
                    entity_type=slug,
                    declared=declared,
                    recorded=row,
                    has_history_model=built,
                    disagreements=tuple(disagreements),
                )
            )
    return problems


# ---------------------------------------------------------------------------
# Every field reaches history (req-grid-history-fields)
# ---------------------------------------------------------------------------


def history_reserved_names(model: Any) -> frozenset[str]:
    """The names a history model built for ``model`` defines itself, read from the live builder.

    django-simple-history builds a ``Historical<Type>`` by copying the model's fields and then
    overwriting them with its own attributes (``HistoricalRecords.get_extra_fields``: ``instance``,
    ``instance_type``, ``next_record``, ``history_date`` and the rest); the history base adds its
    own columns (:class:`HistoricalBatchRecord`). A model field with one of these names is replaced
    on the history model with no error. The set is asked of the builder for this model, never
    listed here, so a library upgrade that adds a name is covered. Each returned field is copied
    before its column name is derived, so the builder's own field objects are never changed.
    """
    from tap_grid.models import BASE_HISTORY

    extra = BASE_HISTORY.get_extra_fields(model, {})
    names = set(extra)
    for name, value in extra.items():
        if isinstance(value, models.Field):
            probe = copy.copy(value)
            probe.set_attributes_from_name(name)
            names.add(probe.attname)
    names |= {f.name for f in HistoricalBatchRecord._meta.get_fields()}
    names |= {f.attname for f in HistoricalBatchRecord._meta.concrete_fields}
    return frozenset(names)


@dataclass(frozen=True)
class HistoryFieldProblem:
    """One model whose fields do not all reach its history model."""

    model: str
    history_model: str
    missing: tuple[str, ...]
    reserved: tuple[str, ...]

    def __str__(self) -> str:
        parts = []
        if self.missing:
            parts.append(f"not on {self.history_model}: {', '.join(self.missing)}")
        if self.reserved:
            parts.append(f"named as the history model's own attribute: {', '.join(self.reserved)}")
        return f"{self.model}: field(s) {'; '.join(parts)}"


def history_field_problems(models_to_check: Iterable[Any] | None = None) -> list[HistoryFieldProblem]:
    """Every model with a history model that does not record all of the model's own fields.

    For each concrete model with a history manager, found by the attribute simple-history records
    on the model (every installed one when ``models_to_check`` is ``None``), compares the model's
    concrete fields with the concrete fields of the history model actually built, by column name
    (``attname``, so a foreign key's ``_id`` column is compared as the column it is). A field is
    ``missing`` when the history model has no column of its column name, whatever built it. For a
    history model ``BASE_HISTORY`` built (:func:`history_builder`), a field
    is also ``reserved`` when its name or column name is one that builder defines itself
    (:func:`history_reserved_names`): its column holds the builder's value, not the model's. A
    history model another builder made is checked for missing columns only, since its own names
    are not known here. A field the history manager excludes on purpose (``excluded_fields``) is
    not reported. It reads the built classes, not source text.

    TAP-IMPLEMENTS: req-grid-history-fields@fc94542e7c7b/70e50b09901f (enforcement) — the one comparison of a model's fields with its history model's
    """
    if models_to_check is None:
        from django.apps import apps

        models_to_check = apps.get_models()

    problems: list[HistoryFieldProblem] = []
    for model in models_to_check:
        meta: Any = getattr(model, "_meta", None)
        manager_name = getattr(meta, "simple_history_manager_attribute", None)
        if manager_name and not meta.abstract and any(f.name == manager_name for f in meta.concrete_fields):
            # A field under the manager's own name hides the manager, so no history model is reachable at all.
            problems.append(
                HistoryFieldProblem(
                    model=meta.label, history_model=f"(manager `{manager_name}`)", missing=(), reserved=(manager_name,)
                )
            )
            continue
        history_model = getattr(getattr(model, manager_name, None), "model", None) if manager_name else None
        if history_model is None or model._meta.abstract:
            continue
        from tap_grid.models import BASE_HISTORY

        excluded = set(getattr(history_model, "_history_excluded_fields", None) or ())
        columns = {f.attname for f in history_model._meta.concrete_fields}
        own = [f for f in model._meta.concrete_fields if f.name not in excluded]
        missing = tuple(sorted(f.name for f in own if f.attname not in columns))
        reserved: tuple[str, ...] = ()
        if history_builder(history_model) is BASE_HISTORY:
            reserved_names = history_reserved_names(model)
            reserved = tuple(
                sorted(
                    f.name
                    for f in own
                    if f.name not in missing and (f.name in reserved_names or f.attname in reserved_names)
                )
            )
        if missing or reserved:
            problems.append(
                HistoryFieldProblem(
                    model=model._meta.label,
                    history_model=history_model._meta.label,
                    missing=missing,
                    reserved=reserved,
                )
            )
    return sorted(problems, key=lambda p: p.model)


# ---------------------------------------------------------------------------
# TAP History Service Adapter
# ---------------------------------------------------------------------------


class HistoryService:
    """TAP history service adapter for a model instance.

    Wraps the current history backend (django-simple-history) with a
    stable TAP API so the rest of the codebase never couples directly
    to DSH internals. Backend can be swapped without changing call sites.

    Usage::

        from tap_grid.history import get_history_service
        svc = get_history_service(my_dimension_instance)
        records = svc.raw_records()  # DSH queryset, for low-level use

    ``timeline()`` delegates to the module-level :func:`timeline`
    (req-grid-history-timeline), time bounds and filters included
    (req-grid-history-query). There is no ``between``, ``latest_before`` or
    ``as_of`` method: those are the ``recorded_after`` and ``as_of`` bounds of
    the one read, never a second read path (req-grid-history-query rule 11).
    """

    def __init__(self, instance: Any) -> None:
        self._instance = instance

    def is_enabled(self) -> bool:
        """Return True if history is enabled for this instance's model."""
        return is_history_enabled(self._instance.__class__)

    def raw_records(self) -> Any:
        """Return the django-simple-history queryset for this instance.

        Ordered newest-first by history_date (TAP transaction time).

        Raises:
            HistoryNotTracked: the model declares ``TRACK_HISTORY = False``. An
                untracked type has no timeline, and an empty list would read as
                "never changed" (req-grid-history-optout-4).

        Note: Use this only when you need DSH internals directly. Higher-level
        callers should prefer the composable query methods when they are
        implemented (time-travel pass).
        """
        if not self.is_enabled():
            raise HistoryNotTracked(self._instance.__class__)
        return self._instance.history.all()

    def timeline(
        self,
        fields: Iterable[str] | None = None,
        *,
        as_of: dt.datetime | None = None,
        recorded_after: dt.datetime | None = None,
        event_window: tuple[dt.datetime, dt.datetime] | None = None,
        actors: Iterable[Any] | None = None,
        batch_ids: Iterable[Any] | None = None,
    ) -> Timeline:
        """This instance's timeline: :func:`timeline` for the bound instance (req-grid-history-timeline).

        The time bounds and filters are :func:`timeline`'s (req-grid-history-query).
        """
        return timeline(
            self._instance,
            fields=fields,
            as_of=as_of,
            recorded_after=recorded_after,
            event_window=event_window,
            actors=actors,
            batch_ids=batch_ids,
        )


# ---------------------------------------------------------------------------
# One subject's timeline (req-grid-history-timeline)
# ---------------------------------------------------------------------------

CHANGE_CREATED = "created"
CHANGE_CHANGED = "changed"
CHANGE_RETIRED = "retired"

# simple-history's history_type markers.
_HISTORY_CREATE = "+"
_HISTORY_DELETE = "-"


@dataclass(frozen=True)
class HistoryEntry:
    """One version of a subject, as its history row recorded it."""

    version: int
    recorded_at: dt.datetime
    change: str
    actor: int | str | None
    batch_id: str | None
    event_start: dt.datetime | None
    event_end: dt.datetime | None
    event_precision: str | None
    values: dict[str, Any]
    changed: list[str]

    def as_row(self) -> dict[str, Any]:
        """This entry as one flat row keyed by the field names above."""
        return {
            "version": self.version,
            "recorded_at": self.recorded_at,
            "change": self.change,
            "actor": self.actor,
            "batch_id": self.batch_id,
            "event_start": self.event_start,
            "event_end": self.event_end,
            "event_precision": self.event_precision,
            "values": dict(self.values),
            "changed": list(self.changed),
        }


@dataclass(frozen=True)
class Timeline:
    """One node's or edge's versions in write order (req-grid-history-timeline)."""

    subject_id: str
    entity_type: str
    recorded_versions: int
    expected_versions: int
    complete: bool
    # Whether the subject existed at ``as_of``, or at the read when no ``as_of`` was given
    # (req-grid-history-query rules 5 and 6).
    present: bool
    entries: list[HistoryEntry] = field(default_factory=list)

    @property
    def first(self) -> HistoryEntry | None:
        """The first of ``entries``, or ``None`` when there are none (req-grid-history-query-11)."""
        return self.entries[0] if self.entries else None

    @property
    def last(self) -> HistoryEntry | None:
        """The last of ``entries``, or ``None`` when there are none (req-grid-history-query-11).

        With ``as_of`` and no other bound or ``fields``, this is the version in force at ``as_of``
        (req-grid-history-query rule 4).
        """
        return self.entries[-1] if self.entries else None

    def rows(self) -> list[dict[str, Any]]:
        """The entries as flat rows: the shape a module Search returns."""
        return [entry.as_row() for entry in self.entries]


def _json_ready(value: Any) -> Any:
    """A stored value as JSON-ready data: ids and decimals as strings, times as ISO 8601."""
    if isinstance(value, (uuid.UUID, decimal.Decimal)):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, dict):
        return {str(k): _json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(v) for v in value]
    return value


def _differs(a: Any, b: Any) -> bool:
    """Two JSON-ready values differ as JSON, not as Python: ``true`` and ``1`` are different values."""
    return json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True)


def _own_fields(model_cls: type) -> list[Any]:
    """The type's own concrete fields, in field order: not the pk, the spine link or BaseModel's bookkeeping."""
    from tap_grid.models import BaseModel

    infrastructure = {f.name for f in BaseModel._meta.local_fields}
    return [
        f
        for f in model_cls._meta.concrete_fields  # type: ignore[attr-defined]
        if not f.primary_key and f.name not in infrastructure
    ]


def _authorize_history_read() -> None:
    """Rule 7: the bound caller holds ``grid.read_history`` and ``grid.read``, or ``PermissionDenied`` naming it."""
    from django.core.exceptions import PermissionDenied

    from tap_auth import policy
    from tap_auth.capabilities import READ_CAPABILITY, READ_HISTORY_CAPABILITY
    from tap_auth.errors import AuthzError
    from tap_grid.caller_context import get_caller_context

    ctx = get_caller_context()
    for capability in (READ_HISTORY_CAPABILITY, READ_CAPABILITY):
        try:
            policy.authorize(ctx, capability, operation="history timeline")
        except AuthzError as exc:
            raise PermissionDenied(f"a history timeline needs {capability}: {exc}") from exc


def _subject(subject: Any) -> tuple[type, str]:
    """Rule 4 and the call: the subject's model class and entity id. An unknown id raises ``LookupError``."""
    from tap.db_aliases import SEARCH_READONLY
    from tap_grid.models import BaseModel, Entity
    from tap_grid.registry import get_model_class

    if isinstance(subject, BaseModel):
        return type(subject), str(subject.entity_id)
    try:
        entity_id = subject if isinstance(subject, uuid.UUID) else uuid.UUID(str(subject))
    except ValueError as exc:
        raise LookupError(f"no entity with id {subject!r}: not an entity id") from exc
    entity_type = (
        Entity.objects.using(SEARCH_READONLY).filter(pk=entity_id).values_list("entity_type", flat=True).first()
    )
    if entity_type is None:
        raise LookupError(f"no entity with id {entity_id}")
    return get_model_class(entity_type), str(entity_id)


def _wanted_fields(model_cls: type, own: list[Any], fields: Iterable[str] | None) -> set[str] | None:
    """Rule 2: the names to filter on, or ``ValueError`` naming a field the type does not have."""
    if fields is None:
        return None
    wanted = set(fields)
    unknown = sorted(wanted - {f.name for f in own})
    if unknown:
        raise ValueError(
            f"not a field of {getattr(model_cls, 'ENTITY_TYPE', model_cls.__name__)}: {', '.join(unknown)}"
        )
    return wanted


def _identity_key(value: Any) -> Any:
    """An actor or batch id as the entries hold it: a UUID as its string, anything else as it is."""
    return str(value) if isinstance(value, uuid.UUID) else value


def _zoned(name: str, value: Any) -> dt.datetime:
    """A bound as a zoned ``datetime`` in UTC, or ``ValueError`` naming it (req-grid-history-query rule 8).

    It is converted to UTC so that two bounds compare as instants: Python compares two values that
    share a ``tzinfo`` by wall time and ignores ``fold``, which misorders the repeated hour of a
    daylight-saving rollback.
    """
    if not isinstance(value, dt.datetime):
        raise ValueError(f"{name} must be a datetime, not {type(value).__name__}")
    if value.utcoffset() is None:
        raise ValueError(f"{name} must carry a time zone; got the naive {value.isoformat()}")
    return value.astimezone(dt.UTC)


def _identities(name: str, values: Iterable[Any] | None) -> frozenset[Any] | None:
    """An ``actors`` or ``batch_ids`` filter as a set of keys; a single value raises (rule 8)."""
    if values is None:
        return None
    if isinstance(values, (str, bytes, int, float, uuid.UUID)) or not isinstance(values, Iterable):
        raise ValueError(f"{name} must be a collection, not the single value {values!r}")
    return frozenset(_identity_key(v) for v in values)


@dataclass(frozen=True)
class _Bounds:
    """The time bounds and filters of one call, checked (req-grid-history-query)."""

    as_of: dt.datetime | None = None
    recorded_after: dt.datetime | None = None
    event_window: tuple[dt.datetime, dt.datetime] | None = None
    actors: frozenset[Any] | None = None
    batch_ids: frozenset[Any] | None = None

    def keeps(self, entry: HistoryEntry) -> bool:
        """Whether ``entry`` passes every bound and filter given (rules 1 to 3).

        TAP-IMPLEMENTS: req-grid-history-query@22fb3d8964fc/a29127499f89 (derivation) — the one place a history entry
            is kept or dropped by time, event time, actor or batch.
        """
        if self.as_of is not None and entry.recorded_at > self.as_of:
            return False
        if self.recorded_after is not None and entry.recorded_at <= self.recorded_after:
            return False
        if self.event_window is not None and not overlaps(entry.event_start, entry.event_end, *self.event_window):
            return False
        if self.actors is not None and _identity_key(entry.actor) not in self.actors:
            return False
        return self.batch_ids is None or entry.batch_id in self.batch_ids


_UNBOUNDED = _Bounds()


def _bounds(
    as_of: Any = None,
    recorded_after: Any = None,
    event_window: Any = None,
    actors: Iterable[Any] | None = None,
    batch_ids: Iterable[Any] | None = None,
) -> _Bounds:
    """Rule 8: the bounds checked, before any read, or ``ValueError`` naming the bad one."""
    if as_of is None and recorded_after is None and event_window is None and actors is None and batch_ids is None:
        return _UNBOUNDED  # rule 10: a call with no bound builds exactly what it built before
    upper = None if as_of is None else _zoned("as_of", as_of)
    lower = None if recorded_after is None else _zoned("recorded_after", recorded_after)
    if upper is not None and lower is not None and not lower < upper:
        raise ValueError(f"recorded_after must be before as_of; got {lower.isoformat()} and {upper.isoformat()}")
    window = None
    if event_window is not None:
        if not isinstance(event_window, (tuple, list)) or len(event_window) != 2:
            raise ValueError(f"event_window must be a (start, end) pair; got {event_window!r}")
        window = (_zoned("event_window start", event_window[0]), _zoned("event_window end", event_window[1]))
        if not window[0] < window[1]:
            raise ValueError(f"event_window's end must be after its start; got {window[0]!s} to {window[1]!s}")
    return _Bounds(
        as_of=upper,
        recorded_after=lower,
        event_window=window,
        actors=_identities("actors", actors),
        batch_ids=_identities("batch_ids", batch_ids),
    )


def _build_timeline(
    entity_id: str,
    records: list[dict[str, Any]],
    names: list[str],
    wanted: set[str] | None,
    bounds: _Bounds = _UNBOUNDED,
) -> Timeline:
    """One subject's ``Timeline`` from its rows as :func:`_read_history` returned them.

    The one builder :func:`timeline` and :func:`timelines` share (req-grid-history-timelines rule 11).
    The bounds drop entries after the whole timeline is built, so a kept entry is the one the
    unbounded timeline holds, and the counts stay those of the whole history
    (req-grid-history-query rules 2 and 7).
    """
    expected, entity_type = records[0]["expected"], records[0]["entity_type"]
    recorded = [r for r in records if r["history_id"] is not None]

    entries: list[HistoryEntry] = []
    previous: dict[str, Any] | None = None
    was_retired = False
    for position, row in enumerate(recorded, start=1):
        values = {name: row["values"][name] for name in names}
        changed = names[:] if previous is None else [n for n in names if _differs(values[n], previous[n])]
        retired_now = row["spine_deleted_at"] is not None
        if row["history_type"] == _HISTORY_CREATE:
            change = CHANGE_CREATED
        elif row["history_type"] == _HISTORY_DELETE or (retired_now and not was_retired):
            change = CHANGE_RETIRED
        else:
            change = CHANGE_CHANGED
        was_retired = was_retired or retired_now
        actor = row["actor"]
        entries.append(
            HistoryEntry(
                version=position,
                recorded_at=row["history_date"],
                change=change,
                actor=str(actor) if isinstance(actor, uuid.UUID) else actor,
                batch_id=row["batch_id"] or None,
                event_start=row["event_start"],
                event_end=row["event_end"],
                event_precision=row["event_precision"],
                values=values,
                changed=changed,
            )
        )
        previous = values

    if wanted is not None:
        entries = [e for e in entries if e.version == 1 or e.change == CHANGE_RETIRED or wanted.intersection(e.changed)]
    if bounds is not _UNBOUNDED:
        entries = [e for e in entries if bounds.keeps(e)]

    # Rules 5 and 6: present at as_of (or now) is decided by transaction time alone, from the last
    # row recorded by then in history_id order.
    known = [r for r in recorded if bounds.as_of is None or r["history_date"] <= bounds.as_of]
    present = bool(known) and known[-1]["history_type"] != _HISTORY_DELETE and known[-1]["spine_deleted_at"] is None
    return Timeline(
        subject_id=entity_id,
        entity_type=entity_type,
        recorded_versions=len(recorded),
        expected_versions=expected,
        complete=len(recorded) == expected,
        entries=entries,
        present=present,
    )


def timeline(
    subject: Any,
    *,
    fields: Iterable[str] | None = None,
    as_of: dt.datetime | None = None,
    recorded_after: dt.datetime | None = None,
    event_window: tuple[dt.datetime, dt.datetime] | None = None,
    actors: Iterable[Any] | None = None,
    batch_ids: Iterable[Any] | None = None,
) -> Timeline:
    """One node's or edge's versions, in the order TAP wrote them (req-grid-history-timeline).

    TAP-IMPLEMENTS: req-grid-history-timeline@c1baa7e7b30d/d7ec36d662dd (derivation) — the single history-read path a
        module Search calls and a later Gryphon construct would wrap.

    Args:
        subject: A typed node instance, an ``Edge``, or an entity id (a UUID or its string).
        fields: Field names of the subject's type; when given, only the first version, the
            versions that changed one of them and the retirement are kept (rule 2).
        as_of: Keep the versions recorded at or before this zoned instant; ``present`` says
            whether the subject existed then (req-grid-history-query).
        recorded_after: Keep the versions recorded after this zoned instant; with ``as_of``, the
            window ``(recorded_after, as_of]``.
        event_window: A ``(start, end)`` pair; keep the versions whose event time may fall in
            ``[start, end)`` by the published overlap test.
        actors: Keep the versions recorded by these user primary keys (``None`` in it: no user).
        batch_ids: Keep the versions recorded in these batches (``None`` in it: no batch).

    Raises:
        PermissionDenied: the bound caller lacks ``grid.read_history`` or ``grid.read``,
            checked before any read (rule 7).
        HistoryNotTracked: the type declares ``TRACK_HISTORY = False`` (rule 3).
        LookupError: no entity row has this id, including a purged subject (rule 4).
        ValueError: a name in ``fields`` is not a field of the type (rule 2), or a bound or
            filter is malformed (req-grid-history-query rule 8).
    """
    _authorize_history_read()
    bounds = _bounds(as_of, recorded_after, event_window, actors, batch_ids)
    model_cls, entity_id = _subject(subject)
    if not is_history_enabled(model_cls):
        raise HistoryNotTracked(model_cls)

    own = _own_fields(model_cls)
    wanted = _wanted_fields(model_cls, own, fields)
    records = _read_history(model_cls, [entity_id], own).get(entity_id)
    if not records:
        raise LookupError(f"no entity with id {entity_id}")
    return _build_timeline(entity_id, records, [f.name for f in own], wanted, bounds)


@dataclass(frozen=True)
class Timelines:
    """Many subjects' timelines, every subject in exactly one of the three (req-grid-history-timelines).

    Each of the three keeps the order its subjects were given in; the order across them is
    not kept. :meth:`timeline` gives one subject's answer the way :func:`timeline` would.
    """

    timelines: dict[str, Timeline] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    # Each untracked subject's entity type slug, so :meth:`timeline` can name the type it raises for.
    _untracked_types: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    @property
    def absent(self) -> list[str]:
        """The subjects in ``timelines`` that did not exist at ``as_of`` (or now), in the order given."""
        return [entity_id for entity_id, found in self.timelines.items() if not found.present]

    @property
    def incomplete(self) -> list[str]:
        """The subjects in ``timelines`` whose history is not complete, in the order given."""
        return [entity_id for entity_id, found in self.timelines.items() if not found.complete]

    def timeline(self, subject: Any) -> Timeline:
        """One subject's answer: its ``Timeline``, or the error :func:`timeline` raises for it.

        Raises:
            LookupError: the subject has no entity row.
            HistoryNotTracked: the subject's type declares ``TRACK_HISTORY = False``.
            KeyError: the subject was not asked for.
        """
        model_cls, entity_id = _subject_ref(subject)
        found = self.timelines.get(entity_id)
        if found is not None:
            return found
        if entity_id in self.missing:
            raise LookupError(f"no entity with id {entity_id}")
        if entity_id in self.untracked:
            if model_cls is None:
                from tap_grid.registry import get_model_class

                model_cls = get_model_class(self._untracked_types[entity_id])
            raise HistoryNotTracked(model_cls)
        raise KeyError(entity_id)


def _subject_ref(subject: Any) -> tuple[type | None, str]:
    """A subject as (its model class when it is an instance, its entity id). No read.

    Raises ``ValueError`` for a member that is neither an instance nor an entity id.
    """
    from tap_grid.models import BaseModel

    if isinstance(subject, BaseModel):
        if subject.entity_id is None:
            raise ValueError(f"not a subject: {subject!r} has no entity id (it was never saved)")
        return type(subject), str(subject.entity_id)
    try:
        return None, str(subject if isinstance(subject, uuid.UUID) else uuid.UUID(str(subject)))
    except ValueError as exc:
        raise ValueError(f"not a subject: {subject!r} is neither a node, an edge nor an entity id") from exc


def timelines(
    subjects: Iterable[Any],
    *,
    fields: Iterable[str] | None = None,
    as_of: dt.datetime | None = None,
    recorded_after: dt.datetime | None = None,
    event_window: tuple[dt.datetime, dt.datetime] | None = None,
    actors: Iterable[Any] | None = None,
    batch_ids: Iterable[Any] | None = None,
) -> Timelines:
    """Many nodes' and edges' timelines, in one statement per history table (req-grid-history-timelines).

    The many-subject form of :func:`timeline` (req-grid-service-read-many): each ``Timeline``
    in the answer is the one :func:`timeline` returns for that subject, read by the same
    reader and built by the same builder. The subjects are not split and nothing is capped.

    TAP-IMPLEMENTS: req-grid-history-timelines@c596c269861f/d5c936b87c4c (derivation) — the one many-subject
        history read; every subject is answered from here.
    TAP-IMPLEMENTS: req-grid-service-read-many@6176de57aa25/d5c936b87c4c (derivation) — the first read built
        to the many-subject convention.

    Args:
        subjects: A collection of typed node instances, ``Edge`` instances and entity ids (UUIDs
            or their strings), of any mix of types. A subject named twice is answered once.
        fields: As for :func:`timeline`; each name must be a field of every tracked subject's type.
        as_of, recorded_after, event_window, actors, batch_ids: As for :func:`timeline`
            (req-grid-history-query).

    Raises:
        PermissionDenied: the bound caller lacks ``grid.read_history`` or ``grid.read``,
            checked once, before any read (rule 3).
        ValueError: ``subjects`` is a single subject, a member is not a subject, a name in
            ``fields`` is not a field of one subject's type (rule 4), or a bound or filter is
            malformed (req-grid-history-query rule 8).
    """
    from tap_grid.models import BaseModel
    from tap_grid.registry import get_model_class

    _authorize_history_read()
    bounds = _bounds(as_of, recorded_after, event_window, actors, batch_ids)
    if isinstance(subjects, (str, bytes, uuid.UUID, BaseModel)):
        raise ValueError("subjects must be a collection of subjects, not a single subject")
    wanted_names = None if fields is None else list(fields)

    # Rule 1 and the call: each subject once, in the order given; an instance carries its type.
    classes: dict[str, type | None] = {}
    for subject in subjects:
        model_cls, entity_id = _subject_ref(subject)
        if classes.get(entity_id) is None:
            classes[entity_id] = model_cls
    if not classes:
        return Timelines()

    # Rule 7: one spine statement types every subject passed as an id; none when all are instances.
    untyped = [uuid.UUID(entity_id) for entity_id, model_cls in classes.items() if model_cls is None]
    if untyped:
        for pk, entity_type in _read_entity_types(untyped):
            classes[str(pk)] = get_model_class(entity_type)

    # Rule 9: the type decides untracked first; an id with no entity row has no type and is missing.
    by_class: dict[type, list[str]] = {}
    for entity_id, model_cls in classes.items():
        if model_cls is not None and is_history_enabled(model_cls):
            by_class.setdefault(model_cls, []).append(entity_id)

    # Rule 4: an unknown field raises before any history row is read.
    plans = []
    for model_cls, entity_ids in by_class.items():
        own = _own_fields(model_cls)
        plans.append((model_cls, entity_ids, own, _wanted_fields(model_cls, own, wanted_names)))

    built: dict[str, Timeline] = {}
    for model_cls, entity_ids, own, wanted in plans:
        names = [f.name for f in own]
        for entity_id, records in _read_history(model_cls, entity_ids, own).items():
            built[entity_id] = _build_timeline(entity_id, records, names, wanted, bounds)

    answer = Timelines()
    for entity_id, model_cls in classes.items():
        if model_cls is not None and not is_history_enabled(model_cls):
            answer.untracked.append(entity_id)
            answer._untracked_types[entity_id] = str(getattr(model_cls, "ENTITY_TYPE", model_cls.__name__))
        elif entity_id in built:
            answer.timelines[entity_id] = built[entity_id]
        else:
            answer.missing.append(entity_id)
    return answer


def _read_entity_types(entity_ids: list[uuid.UUID]) -> list[tuple[uuid.UUID, str]]:
    """Rule 7: the entity type of every id that has an entity row, in ONE statement on ``search_readonly``.

    The ids are one array parameter, never split and never one parameter each (rule 10).
    """
    from django.db import connections
    from psycopg import sql

    from tap.db_aliases import SEARCH_READONLY
    from tap_grid.models import Entity

    statement = sql.SQL("SELECT e.{pk}, e.{etype} FROM {entity} e WHERE e.{pk} = ANY(%s)").format(
        pk=sql.Identifier(str(Entity._meta.get_field("id").column)),
        etype=sql.Identifier(str(Entity._meta.get_field("entity_type").column)),
        entity=sql.Identifier(Entity._meta.db_table),
    )
    with connections[SEARCH_READONLY].cursor() as cursor:
        text = statement.as_string(cursor.connection)
        cursor.execute(text, [entity_ids])  # nosemgrep  # nosec B608 - psycopg.sql composition, value bound
        return [(pk, entity_type) for pk, entity_type in cursor.fetchall()]


def _read_history(model_cls: type, entity_ids: list[str], own: list[Any]) -> dict[str, list[dict[str, Any]]]:
    """Rule 11: the subjects' history rows and their entity rows, in ONE statement on ``search_readonly``.

    Every subject of one history table is read together: the entity rows are LEFT JOINed to
    the history rows of the subjects' own history model, so a subject with no history row
    still returns its version count, and a subject with no entity row is absent from the
    answer. The ids are one array parameter, never split. Rows come back grouped by subject,
    each subject's in ``history_id`` order. Every table and column name comes from the
    models' ``_meta``.

    The one reader :func:`timeline` and :func:`timelines` share (req-grid-history-timelines rule 11).
    """
    from django.db import connections
    from psycopg import sql

    from tap.db_aliases import SEARCH_READONLY
    from tap_grid.models import Entity

    historical = model_cls.history.model  # type: ignore[attr-defined]
    hmeta = historical._meta

    def column(name: str) -> str:
        return str(hmeta.get_field(name).column)

    fixed = [
        "history_id",
        "history_date",
        "history_type",
        "batch_id",
        "event_start",
        "event_end",
        "event_precision",
        "spine_deleted_at",
    ]
    user_field = "history_user" if any(f.name == "history_user" for f in hmeta.fields) else None
    own_hist = [hmeta.get_field(f.name) for f in own]
    h_cols = [sql.SQL("h.{}").format(sql.Identifier(column(n))) for n in fixed]
    if user_field:
        h_cols.append(sql.SQL("h.{}").format(sql.Identifier(column(user_field))))
    h_cols += [sql.SQL("h.{}").format(sql.Identifier(f.column)) for f in own_hist]
    statement = sql.SQL(
        "SELECT e.{pk}, e.{version}, e.{etype}, {h_cols} FROM {entity} e LEFT JOIN {hist} h ON h.{fk} = e.{pk} "
        "WHERE e.{pk} = ANY(%s) ORDER BY e.{pk}, h.{hid}"
    ).format(
        version=sql.Identifier(str(Entity._meta.get_field("version").column)),
        etype=sql.Identifier(str(Entity._meta.get_field("entity_type").column)),
        h_cols=sql.SQL(", ").join(h_cols),
        entity=sql.Identifier(Entity._meta.db_table),
        hist=sql.Identifier(hmeta.db_table),
        fk=sql.Identifier(column("entity")),
        pk=sql.Identifier(str(Entity._meta.get_field("id").column)),
        hid=sql.Identifier(column("history_id")),
    )
    connection = connections[SEARCH_READONLY]
    with connection.cursor() as cursor:
        text = statement.as_string(cursor.connection)
        params = [[uuid.UUID(entity_id) for entity_id in entity_ids]]
        cursor.execute(text, params)  # nosemgrep  # nosec B608 - psycopg.sql composition, value bound
        raw = cursor.fetchall()

    out: dict[str, list[dict[str, Any]]] = {}
    for row in raw:
        pk, version, entity_type, *rest = row
        fixed_vals = dict(zip(fixed, rest[: len(fixed)], strict=True))
        rest = rest[len(fixed) :]
        actor = None
        if user_field:
            actor, rest = rest[0], rest[1:]
        values: dict[str, Any] = {}
        for f, value in zip(own_hist, rest, strict=True):
            from_db = getattr(f, "from_db_value", None)
            if from_db is not None and value is not None:
                value = from_db(value, None, connection)
            values[f.name] = _json_ready(value)
        out.setdefault(str(pk), []).append(
            {"expected": version, "entity_type": entity_type, "actor": actor, "values": values, **fixed_vals}
        )
    return out


def get_history_service(instance: Any) -> HistoryService:
    """Return the TAP history service for a model instance.

    Args:
        instance: A domain model instance (BaseModel subclass).

    Returns:
        HistoryService bound to the given instance.
    """
    return HistoryService(instance)


def get_historical_records(instance: Any) -> Any:
    """Convenience wrapper — return raw history records for an instance.

    Equivalent to get_history_service(instance).raw_records().
    Use this for tests and one-off inspections; prefer HistoryService for
    application code so call sites can be swapped to the composable query
    methods once the time-travel pass is implemented.
    """
    return get_history_service(instance).raw_records()
