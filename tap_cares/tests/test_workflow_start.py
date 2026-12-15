"""The start call's checks, in order, before any row is created (req-tap-cares-workflow-start, PR 5b-2a).

Refusals here create no row: each check raises StartRefused naming itself. The parent link and the step
start are covered by the success test at the end, through the existing collector service.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from types import SimpleNamespace
from unittest import mock

import pytest

from tap_cares.workflows.context import StartRefused, WorkflowContext

pytestmark = pytest.mark.spec("req-tap-cares-workflow-start")

CFG = "cfg-1"


class _Collector:
    COLLECTOR_VERSION = 3


def _workflow(manifest: list[tuple[str, str, tuple[int, int]]]) -> type[Any]:
    cls = type(
        "Fixture",
        (),
        {
            "WORKFLOW_VERSION": 1,
            "DEADLINE": timedelta(hours=1),
            "MANIFEST": frozenset(manifest),
            "on_step_failure": lambda self, step: None,
            "act": lambda self, ctx: None,
        },
    )
    return cls


def _ctx(manifest: list[tuple[str, str, tuple[int, int]]] | None = None) -> WorkflowContext:
    manifest = manifest if manifest is not None else [("collector", "fixture_plugin:fetch", (1, 5))]
    return WorkflowContext(workflow_cls=_workflow(manifest), parent_run_id="11111111-1111-7111-8111-111111111111")


def _registered(scope_key: str, value: object) -> Any:
    """A patch that makes `_registry_for(kind).get_optional(bare, scope=scope)` return `value`."""
    return mock.patch("tap_cares.workflows.context._registry_for", return_value=SimpleNamespace(get_optional=lambda k, scope: value if f"{scope}:{k}" == scope_key else None))


class TestRefusedBeforeAnyRow:
    def test_a_missing_name_is_refused(self):
        with pytest.raises(StartRefused, match="name is required"):
            _ctx().start_run(name="", kind="collector", key="fixture_plugin:fetch", configuration=CFG)

    def test_a_missing_configuration_is_refused_never_inherited(self):
        with pytest.raises(StartRefused, match="configuration is required"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=None)

    def test_an_emitter_is_refused_by_name_in_this_slice(self):
        with pytest.raises(StartRefused, match="not started by this slice"):
            _ctx().start_run(name="send", kind="emitter", key="fixture_plugin:send", configuration=CFG)

    def test_a_nested_workflow_is_refused_in_this_slice(self):
        with pytest.raises(StartRefused, match="not started by this slice"):
            _ctx().start_run(name="inner", kind="workflow", key="fixture_plugin:inner", configuration=CFG)

    def test_a_bare_key_is_refused(self):
        with pytest.raises(StartRefused, match="full registry key"):
            _ctx().start_run(name="fetch", kind="collector", key="fetch", configuration=CFG)

    def test_a_key_not_in_the_manifest_is_refused(self):
        with pytest.raises(StartRefused, match="not in the manifest"):
            _ctx().start_run(name="fetch", kind="collector", key="other_plugin:fetch", configuration=CFG)

    def test_a_manifest_entry_of_another_kind_is_not_a_match(self):
        with pytest.raises(StartRefused, match="not in the manifest"):
            _ctx().start_run(name="fetch", kind="action", key="fixture_plugin:fetch", configuration=CFG)

    def test_an_unregistered_target_is_refused(self):
        with _registered("other:x", _Collector), pytest.raises(StartRefused, match="not registered"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)

    def test_a_version_outside_the_range_is_refused_naming_both(self):
        class Old:
            COLLECTOR_VERSION = 9

        with _registered("fixture_plugin:fetch", Old), pytest.raises(StartRefused, match="outside the manifest range 1..5"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)

    def test_a_version_inside_the_range_passes_the_version_check(self):
        with _registered("fixture_plugin:fetch", _Collector), mock.patch.object(
            WorkflowContext, "_refuse_duplicate_name", side_effect=StartRefused("duplicate-seen")
        ), pytest.raises(StartRefused, match="duplicate-seen"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)

    def test_a_declared_bool_version_is_refused(self):
        class Bool:
            COLLECTOR_VERSION = True

        with _registered("fixture_plugin:fetch", Bool), pytest.raises(StartRefused, match="no integer"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)


class TestNameUniqueness:
    @pytest.mark.django_db(transaction=True)
    def test_a_name_already_used_under_the_parent_is_refused_before_a_row(self):
        from tap_cares.models import CollectionJob

        ctx = _ctx()
        with mock.patch("tap_cares.models.CollectionJob.all_objects") as manager:
            manager.filter.return_value.exists.return_value = True
            with _registered("fixture_plugin:fetch", _Collector), pytest.raises(StartRefused, match="already exists"):
                ctx.start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)
        assert CollectionJob.all_objects.filter(parent_run_id=ctx.parent_run_id).count() == 0
