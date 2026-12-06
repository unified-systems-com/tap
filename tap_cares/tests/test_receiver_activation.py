"""Receiver activation and health (req-tap-cares-receiver-activation-1..8).

Every receiver here serves only because an operator holding ``cares.activate_receivers`` activated
it through the one writer (``tap_cares.services.reception``); nothing replaces the serving decision.
A "deploy" is a change to the code on disk followed by ``forget_code_identity()``, which stands for
the new process a deploy starts: a process serves the code it loaded.
"""

from __future__ import annotations

import importlib
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client

from tap.pytest_harness import isolated_registry
from tap.pytest_harness import make_admin_user as _make_admin_user
from tap_auth import sync
from tap_auth.actors import acting_as
from tap_cares.models import Receiver, RunConfiguration
from tap_cares.receivers import activation
from tap_cares.receivers.base import (
    NO_REQUIRED_SETTINGS,
    NO_SECRETS,
    NO_SELF_TEST,
    NO_SERVED_CODE,
    NOT_CONFIGURABLE,
    UNSET,
    CodeIdentity,
    ReceiverBase,
)
from tap_cares.receivers.registry import receiver_registry, reconcile_receiver_nodes, register_receiver
from tap_cares.receivers.serving import resolve_serving
from tap_cares.services import activate_receiver, deactivate_receiver, reload_receiver
from tap_cares.services.reception import ACTIVATE_RECEIVER_AUDIT_KEY, ACTIVATE_RECEIVER_BATCH_SOURCE, ActivationRefused
from tap_cares.tests import receiver_kit as kit
from tap_cares.tests.fakes import FAKE_EMITTER_ENVELOPE_KIND, FAKE_EMITTER_ENVELOPE_SCHEMA
from tap_cares.tests.receiver_kit import CALLS, SCOPE, WRITE_KEY, WriteReceiver, capture, finished, post
from tap_grid.models import Batch

pytestmark = pytest.mark.django_db

LIMIT = 1024


# ---------------------------------------------------------------------------
# Test receivers of this module
# ---------------------------------------------------------------------------


GREETING_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/rcv_configured.schema.json",
    "type": "object",
    "required": ["greeting"],
    "properties": {"greeting": {"type": "string", "minLength": 1, "title": "Greeting"}},
    "additionalProperties": False,
}

#: The required settings ``DependentReceiver`` reports, set per test.
DEPENDENCIES: dict[str, Any] = {}
#: What ``SelfTestedReceiver``'s self-test reports, set per test.
SELF_TEST: dict[str, str] = {"status": "ready"}
#: The package ``ServedReceiver`` serves and the release it names, set per test.
SERVED: dict[str, Any] = {"module": "", "release": "1.0"}


class _Shared(ReceiverBase):
    """What this module's receivers share; each adds its version, its path and its configuration choice."""

    PROTOCOL = "https"
    ROLE = "tap_cares.receiver"
    AUTHENTICATOR = kit.HeaderAuthenticator
    SECRETS = NO_SECRETS
    SELF_TEST = NO_SELF_TEST
    REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS
    SERVED_CODE = NO_SERVED_CODE
    LABELS = frozenset({"ingest"})

    def handle(self, ctx: Any) -> None:
        CALLS["handle"] = CALLS.get("handle", 0) + 1
        behaviour = HANDLERS.get(type(self).__name__)
        if behaviour is not None:
            behaviour(self, ctx)
            return
        greeting = (self.config.settings.get("greeting") if self.config is not None else None) or "none"
        ctx.answer(200, greeting.encode(), content_type="text/plain")


#: A per-test handler by receiver class name; the default answers the bound greeting.
HANDLERS: dict[str, Any] = {}


