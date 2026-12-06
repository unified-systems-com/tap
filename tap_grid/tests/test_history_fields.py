"""Every field reaches history (req-grid-history-fields in spec-grid-history.md).

The fixture types are built in the test, registered for its duration and forgotten after, like
``test_history_scope``'s: a node type whose field is named ``instance`` (simple-history overwrites
it with a property, so the history model has no column of that name), one whose field is named
``history_date`` (the history model's column holds the change time, not the field), and a clean
one. No table is created; the check reads classes only.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from django.apps import apps
from django.db import models

from tap_grid.checks import check_every_field_reaches_history
from tap_grid.history import history_field_problems, history_reserved_names
from tap_grid.models import BaseModel, Edge
from tap_grid.registry import _entity_model_registry

SPEC_COMPARISON = pytest.mark.spec("req-grid-history-fields-1")
SPEC_BOOT = pytest.mark.spec("req-grid-history-fields-2")
SPEC_VALIDATOR = pytest.mark.spec("req-grid-history-fields-3")

_NAMES = (
    "HistoryFieldsInstance",
    "HistoryFieldsDate",
    "HistoryFieldsClean",
    "HistoryFieldsBatchFk",
    "HistoryFieldsManager",
    "HistoryFieldsMark",
)


def _forget() -> None:
    for name in _NAMES:
        apps.all_models["tap_grid"].pop(name.lower(), None)
        apps.all_models["tap_grid"].pop(f"historical{name.lower()}", None)
    apps.clear_cache()


def _node_type(class_name: str, slug: str, extra: dict[str, Any]) -> Any:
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
    return type(class_name, (BaseModel,), attrs)


@pytest.fixture
def node_types() -> Iterator[dict[str, Any]]:
    saved = _entity_model_registry.all()
    try:
        yield {
            "instance": _node_type(
                "HistoryFieldsInstance",
                "tap_grid__history_fields_instance",
                {"instance": models.CharField(max_length=64, blank=True, default="")},
            ),
            "history_date": _node_type(
                "HistoryFieldsDate",
                "tap_grid__history_fields_date",
                {"history_date": models.CharField(max_length=64, blank=True, default="")},
            ),
            "batch_fk": _node_type(
                "HistoryFieldsBatchFk",
                "tap_grid__history_fields_batch_fk",
                {
                    "batch": models.ForeignKey(
                        "tap_grid.Batch", null=True, on_delete=models.DO_NOTHING, related_name="+", db_constraint=False
                    )
                },
            ),
            "manager": _node_type(
                "HistoryFieldsManager",
                "tap_grid__history_fields_manager",
                {"history": models.CharField(max_length=64, blank=True, default="")},
            ),
            "mark": _node_type(
                "HistoryFieldsMark",
                "tap_grid__history_fields_mark",
                {"tap_history_builder": models.CharField(max_length=64, blank=True, default="")},
            ),
            "clean": _node_type(
                "HistoryFieldsClean",
                "tap_grid__history_fields_clean",
                {"instance_name": models.CharField(max_length=64, blank=True, default="")},
            ),
        }
    finally:
        _forget()
        _entity_model_registry._reset_for_testing(saved)


@SPEC_COMPARISON
def test_a_field_the_history_model_overwrites_is_missing(node_types: dict[str, Any]) -> None:
    """``instance`` is a property on every history model, so the field gets no column: reported, by name."""
    model = node_types["instance"]
    assert "instance" not in {f.name for f in model.history.model._meta.concrete_fields}
    [problem] = history_field_problems([model])
    assert problem.missing == ("instance",)
    assert problem.model == model._meta.label and problem.history_model == model.history.model._meta.label
    assert "instance" in str(problem)


@SPEC_COMPARISON
def test_a_field_named_as_a_history_column_is_reserved(node_types: dict[str, Any]) -> None:
    """``history_date`` has a column, but it holds the change time: reported as reserved, not as kept."""
    [problem] = history_field_problems([node_types["history_date"]])
    assert problem.reserved == ("history_date",) and problem.missing == ()


@SPEC_COMPARISON
def test_a_clean_model_and_a_model_without_history_are_not_reported(node_types: dict[str, Any]) -> None:
    assert history_field_problems([node_types["clean"], models.Model]) == []


@SPEC_COMPARISON
def test_the_reserved_names_come_from_the_builder() -> None:
    """Read from simple-history and the history base for the model, so a library upgrade is covered."""
    names = history_reserved_names(Edge)
    assert {
        "instance",
        "instance_type",
        "next_record",
        "prev_record",
        "revert_url",
        "history_date",
        "history_user_id",
    } <= names
    assert {"batch_id", "event_start", "event_end", "event_precision"} <= names


@SPEC_BOOT
def test_every_installed_model_passes_and_the_boot_check_is_silent() -> None:
    assert history_field_problems() == []
    assert check_every_field_reaches_history(None) == []


@SPEC_BOOT
def test_the_boot_check_errors_for_a_lost_field(node_types: dict[str, Any]) -> None:
    errors = check_every_field_reaches_history(None)
    assert {e.id for e in errors} == {"tap_grid.E007"}
    assert sorted(e.msg.split(":", 1)[0] for e in errors) == sorted(
        node_types[k]._meta.label for k in ("instance", "history_date", "batch_fk", "manager")
    )


@SPEC_VALIDATOR
def test_the_validator_fails_a_plugin_whose_type_loses_a_field(
    node_types: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from tap_plugins.validate import service

    model = node_types["instance"]
    manifest = SimpleNamespace(models=[SimpleNamespace(slug=model.ENTITY_TYPE, class_path="x.Model")])
    monkeypatch.setattr(service, "_import_or_none", lambda _import, _path: model)
    result: Any = SimpleNamespace(checks=[])
    service._check_history_fields(manifest, result)
    [check] = result.checks
    assert check.id == "history-fields" and check.status == "fail"

    monkeypatch.setattr(service, "_import_or_none", lambda _import, _path: node_types["clean"])
    result = SimpleNamespace(checks=[])
    service._check_history_fields(manifest, result)
    assert result.checks[0].status == "pass"


@SPEC_BOOT
def test_the_django_check_that_boot_runs_fails(node_types: dict[str, Any]) -> None:
    """Boot runs ``migrate`` (or ``migrate_from_models``) without ``--skip-checks`` (docker/entrypoint.sh), and both run the system checks first; an Error there aborts the migration and the boot."""
    from django.core.management import call_command
    from django.core.management.base import SystemCheckError

    with pytest.raises(SystemCheckError, match="tap_grid.E007"):
        call_command("check")


@SPEC_BOOT
def test_generated_history_classes_are_forgotten_after_a_test(node_types: dict[str, Any]) -> None:
    """The fixture removes both the node types and the history classes built for them."""
    labels = {m.history.model._meta.model_name for m in node_types.values()}
    _forget()
    assert not labels & set(apps.all_models["tap_grid"])


def _fake(label: str, fields: list[tuple[str, str]], **meta: Any) -> Any:
    field_objs = [type("F", (), {"name": n, "attname": a})() for n, a in fields]
    return type(
        label,
        (),
        {"_meta": type("M", (), {"label": label, "abstract": False, "concrete_fields": field_objs, **meta})()},
    )


@SPEC_COMPARISON
def test_a_foreign_key_whose_column_the_history_base_owns_is_reserved(node_types: dict[str, Any]) -> None:
    """A foreign key named ``batch`` has the column ``batch_id``, which the history base owns: compared by column, it is caught."""
    model = node_types["batch_fk"]
    [problem] = history_field_problems([model])
    assert "batch" in problem.missing + problem.reserved


@SPEC_COMPARISON
def test_only_tap_built_history_models_are_held_to_tap_builder_names(node_types: dict[str, Any]) -> None:
    """Every history model TAP builds records its builder; one built otherwise is checked for missing columns only."""
    from tap_grid.history import history_builder
    from tap_grid.models import BASE_HISTORY

    assert all(history_builder(m.history.model) is BASE_HISTORY for k, m in node_types.items() if k != "manager")
    history_model = _fake("x.ForeignHistory", [("history_date", "history_date")])
    model = _fake(
        "x.Foreign", [("history_date", "history_date"), ("lost", "lost")], simple_history_manager_attribute="audit"
    )
    model.audit = type("Mgr", (), {"model": history_model})()
    [problem] = history_field_problems([model])
    assert (problem.missing, problem.reserved) == (("lost",), ())


@SPEC_COMPARISON
def test_a_field_named_as_the_history_manager_is_reported(node_types: dict[str, Any]) -> None:
    """A field called ``history`` hides the manager, so no history model is reachable: reported, not skipped."""
    [problem] = history_field_problems([node_types["manager"]])
    assert problem.reserved == ("history",)


@SPEC_COMPARISON
def test_the_builder_mark_never_shadows_a_field(node_types: dict[str, Any]) -> None:
    """The builder is recorded outside the class, so a field of any name, even the old mark's, keeps its column and history."""
    model = node_types["mark"]
    assert "tap_history_builder" in {f.attname for f in model.history.model._meta.concrete_fields}
    assert history_field_problems([model]) == []
