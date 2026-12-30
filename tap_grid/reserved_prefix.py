"""The reserved ``tap_`` field prefix on grid models (req-grid-node-reserved-prefix).

A field whose name, ``attname`` or column starts with ``tap_`` on a grid model is a field core
supplies. A model may carry one only because it inherits the core mixin that supplies it, and only
as that mixin defined it. In the other direction, a field a core abstract base or mixin contributes
to grid models either starts with ``tap_`` and is declared here, or is listed in the committed
inventory of the unprefixed shared fields that existed when this check shipped.

**Supplying a field from a core app.** Define the field on an abstract mixin, then declare it once
at import time, beside the mixin::

    class RunMinted(models.Model):
        tap_run_id = models.UUIDField(...)

        class Meta:
            abstract = True

    declare_supplied_field(RunMinted, "tap_run_id")

One checker, :func:`problems`, serves both the system check ``tap_grid.E008`` and
``validate_plugin``'s ``reserved-prefix`` check, so they cannot disagree.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from tap.plugin_identity import NAMESPACE_PACKAGE

PREFIX = "tap_"

INVENTORY = Path(__file__).resolve().parent / "data" / "unprefixed_shared_fields.txt"
"""The closed list of unprefixed fields core's abstract bases and mixins contribute, one
``<module>.<class>:<field>`` per line. It only shrinks: the ``unprefixed-shared-fields`` guard fails
a row its baseline lacks (req-grid-node-reserved-prefix-12)."""

NAMING = "tap_grid/specs/spec-grid-node.md, Naming Conventions For Grid Models (req-grid-node-naming)"

_supplied: dict[str, type] = {}
"""Declared ``tap_`` field name -> the abstract mixin that supplies it."""


@dataclass(frozen=True)
class ReservedPrefixProblem:
    """One refusal: the model or mixin, the field, and what to do about it."""

    owner: str
    field: str
    reason: str
    remedy: str

    def __str__(self) -> str:
        return f"{self.owner}.{self.field}: {self.reason}. {self.remedy} See {NAMING}."


def _label(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _is_plugin_module(module: str) -> bool:
    return module == NAMESPACE_PACKAGE or module.startswith(NAMESPACE_PACKAGE + ".")


def is_reserved(*names: str | None) -> bool:
    """Whether any of a field's names is in the reserved space, compared case-insensitively."""
    return any(name is not None and name.lower().startswith(PREFIX) for name in names)


def declare_supplied_field(mixin: type, name: str) -> None:
    """Declare that core's abstract ``mixin`` supplies the ``tap_`` field ``name``.

    Core apps only: a mixin defined in a plugin module is refused and nothing is declared
    (req-grid-node-reserved-prefix-3). The mixin must be abstract and define the field itself, and a
    name is supplied by one mixin.
    """
    label = _label(mixin)
    if _is_plugin_module(mixin.__module__):
        raise ImproperlyConfigured(
            f"{label} cannot supply {name!r}: only a core app declares a `{PREFIX}` field, and this "
            f"mixin is defined in a plugin module. Rename the field. See {NAMING}."
        )
    if not name.startswith(PREFIX):
        raise ImproperlyConfigured(f"{label}: {name!r} does not start with `{PREFIX}`, so it is not declared here.")
    meta: Any = getattr(mixin, "_meta", None)
    if meta is None or not meta.abstract:
        raise ImproperlyConfigured(f"{label} is not an abstract model, so it cannot supply {name!r}.")
    if not any(field.name == name for field in own_fields(mixin)):
        raise ImproperlyConfigured(f"{label} does not define a field named {name!r} itself.")
    holder = _supplied.get(name)
    if holder is not None and holder is not mixin:
        raise ImproperlyConfigured(f"{name!r} is already supplied by {_label(holder)}; {label} cannot supply it too.")
    _supplied[name] = mixin


def supplied_fields() -> dict[str, type]:
    """Every declared ``tap_`` field and the mixin that supplies it."""
    return dict(_supplied)


def read_inventory(path: Path = INVENTORY) -> set[str]:
    """The inventory rows, ``<module>.<class>:<field>``; blank lines and ``#`` comments are skipped."""
    rows: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = line.strip()
        if row and not row.startswith("#"):
            rows.add(row)
    return rows


def shared_bases(models: Iterable[Any]) -> list[type]:
    """Every core abstract model the given grid models inherit: the bases and mixins whose fields
    are shared contributions. A plugin's own abstract base is the plugin's, not core's."""
    found: dict[str, type] = {}
    for model in models:
        for base in model.__mro__:
            meta: Any = getattr(base, "_meta", None)
            if meta is not None and meta.abstract and not _is_plugin_module(base.__module__):
                found[_label(base)] = base
    return [found[label] for label in sorted(found)]


