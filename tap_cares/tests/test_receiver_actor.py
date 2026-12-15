"""The shared receiver program actor (req-tap-cares-receiver-actor).

Owner direction 2026-12-05: receivers get grid read at the start, run as one shared
program actor copied from collectors, and have their permissions checked once at the top
of each batch, never per operation. These tests mirror the collector's: auth sync mints
`tap_cares.receiver` and its group with exactly its bundle, idempotently; it is a program
actor that cannot log in; and bound with `acting_as` it reads, writes a batch and imports
a GRIFT document, each attributed to it.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import RequestFactory

from tap_auth import roles, sync
from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
from tap_auth.models import ProtectedGroup
from tap_grid.caller_context import set_caller_context
from tap_grid.grift import grift_import
from tap_grid.grift.upgrade import build_header
from tap_grid.models import Batch
from tap_grid.service_types import WriteOperation
from tap_grid.services import get_node, write_batch

User = get_user_model()

_RECEIVER_BUNDLE = {"grid.read", "grid.write", "grid.import_grift", "cares.record_receptions"}
_RECEIVER_CODENAMES = {"grid_read", "grid_write", "grid_import_grift", "cares_record_receptions"}


def _receiver_actor() -> Any:
    return User.objects.get(tap_builtin_key=sync.ACTOR_RECEIVER)


def _group_codenames(name: str) -> set[str]:
    return set(Group.objects.get(name=name).permissions.values_list("codename", flat=True))


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-11")
class TestSharedActorAfterSync:
    def test_role_holds_exactly_the_bundle(self):
        assert set(roles.role_capabilities("tap_cares.receiver")) == _RECEIVER_BUNDLE
        assert roles.ROLES["tap_cares.receiver"].assignable_to == frozenset({"program"})

    def test_sync_creates_actor_and_group_with_exactly_the_bundle(self):
        sync.sync_auth()
        actor = _receiver_actor()
        assert actor.username == "tap_cares.receiver"
        assert actor.is_tap_builtin is True
        assert actor.is_active is True
        assert actor.description.strip()
        assert list(actor.groups.values_list("name", flat=True)) == ["tap_cares.receiver"]
        assert ProtectedGroup.objects.get(builtin_key="tap_cares.receiver").is_protected is True
        assert _group_codenames("tap_cares.receiver") == _RECEIVER_CODENAMES

    def test_sync_is_idempotent(self):
        sync.sync_auth()
        first = (_receiver_actor().pk, _group_codenames("tap_cares.receiver"))
        sync.sync_auth()
        assert User.objects.filter(tap_builtin_key="tap_cares.receiver").count() == 1
        assert ProtectedGroup.objects.filter(builtin_key="tap_cares.receiver").count() == 1
        assert (_receiver_actor().pk, _group_codenames("tap_cares.receiver")) == first

    def test_stray_grant_and_membership_are_removed(self):
        sync.sync_auth()
        actor = _receiver_actor()
        group = Group.objects.get(name="tap_cares.receiver")
        group.permissions.add(Permission.objects.get(codename="grid_purge"))
        actor.groups.add(Group.objects.get(name="tap_admin"))

        sync.sync_auth()

        assert _group_codenames("tap_cares.receiver") == _RECEIVER_CODENAMES
        assert list(_receiver_actor().groups.values_list("name", flat=True)) == ["tap_cares.receiver"]


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-12")
class TestProgramOnly:
    def test_program_kind_without_usable_password(self):
        sync.sync_auth()
        actor = _receiver_actor()
        assert actor.user_kind == "program"
        assert not actor.has_usable_password()

    def test_password_is_repaired_and_login_fails(self):
        sync.sync_auth()
        actor = _receiver_actor()
        actor.set_password("receiver-fixture-pass")
        actor.save()

        sync.sync_builtin_actors()

        assert not _receiver_actor().has_usable_password()
        # A request, as every real sign-in has: the throttle backend first in AUTHENTICATION_BACKENDS
        # refuses a request-less authenticate() (req-tap-auth-login-throttle).
        request = RequestFactory().post("/admin/login/")
        assert authenticate(request, username="tap_cares.receiver", password="receiver-fixture-pass") is None

    def test_role_is_not_login_grantable(self):
        assert not roles.is_login_grantable("tap_cares.receiver")
        assert "tap_cares.receiver" not in roles.HUMAN_ASSIGNABLE_ROLES
        assert "tap_cares.receiver" in roles.PROGRAM_ASSIGNABLE_ROLES


def _grift_document(batch_id: str, name: str) -> dict[str, Any]:
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {
                    "entity_id": batch_id,
                    "entity_type": "batch",
                    "name": "receiver import",
                    "dimensions": {},
                },
                "batch_node": {"source": "tests", "name": "receiver import", "description": "d"},
                "nodes": [
                    {
                        "entity": {
                            "entity_id": str(uuid.uuid7()),
                            "entity_type": "grid_fixtures__node",
                            "name": name,
                            "dimensions": {"tap.graph": "test"},
                        },
                        "node": {"name": name},
                    }
                ],
                "edges": [],
            }
        ],
    }
    document["metadata"] = build_header(document, unversioned=True)
    return document


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-actor-13")
class TestReadsAndWritesUnderActingAs:
    """Bound like a collector run binds its actor, with no ambient actor beneath it."""

    def test_write_batch_then_read(self):
        sync.sync_auth()
        actor = get_builtin_actor(RECEIVER)
        set_caller_context(None)  # a bare worker: nothing bound but what acting_as binds
        with acting_as(actor):
            result = write_batch(
                [
                    WriteOperation(
                        verb="create_node",
                        type_slug="grid_fixtures__node",
                        payload={"name": "received-by-batch"},
                        dimensions={"tap.graph": "test"},
                    )
                ],
                batch_name="receiver write",
                batch_description="a receiver's small batch, authorized once at its top",
            )
            assert result.success, result.errors
            entity_id = result.results[0].entity_id
            assert entity_id is not None
            assert get_node(entity_id).name == "received-by-batch"
        assert Batch.objects.get(entity_id=result.batch_id).actor_id == actor.pk

    def test_grift_import(self):
        sync.sync_auth()
        actor = get_builtin_actor(RECEIVER)
        batch_id = str(uuid.uuid7())
        set_caller_context(None)
        with acting_as(actor):
            result = grift_import(_grift_document(batch_id, "received-by-grift"))
        assert result.success, result.errors
        assert Batch.objects.get(entity_id=batch_id).actor_id == actor.pk
