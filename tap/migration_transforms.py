"""What a migration declares it transforms in existing data (req-boot-upgrade-parity-3).

The upgrade harness (``tap.schema_parity --upgraded``) holds a populated database to one rule: an
upgrade keeps every row it found, column for column, timestamps included. A migration that
deliberately rewrites stored values says so, on its ``Migration`` class::

    from tap.migration_transforms import Transform

    class Migration(migrations.Migration):
        dependencies = [...]
        operations = [..., migrations.RunPython(backfill, migrations.RunPython.noop)]
        tap_transforms = (
            Transform(
                table="validation_sample__sample_node",
                columns=("description",),
                reason="rewrites every sample node's description under the new rule (tap#NNNN)",
            ),
        )

Only the named columns of the named table are exempt from the comparison, and only on an upgrade
that applies this migration. Nothing else is: a migration may not declare a table, a row it adds
or removes, or a column it drops; an upgrade that adds or loses a row outside the post_migrate
tables, or changes an undeclared column, fails. A column the migration ADDS needs no declaration:
it had no value to keep, and the schema half of the check compares its shape with the models'.

Settings-free on purpose: migrations import it, and so does the harness's reader
(``manage.py migration_transforms``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The attribute a ``Migration`` class declares its transforms in.
ATTRIBUTE = "tap_transforms"


class TransformDeclarationError(ValueError):
    """A ``tap_transforms`` declaration that does not say exactly what it transforms."""


@dataclass(frozen=True)
class Transform:
    """One table's columns that a migration rewrites in existing rows, and why."""

    table: str
    columns: tuple[str, ...]
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.table, str) or not self.table:
            raise TransformDeclarationError(f"a Transform names its table: {self.table!r}")
        if isinstance(self.columns, str) or not isinstance(self.columns, tuple) or not self.columns:
            raise TransformDeclarationError(
                f"a Transform of {self.table} names its columns as a non-empty tuple: {self.columns!r}"
            )
        if not all(isinstance(column, str) and column for column in self.columns):
            raise TransformDeclarationError(f"a Transform of {self.table} names each column: {self.columns!r}")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise TransformDeclarationError(f"a Transform of {self.table} says why: no reason given")

    def as_json(self) -> dict[str, Any]:
        return {"table": self.table, "columns": list(self.columns), "reason": self.reason}


def declared(migration: Any) -> tuple[Transform, ...]:
    """The transforms a migration (class or instance) declares; () when it declares none.

    Anything but a tuple of :class:`Transform` is refused, naming the migration: a declaration that
    does not parse must not quietly exempt nothing, or everything.
    """
    value = getattr(migration, ATTRIBUTE, ())
    name = f"{getattr(migration, 'app_label', '?')}.{getattr(migration, 'name', type(migration).__name__)}"
    if not isinstance(value, tuple) or not all(isinstance(item, Transform) for item in value):
        raise TransformDeclarationError(f"{name}: {ATTRIBUTE} must be a tuple of tap.migration_transforms.Transform")
    return value


def exempt_columns(
    declarations: Mapping[str, Iterable[Mapping[str, Any]]], applied: Iterable[str]
) -> dict[str, dict[str, list[str]]]:
    """table -> column -> the migrations that declare it, over the ``applied`` migrations only.

    ``declarations`` is ``manage.py migration_transforms``' JSON: ``"app.name"`` to a list of
    ``Transform.as_json()``.
    """
    exempt: dict[str, dict[str, list[str]]] = {}
    for migration in sorted(applied):
        for item in declarations.get(migration, ()):
            for column in item["columns"]:
                exempt.setdefault(item["table"], {}).setdefault(column, []).append(migration)
    return exempt
