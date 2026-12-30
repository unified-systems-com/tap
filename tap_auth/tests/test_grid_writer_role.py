"""The ``tap_grid_writer`` role: a person who writes to the grid without administering it.

Covers req-tap-auth-oauth-writer-role. The people here hold the real protected groups, as an administrator
would grant them, and submit through ``tap_ai.registry.call``, the layer every adapter calls; a bearer caller
is that person's context with a scope ceiling.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap_ai import registry
from tap_ai.errors import ErrorCode, ToolError
from tap_auth import policy, roles, sync
from tap_auth.errors import CapabilityDenied
from tap_auth.models import ProtectedGroup
from tap_grid import agent_tools
from tap_grid.caller_context import CallerContext
from tap_grid.grift import grift_import
from tap_grid.history import get_historical_records
from tap_grid.models import Batch, Entity
from tap_grid.tests.test_grift import _batch_entity_id, _minimal_doc, _node_entity_id
from tap_grid.tests.test_grift_agent_tools import _adds, _bound, _deletes

pytestmark = pytest.mark.django_db

WRITER = "tap_grid_writer"
READER = "tap_agent_reader"
SUBMIT = agent_tools.SUBMIT_NAME
VALIDATE = agent_tools.VALIDATE_NAME
THREE = ("grid.read", "grid.write", "grid.import_grift")


def _person(name: str, *role_keys: str) -> CallerContext:
    """A person in exactly the named protected groups."""
    user = get_user_model().objects.create_user(username=f"writer-role-{name}", password="x")
    for key in role_keys:
        user.groups.add(Group.objects.get(name=key))
    return CallerContext(user=user)


def _submit(document: dict[str, Any], caller: CallerContext) -> dict[str, Any]:
    bearer = caller.scope_ceiling is not None
    return registry.call(
        SUBMIT,
        {"document": document, "dangling_edge_mode": "strict"},
        caller=caller,
        adapter="mcp" if bearer else "cli",
        listed=[SUBMIT, VALIDATE] if bearer else None,
    )


@pytest.mark.spec("req-tap-auth-oauth-writer-role-1")
def test_the_role_is_exactly_as_specified() -> None:
    assert set(roles.role_capabilities(WRITER)) == set(THREE)
    assert roles.ROLES[WRITER].grantable_to(roles.PRINCIPAL_HUMAN)
    assert not roles.ROLES[WRITER].grantable_to(roles.PRINCIPAL_PROGRAM)
    assert WRITER in roles.HUMAN_ASSIGNABLE_ROLES
    assert sync.GROUP_GRID_WRITER == WRITER
    assert ProtectedGroup.objects.filter(builtin_key=WRITER).exists()
    granted = set(Group.objects.get(name=WRITER).permissions.values_list("codename", flat=True))
    assert len(granted) == len(THREE)


@pytest.mark.spec("req-tap-auth-oauth-writer-role-1")
def test_no_other_role_changed() -> None:
    assert set(roles.role_capabilities("tap_viewer")) == {"grid.read", "grid.read_history", "files.read"}
    assert set(roles.role_capabilities(READER)) == {"grid.read", "grid.discover", "plugins.read", "ai.delegate"}


@pytest.mark.spec("req-tap-auth-oauth-writer-role-2")
@pytest.mark.parametrize("capability", ["cares.manage_schedules", "cares.configure"])
def test_a_writer_is_refused_scheduling_and_configuration(capability: str) -> None:
    with pytest.raises(CapabilityDenied) as refused:
        policy.authorize(_person(f"no-{capability.rsplit('.', 1)[-1]}", WRITER), capability)
    assert refused.value.capability == capability


def test_a_writer_holds_nothing_beyond_the_three() -> None:
    """Every capability outside the three is refused, so a later widening of the role fails here."""
    from tap_auth.capabilities import ALL_CAPABILITY_NAMES

    writer = _person("nothing-more", WRITER)
    for capability in sorted(set(ALL_CAPABILITY_NAMES) - set(THREE)):
        with pytest.raises(CapabilityDenied):
            policy.authorize(writer, capability)
    for capability in THREE:
        policy.authorize(writer, capability)


@pytest.mark.spec("req-tap-auth-oauth-writer-role-3")
def test_a_writers_deletes_section_is_refused_whole() -> None:
    writer = _person("no-deletes", WRITER)
    target = _node_entity_id()
    with _bound(writer):
        assert grift_import(_minimal_doc([_adds(node_id=target)])).success
    first, second = _batch_entity_id(), _batch_entity_id()
    with pytest.raises(ToolError) as refused:
        _submit(_minimal_doc([_adds(first), _deletes(target, second)]), writer)
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == "grid.delete"
    assert not Batch.objects.filter(entity_id__in=[uuid.UUID(first), uuid.UUID(second)]).exists()
    assert Entity.objects.filter(pk=uuid.UUID(target), deleted_at__isnull=True).exists()


@pytest.mark.spec("req-tap-auth-oauth-writer-role-3")
def test_a_writers_direct_import_of_deletes_is_refused_in_its_batch() -> None:
    """Outside the tool there is no whole-document check: the deleting batch is refused, earlier ones stay."""
    writer = _person("no-deletes-direct", WRITER)
    target = _node_entity_id()
    first, second = _batch_entity_id(), _batch_entity_id()
    with _bound(writer):
        assert grift_import(_minimal_doc([_adds(node_id=target)])).success
        result = grift_import(_minimal_doc([_adds(first), _deletes(target, second)]))
    assert result.success is False
    refused = [issue for issue in result.errors if issue.code == "permission_denied"]
    assert [issue.capability for issue in refused] == ["grid.delete"]
    assert Batch.objects.filter(entity_id=uuid.UUID(first)).exists()
    assert not Batch.objects.filter(entity_id=uuid.UUID(second)).exists()
    assert Entity.objects.filter(pk=uuid.UUID(target), deleted_at__isnull=True).exists()


@pytest.mark.spec("req-tap-auth-oauth-writer-role-4")
def test_a_writers_batch_names_the_writer() -> None:
    writer = _person("identity", WRITER)
    batch_id, node_id = _batch_entity_id(), _node_entity_id()
    output = _submit(_minimal_doc([_adds(batch_id, node_id)]), writer)
    assert output["success"] is True
    batch = Batch.objects.get(entity_id=uuid.UUID(batch_id))
    assert batch.actor == writer.user
    # The node points at the writer's batch as the source of its values (FLIP).
    from tap_plugin.grid_fixtures.models import ConstrainedSource

    node = ConstrainedSource.objects.get(entity_id=uuid.UUID(node_id))
    assert str(Entity.objects.get(pk=uuid.UUID(node_id)).last_changed_batch_id) == batch_id
    assert node.flip_map and set(_leaves(node.flip_map)) == {batch_id}
    # History names the batch, and the batch names the writer: a history record carries no user of its own.
    record = get_historical_records(node).latest("history_id")
    assert str(record.batch_id) == batch_id


def _leaves(value: Any) -> list[str]:
    """Every batch id a FLIP map names, however its fields nest."""
    if isinstance(value, dict):
        return [leaf for inner in value.values() for leaf in _leaves(inner)]
    return [str(value)]


@pytest.mark.spec("req-tap-auth-oauth-writer-role-5")
def test_a_writer_alone_is_refused_as_a_bearer_caller() -> None:
    writer = _person("bearer-alone", WRITER)
    batch_id = _batch_entity_id()
    with pytest.raises(ToolError) as refused:
        _submit(_minimal_doc([_adds(batch_id)]), replace(writer, scope_ceiling=frozenset(THREE)))
    assert refused.value.code is ErrorCode.CAPABILITY_DENIED
    assert refused.value.details["capability"] == policy.DELEGATE_CAPABILITY
    assert not Batch.objects.filter(entity_id=uuid.UUID(batch_id)).exists()


@pytest.mark.spec("req-tap-auth-oauth-writer-role-6")
def test_a_writer_who_is_also_a_reader_writes_through_an_agent() -> None:
    person = _person("bearer-both", WRITER, READER)
    batch_id = _batch_entity_id()
    output = _submit(_minimal_doc([_adds(batch_id)]), replace(person, scope_ceiling=frozenset(THREE)))
    assert output["success"] is True
    assert Batch.objects.get(entity_id=uuid.UUID(batch_id)).actor == person.user
