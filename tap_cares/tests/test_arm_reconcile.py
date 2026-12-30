"""The operator arming switch (Issue# 655 - tap; req-tap-cares-collector-model-12)."""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
from typing import cast

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_auth import capabilities as caps
from tap_auth.errors import CapabilityDenied
from tap_auth.models import Capability
from tap_cares.exceptions import CollectorNotFoundError
from tap_cares.models import Collector
from tap_cares.services import ARM_RECONCILE_AUDIT_KEY, ARM_RECONCILE_BATCH_SOURCE, arm_reconcile
from tap_grid.models import Batch, BatchStatus
from tap_grid.reconcile import ReconcileError, run_config_of
from tap_grid.tests.test_read_guard import _viewer_ctx

pytestmark = pytest.mark.django_db

REGISTRY = "tap_cares.tests.arm:switch"


@pytest.fixture
def collector() -> Collector:
    from django.core.exceptions import ImproperlyConfigured

    from tap_cares.registry import reconcile_collector_nodes, register_collector
    from tap_cares.tests.test_completeness_flow import SurfaceCollector

    try:  # the registry is process-global; the node is per test (the DB rolls back)
        register_collector(
            key="switch", cls=SurfaceCollector, scope="tap_cares.tests.arm", name="switch", description="x"
        )
    except ImproperlyConfigured:
        pass
    reconcile_collector_nodes()
    return cast(Collector, Collector.objects.get(collector_registry=REGISTRY))


def _operator(*capability_names: str) -> object:
    """A human holding exactly the named capabilities."""
    user = get_user_model().objects.create_user(username="ops-" + "-".join(c.split(".")[-1] for c in capability_names))
    group = Group.objects.create(name=f"grp-{user.username}")
    content_type = ContentType.objects.get_for_model(Capability)
    for name in capability_names:
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(name)))
    user.groups.add(group)
    return user


def _configuration(collector: Collector, *, authority: bool, budget: int) -> object:
    """The collector's one seeded configuration, stating the given switch and budget."""
    from tap_cares.run_record import configurations_of
    from tap_cares.tests.fakes import seed_test_configurations

    seed_test_configurations(reconcile_authority=authority, reconcile_budget=budget)
    [configuration] = configurations_of(collector)
    return configuration


class TestTheVerb:
    def test_arming_sets_the_switch_and_writes_an_audit_batch_the_next_run_reads(self, collector: Collector) -> None:
        from tap_auth.actors import COLLECTOR, get_builtin_actor
        from tap_cares.services import _open_lifecycle_batch, _reconcile_config
        from tap_grid.caller_context import CallerContext

        assert collector.reconcile_authority is False
        record = arm_reconcile(REGISTRY, authority=True)

        collector.refresh_from_db()
        assert collector.reconcile_authority is True
        assert record["before"] == {"authority": False}
        assert record["after"] == {"authority": True}
        audit = Batch.objects.get(entity_id=record["batch"])
        assert audit.source == ARM_RECONCILE_BATCH_SOURCE and audit.status == BatchStatus.CLOSED
        assert audit.metadata[ARM_RECONCILE_AUDIT_KEY]["collector"] == REGISTRY
        assert audit.metadata[ARM_RECONCILE_AUDIT_KEY]["operator"] == record["operator"]
        assert audit.metadata[ARM_RECONCILE_AUDIT_KEY]["after"] == {"authority": True}
        # the next run's lifecycle batch carries it, with the configuration's budget, and the verb reads it from there
        config = _reconcile_config(collector, _configuration(collector, authority=True, budget=5))
        ctx = CallerContext(user=get_builtin_actor(COLLECTOR))
        run = _open_lifecycle_batch("switch", datetime.now(UTC), ctx, reconcile=config)
        assert run_config_of(run) == {
            "authority": True,
            "authority_off": "none",
            "budget": 5,
            "collector": str(collector.entity_id),
        }

    def test_disarming_turns_it_off(self, collector: Collector) -> None:
        arm_reconcile(REGISTRY, authority=True)
        record = arm_reconcile(REGISTRY, authority=False)
        collector.refresh_from_db()
        assert collector.reconcile_authority is False
        assert record["before"] == {"authority": True}
        assert Batch.objects.filter(source=ARM_RECONCILE_BATCH_SOURCE).count() == 2

    def test_arming_takes_no_budget(self, collector: Collector) -> None:
        """req-tap-cares-runconfig-reconcile-10: the budget is the configuration's, never the collector's."""
        with pytest.raises(TypeError):
            arm_reconcile(REGISTRY, authority=True, budget=5)  # type: ignore[call-arg]
        assert not hasattr(collector, "reconcile_budget")
        assert not Batch.objects.filter(source=ARM_RECONCILE_BATCH_SOURCE).exists()

    def test_an_actor_without_the_capability_is_refused_and_nothing_changes(self, collector: Collector) -> None:
        with pytest.raises(CapabilityDenied):
            arm_reconcile(REGISTRY, authority=True, caller_context=_viewer_ctx())
        collector.refresh_from_db()
        assert collector.reconcile_authority is False
        assert not Batch.objects.filter(source=ARM_RECONCILE_BATCH_SOURCE).exists()

    def test_an_authority_that_is_not_a_bool_is_refused_before_any_write(self, collector: Collector) -> None:
        with pytest.raises(ReconcileError) as excinfo:
            arm_reconcile(REGISTRY, authority="yes")  # type: ignore[arg-type]
        assert excinfo.value.code == "invalid_config"
        collector.refresh_from_db()
        assert collector.reconcile_authority is False
        assert not Batch.objects.filter(source=ARM_RECONCILE_BATCH_SOURCE).exists()

    def test_no_actor_at_all_is_refused_before_any_read(self, collector: Collector) -> None:
        """Grok on PR# 665 - tap: the decorator fails closed with no actor; the verb says so
        itself before touching the Collector row, and no audit batch is written."""
        from tap_auth.errors import AuthzError
        from tap_grid.caller_context import CallerContext

        with pytest.raises(AuthzError):
            arm_reconcile(REGISTRY, authority=True, caller_context=CallerContext(user=None))
        collector.refresh_from_db()
        assert collector.reconcile_authority is False
        assert not Batch.objects.filter(source=ARM_RECONCILE_BATCH_SOURCE).exists()

    def test_the_audit_names_the_operator_and_the_shell_user(self, collector: Collector) -> None:
        record = arm_reconcile(REGISTRY, authority=True)
        assert record["operator"], "the ambient actor is a named user"
        audit = Batch.objects.get(entity_id=record["batch"]).metadata[ARM_RECONCILE_AUDIT_KEY]
        assert audit["operator"] == record["operator"] and "shell_user" in audit

    def test_an_unknown_collector_is_refused(self) -> None:
        with pytest.raises(CollectorNotFoundError):
            arm_reconcile("nowhere:nothing", authority=True)


