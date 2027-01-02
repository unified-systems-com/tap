"""What the run-configuration pages read, and the generic typed form.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-web-1, -2, -3,
-5, req-tap-cares-runconfig-schema-migration-7, req-tap-cares-runconfig-validation-1).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast

import pytest
from django import forms as django_forms

from tap_cares.collectors import CollectorBase
from tap_cares.config_form import (
    SETTINGS_JSON,
    RunConfigurationEditorDescriptor,
    form_class_for,
    initial_for,
    plan,
    put_refusals,
)
from tap_cares.models import Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_configuration import check_declaration
from tap_cares.services import (
    admission_blocker,
    configuration_revisions,
    configuration_state,
    configuration_states,
    create_run_configuration,
    run_status,
    runs_of_configuration,
    update_run_configuration,
)
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests.fakes import RECONCILE_OFF, NotConfigurable, seed_test_configurations

SCOPE = "tap_cares.tests.runconfigweb"

# Shaped after a real first-party schema (a vendor collector's): nested required objects, a
# const-discriminated oneOf, an array of integers, an enum without a type, required booleans, and a
# map of strings, all with additionalProperties: false.
SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/runconfig-web/v2",
    "type": "object",
    "additionalProperties": False,
    "required": ["label", "scope", "sources", "account"],
    "properties": {
        "label": {"type": "string", "minLength": 1, "pattern": "^[a-z]+$", "title": "Label"},
        "scope": {
            "type": "object",
            "oneOf": [
                {
                    "title": "Everything",
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["by"],
                    "properties": {"by": {"const": "all"}},
                },
                {
                    "title": "Groups",
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["by", "group_ids"],
                    "properties": {
                        "by": {"const": "groups"},
                        "group_ids": {"type": "array", "minItems": 1, "items": {"type": "integer", "minimum": 1}},
                    },
                },
            ],
        },
        "sources": {
            "type": "object",
            "additionalProperties": False,
            "required": ["detections"],
            "properties": {"detections": {"type": "boolean"}},
        },
        "account": {"enum": ["token", "none"]},
        "names": {"type": "object", "additionalProperties": {"type": "string", "minLength": 1}},
    },
}
VALID: dict[str, Any] = {
    "label": "prod",
    "scope": {"by": "groups", "group_ids": [3, 7]},
    "sources": {"detections": True},
    "account": "token",
    "names": {"vpc-1": "corp"},
}


def _to_v2(settings: dict[str, Any]) -> dict[str, Any]:
    out = dict(settings)
    out["label"] = out.pop("old_label")
    return out


class Shaped(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 2
    CONFIG_MIGRATIONS: ClassVar[dict[int, Any]] = {2: _to_v2}
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True
    SECRET_KINDS: ClassVar[dict[str, Any]] = {"web_token": None}

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


class Serial(Shaped):
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False


class Fixed(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


class Undrawable(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {
        "$id": "https://example.test/runconfig-web/undrawable",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "rules": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "string"}}}}
        },
    }
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


@pytest.fixture
def components(isolate_collector_registry) -> dict[str, Collector]:
    for key, cls in (("shaped", Shaped), ("serial", Serial), ("fixed", Fixed), ("undrawable", Undrawable)):
        register_collector(key=key, cls=cls, scope=SCOPE, name=f"web {key}", description="web surfaces test")
    reconcile_collector_nodes()
    seed_test_configurations()
    rows = cast("list[Collector]", list(Collector.objects.filter(collector_registry__startswith=SCOPE)))
    return {c.collector_registry.split(":")[1]: c for c in rows}


def _config(key: str = "shaped", **kw: Any) -> RunConfiguration:
    return create_run_configuration(
        **RECONCILE_OFF,
        component=f"{SCOPE}:{key}", name=kw.pop("name", "cfg"), settings=kw.pop("settings", VALID), **kw
    )


_CLOCK = datetime(2026, 11, 1, tzinfo=UTC)


def _job(config: RunConfiguration, status: str, minute: int, **fields: Any) -> uuid.UUID:
    """A recorded job of `config`, enqueued and (when terminal) finished at `minute`."""
    from tap_grid.services import _create_node_internal

    at = _CLOCK + timedelta(minutes=minute)
    payload: dict[str, Any] = {
        "name": f"job {minute}",
        "status": status,
        "run_configuration_id": str(config.entity_id),
        "enqueued_at": at.isoformat(),
        **fields,
    }
    if status in ("failed", "complete"):
        payload.setdefault("finished_at", (at + timedelta(seconds=30)).isoformat())
        # A closed run carries its conclusion (req-tap-cares-run-conclusion-1).
        payload.setdefault("conclusion", "complete" if status == "complete" else "failed")
        payload.setdefault("conclusion_reason", "" if payload["conclusion"] == "complete" else "error")
    result = _create_node_internal("collection_job", payload)
    assert result.success, result.errors
    return uuid.UUID(str(result.entity_id))


def _refused(config: RunConfiguration, minute: int, blocker: uuid.UUID) -> uuid.UUID:
    return _job(config, "failed", minute, refusal_reason="overlap_refused", blocked_by_job_id=str(blocker))


@pytest.mark.django_db
class TestRunStatus:
    """req-tap-cares-runconfig-web-5."""

    @pytest.mark.spec("req-tap-cares-runconfig-web-5")
    def test_failed_refused_failed_is_a_streak_of_two(self, components):
        cfg = _config()
        ok = _job(cfg, "complete", 0)
        first = _job(cfg, "failed", 1)
        _refused(cfg, 2, first)
        last = _job(cfg, "failed", 3)
        status = run_status([cfg])[cfg.entity_id]
        assert status.failure_streak == 2
        assert status.last_success_job_id == ok
        assert status.last_success_at == _CLOCK + timedelta(seconds=30)
        assert (status.last_run_job_id, status.last_run_status) == (last, "failed")
        assert status.component_kind == "collector"

    @pytest.mark.spec("req-tap-cares-runconfig-web-5")
    def test_a_refusal_neither_resets_nor_is_the_last_run(self, components):
        cfg = _config()
        failed = _job(cfg, "failed", 1)
        _refused(cfg, 2, failed)
        status = run_status(cast("Any", RunConfiguration.objects.filter(entity_id=cfg.entity_id)))[cfg.entity_id]
        assert (status.failure_streak, status.last_run_job_id, status.last_success_at) == (1, failed, None)

    @pytest.mark.spec("req-tap-cares-runconfig-web-5")
    def test_a_success_resets_and_in_flight_and_self_tests_do_not_count(self, components):
        cfg = _config()
        _job(cfg, "failed", 1)
        _job(cfg, "complete", 2)
        _job(cfg, "failed", 3, run_mode="self_test_only")
        running = _job(cfg, "running", 4)
        status = run_status([cfg])[cfg.entity_id]
        assert status.failure_streak == 0
        assert (status.last_run_job_id, status.last_run_status) == (running, "running")

    @pytest.mark.spec("req-tap-cares-runconfig-web-5")
    def test_the_last_runs_conclusion_tells_partial_from_complete(self, components):
        """A reader sees the last run's conclusion and reason without reading the job again."""
        cfg = _config()
        _job(cfg, "complete", 1)
        partial = _job(cfg, "complete", 2, conclusion="partial", conclusion_reason="scope_partial")
        status = run_status([cfg])[cfg.entity_id]
        assert (status.last_run_job_id, status.last_run_status) == (partial, "complete")
        assert (status.last_run_conclusion, status.last_run_conclusion_reason) == ("partial", "scope_partial")
        running = _job(cfg, "running", 3)
        status = run_status([cfg])[cfg.entity_id]
        assert (status.last_run_job_id, status.last_run_conclusion) == (running, "")

    @pytest.mark.spec("req-tap-cares-runconfig-web-5")
    def test_runs_are_ordered_by_enqueue_not_by_finish(self, components):
        """Owner ruling 2026-11-29 (cares-config Q28c): a run enqueued earlier that finishes later is still earlier."""
        late = timedelta(minutes=30)
        cfg = _config()
        ok = _job(cfg, "complete", 0, finished_at=(_CLOCK + late).isoformat())
        failed = _job(cfg, "failed", 1)  # enqueued after the success, finished before it
        status = run_status([cfg])[cfg.entity_id]
        assert (status.last_success_job_id, status.last_success_at) == (ok, _CLOCK + late)
        assert (status.last_run_job_id, status.failure_streak) == (failed, 1)

        other = _config(name="other")
        _job(other, "failed", 0, finished_at=(_CLOCK + late).isoformat())
        recovered = _job(other, "complete", 1)  # enqueued after the failure, finished before it
        status = run_status([other])[other.entity_id]
        assert (status.last_success_job_id, status.last_run_job_id, status.failure_streak) == (recovered, recovered, 0)

    def test_no_runs_and_per_configuration(self, components):
        a, b = _config(name="a"), _config(name="b")
        _job(b, "failed", 1)
        statuses = run_status([a, b])
        assert (statuses[a.entity_id].last_run_job_id, statuses[a.entity_id].failure_streak) == (None, 0)
        assert statuses[b.entity_id].failure_streak == 1


