"""Emitter registration, the Emitter node, and configurations of an emitter.

Spec: tap_cares/specs/spec-tap-cares-v0.md (req-tap-cares-v0-emitter-4, -7, -15, -20),
spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-edge, -credential-1, -seed-guard-5).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap.pytest_harness import isolated_registry
from tap_cares import NOT_CONFIGURABLE
from tap_cares.emitters import EmitterBase
from tap_cares.registry import (
    _EMITTER_NODE_METADATA,
    emitter_class_problems,
    emitter_registry,
    reconcile_emitter_nodes,
    register_emitter,
)
from tap_cares.run_configuration import check_declaration
from tap_cares.tests.fakes import EMITTER_CONFIG_SCHEMA, FAKE_EMITTER_ENVELOPE_KIND, FakeEmitterDeclarations

SCOPE = "emitter_tests"


class ConfigurableEmitter(FakeEmitterDeclarations, EmitterBase):
    EMITTER_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = EMITTER_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1

    def emit(self, ctx: Any) -> None:
        return None


class FixedEmitter(FakeEmitterDeclarations, EmitterBase):
    EMITTER_VERSION: ClassVar[int] = 2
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


def _bootloader() -> Any:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor

    return acting_as(get_builtin_actor(BOOTLOADER))


class TestRegistration:
    def test_a_complete_class_has_no_problems(self):
        assert emitter_class_problems(ConfigurableEmitter) == []
        assert emitter_class_problems(FixedEmitter) == []

    def test_version_must_be_in_the_own_body(self):
        class Inherits(ConfigurableEmitter):
            pass

        assert any("own body" in p for p in emitter_class_problems(Inherits))

    @pytest.mark.parametrize("bad", [0, -1, True, "1", 1.0])
    def test_version_must_be_a_positive_int(self, bad):
        cls = type("Bad", (ConfigurableEmitter,), {"EMITTER_VERSION": bad})
        assert any("EMITTER_VERSION" in p for p in emitter_class_problems(cls))

    @pytest.mark.parametrize("bad", [None, timedelta(0), timedelta(seconds=-1), 30])
    def test_deadline_is_mandatory_and_positive(self, bad):
        attrs: dict[str, Any] = {"EMITTER_VERSION": 1, "DEADLINE": bad}
        cls = type("Bad", (ConfigurableEmitter,), attrs)
        assert any("DEADLINE" in p for p in emitter_class_problems(cls))

    def test_secret_schema_must_load(self):
        cls = type("Bad", (ConfigurableEmitter,), {"EMITTER_VERSION": 1, "SECRET_SCHEMA": "tap_cares.tests:nope.json"})
        assert any("SECRET_SCHEMA" in p for p in emitter_class_problems(cls))

    def test_declaring_neither_configuration_choice_is_refused(self):
        class Neither(FakeEmitterDeclarations, EmitterBase):
            EMITTER_VERSION: ClassVar[int] = 1

            def emit(self, ctx: Any) -> None:
                return None

        assert any("declares neither" in p for p in emitter_class_problems(Neither))

    def test_a_self_test_or_its_declared_absence_is_required(self):
        """req-tap-cares-v0-emitter-27: the choice is stated, never inferred from absence."""
        silent = type("Silent", (ConfigurableEmitter,), {"EMITTER_VERSION": 1, "SELF_TEST": None})
        assert any("neither implements self_test" in p for p in emitter_class_problems(silent))

    def test_implementing_a_self_test_and_declaring_none_is_refused(self):
        def self_test(cls: Any, config: Any) -> Any:
            return None

        both = type("Both", (ConfigurableEmitter,), {"EMITTER_VERSION": 1, "self_test": classmethod(self_test)})
        assert any("choose one" in p for p in emitter_class_problems(both))

    def test_implementing_a_self_test_is_accepted(self):
        def self_test(cls: Any, config: Any) -> Any:
            return None

        checked = type(
            "Checked",
            (ConfigurableEmitter,),
            {"EMITTER_VERSION": 1, "SELF_TEST": None, "self_test": classmethod(self_test)},
        )
        assert emitter_class_problems(checked) == []

    def test_not_an_emitter(self):
        assert emitter_class_problems(int) == [f"{int!r} must be a subclass of EmitterBase"]

    def test_register_refuses_naming_every_problem(self):
        class Bad(EmitterBase):
            def emit(self, ctx: Any) -> None:
                return None

        with isolated_registry(emitter_registry), pytest.raises(ImproperlyConfigured) as refused:
            register_emitter("bad", Bad, scope=SCOPE, name="n", description="d")
        for word in ("EMITTER_VERSION", "DEADLINE", "SECRET_KIND", "SECRET_SCHEMA"):
            assert word in str(refused.value)
        assert "bad" not in emitter_registry.keys()

    def test_declared_kind_carries_its_schema(self):
        declaration = check_declaration(ConfigurableEmitter)
        assert list(declaration.secret_kinds) == [FAKE_EMITTER_ENVELOPE_KIND]
        schema = declaration.secret_kinds[FAKE_EMITTER_ENVELOPE_KIND]
        assert schema is not None and schema["required"] == ["token", "base_url"]


@pytest.mark.django_db
class TestReconcile:
    def test_creates_assigned_ids_then_converges(self, emitters):
        from tap_cares.models import Emitter

        with _bootloader():
            assert reconcile_emitter_nodes() == {"created": 2, "updated": 0, "unchanged": 0}
            first = {e.emitter_registry: e.entity_id for e in Emitter.objects.all()}  # type: ignore[attr-defined]
            assert reconcile_emitter_nodes() == {"created": 0, "updated": 0, "unchanged": 2}
        assert all(eid.version == 7 for eid in first.values())
        fixed = Emitter.objects.get(emitter_registry=f"{SCOPE}:fixed")
        assert (fixed.emitter_version, fixed.secret_kind, fixed.deadline_seconds) == (
            2,
            FAKE_EMITTER_ENVELOPE_KIND,
            300.0,
        )

    def test_drift_is_patched_identity_kept(self, emitters, monkeypatch):
        from tap_cares.models import Emitter

        with _bootloader():
            reconcile_emitter_nodes()
            before = Emitter.objects.get(emitter_registry=f"{SCOPE}:conf").entity_id
            monkeypatch.setattr(ConfigurableEmitter, "EMITTER_VERSION", 3)
            assert reconcile_emitter_nodes()["updated"] == 1
        row = Emitter.objects.get(emitter_registry=f"{SCOPE}:conf")
        assert (row.entity_id, row.emitter_version) == (before, 3)

    def test_needs_the_capability(self, emitters):
        from tap_auth.actors import acting_as
        from tap_auth.errors import CapabilityDenied
        from tap_cares.tests.test_run_configuration_model import _operator

        with acting_as(_operator("grid.write")), pytest.raises(CapabilityDenied):
            reconcile_emitter_nodes()


@pytest.mark.django_db
class TestConfigurationsOfAnEmitter:
    def test_configurable_emitter_takes_a_configuration(self, emitters):
        from tap_auth.actors import acting_as
        from tap_cares.run_configuration_consistency import component_of
        from tap_cares.services import create_run_configuration
        from tap_cares.tests.test_run_configuration_model import _operator

        with _bootloader():
            reconcile_emitter_nodes()
        with acting_as(_operator("cares.configure", "grid.write", "grid.read")):
            cfg = create_run_configuration(component=f"{SCOPE}:conf", name="c", settings={"channel": "x"})
        component = component_of(cfg)
        assert component is not None
        assert (component.entity_type, component.registry_key) == ("emitter", f"{SCOPE}:conf")
        assert (cfg.schema_id, cfg.schema_version) == (EMITTER_CONFIG_SCHEMA["$id"], 1)

    def test_settings_checked_against_the_emitters_schema(self, emitters):
        from tap_auth.actors import acting_as
        from tap_cares.services import create_run_configuration
        from tap_cares.services.run_configuration import RunConfigurationRefused
        from tap_cares.tests.test_run_configuration_model import _operator

        with _bootloader():
            reconcile_emitter_nodes()
        with acting_as(_operator("cares.configure", "grid.write", "grid.read")), pytest.raises(RunConfigurationRefused):
            create_run_configuration(component=f"{SCOPE}:conf", name="c", settings={})
