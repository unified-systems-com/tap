"""Tests for the plugin registry/report service + `manage.py plugins` command.

The report reads the live app registry, so these are integration-style (django_db).
They assert the facts that do NOT depend on EntityType seeding in the test DB — schema
validity, identity, and the bidirectional dependency graph — which is where the value
(and the risk of drift) lives. See req-tap-plugin-arch-install-registry -3/-5.
"""

from __future__ import annotations

import io
import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command

from tap.plugin_testing import requires_plugins
from tap_auth.errors import AuthzError
from tap_grid.caller_context import CallerContext, set_caller_context
from tap_plugins.report import SCHEMA_VERSION, build_report, get_plugin_report

pytestmark = pytest.mark.django_db


def test_build_report_validates_and_is_self_consistent() -> None:
    # build_report() validates against plugin-report.schema.json internally — a bad shape
    # would raise here. Then check the count invariant.
    report = build_report()
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["plugin_count"] == len(report["plugins"])
    assert report["plugin_count"] >= 1


@requires_plugins("gryphon_playground", "grid_fixtures")
def test_report_includes_package_mode_plugins() -> None:
    slugs = {p["slug"] for p in build_report()["plugins"]}
    # Package-mode plugins appear, identity via their tap.plugins entry point.
    assert "gryphon_playground" in slugs
    assert "grid_fixtures" in slugs


@requires_plugins("gryphon_playground", "grid_fixtures")
def test_report_dependency_edges_are_bidirectional() -> None:
    by_slug = {p["slug"]: p for p in build_report()["plugins"]}
    # gryphon_playground depends_on grid_fixtures: the fixture pair carries the one declared
    # cross-plugin edge in the core_ci set, so the report's graph is checked there on every PR.
    assert by_slug["gryphon_playground"]["dependencies"]["depends_on"] == ["grid_fixtures"]
    # Every declared out-edge appears as a required_by in-edge on the target row.
    assert "gryphon_playground" in by_slug["grid_fixtures"]["dependencies"]["required_by"]


def test_report_has_no_undeclared_imports() -> None:
    # The pre-boot consistency gate fails closed on any undeclared cross-plugin import, so
    # a healthy instance's report shows none. This test would light up if a plugin gained
    # an undeclared import without declaring it (drift the gate would also catch at boot).
    for p in build_report()["plugins"]:
        assert p["dependencies"]["undeclared_imports"] == [], p["slug"]


def test_report_provenance_is_captured() -> None:
    # Post-eviction the plugins are git-installed from their own repos (the in-tree
    # validate_plugin fixture is the lone editable install); the report captures each
    # plugin's install provenance (source + mode), whatever it is.
    for p in build_report()["plugins"]:
        assert p["source"], p
        assert p["mode"], p


def test_plugins_command_json_smoke() -> None:
    out = io.StringIO()
    call_command("plugins", "--json", stdout=out)
    data = json.loads(out.getvalue())
    assert data["schema_version"] == SCHEMA_VERSION
    assert {"slug", "dependencies", "surfaces", "load_health"} <= set(data["plugins"][0])


def test_plugins_command_human_smoke() -> None:
    out = io.StringIO()
    call_command("plugins", stdout=out)
    text = out.getvalue()
    assert "plugin(s):" in text
    assert "depends_on:" in text and "required_by:" in text
    # Every row says where its observed imports came from, with the reason and detail on a live scan.
    for p in build_report()["plugins"]:
        source = p["dependencies"]["observed_imports_source"]
        if source["source"] == "live_scan":
            assert f"live scan, {source['reason']}: {source['detail']}" in text, p["slug"]


# --- Service-layer capability gate (get_plugin_report) ------------------------


def _set_caller(group_name: str | None) -> None:
    user = get_user_model().objects.create_user(username=f"u_{group_name or 'nogroup'}", password="x")
    if group_name:
        user.groups.add(Group.objects.get(name=group_name))
    set_caller_context(CallerContext(user=user))


def test_get_plugin_report_allows_plugins_read_holder() -> None:
    # tap_admin holds "*" (every capability, incl. plugins.read).
    _set_caller("tap_admin")
    report = get_plugin_report()
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["plugin_count"] >= 1


def test_get_plugin_report_denies_caller_without_plugins_read() -> None:
    # tap_viewer holds only grid.read — enough to see pages, NOT the plugin registry.
    _set_caller("tap_viewer")
    with pytest.raises(AuthzError):
        get_plugin_report()


def test_get_plugin_report_denies_capabilityless_caller() -> None:
    _set_caller(None)
    with pytest.raises(AuthzError):
        get_plugin_report()


@requires_plugins("grid_fixtures")
@pytest.mark.spec("req-tap-plugin-arch-install-registry-3")
def test_surfaces_count_the_collectors_and_emitters_a_plugin_registers_under_its_slug() -> None:
    """Issue# 1436 - tap: a plugin's collectors and emitters are its own registry entries, scoped by slug."""
    from typing import Any, ClassVar

    from tap.pytest_harness import isolated_registry
    from tap_cares import NOT_CONFIGURABLE
    from tap_cares.emitters import EmitterBase
    from tap_cares.registry import (
        _EMITTER_NODE_METADATA,
        collector_registry,
        emitter_registry,
        register_collector,
        register_emitter,
    )
    from tap_cares.tests.fakes import FakeEmitterDeclarations, HappyCollector

    class _Emitter(FakeEmitterDeclarations, EmitterBase):
        RUN_CONFIGURATION = NOT_CONFIGURABLE
        EMITTER_VERSION: ClassVar[int] = 1

        def emit(self, ctx: Any) -> None:
            return None

    saved = dict(_EMITTER_NODE_METADATA)
    try:
        with isolated_registry(collector_registry), isolated_registry(emitter_registry):
            for key in ("one", "two"):
                register_collector(key=key, cls=HappyCollector, scope="grid_fixtures", name=key, description="d")
            register_collector(key="other", cls=HappyCollector, scope="not_a_plugin", name="o", description="d")
            register_emitter("send", _Emitter, scope="grid_fixtures", name="Send", description="d")
            surfaces = {p["slug"]: p["surfaces"] for p in build_report()["plugins"]}
    finally:
        _EMITTER_NODE_METADATA.clear()
        _EMITTER_NODE_METADATA.update(saved)
    assert surfaces["grid_fixtures"]["collectors"] == {"declared": 2, "loaded": None}
    assert surfaces["grid_fixtures"]["emitters"] == {"declared": 1, "loaded": None}
    assert all(s["collectors"]["declared"] == 0 for slug, s in surfaces.items() if slug != "grid_fixtures")
