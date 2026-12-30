"""The sample receiver route in the validation_sample fixture plugin (req-tap-cares-receiver-sample).

Spec: tap_cares/specs/spec-tap-cares-receiver.md, "The Sample Receiver". Receivers are tap_api routes
(ruling l1, tap#1766): the sample is ``POST /api/validation_sample/sample-receiver``, accepting only a
signed request. These tests drive it the way a stack booted with the test profile does: boot's reconcile
writes its ``Receiver`` node, the route installs off, an operator switches it on with
``manage.py api_route on validation_sample``, and a sender POSTs a body signed with the key in the
``validation_sample:sample_receiver`` envelope, which ``tap_auth`` reads from the secrets root.

What they do not do is boot a stack: the envelope is written to a temporary secrets root, and the URLconf
is the installed one. The live run on a booted stack is the session's proof, not this file's.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from django.test import Client

API_LABEL = "validation_sample"
PATH = "/api/validation_sample/sample-receiver"
RESULT_TYPE = "validation_sample__sample_reception"
CHALLENGE = 'HMAC-SHA256 realm="validation_sample", header="X-Sample-Signature"'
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


def _write_envelope(root: Path, data: dict[str, Any]) -> None:
    doc = {
        "scope": "validation_sample",
        "key": "sample_receiver",
        "kind": "validation_sample_hmac_key",
        "description": "the sample receiver's test HMAC key",
        "data": data,
    }
    folder = root / "validation_sample"
    folder.mkdir(exist_ok=True)
    (folder / "sample_receiver.secret.json").write_text(json.dumps(doc))


@pytest.fixture
def booted(db: Any, settings: Any, tmp_path: Path) -> Iterator[Path]:
    """What boot leaves for the sample: its ``Receiver`` node and its envelope; the secrets root."""
    from tap_auth import sync
    from tap_cares.receivers.nodes import reconcile_receiver_nodes

    sync.sync_auth()
    reconcile_receiver_nodes()
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    _write_envelope(tmp_path, {"hmac_key": SAMPLE_HMAC_KEY_FIXTURE})
    yield tmp_path


@pytest.fixture
def operator(django_user_model: Any) -> Any:
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="sample-operator", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


def _switch(on: bool, operator: Any) -> None:
    from django.core.management import call_command

    call_command("api_route", "on" if on else "off", API_LABEL, "--as", operator.username)


def _sign(body: bytes, key: str = SAMPLE_HMAC_KEY_FIXTURE) -> str:
    return "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()


def _post(body: bytes, *, signature: str | None) -> Any:
    extra: dict[str, Any] = {"HTTP_X_SAMPLE_SIGNATURE": signature} if signature is not None else {}
    return Client().generic("POST", PATH, data=body, content_type="application/json", **extra)


def _signed(body: bytes, key: str = SAMPLE_HMAC_KEY_FIXTURE) -> Any:
    return _post(body, signature=_sign(body, key))


def _written() -> tuple[int, int]:
    """(ReceptionJobs, sample reception nodes) on the grid."""
    from tap_plugin.validation_sample.models import SampleReception

    from tap_cares.models import ReceptionJob

    return ReceptionJob.objects.count(), SampleReception.objects.count()


# ---------------------------------------------------------------------------
# The route and what it declares
# ---------------------------------------------------------------------------


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
def test_the_sample_is_a_signed_only_switched_mount_with_no_settings(db: Any) -> None:
    from tap_api.mounts import installed_mounts
    from tap_cares.receivers.nodes import route_declaration

    [mount] = [m for m in installed_mounts() if m.label == API_LABEL]
    assert mount.kinds == frozenset({"signed_request"})
    assert mount.switched
    scheme = mount.app_config.api_signed_request_scheme()
    assert (scheme.header, scheme.prefix, scheme.challenge) == ("X-Sample-Signature", "sha256=", CHALLENGE)
    assert (scheme.key_secret, scheme.key_kind, scheme.key_field) == (
        "validation_sample:sample_receiver",
        "validation_sample_hmac_key",
        "hmac_key",
    )
    assert (scheme.max_body_bytes, scheme.actor) == (1024, "tap_cares.receiver")
    assert mount.app_config.api_route_preflight() == []
    assert route_declaration(API_LABEL) is None


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-node-6")
def test_boot_reconcile_writes_the_sample_node(booted: Path) -> None:
    from tap_cares.models import Receiver

    node = Receiver.objects.get(api_label=API_LABEL)
    assert node.name == "Validation Sample"


# ---------------------------------------------------------------------------
# Off, on, and what a signed request writes
# ---------------------------------------------------------------------------


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample-1")
@pytest.mark.spec("req-tap-cares-receiver-record-16")
def test_a_signed_post_mints_one_node_through_a_reception_job_only_while_on(
    booted: Path, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap_plugin.validation_sample.models import SampleReception

    from tap_cares.models import Receiver, ReceptionJob
    from tap_grid.models import Batch, Edge
    from tap_grid.tests.join_spy import assert_joins_kept_identity, record_joins

    body = json.dumps({"message": "hello from outside"}).encode()
    assert _signed(body).status_code == 404  # installs off: absent, not refused
    assert _written() == (0, 0)

    _switch(True, operator)
    joins = record_joins(monkeypatch)
    response = _signed(body)
    assert response.status_code == 201, response.content
    answer = response.json()
    job = ReceptionJob.objects.get(entity_id=answer["reception_job"])
    node = SampleReception.objects.get(entity_id=answer["node"])
    assert node.message == "hello from outside"
    assert str(node.tap_run_id) == str(job.entity_id)
    assert (job.status, job.conclusion, job.handler_outcome) == ("complete", "complete", "ok")
    assert (job.api_label, job.credential_kind, job.caller) == (API_LABEL, "signed_request", "tap_cares.receiver")
    assert job.correlation_id
    assert len(job.batches_committed) == 1
    receiver = Receiver.objects.get(api_label=API_LABEL)
    assert Edge.objects.filter(
        from_entity_id=receiver.entity_id, to_entity_id=job.entity_id, edge_type="HAS_RECEPTION_JOB"
    ).exists()
    [batch] = cast("list[Batch]", list(Batch.objects.filter(entity_id__in=job.batches_committed)))
    assert batch.metadata["reception"] == {"job_id": str(job.entity_id), "api_label": API_LABEL}
    # The batch is the reception's: its route, the route's configuration (none for a route with no
    # settings) and its caller (req-grift-yield rule 1, owner ruling Q372, "caller plus config").
    from tap_cares.receivers.nodes import route_configuration_id

    configuration = route_configuration_id(API_LABEL)
    assert batch.write_identity == {
        "kind": "receiver",
        "plugin": API_LABEL,
        "route": API_LABEL,
        "configuration": str(configuration) if configuration is not None else None,
        "caller": str(_receiver_actor().pk),
    }
    # The reception's record (its row count) is written into its lifecycle batch as the receiver actor
    # that opened it, though the import triggering it runs inside the reception's write scope.
    assert_joins_kept_identity(joins, str(job.entity.last_changed_batch_id))

    _switch(False, operator)
    assert _signed(body).status_code == 404  # off again, with no restart
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample-1")
def test_an_unsigned_or_wrongly_signed_post_is_refused_and_writes_nothing(
    booted: Path, operator: Any, caplog: pytest.LogCaptureFixture
) -> None:
    from tap_auth.audit import MESSAGE_CODE

    _switch(True, operator)
    body = json.dumps({"message": "hello"}).encode()
    with caplog.at_level(logging.INFO, logger="tap_auth"):
        unsigned = _post(body, signature=None)
        wrong = _signed(body, key="not-the-key")
        malformed = _post(body, signature="sha256=nothex")
    assert unsigned.status_code == 401
    assert unsigned["WWW-Authenticate"] == CHALLENGE
    assert (wrong.status_code, wrong["WWW-Authenticate"]) == (401, CHALLENGE)
    assert malformed.status_code == 401
    assert _written() == (0, 0)
    reasons = [
        r.__dict__["message_data"]["reason"] for r in caplog.records if getattr(r, "message_code", None) == MESSAGE_CODE
    ]
    assert reasons == ["bad_signature", "malformed"]  # an absent signature presents nothing to audit


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample-1")
def test_a_body_over_the_bound_is_refused_413(booted: Path, operator: Any) -> None:
    _switch(True, operator)
    body = json.dumps({"message": "x" * 1100}).encode()
    assert _signed(body).status_code == 413
    assert _written() == (0, 0)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"{not json", "not_json"),
        (b"\xff\xfe", "not_json"),
        (b'["hello"]', "bad_shape"),
        (b"{}", "bad_shape"),
        (b'{"message": ""}', "bad_shape"),
        (b'{"message": 7}', "bad_shape"),
        (b'{"message": "a", "extra": 1}', "bad_shape"),
        (b'{"message": "a", "message": "b"}', "duplicate_member"),
        (b'{"message": "a\\u0000b"}', "bad_text"),
        (b'{"message": "a\\ud800b"}', "bad_text"),
    ],
)
def test_a_signed_body_of_the_wrong_shape_is_refused_400_and_writes_nothing(
    booted: Path, operator: Any, body: bytes, reason: str
) -> None:
    _switch(True, operator)
    response = _signed(body)
    assert response.status_code == 400
    assert response.json() == {"error": reason}
    assert _written() == (0, 0)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-sample")
def test_an_envelope_without_a_key_accepts_nothing(booted: Path, operator: Any) -> None:
    _switch(True, operator)
    _write_envelope(booted, {"hmac_key": ""})
    body = json.dumps({"message": "hello"}).encode()
    assert _signed(body, key="").status_code == 500  # an empty key is one anyone can sign with
    assert _written() == (0, 0)


# ---------------------------------------------------------------------------
# The reception helper on its own (req-tap-cares-receiver-record)
# ---------------------------------------------------------------------------


class _Request:
    """The parts of a request the reception reads: its method, user and credential."""

    def __init__(self, method: str, user: Any) -> None:
        self.method = method
        self.user = user
        self.tap_credential = None


def _receiver_actor() -> Any:
    from tap_auth.actors import RECEIVER, get_builtin_actor

    return get_builtin_actor(RECEIVER)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-17")
def test_a_reception_that_writes_nothing_opens_no_job_and_a_safe_method_never_writes(booted: Path) -> None:
    from tap_plugin.validation_sample.api import _document

    from tap_cares.receivers.reception import WriteOnSafeMethodError, reception

    with reception(_Request("POST", _receiver_actor()), api_label=API_LABEL) as current:
        assert current.job_id is None
    with pytest.raises(WriteOnSafeMethodError):
        with reception(_Request("GET", _receiver_actor()), api_label=API_LABEL) as current:
            current.submit_grift(_document("019b0000-0000-7000-8000-000000000001", "hello"))
    assert _written() == (0, 0)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-18")
def test_a_route_that_raises_after_writing_fails_its_job(booted: Path) -> None:
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth.actors import acting_as
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.reception import reception

    class _Boom(RuntimeError):
        pass

    actor = _receiver_actor()
    with acting_as(actor), pytest.raises(_Boom):
        with reception(_Request("POST", actor), api_label=API_LABEL) as current:
            current.submit_grift(_document(str(uuid.uuid7()), "hello"))
            raise _Boom("leak-canary-reception")
    job = ReceptionJob.objects.get()
    assert (job.status, job.conclusion_reason, job.handler_outcome) == ("failed", "partial_effect", "error")
    assert "leak-canary-reception" not in job.failure
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-18")
def test_a_submission_the_route_catches_still_fails_its_job(booted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1807 review: a refused submission the route swallows must not leave the job complete."""
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth.actors import acting_as
    from tap_cares import run_record
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.reception import reception

    real = run_record.stamp_document
    calls = {"n": 0}

    def _refuse_the_second(document: Any, stamp: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("a reserved metadata key")
        return real(document, stamp)

    monkeypatch.setattr(run_record, "stamp_document", _refuse_the_second)
    actor = _receiver_actor()
    with acting_as(actor), reception(_Request("POST", actor), api_label=API_LABEL) as current:
        current.submit_grift(_document(str(uuid.uuid7()), "first"))
        try:
            current.submit_grift(_document(str(uuid.uuid7()), "second"))
        except ValueError:
            pass  # the route answers its own error and returns normally
    job = ReceptionJob.objects.get()
    assert (job.status, job.conclusion_reason, job.handler_outcome) == ("failed", "partial_effect", "error")
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-18")
def test_a_denial_the_route_catches_after_a_write_still_fails_its_job(
    booted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1807 review round 2: a later submission denied at the authorization check, caught by the route,
    must not leave the job complete when an earlier submission landed."""
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth import enforcement
    from tap_auth.actors import acting_as
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.reception import reception

    class _Denied(PermissionError):
        pass

    class _Refuse:
        """What `authorized` returns when it denies: entering it raises."""

        def __enter__(self) -> None:
            raise _Denied("grid.import_grift")

        def __exit__(self, *exc: object) -> None:
            return None

    real = enforcement.authorized
    calls = {"import": 0}

    def _deny_the_second_import(caller: Any, capability: str, **kwargs: Any) -> Any:
        if kwargs.get("operation") == "tap_cares.reception.import":
            calls["import"] += 1
            if calls["import"] == 2:
                return _Refuse()
        return real(caller, capability, **kwargs)

    monkeypatch.setattr(enforcement, "authorized", _deny_the_second_import)
    actor = _receiver_actor()
    with acting_as(actor), reception(_Request("POST", actor), api_label=API_LABEL) as current:
        current.submit_grift(_document(str(uuid.uuid7()), "first"))
        try:
            current.submit_grift(_document(str(uuid.uuid7()), "second"))
        except _Denied:
            pass  # the route answers 403 itself and returns normally
    job = ReceptionJob.objects.get()
    assert (job.status, job.conclusion_reason, job.handler_outcome) == ("failed", "partial_effect", "error")
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-18")
def test_a_bad_argument_the_route_catches_after_a_write_still_fails_its_job(booted: Path) -> None:
    """tap#1762 item 12: an invalid on_rejection is a refused submission like any other."""
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth.actors import acting_as
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.reception import reception

    actor = _receiver_actor()
    with acting_as(actor), reception(_Request("POST", actor), api_label=API_LABEL) as current:
        current.submit_grift(_document(str(uuid.uuid7()), "first"))
        try:
            current.submit_grift(_document(str(uuid.uuid7()), "second"), on_rejection="ignore")
        except ValueError:
            pass  # the route answers its own error and returns normally
    job = ReceptionJob.objects.get()
    assert (job.status, job.conclusion_reason, job.handler_outcome) == ("failed", "partial_effect", "error")
    assert _written() == (1, 1)


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-16")
def test_a_failed_seal_leaves_the_job_open_for_the_mop_up(booted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1807 review round 3: the job's close and its lifecycle batch's seal commit together."""
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth.actors import acting_as
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.reception import LIFECYCLE_BATCH_SOURCE, reception
    from tap_grid import batch as batch_module
    from tap_grid.models import Batch, BatchStatus

    def _seal_fails(batch: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the seal failed")

    monkeypatch.setattr(batch_module, "close_batch", _seal_fails)
    actor = _receiver_actor()
    with acting_as(actor), reception(_Request("POST", actor), api_label=API_LABEL) as current:
        current.submit_grift(_document(str(uuid.uuid7()), "sealed later"))
    job = ReceptionJob.objects.get()
    # Not closed beside an open batch: both stay open, and the mop-up abandons the job and fails the batch.
    assert job.status == "running"
    statuses = Batch.objects.filter(source=LIFECYCLE_BATCH_SOURCE).values_list(  # type: ignore[misc]  # django-stubs: BaseModel manager
        "status", flat=True
    )
    assert list(statuses) == [BatchStatus.OPEN]


@needs_the_plugin
@pytest.mark.spec("req-tap-cares-receiver-record-17")
def test_a_reception_kept_past_its_block_opens_no_job(booted: Path) -> None:
    """#1807 review: a reception retained after its block exits refuses to write, so no job opens unclosed."""
    import uuid

    from tap_plugin.validation_sample.api import _document

    from tap_auth.actors import acting_as
    from tap_cares.receivers.reception import reception

    actor = _receiver_actor()
    with acting_as(actor):
        with reception(_Request("POST", actor), api_label=API_LABEL) as current:
            kept = current
        with pytest.raises(RuntimeError, match="block has exited"):
            kept.submit_grift(_document(str(uuid.uuid7()), "late"))
    assert kept.job_id is None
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
    to the rule too (fail closed). The sample is served only by its plugin, so a profile that does not
    install validation_sample cannot serve it, and none may name its route.
    """
    carrying = []
    for path, document in _shipped_records():
        installs = any(p.get("slug") == "validation_sample" for p in document.get("install", {}).get("plugins", []))
        names = PATH in json.dumps(document) or "sample_receiver" in json.dumps(document)
        if installs or names:
            carrying.append((Path(path).name, document.get("profile_kind"), installs))
    production = [entry for entry in carrying if entry[1] != "dev_local"]
    assert production == [], f"a production profile installs or names the sample receiver: {production}"
    # Not vacuous: the test profile does carry it.
    assert (f"{TEST_PROFILE}.boot.json", "dev_local", True) in carrying
