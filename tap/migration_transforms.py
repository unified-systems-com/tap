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
that applies this migration. A migration that drops a column holding data declares that too, as a
:class:`Drop` in the same tuple (owner ruling 2026-12-02, Q121a): the harness then checks that the
source had the column and the upgraded database does not, and compares nothing else of it.
Nothing else is exempt: a migration may not declare a table or a row it adds or removes, and an
upgrade that adds or loses a row outside the post_migrate tables, drops an undeclared column, or
changes an undeclared column, fails. A column the migration ADDS needs no declaration: it had no
value to keep, and the schema half of the check compares its shape with the models'.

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

    #: How the harness treats the columns: ``transform`` (kept, values rewritten) or ``drop``.
    kind = "transform"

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
        return {"kind": self.kind, "table": self.table, "columns": list(self.columns), "reason": self.reason}


@dataclass(frozen=True)
class Drop(Transform):
    """One table's columns that a migration drops while they hold data, and why (Q121a).

    The values are gone after the upgrade, so declaring the drop is the migration saying so on
    purpose; the harness still fails a drop nobody declared.
    """

    kind = "drop"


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


def _columns_of_kind(
    declarations: Mapping[str, Iterable[Mapping[str, Any]]], applied: Iterable[str], kind: str
) -> dict[str, dict[str, list[str]]]:
    found: dict[str, dict[str, list[str]]] = {}
    for migration in sorted(applied):
        for item in declarations.get(migration, ()):
            if item.get("kind", Transform.kind) != kind:
                continue
            for column in item["columns"]:
                found.setdefault(item["table"], {}).setdefault(column, []).append(migration)
    return found


def dropped_columns(
    declarations: Mapping[str, Iterable[Mapping[str, Any]]], applied: Iterable[str]
) -> dict[str, dict[str, list[str]]]:
    """table -> column -> the applied migrations that declare they drop it (:class:`Drop`)."""
    return _columns_of_kind(declarations, applied, Drop.kind)


def exempt_columns(
    declarations: Mapping[str, Iterable[Mapping[str, Any]]], applied: Iterable[str]
) -> dict[str, dict[str, list[str]]]:
    """table -> column -> the migrations that declare it, over the ``applied`` migrations only.

    ``declarations`` is ``manage.py migration_transforms``' JSON: ``"app.name"`` to a list of
    ``Transform.as_json()``. A :class:`Drop` is not among them (``dropped_columns``).
    """
    return _columns_of_kind(declarations, applied, Transform.kind)
