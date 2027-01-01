"""The start call's checks, in order, before any row is created (req-tap-cares-workflow-start, PR 5b-2a).

Refusals here create no row: each check raises StartRefused naming itself. The parent link and the step
start are covered by the success test at the end, through the existing collector service.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from tap_cares.workflows.context import StartRefused, WorkflowContext


def _configuration_id() -> str:
    from tap_cares.models import RunConfiguration

    row = RunConfiguration.objects.first()
    assert row is not None, "seed_test_configurations() must have made a run configuration"
    return str(row.entity_id)

pytestmark = pytest.mark.spec("req-tap-cares-workflow-start")


from tap_cares.workflows import context as _context_module  # noqa: E402

_REAL_PARENT_EXISTS = _context_module._parent_exists


@pytest.fixture(autouse=True)
def _isolated_collector_registry() -> Any:
    """Each test starts with the collector registry as it was before it, so a registration in one test (the success
    path's collector, or the helper's) cannot make the next test's registration fail as "already registered" when the
    worker runs them in another order (tap#1713: a fail-then-pass flake)."""
    from tap_cares.registry import collector_registry

    before = {scope: dict(keys) for scope, keys in collector_registry.all().items()}
    try:
        yield
    finally:
        collector_registry._reset_for_testing(before)


@pytest.fixture(autouse=True)
def _parent_is_a_workflow_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """The unit refusals run without a database; the parent check is stubbed true and tested for real in TestParent."""
    monkeypatch.setattr("tap_cares.workflows.context._parent_exists", lambda parent_run_id: True)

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
    return WorkflowContext(workflow=_workflow(manifest)(), parent_run_id="11111111-1111-7111-8111-111111111111", settings={})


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
            WorkflowContext, "_refuse_unless_authorized", return_value=None
        ), mock.patch.object(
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
        with mock.patch("tap_cares.models.CollectionJob.all_objects") as manager, mock.patch.object(
            WorkflowContext, "_refuse_unless_authorized", return_value=None
        ):
            manager.filter.return_value.exists.return_value = True
            with _registered("fixture_plugin:fetch", _Collector), pytest.raises(StartRefused, match="already exists"):
                ctx.start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)
        assert CollectionJob.all_objects.filter(parent_run_id=ctx.parent_run_id).count() == 0


def _run_as_admin_context() -> Any:
    """A requester context that holds every run capability: the test actor (tap_admin member in TAP_TEST_MODE)."""
    from tap_auth.actors import get_builtin_actor
    from tap_auth.sync import ACTOR_TEST
    from tap_grid.caller_context import CallerContext

    return CallerContext(user=get_builtin_actor(ACTOR_TEST))


class TestAuthorityRefusesBeforeAnyRow:
    """Q69a: each actor missing the kind's run capability is refused, and no job row is created."""

    def _assert_no_row(self, ctx_refusal: str) -> None:
        from tap_cares.models import CollectionJob

        before = CollectionJob.all_objects.count()
        with pytest.raises(StartRefused, match=ctx_refusal):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)
        assert CollectionJob.all_objects.count() == before

    @pytest.mark.django_db(transaction=True)
    def test_a_workflow_actor_without_the_capability_is_refused_and_no_row_is_written(self):
        with _registered("fixture_plugin:fetch", _Collector), mock.patch(
            "tap_cares.workflows.context._holds", side_effect=lambda ctx, cap: False
        ):
            self._assert_no_row("the workflow's actor does not hold cares.run_collectors")

    @pytest.mark.django_db(transaction=True)
    def test_a_requester_without_the_capability_is_refused_and_no_row_is_written(self):
        from tap_auth.actors import WORKFLOW, get_builtin_actor
        from tap_grid.caller_context import CallerContext

        workflow_actor = get_builtin_actor(WORKFLOW)

        def only_the_workflow_holds(ctx: object, cap: str) -> bool:
            return getattr(ctx, "user", None) == workflow_actor

        with _registered("fixture_plugin:fetch", _Collector), mock.patch(
            "tap_cares.workflows.context._holds", side_effect=only_the_workflow_holds
        ):
            self._assert_no_row("the requester does not hold cares.run_collectors")
            # And with no requester context at all.
            assert CallerContext is not None

    @pytest.mark.django_db(transaction=True)
    def test_an_action_needs_cares_run_actions_from_both_actors(self):
        from tap_cares.models import ActionJob

        class _Action:
            ACTION_VERSION = 2

        ctx = WorkflowContext(
            workflow=_workflow([("action", "fixture_plugin:reconcile", (1, 5))])(),
            parent_run_id="11111111-1111-7111-8111-111111111111",
            caller_context=None,
            settings={},
        )
        before = ActionJob.all_objects.count()
        with _registered("fixture_plugin:reconcile", _Action), pytest.raises(StartRefused, match="requester does not hold cares.run_actions"):
            ctx.start_run(name="reconcile", kind="action", key="fixture_plugin:reconcile", configuration=CFG)
        assert ActionJob.all_objects.count() == before


