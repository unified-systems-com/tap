"""The configuration service and the arming-write scope.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-model-4,
-validation-1/-2/-3, -capabilities-1, -emitter-arming-3).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tap_auth.errors import CapabilityDenied
from tap_cares.models import RunConfiguration, arming_write
from tap_cares.services import create_run_configuration, delete_run_configuration, update_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests import test_run_configuration_model as model_tests
from tap_cares.tests.fakes import RECONCILE_OFF
from tap_cares.tests.test_run_configuration_model import SCOPE, _errors, _operator, _seeded_fixed, _write
from tap_grid.caller_context import CallerContext
from tap_grid.service_types import WriteOperation

collectors = model_tests.collectors  # the shared fixture: three registered test collectors
CONF = f"{SCOPE}:conf"


def _make(**kw: Any) -> RunConfiguration:
    return create_run_configuration(**RECONCILE_OFF, component=CONF, name=kw.pop("name", "cfg"), settings={"regions": ["a"]}, **kw)


@pytest.mark.django_db
class TestService:
    def test_create_mints_a_uuid7_and_writes_the_edge(self, collectors):
        cfg = _make()
        assert cfg.entity_id.version == 7
        assert (cfg.schema_id, cfg.schema_version) == (model_tests.SCHEMA["$id"], 1)
        from tap_cares.run_configuration_consistency import component_of

        component = component_of(cfg)
        assert component is not None and component.registry_key == CONF

    def test_create_keeps_an_authors_id(self, collectors):
        given = uuid.uuid7()
        assert _make(entity_id=given).entity_id == given

    def test_invalid_settings_refused_by_field_and_nothing_written(self, collectors):
        before = RunConfiguration.objects.count()
        with pytest.raises(RunConfigurationRefused) as refused:
            create_run_configuration(**RECONCILE_OFF, component=CONF, name="bad", settings={"regions": []})
        assert any(field == "settings.regions" for field, _ in refused.value.errors)
        assert RunConfiguration.objects.count() == before

    def test_unknown_component_refused(self, collectors):
        with pytest.raises(RunConfigurationRefused, match="registry key"):
            create_run_configuration(**RECONCILE_OFF, component="nobody:nothing", name="x", settings={})

    def test_not_configurable_component_refused(self, collectors):
        with pytest.raises(RunConfigurationRefused):
            create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:fixed", name="x", settings={})

    def test_update_changes_only_named_fields(self, collectors):
        cfg = _make(description="keep")
        updated = update_run_configuration(cfg.entity_id, name="renamed", settings={"regions": ["b"]})
        assert (updated.name, updated.description, updated.settings) == ("renamed", "keep", {"regions": ["b"]})

    def test_update_of_a_not_configurable_configuration_refused(self, collectors):
        config_id = _seeded_fixed(collectors)
        with pytest.raises(RunConfigurationRefused, match="not-configurable-2"):
            update_run_configuration(config_id, name="mine now")

    def test_delete_tombstones(self, collectors):
        cfg = _make()
        delete_run_configuration(cfg.entity_id)
        assert not RunConfiguration.objects.filter(entity_id=cfg.entity_id).exists()
        assert RunConfiguration.all_objects.filter(entity_id=cfg.entity_id).exists()

    def test_without_configure_refused_before_any_write(self, collectors):
        user = _operator("grid.read", "grid.write")
        with pytest.raises(CapabilityDenied):
            create_run_configuration(
                **RECONCILE_OFF,
                component=CONF, name="x", settings={"regions": ["a"]}, caller_context=CallerContext(user=user)
            )


@pytest.mark.django_db
class TestArmingWrite:
    """req-tap-cares-runconfig-validation-3 and -emitter-arming-3."""

    def test_arming_field_refused_outside_the_scope(self, collectors):
        cfg = _make()
        result = _write([WriteOperation(verb="patch_node", target=cfg.entity_id, payload={"name": "x"})])
        assert result.success, _errors(result)
        stored = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        stored.armed_version = 3
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError, match="arm_emitter"):
            stored.validate()

    def test_arming_field_allowed_inside_the_scope(self, collectors):
        cfg = _make()
        stored = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        stored.armed_version = 3
        with arming_write(cfg.entity_id):
            stored.validate()

    def test_scope_closes(self, collectors):
        from tap_cares.models import _arming_write_allowed

        cid = uuid.uuid7()
        with arming_write(cid):
            assert _arming_write_allowed(cid)
        assert not _arming_write_allowed(cid)

    def test_the_scope_opens_only_the_configuration_it_names(self, collectors):
        """PR# 1401 - tap review: the arming scope cannot be borrowed to write another configuration."""
        from django.core.exceptions import ValidationError

        armed, other = _make(), _make()
        stored = RunConfiguration.objects.get(entity_id=other.entity_id)
        stored.armed_version = 3
        with arming_write(armed.entity_id), pytest.raises(ValidationError, match="written only by arm_emitter"):
            stored.validate()
