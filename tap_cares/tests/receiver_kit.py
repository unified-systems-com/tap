"""Test receivers, a test authenticator, and the way a test makes a receiver serve.

A test makes a receiver serve exactly as an operator does (req-tap-cares-receiver-activation): its
plugin's seed writes its one run configuration with the limits the test names, and an operator
holding ``cares.activate_receivers`` activates it through the one writer, ``activate_receiver``
(:func:`serving`). There is no test seam in the serving decision.
"""

from __future__ import annotations

import io
import json
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, ClassVar

from tap.pytest_harness import isolated_registry
from tap_cares.receivers.base import (
    NO_REQUIRED_SETTINGS,
    NO_SECRETS,
    NO_SELF_TEST,
    NO_SERVED_CODE,
    NOT_CONFIGURABLE,
    Authenticator,
    InboundRequest,
    ReceiverBase,
)
from tap_cares.receivers.registry import receiver_registry, register_receiver
from tap_grid.grift.upgrade import build_header

SCOPE = "tap_cares.tests.rcv"
SENDER_HEADER = "x-test-sender"
#: The one sender the test authenticator accepts. Not a credential: a fixed test identity.
GOOD_SENDER = "sender-one"
GATE_LOGGER = "tap_cares.receivers.gate"

#: Calls the test authenticator and handlers saw, reset per test by the ``receivers`` fixture.
CALLS: dict[str, int] = {"authenticate": 0, "handle": 0}


class HeaderAuthenticator(Authenticator):
    """A receiver's own authenticator: the sender named in one header, compared with a fixed value."""

    WWW_AUTHENTICATE: ClassVar[str] = 'TestSender realm="rcv"'

    def authenticate(self, request: InboundRequest, ctx: Any) -> None:
        CALLS["authenticate"] += 1
        CALLS["saw_cookie"] = int("cookie" in request.headers)
        sender = request.headers.get(SENDER_HEADER)
        if sender is None:
            ctx.authn_failed("missing")
        elif sender == GOOD_SENDER:
            ctx.authenticated("external", GOOD_SENDER, credential_handle="key-1")
        elif sender == "say-nothing":
            return
        elif sender == "say-both":
            ctx.authn_failed("bad_signature")
            ctx.authenticated("external", GOOD_SENDER)
        else:
            ctx.authn_failed("bad_signature")


class _Declared(ReceiverBase):
    """Every declaration a test receiver shares; each concrete one adds RECEIVER_VERSION and its path."""

    PROTOCOL = "https"
    ROLE = "tap_cares.receiver"
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SECRETS = NO_SECRETS
    SELF_TEST = NO_SELF_TEST
    REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS
    SERVED_CODE = NO_SERVED_CODE
    LABELS = frozenset({"ingest", "bad_shape", "read_node"})

    #: What the handler does, set per test: a callable taking (receiver, ctx).
    behaviour: ClassVar[Callable[[Any, Any], None] | None] = None

    def handle(self, ctx: Any) -> None:
        CALLS["handle"] += 1
        behaviour = type(self).behaviour
        if behaviour is None:
            ctx.answer(204, content_type="text/plain")
            return
        behaviour(self, ctx)  # pylint: disable=not-callable  # None was handled above