def own_fields(base: type) -> list[Any]:
    """The fields an abstract class defines itself. Django copies an abstract parent's fields into
    the child's ``local_fields``, so a mixin that extends another mixin lists the parent's fields
    too; those belong to the parent, which is checked in its own right. A field the child declares
    again under the parent's name with another definition is the child's own."""
    inherited: dict[str, Any] = {}
    for parent in reversed(base.__mro__[1:]):
        meta: Any = getattr(parent, "_meta", None)
        if meta is not None and meta.abstract:
            inherited.update({field.name: field for field in meta.local_fields})
    own: Any = getattr(base, "_meta", None)
    return [
        field
        for field in own.local_fields
        if field.name not in inherited or not _same_field(field, inherited[field.name])
    ]


def unprefixed_shared_fields(models: Iterable[Any]) -> set[str]:
    """The unprefixed fields core's shared bases contribute today, as inventory rows."""
    return {
        f"{_label(base)}:{field.name}"
        for base in shared_bases(models)
        for field in own_fields(base)
        if not is_reserved(field.name, field.attname, field.column)
    }


def _same_field(field: Any, supplied: Any) -> bool:
    return type(field) is type(supplied) and field.deconstruct()[1:] == supplied.deconstruct()[1:]


def _model_problems(model: Any) -> list[ReservedPrefixProblem]:
    """Direction one: a ``tap_`` field on a grid model is one a core mixin supplies, unchanged."""
    problems: list[ReservedPrefixProblem] = []
    label = _label(model)
    for field in model._meta.concrete_fields:
        if not is_reserved(field.name, field.attname, field.column):
            continue
        mixin = _supplied.get(field.name)
        if mixin is None:
            problems.append(
                ReservedPrefixProblem(
                    label,
                    field.name,
                    f"`{PREFIX}` names are reserved for fields core supplies, and no core app supplies this one "
                    f"(name {field.name!r}, attname {field.attname!r}, column {field.column!r})",
                    "Rename the field.",
                )
            )
        elif not issubclass(model, mixin):
            problems.append(
                ReservedPrefixProblem(
                    label,
                    field.name,
                    f"this field is supplied by {_label(mixin)}, which the model does not inherit",
                    f"Inherit {mixin.__qualname__}, or rename the field.",
                )
            )
        elif not _same_field(field, mixin._meta.get_field(field.name)):  # type: ignore[attr-defined]
            problems.append(
                ReservedPrefixProblem(
                    label,
                    field.name,
                    f"this field is supplied by {_label(mixin)} and the model redefines it",
                    "Remove the redefinition so the mixin's field is used.",
                )
            )
    return problems


def _base_problems(base: type, inventory: set[str]) -> list[ReservedPrefixProblem]:
    """Direction two: a field a core base or mixin contributes is prefixed and declared, or inventoried."""
    problems: list[ReservedPrefixProblem] = []
    label = _label(base)
    for field in own_fields(base):
        if is_reserved(field.name, field.attname, field.column):
            if _supplied.get(field.name) is not base:
                problems.append(
                    ReservedPrefixProblem(
                        label,
                        field.name,
                        "a core mixin's `tap_` field must be declared as supplied by that mixin",
                        f"Call tap_grid.reserved_prefix.declare_supplied_field({base.__qualname__}, {field.name!r}).",
                    )
                )
        elif f"{label}:{field.name}" not in inventory:
            problems.append(
                ReservedPrefixProblem(
                    label,
                    field.name,
                    "a new field core contributes to grid models must start with `tap_`; this one is not in the "
                    "inventory of existing unprefixed shared fields, which only shrinks",
                    f"Rename it `{PREFIX}{field.name}` and declare it with declare_supplied_field.",
                )
            )
    return problems


def problems(models: Iterable[Any] | None = None, *, inventory: set[str] | None = None) -> list[ReservedPrefixProblem]:
    """Every reserved-prefix problem for ``models`` (every registered grid model when ``None``), in
    both directions, over the built classes."""
    if models is None:
        from tap_grid.checks import registered_grid_models

        models = registered_grid_models()
    # Only built Django models have fields to read; anything else is another check's to report.
    checked = [model for model in models if getattr(model, "_meta", None) is not None]
    rows = read_inventory() if inventory is None else inventory
    found: list[ReservedPrefixProblem] = []
    for model in checked:
        found.extend(_model_problems(model))
    for base in shared_bases(checked):
        found.extend(_base_problems(base, rows))
    return found
