"""A ``tap_grid_writer`` cannot configure CARES through a submitted GRIFT document.

Schedules and run configurations are grid nodes, and the writer role may write any node type a document can
carry (req-tap-auth-oauth-writer-role). What stops a writer from scheduling or configuring is not the type but
the batch-close checks ``tap_cares`` registers for every write path (req-tap-cares-runconfig-capabilities-3 for
schedules, ``cares.configure`` for run configurations). These tests drive that through ``grid.grift.submit``,
the tool an agent calls, as a person holding only the writer role.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap_ai import registry
from tap_ai.errors import ToolError
from tap_cares.models import Collector, RunConfiguration, Schedule
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.services.scheduler import create_schedule
from tap_cares.tests.fakes import HappyCollector, seed_test_configurations
from tap_cares.tests.test_run_configuration_model import SCOPE, ConfigurableCollector, _create, _errors
from tap_grid import agent_tools
from tap_grid.caller_context import CallerContext
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

pytestmark = pytest.mark.django_db


@pytest.fixture
def configuration(isolate_collector_registry: Any) -> RunConfiguration:
    from tap_cares.run_record import configurations_of

    register_collector(
        key="happy",
        cls=HappyCollector,
        scope="tap_cares.tests.fakes",
        name="Test Happy Collector",
        description="Test fixture for the writer-role boundary tests.",
    )
    reconcile_collector_nodes()
    seed_test_configurations()
    [config] = configurations_of(Collector.objects.get(collector_registry="tap_cares.tests.fakes:happy"))
    return config


@pytest.fixture
def configurable(isolate_collector_registry: Any) -> RunConfiguration:
    """A configuration an operator may change: its collector declares a settings schema."""
    register_collector(
        key="conf", cls=ConfigurableCollector, scope=SCOPE, name="rc conf", description="writer-role boundary test"
    )
    reconcile_collector_nodes()
    config_id, created = _create(Collector.objects.get(collector_registry=f"{SCOPE}:conf"))
    assert created.success, _errors(created)
    row: RunConfiguration = RunConfiguration.objects.get(entity_id=config_id)
    return row


@pytest.fixture
def writer() -> CallerContext:
    user = get_user_model().objects.create_user(username="writer-role-cares", password="x")
    user.groups.add(Group.objects.get(name="tap_grid_writer"))
    return CallerContext(user=user)


@pytest.fixture
def administrator() -> CallerContext:
    """The control: the same documents land for a person who holds the capabilities."""
    user = get_user_model().objects.create_user(username="writer-role-cares-admin", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return CallerContext(user=user)


def _node(entity_type: str, entity_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    name = fields.get("name", "n")
    return {
        "entity": {"entity_id": str(entity_id), "entity_type": entity_type, "name": name, "dimensions": {}},
        "node": fields,
    }


def _submit(writer: CallerContext, node: dict[str, Any]) -> tuple[bool, str]:
    """Submit one batch holding ``node``; return whether it landed and everything the caller was told."""
    document = _minimal_doc([_batch_container(_batch_entity_id(), nodes=[node])])
    try:
        output = registry.call(
            agent_tools.SUBMIT_NAME,
            {"document": document, "dangling_edge_mode": "strict"},
            caller=writer,
            adapter="cli",
            listed=None,
        )
    except ToolError as refused:
        return False, f"{refused.code} {refused} {json.dumps(refused.details, default=str)}"
    return bool(output["success"]), json.dumps(output, default=str)


@pytest.mark.spec("req-tap-auth-oauth-writer-role-2")
def test_a_writer_cannot_create_a_schedule_through_grift(
    writer: CallerContext, configuration: RunConfiguration
) -> None:
    schedule_id = uuid.uuid7()
    landed, told = _submit(writer, _node("schedule", schedule_id, name="smuggled", cron_expression="* * * * *"))
    assert not landed, told
    assert "cares.manage_schedules" in told, told
    assert not Schedule.all_objects.filter(entity_id=schedule_id).exists()


@pytest.mark.spec("req-tap-auth-oauth-writer-role-2")
def test_a_writer_cannot_change_a_schedule_through_grift(
    writer: CallerContext, configuration: RunConfiguration
) -> None:
    schedule = create_schedule(name="gated", cron_expression="0 6 * * *", run_configuration=configuration)
    landed, told = _submit(
        writer, _node("schedule", schedule.entity_id, name=schedule.name, cron_expression="* * * * *")
    )
    assert not landed, told
    assert "cares.manage_schedules" in told, told
    assert Schedule.objects.get(entity_id=schedule.entity_id).cron_expression == "0 6 * * *"


@pytest.mark.spec("req-tap-auth-oauth-writer-role-2")
def test_a_writer_cannot_change_a_run_configuration_through_grift(
    writer: CallerContext, configurable: RunConfiguration
) -> None:
    configuration = configurable
    before = RunConfiguration.objects.get(entity_id=configuration.entity_id)
    landed, told = _submit(
        writer,
        _node(
            "run_configuration",
            configuration.entity_id,
            name=before.name,
            configurability=before.configurability,
            settings={"regions": ["eu-west-1"]},
        ),
    )
    assert not landed, told
    assert "cares.configure" in told, told
    after = RunConfiguration.objects.get(entity_id=configuration.entity_id)
    assert (after.name, after.settings) == (before.name, before.settings)


def test_the_same_documents_land_for_an_administrator(
    administrator: CallerContext, configuration: RunConfiguration, configurable: RunConfiguration
) -> None:
    """Without this the refusals above could be a malformed document, not the capability."""
    schedule = create_schedule(name="gated", cron_expression="0 6 * * *", run_configuration=configuration)
    landed, told = _submit(
        administrator, _node("schedule", schedule.entity_id, name=schedule.name, cron_expression="0 7 * * *")
    )
    assert landed, told
    assert Schedule.objects.get(entity_id=schedule.entity_id).cron_expression == "0 7 * * *"
    configuration = configurable
    before = RunConfiguration.objects.get(entity_id=configuration.entity_id)
    landed, told = _submit(
        administrator,
        _node(
            "run_configuration",
            configuration.entity_id,
            name=before.name,
            configurability=before.configurability,
            settings={"regions": ["eu-west-1"]},
        ),
    )
    assert landed, told
    assert RunConfiguration.objects.get(entity_id=configuration.entity_id).settings == {"regions": ["eu-west-1"]}
    # Creating a schedule: the document the writer was refused lands for an administrator.
    schedule_id = uuid.uuid7()
    landed, told = _submit(administrator, _node("schedule", schedule_id, name="smuggled", cron_expression="* * * * *"))
    assert landed, told
    assert Schedule.objects.filter(entity_id=schedule_id).exists()
