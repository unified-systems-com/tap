"""The reception context, the records and the ReceptionJob (req-tap-cares-receiver-context,
req-tap-cares-receiver-record, req-tap-cares-receiver-actor-17).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.db import close_old_connections, connection
from django.test import Client

from tap.pytest_harness import make_admin_user as _make_admin_user
from tap_auth import sync
from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
from tap_cares import run_lifecycle
from tap_cares.models import ReceptionJob, Receiver
from tap_cares.receivers.context import INVALID_LABEL, ReceptionContext
from tap_cares.receivers.registry import receiver_registry, reconcile_receiver_nodes
from tap_cares.receivers.serving import ServingSnapshot
from tap_cares.tests import receiver_kit as kit
from tap_cares.tests.receiver_kit import (
    CALLS,
    SESSION_KEY,
    WRITE_KEY,
    SessionReceiver,
    WriteReceiver,
    bad_document,
    capture,
    finished,
    node_document,
    post,
    records,
    serving,
)
from tap_grid.models import Batch, Edge

LIMIT = 4096


def make_admin_user(username: str) -> Any:
    """The harness's admin user, as the test client's ``force_login`` takes it."""
    return _make_admin_user(username)


def _reset() -> None:
    CALLS.clear()
    CALLS.update({"authenticate": 0, "handle": 0})
    WriteReceiver.behaviour = None
    SessionReceiver.behaviour = None


@pytest.fixture
def rcv(db: Any) -> Iterator[None]:
    sync.sync_auth()
    _reset()
    with kit.registered():
        reconcile_receiver_nodes()
        yield
    _reset()


def _job(ctx_record: dict[str, Any]) -> Any:
    return ReceptionJob.objects.get(entity_id=ctx_record["reception_job_id"])


# ---------------------------------------------------------------------------
# The context's vocabulary (req-tap-cares-receiver-context)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-context-1")
def test_each_standard_call_is_recorded_in_order(rcv: None, caplog: Any) -> None:
    capture(caplog)

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.operation("ingest")
        ctx.operation("read_node")
        ctx.payload_rejected("bad_shape")
        ctx.answer(422, b"no", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test", b'{"k": 1}')
    (record,) = finished(caplog)
    assert record["authn_verdict"] == "authenticated"
    assert record["operations"] == ["ingest", "read_node"]
    assert record["rejection"] == "bad_shape"
    assert (record["status"], record["in_bytes"], record["out_bytes"]) == (422, 8, 2)
    assert record["outcome"] == "rejected"


@pytest.mark.spec("req-tap-cares-receiver-context-2")
def test_a_denial_shares_the_request_s_correlation_id(rcv: None, caplog: Any) -> None:
    capture(caplog)
    caplog.set_level("INFO", logger="tap_auth.policy")

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.authorize("read_node", "grid.purge")  # the receiver actor does not hold it

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 403
    (record,) = finished(caplog)
    assert record["outcome"] == "denied"
    denials = [r for r in caplog.records if r.name == "tap_auth.policy" and "authz denied" in r.getMessage()]
    assert denials, "the policy logged no denial"
    assert denials[-1].message_data["resource"] == record["correlation_id"]


@pytest.mark.spec("req-tap-cares-receiver-context-3")
def test_a_rejected_payload_writes_nothing(rcv: None, caplog: Any) -> None:
    capture(caplog)

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.payload_rejected("bad_shape")
        ctx.answer(400, b"", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        batches_before = Batch.all_objects.count()  # after the operator's activation, which is not the request's
        post(Client(), "/rcv-test")
        assert Batch.all_objects.count() == batches_before
    assert ReceptionJob.objects.count() == 0
    assert finished(caplog)[0]["reception_job_id"] is None


@pytest.mark.spec("req-tap-cares-receiver-context-4")
def test_labels_never_carry_request_text(rcv: None, caplog: Any) -> None:
    caplog.set_level("DEBUG")
    sensitive = "acct_4417_privatevalue"  # identifier-shaped: passes the pattern, not declared

    def behaviour(_r: Any, ctx: Any) -> None:
        for value in (sensitive, "Not A Label!", "ingest"):
            ctx.operation(value)
        ctx.payload_rejected(sensitive)
        ctx.answer(400, b"", content_type="text/plain")

    class ShoutingAuthenticator(kit.HeaderAuthenticator):
        def authenticate(self, request: Any, ctx: Any) -> None:
            ctx.authn_failed(sensitive)

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    # The authenticator is served code: the swap comes before its own activation, or it would stale.
    WriteReceiver.AUTHENTICATOR = ShoutingAuthenticator
    try:
        with serving(WRITE_KEY, max_body_bytes=LIMIT):
            post(Client(), "/rcv-test")
    finally:
        WriteReceiver.AUTHENTICATOR = kit.HeaderAuthenticator
    handled, refused = finished(caplog)
    assert handled["operations"] == [INVALID_LABEL, INVALID_LABEL, "ingest"]
    assert handled["rejection"] == INVALID_LABEL
    assert refused["authn_reason"] == INVALID_LABEL
    import json

    for record in caplog.records:
        assert sensitive not in record.getMessage() + json.dumps(getattr(record, "message_data", {}), default=str)


# ---------------------------------------------------------------------------
# One record per request (req-tap-cares-receiver-record-1)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-record-1")
def test_one_started_and_one_finished_record_for_every_outcome(rcv: None, caplog: Any) -> None:
    capture(caplog)
    modes = {
        "ok": lambda _r, ctx: ctx.answer(200, b"", content_type="text/plain"),
        "rejected": lambda _r, ctx: (ctx.payload_rejected("bad_shape"), ctx.answer(422, b"", content_type="text/plain")),
        "denied": lambda _r, ctx: ctx.authorize("ingest", "grid.purge"),
        "error": lambda _r, _ctx: (_ for _ in ()).throw(RuntimeError("boom")),
    }
    client = Client()
    with serving(WRITE_KEY, max_body_bytes=8):
        for behaviour in modes.values():
            WriteReceiver.behaviour = behaviour
            post(client, "/rcv-test", b"{}")
        post(client, "/rcv-test", b"{}", sender=None)  # unauthenticated
        post(client, "/rcv-test", b"0123456789")  # too_large
        client.put("/rcv-test", data=b"{}")  # method_not_allowed
    post(client, "/rcv-test", b"{}")  # inactive
    started = [r for r in records(caplog) if r["record"] == "started"]
    done = finished(caplog)
    assert len(started) == len(done) == 8
    assert sorted(r["outcome"] for r in done) == sorted(
        ["ok", "rejected", "denied", "error", "unauthenticated", "too_large", "method_not_allowed", "inactive"]
    )
    assert len({r["correlation_id"] for r in done}) == 8


# ---------------------------------------------------------------------------
# A run only for writes (req-tap-cares-receiver-record-3..8, -actor-17)
# ---------------------------------------------------------------------------


def _writes(*documents: Any, then: str = "answer") -> Any:
    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.operation("ingest")
        for document in documents:
            ctx.submit_grift(document)
        if then == "raise":
            raise RuntimeError("after the write")
        ctx.answer(201, b"", content_type="text/plain")

    return behaviour


@pytest.mark.spec("req-tap-cares-receiver-record-3")
def test_a_read_leaves_no_run(rcv: None, caplog: Any) -> None:
    capture(caplog)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        edges_before = Edge.all_objects.count()  # after the operator's activation, which is not the request's
        post(Client(), "/rcv-test")
        assert Edge.all_objects.count() == edges_before
    assert ReceptionJob.objects.count() == 0


@pytest.mark.spec("req-tap-cares-receiver-record-4")
def test_a_request_that_writes_twice_leaves_one_run(rcv: None, caplog: Any) -> None:
    capture(caplog)
    WriteReceiver.behaviour = _writes(node_document("one"), node_document("two"))
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        assert post(Client(), "/rcv-test").status_code == 201
    (record,) = finished(caplog)
    job = _job(record)
    assert ReceptionJob.objects.count() == 1
    assert (job.status, job.conclusion, job.handler_outcome) == ("complete", "complete", "ok")
    assert str(job.owner_job_id) == str(job.entity_id)
    assert job.results_written == 2
    assert len(job.batches_committed) == 2
    receiver = Receiver.objects.get(receiver_registry=WRITE_KEY)
    assert Edge.objects.filter(
        from_entity_id=receiver.entity_id, to_entity_id=job.entity_id, edge_type="HAS_RECEPTION_JOB"
    ).count() == 1
    for batch_id in job.batches_committed:
        metadata = Batch.objects.get(entity_id=batch_id).metadata
        assert metadata["reception"]["job_id"] == str(job.entity_id)
        assert metadata["reception"]["correlation_id"] == record["correlation_id"]
        assert metadata["receiver"]["registry_key"] == WRITE_KEY
    assert job.correlation_id == record["correlation_id"]
    assert job.receiver_version == 1 and job.source_hash


@pytest.mark.spec("req-tap-cares-receiver-record-5")
@pytest.mark.spec("req-tap-cares-receiver-actor-17")
def test_the_lifecycle_is_the_receiver_actor_s_and_the_writes_the_caller_s(rcv: None, caplog: Any) -> None:
    capture(caplog)
    user = make_admin_user("rcv-writer")
    client = Client()
    client.force_login(user)
    SessionReceiver.behaviour = _writes(node_document("by-user"))
    WriteReceiver.behaviour = _writes(node_document("by-sender"))
    with serving(SESSION_KEY, WRITE_KEY, max_body_bytes=LIMIT):
        # A POST: a safe method never writes. The test client skips CSRF unless asked to enforce it.
        assert post(client, "/rcv-session").status_code == 201
        assert post(Client(), "/rcv-test").status_code == 201
    receiver_actor = get_builtin_actor(RECEIVER)
    by_user, by_sender = (_job(r) for r in finished(caplog))
    for job, writer in ((by_user, user), (by_sender, receiver_actor)):
        (written,) = job.batches_committed
        assert Batch.objects.get(entity_id=written).actor_id == writer.pk
        created_in = (
            ReceptionJob.history.model.objects.filter(entity_id=job.entity_id, history_type="+")
            .values_list("batch_id", flat=True)
            .get()
        )
        lifecycle = Batch.objects.get(entity_id=created_in)
        assert lifecycle.status == "closed"
        assert lifecycle.actor_id == receiver_actor.pk
        assert lifecycle.source == "tap_cares.reception"
    assert (by_user.principal_kind, by_user.caller) == ("tap_user", "rcv-writer")
    assert (by_sender.principal_kind, by_sender.external_principal) == ("external", kit.GOOD_SENDER)
    user_reception = Batch.objects.get(entity_id=by_user.batches_committed[0]).metadata["reception"]
    assert (user_reception["caller"], user_reception["receiver_actor"]) == ("rcv-writer", "rcv-writer")
    sender_reception = Batch.objects.get(entity_id=by_sender.batches_committed[0]).metadata["reception"]
    assert sender_reception["receiver_actor"] == "tap_cares.receiver"
    assert finished(caplog)[0]["receiver_actor"] == "rcv-writer"


@pytest.mark.spec("req-tap-cares-receiver-record-6")
@pytest.mark.parametrize(("given", "kept"), [("acct_9921_leak_canary", "error"), ("ingest", "ingest")])
def test_a_handler_failure_keeps_only_a_declared_code(rcv: None, caplog: Any, given: str, kept: str) -> None:
    """A handler exception's `failure_kind` is kept only as a declared label; never its text (#1741 review, round 3)."""
    caplog.set_level("DEBUG")

    class Failing(RuntimeError):
        failure_kind = given

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(node_document("kept"))
        raise Failing(f"payload text {given}")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    job = _job(finished(caplog)[0])
    assert job.failure_kind == kept
    assert job.failure == "the handler raised Failing"
    if given != kept:
        assert given not in json.dumps(
            {"report": job.report, "failure": job.failure, "kind": job.failure_kind}, default=str
        )
        assert given not in caplog.text


