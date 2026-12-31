"""
TAP Core Models — Entity, Edge, EntityType, BaseModel, User, Batch, BatchEvent.

Design philosophy: See DESIGN.md in this directory.
"""

import contextvars
import copy
import datetime
import hashlib
import inspect
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import Any, ClassVar, TypeVar

import jsonschema
from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, HashIndex, OpClass
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models.functions import Left
from django.utils import timezone

from tap.jsonfiles import jsonschema_validate
from tap_grid.event_time import (
    EVENT_PRECISIONS,
    NO_EVENT_TIME,
    SPINE_EVENT_FIELDS,
    Interval,
    Moment,
    NoEventTime,
    declaration_for,
    declared_fields,
    derive,
    derive_for_instance,
)
from tap_grid.history import HistoricalBatchRecord, TapHistoricalRecords, _get_history_user
from tap_grid.identity_lock import IdentityLock  # noqa: F401 -- registered with the app; lives with its helper
from tap_grid.natural_key import (
    KEYLESS,
    PREFIX_INDEX_CHARS,
    AmbiguousIdentity,
    Keyless,
    declaration_problems,
    index_expressions,
    is_dimension,
    is_path,
    normalized_key_values,
    search,
)


def _overrides(cls: type) -> set[str]:
    """The BaseModel hooks ``cls`` or one of its bases below BaseModel defines itself."""
    names: set[str] = set()
    for klass in cls.__mro__:
        if klass.__name__ == "BaseModel" and klass.__module__ == __name__:
            break
        names.update(vars(klass))
    return names


def _key_payload(instance: Any, declared: Sequence[str]) -> dict[str, object]:
    """The instance's own values for each column a declared entry reads (a JSON path reads its column)."""
    from tap_grid.natural_key import is_dimension, split_path

    columns = {split_path(name)[0] for name in declared if not is_dimension(name)}
    return {column: getattr(instance, column, None) for column in columns}


def _set_key_value(instance: Any, name: str, value: object) -> None:
    """Write one normalised declared entry back onto ``instance``: a column directly, a JSON path into
    a copy of its document (the original object is never mutated in place)."""
    from tap_grid.natural_key import split_path

    column, keys = split_path(name)
    if not keys:
        setattr(instance, column, value)
        return
    document = copy.deepcopy(getattr(instance, column, None))
    if not isinstance(document, dict):
        document = {}
    node = document
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[keys[-1]] = value
    setattr(instance, column, document)


def dangerously_ignore_validator(fn: Any) -> Any:
    """Mark a validate_<field>() method as intentionally excluded from FIELD_VALIDATION_SCHEMA.

    Suppresses the startup invariant check that would otherwise raise
    ImproperlyConfigured when a validate_<field>() method exists but the field
    is not listed in FIELD_VALIDATION_SCHEMA. Use this to pre-stage validation logic
    without fully activating it.

    The name is deliberately alarming — a validator that exists but never runs
    is an unusual and potentially risky state.
    """
    fn._dangerously_ignore_validator = True
    return fn


# Django model methods that start with "validate_" but are not field validators.
# Overriding these in a subclass should not trigger the FIELD_VALIDATION_SCHEMA check.
_DJANGO_VALIDATE_METHODS: frozenset[str] = frozenset({"validate_unique", "validate_constraints"})


def _check_compound_edge(cls: type, containment: Iterable[str]) -> None:
    """Refuse a malformed ``COMPOUND_EDGE`` at class creation (req-grid-edge-compound-2).

    The declaration's own rules live in its one parser; the rule that needs the class beside it
    is checked here: a role edge is never containment. A destination, carrier or path edge in
    ``CONTAINMENT_EDGES`` would make a contained cascade from the middle node retire its
    receiver, a lower layer or a component, which is the opposite of what a compound edge means.
    """
    from tap_grid.compound_edges import CompoundEdgeDeclarationError, parse_compound_edge

    try:
        declared = parse_compound_edge(cls.__name__, cls.__dict__["COMPOUND_EDGE"])
    except CompoundEdgeDeclarationError as exc:
        raise ImproperlyConfigured(str(exc)) from exc
    if declared is None:
        return
    contained = sorted(set(declared.role_edges().values()) & set(containment))
    if contained:
        raise ImproperlyConfigured(
            f"{cls.__name__}.CONTAINMENT_EDGES names role edge(s) {contained} of its own COMPOUND_EDGE; a role edge "
            "is a reference, never containment (req-grid-edge-compound-2)."
        )


#: The values ``ENDED_BY`` takes (req-grid-reconcile-ended-by). Both mean reconcile never retires
#: the type; they say which other path does.
ENDED_BY_PRODUCER = "producer"
ENDED_BY_CASCADE = "cascade"
ENDED_BY_VALUES: tuple[str, ...] = (ENDED_BY_PRODUCER, ENDED_BY_CASCADE)


def ended_by_of(model_cls: Any) -> str | None:
    """The path a type declares ends it, or ``None``: the one read of ``ENDED_BY``.

    Only the two known values count. Anything else reads as undeclared, so a value that got past
    class creation (set after it, say) never takes a type out of reconcile.
    """
    declared = getattr(model_cls, "ENDED_BY", None)
    return declared if isinstance(declared, str) and declared in ENDED_BY_VALUES else None


def _check_ended_by(cls: type) -> None:
    """Refuse an ``ENDED_BY`` outside its two values at class creation (req-grid-reconcile-ended-by-4).

    The EFFECTIVE value is checked, not the class's own ``__dict__``: a value a plain mixin
    supplies is inherited without being redeclared and must be refused the same way.
    """
    declared = getattr(cls, "ENDED_BY", None)
    if declared is not None and not (isinstance(declared, str) and declared in ENDED_BY_VALUES):
        raise ImproperlyConfigured(
            f"{cls.__name__}.ENDED_BY is {declared!r}; it is None or one of {list(ENDED_BY_VALUES)} "
            "(req-grid-reconcile-ended-by-4)."
        )


def _check_field_schemas(cls: type) -> None:
    """Enforce FIELD_VALIDATION_SCHEMA startup invariants at class definition time.

    Checks performed (matching req-grid-entity-validation ACIDs 2–5):
      2. Every entry has "validation": "jsonschema" or "function".
      3. "jsonschema" entries include a "schema" key.
      4. "function" entries have a matching validate_<field>() method.
      5. No validate_<field>() method in cls.__dict__ is missing from FIELD_VALIDATION_SCHEMA
         (unless decorated with @dangerously_ignore_validator).

    Note: ACID-6 ("keys are real fields") is deferred to full_validate() because
    Django's metaclass moves field declarations out of cls.__dict__ before
    __init_subclass__ is called, making field lookup unavailable at this point.

    Raises ImproperlyConfigured immediately on any violation.
    """
    schemas: dict[str, dict] = cls.__dict__.get("FIELD_VALIDATION_SCHEMA", {})

    for field_name, entry in schemas.items():
        # ACID-2: valid "validation" key
        validation = entry.get("validation")
        if validation not in ("jsonschema", "function"):
            raise ImproperlyConfigured(
                f"{cls.__name__}.FIELD_VALIDATION_SCHEMA['{field_name}']: "
                f'"validation" must be "jsonschema" or "function", got {validation!r}.'
            )

        # ACID-3: jsonschema entries must include "schema"
        if validation == "jsonschema" and "schema" not in entry:
            raise ImproperlyConfigured(
                f"{cls.__name__}.FIELD_VALIDATION_SCHEMA['{field_name}']: "
                f'"jsonschema" entry is missing required "schema" key.'
            )

        # ACID-4: function entries must have a matching validate_<field>() method
        if validation == "function":
            method = getattr(cls, f"validate_{field_name}", None)
            if not callable(method):
                raise ImproperlyConfigured(
                    f"{cls.__name__}.FIELD_VALIDATION_SCHEMA['{field_name}']: "
                    f'"function" validation requires a validate_{field_name}() method on the class.'
                )

    # ACID-5: every validate_<field>() defined directly on this class must be in FIELD_VALIDATION_SCHEMA
    for attr_name in cls.__dict__:
        if not attr_name.startswith("validate_"):
            continue
        if attr_name in _DJANGO_VALIDATE_METHODS:
            continue
        field_name = attr_name[len("validate_") :]
        if not field_name:
            continue
        method = getattr(cls, attr_name, None)
        if not callable(method):
            continue
        if getattr(method, "_dangerously_ignore_validator", False):
            continue
        if field_name not in schemas:
            raise ImproperlyConfigured(
                f"{cls.__name__}.{attr_name}() is defined but '{field_name}' is not in "
                f"FIELD_VALIDATION_SCHEMA. Add it to FIELD_VALIDATION_SCHEMA or use @dangerously_ignore_validator."
            )


def _check_service_contract(cls: type) -> None:
    """Enforce FIELD_CRUD_SCHEMA startup invariants for concrete BaseModel subclasses.

    Skips abstract intermediates (classes without ENTITY_TYPE in their own __dict__).
    For concrete subclasses raises ImproperlyConfigured if:
      - FIELD_CRUD_SCHEMA is not declared in cls.__dict__
      - FIELD_CRUD_SCHEMA is not a dict, or any entry value is not a dict
      - Any CREATE_REQUIRED / REPLACE_REQUIRED entry is not a key in FIELD_CRUD_SCHEMA
      - Any PATCH_EXTRA_FIELDS entry value is not a dict
    """
    if "ENTITY_TYPE" not in cls.__dict__:
        return

    if "FIELD_CRUD_SCHEMA" not in cls.__dict__:
        raise ImproperlyConfigured(
            f"{cls.__name__} declares ENTITY_TYPE but is missing FIELD_CRUD_SCHEMA. "
            f"All concrete BaseModel subclasses must declare FIELD_CRUD_SCHEMA."
        )

    field_schema: dict = cls.__dict__["FIELD_CRUD_SCHEMA"]
    if not isinstance(field_schema, dict):
        raise ImproperlyConfigured(
            f"{cls.__name__}.FIELD_CRUD_SCHEMA must be a dict, got {type(field_schema).__name__}."
        )
    for fname, fschema in field_schema.items():
        if not isinstance(fschema, dict):
            raise ImproperlyConfigured(
                f"{cls.__name__}.FIELD_CRUD_SCHEMA['{fname}'] must be a dict, got {type(fschema).__name__}."
            )

    for req_attr in ("CREATE_REQUIRED", "REPLACE_REQUIRED"):
        if req_attr in cls.__dict__:
            for fname in cls.__dict__[req_attr]:
                if fname not in field_schema:
                    raise ImproperlyConfigured(
                        f"{cls.__name__}.{req_attr} references '{fname}' which is not in FIELD_CRUD_SCHEMA."
                    )

    if "PATCH_EXTRA_FIELDS" in cls.__dict__:
        for fname, fschema in cls.__dict__["PATCH_EXTRA_FIELDS"].items():
            if not isinstance(fschema, dict):
                raise ImproperlyConfigured(
                    f"{cls.__name__}.PATCH_EXTRA_FIELDS['{fname}'] must be a dict, got {type(fschema).__name__}."
                )


def _build_service_schemas(cls: type) -> dict[str, dict]:
    """Synthesize SERVICE_CRUD_SCHEMA from FIELD_CRUD_SCHEMA, CREATE_REQUIRED, REPLACE_REQUIRED, PATCH_EXTRA_FIELDS.

    patch — all fields optional; PATCH_EXTRA_FIELDS appended.
    create — FIELD_CRUD_SCHEMA fields; CREATE_REQUIRED enforced.
    replace — FIELD_CRUD_SCHEMA fields; REPLACE_REQUIRED enforced (defaults to CREATE_REQUIRED).
    """
    props: dict[str, dict] = dict(cls.FIELD_CRUD_SCHEMA)
    create_req: list[str] = list(getattr(cls, "CREATE_REQUIRED", []))
    replace_req: list[str] = (
        list(cls.__dict__["REPLACE_REQUIRED"]) if "REPLACE_REQUIRED" in cls.__dict__ else create_req
    )
    patch_extra: dict[str, dict] = dict(getattr(cls, "PATCH_EXTRA_FIELDS", {}))

    def _schema(properties: dict, required: list[str]) -> dict:
        s: dict = {"type": "object", "additionalProperties": False, "properties": dict(properties)}
        if required:
            s["required"] = required
        return s

    return {
        "create": _schema(props, create_req),
        "patch": _schema({**props, **patch_extra}, []),
        "replace": _schema(props, replace_req),
    }


def get_default_grid_id() -> uuid.UUID | None:
    """Return this installation's Grid ID from settings, or None if unset."""
    grid_id_str: str = getattr(settings, "TAP_GRID_ID", "")
    if grid_id_str:
        return uuid.UUID(grid_id_str)
    return None


# The canonical User / AUTH_USER_MODEL moved to tap_auth (req-tap-auth-user-model).
# tap_grid references the user model generically via settings.AUTH_USER_MODEL on
# FKs and get_user_model() at runtime; it no longer defines or imports a concrete
# user class.


# ---------------------------------------------------------------------------
# Entity tombstone-aware queryset + manager (req-grid-entity-tombstone-managers)
# ---------------------------------------------------------------------------
#
# `Entity.deleted_at` is the canonical home of tombstone state. The Entity
# default manager intentionally returns BOTH live and tombstoned rows (most
# internal infrastructure — GRIFT identity, sweep, force-reimport, history,
# audit — needs the unfiltered view). Callers that want a narrow view use
# the chainable filters defined below. The BaseModel-side queryset and
# managers (LiveManager / AllObjectsManager) live near BaseModel further
# down; they share the same `.live()` / `.tombstoned()` surface so explicit
# filtering reads the same way on either side, even though the underlying
# expression differs (`deleted_at` vs `entity__deleted_at`).


def clamp_to_fields(text: str, *fields: tuple[type[models.Model], str]) -> str:
    """Clamp `text` to the shortest `max_length` among the named model fields.

    A name that is written to more than one column — the typed model's own field
    and the `Entity.name` projection it syncs to — must fit the SHORTEST of them,
    or one end rejects a value the other accepted. The limit is read off the
    fields rather than hardcoded, so widening a column cannot leave a stale
    constant behind (`req-grid-node-display`).

    Composite names built from data the caller does not control — a schedule
    name, a plugin slug, a bundle path, all of them 255 themselves — cannot know
    the budget left after their own prefix. Clamping is the right answer for a
    DISPLAY name specifically: a truncated label is a far smaller loss than a
    write that fails, and a name written inside a claim or lifecycle transaction
    takes that whole transaction down with it when it overflows.

    Args:
        text: The composed name.
        fields: `(model_class, field_name)` pairs the value must fit.

    Returns:
        `text`, truncated to the smallest declared `max_length` among `fields`.
        Unchanged when no field declares one.
    """
    limits = [
        limit
        for model, field_name in fields
        if (limit := getattr(model._meta.get_field(field_name), "max_length", None))
    ]
    if not limits:
        return text
    return text[: min(limits)]


_ModelT = TypeVar("_ModelT", bound=models.Model)


