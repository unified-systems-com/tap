"""The workflow kind's declaration checks and registry (req-tap-cares-workflow-declaration, -manifest).

A workflow owns its copy of the declaration checks. Each refusal names its problem. ``on_step_failure``
is required in the class's own body and never inherited (Q70). Every manifest entry carries a required
(min, max) version range (Q71). A key held by another kind is refused.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap_cares.workflows.base import WorkflowBase
from tap_cares.workflows.declaration import workflow_class_problems
from tap_cares.workflows.registry import register_workflow, workflow_registry

pytestmark = pytest.mark.spec("req-tap-cares-workflow-declaration")


def _valid(**overrides: Any) -> type[WorkflowBase]:
    body = {
        "WORKFLOW_VERSION": 1,
        "DEADLINE": timedelta(hours=1),
        "MANIFEST": frozenset({("action", "reconcile", (1, 2))}),
        "on_step_failure": lambda self, step: None,
        "act": lambda self, ctx: None,
    }
    body.update(overrides)
    return type("Fixture", (WorkflowBase,), body)


class TestDeclarationChecks:
    def test_a_complete_declaration_has_no_problems(self):
        assert workflow_class_problems(_valid()) == []

    def test_a_missing_workflow_version_is_named(self):
        cls = _valid()
        delattr(cls, "WORKFLOW_VERSION")
        assert any("WORKFLOW_VERSION is not declared" in p for p in workflow_class_problems(cls))

    @pytest.mark.parametrize("version", [0, "1", True])
    def test_a_malformed_workflow_version_is_named(self, version):
        assert any("WORKFLOW_VERSION" in p for p in workflow_class_problems(_valid(WORKFLOW_VERSION=version)))

    def test_on_step_failure_inherited_from_a_base_is_refused(self):
        class Base:
            def on_step_failure(self, step):
                return None

        cls = type(
            "Inherits", (Base, WorkflowBase), {k: v for k, v in _valid().__dict__.items() if k != "on_step_failure"}
        )
        assert any("on_step_failure" in p and "never inherited" in p for p in workflow_class_problems(cls))

    def test_a_manifest_entry_without_a_range_is_named(self):
        cls = _valid(MANIFEST=frozenset({("action", "reconcile")}))
        assert any(
            "has no required version range" in p or "must be (kind, key, (min, max))" in p
            for p in workflow_class_problems(cls)
        )

    @pytest.mark.parametrize("version_range", [(3, 1), (0, 2), (True, 2), ("1", 2)])
    def test_a_bad_version_range_is_named(self, version_range):
        cls = _valid(MANIFEST=frozenset({("action", "reconcile", version_range)}))
        assert any("version range" in p for p in workflow_class_problems(cls))

    def test_an_unknown_step_kind_is_named(self):
        cls = _valid(MANIFEST=frozenset({("receiver", "x", (1, 1))}))
        assert any("names kind 'receiver'" in p for p in workflow_class_problems(cls))

    def test_a_collector_entry_is_allowed_with_a_range(self):
        cls = _valid(MANIFEST=frozenset({("collector", "vendor_x", (1, 3))}))
        assert workflow_class_problems(cls) == []

    def test_a_workflow_entry_is_allowed_with_a_range(self):
        cls = _valid(MANIFEST=frozenset({("workflow", "nested", (1, 1))}))
        assert workflow_class_problems(cls) == []


class TestRegistration:
    def test_a_valid_workflow_registers_under_its_scope(self):
        before = {k: dict(v) for k, v in workflow_registry.all().items()}
        scope = "workflow_decl_fixture"
        try:
            register_workflow("nightly", _valid(), scope=scope)
            assert workflow_registry.get_optional("nightly", scope=scope) is not None
        finally:
            workflow_registry._reset_for_testing(before)

    def test_registration_refuses_naming_every_problem(self):
        with pytest.raises(ImproperlyConfigured, match="WORKFLOW_VERSION"):
            register_workflow("bad", _valid(WORKFLOW_VERSION=0), scope="workflow_decl_fixture")

    def test_a_key_held_by_an_action_is_refused(self):
        from tap_cares.registry import action_registry

        scope = "workflow_decl_fixture"
        before = {k: dict(v) for k, v in action_registry.all().items()}
        try:
            from tap_cares.actions.base import ActionBase

            class _Act(ActionBase):  # minimal; only the registry key matters here
                ACTION_VERSION = 1
                DEADLINE = timedelta(hours=1)

                def act(self, ctx):
                    return None

            action_registry.register("shared", _Act, scope=scope)
            with pytest.raises(ImproperlyConfigured, match="already registered as action"):
                register_workflow("shared", _valid(), scope=scope)
        finally:
            action_registry._reset_for_testing(before)


class TestInertOnMain:
    """PR 3 registers no workflow and needs no job model: kinds_holding's workflow branch reads only the registry."""

    def test_nothing_registers_a_workflow_on_import(self):
        assert workflow_registry.all() == {}

    def test_kinds_holding_names_a_workflow_only_when_one_is_registered(self):
        from tap_cares.registry import kinds_holding

        scope = "workflow_inert_probe"
        before = {k: dict(v) for k, v in workflow_registry.all().items()}
        try:
            assert "workflow" not in kinds_holding(f"{scope}:nightly", besides="action")
            register_workflow("nightly", _valid(), scope=scope)
            assert kinds_holding(f"{scope}:nightly", besides="action") == ["workflow"]
        finally:
            workflow_registry._reset_for_testing(before)

    def test_the_workflow_job_model_exists_but_nothing_creates_one(self):
        # PR 4 adds the inert model; test_workflow_job_inert.py guards that nothing creates a row.
        import tap_cares.models as models

        assert hasattr(models, "WorkflowJob")
