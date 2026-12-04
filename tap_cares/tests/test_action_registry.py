"""Action class declarations and registration.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-class, -node, -shape).
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap.pytest_harness import isolated_registry
from tap_cares import NO_SECRETS, NOT_CONFIGURABLE
from tap_cares.actions import NO_SELF_TEST, ActionBase, ActionConfig
from tap_cares.exceptions import ActionNotFoundError
from tap_cares.registry import (
    _ACTION_NODE_METADATA,
    action_class_problems,
    action_registry,
    get_action,
    register_action,
)
from tap_cares.run_configuration import check_declaration
from tap_cares.tests.fakes import FAKE_EMITTER_ENVELOPE_KIND, FAKE_EMITTER_ENVELOPE_SCHEMA

SCOPE = "action_tests"

ACTION_CONFIG_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/fake_action_config.schema.json",
    "type": "object",
    "required": ["greeting"],
    "properties": {"greeting": {"type": "string", "minLength": 1, "title": "Greeting"}},
    "additionalProperties": False,
}


class FakeActionDeclarations:
    """What every test action declares; a subclass adds its version and run-configuration choice."""

    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class ConfigurableAction(FakeActionDeclarations, ActionBase):
    ACTION_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1

    def act(self, ctx: Any) -> None:
        return None


class FixedAction(FakeActionDeclarations, ActionBase):
    ACTION_VERSION: ClassVar[int] = 2
    RUN_CONFIGURATION = NOT_CONFIGURABLE

    def act(self, ctx: Any) -> None:
        return None


class OutboundAction(ActionBase):
    """Names a secret kind and would call out: core does not refuse it (req-tap-cares-action-shape-2)."""

    ACTION_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=1)
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SECRET_KINDS: ClassVar[dict[str, Any]] = {FAKE_EMITTER_ENVELOPE_KIND: FAKE_EMITTER_ENVELOPE_SCHEMA}
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def act(self, ctx: Any) -> None:
        import urllib.request  # noqa: F401 - an action may reach out; nothing in core inspects it

        return None


@pytest.fixture
def actions() -> Iterator[None]:
    saved = dict(_ACTION_NODE_METADATA)
    with isolated_registry(action_registry):
        register_action("conf", ConfigurableAction, scope=SCOPE, name="Configurable", description="d")
        register_action("fixed", FixedAction, scope=SCOPE, name="Fixed", description="d")
        yield
    _ACTION_NODE_METADATA.clear()
    _ACTION_NODE_METADATA.update(saved)


class TestDeclarations:
    def test_a_complete_class_has_no_problems(self):
        assert action_class_problems(ConfigurableAction) == []
        assert action_class_problems(FixedAction) == []

    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_every_missing_declaration_is_named_in_one_refusal(self):
        class Bare(ActionBase):
            def act(self, ctx: Any) -> None:
                return None

        joined = "; ".join(action_class_problems(Bare))
        for needle in (
            "ACTION_VERSION is not declared",
            "DEADLINE is None",
            "neither SECRET_KINDS nor SECRETS = NO_SECRETS",
            "neither implements self_test(cls, config) nor declares SELF_TEST = NO_SELF_TEST",
            "OVERLAP_WITHIN_CONFIGURATION is not declared",
            "OVERLAP_ACROSS_CONFIGURATIONS is not declared",
            "it declares neither",  # the run-configuration choice
        ):
            assert needle in joined, needle

    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_registration_refuses_and_names_the_key(self):
        class Bare(ActionBase):
            def act(self, ctx: Any) -> None:
                return None

        with isolated_registry(action_registry), pytest.raises(ImproperlyConfigured) as raised:
            register_action("bare", Bare, scope=SCOPE, name="Bare", description="d")
        assert f"register_action {SCOPE}:bare" in str(raised.value)
        assert "ACTION_VERSION is not declared" in str(raised.value)

    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_an_inherited_version_is_not_a_declaration(self):
        class Child(ConfigurableAction):
            pass

        assert "ACTION_VERSION is not declared in the class's own body" in action_class_problems(Child)

    @pytest.mark.spec("req-tap-cares-action-class-1")
    @pytest.mark.parametrize("bad", [0, -1, True, "1", 1.0])
    def test_a_version_that_is_not_a_positive_integer_is_refused(self, bad: Any):
        cls = type(
            "V",
            (FakeActionDeclarations, ActionBase),
            {"ACTION_VERSION": bad, "RUN_CONFIGURATION": NOT_CONFIGURABLE, "act": lambda self, ctx: None},
        )
        assert any("ACTION_VERSION is" in p for p in action_class_problems(cls))

    @pytest.mark.spec("req-tap-cares-action-class-2")
    def test_both_halves_of_the_secrets_choice_are_refused(self):
        class Both(FixedAction):
            ACTION_VERSION: ClassVar[int] = 1
            SECRET_KINDS: ClassVar[dict[str, Any]] = {FAKE_EMITTER_ENVELOPE_KIND: None}

        assert any("both a secret kind and SECRETS = NO_SECRETS" in p for p in action_class_problems(Both))

    @pytest.mark.spec("req-tap-cares-action-class-2")
    def test_both_halves_of_the_self_test_choice_are_refused(self):
        class Both(FixedAction):
            ACTION_VERSION: ClassVar[int] = 1

            @classmethod
            def self_test(cls, config: ActionConfig) -> Any:
                return None

        assert (
            "it implements self_test and also declares SELF_TEST = NO_SELF_TEST; choose one"
            in action_class_problems(Both)
        )

    @pytest.mark.spec("req-tap-cares-action-class-2")
    def test_a_secrets_value_other_than_the_constant_is_refused(self):
        class Wrong(FixedAction):
            ACTION_VERSION: ClassVar[int] = 1
            SECRETS: ClassVar[Any] = None

        assert any("its only value is tap_cares.NO_SECRETS" in p for p in action_class_problems(Wrong))

    def test_the_emitters_single_kind_declaration_is_refused_on_an_action(self):
        class EmitterShaped(FixedAction):
            ACTION_VERSION: ClassVar[int] = 1
            SECRET_KIND: ClassVar[str] = FAKE_EMITTER_ENVELOPE_KIND

        assert any("an action declares a SECRET_KINDS mapping" in p for p in action_class_problems(EmitterShaped))

    @pytest.mark.spec("req-tap-cares-action-shape-2")
    def test_an_action_that_names_a_secret_and_calls_out_is_not_refused(self):
        assert action_class_problems(OutboundAction) == []
        declaration = check_declaration(OutboundAction)
        assert set(declaration.secret_kinds) == {FAKE_EMITTER_ENVELOPE_KIND}
        assert isinstance(declaration.secret_kinds[FAKE_EMITTER_ENVELOPE_KIND], dict)  # loaded from its package path

    def test_no_secrets_declares_no_kind(self):
        assert check_declaration(FixedAction).secret_kinds == {}


class TestConfig:
    @pytest.mark.spec("req-tap-cares-action-class-4")
    def test_config_is_frozen_complete_and_hides_secret_data(self):
        config = ActionConfig(
            action_entity_id=uuid.uuid7(),
            action_job_entity_id=uuid.uuid7(),
            run_configuration_entity_id=uuid.uuid7(),
            run_configuration_history_id=7,
            run_configuration_version=3,
            settings={"greeting": "hello"},
            secret_ref="action_tests:key",
            secret_data={"token": "s3cr3t-value"},
        )
        assert {f.name for f in dataclasses.fields(config)} == {
            "action_entity_id",
            "action_job_entity_id",
            "run_configuration_entity_id",
            "run_configuration_history_id",
            "run_configuration_version",
            "settings",
            "secret_ref",
            "secret_data",
        }
        with pytest.raises(dataclasses.FrozenInstanceError):
            config.secret_ref = "other"  # type: ignore[misc]
        assert "s3cr3t-value" not in repr(config)
        assert "secret_data" not in repr(config)


class TestRegistry:
    @pytest.mark.spec("req-tap-cares-action-node-1")
    def test_registration_records_the_class_and_its_display_metadata(self, actions: None):
        assert get_action(f"{SCOPE}:conf") is ConfigurableAction
        assert get_action(f"{SCOPE}:fixed") is FixedAction
        assert _ACTION_NODE_METADATA[f"{SCOPE}:conf"] == {"name": "Configurable", "description": "d"}

    def test_a_class_may_be_registered_under_several_keys(self, actions: None):
        register_action("again", FixedAction, scope=SCOPE, name="Again", description="d")
        assert get_action(f"{SCOPE}:again") is FixedAction

    def test_an_unknown_key_names_what_is_registered(self, actions: None):
        with pytest.raises(ActionNotFoundError) as raised:
            get_action(f"{SCOPE}:missing")
        assert f"{SCOPE}:conf" in str(raised.value)
