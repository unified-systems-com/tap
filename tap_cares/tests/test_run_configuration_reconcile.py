"""Reconcile authority and budget on the run configuration.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-reconcile).

Both fields are required on a collector's configuration and refused on an action's, an emitter's
or a receiver's, on every write path; nothing fills either in. The run reads them from its
configuration, and the collector context shows the run's authority and budget read-only.
"""

from __future__ import annotations

import importlib
import uuid
from typing import Any

import pytest
from django.db import migrations

from tap_cares.models import Collector, RunConfiguration
from tap_cares.services import create_run_configuration, update_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests import test_run_configuration_model as model_tests
from tap_cares.tests.test_run_configuration_model import SCOPE, _create_ops, _errors, _write
from tap_grid.service_types import WriteOperation

# A migration module's name starts with a digit, so it is loaded by its literal name.
ADDED = importlib.import_module("tap_cares.migrations.0031_reconcile_on_the_run_configuration")
DROPPED = importlib.import_module("tap_cares.migrations.0033_collector_reconcile_budget_dropped")

collectors = model_tests.collectors  # the shared fixture: three registered test collectors
CONF = f"{SCOPE}:conf"
FIELDS = ("reconcile_authority", "reconcile_budget")
STATED: dict[str, Any] = {"reconcile_authority": False, "reconcile_budget": 0}


def _without(ops: list[WriteOperation], missing: str) -> list[WriteOperation]:
    """The same writes with ``missing`` absent from the configuration's payload (the shared helper states both)."""
    assert ops[0].payload is not None
    del ops[0].payload[missing]
    return ops


def _refused_fields(refused: pytest.ExceptionInfo[RunConfigurationRefused]) -> dict[str, str]:
    return dict(refused.value.errors)