@pytest.mark.django_db
class TestRunsAndRevisions:
    """req-tap-cares-runconfig-web-1."""

    @pytest.mark.spec("req-tap-cares-runconfig-web-1")
    def test_runs_newest_first_each_with_its_revision(self, components):
        cfg = _config()
        history = list(configuration_revisions(cfg))
        assert len(history) == 1
        pinned = _job(
            cfg, "complete", 1, run_configuration_history_id=history[0].history_id, run_configuration_version=1
        )
        refused = _refused(cfg, 2, pinned)
        _job(_config(name="other"), "complete", 3)
        runs = list(runs_of_configuration(cfg))
        assert [r.entity_id for r in runs] == [refused, pinned]
        assert (runs[1].run_configuration_history_id, runs[1].run_configuration_version) == (history[0].history_id, 1)
        assert runs[0].run_configuration_history_id is None
        update_run_configuration(cfg.entity_id, name="renamed")
        revisions = list(configuration_revisions(cfg))
        assert [r.name for r in revisions] == ["cfg", "renamed"]
        assert revisions[0].history_id < revisions[1].history_id


@pytest.mark.django_db
class TestConfigurationState:
    """req-tap-cares-runconfig-web-1, req-tap-cares-runconfig-schema-migration-7."""

    def test_valid(self, components):
        state = configuration_state(_config(secret_ref=f"{SCOPE}:token"))
        assert (state.valid, state.problems, state.awaits_migration, state.not_configurable) == (True, (), False, False)
        assert (state.component_registry_key, state.secret_ref, state.current_schema_version) == (
            f"{SCOPE}:shaped",
            f"{SCOPE}:token",
            2,
        )

    @pytest.mark.spec("req-tap-cares-runconfig-schema-migration-7")
    def test_awaits_migration_judged_on_migrated_settings_and_writes_nothing(self, components):
        cfg = _config()
        old = {k: v for k, v in VALID.items() if k != "label"} | {"old_label": "prod"}
        # A configuration stored at version 1, as a seed written before the code moved would leave it.
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(settings=old, schema_version=1)  # type: ignore[misc]
        cfg.refresh_from_db()
        version = cfg.entity.version
        state = configuration_state(cfg)
        assert (state.valid, state.awaits_migration, state.stored_schema_version) == (True, True, 1)
        assert state.settings == VALID
        cfg.refresh_from_db()
        assert (cfg.settings, cfg.entity.version) == (old, version)
        # The editor opens it the same way: migrated, no error.
        form_class = RunConfigurationEditorDescriptor().get_form_class(cfg)
        assert form_class is not None and form_class.settings_plan is not None
        assert RunConfigurationEditorDescriptor().get_editor_initial(cfg)["settings__label"] == "prod"

    @pytest.mark.spec("req-tap-cares-runconfig-schema-migration-7")
    def test_an_editor_save_writes_the_migrated_settings_at_the_current_version(self, components):
        """Opening writes nothing; a save, even of the name alone, writes what the form showed at the current version."""
        cfg = _config()
        old = {k: v for k, v in VALID.items() if k != "label"} | {"old_label": "prod"}
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(settings=old, schema_version=1)  # type: ignore[misc]
        cfg.refresh_from_db()
        descriptor = RunConfigurationEditorDescriptor()
        form_class = descriptor.get_form_class(cfg)
        assert form_class is not None
        initial = descriptor.get_editor_initial(cfg)
        form = form_class(data={k: v for k, v in initial.items() if v is not None} | {"name": "renamed"})
        assert form.is_valid(), form.errors
        saved = descriptor.handle_save(form, cfg, None)
        assert (saved.name, saved.settings, saved.schema_version) == ("renamed", VALID, 2)
        state = configuration_state(saved)
        assert (state.valid, state.awaits_migration, state.settings) == (True, False, VALID)

    def test_invalid_newer_and_unmigratable(self, components):
        cfg = _config()
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(settings={"label": "X"}, schema_version=2)  # type: ignore[misc]
        cfg.refresh_from_db()
        state = configuration_state(cfg)
        assert not state.valid and any(f == "settings.label" for f, _ in state.problems)
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(schema_version=3)  # type: ignore[misc]
        cfg.refresh_from_db()
        assert configuration_state(cfg).newer_than_code
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(settings={}, schema_version=1)  # type: ignore[misc]
        cfg.refresh_from_db()
        unmigratable = configuration_state(cfg)
        assert (unmigratable.valid, unmigratable.awaits_migration) == (False, True)

    def test_not_configurable_and_many(self, components):
        from tap_cares.run_record import configurations_of

        [fixed] = configurations_of(components["fixed"])
        shaped = _config()
        states = configuration_states([fixed, shaped])
        assert states[fixed.entity_id].not_configurable and states[fixed.entity_id].valid
        assert not states[shaped.entity_id].not_configurable


