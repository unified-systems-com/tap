"""The set search compares every key value as the per-object search does, for every column type a key can use.

``req-grid-import-grift-setresolve`` rule 1: :func:`tap_grid.set_lookup.search_many` answers each object
exactly as the per-object ``search`` of the natural-key module (what ``find_existing`` runs) answers it. The corpus in
``test_grift_setresolve.py`` holds the two side by side on the playground types. Every parity defect the
reviews of PR# 1446 - tap found came from a column type or value that corpus did not hold: a bounded
``varchar`` cast that truncated, an integer outside its column's range (review 4, Codex). So this file
compares the two searches column type by column type, on boundary values, over a throwaway table per type:

- a fixed list of Django field types, so the coverage does not depend on what is installed;
- every column any installed type declares in its ``NATURAL_KEY``, so a plugin's own field type is
  compared wherever the plugin is installed;
- JSON paths, one and two keys deep, over typed JSON values.

Each table stores the values themselves, so a search that matches the wrong stored value is visible, and
both searches must name the same rows, in the same order, or both refuse the value.
"""

from __future__ import annotations

import datetime
import decimal
import uuid
import warnings
from collections.abc import Iterator, Sequence
from itertools import count
from typing import Any

import pytest
from django.apps import apps
from django.db import connection, models, transaction

from tap_grid.natural_key import is_dimension, is_path, search
from tap_grid.registry import get_model_class, list_entity_types
from tap_grid.set_lookup import CANDIDATE_LIMIT, search_many

pytestmark = [pytest.mark.django_db, pytest.mark.spec("req-grid-import-grift-setresolve-2")]

_U = uuid.UUID("0192f1c4-7b6e-7c3a-9d2e-5f4a3b2c1d0e")
_WHEN = datetime.datetime(2026, 11, 30, 12, 0, tzinfo=datetime.UTC)

_STRINGS = ["", "a", "abc", "abcd", "ABC", "abc ", " abc", "ä", "x" * 300, "0", "1", "1.0", "true", str(_U)]
VALUES: dict[str, list[Any]] = {
    "str": _STRINGS,
    "int": [0, 1, -1, 32767, 32768, -32769, 2**31 - 1, 2**31, -(2**31) - 1, 2**63 - 1, 2**63, "1", 1.0, True],
    "decimal": [
        decimal.Decimal("1.005"),
        decimal.Decimal("1.01"),
        decimal.Decimal("1.0100"),
        decimal.Decimal("123.45"),
        decimal.Decimal("1234.56"),
        decimal.Decimal("-0"),
        1.01,
        "1.01",
        1,
    ],
    "float": [0.1, 1.0, 1, -0.0, 1e300, "0.1", decimal.Decimal("0.1")],
    "bool": [True, False, 1, 0],
    "uuid": [_U, str(_U), str(_U).upper(), _U.hex, uuid.UUID(int=0)],
    "date": [_WHEN.date(), "2026-11-30", datetime.date(2026, 12, 1)],
    "datetime": [
        _WHEN,
        _WHEN + datetime.timedelta(microseconds=1),
        _WHEN.astimezone(datetime.timezone(datetime.timedelta(hours=-5))),
        "2026-11-30T12:00:00+00:00",
    ],
    "ip": ["10.0.0.1", "::1", "0:0:0:0:0:0:0:1", "10.0.0.2"],
    "json": ["x", "", "1", 1, 1.0, 1.5, 0, True, False, [1], {"k": 1}, 2**70, 1e-7, "ä"],
}

_KIND_BY_TYPE = {
    "CharField": "str",
    "TextField": "str",
    "SlugField": "str",
    "EmailField": "str",
    "URLField": "str",
    "SmallIntegerField": "int",
    "IntegerField": "int",
    "BigIntegerField": "int",
    "PositiveSmallIntegerField": "int",
    "PositiveIntegerField": "int",
    "PositiveBigIntegerField": "int",
    "DecimalField": "decimal",
    "FloatField": "float",
    "BooleanField": "bool",
    "UUIDField": "uuid",
    "DateField": "date",
    "DateTimeField": "datetime",
    "GenericIPAddressField": "ip",
}

BASE_FIELDS: dict[str, models.Field[Any, Any]] = {
    "char3": models.CharField(max_length=3),
    "char255": models.CharField(max_length=255),
    "text": models.TextField(),
    "slug4": models.SlugField(max_length=4),
    "smallint": models.SmallIntegerField(),
    "int": models.IntegerField(),
    "bigint": models.BigIntegerField(),
    "posint": models.PositiveIntegerField(),
    "decimal5_2": models.DecimalField(max_digits=5, decimal_places=2),
    "float": models.FloatField(),
    "bool": models.BooleanField(),
    "uuid": models.UUIDField(),
    "date": models.DateField(),
    "datetime": models.DateTimeField(),
    "ip": models.GenericIPAddressField(),
}

_tables = count()