class WriteReceiver(_Declared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-test", "methods": ["POST"], "resource": False}
    AUTHENTICATOR = HeaderAuthenticator


class SessionReceiver(_Declared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-session", "methods": ["GET", "POST"], "resource": False}
    AUTHENTICATOR = "tap_auth.session"


WRITE_KEY = f"{SCOPE}:write"
SESSION_KEY = f"{SCOPE}:session"


@contextmanager
def registered() -> Iterator[None]:
    """Both test receivers registered, in a receiver registry of their own."""
    with isolated_registry(receiver_registry):
        register_receiver("write", WriteReceiver, scope=SCOPE, name="Test write receiver", description="d")
        register_receiver("session", SessionReceiver, scope=SCOPE, name="Test session receiver", description="d")
        yield


#: The operator a test activates receivers as: a human holding ``cares.activate_receivers`` (and
#: ``cares.configure`` with ``grid.write``, to edit a configurable receiver's configuration).
OPERATOR = "rcv-operator"


def operator() -> Any:
    """The test operator, created on first use (after ``sync_auth``, which mints the capabilities)."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    from tap_auth import capabilities as caps
    from tap_auth.models import Capability

    user_model = get_user_model()
    user = user_model.objects.filter(username=OPERATOR).first()
    if user is not None:
        return user
    user = user_model.objects.create_user(username=OPERATOR)
    group = Group.objects.create(name=f"grp-{OPERATOR}")
    content_type = ContentType.objects.get_for_model(Capability)
    for name in ("cares.activate_receivers", "cares.configure", "grid.read", "grid.write"):
        group.permissions.add(Permission.objects.get(content_type=content_type, codename=caps.codename_for(name)))
    user.groups.add(group)
    return user


def seed_configuration(key: str, *, limits: dict[str, Any] | None, secret_ref: str = "") -> Any:
    """Write receiver ``key``'s one not-configurable run configuration as its plugin's seed would.

    Created on first use, its ``receiver_limits`` replaced after; written inside the plugin's seed
    scope (``tap_grid.seed_scope``), so the not-configurable write rule holds as in production.
    """
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Receiver, RunConfiguration
    from tap_cares.receivers.activation import configuration_of
    from tap_grid.caller_context import CallerContext
    from tap_grid.seed_scope import plugin_seed_scope
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    receiver = Receiver.objects.get(receiver_registry=key)
    existing = configuration_of(receiver)
    if existing is not None:
        config_id = existing.entity_id
        payload = {"receiver_limits": limits, "secret_ref": secret_ref}
        ops = [WriteOperation(verb="patch_node", target=config_id, payload=payload)]
    else:
        config_id = uuid.uuid7()
        ops = [
            WriteOperation(
                verb="create_node",
                type_slug="run_configuration",
                entity_id=config_id,
                payload={
                    "name": key,
                    "configurability": "not_configurable",
                    "settings": {},
                    "receiver_limits": limits,
                    "secret_ref": secret_ref,
                },
            ),
            WriteOperation(
                verb="create_edge", from_target=config_id, to_target=receiver.entity_id, edge_type="CONFIGURES"
            ),
        ]
    actor = get_builtin_actor(BOOTLOADER)
    with acting_as(actor), plugin_seed_scope(key.split(":", 1)[0]):
        result = write_batch(
            ops,
            caller_context=CallerContext(user=actor),
            batch_name=f"test seed: {key}",
            batch_description="The configuration a receiver's plugin seed would ship (tap_cares tests)",
        )
    if not result.success:
        raise AssertionError(f"seeding {key}'s configuration failed: {[r.errors for r in result.results]}")
    return RunConfiguration.objects.get(entity_id=config_id)


def activate(key: str, *, max_body_bytes: int) -> Any:
    """Seed ``key``'s configuration with the body limit and activate it through the one writer; the configuration."""
    from tap_auth.actors import acting_as
    from tap_cares.services import activate_receiver

    config = seed_configuration(key, limits={"max_body_bytes": max_body_bytes})
    with acting_as(operator()):
        activate_receiver(config.entity_id)
    return config


def deactivate(key: str) -> None:
    """Deactivate ``key`` through the one writer."""
    from tap_auth.actors import acting_as
    from tap_cares.models import Receiver
    from tap_cares.receivers.activation import configuration_of
    from tap_cares.services import deactivate_receiver

    config = configuration_of(Receiver.objects.get(receiver_registry=key))
    assert config is not None
    with acting_as(operator()):
        deactivate_receiver(config.entity_id)


@contextmanager
def serving(*keys: str, max_body_bytes: int) -> Iterator[None]:
    """Make ``keys`` serve with the given body limit, activated through the real writer; deactivated after.

    No seam: each receiver's configuration is seeded and activated by an operator holding
    ``cares.activate_receivers``, as in production (req-tap-cares-receiver-activation). A test body
    that raises leaves the receivers active; its database is rolled back with the test.
    """
    for key in keys:
        activate(key, max_body_bytes=max_body_bytes)
    yield
    for key in keys:
        deactivate(key)


def body_extra(body: bytes) -> dict[str, Any]:
    """Environ for a test-client request whose ``wsgi.input`` is a plain stream.

    Django's test ``FakePayload`` refuses a read longer than the body, and the gate's reader asks
    for ``max_body_bytes + 1`` bytes, as it does of gunicorn's stream.
    """
    return {"wsgi.input": io.BytesIO(body), "CONTENT_LENGTH": str(len(body))}


def post(client: Any, path: str, body: bytes = b"{}", *, sender: str | None = GOOD_SENDER, **extra: Any) -> Any:
    headers = {f"HTTP_{SENDER_HEADER.upper().replace('-', '_')}": sender} if sender is not None else {}
    return client.generic(
        "POST", path, data=body, content_type="application/json", **headers, **body_extra(body), **extra
    )


def get(client: Any, path: str, **extra: Any) -> Any:
    return client.get(path, **body_extra(b""), **extra)


def records(caplog: Any) -> list[dict[str, Any]]:
    """Every reception record the gate logged, as its message data, in order."""
    return [
        dict(r.message_data)
        for r in caplog.records
        if r.name == GATE_LOGGER and getattr(r, "message_code", None) == "tap_cares.reception"
    ]


def finished(caplog: Any) -> list[dict[str, Any]]:
    return [r for r in records(caplog) if r["record"] == "finished"]


def node_document(*names: str, batches: int = 1) -> dict[str, Any]:
    """A GRIFT document of ``batches`` batches, each writing one grid fixture node per name."""
    document: dict[str, Any] = {"metadata": {}, "_reserved": {}, "batches": []}
    for b in range(batches):
        document["batches"].append(
            {
                "batch_entity": {
                    "entity_id": str(uuid.uuid7()),
                    "entity_type": "batch",
                    "name": f"reception batch {b}",
                    "dimensions": {},
                },
                "batch_node": {"source": "tests", "name": f"reception batch {b}", "description": "d"},
                "nodes": [
                    {
                        "entity": {
                            "entity_id": str(uuid.uuid7()),
                            "entity_type": "grid_fixtures__node",
                            "name": f"{name}-{b}",
                            "dimensions": {"tap.graph": "test"},
                        },
                        "node": {"name": f"{name}-{b}"},
                    }
                    for name in names
                ],
                "edges": [],
            }
        )
    document["metadata"] = build_header(document, unversioned=True)
    return document


def bad_document() -> dict[str, Any]:
    """One batch the importer rejects: an unknown node type."""
    document = node_document("rejected")
    document["batches"][0]["nodes"][0]["entity"]["entity_type"] = "grid_fixtures__no_such_type"
    document["metadata"] = build_header(document, unversioned=True)
    return document


def json_body(value: Any) -> bytes:
    return json.dumps(value).encode()


def capture(caplog: Any) -> None:
    caplog.set_level(logging.INFO, logger=GATE_LOGGER)