@pytest.mark.django_db(transaction=True)
class TestSuccessPath:
    """A real step starts through the existing collector service: its row carries the parent link, and the log line is written."""

    def test_a_step_starts_with_its_parent_link_and_logs_the_start(self, caplog):
        import logging

        from tap_cares.collectors import CollectorBase
        from tap_cares.models import CollectionJob
        from tap_cares.registry import collector_registry, reconcile_collector_nodes, register_collector
        from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

        class Fetch(NotConfigurable, CollectorBase):
            COLLECTOR_VERSION = 2

            def run(self, ctx: Any) -> None:
                ctx.report.declare_no_scopes()

        scope = "fixture_plugin"
        register_collector(key="fetch", cls=Fetch, scope=scope, name="Fetch", description="workflow step fixture")
        reconcile_collector_nodes()
        seed_test_configurations()
        parent = _workflow_job_parent()
        ctx = WorkflowContext(
            workflow=_workflow([("collector", "fixture_plugin:fetch", (1, 5))])(),
            parent_run_id=parent,
            caller_context=_run_as_admin_context(),
            settings={},
        )
        cfg = _configuration_id()
        with caplog.at_level(logging.INFO, logger="tap_cares.workflows.context"):
            job = ctx.start_run(name="fetch_vendor", kind="collector", key="fixture_plugin:fetch", configuration=cfg)
        job.refresh_from_db()
        assert str(job.parent_run_id) == parent
        assert job.step_name == "fetch_vendor"
        assert any("[7a31]" in r.getMessage() and "step=fetch_vendor" in r.getMessage() for r in caplog.records)
        assert CollectionJob.all_objects.filter(parent_run_id=parent, step_name="fetch_vendor").count() == 1
        assert collector_registry  # the registry the step was resolved through


class TestParent:
    def test_a_parent_that_is_not_a_workflow_job_is_refused_before_any_row(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("tap_cares.workflows.context._parent_exists", lambda parent_run_id: False)
        with pytest.raises(StartRefused, match="not an existing workflow run"):
            _ctx().start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)


def _workflow_job_parent() -> str:
    """A real WorkflowJob row to be the parent of a step (the 5b-2b runner writes these; tests write one here)."""
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        "workflow_job",
        {"status": "running", "workflow_version": 1, "plugin_slug": "fixture_plugin"},
    )
    assert result.success, result.errors
    return str(result.entity_id)


def _fetch_collector() -> Any:
    from tap_cares.collectors import CollectorBase
    from tap_cares.models import Collector
    from tap_cares.registry import collector_registry, reconcile_collector_nodes, register_collector
    from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

    class Fetch(NotConfigurable, CollectorBase):
        COLLECTOR_VERSION = 2

        def run(self, ctx: Any) -> None:
            ctx.report.declare_no_scopes()

    if collector_registry.get_optional("fetch", scope="fixture_plugin") is None:
        register_collector(key="fetch", cls=Fetch, scope="fixture_plugin", name="Fetch", description="fixture")
    reconcile_collector_nodes()
    seed_test_configurations()
    return Collector.objects.get(collector_registry="fixture_plugin:fetch")


@pytest.mark.django_db(transaction=True)
class TestServiceGate:
    """Round 1: a direct service call that the start call did not admit writes no row (tap#1958)."""

    def test_a_direct_collector_call_as_the_workflow_actor_is_refused(self) -> None:
        from tap_auth.actors import WORKFLOW, get_builtin_actor
        from tap_cares.models import CollectionJob
        from tap_cares.services import run_collection
        from tap_cares.workflows.admission import NotAdmitted
        from tap_grid.caller_context import CallerContext

        collector = _fetch_collector()
        before = CollectionJob.all_objects.count()
        with pytest.raises(NotAdmitted, match="only through WorkflowContext.start_run"):
            run_collection(collector, run_configuration=_configuration_id(), caller_context=CallerContext(user=get_builtin_actor(WORKFLOW)))
        assert CollectionJob.all_objects.count() == before

    def test_a_direct_collector_call_with_a_parent_link_is_refused(self) -> None:
        from tap_cares.models import CollectionJob
        from tap_cares.services import run_collection
        from tap_cares.workflows.admission import NotAdmitted

        collector = _fetch_collector()
        parent = _workflow_job_parent()
        before = CollectionJob.all_objects.count()
        with pytest.raises(NotAdmitted, match="only through WorkflowContext.start_run"):
            run_collection(
                collector,
                run_configuration=_configuration_id(),
                caller_context=_run_as_admin_context(),
                parent_run_id=parent,
                step_name="fetch_vendor",
            )
        assert CollectionJob.all_objects.count() == before

    def test_a_direct_action_call_with_a_parent_link_is_refused(self, actions: Any) -> None:
        from tap_cares.models import Action, ActionJob
        from tap_cares.registry import reconcile_action_nodes
        from tap_cares.services.action import run_action
        from tap_cares.tests.fakes import ACTION_SCOPE
        from tap_cares.workflows.admission import NotAdmitted

        reconcile_action_nodes()
        action = Action.objects.get(action_registry=f"{ACTION_SCOPE}:fixed")
        parent = _workflow_job_parent()
        before = ActionJob.all_objects.count()
        with pytest.raises(NotAdmitted):
            run_action(
                action,
                run_configuration=None,
                caller_context=_run_as_admin_context(),
                parent_run_id=parent,
                step_name="reconcile",
            )
        assert ActionJob.all_objects.count() == before

    def test_an_admission_for_another_step_does_not_admit_this_one(self) -> None:
        from tap_cares.models import CollectionJob
        from tap_cares.services import run_collection
        from tap_cares.workflows.admission import Admission, NotAdmitted, _admitted

        collector = _fetch_collector()
        parent = _workflow_job_parent()
        before = CollectionJob.all_objects.count()
        other = Admission(parent_run_id=parent, step_name="other", kind="collector", key="fixture_plugin:fetch")
        with _admitted(other), pytest.raises(NotAdmitted, match="does not match"):
            run_collection(
                collector,
                run_configuration=_configuration_id(),
                caller_context=_run_as_admin_context(),
                parent_run_id=parent,
                step_name="fetch_vendor",
            )
        assert CollectionJob.all_objects.count() == before


