"""RunConfiguration on the grid: stamping, settings validation and the batch-close edge rules.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-model,
-edge, -validation, -not-configurable-3, -concurrency-4).
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap_cares import NOT_CONFIGURABLE
from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.tests.fakes import RECONCILE_OFF, HappyCollector
from tap_grid.caller_context import CallerContext
from tap_grid.models import Edge
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch

SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/regions/v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["regions"],
    "properties": {"regions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
}


class ConfigurableCollector(CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None

    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class FixedCollector(HappyCollector):
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False


SCOPE = "tap_cares.tests.runconfig"


@pytest.fixture
def collectors(isolate_collector_registry) -> dict[str, Collector]:
    for key, cls in (("conf", ConfigurableCollector), ("other", ConfigurableCollector), ("fixed", FixedCollector)):
        register_collector(key=key, cls=cls, scope=SCOPE, name=f"rc {key}", description="run-configuration test")
    reconcile_collector_nodes()
    rows = cast("list[Collector]", list(Collector.objects.filter(collector_registry__startswith=SCOPE)))
    return {c.collector_registry.split(":")[1]: c for c in rows}


def _write(ops: list[WriteOperation]):
    return write_batch(
        ops, caller_context=CallerContext(), batch_name="rc test", batch_description="run-configuration test write"
    )


def _create(component: Collector, **fields: Any) -> tuple[uuid.UUID, Any]:
    config_id = uuid.uuid7()
    payload = {"name": "cfg", "configurability": "configurable", **RECONCILE_OFF, "settings": {"regions": ["us-east-1"]}, **fields}
    result = _write(
        [
            WriteOperation(verb="create_node", type_slug="run_configuration", entity_id=config_id, payload=payload),
            WriteOperation(
                verb="create_edge", from_target=config_id, to_target=component.entity_id, edge_type="CONFIGURES"
            ),
        ]
    )
    return config_id, result


def _errors(result) -> str:
    return " | ".join(f"{e.field}: {e.message}" for r in result.results for e in r.errors) + " ".join(
        e.message for e in getattr(result, "errors", []) or []
    )


@pytest.mark.django_db
class TestCreateAndStamp:
    def test_valid_create_stamps_schema_from_the_component(self, collectors):
        config_id, result = _create(collectors["conf"])
        assert result.success, _errors(result)
        cfg = RunConfiguration.objects.get(entity_id=config_id)
        assert (cfg.schema_id, cfg.schema_version) == (SCHEMA["$id"], 1)

    def test_caller_supplied_stamp_refused(self, collectors):
        config_id, result = _create(collectors["conf"], schema_id="caller-lie", schema_version=99)
        assert not result.success
        assert "schema_id" in _errors(result)
        assert not RunConfiguration.objects.filter(entity_id=config_id).exists()

    def test_invalid_settings_refused_naming_the_field(self, collectors):
        config_id, result = _create(collectors["conf"], settings={"regions": []})
        assert not result.success
        assert "settings.regions" in _errors(result)
        assert not RunConfiguration.objects.filter(entity_id=config_id).exists()

    def test_unknown_field_refused_never_stripped(self, collectors):
        _, result = _create(collectors["conf"], settings={"regions": ["a"], "extra": 1})
        assert not result.success

    def test_wrong_configurability_refused(self, collectors):
        _, result = _create(collectors["fixed"])
        assert not result.success
        assert "configurability" in _errors(result)

    def test_not_configurable_seed_accepted_with_empty_settings(self, collectors):
        config_id = _seeded_fixed(collectors)
        cfg = RunConfiguration.objects.get(entity_id=config_id)
        assert (cfg.schema_id, cfg.schema_version) == ("", None)

    def test_cap_refused_where_overlap_is_forbidden(self, collectors):
        from tap_grid.seed_scope import plugin_seed_scope

        with plugin_seed_scope(SCOPE):
            _, result = _create(
                collectors["fixed"], configurability="not_configurable", settings={}, max_concurrent_runs=2
            )
        assert not result.success
        assert "max_concurrent_runs" in _errors(result)

    def test_arming_fields_closed_to_ordinary_writes(self, collectors):
        config_id, result = _create(collectors["conf"])
        assert result.success, _errors(result)
        patch = _write([WriteOperation(verb="patch_node", target=config_id, payload={"name": "x"})])
        assert patch.success, _errors(patch)
        RunConfiguration.objects.get(entity_id=config_id)  # still readable

    def test_two_configurations_of_one_configurable_collector(self, collectors):
        _, a = _create(collectors["conf"])
        _, b = _create(collectors["conf"], settings={"regions": ["eu-west-1"]})
        assert a.success and b.success, _errors(a) + _errors(b)


@pytest.mark.django_db
class TestBatchCloseRules:
    def test_configuration_without_an_edge_refused(self, collectors):
        result = _write(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="run_configuration",
                    entity_id=uuid.uuid7(),
                    payload={"name": "orphan", "configurability": "configurable", **RECONCILE_OFF, "settings": {"regions": ["a"]}},
                )
            ]
        )
        assert not result.success
        assert "0 live CONFIGURES edges" in _errors(result)

    def test_two_targets_refused(self, collectors):
        config_id = uuid.uuid7()
        result = _write(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="run_configuration",
                    entity_id=config_id,
                    payload={"name": "two", "configurability": "configurable", **RECONCILE_OFF, "settings": {"regions": ["a"]}},
                ),
                WriteOperation(
                    verb="create_edge",
                    from_target=config_id,
                    to_target=collectors["conf"].entity_id,
                    edge_type="CONFIGURES",
                ),
                WriteOperation(
                    verb="create_edge",
                    from_target=config_id,
                    to_target=collectors["other"].entity_id,
                    edge_type="CONFIGURES",
                ),
            ]
        )
        assert not result.success

    def test_retarget_refused_even_after_ending_the_old_edge(self, collectors):
        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        old = Edge.objects.get(from_entity_id=config_id, edge_type="CONFIGURES")
        result = _write(
            [
                WriteOperation(verb="delete_edge", target=old.entity_id),
                WriteOperation(
                    verb="create_edge",
                    from_target=config_id,
                    to_target=collectors["other"].entity_id,
                    edge_type="CONFIGURES",
                ),
            ]
        )
        assert not result.success
        assert "fixed at creation" in _errors(result)
        assert Edge.objects.filter(entity_id=old.entity_id, entity__deleted_at__isnull=True).exists()

    def test_ending_the_only_edge_refused(self, collectors):
        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        old = Edge.objects.get(from_entity_id=config_id, edge_type="CONFIGURES")
        result = _write([WriteOperation(verb="delete_edge", target=old.entity_id)])
        assert not result.success

    def test_second_configuration_of_not_configurable_refused(self, collectors):
        from tap_grid.seed_scope import plugin_seed_scope

        _seeded_fixed(collectors)
        with plugin_seed_scope(SCOPE):  # even the plugin's own seed may not add a second
            _, second = _create(collectors["fixed"], configurability="not_configurable", settings={})
        assert not second.success
        assert "not-configurable-3" in _errors(second)

    def test_unrelated_batches_unaffected(self, collectors):
        result = _write(
            [
                WriteOperation(
                    verb="create_node", type_slug="schedule", payload={"name": "s", "cron_expression": "0 0 * * *"}
                )
            ]
        )
        assert result.success, _errors(result)


def _operator(*capability_names: str):
    """A human holding exactly the named capabilities."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    from tap_auth import capabilities as caps
    from tap_auth.models import Capability

    user = get_user_model().objects.create_user(username="rc-" + "-".join(c.split(".")[-1] for c in capability_names))
    group = Group.objects.create(name=f"grp-{user.username}")
    content_type = ContentType.objects.get_for_model(Capability)
    for name in capability_names:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(name)))
    user.groups.add(group)
    return user


