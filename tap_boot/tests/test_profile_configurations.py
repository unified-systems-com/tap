"""A boot profile's own run configurations (req-tap-cares-runconfig-boot, owner ruling 2026-11-28 cares-config Q20a)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest

from tap.pytest_harness import isolated_registry
from tap_boot.orchestrator import BootError, _configuration_problems, run_boot
from tap_boot.profile import BootProfile, BootProfileError, ProfileConfiguration, RequiredSecret, _parse
from tap_cares import NOT_CONFIGURABLE
from tap_cares.emitters import EmitterBase
from tap_cares.registry import _EMITTER_NODE_METADATA, emitter_registry, register_emitter
from tap_cares.tests.fakes import EMITTER_CONFIG_SCHEMA, FakeEmitterDeclarations

# Every record declares its identity (tap#1731); these tests are about other sections, so they take
# the development declaration.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}

SCOPE = "profile_config_tests"
CONF = f"{SCOPE}:conf"
FIXED = f"{SCOPE}:fixed"


class ConfigurableEmitter(FakeEmitterDeclarations, EmitterBase):
    EMITTER_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = EMITTER_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1

    def emit(self, ctx: Any) -> None:
        return None


class FixedEmitter(FakeEmitterDeclarations, EmitterBase):
    EMITTER_VERSION: ClassVar[int] = 1
    RUN_CONFIGURATION = NOT_CONFIGURABLE

    def emit(self, ctx: Any) -> None:
        return None


@pytest.fixture
def emitters() -> Iterator[None]:
    saved = dict(_EMITTER_NODE_METADATA)
    with isolated_registry(emitter_registry):
        register_emitter("conf", ConfigurableEmitter, scope=SCOPE, name="Configurable", description="d")
        register_emitter("fixed", FixedEmitter, scope=SCOPE, name="Fixed", description="d")
        yield
    _EMITTER_NODE_METADATA.clear()
    _EMITTER_NODE_METADATA.update(saved)


def _entry(component: str = CONF, *, settings: dict[str, Any] | None = None, **kw: Any) -> ProfileConfiguration:
    return ProfileConfiguration(
        entity_id=kw.pop("entity_id", str(uuid.uuid7())),
        component_type=kw.pop("component_type", "emitter"),
        component=component,
        name=kw.pop("name", "demo"),
        settings={"channel": "alerts"} if settings is None else settings,
        enabled=kw.pop("enabled", True),
        **kw,
    )


def _profile(*entries: ProfileConfiguration, required_secrets: tuple[RequiredSecret, ...] = ()) -> BootProfile:
    return BootProfile(
        profile_id="cfgtest",
        version=1,
        description="test",
        on_failure="abort",
        steps=(),
        required_secrets=required_secrets,
        configurations=entries,
    )


class TestProfileParsing:
    def _data(self, *entries: dict[str, Any], required_secrets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {"version": 1, "identity": _DEV_IDENTITY, "configurations": list(entries), "required_secrets": required_secrets or []}

    def test_an_entry_is_parsed_with_its_component_type(self):
        cid = str(uuid.uuid7())
        raw = {"entity_id": cid, "emitter": CONF, "name": "n", "settings": {"channel": "a"}, "enabled": True}
        [entry] = _parse("p", self._data(raw)).configurations
        assert (entry.entity_id, entry.component_type, entry.component) == (cid, "emitter", CONF)

    def test_two_entries_with_one_entity_id_are_refused(self):
        cid = str(uuid.uuid7())
        raw = {"entity_id": cid, "emitter": CONF, "name": "n", "settings": {}, "enabled": True}
        with pytest.raises(BootProfileError, match="share an entity_id"):
            _parse("p", self._data(raw, dict(raw)))

    @pytest.mark.spec("req-boot-required-secrets-3")
    def test_an_entry_secret_must_be_declared(self):
        raw = {"entity_id": str(uuid.uuid7()), "emitter": CONF, "name": "n", "settings": {}, "enabled": True}
        with pytest.raises(BootProfileError, match="the secrets section declares no such entry"):
            _parse("p", self._data(raw | {"secret": "regscale:api"}))

    @pytest.mark.spec("req-boot-required-secrets-4")
    def test_a_secret_used_only_by_an_entry_is_not_stale(self):
        raw = {"entity_id": str(uuid.uuid7()), "emitter": CONF, "name": "n", "settings": {}, "enabled": True}
        secret = {"scope": "regscale", "key": "api", "kind": "regscale_token", "note": "n"}
        profile = _parse("p", self._data(raw | {"secret": "regscale:api"}, required_secrets=[secret]))
        assert profile.configurations[0].secret == "regscale:api"


@pytest.mark.spec("req-tap-cares-runconfig-boot-1")
class TestReconcileFields:
    """req-tap-cares-runconfig-reconcile-2, -8: a collector entry states both; no other entry states either.

    Refused when the profile is loaded, so a boot writes nothing from a profile that gets it wrong.
    """

    COLLECTOR = "profile_config_tests:gather"

    def _data(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {"version": 1, "identity": _DEV_IDENTITY, "configurations": [entry], "required_secrets": []}

    def _entry(self, kind: str, component: str, **fields: Any) -> dict[str, Any]:
        return {"entity_id": str(uuid.uuid7()), kind: component, "name": "n", "settings": {}, "enabled": True, **fields}

    def test_a_collector_entry_carries_both(self):
        raw = self._entry("collector", self.COLLECTOR, reconcile_authority=True, reconcile_budget=25)
        [entry] = _parse("p", self._data(raw)).configurations
        assert (entry.reconcile_authority, entry.reconcile_budget) == (True, 25)

    def test_off_and_zero_are_statements(self):
        raw = self._entry("collector", self.COLLECTOR, reconcile_authority=False, reconcile_budget=0)
        [entry] = _parse("p", self._data(raw)).configurations
        assert (entry.reconcile_authority, entry.reconcile_budget) == (False, 0)

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-2")
    @pytest.mark.parametrize("missing", ["reconcile_authority", "reconcile_budget"])
    def test_a_collector_entry_without_either_is_refused_at_load(self, missing: str):
        stated: dict[str, Any] = {"reconcile_authority": False, "reconcile_budget": 0}
        del stated[missing]
        with pytest.raises(BootProfileError, match=f"does not state {missing}"):
            _parse("p", self._data(self._entry("collector", self.COLLECTOR, **stated)))

    def test_a_disabled_collector_entry_is_held_to_the_same_rule(self):
        raw = self._entry("collector", self.COLLECTOR) | {"enabled": False}
        with pytest.raises(BootProfileError, match="does not state reconcile_authority or reconcile_budget"):
            _parse("p", self._data(raw))

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-8")
    @pytest.mark.parametrize(
        ("kind", "wording"),
        [
            ("emitter", "an emitter configuration"),
            ("action", "an action configuration"),
            ("receiver", "a receiver configuration"),
        ],
    )
    @pytest.mark.parametrize(("field", "value"), [("reconcile_authority", False), ("reconcile_budget", 0)])
    def test_any_other_entry_that_states_one_is_refused_naming_the_kind(
        self, kind: str, wording: str, field: str, value: Any
    ):
        with pytest.raises(BootProfileError, match=f"{field} is not valid on {wording}"):
            _parse("p", self._data(self._entry(kind, CONF, **{field: value})))

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_an_entry_may_state_a_stamp_and_omitting_it_stamps_nothing(self):
        stated = self._entry("collector", self.COLLECTOR, reconcile_authority=False, reconcile_budget=0)
        [entry] = _parse("p", self._data(stated | {"stamp_dimensions": {"team.env": "prod"}})).configurations
        assert entry.stamp_dimensions == {"team.env": "prod"}
        [entry] = _parse("p", self._data(stated)).configurations
        assert entry.stamp_dimensions is None
        [entry] = _parse("p", self._data(stated | {"stamp_dimensions": {}})).configurations
        assert entry.stamp_dimensions is None

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_stamp_that_names_a_grid_key_is_refused_at_load(self):
        stated = self._entry("collector", self.COLLECTOR, reconcile_authority=False, reconcile_budget=0)
        with pytest.raises(BootProfileError, match="tap.graph. A tap.\\* dimension is written by the grid only"):
            _parse("p", self._data(stated | {"stamp_dimensions": {"tap.graph": "web"}}))

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-9")
    def test_an_emitter_entry_with_a_stamp_is_refused_at_load_and_an_empty_one_is_not(self):
        raw = self._entry("emitter", CONF)
        with pytest.raises(BootProfileError, match="stamp_dimensions is not valid on an emitter configuration"):
            _parse("p", self._data(raw | {"stamp_dimensions": {"team.env": "prod"}}))
        [entry] = _parse("p", self._data(raw | {"stamp_dimensions": {}})).configurations
        assert entry.stamp_dimensions is None

    def test_the_record_schema_knows_the_stamp(self):
        import json
        from pathlib import Path

        import jsonschema

        import tap_boot

        schema = json.loads((Path(tap_boot.__file__).parent / "schemas" / "boot.schema.json").read_text())
        stamp = schema["properties"]["configurations"]["items"]["properties"]["stamp_dimensions"]
        jsonschema.validate({"team.env": "prod"}, stamp)
        for bad in ({"team.env": ""}, {"team.env": 1}, ["team.env"]):
            with pytest.raises(jsonschema.ValidationError):
                jsonschema.validate(bad, stamp)

    def test_the_record_schema_knows_both_fields(self):
        import json
        from pathlib import Path

        import tap_boot

        schema = json.loads((Path(tap_boot.__file__).parent / "schemas" / "boot.schema.json").read_text())
        properties = schema["properties"]["configurations"]["items"]["properties"]
        assert properties["reconcile_authority"]["type"] == "boolean"
        assert properties["reconcile_budget"] == properties["reconcile_budget"] | {"type": "integer", "minimum": 0}


class TestOfflinePreflight:
    def test_a_valid_entry_has_no_problems(self, emitters):
        assert _configuration_problems(_profile(_entry())) == []

    def test_an_unregistered_component_is_named(self, emitters):
        [problem] = _configuration_problems(_profile(_entry(f"{SCOPE}:nope")))
        assert "no emitter is registered" in problem

    def test_a_collector_key_named_as_an_emitter_is_refused(self, emitters):
        [problem] = _configuration_problems(_profile(_entry(component_type="collector")))
        assert "no collector is registered" in problem

    def test_a_not_configurable_component_is_refused(self, emitters):
        [problem] = _configuration_problems(_profile(_entry(FIXED)))
        assert "NOT_CONFIGURABLE" in problem

    def test_settings_failing_the_schema_name_the_field(self, emitters):
        problems = _configuration_problems(_profile(_entry(settings={"channel": "", "extra": 1})))
        assert problems and all("settings" in p for p in problems)

    def test_a_disabled_entry_is_not_checked(self, emitters):
        assert _configuration_problems(_profile(_entry(FIXED, enabled=False))) == []

    @pytest.mark.django_db
    def test_boot_aborts_before_any_write(self, emitters):
        from tap_cares.models import RunConfiguration

        with pytest.raises(BootError, match="NOT_CONFIGURABLE"):
            run_boot(_profile(_entry(FIXED)))
        assert not RunConfiguration.objects.filter(configurability="configurable").exists()


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-boot-2")
class TestApply:
    def test_an_entry_is_created_once_and_an_unchanged_boot_writes_nothing(self, emitters):
        from tap_cares.models import RunConfiguration

        entry = _entry(description="the demo send")
        run_boot(_profile(entry))
        config = RunConfiguration.objects.get(entity_id=uuid.UUID(entry.entity_id))
        assert (config.settings, config.seeded_by, config.configurability) == (
            {"channel": "alerts"},
            "boot_profile:cfgtest",
            "configurable",
        )
        revisions = config.history.count()
        run_boot(_profile(entry))
        assert RunConfiguration.objects.get(entity_id=config.entity_id).history.count() == revisions

    def test_a_changed_entry_writes_one_new_revision(self, emitters):
        from tap_cares.models import RunConfiguration

        entry = _entry()
        run_boot(_profile(entry))
        config = RunConfiguration.objects.get(entity_id=uuid.UUID(entry.entity_id))
        revisions = config.history.count()
        changed = _entry(entity_id=entry.entity_id, settings={"channel": "other"})
        run_boot(_profile(changed))
        config.refresh_from_db()
        assert config.settings == {"channel": "other"} and config.history.count() == revisions + 1

    def test_no_entry_arms(self, emitters):
        from tap_cares.models import RunConfiguration

        entry = _entry()
        run_boot(_profile(entry))
        config = RunConfiguration.objects.get(entity_id=uuid.UUID(entry.entity_id))
        assert not config.send_authority


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-seed-guard-6")
def test_entries_apply_before_the_live_preflight_and_a_step_fires_its_named_configuration(emitters, monkeypatch):
    """Owner ruling 2026-11-28 (cares-config Q16b): profile configurations land in the early step."""
    from tap_boot.profile import FireCollectorStep
    from tap_boot.tests.test_orchestrator import _TEST_COLLECTOR, _mode_aware_fire
    from tap_cares.models import RunConfiguration

    entry = _entry()
    fake_fire, _calls = _mode_aware_fire()
    seen: list[tuple[str, Any, bool]] = []

    def fire(*a: Any, **kw: Any) -> Any:
        exists = RunConfiguration.objects.filter(entity_id=uuid.UUID(entry.entity_id)).exists()
        seen.append((kw["run_mode"], kw.get("run_configuration"), exists))
        return fake_fire(*a, **kw)

    monkeypatch.setattr("tap_cares.services.fire_collector_and_await", fire)
    named = str(uuid.uuid7())
    profile = BootProfile(
        profile_id="cfgtest",
        version=1,
        description="test",
        on_failure="abort",
        steps=(FireCollectorStep(key=_TEST_COLLECTOR, enabled=True, configuration=named),),
        configurations=(entry,),
    )
    run_boot(profile)
    assert seen == [("self_test_only", named, True), ("full", named, True)]


@pytest.mark.spec("req-tap-cares-runconfig-credential-7")
def test_an_entry_secret_outside_its_components_scope_is_refused_in_preflight(emitters):
    """Owner ruling 2026-11-29 (cares-config Q31): refused offline, before any write, naming the entry."""
    secret = RequiredSecret(scope="elsewhere", key="token", kind="tap_cares_test_emitter_token", note="n")
    [problem] = _configuration_problems(_profile(_entry(secret="elsewhere:token"), required_secrets=(secret,)))
    assert "scope 'elsewhere'" in problem and "secret" in problem


@pytest.mark.spec("req-tap-cares-runconfig-credential-7")
def test_an_entry_secret_of_its_components_own_scope_passes_the_scope_rule(emitters):
    """The entry names its component by the same `scope:key` registry key the write path uses."""
    from tap_cares.registry import emitter_registry
    from tap_cares.run_configuration import check_declaration, secret_scope_problem

    entry = _entry(secret=f"{SCOPE}:token")
    assert entry.component == CONF and CONF.rsplit(":", 1)[0] == SCOPE
    assert secret_scope_problem(entry.component, entry.secret, check_declaration(emitter_registry.get(CONF))) == ""
    secret = RequiredSecret(scope=SCOPE, key="token", kind="tap_cares_test_emitter_token", note="n")
    problems = _configuration_problems(_profile(entry, required_secrets=(secret,)))
    assert not any("scope" in p for p in problems)  # only "not loaded" may remain: no envelope in this test