def test_a_failed_close_is_logged_by_its_class_only(rcv: None, caplog: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The close's own failure may carry the values it was writing: logged by class only (#1741 review, round 3)."""
    caplog.set_level("DEBUG")
    marker = "zq-canary-close-7d1e"

    def broken_close(*_a: Any, **_k: Any) -> None:
        raise ValueError(f"close broke writing {marker}")

    monkeypatch.setattr(run_lifecycle.RunHandle, "close", broken_close)
    WriteReceiver.behaviour = _writes(node_document("x"))
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    failures = [r for r in caplog.records if "[3e71]" in r.getMessage()]
    assert failures and "ValueError" in failures[0].getMessage()
    assert marker not in caplog.text
    assert all(r.exc_info is None for r in failures)


@pytest.mark.spec("req-tap-cares-receiver-record-6")
def test_a_caught_denial_after_a_commit_is_never_complete(rcv: None, caplog: Any) -> None:
    """A handler that commits, then catches ctx.authorize's denial and answers, is denied, not complete (#1741 review, round 3)."""
    from tap_auth.errors import AuthzError

    capture(caplog)

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(node_document("before-denial"))
        try:
            ctx.authorize("ingest", "grid.purge")
        except AuthzError:
            ctx.answer(403, b"", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 403
    (record,) = finished(caplog)
    assert record["outcome"] == "denied"
    job = _job(record)
    assert (job.status, job.conclusion, job.conclusion_reason, job.failure_kind) == (
        "failed",
        "failed",
        "partial_effect",
        "denied",
    )
    (committed,) = job.batches_committed
    assert Batch.objects.filter(entity_id=committed).exists()


@pytest.mark.spec("req-tap-cares-receiver-record-6")
def test_committed_then_raised_is_failed_partial_effect(rcv: None, caplog: Any) -> None:
    capture(caplog)
    WriteReceiver.behaviour = _writes(node_document("kept"), then="raise")
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 500
    assert b"after the write" not in response.content
    (record,) = finished(caplog)
    job = _job(record)
    assert (job.status, job.conclusion, job.conclusion_reason, job.handler_outcome) == (
        "failed",
        "failed",
        "partial_effect",
        "error",
    )
    (committed,) = job.batches_committed
    assert job.report["pointers"]["batches_committed"] == [committed]
    created_in = (
        ReceptionJob.history.model.objects.filter(entity_id=job.entity_id, history_type="+")
        .values_list("batch_id", flat=True)
        .get()
    )
    assert Batch.objects.get(entity_id=created_in).status == "failed"
    assert Batch.objects.filter(entity_id=committed).exists()  # never claimed undone
    assert record["outcome"] == "error"
    # The job keeps the exception's class, never its message (which may carry payload text).
    assert job.failure == "the handler raised RuntimeError"


@pytest.mark.spec("req-tap-cares-receiver-record-11")
def test_a_document_level_rejection_is_not_a_completed_reception(rcv: None, caplog: Any) -> None:
    """An import rejected before any batch can be named still fails the job and the record (#1741 review)."""
    capture(caplog)
    seen: list[Any] = []
    unparsable = b"{not json"  # the importer refuses it whole: no batch id can be recovered

    def behaviour(_r: Any, ctx: Any) -> None:
        result = ctx.submit_grift(unparsable, on_rejection="return")
        seen.append(bool(result.errors))
        ctx.answer(422, b"", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 422
    assert seen == [True]  # the handler saw the rejection
    (record,) = finished(caplog)
    assert (record["outcome"], record["reason"]) == ("error", "batch_rejected")
    job = _job(record)
    assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "batch_rejected")
    assert job.batches_committed == []
    (entry,) = job.batches_rejected
    assert entry["batch"] == "" and entry["reason"]


@pytest.mark.spec("req-tap-cares-receiver-record-12")
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "TRACE"])
def test_a_safe_method_never_writes(rcv: None, method: str) -> None:
    """Refused before any job opens, for every receiver; Django's CSRF check exempts safe methods."""
    from tap_cares.receivers.context import WriteOnSafeMethodError

    ctx = _context(receiver_registry.get(WRITE_KEY), method=method)
    with acting_as(get_builtin_actor(RECEIVER)), pytest.raises(WriteOnSafeMethodError):
        ctx.submit_grift(node_document("never"))
    assert ctx.reception_job_id is None
    assert ReceptionJob.objects.count() == 0