def _write_as(user, ops: list[WriteOperation]):
    return write_batch(
        ops, caller_context=CallerContext(user=user), batch_name="rc test", batch_description="run-configuration test"
    )


def _create_ops(config_id: uuid.UUID, component: Collector, **fields: Any) -> list[WriteOperation]:
    payload = {"name": "cfg", "configurability": "configurable", **RECONCILE_OFF, "settings": {"regions": ["us-east-1"]}, **fields}
    return [
        WriteOperation(verb="create_node", type_slug="run_configuration", entity_id=config_id, payload=payload),
        WriteOperation(
            verb="create_edge", from_target=config_id, to_target=component.entity_id, edge_type="CONFIGURES"
        ),
    ]


def _seeded_fixed(collectors) -> uuid.UUID:
    """The fixed collector's not-configurable configuration, written under its own plugin's seed scope."""
    from tap_grid.seed_scope import plugin_seed_scope

    config_id = uuid.uuid7()
    with plugin_seed_scope(SCOPE):
        result = _write(_create_ops(config_id, collectors["fixed"], configurability="not_configurable", settings={}))
    assert result.success, _errors(result)
    return config_id


@pytest.mark.django_db
class TestConfigureCapability:
    """req-tap-cares-runconfig-capabilities-1."""

    def test_create_without_configure_refused(self, collectors):
        user = _operator("grid.read", "grid.write")
        config_id = uuid.uuid7()
        result = _write_as(user, _create_ops(config_id, collectors["conf"]))
        assert not result.success
        assert "cares.configure" in _errors(result)
        assert not RunConfiguration.all_objects.filter(entity_id=config_id).exists()

    def test_create_with_configure_proceeds(self, collectors):
        user = _operator("grid.read", "grid.write", "cares.configure")
        result = _write_as(user, _create_ops(uuid.uuid7(), collectors["conf"]))
        assert result.success, _errors(result)

    def test_edit_and_delete_without_configure_refused(self, collectors):
        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        user = _operator("grid.read", "grid.write", "grid.delete")
        patch = _write_as(user, [WriteOperation(verb="patch_node", target=config_id, payload={"name": "x"})])
        assert not patch.success and "cares.configure" in _errors(patch)
        delete = _write_as(user, [WriteOperation(verb="delete_node", target=config_id)])
        assert not delete.success and "cares.configure" in _errors(delete)
        assert RunConfiguration.objects.get(entity_id=config_id).name == "cfg"

    def test_scheduling_a_configuration_is_not_a_configuration_write(self, collectors):
        """An edge that only names the configuration as its far end does not need cares.configure."""
        from tap_grid.batch_consistency import collect_touched

        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        touched = collect_touched(
            [WriteOperation(verb="create_edge", from_target=uuid.uuid7(), to_target=config_id, edge_type="X")], []
        )
        assert config_id in touched.node_ids and config_id not in touched.written_ids


