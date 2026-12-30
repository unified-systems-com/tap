"""The configuration seed check (req-tap-cares-runconfig-seed-guard-1, -2, -5)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tap_cares.registry import register_collector
from tap_cares.seed_guard import seed_problems
from tap_cares.tests.fakes import HappyCollector

SLUG = "seedguard"
KEY = f"{SLUG}:fixed"


def _plugin(tmp_path: Path, *, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> Any:
    doc = {"metadata": {}, "_reserved": {}, "batches": [{"nodes": nodes, "edges": edges}]}
    (tmp_path / "seed.grift.json").write_text(json.dumps(doc))
    manifest = SimpleNamespace(
        slug=SLUG, plugin_root=tmp_path, grift=[SimpleNamespace(name="seed", path="seed.grift.json")]
    )
    return SimpleNamespace(manifest=manifest)


def _config(
    config_id: str, configurability: str = "not_configurable", *, reconcile: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A seeded configuration node. It states the two reconcile fields a collector's must, unless told otherwise."""
    stated = {"reconcile_authority": False, "reconcile_budget": 0} if reconcile is None else reconcile
    return {
        "entity": {"entity_id": config_id, "entity_type": "run_configuration"},
        "node": {"configurability": configurability, **stated},
    }


def _configures(config_id: str, **endpoint: Any) -> dict[str, Any]:
    endpoint = endpoint or {"to_key": {"entity_type": "collector", "key": {"collector_registry": KEY}}}
    return {"edge": {"edge_type": "CONFIGURES", "from_entity_id": config_id, **endpoint}}


def _schedule(target: str) -> dict[str, Any]:
    return {"edge": {"edge_type": "SCHEDULED_TARGET", "from_entity_id": str(uuid.uuid7()), "to_entity_id": target}}


@pytest.fixture
def fixed(isolate_collector_registry) -> None:
    register_collector(key="fixed", cls=HappyCollector, scope=SLUG, name="sg", description="seed guard")


class TestSeedGuard:
    def test_one_seed_by_natural_key_and_a_schedule_on_it_pass(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(cid)], edges=[_configures(cid), _schedule(cid)])
        assert seed_problems([plugin]) == []

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-2")
    def test_a_not_configurable_collector_without_its_seed_fails(self, fixed, tmp_path):
        [problem] = seed_problems([_plugin(tmp_path, nodes=[], edges=[])])
        assert KEY in problem and "exactly one" in problem

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-2")
    def test_two_seeds_fail(self, fixed, tmp_path):
        a, b = str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(a), _config(b)], edges=[_configures(a), _configures(b)])
        assert any("seed 2" in p for p in seed_problems([plugin]))

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-5")
    def test_a_seed_naming_its_collector_by_id_fails(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(cid)], edges=[_configures(cid, to_entity_id=str(uuid.uuid4()))])
        assert any("natural key" in p for p in seed_problems([plugin]))

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-1")
    def test_a_schedule_on_something_unseeded_fails(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(cid)], edges=[_configures(cid), _schedule(str(uuid.uuid7()))])
        assert any("seed-guard-1" in p for p in seed_problems([plugin]))

    def test_a_profile_entry_is_a_valid_schedule_target(self, fixed, tmp_path):
        cid, entry = str(uuid.uuid7()), str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(cid)], edges=[_configures(cid), _schedule(entry)])
        assert seed_problems([plugin], profile_configurations=[entry]) == []


def _two_bundle_plugin(tmp_path: Path, cid: str) -> Any:
    """A plugin whose configuration and schedule are separate bundles, as the real plugins ship them."""
    for name, doc in (
        ("run_configuration", {"nodes": [_config(cid)], "edges": [_configures(cid)]}),
        ("schedule", {"nodes": [], "edges": [_schedule(cid)]}),
    ):
        (tmp_path / f"{name}.grift.json").write_text(json.dumps({"metadata": {}, "_reserved": {}, "batches": [doc]}))
    grift = [SimpleNamespace(name=n, path=f"{n}.grift.json") for n in ("run_configuration", "schedule")]
    return SimpleNamespace(manifest=SimpleNamespace(slug=SLUG, plugin_root=tmp_path, grift=grift))