@pytest.mark.spec("req-tap-cares-receiver-record-12")
def test_a_session_get_that_writes_is_refused_and_writes_nothing(rcv: None, caplog: Any) -> None:
    capture(caplog)
    client = Client()
    client.force_login(make_admin_user("rcv-get-writer"))
    SessionReceiver.behaviour = _writes(node_document("by-get"))
    with serving(SESSION_KEY, max_body_bytes=LIMIT):
        batches_before = Batch.all_objects.count()  # after the operator's activation, which is not the request's
        response = kit.get(client, "/rcv-session")
        assert Batch.all_objects.count() == batches_before
    assert response.status_code == 500
    assert ReceptionJob.objects.count() == 0
    assert finished(caplog)[0]["outcome"] == "error"


@pytest.mark.spec("req-tap-cares-receiver-record-14")
def test_a_handler_that_commits_and_never_answers_fails_its_job(rcv: None, caplog: Any) -> None:
    """The gate decides no_answer before the job closes, so the job and the record agree (#1741 review, round 2)."""
    capture(caplog)

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(node_document("unanswered"))  # commits, then returns without ctx.answer

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 500
    (record,) = finished(caplog)
    assert (record["outcome"], record["reason"]) == ("error", "no_answer")
    job = _job(record)
    assert (job.status, job.conclusion, job.conclusion_reason, job.handler_outcome) == (
        "failed",
        "failed",
        "partial_effect",
        "error",
    )
    assert job.failure == "the handler returned without answering (no_answer)"
    (committed,) = job.batches_committed
    assert Batch.objects.filter(entity_id=committed).exists()  # never claimed undone