@pytest.mark.django_db
class TestRequiredOnACollectorConfiguration:
    """req-tap-cares-runconfig-reconcile-2: required, on every write path, with nothing filled in."""

    def test_the_service_stores_what_is_stated(self, collectors: dict[str, Collector]) -> None:
        config = create_run_configuration(
            component=CONF, name="cfg", settings={"regions": ["a"]}, reconcile_authority=True, reconcile_budget=7
        )
        assert (config.reconcile_authority, config.reconcile_budget) == (True, 7)

    def test_off_and_zero_are_values_not_absence(self, collectors: dict[str, Collector]) -> None:
        config = create_run_configuration(component=CONF, name="cfg", settings={"regions": ["a"]}, **STATED)
        assert (config.reconcile_authority, config.reconcile_budget) == (False, 0)

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-2")
    @pytest.mark.parametrize("missing", FIELDS)
    def test_the_service_refuses_a_create_without_either_on_the_field(
        self, collectors: dict[str, Collector], missing: str
    ) -> None:
        before = RunConfiguration.all_objects.count()
        stated = {name: value for name, value in STATED.items() if name != missing}
        with pytest.raises(RunConfigurationRefused) as refused:
            create_run_configuration(component=CONF, name="cfg", settings={"regions": ["a"]}, **stated)
        errors = _refused_fields(refused)
        assert missing in errors and "required on a collector configuration" in errors[missing]
        assert set(errors) == {missing}, "only the field that was not stated is refused"
        assert RunConfiguration.all_objects.count() == before, "nothing is written and nothing is filled in"

    @pytest.mark.parametrize("cleared", FIELDS)
    def test_the_service_refuses_an_edit_that_clears_either(
        self, collectors: dict[str, Collector], cleared: str
    ) -> None:
        config = create_run_configuration(component=CONF, name="cfg", settings={"regions": ["a"]}, **STATED)
        with pytest.raises(RunConfigurationRefused) as refused:
            update_run_configuration(config.entity_id, **{cleared: None})
        assert cleared in _refused_fields(refused)
        config.refresh_from_db()
        assert getattr(config, cleared) is not None

    def test_an_edit_changes_the_budget_and_the_switch(self, collectors: dict[str, Collector]) -> None:
        config = create_run_configuration(component=CONF, name="cfg", settings={"regions": ["a"]}, **STATED)
        updated = update_run_configuration(config.entity_id, reconcile_authority=True, reconcile_budget=12)
        assert (updated.reconcile_authority, updated.reconcile_budget) == (True, 12)

    @pytest.mark.parametrize("missing", FIELDS)
    def test_a_batch_write_without_either_is_refused(self, collectors: dict[str, Collector], missing: str) -> None:
        """The path the CRUD API and a GRIFT import take: the pre-commit check, not the service."""
        config_id = uuid.uuid7()
        stated = {name: value for name, value in STATED.items() if name != missing}
        result = _write(_without(_create_ops(config_id, collectors["conf"], **stated), missing))
        assert not result.success
        assert f"{missing} is required on a collector configuration" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    @pytest.mark.parametrize("missing", FIELDS)
    def test_an_explicit_null_is_refused_as_absence_is(self, collectors: dict[str, Collector], missing: str) -> None:
        config_id = uuid.uuid7()
        result = _write(_create_ops(config_id, collectors["conf"], **{**STATED, missing: None}))
        assert not result.success
        assert f"{missing} is required on a collector configuration" in _errors(result)

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-6")
    @pytest.mark.parametrize("missing", FIELDS)
    def test_a_plugins_seed_without_either_is_refused_on_the_same_terms(
        self, collectors: dict[str, Collector], missing: str
    ) -> None:
        from tap_grid.seed_scope import plugin_seed_scope

        config_id = uuid.uuid7()
        stated = {name: value for name, value in STATED.items() if name != missing}
        with plugin_seed_scope(SCOPE):
            ops = _create_ops(config_id, collectors["fixed"], configurability="not_configurable", settings={}, **stated)
            result = _write(_without(ops, missing))
        assert not result.success
        assert f"{missing} is required on a collector configuration" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    def test_a_negative_budget_is_refused(self, collectors: dict[str, Collector]) -> None:
        result = _write(_create_ops(uuid.uuid7(), collectors["conf"], reconcile_authority=False, reconcile_budget=-1))
        assert not result.success
        assert "less than the minimum of 0" in _errors(result)

    def test_a_patch_that_nulls_a_field_is_refused(self, collectors: dict[str, Collector]) -> None:
        config_id = uuid.uuid7()
        assert _write(_create_ops(config_id, collectors["conf"], **STATED)).success
        result = _write([WriteOperation(verb="patch_node", target=config_id, payload={"reconcile_budget": None})])
        assert not result.success
        assert "reconcile_budget is required on a collector configuration" in _errors(result)
        assert RunConfiguration.objects.get(entity_id=config_id).reconcile_budget == 0


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-reconcile-8")
class TestRefusedOnEveryOtherKind:
    """req-tap-cares-runconfig-reconcile-8: refused where it means nothing, naming the kind."""

    @pytest.mark.parametrize(("field", "value"), list(STATED.items()))
    def test_an_action_configuration_that_states_either_is_refused(self, actions: None, field: str, value: Any) -> None:
        from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
        from tap_cares.registry import reconcile_action_nodes
        from tap_cares.tests.fakes import ACTION_SCOPE

        with acting_as(get_builtin_actor(BOOTLOADER)):
            reconcile_action_nodes()
        before = RunConfiguration.all_objects.count()
        with pytest.raises(RunConfigurationRefused) as refused:
            create_run_configuration(
                component=f"{ACTION_SCOPE}:conf", name="a", settings={"greeting": "hello"}, **{field: value}
            )
        errors = _refused_fields(refused)
        assert f"{field} is not valid on an action configuration" in errors[field]
        assert RunConfiguration.all_objects.count() == before

    def test_an_action_configuration_that_states_neither_is_written(self, actions: None) -> None:
        from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
        from tap_cares.registry import reconcile_action_nodes
        from tap_cares.tests.fakes import ACTION_SCOPE

        with acting_as(get_builtin_actor(BOOTLOADER)):
            reconcile_action_nodes()
        config = create_run_configuration(component=f"{ACTION_SCOPE}:conf", name="a", settings={"greeting": "hello"})
        assert (config.reconcile_authority, config.reconcile_budget) == (None, None)

    @pytest.mark.parametrize(("field", "value"), list(STATED.items()))
    def test_an_emitter_configuration_that_states_either_is_refused(self, field: str, value: Any) -> None:
        from tap_cares.tests.emitter_kit import SCOPE as EMITTER_SCOPE
        from tap_cares.tests.emitter_kit import emitter_world

        with emitter_world() as world:
            before = RunConfiguration.all_objects.count()
            with pytest.raises(RunConfigurationRefused) as refused:
                create_run_configuration(
                    component=world.key("scripted"),
                    name="e",
                    settings={"script": [{"send": "upload", "answer": "delivered"}]},
                    secret_ref=f"{EMITTER_SCOPE}:main",
                    **{field: value},
                )
            errors = _refused_fields(refused)
            assert f"{field} is not valid on an emitter configuration" in errors[field]
            assert RunConfiguration.all_objects.count() == before

    def test_an_emitter_configuration_that_states_neither_is_written(self) -> None:
        from tap_cares.tests.emitter_kit import emitter_world

        with emitter_world() as world:
            config = world.configure()
            assert (config.reconcile_authority, config.reconcile_budget) == (None, None)