def _save_may_insert(instance: models.Model, save_kwargs: dict[str, Any]) -> bool:
    """True iff Django may INSERT a row on this save (Issue# 980 - tap).

    ``force_insert`` always inserts, as ``QuerySet.create`` passes, and ``force_update`` never
    does. Otherwise a save of an instance not loaded from the database may insert even when it
    names ``update_fields``: for a key with a default, ``Model._save_table`` skips the UPDATE. A
    loaded instance saved without ``update_fields`` falls back to an INSERT when no row matches.
    """
    if save_kwargs.get("force_insert"):
        return True
    if save_kwargs.get("force_update"):
        return False
    return instance._state.adding or save_kwargs.get("update_fields") is None


def _snapshot_update_fields(save_kwargs: dict[str, Any]) -> None:
    """Read a save's ``update_fields`` once, so the write guard and Django see the same fields.

    A one-shot iterator would be used up by the guard and leave the save an empty field list;
    any other iterable could yield different fields on a later pass (Issue# 980 - tap).
    """
    if save_kwargs.get("update_fields") is not None:
        save_kwargs["update_fields"] = tuple(save_kwargs["update_fields"])


def _save_may_update(save_kwargs: dict[str, Any]) -> bool:
    """True iff this save may change an existing row: any save but a forced insert.

    A fresh instance carrying an existing row's id is still "adding", and ``save(force_update=True)``
    on it updates that row, so being new to this process does not make a save an insert.
    """
    return not save_kwargs.get("force_insert")


_BULK_CREATE_SIGNATURE = inspect.signature(models.QuerySet.bulk_create)


class _GuardedWriteQuerySet(models.QuerySet[_ModelT]):
    """Queryset writes on a graph table pass the write guard, as instance writes do.

    ``update``, ``delete``, ``bulk_create`` and ``bulk_update`` never call a model's
    ``save``/``delete``, so the instance hooks cannot see them: ``Model.objects.filter(...)
    .delete()``, including Django admin's ``delete_queryset``, reached the table with no
    check at all (Issue# 959 - tap). Each now calls ``enforce_service_write`` first.
    """

    def _guard(
        self,
        operation: str,
        row_types: Callable[[], Iterable[str]] | None = None,
        *,
        fields: Iterable[str] | None = None,
        may_insert: bool = False,
        may_update: bool = True,
    ) -> None:
        from tap_grid.write_guard import enforce_service_write

        enforce_service_write(
            f"queryset {operation}",
            self.model._meta.label,
            row_types=row_types,
            fields=fields,
            may_insert=may_insert,
            may_update=may_update,
        )

    def _queryset_row_types(self) -> Callable[[], Iterable[str]] | None:
        """The entity types this queryset's rows carry, read only if a type-held writer asks."""
        return None

    def update(self, **kwargs: Any) -> int:
        self._guard("update", self._queryset_row_types(), fields=kwargs.keys())
        from tap_grid.write_guard import enforce_value_rules

        # A named writer held to a key inside a JSON column, which a field lock cannot express.
        enforce_value_rules(self.model._meta.label, kwargs)
        return super().update(**kwargs)

    def delete(self) -> tuple[int, dict[str, int]]:
        self._guard("delete", self._queryset_row_types())
        return super().delete()

    def bulk_create(self, objs: Any, *args: Any, **kwargs: Any) -> list[_ModelT]:
        objs = list(objs)
        # Django takes these options by position as well as by name; bind them as it will, so an
        # upsert passed positionally is still seen as one.
        # Django is then called with the same bound arguments, its update fields read once, so the
        # guard and Django see the same fields.
        bound = _BULK_CREATE_SIGNATURE.bind(self, objs, *args, **kwargs)
        options = bound.arguments
        if options.get("update_fields") is not None:
            options["update_fields"] = tuple(options["update_fields"])
        if options.get("update_conflicts"):
            # An upsert inserts the rows that do not conflict and updates those that do: checked
            # as both. One naming no fields is refused, as an update without fields is.
            self._guard(
                "bulk_create",
                lambda: [getattr(o, "entity_type", "") for o in objs],
                fields=options.get("update_fields"),
                may_insert=True,
            )
        else:
            self._guard(
                "bulk_create",
                lambda: [getattr(o, "entity_type", "") for o in objs],
                may_insert=True,
                may_update=False,
            )
        return super().bulk_create(*bound.args[1:], **bound.kwargs)

    def bulk_update(self, objs: Any, fields: Any, *args: Any, **kwargs: Any) -> int:
        objs = list(objs)
        fields = tuple(fields)  # read once: the guard and Django see the same fields
        self._guard("bulk_update", lambda: [getattr(o, "entity_type", "") for o in objs], fields=fields)
        return super().bulk_update(objs, fields, *args, **kwargs)


class EntityQuerySet(_GuardedWriteQuerySet["Entity"]):
    """QuerySet for Entity exposing `.live()` and `.tombstoned()` filters.

    The filter is on this very table (``deleted_at IS NULL`` for live).
    """

    def live(self) -> EntityQuerySet:
        return self.filter(deleted_at__isnull=True)

    def tombstoned(self) -> EntityQuerySet:
        return self.filter(deleted_at__isnull=False)

    def _queryset_row_types(self) -> Callable[[], Iterable[str]] | None:
        return lambda: self.values_list("entity_type", flat=True).distinct()

    def _fetch_all(self) -> None:
        # Read backstop, Layer 1, as on BaseModelQuerySet: a spine read re-checks grid.read
        # (req-tap-auth-orm-read-backstop; the spine's exemption ended with Issue# 963 - tap).
        if self._result_cache is None:
            from tap_grid.read_guard import enforce_managed_read

            enforce_managed_read(f"orm read {self.model._meta.label}")
        super()._fetch_all()


EntityManager = models.Manager.from_queryset(EntityQuerySet)


class _ObservedAtField(models.DateTimeField):
    """``Entity.last_observed_at``: on insert, the row's own ``updated_at``.

    A create is a change and an observation at once, and the time of the observation must not be
    earlier than the time of the change (req-grid-entity-batch-pointers rule 5). ``updated_at`` is
    ``auto_now``, so its value is only known inside the insert; this field is declared after it,
    and Django computes insert values in declaration order, so the value is there to copy. Only a
    row that names an observing batch and no time of its own takes it. In a migration this is a
    plain ``DateTimeField``: the behaviour is the model's, not the column's.
    """

    def pre_save(self, model_instance: Any, add: bool) -> Any:
        value = super().pre_save(model_instance, add)
        if not add or getattr(model_instance, "last_observed_batch_id", None) is None:
            return value
        # Django may compute an insert's values more than once, and `auto_now` gives a new time
        # each pass; a value this method copied on an earlier pass is copied again, so the row
        # stores the `updated_at` it is inserted with. A time the caller set is left alone.
        if value is None or getattr(model_instance, "_observed_at_follows_insert", False):
            value = model_instance.updated_at
            model_instance._observed_at_follows_insert = True
            setattr(model_instance, self.attname, value)
        return value

    def deconstruct(self) -> Any:
        name, _path, args, kwargs = super().deconstruct()
        return name, "django.db.models.DateTimeField", args, kwargs


def _collected_pair_constraint(name: str) -> models.CheckConstraint:
    """A collection window is both bounds or neither, and never ends before it starts
    (req-grid-entity-collection-time rule 6), held by the database for every writer."""
    return models.CheckConstraint(
        condition=(
            models.Q(collected_start__isnull=True, collected_end__isnull=True)
            | models.Q(
                collected_start__isnull=False,
                collected_end__isnull=False,
                collected_end__gte=models.F("collected_start"),
            )
        ),
        name=name,
    )