class ConfiguredReceiver(_Shared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-config", "methods": ["POST"], "resource": False}
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = GREETING_SCHEMA
    CONFIG_SCHEMA_VERSION = 1


class DependentReceiver(_Shared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-deps", "methods": ["POST"], "resource": False}
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    REQUIRED_SETTINGS = None

    @classmethod
    def required_settings(cls) -> dict[str, object]:
        return dict(DEPENDENCIES)


class SelfTestedReceiver(_Shared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-selftest", "methods": ["POST"], "resource": False}
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SELF_TEST = None

    @classmethod
    def self_test(cls, config: Any) -> Any:
        from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult

        return CollectorSelfTestResult(
            status=CollectorReadinessStatus(SELF_TEST["status"]), summary="test", checked_at=datetime.now(UTC)
        )


class ServedReceiver(_Shared):
    RECEIVER_VERSION = 1
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-served", "methods": ["POST"], "resource": False}
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SERVED_CODE = None

    @classmethod
    def served_code(cls, config: Any) -> list[CodeIdentity]:
        from tap_cares.run_record import source_hash

        # The test's own temporary package, named by this module's SERVED dict; no request input.
        name = SERVED["module"]
        module = importlib.import_module(name)  # nosemgrep
        named = "" if SERVED.get("unhashed") else source_hash(module.Piece)
        return [CodeIdentity(owner="rcv_served", release=SERVED["release"], source_hash=named)]


class SecretReceiver(ReceiverBase):
    """Answers with the credential it was handed, so a test can see which envelope a request got."""

    RECEIVER_VERSION = 1
    PROTOCOL = "https"
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-secret", "methods": ["POST"], "resource": False}
    AUTHENTICATOR = kit.HeaderAuthenticator
    ROLE = "tap_cares.receiver"
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SECRET_KINDS: ClassVar[dict[str, str]] = {FAKE_EMITTER_ENVELOPE_KIND: FAKE_EMITTER_ENVELOPE_SCHEMA}
    SELF_TEST = NO_SELF_TEST
    REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS
    SERVED_CODE = NO_SERVED_CODE
    LABELS = frozenset()

    def handle(self, ctx: Any) -> None:
        assert self.config is not None
        ctx.answer(200, str(self.config.secret_data.get("token", "")).encode(), content_type="text/plain")


CONFIGURED_KEY = f"{SCOPE}:configured"
DEPENDENT_KEY = f"{SCOPE}:dependent"
SELF_TESTED_KEY = f"{SCOPE}:selftested"
SERVED_KEY = f"{SCOPE}:served"
ENVELOPE_RECEIVER_KEY = f"{SCOPE}:secret"
#: The envelope SecretReceiver's configuration names: in its own plugin scope.
ENVELOPE_REF = f"{SCOPE}:inbound"


def _load_envelope(
    token: str | None, *, kind: str = FAKE_EMITTER_ENVELOPE_KIND, data: dict[str, Any] | None = None
) -> None:
    """Load (or, with None, unload) the receiver's envelope in the secret registry, as a rotation would.

    ``kind`` and ``data`` stand for a reprovisioning that left another kind, or data its kind refuses,
    at the same reference.
    """
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    current = secret_registry.all()
    scope, _, key = ENVELOPE_REF.rpartition(":")
    if token is None:
        current.get(scope, {}).pop(key, None)
    else:
        body = data if data is not None else {"token": token, "base_url": "https://destination.invalid"}
        current.setdefault(scope, {})[key] = Secret(
            SecretRef(scope=scope, key=key), kind, "test", body, {}, Path("/dev/null")
        )
    secret_registry._reset_for_testing(current)


@pytest.fixture
def rcv(tmp_path: Path) -> Iterator[None]:
    sync.sync_auth()
    CALLS.clear()
    CALLS.update({"authenticate": 0, "handle": 0})
    HANDLERS.clear()
    WriteReceiver.behaviour = None
    DEPENDENCIES.clear()
    SELF_TEST["status"] = "ready"
    package = tmp_path / "rcv_served_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "piece.py").write_text("class Piece:\n    VALUE = 1\n")
    (tmp_path / "rcv_other_pkg").mkdir()
    (tmp_path / "rcv_other_pkg" / "__init__.py").write_text("")
    sys.path.insert(0, str(tmp_path))
    SERVED.update({"module": "rcv_served_pkg.piece", "release": "1.0", "unhashed": False})
    activation.forget_code_identity()
    from tap_cares.secrets.registry import secret_registry

    saved_secrets = secret_registry.all()
    with isolated_registry(receiver_registry):
        register_receiver("write", WriteReceiver, scope=SCOPE, name="Test write receiver", description="d")
        for key, cls in (
            ("configured", ConfiguredReceiver),
            ("dependent", DependentReceiver),
            ("selftested", SelfTestedReceiver),
            ("served", ServedReceiver),
            ("secret", SecretReceiver),
        ):
            register_receiver(key, cls, scope=SCOPE, name=f"Test {key} receiver", description="d")
        reconcile_receiver_nodes()
        yield
    secret_registry._reset_for_testing(saved_secrets)
    sys.path.remove(str(tmp_path))
    for name in [m for m in sys.modules if m.startswith(("rcv_served_pkg", "rcv_other_pkg"))]:
        del sys.modules[name]
    activation.forget_code_identity()
    WriteReceiver.behaviour = None


def _node(key: str) -> Receiver:
    return cast("Receiver", Receiver.objects.get(receiver_registry=key))


def _configure(greeting: str, *, limits: dict[str, Any] | None) -> RunConfiguration:
    from tap_cares.services import create_run_configuration

    with acting_as(kit.operator()):
        return create_run_configuration(
            component=CONFIGURED_KEY, name="configured", settings={"greeting": greeting}, receiver_limits=limits
        )


def _edit(config: RunConfiguration, **fields: Any) -> None:
    from tap_cares.services import update_run_configuration

    with acting_as(kit.operator()):
        update_run_configuration(config.entity_id, **fields)


def _as_operator(verb: Any, config: RunConfiguration) -> dict[str, Any]:
    with acting_as(kit.operator()):
        return verb(config.entity_id)  # type: ignore[no-any-return]


def _post(path: str, body: bytes = b"{}") -> Any:
    return post(Client(), path, body)


# ---------------------------------------------------------------------------
# -1 Installs inactive
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-1")
def test_a_receiver_installs_inactive_and_its_health_says_why(rcv: None) -> None:
    node = _node(WRITE_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_NO_CONFIGURATION)
    config = kit.seed_configuration(WRITE_KEY, limits={"max_body_bytes": LIMIT})
    assert config.desired_state == "inactive" and config.activated_history_id is None
    assert resolve_serving(receiver_registry.get(WRITE_KEY)).reason == "inactive"
    assert _post("/rcv-test").status_code == 302  # unmounted: the login redirect


@pytest.mark.spec("req-tap-cares-receiver-activation-1")
@pytest.mark.parametrize("field", ["desired_state", "activated_history_id"])
def test_a_seed_carrying_an_activation_field_is_refused(rcv: None, field: str) -> None:
    from tap_auth.actors import BOOTLOADER, get_builtin_actor
    from tap_grid.caller_context import CallerContext
    from tap_grid.seed_scope import plugin_seed_scope
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    config_id = uuid.uuid7()
    value: Any = "active" if field == "desired_state" else 1
    ops = [
        WriteOperation(
            verb="create_node",
            type_slug="run_configuration",
            entity_id=config_id,
            payload={"name": "seeded", "configurability": "not_configurable", "settings": {}, field: value},
        ),
        WriteOperation(
            verb="create_edge", from_target=config_id, to_target=_node(WRITE_KEY).entity_id, edge_type="CONFIGURES"
        ),
    ]
    actor = get_builtin_actor(BOOTLOADER)
    with acting_as(actor), plugin_seed_scope(SCOPE):
        result = write_batch(ops, caller_context=CallerContext(user=actor), batch_name="seed", batch_description="d")
    assert not result.success
    assert "written only by activate_receiver" in str([e.message for r in result.results for e in r.errors])


@pytest.mark.spec("req-tap-cares-receiver-activation-1")
def test_the_seed_guard_refuses_a_bundle_carrying_an_activation_field(rcv: None, tmp_path: Path) -> None:
    import json
    from types import SimpleNamespace

    from tap_cares.seed_guard import seed_problems

    config_id = str(uuid.uuid7())
    node = {
        "entity": {"entity_id": config_id, "entity_type": "run_configuration"},
        "node": {"configurability": "not_configurable", "desired_state": "inactive"},
    }
    edge = {
        "edge": {
            "edge_type": "CONFIGURES",
            "from_entity_id": config_id,
            "to_key": {"entity_type": "receiver", "key": {"receiver_registry": WRITE_KEY}},
        }
    }
    (tmp_path / "seed.grift.json").write_text(json.dumps({"batches": [{"nodes": [node], "edges": [edge]}]}))
    plugin = SimpleNamespace(
        manifest=SimpleNamespace(
            slug=SCOPE, plugin_root=tmp_path, grift=[SimpleNamespace(name="seed", path="seed.grift.json")]
        )
    )
    problems = seed_problems([plugin])
    assert any("activation field(s) desired_state" in p for p in problems), problems
    assert not any("natural key" in p or "no installed plugin" in p for p in problems), problems


# ---------------------------------------------------------------------------
# -2 One writer, gated, audited
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_activation_is_audited_on_its_own_batch(rcv: None) -> None:
    config = kit.seed_configuration(WRITE_KEY, limits={"max_body_bytes": LIMIT})
    prior = activation.latest_history_id(config.entity_id)
    record = _as_operator(activate_receiver, config)
    batch = Batch.objects.get(entity_id=record["batch"])
    assert batch.source == ACTIVATE_RECEIVER_BATCH_SOURCE
    audit = batch.metadata[ACTIVATE_RECEIVER_AUDIT_KEY]
    assert audit["operator"] == kit.OPERATOR and audit["receiver"] == WRITE_KEY and audit["mode"] == "on"
    assert audit["before"]["desired_state"] == "inactive"
    assert audit["after"]["desired_state"] == "active"
    assert audit["after"]["activated_history_id"] == prior  # the prior-row rule arming uses
    assert audit["after"]["activated_receiver_version"] == 1 and audit["after"]["activated_source_hash"]
    off = _as_operator(deactivate_receiver, config)
    assert Batch.objects.get(entity_id=off["batch"]).metadata[ACTIVATE_RECEIVER_AUDIT_KEY]["mode"] == "off"
    stored = RunConfiguration.objects.get(entity_id=config.entity_id)
    assert stored.desired_state == "inactive" and stored.activated_history_id == prior  # binding kept, as disarm keeps


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_only_the_writer_writes_the_activation_fields(rcv: None) -> None:
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    admin = _make_admin_user("rcv-admin-writer")  # holds every capability, cares.activate_receivers included
    with acting_as(admin):
        result = write_batch(
            [WriteOperation(verb="patch_node", target=config.entity_id, payload={"desired_state": "active"})],
            caller_context=CallerContext(user=admin),
            batch_name="direct",
            batch_description="d",
        )
    assert not result.success
    assert "written only by activate_receiver" in str([e.message for r in result.results for e in r.errors])
    assert RunConfiguration.objects.get(entity_id=config.entity_id).desired_state == "inactive"


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_the_writer_is_gated_and_no_program_actor_holds_the_capability(rcv: None) -> None:
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    from tap_auth import capabilities as caps
    from tap_auth import policy
    from tap_auth.errors import AuthzError
    from tap_auth.models import Capability
    from tap_grid.caller_context import CallerContext

    config = kit.seed_configuration(WRITE_KEY, limits={"max_body_bytes": LIMIT})
    reader = get_user_model().objects.create_user(username="rcv-reader")
    group = Group.objects.create(name="grp-rcv-reader")
    group.permissions.add(
        Permission.objects.get(
            content_type=ContentType.objects.get_for_model(Capability), codename=caps.codename_for("grid.read")
        )
    )
    reader.groups.add(group)
    for verb in (activate_receiver, reload_receiver, deactivate_receiver):
        with acting_as(reader), pytest.raises(AuthzError):
            verb(config.entity_id)
    assert RunConfiguration.objects.get(entity_id=config.entity_id).desired_state == "inactive"
    from tap.pytest_harness import _tap_test_key

    # Every program actor auth sync mints, less the test harness's own `tap_test`, a test-only built-in.
    programs = list(get_user_model().objects.filter(user_kind="program").exclude(tap_builtin_key=_tap_test_key()))
    assert programs, "auth sync minted the program actors"
    for actor in programs:
        assert not policy.can(CallerContext(user=actor), "cares.activate_receivers"), actor.username


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_the_command_switches_as_the_named_operator(rcv: None) -> None:
    config = kit.seed_configuration(WRITE_KEY, limits={"max_body_bytes": LIMIT})
    out = StringIO()
    call_command("activate_receiver", str(config.entity_id), "--on", "--as", kit.operator().username, stdout=out)
    assert "ACTIVE" in out.getvalue() and WRITE_KEY in out.getvalue()
    assert _post("/rcv-test").status_code == 204
    call_command("activate_receiver", str(config.entity_id), "--off", "--as", kit.operator().username, stdout=out)
    assert _post("/rcv-test").status_code == 302


# ---------------------------------------------------------------------------
# -3 Code change stops, other changes stage; -7 the gate reads the bound row
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_a_code_change_makes_the_receiver_stale(rcv: None, caplog: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    capture(caplog)
    kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-test").status_code == 204
    monkeypatch.setattr(WriteReceiver, "RECEIVER_VERSION", 2)  # a deploy that changed the class's version
    response = _post("/rcv-test")
    assert response.status_code == 302  # treated as an unmounted path
    assert [(r["outcome"], r["reason"]) for r in finished(caplog)][-1] == ("inactive", "stale")
    node = _node(WRITE_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_ACTIVATION_STALE)
    assert CALLS["handle"] == 1


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_a_source_change_makes_the_receiver_stale(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    # A new process whose loaded code hashes differently: the class's own package changed.
    monkeypatch.setitem(activation._SOURCE_HASHES, WriteReceiver.__module__, "0" * 64)
    assert _post("/rcv-test").status_code == 302
    assert _node(WRITE_KEY).health_reason == activation.REASON_ACTIVATION_STALE


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
@pytest.mark.spec("req-tap-cares-receiver-activation-7")
@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_a_configuration_edit_is_staged_and_the_gate_serves_the_bound_row(rcv: None) -> None:
    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    assert _post("/rcv-config").content == b"hello"
    _edit(config, settings={"greeting": "changed"}, receiver_limits={"max_body_bytes": 4})
    response = _post("/rcv-config", b"{}" * 8)  # over the new limit, within the bound one
    assert (response.status_code, response.content) == (200, b"hello")  # the bound revision, never the latest
    node = _node(CONFIGURED_KEY)
    assert node.pending_reload is True
    assert set(node.pending_changes) == {"settings", "receiver_limits"}
    assert node.observed_health == "ok"  # serving, with a reload pending: two fields apart
    stored = RunConfiguration.objects.get(entity_id=config.entity_id)
    assert stored.desired_state == "active"
    # -5: the desired state is the configuration's, the health the receiver's; no field holds both.
    assert not {f.name for f in Receiver._meta.get_fields()} & {"desired_state"}
    assert not {f.name for f in RunConfiguration._meta.get_fields()} & {"observed_health", "pending_reload"}


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_a_required_setting_change_is_staged(rcv: None) -> None:
    DEPENDENCIES["bound_value"] = 5
    kit.activate(DEPENDENT_KEY, max_body_bytes=LIMIT)
    stored = activation.configuration_of(_node(DEPENDENT_KEY))
    assert stored is not None and stored.activated_dependencies == {"bound_value": 5}
    DEPENDENCIES["bound_value"] = 6
    assert _post("/rcv-deps").status_code == 200  # still serving, under the bound value
    activation.refresh_health(receiver_registry.get(DEPENDENT_KEY))
    node = _node(DEPENDENT_KEY)
    assert node.pending_reload is True and node.pending_changes == [activation.STAGED_REQUIRED_SETTINGS]


# ---------------------------------------------------------------------------
# -6 Reload moves the binding atomically
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-6")
def test_reload_moves_the_binding_and_an_in_flight_request_keeps_the_old_one(rcv: None) -> None:
    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    _edit(config, settings={"greeting": "changed"})

    def reload_mid_request(receiver: Any, ctx: Any) -> None:
        _as_operator(reload_receiver, config)  # after step 1: this request keeps its snapshot
        ctx.answer(200, receiver.config.settings["greeting"].encode(), content_type="text/plain")

    HANDLERS["ConfiguredReceiver"] = reload_mid_request
    assert _post("/rcv-config").content == b"hello"
    HANDLERS.clear()
    assert _post("/rcv-config").content == b"changed"
    node = _node(CONFIGURED_KEY)
    assert node.pending_reload is False and node.pending_changes == []


@pytest.mark.spec("req-tap-cares-receiver-activation-6")
def test_a_reload_that_fails_a_check_changes_nothing(rcv: None) -> None:
    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    before = {
        f: getattr(RunConfiguration.objects.get(entity_id=config.entity_id), f)
        for f in RunConfiguration.ACTIVATION_FIELDS
    }
    _edit(config, settings={"greeting": "changed"}, receiver_limits=None)  # a staged edit that unsets the limit
    with pytest.raises(ActivationRefused) as refused:
        _as_operator(reload_receiver, config)
    assert any("receiver_limits" in reason and "max_body_bytes" in reason for reason in refused.value.reasons)
    after = {
        f: getattr(RunConfiguration.objects.get(entity_id=config.entity_id), f)
        for f in RunConfiguration.ACTIVATION_FIELDS
    }
    assert after == before
    assert _post("/rcv-config").content == b"hello"  # the old binding keeps serving


def test_reload_moves_only_an_active_binding(rcv: None) -> None:
    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    with pytest.raises(ActivationRefused, match="not active"):
        _as_operator(reload_receiver, config)


# ---------------------------------------------------------------------------
# -4 Refused while unready
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-4")
@pytest.mark.spec("req-tap-cares-receiver-limits-1")
def test_activation_is_refused_naming_every_reason(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    DEPENDENCIES["needed"] = UNSET
    config = kit.seed_configuration(DEPENDENT_KEY, limits=None)
    monkeypatch.setitem(activation._SOURCE_HASHES, DependentReceiver.__module__, "")
    with pytest.raises(ActivationRefused) as refused:
        _as_operator(activate_receiver, config)
    reasons = " | ".join(refused.value.reasons)
    assert "source hash cannot be computed" in reasons
    assert "receiver_limits" in reasons and "max_body_bytes" in reasons
    assert "required setting needed is unset" in reasons
    assert RunConfiguration.objects.get(entity_id=config.entity_id).desired_state == "inactive"
    assert _post("/rcv-deps").status_code == 302


@pytest.mark.spec("req-tap-cares-receiver-activation-4")
@pytest.mark.parametrize(
    ("status", "health", "reason"),
    # An inactive receiver is not serving, so it is never `degraded`: its refused self-test fails it.
    [("misconfigured", "failed", "self_test_misconfigured"), ("error", "failed", "self_test_error")],
)
def test_a_self_test_not_runnable_refuses_activation(rcv: None, status: str, health: str, reason: str) -> None:
    config = kit.seed_configuration(SELF_TESTED_KEY, limits={"max_body_bytes": LIMIT})
    SELF_TEST["status"] = status
    with pytest.raises(ActivationRefused, match="not runnable"):
        _as_operator(activate_receiver, config)
    node = _node(SELF_TESTED_KEY)
    assert (node.observed_health, node.health_reason, node.last_self_test) == (health, reason, status)
    SELF_TEST["status"] = "ready"
    _as_operator(activate_receiver, config)
    node = _node(SELF_TESTED_KEY)
    assert (node.observed_health, node.health_reason, node.last_self_test) == ("ok", "", "ready")


# ---------------------------------------------------------------------------
# -8 Served code bound
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-protocol-8")
def test_a_change_to_the_protocol_handler_stales_every_receiver_naming_it(
    rcv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap_cares.receivers.protocols import get_protocol_handler

    write = kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    kit.activate(SERVED_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-test").status_code == 204 and _post("/rcv-served").status_code == 200
    handler_module = get_protocol_handler("https").cls.__module__
    # A deploy that changed the handler's package, the receivers and their configurations unchanged.
    monkeypatch.setitem(activation._SOURCE_HASHES, handler_module, "f" * 64)
    monkeypatch.setattr(activation, "_HANDLER_IDENTITIES", {})  # the new process has not taken it yet
    assert _post("/rcv-test").status_code == 302 and _post("/rcv-served").status_code == 302
    _as_operator(reload_receiver, write)
    assert _post("/rcv-test").status_code == 204  # reload binds the new handler code
    assert _post("/rcv-served").status_code == 302  # still stale until its own reload


@pytest.mark.spec("req-tap-cares-receiver-activation-8")
def test_the_authenticators_code_is_bound_with_the_served_code(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """An authenticator in another module than its receiver is served code: a deploy that changes only
    the authenticator stales the binding, so the receiver stops serving until reload (#1757 review)."""
    served = kit.activate(SERVED_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-served").status_code == 200
    authenticator_module = kit.HeaderAuthenticator.__module__
    assert authenticator_module != ServedReceiver.__module__  # the receiver's own hash does not cover it
    # A deploy that changed only the authenticator's module; the receiver and its configuration unchanged.
    monkeypatch.setitem(activation._SOURCE_HASHES, authenticator_module, "f" * 64)
    monkeypatch.setattr(activation, "_AUTHENTICATOR_IDENTITIES", {})  # the new process has not taken it yet
    assert _post("/rcv-served").status_code == 302  # stale: treated as an unmounted path
    _as_operator(reload_receiver, served)
    assert _post("/rcv-served").status_code == 200  # reload binds the new authenticator code


def test_two_authenticator_classes_of_one_module_have_different_identities() -> None:
    """The identity names the class, not only its module: switching between two classes of one
    unchanged module still changes the digest (#1757 review)."""

    class Other(kit.HeaderAuthenticator):
        pass

    first = activation.authenticator_identity(kit.HeaderAuthenticator)
    second = activation.authenticator_identity(Other)
    assert first.source_hash and second.source_hash
    assert first.source_hash != second.source_hash


@pytest.mark.spec("req-tap-cares-receiver-activation-8")
def test_a_change_in_served_code_makes_the_receiver_stale_until_reload(rcv: None, tmp_path: Path) -> None:
    config = kit.activate(SERVED_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-served").status_code == 200
    # A change in a package the served code does not name, deployed: still serving.
    (tmp_path / "rcv_other_pkg" / "thing.py").write_text("X = 1\n")
    activation.forget_code_identity()
    assert _post("/rcv-served").status_code == 200
    # A change anywhere in the served package, deployed: stale, unmounted, failed.
    (tmp_path / "rcv_served_pkg" / "helper.py").write_text("Y = 2\n")
    activation.forget_code_identity()
    assert _post("/rcv-served").status_code == 302
    node = _node(SERVED_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_ACTIVATION_STALE)
    _as_operator(reload_receiver, config)
    assert _post("/rcv-served").status_code == 200
    assert _node(SERVED_KEY).observed_health == "ok"
    # A release bump of the served piece, deployed: stale again.
    SERVED["release"] = "1.1"
    activation.forget_code_identity()
    assert _post("/rcv-served").status_code == 302


# ---------------------------------------------------------------------------
# -5 Health is core's, written as the shared receiver actor
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_health_is_written_by_core_as_the_receiver_actor(rcv: None) -> None:
    kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    node = _node(WRITE_KEY)
    assert node.observed_health == "ok" and node.health_checked_at is not None
    last = Receiver.history.model.objects.filter(entity_id=node.entity_id).order_by("-history_id").first()
    assert last is not None
    batch = Batch.all_objects.get(entity_id=last.batch_id)
    assert batch.actor.username == "tap_cares.receiver"


# ---------------------------------------------------------------------------
# The sites that name the component kinds (no shared kind table, Q29a)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-shape-3")
def test_a_receivers_configuration_is_refused_as_a_schedule_target(rcv: None) -> None:
    from tap_cares.services import create_schedule
    from tap_grid.models import Edge

    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    admin = _make_admin_user("rcv-scheduler")
    with acting_as(admin), pytest.raises(Exception, match="req-tap-cares-receiver-shape-3"):
        create_schedule(name="never", cron_expression="*/5 * * * *", run_configuration=config)
    targeting = Edge.objects.filter(
        to_entity_id=config.entity_id, edge_type="SCHEDULED_TARGET", entity__deleted_at__isnull=True
    )
    assert not targeting.exists()


@pytest.mark.django_db(databases=["default", "search_readonly"])  # inspection runs a Gryphon read
@pytest.mark.spec("req-tap-ai-run-inspect-5")
def test_run_inspect_reads_a_reception_job_and_its_bound_revision(rcv: None, caplog: Any) -> None:
    from tap_cares.services.run_inspect import inspect_runs

    capture(caplog)
    config = kit.activate(WRITE_KEY, max_body_bytes=LIMIT)

    def writes(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(kit.node_document("inspected"))
        ctx.answer(201, b"", content_type="text/plain")

    WriteReceiver.behaviour = writes
    assert _post("/rcv-test").status_code == 201
    job_id = finished(caplog)[-1]["reception_job_id"]
    bound = RunConfiguration.objects.get(entity_id=config.entity_id)
    with acting_as(_make_admin_user("rcv-inspector")):
        [run] = inspect_runs(job_id=job_id)
    assert str(run.run_id) == job_id and run.run_type == "reception_job"
    assert (run.run_configuration_history_id, run.run_configuration_version) == (
        bound.activated_history_id,
        bound.activated_version,
    )


# ---------------------------------------------------------------------------
# #1757 review, round 1
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-7")
def test_the_envelope_is_resolved_per_request_so_a_rotation_takes_effect_at_once(rcv: None) -> None:
    """No secret material is held: a rotated envelope is used, and a revoked one refused, on the next request."""
    _load_envelope("first-canary")
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _as_operator(activate_receiver, config)
    assert _post("/rcv-secret").content == b"first-canary"
    _load_envelope("rotated-canary")  # the same scope:key, new material, no reload
    assert _post("/rcv-secret").content == b"rotated-canary"
    _load_envelope(None)  # revoked
    response = _post("/rcv-secret")
    assert response.status_code == 500 and b"canary" not in response.content


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_a_stale_receiver_is_unmounted_before_its_envelope_is_touched(
    rcv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Code identity is judged first: a stale receiver whose envelope is gone answers as unmounted, never 500."""
    _load_envelope("first-canary")
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _as_operator(activate_receiver, config)
    _load_envelope(None)
    monkeypatch.setattr(SecretReceiver, "RECEIVER_VERSION", 2)
    looked_up: list[Any] = []
    real = activation.build_config

    def watching(*args: Any, **kwargs: Any) -> Any:
        looked_up.append(kwargs.get("resolve_secret", True))
        return real(*args, **kwargs)

    monkeypatch.setattr(activation, "build_config", watching)
    assert _post("/rcv-secret").status_code == 302
    assert looked_up == []  # neither the configuration nor the envelope was built for a stale binding
    assert _node(ENVELOPE_RECEIVER_KEY).health_reason == activation.REASON_ACTIVATION_STALE


@pytest.mark.spec("req-tap-cares-receiver-activation-8")
def test_the_served_code_digest_follows_its_inputs_on_the_next_request(rcv: None) -> None:
    """What served_code reads (a release, a stored dispatch mapping) is judged per request, with no restart."""
    kit.activate(SERVED_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-served").status_code == 200
    SERVED["release"] = "1.1"  # changed in place; no forget_code_identity, no new process
    assert _post("/rcv-served").status_code == 302
    SERVED["release"] = "1.0"
    assert _post("/rcv-served").status_code == 200


@pytest.mark.spec("req-tap-cares-receiver-activation-6")
def test_reload_replaces_the_bound_dependencies_whole(rcv: None) -> None:
    DEPENDENCIES.update({"kept": 1, "dropped": 2})
    config = kit.activate(DEPENDENT_KEY, max_body_bytes=LIMIT)
    del DEPENDENCIES["dropped"]  # a dependency the receiver no longer declares
    record = _as_operator(reload_receiver, config)
    stored = RunConfiguration.objects.get(entity_id=config.entity_id)
    assert stored.activated_dependencies == {"kept": 1}
    assert stored.activated_dependencies == record["after"]["activated_dependencies"]
    assert stored.activated_dependencies_digest == activation.dependencies_digest({"kept": 1})


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_an_edit_through_the_generic_write_path_sets_pending_reload(
    rcv: None, django_capture_on_commit_callbacks: Any
) -> None:
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    assert _node(CONFIGURED_KEY).pending_reload is False
    operator = kit.operator()
    with django_capture_on_commit_callbacks(execute=True), acting_as(operator):
        result = write_batch(
            [
                WriteOperation(
                    verb="replace_node",
                    target=config.entity_id,
                    payload={"name": "configured", "configurability": "configurable", "settings": {"greeting": "x"}},
                    absent="keep",
                )
            ],
            caller_context=CallerContext(user=operator),
            batch_name="generic edit",
            batch_description="an edit that is not the configuration service's",
        )
    assert result.success, [r.errors for r in result.results]
    node = _node(CONFIGURED_KEY)
    assert node.pending_reload is True and node.pending_changes == ["settings"]


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_only_core_writes_the_health_fields(rcv: None) -> None:
    from tap_auth.actors import RECEIVER, get_builtin_actor
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    node = _node(WRITE_KEY)
    # The receiver actor itself (what a receiver's handler runs as for a no-user sender), on the
    # trusted-internal path, but outside core's health writer: still refused.
    actor = get_builtin_actor(RECEIVER)
    with acting_as(actor):
        result = write_batch(
            [WriteOperation(verb="patch_node", target=node.entity_id, payload={"observed_health": "ok"})],
            caller_context=CallerContext(user=actor),
            batch_name="forged health",
            batch_description="d",
            _internal_only_bypass=True,
        )
    assert not result.success
    assert "written only by core's receiver health writer" in str([e.message for r in result.results for e in r.errors])
    assert _node(WRITE_KEY).observed_health == node.observed_health


@pytest.mark.spec("req-tap-cares-receiver-amendments-1")
@pytest.mark.spec("req-tap-cares-receiver-amendments-2")
def test_the_amended_specs_name_receivers_and_the_scheduler_does_not() -> None:
    specs = Path(__file__).resolve().parents[1] / "specs"
    run = (specs / "spec-tap-cares-run.md").read_text()
    run_configuration = (specs / "spec-tap-cares-run-configuration.md").read_text()
    scheduler = (specs / "spec-tap-cares-scheduler.md").read_text()
    assert "`ReceptionJob`" in run and "req-tap-cares-run-node-7" in run
    assert "RunConfiguration --CONFIGURES--> Collector | Emitter | Action | Receiver" in run_configuration
    assert "`Receiver`" in run_configuration
    # No schedule target list names a receiver: the scheduler spec is not amended to admit one.
    assert "`Receiver`" not in scheduler and "receiver_registry" not in scheduler


# ---------------------------------------------------------------------------
# #1757 review, round 2
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_deactivation_never_depends_on_readiness(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the handler's limits schema tightened so the stored limits fail it, --off still records inactive."""
    from tap_cares.receivers.protocols import get_protocol_handler

    config = kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    bound = {
        f: getattr(RunConfiguration.objects.get(entity_id=config.entity_id), f)
        for f in RunConfiguration.ACTIVATION_FIELDS
    }
    handler = get_protocol_handler("https").cls
    tightened = {**handler.LIMITS_SCHEMA, "properties": {"max_body_bytes": {"type": "integer", "maximum": 1}}}
    monkeypatch.setattr(handler, "LIMITS_SCHEMA", tightened)
    with pytest.raises(ActivationRefused, match="max_body_bytes"):
        _as_operator(reload_receiver, config)  # the tightened schema bites a reload
    _as_operator(deactivate_receiver, config)
    stored = RunConfiguration.objects.get(entity_id=config.entity_id)
    assert stored.desired_state == "inactive"
    assert stored.receiver_limits == {"max_body_bytes": LIMIT}  # untouched
    assert {f: getattr(stored, f) for f in RunConfiguration.ACTIVATION_FIELDS} == {**bound, "desired_state": "inactive"}
    assert _post("/rcv-test").status_code == 302


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
def test_a_stale_binding_is_the_reason_named_first(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A code change that also leaves a required setting unset reports activation_stale, the cause to act on."""
    DEPENDENCIES["bound_value"] = 5
    kit.activate(DEPENDENT_KEY, max_body_bytes=LIMIT)
    DEPENDENCIES["bound_value"] = UNSET
    monkeypatch.setattr(DependentReceiver, "RECEIVER_VERSION", 2)
    assert _post("/rcv-deps").status_code == 302
    node = _node(DEPENDENT_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_ACTIVATION_STALE)


@pytest.mark.spec("req-tap-cares-receiver-activation-3")
@pytest.mark.spec("req-tap-cares-receiver-activation-7")
def test_the_handler_sees_the_bound_required_settings_until_reload(rcv: None) -> None:
    def answer_bound(receiver: Any, ctx: Any) -> None:
        ctx.answer(200, str(receiver.config.required_settings["bound_value"]).encode(), content_type="text/plain")

    HANDLERS["DependentReceiver"] = answer_bound
    DEPENDENCIES["bound_value"] = 5
    config = kit.activate(DEPENDENT_KEY, max_body_bytes=LIMIT)
    assert _post("/rcv-deps").content == b"5"
    DEPENDENCIES["bound_value"] = 6  # the live value changes: staged, not served
    assert _post("/rcv-deps").content == b"5"
    _as_operator(reload_receiver, config)
    assert _post("/rcv-deps").content == b"6"


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_degraded_only_while_serving(rcv: None) -> None:
    """A reload refused for a self-test error leaves the old binding serving: degraded, not failed."""
    config = kit.seed_configuration(SELF_TESTED_KEY, limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    SELF_TEST["status"] = "error"
    with pytest.raises(ActivationRefused, match="not runnable"):
        _as_operator(reload_receiver, config)
    assert _post("/rcv-selftest").status_code == 200  # the old binding keeps serving
    node = _node(SELF_TESTED_KEY)
    assert (node.observed_health, node.health_reason) == ("degraded", "self_test_error")
    _as_operator(deactivate_receiver, config)
    node = _node(SELF_TESTED_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", "self_test_error")  # not serving


# ---------------------------------------------------------------------------
# #1757 review, round 3
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-2")
def test_deactivation_needs_no_registered_class(rcv: None) -> None:
    """A process without the receiver's plugin can still turn it off; it cannot turn it on."""
    config = kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    with isolated_registry(receiver_registry):  # this process does not have the receiver's plugin
        with pytest.raises(ActivationRefused, match="not registered in this process"):
            _as_operator(reload_receiver, config)
        record = _as_operator(deactivate_receiver, config)
    assert record["receiver"] == WRITE_KEY and record["after"]["desired_state"] == "inactive"
    assert RunConfiguration.objects.get(entity_id=config.entity_id).desired_state == "inactive"
    assert _post("/rcv-test").status_code == 302


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_a_revoked_envelope_fails_health_while_requests_answer_500(rcv: None) -> None:
    _load_envelope("first-canary")
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _as_operator(activate_receiver, config)
    assert _node(ENVELOPE_RECEIVER_KEY).observed_health == "ok"
    _load_envelope(None)  # revoked
    assert _post("/rcv-secret").status_code == 500
    node = _node(ENVELOPE_RECEIVER_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_ENVELOPE_UNRESOLVED)


@pytest.mark.spec("req-tap-cares-receiver-activation-4")
@pytest.mark.spec("req-tap-cares-receiver-activation-6")
def test_settings_that_fail_the_present_schema_refuse_activation_and_reload(
    rcv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _configure("hello", limits={"max_body_bytes": LIMIT})
    _as_operator(activate_receiver, config)
    tightened = {**GREETING_SCHEMA, "properties": {"greeting": {"type": "string", "maxLength": 2, "title": "Greeting"}}}
    monkeypatch.setattr(ConfiguredReceiver, "CONFIG_SCHEMA", tightened)  # a deploy narrowed the schema
    with pytest.raises(ActivationRefused) as refused:
        _as_operator(reload_receiver, config)
    assert any(reason.startswith("settings.greeting:") for reason in refused.value.reasons), refused.value.reasons
    assert _post("/rcv-config").content == b"hello"  # the old binding keeps serving
    _as_operator(deactivate_receiver, config)
    with pytest.raises(ActivationRefused, match="settings.greeting"):
        _as_operator(activate_receiver, config)
    assert RunConfiguration.objects.get(entity_id=config.entity_id).desired_state == "inactive"


# ---------------------------------------------------------------------------
# #1757 review, round 4
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-activation-4")
@pytest.mark.spec("req-tap-cares-runconfig-credential-2")
def test_an_envelope_of_an_undeclared_kind_is_refused_at_activation_and_never_served(rcv: None) -> None:
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _load_envelope("wrong-kind-canary", kind="some_other_kind")
    with pytest.raises(ActivationRefused, match="some_other_kind"):
        _as_operator(activate_receiver, config)
    _load_envelope("first-canary")
    _as_operator(activate_receiver, config)
    assert _post("/rcv-secret").content == b"first-canary"
    # Reprovisioned at the same reference with another kind: the request is refused before the
    # receiver sees any data, and health says why.
    _load_envelope("wrong-kind-canary", kind="some_other_kind")
    response = _post("/rcv-secret")
    assert response.status_code == 500 and b"canary" not in response.content
    node = _node(ENVELOPE_RECEIVER_KEY)
    assert (node.observed_health, node.health_reason) == ("failed", activation.REASON_ENVELOPE_KIND_MISMATCH)
    with pytest.raises(ActivationRefused, match="some_other_kind"):
        _as_operator(reload_receiver, config)


@pytest.mark.spec("req-tap-cares-runconfig-credential-2")
def test_an_envelope_whose_data_fails_its_kinds_schema_is_never_served(rcv: None) -> None:
    _load_envelope("first-canary")
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _as_operator(activate_receiver, config)
    _load_envelope("x", data={"token": "schema-canary"})  # base_url missing: the kind's schema refuses it
    response = _post("/rcv-secret")
    assert response.status_code == 500 and b"canary" not in response.content
    assert _node(ENVELOPE_RECEIVER_KEY).health_reason == activation.REASON_ENVELOPE_KIND_MISMATCH


@pytest.mark.spec("req-tap-cares-receiver-activation-4")
@pytest.mark.spec("req-tap-cares-receiver-activation-8")
def test_served_code_with_an_empty_source_hash_is_refused(rcv: None) -> None:
    SERVED["unhashed"] = True
    config = kit.seed_configuration(SERVED_KEY, limits={"max_body_bytes": LIMIT})
    with pytest.raises(ActivationRefused, match="empty source hash: rcv_served"):
        _as_operator(activate_receiver, config)
    SERVED["unhashed"] = False
    _as_operator(activate_receiver, config)
    SERVED["unhashed"] = True  # a piece that can no longer be named: nothing shows it is the bound code
    assert _post("/rcv-served").status_code == 302
    with pytest.raises(ActivationRefused, match="empty source hash"):
        _as_operator(reload_receiver, config)


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_health_recovers_when_the_decision_serves_again(rcv: None) -> None:
    kit.activate(SERVED_KEY, max_body_bytes=LIMIT)
    assert _node(SERVED_KEY).observed_health == "ok"
    SERVED["release"] = "1.1"  # the mapping served_code reads flips: stale
    assert _post("/rcv-served").status_code == 302
    assert _node(SERVED_KEY).health_reason == activation.REASON_ACTIVATION_STALE
    SERVED["release"] = "1.0"  # and back: the bound code again
    assert _post("/rcv-served").status_code == 200
    node = _node(SERVED_KEY)
    assert (node.observed_health, node.health_reason) == ("ok", "")


@pytest.mark.spec("req-tap-cares-receiver-activation-5")
def test_health_recovers_when_the_envelope_is_restored(rcv: None) -> None:
    _load_envelope("first-canary")
    config = kit.seed_configuration(ENVELOPE_RECEIVER_KEY, limits={"max_body_bytes": LIMIT}, secret_ref=ENVELOPE_REF)
    _as_operator(activate_receiver, config)
    _load_envelope(None)
    assert _post("/rcv-secret").status_code == 500
    assert _node(ENVELOPE_RECEIVER_KEY).health_reason == activation.REASON_ENVELOPE_UNRESOLVED
    _load_envelope("restored-canary")
    assert _post("/rcv-secret").content == b"restored-canary"
    assert _node(ENVELOPE_RECEIVER_KEY).observed_health == "ok"