@pytest.mark.django_db
class TestTheEditorForm:
    def test_a_collectors_form_asks_for_both_with_no_initial_choice(self, collectors: dict[str, Collector]) -> None:
        from tap_cares.config_form import form_class_for
        from tap_cares.run_configuration import check_declaration

        form_class = form_class_for(CONF, check_declaration(model_tests.ConfigurableCollector))
        for name in FIELDS:
            assert form_class.base_fields[name].required is True
            assert form_class.base_fields[name].initial is None
        form = form_class(data={"name": "n", "regions": "a"})
        assert not form.is_valid()
        assert set(FIELDS) <= set(form.errors), "an unanswered switch or budget is an error on its own field"

    def test_off_is_an_answer_on_the_form(self, collectors: dict[str, Collector]) -> None:
        from tap_cares.config_form import form_class_for
        from tap_cares.run_configuration import check_declaration

        form_class = form_class_for(CONF, check_declaration(model_tests.ConfigurableCollector))
        field = form_class.base_fields["reconcile_authority"]
        assert field.clean("false") is False and field.clean("true") is True

    def test_an_actions_form_has_neither(self, actions: None) -> None:
        from tap_cares.config_form import form_class_for
        from tap_cares.run_configuration import check_declaration
        from tap_cares.tests.fakes import ACTION_SCOPE, ConfigurableAction

        form_class = form_class_for(f"{ACTION_SCOPE}:conf", check_declaration(ConfigurableAction))
        assert not set(FIELDS) & set(form_class.base_fields)


@pytest.mark.spec("req-tap-cares-runconfig-reconcile-9")
class TestTheCollectorContext:
    """req-tap-cares-runconfig-reconcile-9: the run's authority and budget, read-only."""

    def _context(self, reconcile: dict[str, Any] | None) -> Any:
        from tap_cares.run_context import CollectionContext
        from tap_cares.tests.fakes import fake_config

        return CollectionContext(
            fake_config(), collector_class=object, registry_key="s:k", run=None, reconcile=reconcile
        )

    @pytest.mark.parametrize(
        ("named", "authority"), [("none", True), ("collector", False), ("configuration", False), ("both", False)]
    )
    def test_the_view_is_the_stamp_the_verb_reads(self, named: str, authority: bool) -> None:
        from types import SimpleNamespace

        from tap_grid.reconcile import RUN_CONFIG_KEY, run_config, run_config_of

        stamp = run_config(authority_off=named, budget=9, collector="c")
        read = run_config_of(SimpleNamespace(metadata={RUN_CONFIG_KEY: stamp}, entity_id="b"))
        ctx = self._context(read)
        assert ctx.reconcile_authority is authority is read["authority"]
        assert ctx.reconcile_budget == 9 == read["budget"]

    @pytest.mark.parametrize("name", FIELDS)
    def test_a_collector_cannot_set_either(self, name: str) -> None:
        ctx = self._context({"authority": False, "authority_off": "both", "budget": 0, "collector": "c"})
        with pytest.raises(AttributeError):
            setattr(ctx, name, True if name == "reconcile_authority" else 1000)
        assert (ctx.reconcile_authority, ctx.reconcile_budget) == (False, 0)

    def test_a_context_with_no_run_behind_it_has_no_authority_and_no_budget(self) -> None:
        ctx = self._context(None)
        assert (ctx.reconcile_authority, ctx.reconcile_budget) == (False, 0)

    def test_authority_is_on_only_when_the_stamp_says_literally_true(self) -> None:
        ctx = self._context({"authority": "yes", "budget": 3})
        assert ctx.reconcile_authority is False