class TestWhatAProfileSeeds:
    """Boot judges what its profile seeds (req-tap-cares-runconfig-seed-guard-3)."""

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-2")
    def test_a_plugin_seeded_by_two_steps_is_read_once(self, fixed, tmp_path):
        plugin = _two_bundle_plugin(tmp_path, str(uuid.uuid7()))
        assert seed_problems([plugin, plugin]) == []

    def test_both_bundles_named_pass(self, fixed, tmp_path):
        plugin = _two_bundle_plugin(tmp_path, str(uuid.uuid7()))
        assert seed_problems([plugin], bundles={SLUG: {"run_configuration", "schedule"}}) == []

    @pytest.mark.spec("req-tap-cares-runconfig-seed-guard-1")
    def test_a_schedule_seeded_without_its_configuration_fails(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        problems = seed_problems([_two_bundle_plugin(tmp_path, cid)], bundles={SLUG: {"schedule"}})
        assert any(cid in p and "seed-guard-1" in p for p in problems)
        assert any(KEY in p and "exactly one" in p for p in problems)

    def test_a_slug_mapped_to_none_reads_every_bundle(self, fixed, tmp_path):
        plugin = _two_bundle_plugin(tmp_path, str(uuid.uuid7()))
        assert seed_problems([plugin], bundles={SLUG: None}) == []


@pytest.mark.spec("req-tap-cares-runconfig-seed-guard-1")
def test_a_bundle_schedule_on_an_emitter_configuration_fails(tmp_path):
    """PR# 1401 - tap review: no plugin bundle schedules an emitter, so an install never schedules a send."""
    emitter_key = f"{SLUG}:sender"
    cid = str(uuid.uuid7())
    endpoint = {"to_key": {"entity_type": "emitter", "key": {"emitter_registry": emitter_key}}}
    plugin = _plugin(
        tmp_path, nodes=[_config(cid, reconcile={})], edges=[_configures(cid, **endpoint), _schedule(cid)]
    )
    problems = seed_problems([plugin], registered=[emitter_key])
    assert any("emitter's run configuration" in p and cid in p for p in problems)


@pytest.mark.spec("req-tap-cares-runconfig-seed-guard-2")
def test_a_route_is_judged_for_its_own_plugin_when_its_label_is_not_the_slug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1807 review round 3: a route is owned by the plugin whose app mounts it, not by a label that
    happens to equal a slug. A configurable route's settings are an operator's, so a seed is refused."""
    from tap_cares.receivers import nodes

    label = "sgroute"  # deliberately not SLUG

    class _Settings:
        CONFIG_SCHEMA = {
            "$id": "https://tap.example/tap_cares/tests/sgroute.schema.json",
            "type": "object",
            "properties": {},
        }
        CONFIG_SCHEMA_VERSION = 1

    cid = str(uuid.uuid7())
    endpoint = {"to_key": {"entity_type": "receiver", "key": {"api_label": label}}}
    plugin = _plugin(tmp_path, nodes=[_config(cid, "configurable")], edges=[_configures(cid, **endpoint)])
    plugin.label = label  # the app's label, which mounts /api/sgroute/; its manifest slug is SLUG
    plugin.api_route_settings = lambda: _Settings
    monkeypatch.setattr(nodes, "switched_mounts", lambda: [SimpleNamespace(label=label, app_config=plugin)])
    problems = seed_problems([plugin])
    assert any(label in p and "is configurable" in p for p in problems), problems


class TestReconcileFields:
    """req-tap-cares-runconfig-reconcile-6, -8: a seed states both on a collector's configuration, and neither elsewhere."""

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-6")
    @pytest.mark.parametrize("missing", ["reconcile_authority", "reconcile_budget"])
    def test_a_collectors_seed_without_either_field_is_refused(self, fixed, tmp_path, missing):
        cid = str(uuid.uuid7())
        stated = {"reconcile_authority": False, "reconcile_budget": 0}
        del stated[missing]
        plugin = _plugin(tmp_path, nodes=[_config(cid, reconcile=stated)], edges=[_configures(cid)])
        [problem] = seed_problems([plugin])
        assert f"does not state {missing}" in problem and KEY in problem and "seed $.batches[0].nodes[0]" in problem

    def test_a_collectors_seed_with_neither_names_both(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        plugin = _plugin(tmp_path, nodes=[_config(cid, reconcile={})], edges=[_configures(cid)])
        problems = seed_problems([plugin])
        assert len(problems) == 2
        assert any("reconcile_authority" in p for p in problems) and any("reconcile_budget" in p for p in problems)

    def test_a_null_is_not_a_statement(self, fixed, tmp_path):
        cid = str(uuid.uuid7())
        stated = {"reconcile_authority": None, "reconcile_budget": 0}
        plugin = _plugin(tmp_path, nodes=[_config(cid, reconcile=stated)], edges=[_configures(cid)])
        [problem] = seed_problems([plugin])
        assert "does not state reconcile_authority" in problem

    @pytest.mark.spec("req-tap-cares-runconfig-reconcile-8")
    @pytest.mark.parametrize(
        ("kind", "field", "article"), [("emitter", "emitter_registry", "an"), ("action", "action_registry", "an")]
    )
    def test_a_seed_of_another_kind_that_states_one_is_refused_naming_the_kind(
        self, fixed, tmp_path, kind, field, article
    ):
        cid = str(uuid.uuid7())
        endpoint = {"to_key": {"entity_type": kind, "key": {field: f"{SLUG}:other"}}}
        plugin = _plugin(
            tmp_path,
            nodes=[_config(cid, reconcile={"reconcile_budget": 0})],
            edges=[_configures(cid, **endpoint)],
        )
        problems = seed_problems([plugin])
        assert any(f"reconcile_budget is not valid on {article} {kind} configuration" in p for p in problems)
        assert not any("reconcile_authority" in p for p in problems), "only the field that was stated is named"
