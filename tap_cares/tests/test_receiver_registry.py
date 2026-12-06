"""The receiver registry and the Receiver node (req-tap-cares-receiver-shape, -class, -node, -protocol-7)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from django.core.exceptions import ImproperlyConfigured

from tap.pytest_harness import isolated_registry
from tap_auth import sync
from tap_cares.models import Receiver
from tap_cares.receivers.base import NO_REQUIRED_SETTINGS, NO_SECRETS, NO_SERVED_CODE, NO_SELF_TEST, ReceiverBase
from tap_cares.receivers.registry import (
    receiver_class_problems,
    receiver_registry,
    reconcile_receiver_nodes,
    register_receiver,
)
from tap_cares.registry import action_registry, collector_registry, emitter_registry, register_action
from tap_cares.tests import receiver_kit as kit
from tap_cares.tests.receiver_kit import SCOPE, WRITE_KEY, WriteReceiver


@pytest.fixture
def empty() -> Iterator[None]:
    with isolated_registry(receiver_registry):
        yield


def _register(cls: type, key: str = "k", **kw: Any) -> None:
    register_receiver(key, cls, scope=SCOPE, name=kw.pop("name", "A receiver"), description="d", **kw)


class _Bare(ReceiverBase):
    def handle(self, ctx: Any) -> None:
        return None


# ---------------------------------------------------------------------------
# The class contract (req-tap-cares-receiver-class)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-class-1")
def test_every_missing_declaration_is_named_at_once() -> None:
    problems = "; ".join(receiver_class_problems(_Bare))
    for name in ("RECEIVER_VERSION", "PROTOCOL", "PROTOCOL_CONFIG", "AUTHENTICATOR", "ROLE", "LABELS"):
        assert name in problems
    for choice in ("CONFIG_SCHEMA", "SECRET_KINDS", "self_test", "required_settings", "served_code"):
        assert choice in problems


@pytest.mark.spec("req-tap-cares-receiver-class-1")
def test_a_bad_label_and_an_inherited_version_are_refused() -> None:
    class Child(WriteReceiver):
        LABELS = frozenset({"Bad Label"})

    problems = "; ".join(receiver_class_problems(Child))
    assert "RECEIVER_VERSION" in problems
    assert "LABELS entries do not match" in problems


@pytest.mark.spec("req-tap-cares-receiver-class-2")
def test_both_halves_of_a_choice_are_refused() -> None:
    class Both(WriteReceiver):
        RECEIVER_VERSION = 1
        SECRET_KINDS: ClassVar[dict[str, str]] = {"k": "pkg:x.schema.json"}
        SECRETS = NO_SECRETS
        SELF_TEST = NO_SELF_TEST
        REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS
        SERVED_CODE = NO_SERVED_CODE

        @classmethod
        def self_test(cls, config: Any) -> Any:
            return None

        @classmethod
        def required_settings(cls) -> dict[str, object]:
            return {}

        @classmethod
        def served_code(cls, config: Any) -> list[Any]:
            return []

    problems = "; ".join(receiver_class_problems(Both))
    assert "both SECRET_KINDS and SECRETS" in problems
    assert "implements self_test and also declares SELF_TEST" in problems
    assert "implements required_settings and also declares REQUIRED_SETTINGS" in problems
    assert "implements served_code and also declares SERVED_CODE" in problems


@pytest.mark.spec("req-tap-cares-receiver-class-3")
@pytest.mark.spec("req-tap-cares-receiver-protocol-7")
def test_unknown_protocol_authenticator_and_role_are_refused() -> None:
    class Unknown(WriteReceiver):
        RECEIVER_VERSION = 1
        PROTOCOL = "gopher"
        AUTHENTICATOR = "tap_auth.oauth_bearer"  # type: ignore[assignment]  # reserved, not shipped yet
        ROLE = "tap_viewer"  # exists, assignable to humans only

    problems = "; ".join(receiver_class_problems(Unknown))
    assert "PROTOCOL 'gopher' names no registered protocol handler" in problems
    assert "AUTHENTICATOR 'tap_auth.oauth_bearer' is not a core authenticator" in problems
    assert "ROLE 'tap_viewer' is not assignable to programs" in problems

    class NoSuchRole(WriteReceiver):
        RECEIVER_VERSION = 1
        ROLE = "no_such_role"

    assert any("not a role" in p for p in receiver_class_problems(NoSuchRole))


@pytest.mark.spec("req-tap-cares-receiver-class-4")
def test_a_protocol_config_failing_its_schema_names_the_path() -> None:
    class BadConfig(WriteReceiver):
        RECEIVER_VERSION = 1
        PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/Bad", "methods": ["POST", "FETCH"], "resource": False}

    problems = "; ".join(receiver_class_problems(BadConfig))
    assert "PROTOCOL_CONFIG fails the 'https' handler's schema" in problems
    assert "path:" in problems and "methods/1:" in problems


def test_a_deadline_or_overlap_is_refused() -> None:
    from datetime import timedelta

    class Bounded(WriteReceiver):
        RECEIVER_VERSION = 1
        DEADLINE = timedelta(seconds=5)

    assert any("declares no deadline" in p for p in receiver_class_problems(Bounded))


def test_the_test_receivers_are_valid() -> None:
    assert receiver_class_problems(WriteReceiver) == []
    assert receiver_class_problems(kit.SessionReceiver) == []


# ---------------------------------------------------------------------------
# Registration (req-tap-cares-receiver-shape-2, -node-4)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-shape-2")
def test_register_receiver_writes_only_the_receiver_registry(empty: None) -> None:
    with isolated_registry(collector_registry, emitter_registry, action_registry):
        _register(WriteReceiver, "write")
        assert receiver_registry.keys() == [WRITE_KEY]
        assert collector_registry.keys() == emitter_registry.keys() == action_registry.keys() == []
        assert receiver_registry.get(WRITE_KEY).cls is WriteReceiver


@pytest.mark.spec("req-tap-cares-receiver-shape-2")
def test_a_key_another_kind_holds_is_refused(empty: None) -> None:
    from tap_cares.tests.fakes import FixedAction

    with isolated_registry(action_registry):
        register_action("write", FixedAction, scope=SCOPE, name="An action", description="d")
        with pytest.raises(ImproperlyConfigured, match="already registered as action"):
            _register(WriteReceiver, "write")


@pytest.mark.spec("req-tap-cares-receiver-node-4")
def test_path_collisions_are_refused_naming_both(empty: None) -> None:
    _register(WriteReceiver, "write")

    class SamePath(WriteReceiver):
        RECEIVER_VERSION = 1

    with pytest.raises(ImproperlyConfigured, match=r"path '/rcv-test' collides with receiver .*write's path '/rcv-test'"):
        _register(SamePath, "same")

    class OnTheApi(WriteReceiver):
        RECEIVER_VERSION = 1
        PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/api", "methods": ["POST"], "resource": False}

    with pytest.raises(ImproperlyConfigured, match=r"path '/api' collides with the reserved prefix '/api'"):
        _register(OnTheApi, "api")


def test_a_class_registers_under_one_key(empty: None) -> None:
    _register(WriteReceiver, "write")
    with pytest.raises(ImproperlyConfigured, match="registered under one key"):
        _register(WriteReceiver, "again")


# ---------------------------------------------------------------------------
# The Receiver node (req-tap-cares-receiver-node-1, -2)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-node-1")
def test_registration_writes_nothing_and_reconcile_writes_one_node(empty: None) -> None:
    sync.sync_auth()
    before = Receiver.all_objects.count()
    _register(WriteReceiver, "write", name="Write")
    assert Receiver.all_objects.count() == before
    assert reconcile_receiver_nodes() == {"created": 1, "updated": 0, "unchanged": 0}
    node = Receiver.objects.get(receiver_registry=WRITE_KEY)
    assert (node.name, node.protocol, node.role, node.receiver_version, node.actor_username) == (
        "Write",
        "https",
        "tap_cares.receiver",
        1,
        "tap_cares.receiver",
    )
    assert node.protocol_config == WriteReceiver.PROTOCOL_CONFIG
    assert node.authenticator == "tap_cares.tests.receiver_kit.HeaderAuthenticator"


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-receiver-node-2")
def test_reconcile_is_idempotent_and_patches_drift(empty: None) -> None:
    sync.sync_auth()
    _register(WriteReceiver, "write", name="Write")
    reconcile_receiver_nodes()
    assert reconcile_receiver_nodes() == {"created": 0, "updated": 0, "unchanged": 1}
    with isolated_registry(receiver_registry):
        _register(WriteReceiver, "write", name="Write, renamed")
        assert reconcile_receiver_nodes() == {"created": 0, "updated": 1, "unchanged": 0}
    assert Receiver.objects.filter(receiver_registry=WRITE_KEY).count() == 1
    assert Receiver.objects.get(receiver_registry=WRITE_KEY).name == "Write, renamed"
