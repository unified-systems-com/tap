"""A boot profile's run configurations of an action (req-tap-cares-runconfig-action, -boot).

A `configurations` entry names its component with exactly one of `collector`, `emitter` or `action`;
an action's entry is validated offline against the action's declaration, before any grid write, and
applied like the others. Spec: tap_cares/specs/spec-tap-cares-run-configuration.md.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from tap.jsonfiles import JsonFileError, load_json_file
from tap.pytest_harness import isolated_registry
from tap_boot.orchestrator import BootError, _configuration_problems, _retained_key_problems, run_boot
from tap_boot.profile import _SCHEMA_PATH, BootProfile, BootProfileError, ProfileConfiguration, _parse
from tap_cares.registry import _ACTION_NODE_METADATA, action_registry, register_action
from tap_cares.tests.fakes import ACTION_SCOPE, ConfigurableAction, FixedAction

# Every record declares its identity (tap#1731); these tests are about other sections, so they take
# the development declaration.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}

CONF = f"{ACTION_SCOPE}:conf"
FIXED = f"{ACTION_SCOPE}:fixed"


@pytest.fixture
def actions() -> Iterator[None]:
    """A configurable and a not-configurable test action, in a registry of their own."""
    saved = dict(_ACTION_NODE_METADATA)
    with isolated_registry(action_registry):
        register_action("conf", ConfigurableAction, scope=ACTION_SCOPE, name="Configurable", description="d")
        register_action("fixed", FixedAction, scope=ACTION_SCOPE, name="Fixed", description="d")
        yield
    _ACTION_NODE_METADATA.clear()
    _ACTION_NODE_METADATA.update(saved)


def _entry(component: str = CONF, *, settings: dict[str, Any] | None = None, **kw: Any) -> ProfileConfiguration:
    return ProfileConfiguration(
        entity_id=kw.pop("entity_id", str(uuid.uuid7())),
        component_type=kw.pop("component_type", "action"),
        component=component,
        name=kw.pop("name", "demo"),
        settings={"greeting": "hello"} if settings is None else settings,
        enabled=kw.pop("enabled", True),
        **kw,
    )


def _profile(*entries: ProfileConfiguration) -> BootProfile:
    return BootProfile(
        profile_id="actiontest",
        version=1,
        description="test",
        on_failure="abort",
        steps=(),
        configurations=entries,
    )


def _raw(**component: str) -> dict[str, Any]:
    return {
        "entity_id": str(uuid.uuid7()),
        "name": "n",
        "settings": {"greeting": "hello"},
        "enabled": True,
        **component,
    }


def _load(tmp_path: Path, *entries: dict[str, Any]) -> dict[str, Any]:
    """The profile document as the loader reads it: validated against the shipped boot schema."""
    path = tmp_path / "actiontest.boot.json"
    path.write_text(json.dumps({"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "description": "test", "configurations": list(entries)}))
    return cast("dict[str, Any]", load_json_file(path, schema=_SCHEMA_PATH))


@pytest.mark.spec("req-tap-cares-runconfig-action-1")
class TestProfileParsing:
    def test_the_schema_accepts_an_entry_naming_an_action(self, tmp_path: Path):
        raw = _raw(action=CONF)
        [entry] = _parse("actiontest", _load(tmp_path, raw)).configurations
        assert (entry.entity_id, entry.component_type, entry.component) == (raw["entity_id"], "action", CONF)
        assert entry.label == f"configuration:{raw['entity_id']} (action {CONF})"

    def test_the_schema_still_accepts_a_collector_and_an_emitter_entry(self, tmp_path: Path):
        stated = {"reconcile_authority": False, "reconcile_budget": 0}
        data = _load(tmp_path, {**_raw(collector="a:b"), **stated}, _raw(emitter="c:d"))
        kinds = [(e.component_type, e.component) for e in _parse("actiontest", data).configurations]
        assert kinds == [("collector", "a:b"), ("emitter", "c:d")]

    @pytest.mark.parametrize(
        "component",
        [
            {"action": CONF, "collector": "a:b"},
            {"action": CONF, "emitter": "c:d"},
            {"collector": "a:b", "emitter": "c:d"},
            {"collector": "a:b", "emitter": "c:d", "action": CONF},
            {},
        ],
    )
    def test_the_schema_refuses_an_entry_naming_two_component_keys_or_none(
        self, tmp_path: Path, component: dict[str, str]
    ):
        with pytest.raises(JsonFileError):
            _load(tmp_path, _raw(**component))

    def test_the_parser_refuses_two_component_keys_rather_than_pick_one(self):
        data = {"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "configurations": [_raw(action=CONF, collector="a:b")]}
        with pytest.raises(BootProfileError, match="collector, action of collector, emitter, action"):
            _parse("actiontest", data)

    def test_the_parser_refuses_an_entry_naming_no_component(self):
        with pytest.raises(BootProfileError, match="names its component with none"):
            _parse("actiontest", {"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "configurations": [_raw()]})


@pytest.mark.spec("req-tap-cares-runconfig-action-1")
class TestOfflinePreflight:
    def test_a_valid_action_entry_has_no_problems(self, actions: None):
        assert _configuration_problems(_profile(_entry())) == []

    def test_an_unregistered_action_is_named(self, actions: None):
        [problem] = _configuration_problems(_profile(_entry(f"{ACTION_SCOPE}:nope")))
        assert "no action is registered" in problem

    def test_an_actions_key_named_as_a_collector_is_not_found_in_the_collector_registry(self, actions: None):
        [problem] = _configuration_problems(_profile(_entry(component_type="collector")))
        assert "no collector is registered" in problem

    def test_settings_failing_the_actions_schema_name_the_field(self, actions: None):
        problems = _configuration_problems(_profile(_entry(settings={"greeting": "", "extra": 1})))
        assert any("settings.greeting" in p for p in problems)
        assert problems and all("settings" in p for p in problems)

    def test_a_not_configurable_action_is_refused(self, actions: None):
        [problem] = _configuration_problems(_profile(_entry(FIXED, settings={})))
        assert "NOT_CONFIGURABLE" in problem

    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_a_key_two_kinds_hold_is_refused_offline(self, actions: None):
        """Preflight agrees with the apply step: neither picks one of two components sharing a key."""
        from tap_cares.registry import collector_registry
        from tap_cares.tests.fakes import HappyCollector

        with isolated_registry(collector_registry):
            collector_registry.register("conf", HappyCollector, scope=ACTION_SCOPE)
            [problem] = _configuration_problems(_profile(_entry()))
        assert "more than one kind" in problem and "collector, action" in problem

    @pytest.mark.django_db
    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_a_key_a_retained_row_of_another_kind_holds_is_refused_before_population(self, actions: None):
        """A collector node left on the grid shares the key of a now-registered action."""
        from types import SimpleNamespace

        from tap_cares.models import Action, Collector

        def held(model: Any, field: str) -> Any:
            real = model.objects.filter

            def lookup(*args: Any, **kwargs: Any) -> Any:
                return SimpleNamespace(exists=lambda: True) if kwargs.get(field) == CONF else real(*args, **kwargs)

            return lookup

        profile = _profile(_entry())
        assert _retained_key_problems(profile) == []  # nothing on the grid holds the key yet
        with pytest.MonkeyPatch.context() as patch:
            # First boot after the key changed kind: the collector's node is still there and the
            # action's has not been written. One row of another kind is enough.
            patch.setattr(Collector.objects, "filter", held(Collector, "collector_registry"))
            [problem] = _retained_key_problems(profile)
        assert "is named as a action and is held on the grid as collector" in problem
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Collector.objects, "filter", held(Collector, "collector_registry"))
            patch.setattr(Action.objects, "filter", held(Action, "action_registry"))
            [problem] = _retained_key_problems(profile)
        assert "held on the grid as collector" in problem
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Action.objects, "filter", held(Action, "action_registry"))
            assert _retained_key_problems(profile) == []  # its own kind's row is not a collision
        assert _configuration_problems(profile) == []  # the registries alone cannot see it

    @pytest.mark.django_db
    @pytest.mark.spec("req-tap-cares-receiver-amendments")
    def test_a_key_a_retained_receiver_row_holds_is_refused_before_population(self, actions: None):
        """A receiver node left on the grid shares the key of a now-registered action."""
        from types import SimpleNamespace

        from tap_cares.models import Receiver

        real = Receiver.objects.filter

        def lookup(*args: Any, **kwargs: Any) -> Any:
            return SimpleNamespace(exists=lambda: True) if kwargs.get("api_label") == CONF else real(*args, **kwargs)

        profile = _profile(_entry())
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Receiver.objects, "filter", lookup)
            [problem] = _retained_key_problems(profile)
        assert "is named as a action and is held on the grid as receiver" in problem

    def test_an_unknown_component_type_is_refused_not_read_as_an_emitter(self, actions: None):
        with pytest.raises(BootError, match="is not collector, emitter, action or receiver"):
            _configuration_problems(_profile(_entry(component_type="listener")))

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("entry", "needle"),
        [
            ({"component": f"{ACTION_SCOPE}:nope"}, "no action is registered"),
            ({"settings": {"greeting": ""}}, "settings.greeting"),
        ],
    )
    def test_boot_aborts_before_any_write(self, actions: None, entry: dict[str, Any], needle: str):
        from tap_cares.models import Action, RunConfiguration

        with pytest.raises(BootError, match=needle):
            run_boot(_profile(_entry(**entry)))
        assert not RunConfiguration.all_objects.exists()
        assert not Action.all_objects.filter(action_registry__startswith=f"{ACTION_SCOPE}:").exists()

    @pytest.mark.spec("req-tap-cares-runconfig-boot-1")
    def test_resolving_a_profile_with_a_configuration_entry_reads_no_database(self, actions: None):
        """No database mark: any query here raises. The resolve-only check and its guard run this way.

        The one check of an entry that reads the grid, the retained key, belongs to the real boot.
        """
        from tap_boot.orchestrator import _resolve_steps

        assert _resolve_steps(_profile(_entry()), lambda *_: None) == []

    @pytest.mark.django_db
    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_a_real_boot_refuses_a_retained_key_of_another_kind_before_population_writes(self, actions: None):
        from types import SimpleNamespace

        from tap_cares.models import Action, Collector, RunConfiguration

        real = Collector.objects.filter

        def held(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("collector_registry") == CONF:
                return SimpleNamespace(exists=lambda: True)
            return real(*args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Collector.objects, "filter", held)
            with pytest.raises(BootError, match="held on the grid as collector") as refused:
                run_boot(_profile(_entry()))
        assert "Aborting before any population step runs" in str(refused.value)
        assert not RunConfiguration.all_objects.exists()
        assert not Action.all_objects.filter(action_registry__startswith=f"{ACTION_SCOPE}:").exists()


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-action-1")
def test_a_boot_applies_an_action_entry_once(actions: None):
    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_consistency import component_of

    entry = _entry()
    run_boot(_profile(entry))
    config = RunConfiguration.objects.get(entity_id=uuid.UUID(entry.entity_id))
    assert (config.settings, config.seeded_by, config.configurability) == (
        {"greeting": "hello"},
        "boot_profile:actiontest",
        "configurable",
    )
    component = component_of(config)
    assert component is not None and (component.entity_type, component.registry_key) == ("action", CONF)
    assert not config.send_authority
    revisions = config.history.count()
    run_boot(_profile(entry))
    assert RunConfiguration.objects.get(entity_id=config.entity_id).history.count() == revisions


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-boot-2")
def test_the_gates_check_finds_an_entry_the_boot_left_out_or_left_different(actions: None):
    """What the cold-boot gate asks the grid after its boot: each stated configuration, as stated."""
    from tap_boot.management.commands.cold_boot_gate import missing_profile_configurations
    from tap_cares.services import update_run_configuration

    entry = _entry()
    profile = _profile(entry)
    [absent] = missing_profile_configurations(profile)
    assert entry.entity_id in absent and "no run configuration has this id" in absent
    run_boot(profile)
    assert missing_profile_configurations(profile) == []
    # The same id configuring another component, or holding other settings, is not the profile's.
    [other] = missing_profile_configurations(_profile(_entry(FIXED, settings={}, entity_id=entry.entity_id)))
    assert f"it configures {CONF}" in other
    update_run_configuration(uuid.UUID(entry.entity_id), settings={"greeting": "changed by hand"})
    [differs] = missing_profile_configurations(profile)
    assert "its settings are not the profile's" in differs