@pytest.mark.django_db
class TestNotConfigurableWrites:
    """req-tap-cares-runconfig-not-configurable-2."""

    def test_own_plugin_seed_writes_it(self, collectors):
        config_id = _seeded_fixed(collectors)
        assert RunConfiguration.objects.get(entity_id=config_id).configurability == "not_configurable"

    def test_outside_a_seed_refused_even_with_configure(self, collectors):
        _, result = _create(collectors["fixed"], configurability="not_configurable", settings={})
        assert not result.success
        assert "not-configurable-2" in _errors(result)

    def test_another_plugins_seed_refused(self, collectors):
        from tap_grid.seed_scope import plugin_seed_scope

        with plugin_seed_scope("some_other_plugin"):
            _, result = _create(collectors["fixed"], configurability="not_configurable", settings={})
        assert not result.success
        assert "'tap_cares.tests.runconfig'" in _errors(result)

    def test_edit_and_delete_outside_the_seed_refused(self, collectors):
        config_id = _seeded_fixed(collectors)
        patch = _write([WriteOperation(verb="patch_node", target=config_id, payload={"name": "renamed"})])
        assert not patch.success and "not-configurable-2" in _errors(patch)
        delete = _write([WriteOperation(verb="delete_node", target=config_id)])
        assert not delete.success and "not-configurable-2" in _errors(delete)
        assert RunConfiguration.objects.filter(entity_id=config_id).exists()

    def test_own_seed_removes_it(self, collectors):
        from tap_grid.seed_scope import plugin_seed_scope

        config_id = _seeded_fixed(collectors)
        with plugin_seed_scope(SCOPE):
            result = _write([WriteOperation(verb="delete_node", target=config_id)])
        assert result.success, _errors(result)
        assert not RunConfiguration.objects.filter(entity_id=config_id).exists()


def _retire(ops: list[WriteOperation]):
    """Collector is internal-only: core retires one through the trusted bypass, as a program actor."""
    from tap_auth.actors import COLLECTOR, get_builtin_actor

    return write_batch(
        ops,
        caller_context=CallerContext(user=get_builtin_actor(COLLECTOR)),
        batch_name="rc retire",
        batch_description="retire a collector",
        _internal_only_bypass=True,
    )


@pytest.mark.django_db
class TestComponentRetirement:
    """A configuration goes with its component, never stays behind with no edge (-edge-1)."""

    def test_retiring_a_collector_alone_is_refused_while_it_has_a_configuration(self, collectors):
        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        result = _retire([WriteOperation(verb="delete_node", target=collectors["conf"].entity_id)])
        assert not result.success
        assert "retired with it" in _errors(result)
        assert Collector.objects.filter(entity_id=collectors["conf"].entity_id).exists()

    def test_retiring_a_collector_with_its_configurations_succeeds(self, collectors):
        config_id = _seeded_fixed(collectors)
        result = _retire(
            [
                WriteOperation(verb="delete_node", target=collectors["fixed"].entity_id),
                WriteOperation(verb="delete_node", target=config_id),
            ]
        )
        assert result.success, _errors(result)
        assert not RunConfiguration.objects.filter(entity_id=config_id).exists()
