"""The sample receiver in the validation_sample fixture plugin (req-tap-cares-receiver-sample).

Spec: tap_cares/specs/spec-tap-cares-receiver.md, "The Sample Receiver". The sample is the second
consumer of the receiver layer and the reference an author copies. These tests drive the registered
sample (`validation_sample:sample_receiver`) the way a stack booted with the test profile does: boot's
reconcile writes its `Receiver` node, the plugin's seed writes its one configuration, an operator
activates it with `manage.py activate_receiver`, and a sender POSTs to its path.

What they do not do is boot a stack: the seed is applied by the function boot applies it with, on the
test database, and the envelope is loaded into the secret registry as the startup loader would load
its file. The live run on a booted stack is the session's proof, not this file's.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.test import Client

from tap.pytest_harness import isolated_registry

KEY = "validation_sample:sample_receiver"
PATH = "/sample-receiver"
RESULT_TYPE = "validation_sample__sample_reception"
BUNDLE = "receiver_configuration"
#: The envelope the plugin's seed names, and the kind the sample accepts.
ENVELOPE_REF = "validation_sample:sample_receiver"
ENVELOPE_KIND = "validation_sample_hmac_key"
#: The HMAC key the test envelope holds. Not a credential: a fixed test value.
SAMPLE_HMAC_KEY_FIXTURE = "sample-receiver-leak-canary"
TEST_PROFILE = "core_ci"
BOOT_DIR = Path(__file__).resolve().parents[2] / "boot"


def _installed() -> bool:
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    try:
        resolve_tap_plugin("validation_sample")
    except PluginNotFound:
        return False
    return True


# Installed in the core_ci lane (boot/core_ci.boot.json), like the contract suite's fixtures.
needs_the_plugin = pytest.mark.skipif(not _installed(), reason="validation_sample fixture plugin is not installed")


def _load_envelope(data: dict[str, Any] | None) -> None:
    """Load (or, with None, unload) the sample's envelope in the secret registry, as the startup loader would."""
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    current = secret_registry.all()
    scope, _, key = ENVELOPE_REF.partition(":")
    if data is None:
        current.get(scope, {}).pop(key, None)
    else:
        current.setdefault(scope, {})[key] = Secret(
            SecretRef(scope=scope, key=key), ENVELOPE_KIND, "test", data, {}, Path("/dev/null")
        )
    secret_registry._reset_for_testing(current)


@pytest.fixture
def booted(db: Any) -> Iterator[Any]:
    """What boot leaves for the sample: its `Receiver` node and its seeded configuration; the configuration.

    Its envelope is loaded with the test key, and the secret registry restored after.
    """
    from tap_auth import sync
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import RunConfiguration
    from tap_cares.receivers.registry import reconcile_receiver_nodes
    from tap_cares.secrets.registry import secret_registry
    from tap_plugins.seeding import resolve_tap_plugin, seed_plugin

    sync.sync_auth()
    saved = secret_registry.all()
    # Boot's order: the components' nodes first, then the plugin's seed, which names the node by key.
    reconcile_receiver_nodes()
    plugin = resolve_tap_plugin("validation_sample")
    bootloader = get_builtin_actor(BOOTLOADER)
    with acting_as(bootloader):
        outcomes = seed_plugin(plugin, actor=bootloader, bundle_name=BUNDLE)
    assert [o.ok for o in outcomes] == [True], [o.read_error or getattr(o.result, "errors", None) for o in outcomes]
    [bundle] = [b for b in plugin.manifest.grift if b.name == BUNDLE]
    document = json.loads((plugin.manifest.plugin_root / bundle.path).read_text(encoding="utf-8"))
    [node] = document["batches"][0]["nodes"]
    _load_envelope({"hmac_key": SAMPLE_HMAC_KEY_FIXTURE})
    yield RunConfiguration.objects.get(entity_id=node["entity"]["entity_id"])
    secret_registry._reset_for_testing(saved)


def _activate(config: Any) -> str:
    """Activate the sample as an operator holding `cares.activate_receivers`, through the command; what it printed."""
    from django.core.management import call_command

    from tap_cares.tests.receiver_kit import operator

    printed = io.StringIO()
    call_command("activate_receiver", str(config.entity_id), "--on", "--as", operator().username, stdout=printed)
    return printed.getvalue()