@pytest.mark.django_db
class TestAdmissionBlocker:
    """req-tap-cares-runconfig-web-3: at the limit, naming the blocking run, without locks."""

    @pytest.mark.spec("req-tap-cares-runconfig-web-3")
    def test_names_the_blocking_run_outside_any_transaction(self, components):
        cfg = _config("serial")
        assert admission_blocker(cfg) is None
        live = _job(cfg, "running", 1)
        blocker = admission_blocker(cfg)
        assert blocker is not None and (blocker.blocking_job_id, blocker.rule) == (live, "within")
        assert str(live) in blocker.summary()

    def test_cap(self, components):
        cfg = _config(max_concurrent_runs=1)
        live = _job(cfg, "running", 1)
        blocker = admission_blocker(cfg)
        assert blocker is not None and (blocker.blocking_job_id, blocker.rule) == (live, "cap")


@pytest.mark.django_db
class TestServiceReplacesSettings:
    """An edit that drops a settings key drops it: settings are replaced, never deep-merged."""

    @pytest.mark.spec("req-tap-cares-runconfig-validation-1")
    def test_switching_a_oneof_option_leaves_no_old_key(self, components):
        cfg = _config()
        narrowed = VALID | {"scope": {"by": "all"}}
        updated = update_run_configuration(cfg.entity_id, settings=narrowed)
        assert updated.settings == narrowed
        assert update_run_configuration(cfg.entity_id, name="kept").settings == narrowed


