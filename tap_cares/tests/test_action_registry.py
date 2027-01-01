"""Action class declarations and registration.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-class, -node, -shape).
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap.pytest_harness import isolated_registry
from tap_cares import NO_SECRETS, NOT_CONFIGURABLE
from tap_cares.actions import ActionBase, ActionConfig
from tap_cares.exceptions import ActionNotFoundError
from tap_cares.registry import (
    _ACTION_NODE_METADATA,
    action_class_problems,
    action_registry,
    get_action,
    register_action,
)
from tap_cares.run_configuration import check_declaration
from tap_cares.tests.fakes import (
    ACTION_SCOPE,
    FAKE_EMITTER_ENVELOPE_KIND,
    ConfigurableAction,
    FakeActionDeclarations,
    FixedAction,
    OutboundAction,
)

SCOPE = ACTION_SCOPE  # the `actions` fixture (conftest) registers the fakes under it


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


class TestSelfTestForm:
    @pytest.mark.spec("req-tap-cares-action-class-1")
    @pytest.mark.parametrize(
        "not_a_classmethod", [None, 1, staticmethod(lambda config: None), lambda cls, config: None]
    )
    def test_a_self_test_that_is_not_a_classmethod_is_refused(self, not_a_classmethod: Any):
        """`self_test = None` is not an implementation, and it is not a declared absence either."""
        cls = type(
            "Odd",
            (ActionBase,),
            {
                "ACTION_VERSION": 1,
                "DEADLINE": timedelta(minutes=1),
                "RUN_CONFIGURATION": NOT_CONFIGURABLE,
                "SECRETS": NO_SECRETS,
                "OVERLAP_WITHIN_CONFIGURATION": False,
                "OVERLAP_ACROSS_CONFIGURATIONS": True,
                "self_test": not_a_classmethod,
                "act": lambda self, ctx: None,
            },
        )
        assert any("it must be a classmethod self_test(cls, config)" in p for p in action_class_problems(cls))


class TestRunnableShape:
    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_a_class_that_does_not_implement_act_is_refused(self):
        class NoAct(FakeActionDeclarations, ActionBase):
            ACTION_VERSION: ClassVar[int] = 1
            RUN_CONFIGURATION = NOT_CONFIGURABLE

        assert any("it is abstract (act is not implemented)" in p for p in action_class_problems(NoAct))
        with isolated_registry(action_registry), pytest.raises(ImproperlyConfigured):
            register_action("noact", NoAct, scope="action_tests_shape", name="NoAct", description="d")  # type: ignore[type-abstract]
        assert "action_tests_shape:noact" not in action_registry.keys()

    @pytest.mark.spec("req-tap-cares-action-class-1")
    @pytest.mark.parametrize("not_runnable", [None, 1, lambda self: None, lambda self, ctx, extra: None])
    def test_an_act_that_cannot_be_called_with_the_context_is_refused(self, not_runnable: Any):
        """Overriding `act` with a non-method makes the class concrete, not runnable."""
        cls = type(
            "Odd",
            (FakeActionDeclarations, ActionBase),
            {"ACTION_VERSION": 1, "RUN_CONFIGURATION": NOT_CONFIGURABLE, "act": not_runnable},
        )
        assert any("act(self, ctx)" in p for p in action_class_problems(cls))

    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_a_self_test_that_takes_no_config_is_refused(self):
        # Built with type(): the wrong signature is the thing under test, not an override to lint.
        cls = type(
            "NoConfig",
            (FakeActionDeclarations, ActionBase),
            {
                "ACTION_VERSION": 1,
                "RUN_CONFIGURATION": NOT_CONFIGURABLE,
                "self_test": classmethod(lambda cls: None),
                "act": lambda self, ctx: None,
            },
        )
        assert any("self_test(cls, config)" in p for p in action_class_problems(cls))


class TestAsyncHooksAreRefused:
    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_an_async_act_is_refused(self):
        async def act(self: Any, ctx: Any) -> None:
            return None

        cls = type(
            "AsyncAct",
            (FakeActionDeclarations, ActionBase),
            {"ACTION_VERSION": 1, "RUN_CONFIGURATION": NOT_CONFIGURABLE, "act": act},
        )
        assert any("act is async or a generator" in p for p in action_class_problems(cls))

    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_an_async_self_test_is_refused(self):
        async def self_test(cls: Any, config: Any) -> None:
            return None

        cls = type(
            "AsyncSelfTest",
            (FakeActionDeclarations, ActionBase),
            {
                "ACTION_VERSION": 1,
                "RUN_CONFIGURATION": NOT_CONFIGURABLE,
                "self_test": classmethod(self_test),
                "act": lambda self, ctx: None,
            },
        )
        assert any("self_test is async or a generator" in p for p in action_class_problems(cls))


class TestGeneratorHooksAreRefused:
    @pytest.mark.spec("req-tap-cares-action-class-1")
    def test_a_generator_act_is_refused(self):
        def act(self: Any, ctx: Any) -> Any:
            yield None

        cls = type(
            "GeneratorAct",
            (FakeActionDeclarations, ActionBase),
            {"ACTION_VERSION": 1, "RUN_CONFIGURATION": NOT_CONFIGURABLE, "act": act},
        )
        assert any("act is async or a generator" in p for p in action_class_problems(cls))


class TestAKeyAnActionHoldsIsRefusedToTheOtherKinds:
    """req-tap-cares-action-node-4 holds whichever kind registers first."""

    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_a_collector_cannot_take_a_key_an_action_holds(self, actions: None):
        from tap_cares.registry import collector_registry, register_collector
        from tap_cares.tests.fakes import ACTION_SCOPE, HappyCollector

        with isolated_registry(collector_registry), pytest.raises(ImproperlyConfigured) as raised:
            register_collector("conf", HappyCollector, scope=ACTION_SCOPE, name="n", description="d")
        assert "already registered as action" in str(raised.value)
        assert f"{ACTION_SCOPE}:conf" not in collector_registry.keys()

    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_an_emitter_cannot_take_a_key_an_action_holds(self, actions: None):
        from tap_cares.emitters import EmitterBase
        from tap_cares.registry import emitter_registry, register_emitter
        from tap_cares.tests.fakes import ACTION_SCOPE, FakeEmitterDeclarations

        class HappyEmitter(FakeEmitterDeclarations, EmitterBase):
            EMITTER_VERSION: ClassVar[int] = 1
            RUN_CONFIGURATION = NOT_CONFIGURABLE

            def emit(self, ctx: Any) -> None:
                return None

        with isolated_registry(emitter_registry), pytest.raises(ImproperlyConfigured) as raised:
            register_emitter("conf", HappyEmitter, scope=ACTION_SCOPE, name="n", description="d")
        assert "already registered as action" in str(raised.value)
        assert f"{ACTION_SCOPE}:conf" not in emitter_registry.keys()


class TestOneKeyOneComponent:
    @pytest.mark.spec("req-tap-cares-action-node-4")
    def test_an_action_cannot_take_a_key_a_collector_holds(self):
        from tap_cares.registry import collector_registry
        from tap_cares.tests.fakes import HappyCollector

        with isolated_registry(action_registry), isolated_registry(collector_registry):
            collector_registry.register("taken", HappyCollector, scope="action_tests_dup")
            with pytest.raises(ImproperlyConfigured) as raised:
                register_action("taken", FixedAction, scope="action_tests_dup", name="Dup", description="d")
        assert "already registered as collector" in str(raised.value)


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
            "stamp_dimensions",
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


@pytest.mark.spec("req-tap-cares-action-shape-3")
def test_the_authoring_guidance_states_the_convention_and_names_the_collector_and_the_emitter():
    """Both places an author reads: the base class's module docstring and the build-action skill."""
    from pathlib import Path

    from tap_cares.actions import base

    skill = Path(base.__file__).resolve().parents[1] / "skills" / "build-action" / "SKILL.md"
    for where, guidance in (("tap_cares/actions/base.py", base.__doc__ or ""), (str(skill), skill.read_text())):
        text = " ".join(guidance.split())
        assert "inward-facing by convention" in text, where
        assert "inputs are on the grid" in text, where
        assert "the first choice is a collector" in text, where
        assert "the first choice is an emitter" in text, where
    # Stated as a convention core does not enforce, not as a rule it does.
    assert "Core does not check" in " ".join((base.__doc__ or "").split())
    assert "Core does not check it" in skill.read_text()