def _post(body: bytes, *, signature: str | None) -> Any:
    from tap_cares.tests.receiver_kit import body_extra

    extra: dict[str, Any] = {"HTTP_X_SAMPLE_SIGNATURE": signature} if signature is not None else {}
    extra.update(body_extra(body))
    return Client().generic("POST", PATH, data=body, content_type="application/json", **extra)


def _signed(body: bytes, key: str = SAMPLE_HMAC_KEY_FIXTURE) -> Any:
    from tap_plugin.validation_sample.receivers.sample import sign

    return _post(body, signature=sign(key, body))


def _written() -> tuple[int, int]:
    """(ReceptionJobs, sample reception nodes) on the grid."""
    from tap_plugin.validation_sample.models import SampleReception

    from tap_cares.models import ReceptionJob

    return ReceptionJob.objects.count(), SampleReception.objects.count()


def _same(a: Any, b: Any) -> None:
    assert (a.status_code, a.get("Location"), a.content) == (b.status_code, b.get("Location"), b.content)


# ---------------------------------------------------------------------------
# The class, its registration and its seed
# ---------------------------------------------------------------------------


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
def test_the_sample_is_registered_with_its_own_authenticator_and_a_role_holding_grid_write() -> None:
    from tap_plugin.validation_sample.receivers.sample import HmacBodyAuthenticator, SampleReceiver

    from tap_auth import roles
    from tap_cares.receivers.base import NOT_CONFIGURABLE
    from tap_cares.receivers.registry import receiver_registry

    registration = receiver_registry.get(KEY)
    assert registration.cls is SampleReceiver and registration.path == PATH
    declared = vars(SampleReceiver)
    assert declared["PROTOCOL"] == "https" and declared["PROTOCOL_CONFIG"]["methods"] == ["POST"]
    # Its own Authenticator subclass, not a core one named by string: the own-authenticator path.
    assert declared["AUTHENTICATOR"] is HmacBodyAuthenticator
    assert "grid.write" in roles.ROLES[declared["ROLE"]].capabilities
    assert declared["RUN_CONFIGURATION"] is NOT_CONFIGURABLE
    assert list(declared["SECRET_KINDS"]) == [ENVELOPE_KIND]


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
@pytest.mark.spec("req-tap-cares-receiver-activation-1")
def test_the_seed_ships_one_inactive_configuration_with_its_limit_and_envelope(booted: Any) -> None:
    from tap_cares.models import Receiver
    from tap_cares.run_configuration_consistency import component_of

    config = booted
    component = component_of(config)
    assert component is not None
    assert component.entity_id == Receiver.objects.get(receiver_registry=KEY).entity_id
    assert (config.configurability, config.settings, config.seeded_by) == (
        "not_configurable",
        {},
        "plugin:validation_sample",
    )
    assert config.secret_ref == ENVELOPE_REF
    assert set(config.receiver_limits) == {"max_body_bytes"}
    assert config.desired_state == "inactive"