class Entity(models.Model):
    """The atomic unit of meaning in TAP. All domain objects are entities.

    Authoritative system of record — ORM models reference Entity via FK,
    never the other way around. Conceptually similar to Wikidata items.
    """

    # Grid-table classification (req-grid-table-classification.sec): Entity is
    # spine — grid infrastructure, not a domain node type. Spine may be declared
    # only here and on EntityType; the derivation fails closed on any other declarer.
    GRID_TABLE_ROLE: ClassVar[str] = "spine"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid7,
        editable=False,
    )
    entity_type = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Type slug (e.g. 'server', 'control'). Validated at service layer.",
    )
    name = models.CharField(max_length=255, blank=True, default="")
    # null, not '': the grid convention is null = never written, '' = observed-empty
    # (req-grid-node-observation).
    natural_key = models.TextField(  # noqa: DJ001
        null=True,
        blank=True,
        help_text=(
            "The row's natural key in the grid's standard form, for cross-type search: a "
            "single-field key's value verbatim (an ARN, bare), a multi-field key's field-coerced "
            "values joined in declared order with '|'. No type prefix: entity_type is on the row. "
            "Derived by the grid on every write, never authored; null for a KEYLESS type or an "
            "unobserved constituting value; kept on a tombstone. Output only: no lookup, merge or "
            "refusal reads it — a row is found by its model's NATURAL_KEY search. Non-unique by "
            "design. Indexed by hash (equality) and by its first characters (prefix), never by a "
            "plain btree, which refuses a long value. See req-grid-entity-natural-key."
        ),
    )
    dimensions = models.JSONField(
        default=dict,
        help_text=(
            "The entity's dimensions, keyed by Dimension node uuid, each value {\"v\": <string>, \"src\": "
            "declared|default|derived} (req-grid-dimension-reference). Written through tap_grid.dimension_map; "
            "Entity.save refuses any other shape."
        ),
    )
    originating_grid_id = models.UUIDField(
        default=get_default_grid_id,
        null=True,
        blank=True,
        db_index=True,
    )
    version = models.PositiveIntegerField(
        default=1,
        help_text="Monotonic revision counter. Increments on every canonical mutation, including tombstone.",
    )
    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Set when the entity is tombstoned. Null means live.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # The batch pointers (req-grid-entity-batch-pointers). Plain ids, not foreign keys, as batch
    # ids travel in the caller context. Written by the grid only: nothing a caller or a GRIFT
    # envelope supplies reaches them. Declared after `updated_at` on purpose (_ObservedAtField).
    last_changed_batch_id = models.UUIDField(
        null=True,
        blank=True,
        editable=False,
        db_index=True,
        help_text=(
            "The batch whose write last changed this object: its create, any operation classified "
            "as changed, or its retirement. Set in the statement that increments `version`."
        ),
    )
    last_observed_batch_id = models.UUIDField(
        null=True,
        blank=True,
        editable=False,
        db_index=True,
        help_text="The latest batch that wrote or re-observed this object, changed or not.",
    )
    last_observed_at = _ObservedAtField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When that observation was recorded on this grid. Kept on the row so it survives the "
            "batch record being pruned. Says that a batch named the object, nothing more."
        ),
    )
    # Event time (req-grid-entity-event-time): when the thing happened or held in the world, as
    # its source states it. Derived by the grid on every save from the fields the model declares
    # (`EVENT_TIME`); nothing a caller or a GRIFT envelope supplies reaches them. Never defaulted.
    event_start = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        db_index=True,
        help_text="When the thing happened, or began to hold. Inclusive. Empty when the source gives no time.",
    )
    event_end = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When it stopped holding. Exclusive. Equal to `event_start` for an exact moment; empty "
            "when the source states no end."
        ),
    )
    event_precision = models.CharField(  # noqa: DJ001
        max_length=8,
        null=True,
        blank=True,
        editable=False,
        choices=[(level, level) for level in EVENT_PRECISIONS],
        help_text=(
            "How exact the source value was: year, month, day or second. Coarser than second "
            "means the stored pair is the interval the unit covers."
        ),
    )
    # Collection time (req-grid-entity-collection-time): the window the latest batch to name this
    # object stated for reading it, on the collector's clock. Empty when that batch stated none;
    # never the write time. Not indexed (rule 8): written on every observation.
    collected_start = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When the collector began reading this object, as stated by the latest batch to name "
            "it. Empty when that batch stated no window."
        ),
    )
    collected_end = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When it finished. Equal to `collected_start` when the object was read in one call.",
    )

    # Tombstone-aware manager: returns both live and tombstoned rows by
    # default (internal infrastructure dominates the call sites). Callers
    # narrow with `.live()` / `.tombstoned()` chainables when needed.
    # See req-grid-entity-tombstone-managers in spec-grid-entity.md.
    objects = EntityManager()

    class Meta:
        db_table = "tap_entity"
        verbose_name_plural = "Entities"
        ordering = ["-created_at"]
        constraints = [_collected_pair_constraint("entity_collected_pair")]
        indexes = [
            GinIndex(fields=["dimensions"], name="idx_entity_dimensions_gin"),
            # The spine natural key (req-grid-entity-natural-key-22): a hash index for equality,
            # which has no row-size limit, and a btree over the first characters for prefix
            # search. A plain btree refuses an index row over ~2700 bytes, which a composed key
            # can exceed, so the full value is never btree-indexed.
            HashIndex(fields=["natural_key"], name="idx_entity_natural_key_hash"),
            models.Index(
                OpClass(Left("natural_key", PREFIX_INDEX_CHARS), name="text_pattern_ops"),
                name="idx_entity_natural_key_prefix",
            ),
            # "Not seen since" (req-grid-entity-batch-pointers rule 12): indexed by owner ruling Q49
            # (Issue# 1284 - tap), accepting its cost on every observation write.
            models.Index(fields=["last_observed_at"], name="idx_entity_last_observed_at"),
        ]

    # ------------------------------------------------------------------
    # Canonical Spine Surface (req-grid-entity-spine-surface)
    # ------------------------------------------------------------------
    #
    # The canonical list of Entity-row field names in their canonical
    # serialization order. Single source of truth for:
    #   - tap_grid.grift.subgraph.build_spine_surface() — what to emit at
    #     the top of every envelope
    #   - tap_grid.gryphon — what spine prefixes resolve against in
    #     WHERE/RETURN paths (req-grid-traversal-lang-envelope-paths)
    #
    # The tuple uses *serialized* names (e.g. `entity_id`), which differ
    # from the Django field name in one case: the primary key `id`
    # surfaces as `entity_id` at the envelope boundary. SPINE_DJANGO_NAME
    # maps the envelope name to the Django ORM attribute name when they
    # differ; absent from the dict means they match.
    #
    # Drift guard: tap_grid/tests/test_entity_spine.py asserts this tuple
    # matches Entity._meta.fields modulo the documented renames. Adding a
    # field to Entity without updating this tuple reds the test.
    SPINE_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        "entity_id",
        "entity_type",
        "name",
        "natural_key",
        "dimensions",
        "created_at",
        "updated_at",
        "deleted_at",
        "version",
        "last_changed_batch_id",
        "last_observed_batch_id",
        "last_observed_at",
        "event_start",
        "event_end",
        "event_precision",
        "collected_start",
        "collected_end",
        "originating_grid_id",
    )
    SPINE_DJANGO_NAME: ClassVar[dict[str, str]] = {
        "entity_id": "id",  # primary key surfaces as entity_id in the envelope
    }

    def __str__(self) -> str:
        if self.name:
            return f"{self.name} ({self.entity_type})"
        return f"{self.entity_type}:{self.id}"

    def resolve(self) -> BaseModel:
        """Return the concrete typed model instance for this Entity.

        Uses the model registry populated at class-definition time.
        Raises KeyError if the entity_type is not registered.
        """
        from tap_grid.registry import get_model_class

        model_cls = get_model_class(self.entity_type)
        return model_cls.objects.get(entity_id=self.pk)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the spine Entity — must route through the service layer.

        Write backstop (req-tap-auth-write-batch-routing): the Entity spine is
        written only via the service layer (the write pipeline, or the batch
        subsystem's own spine row, both of which open the write scope). A direct
        Entity.save() outside a scope fails closed.
        """
        from tap_grid.write_guard import enforce_service_write

        _snapshot_update_fields(kwargs)
        enforce_service_write(
            "save",
            "tap_grid.Entity",
            row_types=lambda: (self.entity_type,),
            fields=kwargs.get("update_fields"),
            may_insert=_save_may_insert(self, kwargs),
            may_update=_save_may_update(kwargs),
        )
        fields = kwargs.get("update_fields")
        if fields is None or "dimensions" in fields:
            from tap_grid.dimension_map import refuse_unstored_shape

            refuse_unstored_shape(self.dimensions, where=f"{self.entity_type} {self.pk}")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Delete the Entity (cascades to edges + domain rows) — service layer only."""
        from tap_grid.write_guard import enforce_service_write

        enforce_service_write("delete", "tap_grid.Entity", row_types=lambda: (self.entity_type,))
        return super().delete(*args, **kwargs)


class EntityTypeKind(models.TextChoices):
    """Whether a catalogued type describes a node or an edge.

    Both belong in this catalog: edges ARE entities (`Edge` is a `BaseModel`, so
    every edge has a backing `Entity` — req-grid-entity-spine), and a plugin
    manifest declares both kinds. What the catalog lacked was the discriminator,
    so a consumer could not tell a node type from an edge type
    (req-grid-entity-type-kind).
    """

    NODE = "node", "Node"
    EDGE = "edge", "Edge"


class EntityTypeQuerySet(models.QuerySet["EntityType"]):
    """The catalog's queryset. It holds one lock: ``model_version`` is the version applied to this
    grid's rows, written by the migration that moves them and by a type's first registration, and
    by nothing else (req-grid-entity-model-version rule 3)."""

    def delete(self) -> tuple[int, dict[str, int]]:
        # Deleting a row above version 1 forgets that its rows were migrated: the next start
        # would record the type at version 1 again. Only an applied-version writer may.
        if self.filter(model_version__gt=1).exists():
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType queryset delete of a row above version 1")
        return super().delete()

    def update(self, **kwargs: Any) -> int:
        if "model_version" in kwargs:
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType queryset update")
        return super().update(**kwargs)

    def bulk_update(self, objs: Any, fields: Any, *args: Any, **kwargs: Any) -> int:
        if "model_version" in set(fields):
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType bulk_update")
        return super().bulk_update(objs, fields, *args, **kwargs)

    def bulk_create(self, objs: Any, *args: Any, **kwargs: Any) -> Any:
        objs = list(objs)
        if kwargs.get("update_conflicts") and "model_version" in set(kwargs.get("update_fields") or ()):
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType bulk_create with update_conflicts")
        # A new row above version 1 states that rows are migrated, which only a writer may say.
        if any(obj.model_version != 1 for obj in objs):
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType bulk_create above version 1")
        return super().bulk_create(objs, *args, **kwargs)


class EntityType(models.Model):
    """Registry of entity types — node types AND edge types.

    Plugins populate this; `Entity.entity_type` stores the slug as a plain string
    (not an FK) for decoupling and speed.
    """

    # Grid-table classification (req-grid-table-classification.sec): spine —
    # the type catalog is grid infrastructure, not a domain node type.
    GRID_TABLE_ROLE: ClassVar[str] = "spine"

    slug = models.CharField(max_length=255, unique=True)
    name = models.CharField(max_length=255)
    icon = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    plugin_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    # req-grid-entity-type-kind. Empty means "not yet classified": rows written
    # before this field existed keep it until their writer next runs (the plugin
    # loader's update_or_create sets it on every load), so a consumer must treat
    # "" as unknown rather than as a node.
    kind = models.CharField(
        max_length=16,
        choices=EntityTypeKind.choices,
        blank=True,
        default="",
        db_index=True,
        help_text="Whether this type describes a node or an edge; empty means not yet classified.",
    )
    # req-grid-history-optout-8. A record of the class's TRACK_HISTORY declaration, stamped by
    # the type's registration on every load; the class stays the authority (simple-history
    # decides at class definition, and the migration generator reads the class). Edge types
    # are always True: every edge type shares the one Edge history table.
    track_history = models.BooleanField(
        default=True,
        db_index=True,
        help_text=(
            "Whether TAP keeps change history for this type: a record of the model class's "
            "TRACK_HISTORY, stamped at registration. Always true for edge types."
        ),
    )

    # req-grid-entity-model-version rule 3. The version APPLIED to this grid's rows of the type,
    # which is a different fact from the version the class declares. Registration compares the
    # two and never copies one onto the other: start-up runs before migrations do.
    model_version = models.PositiveIntegerField(
        default=1,
        help_text=(
            "The version this grid's stored rows of the type are at. Written by the migration that "
            "moves the rows and by the type's first registration; never by a restart."
        ),
    )

    objects = EntityTypeQuerySet.as_manager()

    class Meta:
        db_table = "tap_entity_type"
        ordering = ["slug"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Delete the catalog row; one above version 1 needs an applied-version writer."""
        if self.model_version != 1:
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType.delete of a row above version 1")
        return super().delete(*args, **kwargs)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the catalog row; a change to the applied version needs one of its two writers.

        A save of an existing row that would write ``model_version`` reads the stored value and
        is refused where it differs, unless an applied-version writer is active. One query, on a
        table written a handful of times per start.
        """
        fields = kwargs.get("update_fields")
        writes_version = fields is None or "model_version" in fields
        if self._state.adding and self.model_version != 1:
            # A new row above version 1 states that rows are migrated; only a writer may say so.
            from tap_grid.model_version import require_applied_version_writer

            require_applied_version_writer("EntityType.save of a new row above version 1")
        if writes_version and not self._state.adding:
            from tap_grid.model_version import applied_version_writer_active, require_applied_version_writer

            if not applied_version_writer_active():
                stored = (
                    type(self)
                    .objects.using(kwargs.get("using") or self._state.db or "default")
                    .filter(pk=self.pk)
                    .values_list("model_version", flat=True)
                    .first()
                )
                if stored is not None and stored != self.model_version:
                    require_applied_version_writer("EntityType.save")
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# BaseModel tombstone-aware queryset + managers (req-grid-entity-tombstone-managers)
# ---------------------------------------------------------------------------
#
# Typed BaseModel rows reach tombstone state through their FK to Entity;
# the filter expression is `entity__deleted_at` rather than `deleted_at`.
# The `.live()` / `.tombstoned()` surface is identical to the Entity side
# defined above so explicit-intent filtering reads the same way regardless
# of which surface the caller starts from.
#
# `LiveManager.get_queryset()` calls `.live()` itself so the default-manager
# behavior is sourced from the same filter expression as the chainable —
# one home for the live filter, no risk of drift between them.


#: Set while BaseModelQuerySet.bulk_update writes rows whose spine keys it re-derives right after,
#: so the update() Django writes them through is not refused.
_KEYS_DERIVED: contextvars.ContextVar[bool] = contextvars.ContextVar("tap_grid_keys_derived", default=False)


def _copy_keys_to_spine(objs: Iterable[Any], using: str | None = None) -> None:
    """Re-derive each row's natural key and write it to its spine row, where it differs (``-19``),
    in the database the row came from (``using``, else the row's own).

    The stored keys are read once per database and compared in memory, so only a row whose key
    differs costs a statement (req-grid-service-batch-setbased rule 18). A row is skipped only when
    the read found it holding the derived key; one the read did not return under the id given (an
    id not yet coerced to the column's type, say) still gets the conditional write it always got.

    Skipping on the read is safe because a spine key is derived from the typed row alone, and every
    caller has written or locked that typed row in this transaction before calling: no other
    transaction can move its constituting columns, and so its key, until this one ends.
    """
    derived: dict[str, dict[Any, Any]] = {}
    for obj in objs:
        entity_id = getattr(obj, "entity_id", None)
        if entity_id is not None:
            alias = using or obj._state.db or "default"
            derived.setdefault(alias, {})[entity_id] = obj.derive_natural_key()
    from tap_grid.set_lookup import MAX_BIND_PARAMETERS

    for alias, keys in derived.items():
        spine = Entity.objects.using(alias)
        ids = list(keys)
        stored: dict[Any, Any] = {}
        # One statement per chunk under the backend's bind-parameter bound, as the set lookups read.
        for start in range(0, len(ids), MAX_BIND_PARAMETERS):
            chunk = ids[start : start + MAX_BIND_PARAMETERS]
            stored.update(spine.filter(pk__in=chunk).values_list("pk", "natural_key"))
        for entity_id, key in keys.items():
            if entity_id in stored and stored[entity_id] == key:
                continue
            spine.filter(pk=entity_id).exclude(natural_key=key).update(natural_key=key)


class BaseModelQuerySet(_GuardedWriteQuerySet["BaseModel"]):
    """QuerySet for BaseModel subclasses exposing `.live()` and `.tombstoned()`.

    The filter joins through the FK to Entity (``entity__deleted_at IS NULL``
    for live).
    """

    # The spine natural key is derived, never supplied (req-grid-entity-natural-key-19). A queryset
    # write never calls save, so these keep it true: update(), bulk_update and bulk_create each
    # re-derive the key of every row they wrote whenever a constituting column moved, and write it
    # to the spine.

    def _key_columns(self) -> set[str]:
        """The constituting columns under every name a write can use: a foreign key is both
        ``owner`` and ``owner_id`` to ``update()``."""
        from tap_grid.natural_key import declared_columns

        meta = self.model._meta
        names = set(declared_columns(self.model))
        return names | {getattr(meta.get_field(name), "attname", name) for name in names}

    def _respine_stored(self, objs: list[Any]) -> None:
        """Re-derive the spine key from the rows as stored, not from the objects handed in: a bulk
        write can skip some of them (a conflict ignored, a filtered queryset), and a skipped object's
        values never reached its table."""
        from tap_grid.read_guard import unguarded_read

        pks = [obj.pk for obj in objs if obj.pk is not None]
        if not pks:
            return
        # Re-read by primary key through all_objects, not through self: the write may have changed
        # the very column self filters on. Deriving from stored values is safe for a row the write
        # skipped too: its stored values give back the key it already has.
        # In chunks: one statement cannot bind more values than the backend allows.
        from tap_grid.set_lookup import MAX_BIND_PARAMETERS

        stored = self.model.all_objects.using(self.db)
        with unguarded_read():
            for start in range(0, len(pks), MAX_BIND_PARAMETERS):
                _copy_keys_to_spine(stored.filter(pk__in=pks[start : start + MAX_BIND_PARAMETERS]), using=self.db)

    def update(self, **kwargs: Any) -> int:
        # Django's bulk_update writes through update(); ours re-derives every key after itself.
        if not set(kwargs) & self._key_columns() or _KEYS_DERIVED.get():
            return super().update(**kwargs)
        # SQL cannot compose a key, so a write to a constituting column re-derives the spine key of
        # every row it touched: the rows are named before the write (the filter may match on the
        # very column being changed) and re-read after it. The grid reading its own rows to keep a
        # derived column true is internal maintenance, so the read backstop is not asked.
        from tap_grid.read_guard import unguarded_read

        # The write gate first, so a refused write never gets the unguarded read below. Then, in one
        # transaction: lock and name the matching rows, update exactly those (a row that starts to
        # match after the snapshot is not written, so it cannot be left with a stale key), and
        # re-derive their spine keys.
        self._guard("update", self._queryset_row_types(), fields=kwargs.keys())
        with transaction.atomic(using=self.db):
            with unguarded_read():
                # Locked in primary-key order, so two overlapping updates cannot deadlock on each other.
                pks = list(self.select_for_update(of=("self",)).order_by("pk").values_list("pk", flat=True))
            token = _KEYS_DERIVED.set(True)
            try:
                written = self.model.all_objects.using(self.db).filter(pk__in=pks).update(**kwargs)
            finally:
                _KEYS_DERIVED.reset(token)
            with unguarded_read():
                _copy_keys_to_spine(self.model.all_objects.using(self.db).filter(pk__in=pks), using=self.db)
        return written

    def bulk_update(self, objs: Any, fields: Any, *args: Any, **kwargs: Any) -> int:
        objs = list(objs)
        fields = tuple(fields)
        # One transaction for the write and its spine repair, so neither commits without the other.
        with transaction.atomic(using=self.db):
            token = _KEYS_DERIVED.set(True)
            try:
                written = super().bulk_update(objs, fields, *args, **kwargs)
            finally:
                _KEYS_DERIVED.reset(token)
            if set(fields) & self._key_columns():
                self._respine_stored(objs)
        return written

    def bulk_create(self, objs: Any, *args: Any, **kwargs: Any) -> list[BaseModel]:
        objs = list(objs)
        with transaction.atomic(using=self.db):
            created = super().bulk_create(objs, *args, **kwargs)
            self._respine_stored(objs)
        return created

    def live(self) -> BaseModelQuerySet:
        return self.filter(entity__deleted_at__isnull=True)

    def tombstoned(self) -> BaseModelQuerySet:
        return self.filter(entity__deleted_at__isnull=False)

    def _fetch_all(self) -> None:
        # Read backstop (req-tap-auth-orm-read-backstop): materializing a
        # TAP-managed queryset is a graph read. Every read path (.get, .first,
        # iteration, list(), values()) funnels through _fetch_all, so gating it
        # here fails closed for any caller that reached the ORM without holding
        # grid.read — e.g. a web view that forgot to authorize. Layer 1 of the
        # guard; see tap_grid/read_guard.py.
        if self._result_cache is None:
            from tap_grid.read_guard import enforce_managed_read

            enforce_managed_read(f"orm read {self.model._meta.label}")
        super()._fetch_all()


_BaseModelManagerBase = models.Manager.from_queryset(BaseModelQuerySet)


class LiveManager(_BaseModelManagerBase):  # type: ignore[type-arg]
    """Default manager for BaseModel subclasses — excludes tombstoned entities.

    `LiveManager.get_queryset()` invokes `.live()` so the default-manager
    behavior reads from the same filter expression as the chainable
    `.live()` method — one source of truth.
    """

    def get_queryset(self) -> BaseModelQuerySet:
        return super().get_queryset().live()


class AllObjectsManager(_BaseModelManagerBase):  # type: ignore[type-arg]
    """Unfiltered manager for BaseModel subclasses; includes tombstoned rows.

    Exposes `.live()` and `.tombstoned()` so callers can narrow explicitly
    when needed.
    """


# Sentinel distinguishing "caller passed no flip_changed_fields" from "caller passed
# None" (which means: stamp the full service-writeable surface). The service write
# pipeline passes an explicit touched-set (req-grid-service-write-observation-5); other
# save callers leave it unset and fall back to the update_fields-derived scope.
_FLIP_TOUCHED_UNSET: Any = object()


def natural_key_index_name(db_table: str) -> str:
    """The generated search index's name for a table — unique across tables, ≤ 30 chars.

    Postgres index names are capped at 30 characters by Django. A plain prefix
    truncation would let two long table names sharing their first 27 characters
    generate one name (Codex on #566), so a long name keeps a 19-character prefix for
    readability and a 7-hex digest of the FULL table name for uniqueness.
    """
    base = f"nk_{db_table}"
    if len(base) <= 30:
        return base
    digest = hashlib.sha256(db_table.encode("utf-8")).hexdigest()[:7]
    return f"nk_{db_table[:19]}_{digest}"


def _install_natural_key_index(cls: type[BaseModel]) -> None:
    """Generate the search index from a concrete model's NATURAL_KEY declaration.

    One declaration, one access path (req-grid-entity-natural-key-12): a composite
    index over exactly the declared fields, named ``nk_<table>``. A single declared
    column that is already ``unique`` or ``db_index`` needs nothing more. Registered
    in ``_meta.original_attrs`` as well as ``_meta.indexes`` because the migration
    autodetector only reads indexes the Meta *declared* — without that, the index
    would exist on the class and never in the database.

    A declaration naming a path into a JSON field (``"location.route"``,
    ``req-grid-entity-natural-key-14``) gets an *expression* index, since
    ``Index(fields=...)`` takes columns only: the same ``tap_grid.natural_key`` expressions
    the search filters on, so PostgreSQL can match one to the other. A column-only
    declaration keeps its ``fields=`` index unchanged, so no existing type's migration moves.
    A declaration that cannot be built (an unknown column, a path under a column that is not a
    JSONField) is refused here, at startup, naming the entry — not left to fail as an opaque
    error at the first write or first ``makemigrations``.
    """
    declared = getattr(cls, "NATURAL_KEY", None)
    if declared is None or isinstance(declared, Keyless):
        return
    # A dimension entry is searched on the spine's dimensions, which its GIN index serves
    # (req-grid-entity-natural-key-28); the typed index covers the column and path entries.
    entries = [entry for entry in declared if not is_dimension(entry)]
    if not entries:
        return
    # Only the new syntax is policed here; a column-only declaration behaves exactly as before.
    # The schema-properties check is the guard's (it is a lint on the declaration, not a reason
    # to refuse to boot).
    bad_paths = declaration_problems(cls, [e for e in entries if is_path(e)], check_schema=False)
    if bad_paths:
        raise ImproperlyConfigured(f"{cls.__name__}.NATURAL_KEY cannot be indexed: " + "; ".join(bad_paths))
    if len(entries) == 1 and not is_path(entries[0]):
        field = cls._meta.get_field(entries[0])
        if getattr(field, "unique", False) or getattr(field, "db_index", False):
            return
    name = natural_key_index_name(cls._meta.db_table)
    if any(index.name == name for index in cls._meta.indexes):
        return
    if any(is_path(entry) for entry in entries):
        index = models.Index(*index_expressions(entries), name=name)
    else:
        index = models.Index(fields=entries, name=name)
    # A new list rather than append: Options.indexes may be a tuple, and original_attrs
    # must point at the same object the autodetector will read.
    cls._meta.indexes = [*cls._meta.indexes, index]
    cls._meta.original_attrs["indexes"] = cls._meta.indexes


def install_natural_key_indexes() -> None:
    """Generate the search index for every registered model (called from ``ready()``).

    ``__init_subclass__`` cannot do this — it runs inside ``ModelBase.__new__`` before
    the subclass has its own ``_meta`` or fields — and ``AppConfig.ready()`` is the
    first moment every model, core and plugin alike, is fully loaded. Pure ``_meta``
    writes, no database access, idempotent.
    """
    from tap_grid.registry import get_model_class, list_entity_types

    for entity_type in list_entity_types():
        model = get_model_class(entity_type)
        if isinstance(model, type) and issubclass(model, BaseModel):
            _install_natural_key_index(model)


def _stores_event_fields(instance: Any, update_fields: Any) -> bool:
    """Whether a save stores what the row's event time is derived from (every field, or a declared one)."""
    if update_fields is None:
        return True
    declared = set(declared_fields(declaration_for(instance)))
    if getattr(type(instance), "ENTITY_TYPE", None) == "edge":
        return bool(declared) and "properties" in update_fields
    return bool(declared & set(update_fields))


def _entity_event_columns(entity: Any) -> dict[str, Any]:
    """The three event columns as an entity row object holds them."""
    return {name: getattr(entity, name, None) for name in SPINE_EVENT_FIELDS}


def _pointer_batch(entity_type: str, active_batch_id: str | uuid.UUID | None) -> uuid.UUID | None:
    """The batch a save names on the spine as last to change and last to observe the row.

    The active batch, as a UUID. None for a batch's own row: a batch cannot be written in a batch,
    so it names none. Inside the write pipeline a missing batch is refused, not written as a null
    pointer (req-grid-entity-batch-pointers rule 6); outside it (a named below-pipeline writer, a
    test fixture) there is no batch to name and the pointers are left as they are.

    TAP-IMPLEMENTS: req-grid-entity-batch-pointers@c1f78f4f57a4/b5ccd9e8f09e (derivation) — rules 2, 5 and 6: the
        one decision of which batch a changing save names on the spine, which ``BaseModel.save``
        writes in the statement that increments ``version``, as changer and observer at once.
    """
    if entity_type == "batch":
        return None
    if not active_batch_id:
        from tap_grid.write_guard import pipeline_active

        if pipeline_active():
            from tap_grid.exceptions import ServiceEvidenceError

            raise ServiceEvidenceError(
                f"a write that changes a {entity_type} has no batch in context; a change names the "
                "batch that made it, so nothing is written"
            )
        return None
    return active_batch_id if isinstance(active_batch_id, uuid.UUID) else uuid.UUID(str(active_batch_id))


#: The one history declaration every BaseModel subclass inherits. A module name of its own, so core
#: can write a history row itself where no save happens: the final row a retirement writes
#: (req-grid-entity-spine-copies rule 13, tap_grid.spine_copies).
BASE_HISTORY = TapHistoricalRecords(
    get_user=_get_history_user,
    inherit=True,
    bases=[HistoricalBatchRecord],
    # The subject column needs no index of its own: the history builder's (entity, history_id)
    # index leads with it (Issue# 2195 - tap).
    no_db_index=["entity"],
)


class BaseModel(models.Model):
    """Abstract base for all domain ORM models (not Entity/EntityType/User).

    Enforces the TAP pattern: every domain object has a corresponding Entity
    on the Entity Spine. Concrete subclasses must declare:

        ENTITY_TYPE: ClassVar[str] = "<slug>"

    This drives auto-Entity creation on save, model registry lookup, and
    entity-type validation. Saving a concrete subclass that omits ENTITY_TYPE
    raises ImproperlyConfigured.

    Edge constraints:
        Subclasses can define OUTBOUND_EDGES and INBOUND_EDGES to constrain
        which edge types can connect to which node types. See constraints.py.

    FLIP integration:
        FLIP is default-on. Every service-writeable field (declared in
        FIELD_CRUD_SCHEMA) is automatically stamped with the active batch_id on
        save. Set INTERNAL_ONLY = True to exclude a model type from both
        generic CRUD and FLIP stamping.

    Tombstone:
        objects — default manager, excludes tombstoned entities (deleted_at set).
        all_objects — unfiltered manager, includes tombstoned entities.
    """

    # Grid-table classification (req-grid-table-classification.sec): being a
    # BaseModel IS being a grid domain table. Declared once here, inherited by
    # every subclass; a subclass declaring it (any value) fails at import — see
    # the guard in __init_subclass__. Security consumers (the ORM read backstop
    # and the search-role DB grant) derive their table sets from this.
    GRID_TABLE_ROLE: ClassVar[str] = "domain"

    ENTITY_TYPE: ClassVar[str]
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]]

    # Natural-key declaration (req-grid-entity-natural-key). THREE states, not two —
    # the same discipline we apply to observed data, applied to our own metadata:
    #
    #   a tuple of property names  this type is keyed by those properties
    #   KEYLESS (+ a reason)       this type observes no source object, on purpose
    #   None                       NOBODY HAS DECLARED YET — fails the guard
    #
    # `None` is not a synonym for keyless. A type that silently defaulted to keyless
    # would drop out of correlation without anyone deciding that, which is exactly
    # the absence-of-evidence-as-evidence-of-absence failure. So the guard in
    # tap_grid/tests/test_natural_key.py reds on an undeclared registered type, and a
    # new model has to say which it is.
    #
    # Constituting properties are the SOURCE's stable identifiers wherever one
    # exists: a repository keyed on its source-assigned numeric id survives rename
    # and transfer as one row. A name is constitutive only where the source offers
    # nothing better, and there a rename is honestly a new object.
    #
    # An entry names a column — or, where the source's identity lives inside a JSON
    # document, a path into a JSONField: "location.route" (req-grid-entity-natural-key-14).
    # The path form is read by one parser (tap_grid.natural_key) for the payload, the search,
    # the index and the lock.
    NATURAL_KEY: ClassVar[tuple[str, ...] | Keyless | None] = None
    # Event time (req-grid-entity-event-time rule 1): which of this model's own fields say when
    # the thing happened or held in the world, as its source states it.
    #   Moment(field, kind)              it happened at that time
    #   Interval(start, kind, end=None)  it began to hold at the start and held until the end
    #   NO_EVENT_TIME                    this type has no such time, on purpose
    #   None                             undeclared: nothing is derived, and plugin validation says so
    # Edge types declare theirs in the edge type's definition instead (rule 20).
    EVENT_TIME: ClassVar[Moment | Interval | NoEventTime | None] = None
    # Required when NATURAL_KEY is KEYLESS; says why there is no source thing.
    NATURAL_KEY_REASON: ClassVar[str] = ""

    @classmethod
    def normalize_natural_key(cls, values: dict[str, object]) -> dict[str, object]:
        """The canonical spelling of this type's natural key (unified-systems-com/tap#1265). Identity by default.

        ``values`` maps each declared ``NATURAL_KEY`` entry to its value, a hole as ``None``.
        Return the same entries with every value in the form the row stores. Use this for a rule
        that spans entries; a rule over one field belongs in that field's ``to_python``
        (``req-grid-entity-natural-key-19``).

        Core applies it before it builds the identity lock key, in the importer's in-batch index,
        in the lookup (``find_existing``, ``find_by_natural_key``), to keys that arrive only as
        references (edge endpoints, removal targets, anchors), and to the row's own fields in
        ``prepare_for_write``'s default, so the rule is stated once. It must be pure,
        deterministic and idempotent: no instance, no database, the same answer every time.
        Changing a type's rule changes its stored keys: ship it as a re-key with a migration.
        """
        return values

    # Containment (req-grid-service-delete-cascade): the edge types through which THIS
    # node contains children, so `delete_node(..., cascade="contained")` retires them
    # with it. A dedicated declaration, deliberately not a flag inside OUTBOUND_EDGES —
    # that tuple is edge PERMISSION and carries no delete semantics (ruled 2026-09-17).
    # Every type named here must also be a permitted outbound edge type (guarded at
    # class creation). Undeclared means reference: never followed by a cascade.
    CONTAINMENT_EDGES: ClassVar[tuple[str, ...]] = ()
    # Compound edge (req-grid-edge-compound): set on the MIDDLE node's model, never on an end. A
    # dict naming the role edges — "source" (sender → this node), "destination" (this node →
    # receiver), optional "carrier" and "path" — and "retires_with", the ends whose retirement
    # retires this node too, by a plain delete or a cascade. None: this type is not a middle node.
    # Parsed by tap_grid.compound_edges.parse_compound_edge, at class creation and at every read.
    COMPOUND_EDGE: ClassVar[dict[str, Any] | None] = None
    # Which path ends a node of this type when reconcile must not (req-grid-reconcile-ended-by).
    # "producer": the plugin that writes the node retires it by its own write, on its own
    # evidence. "cascade": the node ends only when the node that contains it ends. Either way
    # reconcile never makes the type a retirement candidate, and it needs no [falsifiers] row.
    # None: reconcile may propose it, and a falsifier judges the proposal. A contained cascade
    # reaches the type whatever it declares.
    ENDED_BY: ClassVar[str | None] = None
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict]] = {}
    # Write surface declarations — concrete subclasses override these.
    # SERVICE_CRUD_SCHEMA is synthesized from them at class definition time.
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {}
    CREATE_REQUIRED: ClassVar[list[str]] = []
    # REPLACE_REQUIRED: not declared here; synthesizer falls back to CREATE_REQUIRED.
    PATCH_EXTRA_FIELDS: ClassVar[dict[str, dict]] = {}
    SERVICE_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {}
    HOTLINKS: ClassVar[list[dict]] = []
    DEFAULT_DISPLAY: ClassVar[dict[str, Any]] = {}
    INTERNAL_ONLY: ClassVar[bool] = False
    # History scope (req-grid-history-optout). Default ON: a type that says nothing gets a
    # Historical<Type> model and table exactly as before. A type that declares False gets
    # neither — no table, no `history` manager, no history row on save or delete — and
    # every history consumer degrades explicitly (tap_grid.history.HistoryNotTracked).
    # Inherited like the other ClassVars, so an abstract intermediate can set it for a
    # subtree. Flipping it on an existing type drops (False) or creates an empty (True)
    # history table in the owning app's next migration: recorded history is lost.
    TRACK_HISTORY: ClassVar[bool] = True

    # The version of this type's definition, set by its author (req-grid-entity-model-version
    # rule 1). A type that states none is at version 1. Raise it with the migration that moves
    # the stored rows, and by hand for a change of meaning the fingerprint guard cannot see
    # (rule 8). It is the DECLARED version; the one applied to a grid's rows is
    # EntityType.model_version (tap_grid.model_version).
    MODEL_VERSION: ClassVar[int] = 1

    objects = LiveManager()
    all_objects = AllObjectsManager()

    # History tracking — enabled by default for every concrete BaseModel subclass; DSH
    # creates a separate HistoricalX table per concrete model in each app. A subclass
    # opts out with TRACK_HISTORY = False (req-grid-history-optout; TapHistoricalRecords
    # skips it). No retention limits yet: retention policy and per-app / grid-wide scope
    # remain backlogged under req-grid-history-scope.
    #
    # Each history row says which batch produced it in its own `batch_id` column, declared on the
    # history model's base (`HistoricalBatchRecord`), not copied from the typed row: the typed
    # `batch_id` was removed with the spine copies (Issue# 1288 - tap) and the spine's batch
    # pointers name only the last writer (req-grid-entity-batch-pointers rules 7 and 10).
    history = BASE_HISTORY

    entity = models.OneToOneField(
        Entity,
        on_delete=models.CASCADE,
        related_name="%(class)s",
    )
    flip_map = models.JSONField(
        default=dict,
        blank=True,
        help_text="FLIP field-path-to-batch-id map: tracks which batch last set each provenance-tracked field.",
    )
    # Copies of two values of this row's Entity (req-grid-entity-spine-copies), for a future database
    # policy that decides from this table's own columns. The database keeps them in step: a trigger
    # on the entity table pushes a change, a trigger on this table fills them on every insert and
    # update (tap_grid.spine_copies). No Python code writes them; the write guard refuses a write that
    # names one. The entity row is the authority; read it, not these.
    spine_deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="Copy of Entity.deleted_at, kept by the database. Empty while the entity is live.",
    )
    spine_dimensions = models.JSONField(
        default=dict,
        blank=True,
        editable=False,
        help_text="Copy of Entity.dimensions in the stored shape, kept by the database.",
    )

    class Meta:
        abstract = True

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)

        # Table-classification guard (req-grid-table-classification.sec-3): a
        # subclass may never declare GRID_TABLE_ROLE — "domain" is inherited, and
        # spine is core-only (Entity/EntityType). Even a redundant "domain" is
        # rejected: classification drives the read backstop and the DB grant, so
        # a declarable value in a subclass body is an editable security surface.
        # Runs before any registry side effects so the failure is clean.
        if "GRID_TABLE_ROLE" in cls.__dict__:
            raise ImproperlyConfigured(
                f"{cls.__name__} declares GRID_TABLE_ROLE; grid-table classification "
                "is inherited from BaseModel and may never be declared by a subclass "
                "(req-grid-table-classification.sec)."
            )

        # TRACK_HISTORY must be a real bool (req-grid-history-optout-3): it decides whether a
        # table exists, so a truthy string or None typed by mistake must not pass silently.
        if not isinstance(getattr(cls, "TRACK_HISTORY", True), bool):
            raise ImproperlyConfigured(
                f"{cls.__name__}.TRACK_HISTORY must be True or False, got "
                f"{cls.TRACK_HISTORY!r} (req-grid-history-optout)."
            )

        # MODEL_VERSION must be a whole number, 1 or greater (req-grid-entity-model-version
        # rule 1): it is compared and ordered, so a string or a float must not pass silently.
        if "MODEL_VERSION" in cls.__dict__:
            from tap_grid.model_version import ModelVersionError, declared_version

            try:
                declared_version(cls)
            except ModelVersionError as error:
                raise ImproperlyConfigured(f"{error} (req-grid-entity-model-version).") from error

        # FIELD_VALIDATION_SCHEMA invariants run first — before any registry side effects.
        # If these raise, nothing has been registered and the failure is clean.
        _check_field_schemas(cls)

        # FIELD_CRUD_SCHEMA contract — concrete subclasses must declare FIELD_CRUD_SCHEMA.
        # SERVICE_CRUD_SCHEMA is synthesized from it.
        _check_service_contract(cls)
        if "ENTITY_TYPE" in cls.__dict__:
            cls.SERVICE_CRUD_SCHEMA = _build_service_schemas(cls)

        # HOTLINKS invariants — only validate if this class declares HOTLINKS directly.
        if "HOTLINKS" in cls.__dict__:
            from tap_grid.hotlink import _check_hotlinks

            _check_hotlinks(cls)

        # Register in the entity model registry if this subclass declares ENTITY_TYPE
        # in its own class body (not inherited). Abstract subclasses omit ENTITY_TYPE.
        entity_type = cls.__dict__.get("ENTITY_TYPE")
        if entity_type is not None:
            from tap_grid.registry import register_entity_type

            register_entity_type(entity_type, cls)
            # The search index is generated from the NATURAL_KEY declaration — but not
            # here: __init_subclass__ runs inside ModelBase.__new__ before the subclass
            # has its own _meta or any fields. tap_grid.apps.TapGridConfig.ready()
            # installs it once every model is loaded (req-grid-entity-natural-key-12).

        # Register edge constraints. Use ENTITY_TYPE when declared; fall back to
        # class name for abstract intermediaries that define edge shapes.
        constraint_type = entity_type or cls.__name__.lower()
        outbound = getattr(cls, "OUTBOUND_EDGES", None)
        inbound = getattr(cls, "INBOUND_EDGES", None)

        # CONTAINMENT_EDGES ⊆ permitted outbound edge types (req-grid-service-delete-
        # cascade-12): a containment declaration naming an edge the model may not even
        # emit is a citation that does not resolve, and a cascade would follow nothing.
        containment = getattr(cls, "CONTAINMENT_EDGES", ())
        if containment:
            permitted = {
                edge.get("type")
                for entry in (outbound or [])
                for edge in entry.get("edges", [])
                if isinstance(edge, dict)
            }
            unknown = sorted(set(containment) - permitted)
            if unknown:
                raise ImproperlyConfigured(
                    f"{cls.__name__}.CONTAINMENT_EDGES names {unknown}, which OUTBOUND_EDGES does not "
                    "permit. Containment is a subset of permission (req-grid-service-delete-cascade-12)."
                )
        if "COMPOUND_EDGE" in cls.__dict__:
            _check_compound_edge(cls, containment)
        _check_ended_by(cls)
        if outbound is not None or inbound is not None:
            from tap_grid.constraints import register_constraints

            register_constraints(constraint_type, outbound, inbound)

    @classmethod
    def find_existing(cls, **properties: Any) -> BaseModel | None:
        """Find the one live row this type's declared constituting properties name.

        The search generated from ``NATURAL_KEY`` (``req-grid-entity-natural-key-12``):
        a composite filter on this typed table over exactly the declared fields, among
        live rows only. **No dimension participates** (``-10``): dimension values vary
        by collection path, not only by observer — an account node minted once per
        repository carries whichever repository was walked last — so a dimension
        filter would fail to find a row's own previous write.

        Returns the row on exactly one match and ``None`` on zero. An absent
        constituting value — ``None``, the grid's own unobserved marker — is ``None``
        without a query: a source that offered no stable id genuinely cannot be found
        again, and the honest answer is "not found", not a match on a hole. A declared entry
        may be a path into a JSON field (``"location.route"``,
        ``req-grid-entity-natural-key-14``) — pass it as ``**{"location.route": value}`` — and
        for one the value is compared typed (``123`` is not ``"123"``); the caller reads the
        payload through :func:`tap_grid.natural_key.constituting_properties`, which maps a missing
        key and a JSON ``null`` to ``None`` too. ``""`` is
        NOT treated as absent: it is the grid's observed-empty marker
        (``grid-null-unobserved`` convention), and a natural key can legitimately
        contain one — an organisation-scoped `actions_secret` has no `full_name` by
        design, not because it went unobserved. Conflating the two here meant every
        such row failed to resolve against its own prior write and gained a fresh
        duplicate on every import (Issue# 866 - tap). More than one live match raises
        :class:`~tap_grid.natural_key.AmbiguousIdentity` — the search never selects.

        Called by :func:`tap_grid.services.resolve_identity` inside the importer's
        per-batch transaction (Issue# 594 - tap); this is the gate identity phase 3
        actually reads (``req-grid-entity-natural-key-9``).
        """
        declared = getattr(cls, "NATURAL_KEY", None)
        if declared is None:
            raise ImproperlyConfigured(
                f"{cls.__name__} has not declared NATURAL_KEY; declare the constituting "
                "properties or KEYLESS with a reason (req-grid-entity-natural-key-5)."
            )
        if isinstance(declared, Keyless):
            raise TypeError(
                f"{cls.ENTITY_TYPE} is KEYLESS ({cls.NATURAL_KEY_REASON}); it observes no "
                "source object, so it has no search."
            )
        expected, given = set(declared), set(properties)
        if expected != given:
            raise ValueError(
                f"find_existing({cls.ENTITY_TYPE}) takes exactly the declared constituting "
                f"properties {tuple(declared)}: missing={sorted(expected - given)}, "
                f"unexpected={sorted(given - expected)}"
            )
        # The type's own spelling, so a caller holding a short form finds the canonical row (tap#1265).
        properties = normalized_key_values(cls, properties)
        if any(properties[name] is None for name in declared):
            return None
        # One query, capped: the message names candidates, it does not enumerate a grid.
        rows: list[BaseModel] = list(search(cls.objects.live(), properties)[:11])
        if not rows:
            return None
        if len(rows) > 1:
            raise AmbiguousIdentity(cls.ENTITY_TYPE, properties, [row.entity_id for row in rows])
        return rows[0]

    def derive_natural_key(self) -> str | None:
        """This row's natural key from its own constituting values (``req-grid-entity-natural-key-19``).

        Through :func:`tap_grid.natural_key.compose_natural_key`, the one function the lock key also
        uses, so field-coerced values compose the same way before and after the row exists. Never
        authored — the pattern :meth:`get_name` follows for ``Entity.name``. ``None`` for a KEYLESS
        type and for a row with any constituting value unobserved. Output only: nothing finds,
        merges or refuses a row by it (``-21``).
        """
        from tap_grid.natural_key import declared_columns, row_natural_key

        # attname, so a foreign key composes as the id the column stores — what the catch-up sync
        # reads (tap_grid.spine_natural_key) — never as the related row's str().
        meta = self._meta
        row = {
            column: getattr(self, getattr(meta.get_field(column), "attname", column))
            for column in declared_columns(type(self))
        }
        return row_natural_key(type(self), row, self.key_dimensions())

    def key_dimensions(self) -> dict[str, Any] | None:
        """The dimension map a dimension entry of this type's key reads (``req-grid-entity-natural-key-28``).

        ``None`` for a type keyed on no dimension, so no other type pays a read. Before the spine row
        exists it is the map a create stores: the type's declared defaults with the caller's
        ``_initial_dimensions`` over them, both in stored shape. After, it is ``Entity.dimensions``,
        which a keyed dimension never leaves (``-31``).
        """
        from tap_grid.natural_key import keyed_dimension_entries

        if not keyed_dimension_entries(type(self)):
            return None
        if self.entity_id is not None:
            return dict(Entity.objects.filter(pk=self.entity_id).values_list("dimensions", flat=True).first() or {})
        from tap_grid.dimension_map import defaults

        merged: dict[str, Any] = dict(defaults(getattr(type(self), "DEFAULT_DIMENSIONS", {}) or {}))
        merged.update(getattr(self, "_initial_dimensions", None) or {})
        return merged

    @classmethod
    def writer_key_dimensions(cls, raw: Any) -> dict[str, Any] | None:
        """A writer's dimension map as a create of this type would store it, for identity (``-28``).

        The type's declared defaults with the writer's map over them, in stored shape, so a lookup
        reads exactly what the create would write. ``None`` for a type keyed on no dimension. A map
        the vocabulary cannot settle is returned as given: the write that follows refuses it with
        its own reason.
        """
        from tap_grid.natural_key import keyed_dimension_entries

        if not keyed_dimension_entries(cls):
            return None
        from tap_grid.dimension_map import DimensionWriteError, defaults, supplied

        try:
            merged: dict[str, Any] = dict(defaults(getattr(cls, "DEFAULT_DIMENSIONS", {}) or {}))
            merged.update(supplied(raw or {}))
        except (DimensionWriteError, LookupError):
            return dict(raw or {})
        return merged

    def missing_key_dimensions(self) -> list[str]:
        """The dimension entries of this type's key a create would leave without a value (``-30``).

        Each entry is resolved first (:func:`~tap_grid.natural_key.key_dimension`), so a create that
        never searches is held to eligibility too (``-29``): an undeclared dimension raises
        ``LookupError`` and one without ``usable_in_keys`` raises ``ValueError``.
        """
        from tap_grid.natural_key import constituting_properties, key_dimension, keyed_dimension_entries

        entries = keyed_dimension_entries(type(self))
        if not entries:
            return []
        for entry in entries:
            key_dimension(type(self), entry)
        values = constituting_properties(entries, {}, self.key_dimensions())
        return [entry for entry in entries if values[entry] is None]

    def _stored_natural_key(self, update_fields: Iterable[str]) -> str | None:
        """The natural key after a partial save: constituting values the save wrote come from this
        instance, the ones it left out are read back from the row, which still holds them."""
        from tap_grid.natural_key import declared_columns, row_natural_key

        meta = self._meta
        saved = set(update_fields)
        attnames = {column: getattr(meta.get_field(column), "attname", column) for column in declared_columns(type(self))}
        unsaved = [attname for column, attname in attnames.items() if column not in saved and attname not in saved]
        stored = (
            type(self)._base_manager.db_manager(self._state.db).filter(pk=self.pk).values(*unsaved).first() if unsaved else {}
        )
        if stored is None:
            return None
        row = {
            column: stored[attname] if attname in unsaved else getattr(self, attname)
            for column, attname in attnames.items()
        }
        return row_natural_key(type(self), row, self.key_dimensions())

    def _stored_event_time(self, update_fields: Iterable[str]) -> Any:
        """The event time after a partial save: declared values the save wrote come from this
        instance, the ones it left out are read back from the row, which still holds them. The
        spine never states a time the stored fields could not reproduce. An edge's declared
        values all live in ``properties``, which a save stores whole or not at all."""
        declaration = declaration_for(self)
        if getattr(type(self), "ENTITY_TYPE", None) == "edge":
            return derive_for_instance(self)
        saved = set(update_fields)
        meta = self._meta
        attnames = {name: getattr(meta.get_field(name), "attname", name) for name in declared_fields(declaration)}
        unsaved = [attname for name, attname in attnames.items() if name not in saved and attname not in saved]
        stored = (
            type(self)._base_manager.db_manager(self._state.db).filter(pk=self.pk).values(*unsaved).first()
            if unsaved
            else {}
        ) or {}
        return derive(
            declaration,
            lambda name: stored.get(attnames[name]) if attnames[name] in unsaved else getattr(self, attnames[name], None),
        )

    def get_name(self) -> str:
        """Return the name for the auto-created Entity.

        Defaults to empty string. Subclasses may override to provide a
        meaningful label without requiring callers to set it explicitly.
        The returned value is stored as Entity.name (a materialized projection
        for cross-type query efficiency).
        """
        return ""

    def _confirm_entity(self) -> None:
        """Validate that the attached Entity exists and has the correct entity_type.

        Called on save when entity_id is already set (explicit-entity path).
        Raises ValueError if the entity is missing or its type doesn't match.
        """
        entity_type = self.ENTITY_TYPE
        if not Entity.objects.filter(pk=self.entity_id, entity_type=entity_type).exists():
            raise ValueError(
                f"Entity {self.entity_id} does not exist on the spine or its "
                f"entity_type does not match '{entity_type}' "
                f"(required by {self.__class__.__name__})."
            )

    def validate(self) -> None:
        """Whole-record validation hook. Override for cross-field business rules.

        Called by full_validate() after per-field checks. Base implementation is
        a no-op. Raise ValidationError with a field-keyed dict for field errors,
        or a plain message for non-field (__all__) errors.
        """

    def full_validate(self) -> None:
        """Run all declared FIELD_VALIDATION_SCHEMA validators and the whole-record hook.

        Collects every error before raising so callers see the complete picture.
        Can be called without saving (req-grid-entity-validation-11).

        Raises ValidationError({field: [messages]}) if any checks fail.
        """
        errors: dict[str, list[str]] = {}
        schemas: dict[str, dict] = self.__class__.FIELD_VALIDATION_SCHEMA

        for field_name, entry in schemas.items():
            # ACID-6 (deferred): verify the key is actually an attribute on this instance.
            # Full field-vs-model-field distinction isn't possible at __init_subclass__ time
            # due to Django metaclass ordering; we catch it here instead.
            if not hasattr(self, field_name):
                raise ImproperlyConfigured(
                    f"{self.__class__.__name__}.FIELD_VALIDATION_SCHEMA: '{field_name}' is not an "
                    f"attribute of this model."
                )

            validation = entry["validation"]
            field_value = getattr(self, field_name)

            if validation == "jsonschema":
                try:
                    # A loaded or saved row holds dates as date/datetime objects, which JSON Schema
                    # (strings only) cannot check: validate the ISO text the payload carried.
                    if isinstance(field_value, datetime.date):
                        field_value = field_value.isoformat()
                    # A row read back holds a UUIDField as uuid.UUID, which a string schema refuses; check its canonical
                    # string, as the payload carried it.
                    if isinstance(field_value, uuid.UUID):
                        field_value = str(field_value)
                    jsonschema_validate(field_value, entry["schema"])
                except jsonschema.ValidationError as exc:
                    errors.setdefault(field_name, []).append(exc.message)

            elif validation == "function":
                method = getattr(self, f"validate_{field_name}")
                try:
                    method()
                except ValidationError as exc:
                    try:
                        for key, msgs in exc.message_dict.items():
                            errors.setdefault(key, []).extend(str(m) for m in msgs)
                    except AttributeError:
                        errors.setdefault(field_name, []).extend(exc.messages)

        # Hotlink consistency check (skipped on first save when entity_id is None).
        from tap_grid.hotlink import validate_hotlinks

        try:
            validate_hotlinks(self)
        except ValidationError as exc:
            try:
                for key, msgs in exc.message_dict.items():
                    errors.setdefault(key, []).extend(str(m) for m in msgs)
            except AttributeError:
                errors.setdefault("__all__", []).extend(exc.messages)

        # Whole-record hook
        try:
            self.validate()
        except ValidationError as exc:
            try:
                for key, msgs in exc.message_dict.items():
                    errors.setdefault(key, []).extend(str(m) for m in msgs)
            except AttributeError:
                errors.setdefault("__all__", []).extend(exc.messages)

        if errors:
            raise ValidationError(errors)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the model, auto-creating its Entity if one is not already set.

        - No entity set: creates Entity atomically with this save (transaction.atomic).
        - Entity already set: confirms it exists and has the correct entity_type.
        - skip_validation=True: bypasses full_validate() (for migrations / fixtures).
        - _spine_just_created=True: signal from `_execute_write_pipeline` that
          the Entity row was JUST created in the prespecified-id create branch
          (see services.py). When set, the existing-entity save path skips its
          spine_updates step because spine fields (name, dimensions, version=1,
          updated_at) were correctly set during the immediately-preceding
          `Entity.objects.create(...)`. This makes the prespecified-id create
          path land at version=1, matching the auto-create branch. Internal
          control-flow signal only — not derived from any input. See
          req-grid-service-batch-occ-2 single-bump invariant.

        FLIP: update_flip_map() is called before the DB write so flip_map changes
        are always atomic with the field changes that triggered them.
        """
        # Write backstop (req-tap-auth-write-batch-routing): a node/edge save must
        # go through the service layer, which opens the write scope. A direct save
        # from a view/panel/command fails closed. Layer 1 of the write guard.
        from tap_grid.write_guard import enforce_service_write

        _snapshot_update_fields(kwargs)
        enforce_service_write(
            "save",
            self._meta.label,
            fields=kwargs.get("update_fields"),
            may_insert=_save_may_insert(self, kwargs),
            may_update=_save_may_update(kwargs),
        )

        # A type whose rows are behind its code takes no write until migrations are applied
        # (req-grid-entity-model-version rule 4). One dictionary test where every type agrees.
        from tap_grid.model_version import refuse_if_pending, row_type_slug

        versioned_type = row_type_slug(self)
        if versioned_type is not None:
            refuse_if_pending(versioned_type, "a write to it", using=self._state.db or "default")

        skip_validation: bool = kwargs.pop("skip_validation", False)
        spine_just_created: bool = kwargs.pop("_spine_just_created", False)
        flip_changed_fields: Any = kwargs.pop("flip_changed_fields", _FLIP_TOUCHED_UNSET)
        # The values the write pipeline compared this save against, so a field tracked per key is
        # stamped only on the keys that moved (req-grid-flip-nested rule 4). Absent on a direct save.
        flip_before: dict[str, Any] | None = kwargs.pop("_flip_before", None)
        # The keys a keep-absent replace sent for each tracked field: a key it kept without sending
        # is not the writer's and is never stamped as such (req-grid-flip-nested rule 4).
        flip_carried: dict[str, Any] | None = kwargs.pop("_flip_carried", None)
        # The collection window the writer stated for this object, already settled by the write
        # pipeline (req-grid-entity-collection-time). Absent means none was stated: where this
        # save names its batch on the spine, the pair is written empty, so a pair is never left
        # standing for a batch that did not state one (rule 5).
        collected: dict[str, Any] = kwargs.pop("_collected", None) or {"collected_start": None, "collected_end": None}
        # The GRIFT envelope of a node the import replaces: its dimensions reach the spine after this
        # save, in the importer's post-pass, and the history row this save writes records the map
        # the write settles on, not the one the row held before (req-grid-entity-spine-copies rule 12).
        spine_intent: dict[str, Any] | None = kwargs.pop("_spine_intent", None)
        self._prepare_for_write_checked()
        if not skip_validation:
            self.full_validate()

        entity_type = getattr(self.__class__, "ENTITY_TYPE", None)
        if entity_type is None:
            raise ImproperlyConfigured(f"{self.__class__.__name__} must declare ENTITY_TYPE: ClassVar[str].")

        # FLIP: update flip_map from the batch in the CallerContext, before the DB write so it is
        # atomic with the field changes. The history row names the same batch (HistoricalBatchRecord).
        from tap_grid.caller_context import get_caller_context
        from tap_grid.flip import update_flip_map
        from tap_grid.spine_copies import stash_history_copies

        ctx = get_caller_context()
        active_batch_id = ctx.batch_id if ctx else None

        # The spine's batch pointers (req-grid-entity-batch-pointers). A save is a change, so the
        # batch that makes it is named on the row as the last to change and the last to observe
        # it. Inside the write pipeline a change with no batch in context is refused, never
        # written with a null pointer (rule 6). A batch's own row is not written in a batch.
        pointer_batch = _pointer_batch(entity_type, active_batch_id)

        update_fields = kwargs.get("update_fields")
        if flip_changed_fields is not _FLIP_TOUCHED_UNSET:
            # Explicit touched-set from the service write pipeline. A list scopes FLIP
            # to exactly those fields; None means the full service-writeable surface
            # (replace semantics). See req-grid-service-write-observation-5.
            changed_fields = flip_changed_fields
        else:
            changed_fields = list(update_fields) if update_fields is not None else None
        if update_flip_map(self, changed_fields, active_batch_id, before=flip_before, carried=flip_carried):
            if update_fields is not None:
                kwargs["update_fields"] = list(update_fields) + ["flip_map"]

        # The spine natural key is the grid's, derived here on every save from the declared columns
        # (req-grid-entity-natural-key-19); nothing a caller supplies reaches it.
        natural_key = self.derive_natural_key()

        # Event time (req-grid-entity-event-time rule 3): derived here on every save from the
        # fields the model declares, and written with `name` and `natural_key`. A value that
        # cannot be stored truthfully leaves them empty; the pipeline reports why (rule 12).
        event_time = derive_for_instance(self)

        if self.entity_id is None:
            # A type keyed on a dimension is held to it on a direct save too, not only through the
            # service layer: the dimension must be eligible and present (req-grid-entity-natural-key-29, -30).
            try:
                missing = self.missing_key_dimensions()
            except (LookupError, ValueError) as error:
                raise ValidationError(str(error)) from error
            if missing:
                raise ValidationError(
                    f"{entity_type} is keyed on {missing}; a create must supply a value for each "
                    "(req-grid-entity-natural-key-30)."
                )
            with transaction.atomic():
                # Defaults stamped src: default, the caller's values over them
                # (req-grid-dimension-reference-3), then the grid's own `tap.time` dimension from
                # the event time just derived (req-grid-entity-event-time rule 3).
                from tap_grid.dimension_map import settle

                base_dims = dict(getattr(self.__class__, "DEFAULT_DIMENSIONS", {}))
                caller_dims: Any = getattr(self, "_initial_dimensions", {})
                self.entity = Entity.objects.create(
                    entity_type=entity_type,
                    name=self.get_name(),
                    natural_key=natural_key,
                    dimensions=settle(
                        base_dims, caller_dims, grid=event_time.as_dimensions(), where=f"{entity_type} dimensions"
                    ),
                    # A create is a change and an observation; `last_observed_at` takes the
                    # row's own `updated_at` at insert (rule 5).
                    last_changed_batch_id=pointer_batch,
                    last_observed_batch_id=pointer_batch,
                    **event_time.as_columns(),
                    # The window the creating batch stated, if it named itself on the row.
                    **(collected if pointer_batch is not None else {}),
                )
                from tap_grid.flip_keys import stamp_dimension_entries

                stamp_dimension_entries(self, {}, self.entity.dimensions, active_batch_id)
                with stash_history_copies(
                    self,
                    self.entity.deleted_at,
                    self.entity.dimensions,
                    active_batch_id,
                    event_time=event_time.as_columns(),
                ):
                    super().save(*args, **kwargs)
        else:
            self._confirm_entity()

            if spine_just_created:
                # The pipeline pre-created the Entity moments ago (services.py
                # prespecified-id branch). Spine fields are already correct:
                # name from instance.get_name(), dimensions from caller-merged,
                # version=1, updated_at from the create. This save is the SAME
                # logical create operation, so skip spine_updates to preserve
                # the single-bump invariant — exactly one version increment
                # per logical mutation.
                # The pipeline wrote the derived event time on the entity row it created just now.
                # The keys the creating writer set get its entries (req-grid-flip-nested rule 12).
                from tap_grid.flip_keys import stamp_dimension_entries

                stamp_dimension_entries(self, {}, self.entity.dimensions, active_batch_id)
                with stash_history_copies(
                    self,
                    self.entity.deleted_at,
                    self.entity.dimensions,
                    active_batch_id,
                    event_time=_entity_event_columns(self.entity),
                ):
                    super().save(*args, **kwargs)
                return

            # The event time and the `tap.time` dimension this save writes to the spine, worked out
            # before the typed row is saved, so the history row the save writes records the map the
            # write settles on (req-grid-entity-spine-copies rule 12). The values a partial save
            # leaves out are read back from the row; this save does not write those columns, so the
            # row holds the same values before and after it.
            event_updates: dict[str, Any] = {}
            # The event time the entity row holds after this save, which its history row records
            # (req-grid-history-event-time rule 2): the stored one, unless the save stores what it
            # is derived from.
            settled_event_time: dict[str, Any] = _entity_event_columns(self.entity)
            time_update: Any = None
            stored_dims = self.entity.dimensions or {}
            settled_dims: dict[str, Any] = dict(stored_dims)
            new_dims: dict[str, Any] = dict(stored_dims)
            if _stores_event_fields(self, kwargs.get("update_fields")):
                if kwargs.get("update_fields") is not None:
                    event_time = self._stored_event_time(kwargs["update_fields"])
                settled_event_time = event_time.as_columns()
                event_updates = {
                    name: value
                    for name, value in event_time.as_columns().items()
                    if getattr(self.entity, name) != value
                }
                # The kind, as the row's `tap.time` dimension, in the spine statement below: set where
                # an event time was derived, removed where none was. Written only when it differs.
                # Written as a key-level database expression, not a whole map from this instance's
                # copy, so a dimension another writer changed since the row was read is not lost.
                from tap_grid.dimension_map import grid_derived_update, with_grid_derived

                new_dims = dict(with_grid_derived(stored_dims, event_time.as_dimensions()))
                time_update = grid_derived_update(event_time.as_dimensions()) if new_dims != stored_dims else None
                if time_update is not None:
                    settled_dims = new_dims
            if spine_intent:
                from tap_grid.flip_keys import stamp_dimension_entries
                from tap_grid.write_classification import intent_dimensions

                settled_dims = intent_dimensions(spine_intent, settled_dims)
                # The envelope carries the map, so its keys are stamped on this typed row
                # (req-grid-flip-nested rule 12), in this same save.
                carried = (spine_intent.get("envelope_dims") or {}).keys()
                if stamp_dimension_entries(self, stored_dims, settled_dims, active_batch_id, carried=carried):
                    if kwargs.get("update_fields") is not None and "flip_map" not in kwargs["update_fields"]:
                        kwargs["update_fields"] = list(kwargs["update_fields"]) + ["flip_map"]
            with stash_history_copies(
                self, self.entity.deleted_at, settled_dims, active_batch_id, event_time=settled_event_time
            ):
                super().save(*args, **kwargs)

            # Spine sync. BaseModel is the source of truth for `name` (via
            # get_name()); Entity.name is a subordinate materialized
            # projection that the framework keeps current. Folded into the
            # same .update() that already bumps updated_at and version, so
            # there's no extra round-trip and no separate history record.
            # Direct .update() bypasses Django signals (Entity has no
            # HistoricalRecords anyway, but this is belt-and-suspenders).
            # See spec-grid-node.md req-grid-node-display.
            now = timezone.now()
            spine_updates: dict[str, Any] = {
                "updated_at": now,
                "version": models.F("version") + 1,
            }
            if pointer_batch is not None:
                # In the statement that increments `version`, so the two cannot disagree
                # (rule 2); a change is also an observation, at the time of the change (rule 5).
                spine_updates["last_changed_batch_id"] = pointer_batch
                spine_updates["last_observed_batch_id"] = pointer_batch
                spine_updates["last_observed_at"] = now
                # The collection window belongs to the batch `last_observed_batch_id` names, so
                # it is written with it: the stated pair, or empty (collection-time rules 4, 5).
                spine_updates.update(collected)
            new_name = self.get_name()
            if self.entity.name != new_name:
                spine_updates["name"] = new_name
            # The spine natural key (req-grid-entity-natural-key-19), in this same statement,
            # written only when it changed. A partial save stores only its update_fields, so the key
            # is derived from what the row now holds, not from unsaved in-memory values.
            new_key = natural_key
            if kwargs.get("update_fields") is not None:
                new_key = self._stored_natural_key(kwargs["update_fields"])
            if self.entity.natural_key != new_key:
                spine_updates["natural_key"] = new_key
            # Event time, in this same statement, written only where it changed. A partial save
            # that stores none of the declared fields leaves it alone: the unsaved in-memory
            # values are not what the row holds. Worked out above, before the typed row was saved.
            spine_updates.update(event_updates)
            if time_update is not None:
                spine_updates["dimensions"] = time_update
                event_updates["dimensions"] = new_dims
            if spine_intent and settled_dims != stored_dims:
                # The envelope's map is settled here, in the write that stamps its entries and under
                # the row lock the pipeline holds, so the map and its per-key entries move together
                # (req-grid-import-grift-batch "Spine Sync For Replaced Entities"; req-grid-flip-nested
                # rule 12). It already carries the grid-derived keys worked out above.
                spine_updates["dimensions"] = settled_dims
                event_updates["dimensions"] = settled_dims
            Entity.objects.filter(pk=self.entity_id).update(**spine_updates)
            for name, value in event_updates.items():
                setattr(self.entity, name, value)
            if "name" in spine_updates:
                # Keep the in-memory entity in lockstep with the persisted spine.
                self.entity.name = new_name
            if "natural_key" in spine_updates:
                self.entity.natural_key = new_key
            if pointer_batch is not None:
                self.entity.last_changed_batch_id = pointer_batch
                self.entity.last_observed_batch_id = pointer_batch
                self.entity.last_observed_at = now
                self.entity.collected_start = collected["collected_start"]
                self.entity.collected_end = collected["collected_end"]

    def prepare_for_write(self) -> None:
        """Put the instance's values into the form they are stored in.

        By default it writes the type's normalised natural key (:meth:`normalize_natural_key`)
        onto the row's own fields, and does nothing else. An override must call
        ``super().prepare_for_write()``; a row whose key is not in normalised form after this
        hook is refused at write time (:meth:`_prepare_for_write_checked`).

        A model that normalises or derives a stored value (a canonical spelling, a stamp set
        when another field is first true) does it here, not in a ``save`` override. The write
        pipeline calls this before it validates and before it decides whether the write changes
        anything, so an unchanged re-observation is compared in stored form and a value this
        hook sets is never lost to a skipped save (req-grid-history-reobservation rule 10).
        ``save`` calls it too. It runs more than once per write, so it must give the same
        result each time.
        """
        declared = getattr(type(self), "NATURAL_KEY", None)
        if not isinstance(declared, tuple) or "normalize_natural_key" not in _overrides(type(self)):
            return
        from tap_grid.natural_key import constituting_properties

        dimensions = self.key_dimensions()
        current = constituting_properties(declared, _key_payload(self, declared), dimensions)
        for name, value in normalized_key_values(type(self), current).items():
            if value != current[name]:
                if is_dimension(name):
                    raise ImproperlyConfigured(
                        f"{type(self).__name__}.normalize_natural_key changed dimension entry {name!r}: a dimension's "
                        "spelling is its node's values list, not one type's rule (req-grid-entity-natural-key-28)."
                    )
                _set_key_value(self, name, value)

    def _prepare_for_write_checked(self) -> None:
        """:meth:`prepare_for_write`, then proof that the natural key it leaves is a fixed point of
        :meth:`normalize_natural_key`. Fails on an override that skipped ``super()`` or a rule that
        is not idempotent, either of which would let the lock and the row disagree (tap#1265)."""
        self.prepare_for_write()
        declared = getattr(type(self), "NATURAL_KEY", None)
        if not isinstance(declared, tuple) or "normalize_natural_key" not in _overrides(type(self)):
            return
        from tap_grid.natural_key import constituting_properties

        current = constituting_properties(declared, _key_payload(self, declared), self.key_dimensions())
        if normalized_key_values(type(self), current) != current:
            raise ImproperlyConfigured(
                f"{type(self).__name__}'s natural key is not in normalised form after prepare_for_write: an "
                "override must call super().prepare_for_write(), and normalize_natural_key must be idempotent "
                "(unified-systems-com/tap#1265)."
            )

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Delete the node/edge — must route through the service layer.

        Write backstop (req-tap-auth-write-batch-routing): a direct instance delete
        outside a service-layer write scope fails closed. A service-layer delete
        tombstones through the write pipeline; a hard delete is purge's alone.
        """
        from tap_grid.write_guard import enforce_service_write

        enforce_service_write("delete", self._meta.label)
        return super().delete(*args, **kwargs)


class Edge(BaseModel):
    """Directed, typed relationship between two entities.

    Edges ARE entities (inherit BaseModel → OneToOne to Entity).
    "No edges between edges" is a service-layer rule, not a schema constraint.
    """

    ENTITY_TYPE: ClassVar[str] = "edge"
    # Keyless (req-grid-entity-natural-key):
    # the Edge MODEL has no constituting properties, because an edge's identity depends on its type: each edge TYPE declares how one of its edges is found again (req-grid-edge-identity-declaration, tap_grid/edge_identity.py). This model-level KEYLESS is not where edge identity lives.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = (
        "the Edge model has no constituting properties, because an edge's identity depends on its type: each edge type declares how one of its edges is found again (req-grid-edge-identity-declaration); this model-level declaration is not where edge identity lives"
    )

    # from_entity, to_entity, and edge_type are dedicated create_edge() parameters,
    # not payload fields. Replace must not include edge_type (immutable once set).
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {
        "properties": {"type": "object"},
    }

    @classmethod
    def live_onto_tombstones(cls) -> BaseModelQuerySet:
        """Live edges with a tombstoned endpoint — the set the tombstone invariant says is empty.

        A tombstoned node tombstones every incident edge (the cascade's job), and no edge is
        created or kept onto a tombstone (the write pipeline's and the importer's job), so at
        no committed state does this return a row (Issue# 609 - tap, ruled 2026-09-18). Read by
        the corpora after every scenario and by the invariant tests; never by a write path.
        """
        return cls.objects.filter(
            models.Q(from_entity__deleted_at__isnull=False) | models.Q(to_entity__deleted_at__isnull=False)
        )

    from_entity = models.ForeignKey(
        Entity,
        on_delete=models.CASCADE,
        related_name="edges_out",
    )
    to_entity = models.ForeignKey(
        Entity,
        on_delete=models.CASCADE,
        related_name="edges_in",
    )
    edge_type = models.CharField(max_length=255, db_index=True)
    properties = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_edge"
        ordering = ["-entity__created_at"]
        indexes = [
            models.Index(fields=["from_entity", "edge_type"], name="idx_edge_from_type"),
            models.Index(fields=["to_entity", "edge_type"], name="idx_edge_to_type"),
        ]

    def __str__(self) -> str:
        return f"{self.from_entity_id} --[{self.edge_type}]--> {self.to_entity_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Validate endpoints, apply edge default dimensions, and validate properties.

        On the auto-creation path (entity_id is None):
        - Confirms both endpoints reference existing Entity rows.
        - Applies the edge type's registered default_dimensions to the backing Entity,
          merged with any caller-supplied _initial_dimensions (caller wins on conflict).
        Raises ValueError if either endpoint is missing.

        On every save:
        - Validates properties against the registered JSON Schema for this edge type,
          if one exists. Raises EdgePropertyValidationError on failure.
        """
        if self.entity_id is None:
            # The write pipeline has already locked and loaded both endpoints in this transaction
            # (`_lock_and_load_endpoints`); any other caller is still checked here.
            if not getattr(self, "_endpoints_locked", False):
                if not Entity.objects.filter(pk=self.from_entity_id).exists():
                    raise ValueError(f"Edge.from_entity {self.from_entity_id} does not exist on the spine.")
                if not Entity.objects.filter(pk=self.to_entity_id).exists():
                    raise ValueError(f"Edge.to_entity {self.to_entity_id} does not exist on the spine.")

            # Apply edge type's own default dimensions (req-grid-dimension-dc-4)
            from tap_grid.constraints import get_edge_default_dimensions

            from tap_grid.dimension_map import stamp

            edge_defaults = get_edge_default_dimensions(self.edge_type)
            caller_dims: Any = getattr(self, "_initial_dimensions", {})
            merged = stamp(edge_defaults, caller_dims, where=f"{self.edge_type} dimensions")
            if merged:
                self._initial_dimensions = merged

        # Validate properties on every save (create and update)
        from tap_grid.constraints import validate_edge_properties

        validate_edge_properties(self.edge_type, self.properties)

        super().save(*args, **kwargs)

    def get_name(self) -> str:
        """Generate a readable label from the edge's endpoints and type."""
        return f"{self.from_entity_id} --[{self.edge_type}]--> {self.to_entity_id}"


class Dimension(BaseModel):
    """First-class graph node representing a named dimension.

    Dimension nodes allow dimensions to participate in the graph — they can
    be referenced by entity ID, queried, and connected to other entities via
    edges. Every Dimension instance is tagged with {"tap.meta": "dimension"}
    so it is always self-identifying regardless of which dimension it describes.
    """

    ENTITY_TYPE: ClassVar[str] = "dimension"
    # 2: one live node per name, kept by a database constraint (req-grid-dimension-reference-10).
    MODEL_VERSION: ClassVar[int] = 2
    # Keyless (req-grid-entity-natural-key):
    # authored, not observed: a dimension is vocabulary TAP declares, and its identity arrives in the GRIFT document that declares it.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    NATURAL_KEY_REASON: ClassVar[str] = (
        "authored, not observed: a dimension is vocabulary TAP declares, and its identity arrives in the GRIFT document that declares it"
    )
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.meta": "dimension"}

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        # Knobs are named fields, one per knob (George, 2026-11-12, aws-build Q51/Q52a).
        "values": {
            "type": ["array", "null"],
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
        "usable_in_keys": {"type": "boolean"},
        "empty_is_meaningful": {"type": "boolean"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    values = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text=(
            "The dimension's allowed values. A list makes the dimension bounded: only these values are "
            "accepted. Null makes it open: any string is accepted (req-grid-dimension-knobs, aws-build Q47)."
        ),
    )
    usable_in_keys = models.BooleanField(
        default=False,
        help_text=(
            "Whether a type may name this dimension in its NATURAL_KEY (req-grid-dimension-knobs, aws-build "
            "Q52a). Declares eligibility only; immutability on rows is a separate rule (tap#1186)."
        ),
    )

    empty_is_meaningful = models.BooleanField(
        default=False,
        help_text=(
            "Whether an empty value means something for this dimension (observed empty). When false, an "
            "empty value is refused on write (req-grid-dimension-knobs-4, aws-build Q59 D5)."
        ),
    )

    LIVE_NAME_CONSTRAINT: ClassVar[str] = "tap_dimension_live_name_unique"

    class Meta(BaseModel.Meta):
        db_table = "tap_dimension"
        constraints = [
            # One live Dimension node per name (req-grid-dimension-reference-10; owner ruling
            # 2026-12-29). `validate` below refuses a taken name first and names the node that holds
            # it, but it reads and then writes, so two writers at once can both pass it. The database
            # decides. A retired node's name is free: `spine_deleted_at` is the database-kept copy of
            # the entity row's `deleted_at` (req-grid-entity-spine-copies).
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(spine_deleted_at__isnull=True),
                name="tap_dimension_live_name_unique",
            )
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, turning the database's refusal of a taken live name into the named refusal
        (req-grid-dimension-reference-10). The savepoint keeps the caller's transaction usable."""
        from tap_grid.live_dimensions import DuplicateDimensionName

        try:
            with transaction.atomic():
                super().save(*args, **kwargs)
        except IntegrityError as exc:
            if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) != self.LIVE_NAME_CONSTRAINT:
                raise
            raise DuplicateDimensionName(
                f"DuplicateDimensionName: {self.name!r} is already carried by a live Dimension node; "
                "a name means one dimension (a renamed node keeps its id)"
            ) from exc

    def validate(self) -> None:
        """Refuse malformed knobs and a name another live Dimension node carries (req-grid-dimension-
        reference-9). Writes read the knobs from this row, so a wrong-typed one must never land, and a
        name must mean one dimension. Checked against the live vocabulary, which includes the
        Dimension nodes a running GRIFT import declares."""
        from tap_grid.live_dimensions import DuplicateDimensionName, InvalidDimensionKnob, knob_problems, vocabulary

        problems = knob_problems(self.name, self.values, self.usable_in_keys, self.empty_is_meaningful)
        if problems:
            raise InvalidDimensionKnob("InvalidDimensionKnob: " + "; ".join(problems))
        # A create with a prespecified id (a GRIFT import) is validated before its spine row exists.
        own = str(self.entity_id) if self.entity_id is not None else getattr(self, "_pending_entity_id", None)
        others = [ident for ident in vocabulary().by_name.get(self.name, ()) if ident != own]
        if others:
            raise DuplicateDimensionName(
                f"DuplicateDimensionName: {self.name!r} is already carried by live Dimension node(s) "
                f"{', '.join(others)}; a name means one dimension (a renamed node keeps its id)"
            )

    def is_bounded(self) -> bool:
        """True when the dimension declares its allowed values; an open dimension accepts any string."""
        return self.values is not None

    def accepts(self, value: str) -> bool:
        """Whether ``value`` is an allowed value: any string for an open dimension, a listed one for a
        bounded dimension."""
        return self.values is None or value in self.values

    def get_name(self) -> str:
        return self.name

    def __str__(self) -> str:
        return self.name


class Search(BaseModel):
    """Reusable query definition stored as a first-class grid entity.

    A Search encapsulates everything needed to execute a repeatable TAP query:
    execution mode, root type, query definition, parameter schema, return
    preferences, and pagination configuration. Panels and other consumers
    reference Search objects rather than embedding ad hoc query logic.

    Two execution modes in v1:
        - module: delegates to a registered callable via ScopedRegistry
        - orm: compiles a declarative JSON DSL to a read-only ORM queryset
    """

    ENTITY_TYPE: ClassVar[str] = "search"
    # Keyless (req-grid-entity-natural-key):
    # authored, not observed: a search is declared by a plugin, and the declaration carries its entity_id.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    NATURAL_KEY_REASON: ClassVar[str] = (
        "authored, not observed: a search is declared by a plugin, and the declaration carries its entity_id"
    )

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "search_type": {"type": "string", "enum": ["module", "orm", "gryphon"]},
        "root": {"type": "string", "enum": ["node", "edge", ""]},
        "definition": {"type": "object"},
        "input_schema": {"type": ["object", "null"]},
        "returns": {"type": ["object", "null"]},
        "default_limit": {"type": ["integer", "null"]},
        "max_limit": {"type": ["integer", "null"]},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "search_type", "root"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {
            "validation": "jsonschema",
            "schema": {"type": "string", "minLength": 1},
        },
        "search_type": {
            "validation": "jsonschema",
            "schema": {"type": "string", "enum": ["module", "orm", "gryphon"]},
        },
        "root": {
            "validation": "jsonschema",
            # gryphon searches derive root from the query text; accept blank for gryphon.
            "schema": {"type": "string", "enum": ["node", "edge", ""]},
        },
        "definition": {
            "validation": "jsonschema",
            "schema": {"type": "object"},
        },
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    search_type = models.CharField(max_length=50)
    root = models.CharField(max_length=50)
    definition = models.JSONField(default=dict, blank=True)
    input_schema = models.JSONField(null=True, blank=True)
    returns = models.JSONField(null=True, blank=True)
    default_limit = models.IntegerField(null=True, blank=True)
    max_limit = models.IntegerField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_search"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """Cross-field invariants between search_type and definition."""
        if not isinstance(self.definition, dict):
            # FIELD_VALIDATION_SCHEMA already flagged the type error; skip cross-field checks.
            return

        if self.search_type == "module":
            allowed_keys = {"runner_key"}
            extra = set(self.definition.keys()) - allowed_keys
            if extra:
                raise ValidationError(
                    {"definition": [f"Module definition only allows 'runner_key'; unexpected keys: {sorted(extra)}."]}
                )
            runner_key = self.definition.get("runner_key")
            if not isinstance(runner_key, str) or not runner_key:
                raise ValidationError(
                    {"definition": ["Module definition requires 'runner_key' as a non-empty string."]}
                )

        elif self.search_type == "orm":
            filters = self.definition.get("filters")
            if not isinstance(filters, dict):
                raise ValidationError({"definition": ["ORM definition requires 'filters' as a dict."]})
            hops = self.definition.get("hops")
            if hops is not None:
                if not isinstance(hops, list):
                    raise ValidationError({"definition": ["ORM 'hops' must be a list."]})
                if len(hops) > 1:
                    raise ValidationError({"definition": ["ORM definition supports at most one hop."]})
                for hop in hops:
                    if not isinstance(hop, dict):
                        raise ValidationError({"definition": ["Each hop must be a dict."]})
                    if hop.get("direction") not in ("in", "out"):
                        raise ValidationError({"definition": ["Hop 'direction' must be 'in' or 'out'."]})
                    if not isinstance(hop.get("edge_type"), str) or not hop.get("edge_type"):
                        raise ValidationError({"definition": ["Hop 'edge_type' must be a non-empty string."]})
            order_by = self.definition.get("order_by")
            if order_by is not None and not isinstance(order_by, list):
                raise ValidationError({"definition": ["ORM 'order_by' must be a list."]})

        elif self.search_type == "gryphon":
            query = self.definition.get("query")
            if not query or not isinstance(query, (str, list)):
                raise ValidationError(
                    {"definition": ["Gryphon definition requires 'query' as a non-empty string or list of strings."]}
                )
            # Attempt a parse to catch syntax errors early.
            from tap_grid.gryphon.parser import GryphonParseError, parse_gryphon

            try:
                parse_gryphon(query)
            except GryphonParseError as exc:
                raise ValidationError({"definition": [f"Gryphon query parse error: {exc.message}"]}) from exc


# ---------------------------------------------------------------------------
# Batch models (moved from tap_flip)
# ---------------------------------------------------------------------------


class BatchStatus(models.TextChoices):
    """Batch lifecycle states."""

    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"
    FAILED = "failed", "Failed"


class Batch(BaseModel):
    """A logical operation group (ingestion run, bulk update, etc.).

    Batch extends BaseModel, making it a first-class Entity in the TAP graph.
    Batches can be queried, linked, and traversed like any other entity.

    INTERNAL_ONLY = True: Batch is managed by dedicated batch services only.
    Generic service-layer CRUD verbs reject it, and FLIP stamping is suppressed
    to prevent self-referential provenance loops.
    """

    ENTITY_TYPE: ClassVar[str] = "batch"
    # Keyless (req-grid-entity-natural-key):
    # an event: a batch is something TAP did, so there is no source object for a later run to recognise.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = (
        "an event: a batch is something TAP did, so there is no source object for a later run to recognise"
    )
    INTERNAL_ONLY: ClassVar[bool] = True
    # No event time (req-grid-entity-event-time rule 1): a batch's times are when TAP collected or
    # wrote, which is collection and grid time, never when something happened in the world.
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    # Version 2: the event-time declaration above, where there was none (owner ruling, Issue# 1284 - tap,
    # 2026-11-23). No stored value changes; the step is the identity (model_links).
    # Version 3: the `write_identity` column (req-grift-yield rule 1). A document carries no value
    # for it, so the step is the identity.
    MODEL_VERSION: ClassVar[int] = 3

    _DESCRIPTION_JSON_SCHEMA: ClassVar[dict] = {
        "oneOf": [
            {"type": "null"},
            {
                "type": "object",
                "required": ["format", "data"],
                "additionalProperties": False,
                "properties": {
                    "format": {"type": "string", "minLength": 1},
                    "data": {"type": "object"},
                },
            },
        ]
    }

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict]] = {
        "description_json": {
            "validation": "jsonschema",
            "schema": _DESCRIPTION_JSON_SCHEMA,
        }
    }

    # actor and closed_at are managed by service methods, not user payload.
    # started_at is auto_now_add; status/error_message managed via close_batch/fail_batch.
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "description_json": {"oneOf": [{"type": "null"}, {"type": "object"}]},
        "source": {"type": "string"},
        "metadata": {"type": "object"},
    }
    REPLACE_REQUIRED: ClassVar[list[str]] = ["name"]
    # status and error_message are patch-only lifecycle fields.
    PATCH_EXTRA_FIELDS: ClassVar[dict[str, dict]] = {
        "status": {"type": "string", "enum": ["open", "closed", "failed"]},
        "error_message": {"type": "string"},
    }

    # History is inherited from BaseModel.

    name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Human-readable batch name.",
    )
    description = models.TextField(
        blank=True,
        default="",
        help_text="Long-form description of the batch purpose.",
    )
    description_json = models.JSONField(
        null=True,
        blank=True,
        help_text="Structured description payload with format and data keys.",
    )
    status = models.CharField(
        max_length=20,
        choices=BatchStatus.choices,
        default=BatchStatus.OPEN,
        db_index=True,
    )
    source = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Source identifier (e.g., 'scanner:aws', 'import:csv', 'api:v1').",
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Free-form metadata about the batch (parameters, counts, etc.).",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="batches",
        help_text="User who initiated the batch (if applicable).",
    )
    # Set once by `create_batch` and by nothing else (req-grift-yield rule 1). It is in no service
    # schema, so no payload and no GRIFT document can set it; `source` above is a label only.
    write_identity = models.JSONField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Who wrote this batch, recorded by core when it opened: a collector (plugin slug and "
            "collector name), the acting user, or none. Null on a batch opened before identities "
            "were recorded."
        ),
    )
    started_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When the batch was opened.",
    )
    closed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the batch was closed or failed.",
    )
    error_message = models.TextField(
        blank=True,
        default="",
        help_text="Error details if status is 'failed'.",
    )

    class Meta(BaseModel.Meta):
        db_table = "tap_batch"
        ordering = ["-started_at"]

    def get_name(self) -> str:
        # Spine sync: Entity.name is a subordinate projection of get_name()
        # (req-grid-node-display). Without this override the inherited
        # BaseModel.get_name() returns "" and Batch.save() overwrites the
        # entity.name that create_batch() just set.
        return self.name

    def __str__(self) -> str:
        display = self.entity.name or str(self.entity.id)
        return f"Batch {display} ({self.status})"


class BatchEventType(models.TextChoices):
    """Event types for BatchEvent."""

    CREATE = "create", "Create"
    UPDATE = "update", "Update"
    DELETE = "delete", "Delete"
    LINK = "link", "Link (edge creation)"
    UNLINK = "unlink", "Unlink (edge deletion)"
    # A write that named the object and changed nothing (req-grid-history-reobservation,
    # Issue# 322 - tap). The object was seen by the batch; it has no new version and no history row.
    OBSERVE = "observe", "Observe (re-observed unchanged)"
    FORCE_REIMPORT = "force_reimport", "Force Re-Import"
    # An edge the importer declined to write because an endpoint did not resolve
    # (req-grid-import-grift-edge-endpoints-7). Written inside the batch's own
    # transaction; entity_id is the edge's provisional id, which no entity has.
    SKIP = "skip", "Skip (edge not written)"
    # An edge an authority claim would remove (req-grid-reconcile-edge-authority-6). A dry-run
    # record: it removes nothing, which is why it is never ``unlink``. Recorded on the edge for
    # each proposal, and on the batch for each claim's outcome.
    AUTHORITY_PROPOSED = "authority_proposed", "Authority proposed (dry-run, nothing removed)"
    # A spine value the grid itself re-derived (req-grid-entity-event-time rule 17). Not a
    # sighting: no source or analyst named the object, so every reader that asks whether a batch
    # saw an object leaves this type out, and it never moves the last-observed pointers.
    MAINTENANCE = "maintenance", "Maintenance (the grid re-derived a spine value)"


class NaturalKeyRecipe(models.Model):
    """The recipe each type's spine natural keys were last derived with (req-grid-entity-natural-key-25).

    Standalone bookkeeping, like ``BatchEvent``: one row per entity type, written by
    ``tap_grid.spine_natural_key.sync`` after it re-derives that type. When a type's current
    ``recipe_fingerprint`` (its slug, its ``NATURAL_KEY`` tuple, the composition version) differs
    from the row here — or there is no row — its stored keys may be stale, and the deploy-time sync
    and the drift check say so.
    """

    entity_type = models.CharField(max_length=255, unique=True)
    fingerprint = models.CharField(max_length=64)
    # When this fingerprint was recorded, which is when the recipe last changed (or was first seen).
    # A later sync that finds the same fingerprint leaves it alone, even one that repaired stale
    # keys: it is not "when a sync last ran". Nothing reads it; it is for an operator's eyes.
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tap_natural_key_recipe"

    def __str__(self) -> str:
        return f"{self.entity_type} {self.fingerprint[:12]}"


class SpineVersion(models.Model):
    """The spine version this database is at (req-grid-entity-spine-version rule 2).

    One row for the grid, written when migrations are applied (``tap_grid.spine_version``).
    Standalone bookkeeping, like ``NaturalKeyRecipe``, and deliberately not a node: a node is
    read through the spine this row describes, is written through the pipeline with a batch and
    an actor that a migration does not have, and travels in a GRIFT export, where it would carry
    one grid's spine version into another.
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    version = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tap_spine_version"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="tap_spine_version_one_row")]

    def __str__(self) -> str:
        return f"spine version {self.version}"


class BatchEvent(models.Model):
    """Append-only log of changes within a batch.

    BatchEvent is standalone (not an Entity) because it is internal bookkeeping.
    These records are immutable after creation and enable replay/audit.

    Design: One BatchEvent per atomic operation (create, update, delete).
    Delta storage is NOT included here - django-simple-history handles that.
    BatchEvent's job is correlation (what batch), not reconstruction (what changed).
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid7,
        editable=False,
    )
    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        related_name="events",
    )
    event_type = models.CharField(
        max_length=20,
        choices=BatchEventType.choices,
        db_index=True,
    )
    entity_id = models.UUIDField(
        db_index=True,
        help_text="The Entity that was affected by this operation.",
    )
    entity_type = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Type of the affected entity (for quick filtering).",
    )
    model_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="ORM model class name if applicable (e.g., 'Concept').",
    )
    timestamp = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="batch_events",
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional context (edge endpoints, etc.).",
    )
    # Collection time for this pass (req-grid-entity-collection-time): the per-pass record. The
    # spine row holds a copy of the pair from the latest batch to name the object.
    collected_start = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the collector began reading the object in this pass, if the writer stated it.",
    )
    collected_end = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When it finished. Never the write time; empty when not stated.",
    )

    class Meta:
        db_table = "tap_batch_event"
        ordering = ["timestamp"]
        constraints = [_collected_pair_constraint("batchevent_collected_pair")]
        indexes = [
            models.Index(fields=["batch", "timestamp"], name="idx_batchevent_batch_ts"),
            models.Index(fields=["entity_id", "timestamp"], name="idx_batchevent_entity_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} on {self.entity_type}:{self.entity_id}"


# ---------------------------------------------------------------------------
# Keystone — instance/grid self-description
# ---------------------------------------------------------------------------


class Keystone(BaseModel):
    """Instance/grid self-description: what this TAP instance is, what it's for,
    where it came from, and where to start.

    A keystone is the node a human or agent reads to understand the instance
    instead of being told. It is *self-describing*: it ships its context data
    (``context_json``) together with the JSON Schema that defines and documents
    that data (``context_schema_json``), so a reader gets both the values and
    their meaning from a single node. The creator owns the context shape; the
    platform owns only this envelope.

    Spine-resident infrastructure entity type (alongside edge/dimension/search/
    batch) so instance context is plugin-independent and never de-registerable.

    Spec: tap_grid/specs/spec-grid-keystone.md
    """

    ENTITY_TYPE: ClassVar[str] = "keystone"
    # Keyless (req-grid-entity-natural-key):
    # authored, not observed: keystones are appended to record instance context, never re-recognised from an external source.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    NATURAL_KEY_REASON: ClassVar[str] = (
        "authored, not observed: keystones are appended to record instance context, never re-recognised from an external source"
    )
    ENTITY_NAME: ClassVar[str] = "Keystone"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "Instance self-description: what this grid models, what it's for, and where it came from."
    )
    ENTITY_ICON: ClassVar[str] = "keystone"
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.meta": "keystone"}
    DEFAULT_DISPLAY: ClassVar[dict[str, Any]] = {
        "tap_viz": {
            "shape": "round-rectangle",
            "colors": {"fill": "#C9A227", "border": "#8A6D1B", "label": "#1E1500"},
        }
    }

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "context_json": {"type": "object"},
        "context_schema_json": {"type": "object"},
    }

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict]] = {
        "name": {"validation": "jsonschema", "schema": {"type": "string", "minLength": 1}},
        "description": {"validation": "jsonschema", "schema": {"type": "string"}},
        "context_json": {"validation": "jsonschema", "schema": {"type": "object"}},
        "context_schema_json": {"validation": "jsonschema", "schema": {"type": "object"}},
    }

    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    context_json = models.JSONField(default=dict, blank=True)
    context_schema_json = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "grid_keystone"

    def get_name(self) -> str:
        return self.name

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """Self-describing-context contract (req-grid-keystone-validation).

        TAP-IMPLEMENTS: req-grid-keystone-validation@5d6b0a36a8c2/8867f890a728 (derivation) — the
            whole-record hook is the one place the three context rules are derived;
            every service-layer / GRIFT write reaches them through full_validate().

        1. context present  ⇒ a context schema is required.
        2. schema present    ⇒ it must be a valid JSON Schema.
        3. schema present    ⇒ context_json must conform to it.

        Runs through the whole-record hook, so it fires on every service-layer /
        GRIFT write — fail loud, no silent bad context.
        """
        context = self.context_json or {}
        schema = self.context_schema_json or {}

        if context and not schema:
            raise ValidationError(
                {
                    "context_schema_json": [
                        "context_json is present but context_schema_json is empty; a keystone must "
                        "ship the JSON Schema that describes its context."
                    ]
                }
            )

        if not schema:
            return

        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as exc:
            raise ValidationError({"context_schema_json": [f"is not a valid JSON Schema: {exc.message}"]}) from exc

        try:
            jsonschema_validate(context, schema)
        except jsonschema.ValidationError as exc:
            raise ValidationError(
                {"context_json": [f"does not conform to context_schema_json: {exc.message}"]}
            ) from exc