class TestTheStamp:
    """`tap_grid.reconcile`: the stamp's builder refuses what the reader would fail closed on."""

    @pytest.mark.parametrize("budget", [None, -1, True, "5", 1.5])
    def test_a_budget_that_is_not_a_non_negative_integer_is_refused(self, budget: Any) -> None:
        from tap_grid.reconcile import ReconcileError, run_config

        with pytest.raises(ReconcileError) as refused:
            run_config(authority_off="none", budget=budget, collector="c")
        assert refused.value.code == "invalid_config"

    def test_an_unknown_switch_name_is_refused(self) -> None:
        from tap_grid.reconcile import ReconcileError, run_config

        with pytest.raises(ReconcileError):
            run_config(authority_off="neither", budget=1, collector="c")

    @pytest.mark.parametrize(
        "stamp",
        [
            None,
            {"authority": True, "budget": 5, "collector": "c"},  # names no switch: a stamp from before the rule
            {"authority": True, "authority_off": "collector", "budget": 5},  # contradicts itself
            {"authority": True, "authority_off": "sideways", "budget": 5},
        ],
    )
    def test_the_reader_fails_closed(self, stamp: Any) -> None:
        from types import SimpleNamespace

        from tap_grid.reconcile import RUN_CONFIG_KEY, run_config_of

        metadata = {} if stamp is None else {RUN_CONFIG_KEY: stamp}
        assert run_config_of(SimpleNamespace(metadata=metadata, entity_id="b"))["authority"] is False

    @pytest.mark.parametrize("budget", [None, -1, True, "5"])
    def test_a_stamp_without_an_integer_budget_probes_nothing(self, budget: Any) -> None:
        from types import SimpleNamespace

        from tap_grid.reconcile import RUN_CONFIG_KEY, run_config_of

        stamp = {"authority": True, "authority_off": "none", "budget": budget, "collector": "c"}
        assert run_config_of(SimpleNamespace(metadata={RUN_CONFIG_KEY: stamp}, entity_id="b"))["budget"] == 0


@pytest.mark.spec("req-tap-cares-runconfig-reconcile-5")
class TestTheMigrations:
    """req-tap-cares-runconfig-reconcile-5: no migration sets either field on any row."""

    def test_the_schema_migrations_hold_no_data_step(self) -> None:
        added = list(ADDED.Migration.operations)
        dropped = list(DROPPED.Migration.operations)
        assert all(isinstance(op, migrations.AddField) for op in added)
        assert all(isinstance(op, migrations.RemoveField) for op in dropped)
        for op in added:
            assert op.field.null is True and not op.field.has_default(), "no default stands in for a statement"

    def test_the_version_step_carries_a_configuration_unchanged(self) -> None:
        from tap_cares.model_links import LINKS
        from tap_grid.version_links import Step

        step = LINKS["run_configuration"].links[6]
        assert isinstance(step, Step)
        record = {"name": "n", "settings": {"a": 1}}
        assert step.upgrade(dict(record)) == record, "a record stated below 6 gains neither field"
        assert not step.drops and not step.derived

    def test_the_collectors_step_drops_its_budget_and_nothing_else(self) -> None:
        from tap_cares.model_links import LINKS
        from tap_grid.version_links import Step

        step = LINKS["collector"].links[3]
        assert isinstance(step, Step)
        assert step.drops == ("reconcile_budget",)
        assert step.upgrade({"name": "c", "reconcile_authority": True, "reconcile_budget": 5}) == {
            "name": "c",
            "reconcile_authority": True,
        }