# ---------------------------------------------------------------------------
# End to end (req-tap-cares-receiver-sample-1)
# ---------------------------------------------------------------------------


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample-1")
def test_a_signed_post_mints_one_node_an_unsigned_one_answers_401_and_before_activation_the_path_is_unmounted(
    booted: Any,
) -> None:
    """The done-test of the receiver subsystem, on the seeded configuration and the real command."""
    from tap_plugin.validation_sample.models import SampleReception

    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.registry import receiver_registry

    body = json.dumps({"message": "hello from a signed sender"}).encode()

    # Before activation: what an unmounted path gets, and nothing written.
    before = _signed(body)
    with isolated_registry(receiver_registry):  # the same request with no receiver registered at all
        _same(_signed(body), before)
    assert before.status_code != 201
    assert _written() == (0, 0)

    printed = _activate(booted)
    assert f"{KEY} / {booted.entity_id}: ACTIVE" in printed

    # A signed POST: 2xx, one complete ReceptionJob, one node stamped with its id.
    accepted = _signed(body)
    assert accepted.status_code == 201, accepted.content
    answer = json.loads(accepted.content)
    jobs: list[Any] = list(ReceptionJob.objects.all())
    [job] = jobs
    assert (job.status, job.receiver_registry, job.handler_outcome) == ("complete", KEY, "ok")
    assert (job.principal_kind, job.external_principal) == ("external", ENVELOPE_REF)
    assert job.run_configuration_id == booted.entity_id
    nodes: list[Any] = list(SampleReception.objects.all())
    [node] = nodes
    assert node.run_id == job.entity_id
    assert node.message == "hello from a signed sender"
    assert answer == {"reception_job": str(job.entity_id), "node": str(node.entity_id)}

    # Unsigned, malformed and badly signed POSTs: 401 with the challenge, and nothing written. The
    # last is a body changed after it was signed: the signature of the original does not cover it.
    from tap_plugin.validation_sample.receivers.sample import sign

    for response in (
        _post(body, signature=None),
        _post(body, signature="sha256=not-hex"),
        _signed(body, key="a-key-the-receiver-does-not-hold"),
        _post(json.dumps({"message": "tampered"}).encode(), signature=sign(SAMPLE_HMAC_KEY_FIXTURE, body)),
    ):
        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("HMAC-SHA256 ")
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
def test_the_signature_is_compared_in_constant_time(booted: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import hmac

    _activate(booted)
    compared: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        compared.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    body = b'{"message": "timed"}'
    assert _signed(body).status_code == 201
    assert _signed(body, key="another-key").status_code == 401
    assert len(compared) == 2


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"not json", "not_json"),
        (b'["message"]', "bad_shape"),
        (b'{"message": ""}', "bad_shape"),
        (b'{"message": 7}', "bad_shape"),
        (b'{"message": "hi", "extra": 1}', "bad_shape"),
    ],
)
def test_a_signed_body_of_the_wrong_shape_is_refused_and_writes_nothing(booted: Any, body: bytes, reason: str) -> None:
    _activate(booted)
    response = _signed(body)
    assert response.status_code == 400
    assert json.loads(response.content) == {"error": reason}
    assert _written() == (0, 0)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
def test_an_envelope_without_a_key_accepts_nothing(booted: Any) -> None:
    """An empty key is one anyone can sign with: the authenticator refuses to judge, and the gate answers 500."""
    _activate(booted)
    _load_envelope({"hmac_key": ""})
    response = _signed(b'{"message": "hi"}', key="")
    assert response.status_code == 500
    assert _written() == (0, 0)


# ---------------------------------------------------------------------------
# Not in a production profile (req-tap-cares-receiver-sample-2)
# ---------------------------------------------------------------------------


def _shipped_records() -> list[tuple[str, dict[str, Any]]]:
    """Every boot record this checkout ships: `boot/*.boot.json`, and each installed plugin's in-package records."""
    from django.apps import apps

    paths = sorted(BOOT_DIR.glob("*.boot.json"))
    for config in apps.get_app_configs():
        if config.name.startswith("tap_plugin."):
            paths += sorted((Path(config.path) / "boot").glob("*.boot.json"))
    return [(str(p), json.loads(p.read_text(encoding="utf-8"))) for p in paths]


@pytest.mark.spec("req-tap-cares-receiver-sample-2")
def test_no_shipped_production_profile_installs_or_names_the_sample() -> None:
    """Only a developer's own profile (`dev_local`) may carry the sample's plugin; every other kind is production.

    A record that does not say it is `dev_local` counts as production, so an unclassified one is held
    to the rule too (fail closed). The sample is registered only by its plugin, so a profile that
    does not install validation_sample cannot register it, and none may name it.
    """
    carrying = []
    for path, document in _shipped_records():
        installs = any(p.get("slug") == "validation_sample" for p in document.get("install", {}).get("plugins", []))
        names = KEY in json.dumps(document) or PATH in json.dumps(document)
        if installs or names:
            carrying.append((Path(path).name, document.get("profile_kind"), installs))
    production = [entry for entry in carrying if entry[1] != "dev_local"]
    assert production == [], f"a production profile installs or names the sample receiver: {production}"
    # Not vacuous: the test profile does carry it.
    assert (f"{TEST_PROFILE}.boot.json", "dev_local", True) in carrying
