"""The reserved ``tap_`` field prefix (req-grid-node-reserved-prefix in spec-grid-node.md).

The fixture types and mixins are built in the test, registered for its duration and forgotten
after, like ``test_history_fields``'s. No table is created; the checker reads classes only.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import models

from tap_grid import reserved_prefix
from tap_grid.checks import check_reserved_field_prefix, registered_grid_models
from tap_grid.models import BaseModel
from tap_grid.registry import _entity_model_registry

SPEC_UNDECLARED = pytest.mark.spec("req-grid-node-reserved-prefix-1")
SPEC_UNCHANGED = pytest.mark.spec("req-grid-node-reserved-prefix-2")
SPEC_CORE_DECLARES = pytest.mark.spec("req-grid-node-reserved-prefix-3")
SPEC_BOOT = pytest.mark.spec("req-grid-node-reserved-prefix-4")
SPEC_VALIDATOR = pytest.mark.spec("req-grid-node-reserved-prefix-5")
SPEC_SHARED = pytest.mark.spec("req-grid-node-reserved-prefix-8")
SPEC_ONE_CHECKER = pytest.mark.spec("req-grid-node-reserved-prefix-9")
SPEC_COLUMNS = pytest.mark.spec("req-grid-node-reserved-prefix-11")
SPEC_INVENTORY = pytest.mark.spec("req-grid-node-reserved-prefix-12")

_built: list[str] = []


def _forget() -> None:
    for name in _built:
        apps.all_models["tap_grid"].pop(name.lower(), None)
        apps.all_models["tap_grid"].pop(f"historical{name.lower()}", None)
    _built.clear()
    apps.clear_cache()


def _mixin(class_name: str, fields: dict[str, Any], *, module: str = __name__, parent: Any = models.Model) -> Any:
    """An abstract mixin; ``module`` says whether core or a plugin defines it, ``parent`` what it extends."""
    attrs = {"__module__": module, "Meta": type("Meta", (), {"abstract": True, "app_label": "tap_grid"}), **fields}
    return type(class_name, (parent,), attrs)


def _node_type(class_name: str, extra: dict[str, Any], *bases: Any) -> Any:
    slug = "tap_grid__" + "".join("_" + c.lower() if c.isupper() else c for c in class_name).lstrip("_")
    attrs: dict[str, Any] = {
        "__module__": __name__,
        "ENTITY_TYPE": slug,
        "ENTITY_NAME": class_name,
        "NATURAL_KEY": ("name",),
        "FIELD_CRUD_SCHEMA": {"name": {"type": "string", "minLength": 1}},
        "CREATE_REQUIRED": ["name"],
        "name": models.CharField(max_length=255, blank=True, default=""),
        "Meta": type("Meta", (BaseModel.Meta,), {"app_label": "tap_grid", "db_table": slug}),
        "get_name": lambda self: self.name,
        **extra,
    }
    attrs["__annotations__"] = {"ENTITY_TYPE": ClassVar[str], "ENTITY_NAME": ClassVar[str]}
    _built.append(class_name)
    return type(class_name, (*bases, BaseModel), attrs)


def _stamp() -> Any:
    return models.UUIDField(null=True, blank=True, db_index=True)


@pytest.fixture
def clean() -> Iterator[None]:
    """Restore the entity registry and the supplied-field declarations after the test."""
    saved = _entity_model_registry.all()
    declared = dict(reserved_prefix._supplied)
    try:
        yield
    finally:
        reserved_prefix._supplied.clear()
        reserved_prefix._supplied.update(declared)
        _forget()
        _entity_model_registry._reset_for_testing(saved)


@pytest.fixture
def supplied(clean: None) -> Any:
    """A core mixin that supplies ``tap_stamp``, declared."""
    mixin = _mixin("PrefixSupplies", {"tap_stamp": _stamp()})
    reserved_prefix.declare_supplied_field(mixin, "tap_stamp")
    return mixin


def _fields(found: list[reserved_prefix.ReservedPrefixProblem]) -> list[tuple[str, str]]:
    return [(p.owner.rsplit(".", 1)[-1], p.field) for p in found]


@SPEC_UNDECLARED
def test_an_undeclared_tap_field_is_refused_naming_model_and_field(clean: None) -> None:
    model = _node_type("PrefixUndeclared", {"tap_version": models.CharField(max_length=8, blank=True, default="")})
    [problem] = reserved_prefix.problems([model])
    assert (problem.owner, problem.field) == (f"{__name__}.PrefixUndeclared", "tap_version")
    assert "Rename the field" in str(problem) and "req-grid-node-naming" in str(problem)


@SPEC_UNDECLARED
def test_a_model_with_no_tap_field_is_not_reported(clean: None) -> None:
    model = _node_type("PrefixPlain", {"run_id": models.BigIntegerField(null=True), "tapestry": _stamp()})
    assert reserved_prefix.problems([model]) == []


@SPEC_UNCHANGED
def test_a_supplied_field_is_allowed_on_an_inheritor(supplied: Any) -> None:
    model = _node_type("PrefixInherits", {}, supplied)
    assert reserved_prefix.problems([model]) == []


@SPEC_UNCHANGED
def test_a_supplied_name_without_the_mixin_is_refused(supplied: Any) -> None:
    model = _node_type("PrefixNoMixin", {"tap_stamp": _stamp()})
    [problem] = reserved_prefix.problems([model])
    assert problem.field == "tap_stamp" and "does not inherit" in problem.reason
    assert "Inherit PrefixSupplies" in problem.remedy


@SPEC_UNCHANGED
def test_a_supplied_field_redefined_on_an_inheritor_is_refused(supplied: Any) -> None:
    model = _node_type(
        "PrefixRedefines", {"tap_stamp": models.CharField(max_length=36, blank=True, default="")}, supplied
    )
    [problem] = reserved_prefix.problems([model])
    assert problem.field == "tap_stamp" and "redefines" in problem.reason


@SPEC_UNCHANGED
def test_a_redeclaration_identical_to_the_mixins_is_accepted(supplied: Any) -> None:
    """Once Django has built the class it cannot be told from the inherited field."""
    model = _node_type("PrefixSameAgain", {"tap_stamp": _stamp()}, supplied)
    assert reserved_prefix.problems([model]) == []


@SPEC_CORE_DECLARES
def test_a_plugin_module_cannot_declare_a_supplied_field(clean: None) -> None:
    mixin = _mixin("PrefixPluginMixin", {"tap_mine": _stamp()}, module="tap_plugin.example.models")
    with pytest.raises(ImproperlyConfigured, match="only a core app"):
        reserved_prefix.declare_supplied_field(mixin, "tap_mine")
    assert "tap_mine" not in reserved_prefix.supplied_fields()


@SPEC_CORE_DECLARES
@pytest.mark.parametrize(
    ("fields", "name", "abstract", "message"),
    [
        ({"tap_x": True}, "x", True, "does not start with"),
        ({"tap_x": True}, "tap_y", True, "does not define"),
        ({"tap_x": True}, "tap_x", False, "not an abstract model"),
    ],
)
def test_a_malformed_declaration_is_refused(
    clean: None, fields: dict[str, Any], name: str, abstract: bool, message: str
) -> None:
    built = {key: _stamp() for key in fields}
    mixin = _mixin("PrefixMalformed", built) if abstract else _node_type("PrefixMalformedConcrete", built)
    with pytest.raises(ImproperlyConfigured, match=message):
        reserved_prefix.declare_supplied_field(mixin, name)
    assert name not in reserved_prefix.supplied_fields()


@SPEC_CORE_DECLARES
def test_one_name_is_supplied_by_one_mixin(supplied: Any) -> None:
    other = _mixin("PrefixSuppliesToo", {"tap_stamp": _stamp()})
    with pytest.raises(ImproperlyConfigured, match="already supplied"):
        reserved_prefix.declare_supplied_field(other, "tap_stamp")
    reserved_prefix.declare_supplied_field(supplied, "tap_stamp")  # the same declaration again is harmless


@SPEC_COLUMNS
def test_the_attname_and_the_column_are_reserved_in_any_case(clean: None) -> None:
    model = _node_type(
        "PrefixColumns",
        {
            "tap": models.ForeignKey(
                "tap_grid.Batch", null=True, on_delete=models.DO_NOTHING, related_name="+", db_constraint=False
            ),
            "shouted": models.CharField(max_length=8, blank=True, default="", db_column="TAP_x"),
            "TAP_Loud": models.CharField(max_length=8, blank=True, default=""),
        },
    )
    assert sorted(p.field for p in reserved_prefix.problems([model])) == ["TAP_Loud", "shouted", "tap"]


@SPEC_SHARED
def test_a_new_unprefixed_field_on_a_core_mixin_is_refused_naming_both(clean: None) -> None:
    mixin = _mixin("PrefixNewShared", {"freshness": models.IntegerField(null=True)})
    model = _node_type("PrefixCarriesNewShared", {}, mixin)
    [problem] = reserved_prefix.problems([model])
    assert (problem.owner, problem.field) == (f"{__name__}.PrefixNewShared", "freshness")
    assert "tap_freshness" in problem.remedy


@SPEC_SHARED
def test_an_inventoried_unprefixed_field_is_allowed(clean: None) -> None:
    mixin = _mixin("PrefixOldShared", {"freshness": models.IntegerField(null=True)})
    model = _node_type("PrefixCarriesOldShared", {}, mixin)
    rows = reserved_prefix.read_inventory() | {f"{__name__}.PrefixOldShared:freshness"}
    assert reserved_prefix.problems([model], inventory=rows) == []


@SPEC_SHARED
def test_a_tap_field_on_a_core_mixin_must_be_declared(clean: None) -> None:
    mixin = _mixin("PrefixUndeclaredShared", {"tap_quiet": _stamp()})
    model = _node_type("PrefixCarriesUndeclared", {}, mixin)
    assert _fields(reserved_prefix.problems([model])) == [
        ("PrefixCarriesUndeclared", "tap_quiet"),
        ("PrefixUndeclaredShared", "tap_quiet"),
    ]


@SPEC_SHARED
def test_a_mixin_that_extends_a_mixin_owns_only_its_own_fields(supplied: Any) -> None:
    """Django copies an abstract parent's fields into the child; they stay the parent's."""
    parent = _mixin("PrefixParentShared", {"freshness": models.IntegerField(null=True)}, parent=supplied)
    child = _mixin("PrefixChildShared", {"tap_later": _stamp()}, parent=parent)
    reserved_prefix.declare_supplied_field(child, "tap_later")
    model = _node_type("PrefixCarriesComposed", {}, child)
    rows = reserved_prefix.read_inventory() | {f"{__name__}.PrefixParentShared:freshness"}
    assert reserved_prefix.problems([model], inventory=rows) == []
    assert {f.name for f in reserved_prefix.own_fields(child)} == {"tap_later"}
    assert f"{__name__}.PrefixChildShared:freshness" not in reserved_prefix.unprefixed_shared_fields([model])
    with pytest.raises(ImproperlyConfigured, match="does not define a field named 'tap_stamp' itself"):
        reserved_prefix.declare_supplied_field(child, "tap_stamp")


@SPEC_SHARED
def test_a_field_a_child_mixin_declares_again_differently_is_the_childs_own(clean: None) -> None:
    parent = _mixin("PrefixRedeclaredParent", {"freshness": models.IntegerField(null=True)})
    child = _mixin("PrefixRedeclaringChild", {"freshness": models.CharField(max_length=8, default="")}, parent=parent)
    model = _node_type("PrefixCarriesRedeclared", {}, child)
    assert {f.name for f in reserved_prefix.own_fields(child)} == {"freshness"}
    rows = reserved_prefix.read_inventory() | {f"{__name__}.PrefixRedeclaredParent:freshness"}
    [problem] = reserved_prefix.problems([model], inventory=rows)
    assert (problem.owner, problem.field) == (f"{__name__}.PrefixRedeclaringChild", "freshness")


@SPEC_SHARED
def test_a_plugins_own_abstract_base_is_not_a_shared_contribution(clean: None) -> None:
    base = _mixin("PrefixPluginBase", {"vendor_id": models.IntegerField(null=True)}, module="tap_plugin.example.models")
    model = _node_type("PrefixOnPluginBase", {}, base)
    assert reserved_prefix.problems([model]) == []


@SPEC_INVENTORY
def test_every_inventory_row_names_a_field_its_class_defines() -> None:
    """A stale row would hide nothing today and allow a same-named field tomorrow."""
    from django.utils.module_loading import import_string

    for row in sorted(reserved_prefix.read_inventory()):
        path, field = row.split(":")
        owner = import_string(path)
        assert owner._meta.abstract, row
        assert field in {f.name for f in reserved_prefix.own_fields(owner)}, row
        assert not reserved_prefix.is_reserved(field), row


@SPEC_INVENTORY
def test_the_inventory_covers_every_shared_field_of_the_installed_models() -> None:
    assert reserved_prefix.unprefixed_shared_fields(registered_grid_models()) <= reserved_prefix.read_inventory()


@SPEC_INVENTORY
def test_the_guard_fails_an_added_row_and_a_stale_frozen_row(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    from tap_grid.guards import unprefixed_shared_fields as guard

    assert guard.inventory_rows() == guard.FROZEN == reserved_prefix.read_inventory()
    guard.UnprefixedSharedFieldsGuard().check()

    grown = tmp_path / "grown.txt"
    grown.write_text("\n".join([*sorted(guard.FROZEN), "tap_grid.models.BaseModel:shiny"]), encoding="utf-8")
    monkeypatch.setattr(guard, "INVENTORY", grown)
    with pytest.raises(AssertionError, match="BaseModel:shiny"):
        guard.UnprefixedSharedFieldsGuard().check()

    shrunk = tmp_path / "shrunk.txt"
    shrunk.write_text("\n".join(sorted(guard.FROZEN - {"tap_grid.models.BaseModel:flip_map"})), encoding="utf-8")
    monkeypatch.setattr(guard, "INVENTORY", shrunk)
    with pytest.raises(AssertionError, match="left in FROZEN"):
        guard.UnprefixedSharedFieldsGuard().check()


@SPEC_BOOT
def test_the_installed_models_report_nothing() -> None:
    assert reserved_prefix.problems() == []
    assert check_reserved_field_prefix(None) == []


@SPEC_BOOT
def test_the_django_check_that_boot_runs_fails(clean: None) -> None:
    """Boot runs ``migrate`` (or ``migrate_from_models``) without ``--skip-checks``; both run the system checks first."""
    from django.core.management import call_command
    from django.core.management.base import SystemCheckError

    _node_type("PrefixAtBoot", {"tap_version": models.CharField(max_length=8, blank=True, default="")})
    [error] = check_reserved_field_prefix(None)
    assert error.id == "tap_grid.E008" and "PrefixAtBoot.tap_version" in error.msg
    with pytest.raises(SystemCheckError, match="tap_grid.E008"):
        call_command("check")


@SPEC_VALIDATOR
@SPEC_ONE_CHECKER
def test_the_validator_reports_what_the_boot_check_reports(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from tap_plugins.validate import service

    bad = _node_type("PrefixValidated", {"tap_version": models.CharField(max_length=8, blank=True, default="")})
    manifest = SimpleNamespace(models=[SimpleNamespace(slug=bad.ENTITY_TYPE, class_path="x.Model")])
    monkeypatch.setattr(service, "_import_or_none", lambda _import, _path: bad)
    result: Any = SimpleNamespace(checks=[])
    service._check_reserved_prefix(manifest, result)
    [check] = result.checks
    assert check.id == "reserved-prefix" and check.status == "fail"
    assert check.details["problems"] == [error.msg for error in check_reserved_field_prefix(None)]

    good = _node_type("PrefixValidatedClean", {"run_id": models.BigIntegerField(null=True)})
    monkeypatch.setattr(service, "_import_or_none", lambda _import, _path: good)
    result = SimpleNamespace(checks=[])
    service._check_reserved_prefix(manifest, result)
    assert result.checks[0].status == "pass"