def _post(form_class: Any, **values: Any) -> Any:
    data = {"name": "cfg", "description": "", **values}
    return form_class(data=data)


_TYPED = {
    "settings__label": "prod",
    "settings__scope__by": '"groups"',
    "settings__scope__groups__group_ids": "3\n7\n",
    "settings__sources__detections": "true",
    "settings__account": '"token"',
    "settings__names": "vpc-1 = corp",
    "secret_ref": "",
}


class TestTypedForm:
    """req-tap-cares-runconfig-web-2 (pure: the schema and the form, no database)."""

    def _form_class(self, cls: type = Shaped, **kw: Any) -> Any:
        return form_class_for(f"{SCOPE}:x", check_declaration(cls), **kw)

    @pytest.mark.spec("req-tap-cares-runconfig-web-2")
    def test_draws_every_form_safe_shape_and_assembles_the_settings(self):
        form_class = self._form_class()
        assert form_class.settings_plan is not None and form_class.fallback_reason == ""
        names = set(form_class.base_fields)
        assert {"settings__scope__by", "settings__scope__groups__group_ids", "settings__names"} <= names
        assert "secret_ref" in names and "max_concurrent_runs" in names
        assert not names & {"send_authority", "armed_history_id", "armed_secret_ref", "schema_id", "seeded_by"}
        form = _post(form_class, **_TYPED)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["settings"] == VALID

    @pytest.mark.spec("req-tap-cares-runconfig-web-2")
    def test_the_other_option_and_initial_round_trip(self):
        form_class = self._form_class()
        settings = VALID | {"scope": {"by": "all"}}
        del settings["names"]  # optional: absent stays absent

        class Obj:
            name, description, secret_ref, max_concurrent_runs, stamp_dimensions = "cfg", "", "", None, None

        initial = initial_for(form_class, cast("Any", Obj()), settings)
        form = form_class(data={k: v for k, v in initial.items() if v is not None})
        assert form.is_valid(), form.errors
        assert form.cleaned_data["settings"] == settings

    @pytest.mark.spec("req-tap-cares-runconfig-web-2")
    def test_failures_land_on_their_fields(self):
        form = _post(
            self._form_class(),
            **_TYPED | {"settings__label": "Bad1", "settings__scope__groups__group_ids": "0", "settings__account": ""},
        )
        assert not form.is_valid()
        assert "settings__label" in form.errors
        assert "settings__scope__groups__group_ids" in form.errors
        assert "settings__account" in form.errors  # an unchosen enum is not defaulted

    def test_non_finite_numbers_are_refused_on_their_field(self):
        from tap_cares.config_form import Leaf, _read

        for kind, schema in (("list", {"type": "array", "items": {"type": "number"}}), ("map", {"type": "object"})):
            leaf = Leaf(("weights",), "settings__weights", kind, schema, True, "number")
            for text in ("nan", "inf", "-Infinity"):
                raw = text if kind == "list" else f"a = {text}"
                with pytest.raises(django_forms.ValidationError, match="finite"):
                    _read(leaf, raw)

    def test_an_unchosen_boolean_is_not_defaulted(self):
        form = _post(self._form_class(), **_TYPED | {"settings__sources__detections": ""})
        assert not form.is_valid() and "settings__sources__detections" in form.errors

    @pytest.mark.spec("req-tap-cares-runconfig-web-2")
    def test_undrawable_schema_falls_back_to_json_saying_why(self):
        form_class = self._form_class(Undrawable)
        assert form_class.settings_plan is None
        assert "array" in form_class.fallback_reason
        assert SETTINGS_JSON in form_class.base_fields
        assert form_class.fallback_reason in str(form_class.base_fields[SETTINGS_JSON].help_text)
        form = _post(form_class, settings_json='{"rules": [{"x": 1}]}')
        assert not form.is_valid() and SETTINGS_JSON in form.errors
        good = _post(form_class, settings_json='{"rules": [{"x": "a"}]}')
        assert good.is_valid(), good.errors

    def test_stored_settings_the_form_cannot_show_fall_back(self):
        form_class = self._form_class(stored_settings=VALID | {"stray": 1})
        assert form_class.settings_plan is None and "stray" in form_class.fallback_reason

    def test_unsupported_shapes_are_named(self):
        from tap_cares.config_form import NotDrawable

        for prop in (
            {"$ref": "#/$defs/x"},
            {"type": ["string", "null"]},
            {"type": "object", "properties": {"a": {"type": "string"}}},  # open to unlisted keys
        ):
            schema = {"type": "object", "additionalProperties": False, "required": ["p"], "properties": {"p": prop}}
            with pytest.raises(NotDrawable, match="p"):
                plan(schema)
        undiscriminated = {"type": "object", "additionalProperties": False, "properties": {"x": {"type": "string"}}}
        for one_of in ([undiscriminated], [undiscriminated, undiscriminated], []):
            with pytest.raises(NotDrawable, match="oneOf"):
                plan({"oneOf": one_of})

    def test_service_refusals_map_to_fields(self):
        form = _post(self._form_class(), **_TYPED)
        assert form.is_valid()
        put_refusals(
            form,
            [
                ("settings.scope.group_ids", "bad ids"),
                ("secret_ref", "wrong kind"),
                ("settings.sources.nope", "deep"),
                ("", "whole"),
            ],
        )
        assert form.errors["settings__scope__groups__group_ids"] == ["bad ids"]
        assert form.errors["secret_ref"] == ["wrong kind"]
        assert "settings.sources.nope: deep" in str(form.non_field_errors())  # no field above it: the form
        assert "whole" in str(form.non_field_errors())