class TestTheCommand:
    def test_the_command_arms_and_disarms_as_the_named_operator(self, collector: Collector) -> None:
        operator = _operator("cares.arm_reconcile")
        out = StringIO()
        call_command("arm_reconcile", REGISTRY, "--on", "--as", operator.username, stdout=out)  # type: ignore[attr-defined]
        collector.refresh_from_db()
        assert collector.reconcile_authority is True
        assert "ON" in out.getvalue() and operator.username in out.getvalue()  # type: ignore[attr-defined]
        audit = Batch.objects.get(source=ARM_RECONCILE_BATCH_SOURCE)
        assert audit.metadata[ARM_RECONCILE_AUDIT_KEY]["operator"] == operator.username  # type: ignore[attr-defined]

        call_command("arm_reconcile", REGISTRY, "--off", "--as", operator.username, stdout=StringIO())  # type: ignore[attr-defined]
        collector.refresh_from_db()
        assert collector.reconcile_authority is False

    def test_the_command_takes_no_budget(self, collector: Collector) -> None:
        operator = _operator("cares.arm_reconcile")
        with pytest.raises((CommandError, SystemExit)):
            call_command("arm_reconcile", REGISTRY, "--on", "--budget", "7", "--as", operator.username, stdout=StringIO())  # type: ignore[attr-defined]
        collector.refresh_from_db()
        assert collector.reconcile_authority is False

    def test_the_command_refuses_a_user_without_the_capability(self, collector: Collector) -> None:
        bystander = _operator("grid.read")
        with pytest.raises(CommandError, match="refused"):
            call_command("arm_reconcile", REGISTRY, "--on", "--as", bystander.username, stdout=StringIO())  # type: ignore[attr-defined]
        collector.refresh_from_db()
        assert collector.reconcile_authority is False

    def test_the_command_names_an_unknown_user(self) -> None:
        with pytest.raises(CommandError, match="no user"):
            call_command("arm_reconcile", REGISTRY, "--on", "--as", "nobody", stdout=StringIO())


class TestTheTwoSwitches:
    """req-tap-cares-runconfig-reconcile-1, -3: both switches, and the configuration's budget."""

    @pytest.mark.parametrize(
        ("collector_on", "configuration_on", "named"),
        [
            (True, True, "none"),
            (False, True, "collector"),
            (True, False, "configuration"),
            (False, False, "both"),
        ],
    )
    def test_the_stamp_names_the_switch_that_is_off(
        self, collector: Collector, collector_on: bool, configuration_on: bool, named: str
    ) -> None:
        from tap_cares.services import _reconcile_config

        if collector_on:
            arm_reconcile(REGISTRY, authority=True)
            collector.refresh_from_db()
        configuration = _configuration(collector, authority=configuration_on, budget=3)
        stamp = _reconcile_config(collector, configuration)
        assert stamp["authority_off"] == named
        assert stamp["authority"] is (named == "none"), "a run has authority only when neither switch is off"
        if not collector_on:
            assert named != "configuration", "the collector's switch alone disarms every configuration"

    @pytest.mark.parametrize("budget", [0, 1, 7, 100, 4321])
    def test_the_budget_is_the_configurations_and_nothing_else(self, collector: Collector, budget: int) -> None:
        from tap_cares.collectors.base import CollectorBase
        from tap_cares.services import _reconcile_config

        stamp = _reconcile_config(collector, _configuration(collector, authority=True, budget=budget))
        assert stamp["budget"] == budget
        assert not hasattr(CollectorBase, "RECONCILE_BUDGET_DEFAULT"), "no class default stands behind the budget"
        assert "reconcile_budget" not in {f.name for f in Collector._meta.get_fields()}

    @pytest.mark.parametrize("field", ["reconcile_authority", "reconcile_budget"])
    def test_a_configuration_that_states_neither_refuses_the_run_at_kickoff(
        self, collector: Collector, field: str
    ) -> None:
        """A row written below the pipeline: nothing is filled in, and the run is refused by name."""
        from tap_cares.models import RunConfiguration
        from tap_cares.run_record import RunConfigurationSelectionError
        from tap_cares.services import _reconcile_config

        configuration = _configuration(collector, authority=True, budget=3)
        RunConfiguration.objects.filter(entity_id=configuration.entity_id).update(**{field: None})  # type: ignore[attr-defined]
        stored = RunConfiguration.objects.get(entity_id=configuration.entity_id)  # type: ignore[attr-defined]
        with pytest.raises(RunConfigurationSelectionError, match=field):
            _reconcile_config(collector, stored)