@pytest.mark.spec("req-tap-cares-receiver-record-13")
def test_a_rejected_batch_id_that_is_not_a_uuid_is_counted_never_recorded(rcv: None, caplog: Any) -> None:
    """Batch ids come from the submitted document; only a UUID reaches the durable job (#1741 review, round 2)."""
    capture(caplog)
    canary = "<zq-canary-batch-id-3d91>"
    document = node_document("unnamed", batches=3)
    entities = [b["batch_entity"] for b in document["batches"]]
    entities[0]["entity_id"] = canary
    entities[1]["entity_id"] = 12345
    del entities[2]["entity_id"]
    seen: list[bool] = []

    def behaviour(_r: Any, ctx: Any) -> None:
        seen.append(bool(ctx.submit_grift(document, on_rejection="return").errors))
        ctx.answer(422, b"", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test")
    assert response.status_code == 422
    assert seen == [True]
    (record,) = finished(caplog)
    assert (record["outcome"], record["reason"]) == ("error", "batch_rejected")
    job = _job(record)
    (entry,) = job.batches_rejected
    assert entry["batch"] == "" and entry["reason"]
    assert "3 rejected batch(es) named no valid batch id" in job.failure
    assert "3 rejected batch(es) with no valid batch id" in job.report["summary"]
    recorded = json.dumps([job.batches_rejected, job.batches_committed, job.report, job.failure, record], default=str)
    assert "zq-canary" not in recorded  # the non-string id is covered by the count above


def test_only_a_uuid_batch_id_is_kept_in_canonical_form() -> None:
    from tap_cares.receivers.context import _document_batch_ids

    valid = uuid.uuid4()
    document = {
        "batches": [
            {"batch_entity": {"entity_id": str(valid).upper()}},
            {"batch_entity": {"entity_id": "not-a-uuid"}},
            {"batch_entity": {"entity_id": 7}},
            {"batch_entity": {}},
            "not-a-batch",
        ]
    }
    assert _document_batch_ids(document) == ([str(valid)], 4)
    assert _document_batch_ids({"batches": "nope"}) == ([], 0)
    assert _document_batch_ids(b"{not json") == ([], 0)


@pytest.mark.spec("req-tap-cares-receiver-record-7")
def test_committed_then_rejected_names_both(rcv: None, caplog: Any) -> None:
    capture(caplog)
    rejected = bad_document()
    rejected_id = rejected["batches"][0]["batch_entity"]["entity_id"]

    def behaviour(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(node_document("first"))
        ctx.submit_grift(rejected, on_rejection="return")
        ctx.answer(207, b"", content_type="text/plain")

    WriteReceiver.behaviour = behaviour
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    job = _job(finished(caplog)[0])
    assert (job.status, job.conclusion_reason) == ("failed", "partial_effect")
    assert len(job.batches_committed) == 1
    (entry,) = job.batches_rejected
    assert entry["batch"] == rejected_id and entry["reason"]


@pytest.mark.spec("req-tap-cares-receiver-record-8")
def test_the_job_closes_before_the_response_is_sent(rcv: None, caplog: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_cares.receivers import gate

    capture(caplog)
    seen: list[str] = []
    real_answer = gate.ctx_answer

    def answering(ctx: Any) -> Any:
        seen.append(ReceptionJob.objects.get(entity_id=ctx.reception_job_id).status)
        return real_answer(ctx)

    monkeypatch.setattr(gate, "ctx_answer", answering)
    WriteReceiver.behaviour = _writes(node_document("delivered"))
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    assert seen == ["complete"]
    job = _job(finished(caplog)[0])
    assert job.handler_outcome == "ok"
    assert not any("deliver" in f.name for f in ReceptionJob._meta.get_fields())
    assert finished(caplog)[0]["out_bytes"] == 0 and finished(caplog)[0]["status"] == 201


def test_a_reception_is_never_given_an_abort_clean_up(rcv: None, caplog: Any) -> None:
    """A receiver has no on_abort hook; a reception that wrote is still excluded (tap#1662 review)."""
    capture(caplog)
    WriteReceiver.behaviour = _writes(node_document("x"))
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    job = _job(finished(caplog)[0])
    assert job.recorded_effects() is True
    kind, key, cls = run_lifecycle._capability_of(job)
    assert (kind, key, cls) == ("receiver", WRITE_KEY, WriteReceiver)
    assert run_lifecycle._overrides_on_abort(cls) is False


def test_the_mop_up_leaves_a_running_reception_alone(rcv: None) -> None:
    """No task and, in this version, no deadline: a young running ReceptionJob is left alone."""
    registration = receiver_registry.get(WRITE_KEY)
    ctx = _context(registration)
    with acting_as(get_builtin_actor(RECEIVER)):
        handle = ctx._open_job()
    assert run_lifecycle.mop_up(ReceptionJob) == []
    assert ReceptionJob.objects.get(entity_id=handle.run_id).status == "running"


@pytest.mark.spec("req-tap-cares-receiver-record-10")
@pytest.mark.spec("req-tap-cares-run-mopup-8")
def test_an_orphaned_reception_is_closed_by_the_flat_age_fallback(rcv: None) -> None:
    """A job its dead worker left running is abandoned once older than the reaper's existing fallback (Q84a)."""
    from datetime import UTC, datetime, timedelta

    from tap_cares.services import reaper

    registration = receiver_registry.get(WRITE_KEY)
    young, old = _context(registration), _context(registration)
    with acting_as(get_builtin_actor(RECEIVER)):
        young_id, old_id = young._open_job().run_id, old._open_job().run_id
    # Aged past the reaper's own fallback, read from the reaper: the test sets no number of its own.
    past = datetime.now(UTC) - reaper._STALE_RUNNING_TIMEOUT - timedelta(seconds=1)
    cast("Any", ReceptionJob.objects).filter(entity_id=old_id).update(started_at=past)  # django-stubs: BaseModel manager
    assert run_lifecycle.mop_up(ReceptionJob) == [str(old_id)]
    orphan = ReceptionJob.objects.get(entity_id=old_id)
    assert (orphan.status, orphan.failure_kind) == ("abandoned", "abandoned")
    assert ReceptionJob.objects.get(entity_id=young_id).status == "running"
    # The abandoned reception's lifecycle batch is sealed by the same mop-up; the young one's stays open
    # for its handler's own close (#1741 review, round 3).
    assert Batch.objects.get(entity_id=_lifecycle_batch(old_id)).status == "failed"
    assert Batch.objects.get(entity_id=_lifecycle_batch(young_id)).status == "open"


def _lifecycle_batch(job_id: Any) -> Any:
    return (
        ReceptionJob.history.model.objects.filter(entity_id=job_id, history_type="+")
        .values_list("batch_id", flat=True)
        .get()
    )


def _context(registration: Any, method: str = "POST") -> ReceptionContext:
    ctx = ReceptionContext(
        registration=registration,
        snapshot=ServingSnapshot(receiver_key=registration.key, serving=True, reason=""),
        correlation_id=uuid.uuid4().hex,
        handler_labels=frozenset(),
        method=method,
    )
    ctx.authenticated("external", kit.GOOD_SENDER)
    ctx.settle_verdict()
    return ctx


# ---------------------------------------------------------------------------
# The row lock is held through the commit (tap#1662 review, round 10)
# ---------------------------------------------------------------------------


@pytest.fixture
def rcv_committed(transactional_db: Any) -> Iterator[None]:
    sync.sync_auth()
    _reset()
    with kit.registered():
        reconcile_receiver_nodes()
        yield
    _reset()


def _thread(target: Any, outcome: dict[str, Any], key: str) -> threading.Thread:
    def body() -> None:
        close_old_connections()
        try:
            with acting_as(get_builtin_actor(RECEIVER)):
                outcome[key] = target()
        except BaseException as exc:  # noqa: BLE001 - the test reads what happened
            outcome[key] = exc
        finally:
            connection.close()

    thread = threading.Thread(target=body)
    thread.start()
    return thread


@pytest.mark.spec("req-tap-cares-receiver-record-9")
def test_a_submission_paused_across_a_mop_up_tick_commits_before_any_close(rcv_committed: None) -> None:
    from tap_grid import grift

    ctx = _context(receiver_registry.get(WRITE_KEY))
    with acting_as(get_builtin_actor(RECEIVER)):
        job_id = ctx._open_job().run_id
    holding, release = threading.Event(), threading.Event()
    real_import = grift.grift_import

    def paused_import(*args: Any, **kwargs: Any) -> Any:  # runs while submit_grift holds the job's row lock
        holding.set()
        assert release.wait(timeout=10)
        return real_import(*args, **kwargs)

    outcome: dict[str, Any] = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(grift, "grift_import", paused_import)
        submitter = _thread(lambda: ctx.submit_grift(node_document("paused")), outcome, "submit")
        assert holding.wait(timeout=10)
        # A mop-up tick while the submission is paused mid-commit: it closes nothing.
        ticker = _thread(lambda: run_lifecycle.mop_up(ReceptionJob), outcome, "tick")
        ticker.join(timeout=20)
        assert outcome["tick"] == []
        # The mop-up's close itself waits on the row lock until the batch has committed.
        closer = _thread(
            lambda: run_lifecycle.abandon(ReceptionJob, job_id, "abandoned", "test: closed after the commit"),
            outcome,
            "abandon",
        )
        time.sleep(0.5)
        assert closer.is_alive(), "the close did not wait for the submission's row lock"
        assert ReceptionJob.objects.get(entity_id=job_id).status == "running"
        release.set()
        for thread in (submitter, closer):
            thread.join(timeout=20)
            assert not thread.is_alive()
    assert getattr(outcome["submit"], "success", False), outcome["submit"]
    assert outcome["abandon"] is True
    job = ReceptionJob.objects.get(entity_id=job_id)
    assert (job.status, job.results_written) == ("abandoned", 1)  # the batch landed, and was counted, first
    assert job.cleanup_status == ""  # a reception has no abort clean-up