@pytest.mark.django_db
class TestEditorDescriptor:
    """req-tap-cares-runconfig-web-2: registered, saves through the service, refusals per field."""

    def test_registered_for_run_configuration(self):
        from tap_web.registry import get_editor

        assert isinstance(get_editor("run_configuration"), RunConfigurationEditorDescriptor)

    @pytest.mark.spec("req-tap-cares-runconfig-web-2")
    def test_create_and_edit_through_the_service(self, components):
        descriptor = RunConfigurationEditorDescriptor()
        form = descriptor.create_form_class(f"{SCOPE}:shaped")(
            data={"name": "new", "description": "", "reconcile_authority": "false", "reconcile_budget": "0", **_TYPED}
        )
        assert form.is_valid(), form.errors
        created = descriptor.handle_create(form, f"{SCOPE}:shaped", None)
        assert created.settings == VALID and created.schema_version == 2
        version = created.entity.version
        form_class = descriptor.get_form_class(created)
        assert form_class is not None
        initial = descriptor.get_editor_initial(created)
        unchanged = form_class(data={k: v for k, v in initial.items() if v is not None})
        assert unchanged.is_valid(), unchanged.errors
        descriptor.handle_save(unchanged, created, None)
        created.refresh_from_db()
        assert created.entity.version == version  # nothing changed, nothing written (no arm_stale)
        edited = form_class(data={**initial, "settings__scope__by": '"all"', "max_concurrent_runs": ""})
        assert edited.is_valid(), edited.errors
        saved = descriptor.handle_save(edited, created, None)
        assert saved.settings["scope"] == {"by": "all"}

    def test_a_service_refusal_lands_on_its_field_and_is_raised(self, components):
        descriptor = RunConfigurationEditorDescriptor()
        cfg = _config("serial")
        form_class = descriptor.get_form_class(cfg)
        assert form_class is not None
        assert "max_concurrent_runs" not in form_class.base_fields  # Serial forbids overlap: no cap
        form = form_class(data={**descriptor.get_editor_initial(cfg), "secret_ref": "not a ref"})
        assert form.is_valid(), form.errors
        with pytest.raises(RunConfigurationRefused):
            descriptor.handle_save(form, cfg, None)
        assert "secret_ref" in form.errors

    def test_not_configurable_has_no_form(self, components):
        from tap_cares.run_record import configurations_of

        [fixed] = configurations_of(components["fixed"])
        descriptor = RunConfigurationEditorDescriptor()
        assert descriptor.get_form_class(fixed) is None
        assert "not-configurable" in descriptor.get_extra_context(fixed)["run_configuration_no_form_reason"]


