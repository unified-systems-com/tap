"""A plugin's not-configurable run configuration arrives through its own seed.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md, req-tap-cares-runconfig-not-configurable-1
and -2. The validation_sample fixture plugin ships one, for its no-op sample collector.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

BUNDLE = "run_configuration"


def _installed() -> bool:
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    try:
        resolve_tap_plugin("validation_sample")
    except PluginNotFound:
        return False
    return True


# Installed in the core_ci lane (boot/core_ci.boot.json), like the contract suite's fixtures.
pytestmark = pytest.mark.skipif(not _installed(), reason="validation_sample fixture plugin is not installed")


def _seed() -> tuple[Any, list[Any]]:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.registry import reconcile_collector_nodes
    from tap_plugins.seeding import resolve_tap_plugin, seed_plugin

    actor = get_builtin_actor(BOOTLOADER)
    plugin = resolve_tap_plugin("validation_sample")
    with acting_as(actor):
        reconcile_collector_nodes()
        outcomes = seed_plugin(plugin, actor=actor, bundle_name=BUNDLE)
    return plugin, outcomes


def _config_id(plugin: Any) -> uuid.UUID:
    [bundle] = [b for b in plugin.manifest.grift if b.name == BUNDLE]
    document = json.loads((plugin.manifest.plugin_root / bundle.path).read_text(encoding="utf-8"))
    [node] = document["batches"][0]["nodes"]
    return uuid.UUID(node["entity"]["entity_id"])


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-not-configurable-1")
def test_the_seed_lands_one_not_configurable_configuration() -> None:
    from tap_cares.models import Collector, RunConfiguration
    from tap_cares.run_configuration_consistency import component_of

    plugin, outcomes = _seed()
    assert [o.ok for o in outcomes] == [True], [o.read_error or o.result.errors for o in outcomes]
    cfg = RunConfiguration.objects.get(entity_id=_config_id(plugin))
    assert (cfg.configurability, cfg.settings, cfg.seeded_by) == ("not_configurable", {}, "plugin:validation_sample")
    component = component_of(cfg)
    assert component is not None
    assert component.entity_id == Collector.objects.get(collector_registry="validation_sample:sample").entity_id

    _, again = _seed()
    assert [o.ok for o in again] == [True]
    assert RunConfiguration.objects.get(entity_id=cfg.entity_id).entity.version == cfg.entity.version


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-not-configurable-2")
def test_the_same_bundle_imported_outside_its_plugins_seed_is_refused() -> None:
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.registry import reconcile_collector_nodes
    from tap_grid.grift import grift_import
    from tap_plugins.seeding import resolve_tap_plugin

    plugin = resolve_tap_plugin("validation_sample")
    [bundle] = [b for b in plugin.manifest.grift if b.name == BUNDLE]
    document = json.loads((plugin.manifest.plugin_root / bundle.path).read_text(encoding="utf-8"))
    actor = get_builtin_actor(BOOTLOADER)
    with acting_as(actor):
        reconcile_collector_nodes()
        result = grift_import(document, actor=actor)
    assert not result.success
    assert "not-configurable-2" in " ".join(e.message for e in result.errors), result.errors