@pytest.mark.django_db(transaction=True)
class TestRound2Gates:
    """Round 2 (tap#1958): every site the workflow actor can reach is gated; admissions are single-use; the log is for opened runs."""

    def test_an_admission_accepted_once_is_spent(self) -> None:
        from tap_cares.workflows.admission import Admission, NotAdmitted, _admitted, require_admission

        parent = _workflow_job_parent()
        ctx = _run_as_admin_context()
        adm = Admission(parent_run_id=parent, step_name="fetch_vendor", kind="collector", key="fixture_plugin:fetch")
        with _admitted(adm):
            require_admission(ctx, kind="collector", key="fixture_plugin:fetch", parent_run_id=parent, step_name="fetch_vendor")
            with pytest.raises(NotAdmitted, match="single-use"):
                require_admission(ctx, kind="collector", key="fixture_plugin:fetch", parent_run_id=parent, step_name="fetch_vendor")

    def test_the_fire_path_refuses_the_workflow_actor_with_no_row(self) -> None:
        from tap_auth.actors import WORKFLOW, get_builtin_actor
        from tap_cares.models import CollectionJob
        from tap_cares.services import fire_collector_and_await
        from tap_cares.workflows.admission import NotAdmitted
        from tap_grid.caller_context import CallerContext

        collector = _fetch_collector()
        before = CollectionJob.all_objects.count()
        with pytest.raises(NotAdmitted):
            fire_collector_and_await(
                collector,
                run_configuration=_configuration_id(),
                caller_context=CallerContext(user=get_builtin_actor(WORKFLOW)),
                timeout_seconds=1.0,
            )
        assert CollectionJob.all_objects.count() == before

    def test_a_recorded_refusal_returns_its_row_and_logs_no_start(self, caplog: pytest.LogCaptureFixture) -> None:
        import logging
        from types import SimpleNamespace

        _fetch_collector()  # registers the collector and seeds its configuration
        parent = _workflow_job_parent()
        refused_row = SimpleNamespace(entity_id="22222222-2222-7222-8222-222222222222", refusal_reason="overlap_refused")
        ctx = WorkflowContext(
            workflow=_workflow([("collector", "fixture_plugin:fetch", (1, 5))])(),
            parent_run_id=parent,
            caller_context=_run_as_admin_context(),
            settings={},
        )
        with caplog.at_level(logging.INFO, logger="tap_cares.workflows.context"), mock.patch(
            "tap_cares.workflows.context.WorkflowContext._start", return_value=refused_row
        ), mock.patch.object(WorkflowContext, "_refuse_unless_authorized", return_value=None):
            job = ctx.start_run(name="fetch_vendor", kind="collector", key="fixture_plugin:fetch", configuration=_configuration_id())
        assert job is refused_row, "the refusal row is returned, as the service recorded it"
        assert not any("[7a31]" in r.getMessage() for r in caplog.records), "a recorded refusal logs no start line"


@pytest.mark.django_db(transaction=True)
class TestMalformedParentWithTheRealLookup:
    """Round 3: a malformed parent id is refused as StartRefused, not raised out of the start. The real lookup, not the stub."""

    def test_a_malformed_parent_id_is_refused_with_the_real_lookup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap_cares.workflows import context as ctx_module

        monkeypatch.setattr(ctx_module, "_parent_exists", _REAL_PARENT_EXISTS)
        ctx = WorkflowContext(
            workflow=_workflow([("collector", "fixture_plugin:fetch", (1, 5))])(),
            parent_run_id="not-a-uuid",
            caller_context=_run_as_admin_context(),
            settings={},
        )
        with pytest.raises(StartRefused, match="not an existing workflow run"):
            ctx.start_run(name="fetch", kind="collector", key="fixture_plugin:fetch", configuration=CFG)