class _Messages:
    """What a request's message storage is to `django.contrib.messages`: it takes each message."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, str]] = []

    def add(self, level: int, message: str, extra_tags: str = "") -> None:
        self.seen.append((level, message))


def _stamp_dimension(name: str) -> None:
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    result = write_batch(
        [
            WriteOperation(
                verb="create_node",
                type_slug="dimension",
                payload={"name": name, "usable_in_keys": False},
                dimensions={"tap.graph": "web"},
            )
        ]
    )
    assert result.success, result.errors


@pytest.mark.django_db
class TestStampDimensionsInTheEditor:
    """req-tap-cares-runconfig-stamp-dimensions-1, -13: the field, and the warning a save may show."""

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-9")
    def test_the_field_is_offered_only_to_a_kind_that_writes_grift(self):
        from unittest import mock

        from tap_cares.config_form import _stamps
        from tap_cares.registry import emitter_registry
        from tap_cares.workflows.registry import workflow_registry

        def _holds(registry: Any) -> Any:
            return mock.patch.object(registry, "get_optional", return_value=object())

        assert _stamps("test:some-collector")
        with _holds(emitter_registry):
            assert not _stamps("test:an-emitter")
        with _holds(workflow_registry):
            assert not _stamps("test:a-workflow"), "a stamp on a workflow is refused at save, so it is not offered"

    def _request(self) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(_messages=_Messages())

    def _save(self, cfg: RunConfiguration, request: Any, **changed: Any) -> RunConfiguration:
        descriptor = RunConfigurationEditorDescriptor()
        form_class = descriptor.get_form_class(cfg)
        assert form_class is not None
        initial = descriptor.get_editor_initial(cfg)
        data = {k: (json.dumps(v) if k == "stamp_dimensions" else v) for k, v in initial.items() if v is not None}
        form = form_class(data=data | changed)
        assert form.is_valid(), form.errors
        return cast("RunConfiguration", descriptor.handle_save(form, cfg, request))

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_the_field_is_optional_and_saves_through_the_service(self, components):
        _stamp_dimension("webstamp.env")
        cfg = _config()
        form_class = RunConfigurationEditorDescriptor().get_form_class(cfg)
        assert form_class is not None and not form_class.base_fields["stamp_dimensions"].required
        request = self._request()
        saved = self._save(cfg, request, stamp_dimensions='{"webstamp.env": "prod"}')
        assert saved.stamp_dimensions == {"webstamp.env": "prod"}
        assert request._messages.seen == []
        # Opened again, the form shows the stamp, and a save that changes nothing writes nothing.
        version = saved.entity.version
        again = self._save(saved, self._request())
        again.refresh_from_db()
        assert again.entity.version == version
        # Blanked, the configuration stamps nothing.
        cleared = self._save(saved, self._request(), stamp_dimensions="")
        assert not cleared.stamp_dimensions

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_member_that_is_not_a_stamp_is_refused_on_the_field(self, components):
        from tap_cares.services.run_configuration import RunConfigurationRefused

        cfg = _config()
        descriptor = RunConfigurationEditorDescriptor()
        form_class = descriptor.get_form_class(cfg)
        assert form_class is not None
        initial = descriptor.get_editor_initial(cfg)
        form = form_class(
            data={k: v for k, v in initial.items() if v is not None} | {"stamp_dimensions": '{"tap.graph": "web"}'}
        )
        assert form.is_valid(), form.errors
        with pytest.raises(RunConfigurationRefused):
            descriptor.handle_save(form, cfg, self._request())
        assert "only the grid writes" in str(form.errors["stamp_dimensions"])
        cfg.refresh_from_db()
        assert not cfg.stamp_dimensions

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    @pytest.mark.parametrize("typed", ["[]", "false", "0", '"prod"', '["webstamp.env"]'])
    def test_json_that_is_not_an_object_is_refused_and_never_read_as_no_stamp(self, components, typed):
        _stamp_dimension("webstamp.env")
        cfg = _config(stamp_dimensions={"webstamp.env": "prod"})
        descriptor = RunConfigurationEditorDescriptor()
        form_class = descriptor.get_form_class(cfg)
        assert form_class is not None
        initial = descriptor.get_editor_initial(cfg)
        data = {k: v for k, v in initial.items() if v is not None} | {"stamp_dimensions": typed}
        form = form_class(data=data)
        assert not form.is_valid()
        assert "JSON object" in str(form.errors["stamp_dimensions"])
        cfg.refresh_from_db()
        assert cfg.stamp_dimensions == {"webstamp.env": "prod"}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-13")
    def test_a_save_that_disagrees_with_a_sibling_warns_and_still_saves(self, components):
        from django.contrib import messages

        _stamp_dimension("webstamp.env")
        _config(name="first", stamp_dimensions={"webstamp.env": "prod"})
        second = _config(name="second")
        request = self._request()
        saved = self._save(second, request, stamp_dimensions='{"webstamp.env": "dev"}')
        assert saved.stamp_dimensions == {"webstamp.env": "dev"}, "the save is not refused"
        [(level, text)] = request._messages.seen
        assert level == messages.WARNING
        assert "webstamp.env" in text and "'dev'" in text and "'prod'" in text and "'first'" in text

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-13")
    def test_an_equal_value_and_another_components_value_raise_no_warning(self, components):
        _stamp_dimension("webstamp.env")
        _config(name="first", stamp_dimensions={"webstamp.env": "prod"})
        _config(key="serial", name="other component", stamp_dimensions={"webstamp.env": "dev"})
        request = self._request()
        self._save(_config(name="second"), request, stamp_dimensions='{"webstamp.env": "prod"}')
        assert request._messages.seen == []