def _unindexed_copy(field: models.Field[Any, Any]) -> models.Field[Any, Any]:
    """The field's type and bounds, as a plain nullable column: no key, index, uniqueness or column name."""
    target = getattr(field, "target_field", None)
    if field.is_relation and target is not None:  # a key column compares as its target's type
        field = target
    _, _, args, kwargs = field.deconstruct()
    for key in ("primary_key", "db_column", "db_index", "unique", "default", "db_default", "to", "on_delete"):
        kwargs.pop(key, None)
    kwargs["null"] = True
    return type(field)(*args, **kwargs)


def _table(field: models.Field[Any, Any]) -> Any:
    """A throwaway model over a new table holding one column ``v`` of ``field``'s type; dropped with the test."""
    n = next(_tables)
    meta = type("Meta", (), {"app_label": "tap_grid", "db_table": f"tap_parity_{n}"})
    model = type(
        f"Parity{n}",
        (models.Model,),
        {"__module__": __name__, "Meta": meta, "entity_id": models.UUIDField(primary_key=True), "v": field},
    )
    with connection.schema_editor() as editor:
        editor.create_model(model)
    return model


def _store(model: Any, docs: Sequence[Any]) -> None:
    """One row per value the column can hold (and a second row for the first), so ambiguity is compared too."""
    for doc in [*docs, *docs[:1]]:
        try:
            with transaction.atomic():
                model.objects.create(entity_id=uuid.uuid4(), v=doc)
        except Exception:  # noqa: BLE001 — a value the column cannot hold is simply not stored
            continue


def _per_object(model: Any, name: str, value: Any) -> list[uuid.UUID] | str:
    try:
        with transaction.atomic():
            queryset = search(model.objects.filter(entity_id__isnull=False), {name: value}).order_by("entity_id")
            return list(queryset.values_list("entity_id", flat=True)[:CANDIDATE_LIMIT])
    except Exception as exc:  # noqa: BLE001 — the refusal is the answer being compared
        return f"refused: {type(exc).__name__}"


def _mismatches(model: Any, name: str, values: Sequence[Any]) -> list[str]:
    with transaction.atomic():
        found = search_many(model, model.objects.filter(entity_id__isnull=False), [{name: v} for v in values])
    problems = []
    for value, set_answer in zip(values, found, strict=True):
        expected = _per_object(model, name, value)
        got = f"refused: {type(set_answer).__name__}" if isinstance(set_answer, Exception) else set_answer
        if isinstance(expected, str) != isinstance(got, str) or (not isinstance(got, str) and got != expected):
            problems.append(f"{name}={value!r}: per-object {expected!r}, set {got!r}")
    return problems


@pytest.fixture(autouse=True)
def _throwaway_models() -> Iterator[None]:
    """Unregister the throwaway models after each test; their tables go with the test's transaction."""
    before = set(apps.all_models["tap_grid"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # naive datetimes compared on purpose
        yield
    for name in set(apps.all_models["tap_grid"]) - before:
        del apps.all_models["tap_grid"][name]
    apps.clear_cache()


def _compare_column(field: models.Field[Any, Any]) -> list[str]:
    values = VALUES[_KIND_BY_TYPE.get(field.get_internal_type(), "str")]
    model = _table(field)
    _store(model, values)
    return _mismatches(model, "v", values)


@pytest.mark.parametrize("name", list(BASE_FIELDS))
def test_column_types_compare_as_the_orm_does(name: str) -> None:
    assert _compare_column(_unindexed_copy(BASE_FIELDS[name])) == []


def test_installed_key_columns_compare_as_the_orm_does() -> None:
    """Every column a registered type names in its NATURAL_KEY, each distinct type and bound once."""
    seen: set[tuple[str, str]] = set()
    problems: list[str] = []
    for entity_type in list_entity_types():
        model: Any = get_model_class(entity_type)
        declared = getattr(model, "NATURAL_KEY", None)
        if not isinstance(declared, tuple):
            continue
        for entry in declared:
            if is_dimension(entry) or is_path(entry):
                continue
            field = model._meta.get_field(entry)
            if isinstance(field, models.JSONField):
                continue  # compared as JSON below
            copy = _unindexed_copy(field)
            signature = (type(copy).__qualname__, copy.db_type(connection) or "")
            if signature in seen:
                continue
            seen.add(signature)
            problems += [f"{entity_type}.{entry}: {p}" for p in _compare_column(copy)]
    assert problems == []


@pytest.mark.parametrize("path", ["v.a", "v.a.b"])
def test_json_paths_compare_as_the_orm_does(path: str) -> None:
    keys = path.split(".")[1:]
    values = VALUES["json"]

    def nest(value: Any) -> Any:
        for key in reversed(keys):
            value = {key: value}
        return value

    model = _table(models.JSONField(null=True))
    _store(model, [nest(v) for v in values])
    assert _mismatches(model, path, values) == []
