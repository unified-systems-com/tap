"""A run configuration's history count equals its version through every write path.

Its revision is pinned by `history_id` and version N is the Nth history row
(req-tap-cares-runconfig-model; req-grid-history-version-4, -5 and -6 in
tap_grid/specs/spec-grid-history.md). This writes run configurations through create, patch,
replace, tombstone and the GRIFT seed path (import, re-import unchanged, re-import changing only
the spine dimensions) and checks the count after each step.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tap_cares.models import RunConfiguration
from tap_cares.tests import test_run_configuration_model as model_tests
from tap_cares.tests.fakes import RECONCILE_OFF
from tap_cares.tests.test_run_configuration_model import SCOPE, _create, _errors, _write
from tap_grid.grift import grift_import
from tap_grid.history_invariant import history_drift
from tap_grid.seed_scope import plugin_seed_scope
from tap_grid.service_types import WriteOperation
from tap_grid.tests.test_grift import _batch_container, _minimal_doc

collectors = model_tests.collectors  # the shared fixture: three registered test collectors


def _no_drift(*ids: uuid.UUID) -> None:
    assert history_drift(RunConfiguration, ids) == []


def _seed_doc(config_id: str, dimensions: dict[str, str], edge_id: str | None = None) -> dict[str, Any]:
    node = {
        "entity": {
            "entity_id": config_id,
            "entity_type": "run_configuration",
            "name": "fixed",
            "dimensions": dimensions,
        },
        "node": {"name": "fixed", "configurability": "not_configurable", **RECONCILE_OFF, "settings": {}},
    }
    edge = {
        "entity": {"entity_id": edge_id or str(uuid.uuid7()), "entity_type": "edge", "dimensions": {}},
        "edge": {
            "edge_type": "CONFIGURES",
            "properties": {},
            "from_entity_id": config_id,
            "to_key": {"entity_type": "collector", "key": {"collector_registry": f"{SCOPE}:fixed"}},
        },
    }
    return _minimal_doc([_batch_container(str(uuid.uuid7()), nodes=[node], edges=[edge])])


@pytest.mark.django_db
class TestHistoryCountEqualsVersion:
    @pytest.mark.spec("req-grid-history-version-5")
    def test_service_paths(self, collectors):
        config_id, created = _create(collectors["conf"])
        assert created.success, _errors(created)
        _no_drift(config_id)
        steps = [
            WriteOperation(verb="patch_node", target=config_id, payload={"name": "renamed"}),
            WriteOperation(
                verb="replace_node",
                target=config_id,
                payload={
                    "name": "replaced",
                    "configurability": "configurable",
                    **RECONCILE_OFF,
                    "settings": {"regions": ["b"]},
                },
            ),
            WriteOperation(verb="patch_node", target=config_id, payload={"name": "replaced"}),  # unchanged
            WriteOperation(verb="delete_node", target=config_id),
        ]
        for op in steps:
            result = _write([op])
            assert result.success, f"{op.verb}: {_errors(result)}"
            _no_drift(config_id)
        assert RunConfiguration.all_objects.get(entity_id=config_id).entity.version == 4

    @pytest.mark.spec("req-grid-history-version-5")
    @pytest.mark.spec("req-grid-history-version-6")
    @pytest.mark.spec("req-tap-cares-runconfig-not-configurable-1")
    def test_grift_seed_paths(self, collectors):
        config_id, edge_id = str(uuid.uuid7()), str(uuid.uuid7())  # a seed's ids are fixed in its bundle
        dims = {"tap.cares": "run_configuration"}
        with plugin_seed_scope(SCOPE):
            first = grift_import(_seed_doc(config_id, dims, edge_id))
            assert first.success, first.errors
            _no_drift(uuid.UUID(config_id))
            again = grift_import(_seed_doc(config_id, dims, edge_id))
            assert again.success, again.errors
            _no_drift(uuid.UUID(config_id))
            spine_only = grift_import(_seed_doc(config_id, {**dims, "tap.graph": "web"}, edge_id))
            assert spine_only.success, spine_only.errors
            _no_drift(uuid.UUID(config_id))
        cfg = RunConfiguration.objects.get(entity_id=config_id)
        assert cfg.configurability == "not_configurable" and cfg.settings == {}
        assert cfg.entity.version == 2

    def test_seed_outside_its_plugin_is_refused(self, collectors):
        result = grift_import(_seed_doc(str(uuid.uuid7()), {"tap.cares": "run_configuration"}))
        assert not result.success
