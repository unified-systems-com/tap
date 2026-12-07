"""Instance identity across envelopes (owner ruling IR5; req-tap-cares-secrets-instance)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from tap_cares import instance_identity as ii

KIND = "ir5_test_kind"
SCOPE = "ir5_test"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "instance_name": {"type": "string", "x-tap-secret": False, "x-tap-instance": "name"},
        "base_url": {"type": "string", "x-tap-secret": False, "x-tap-instance": "address"},
        "network_name": {"type": "string", "x-tap-secret": False, "x-tap-instance": "invariant"},
        "token": {"type": "string"},
    },
}


@pytest.fixture(autouse=True)
def declared() -> Iterator[None]:
    saved = ii.reset_for_tests()
    ii.declare_kind_instance(KIND, SCHEMA)
    try:
        yield
    finally:
        ii.reset_for_tests(saved)


@pytest.fixture
def envelopes() -> Iterator[Any]:
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    saved = secret_registry.all()

    def put(key: str, **data: Any) -> Any:
        ref = SecretRef(scope=SCOPE, key=key)
        secret = Secret(ref, KIND, "test envelope", data, {}, Path("/dev/null"))
        secret_registry.register(key, secret, scope=SCOPE)
        return secret

    try:
        yield put
    finally:
        secret_registry._reset_for_testing(saved)


def _fields(**overrides: Any) -> dict[str, Any]:
    return {
        "instance_name": "prod",
        "base_url": "https://vendor.example",
        "network_name": "n1",
        "token": "t1",
    } | overrides


# --- declaration -------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-secrets-instance-1")
@pytest.mark.parametrize(
    "properties, problem",
    [
        ({"a": {"x-tap-secret": False, "x-tap-instance": "colour"}}, "not one of"),
        ({"a": {"x-tap-secret": False, "x-tap-instance": "address"}}, "exactly one field"),
        (
            {
                "a": {"x-tap-secret": False, "x-tap-instance": "name"},
                "b": {"x-tap-secret": False, "x-tap-instance": "name"},
            },
            "exactly one field",
        ),
        ({"a": {"x-tap-instance": "name"}}, "x-tap-secret"),
        (
            {
                "a": {"x-tap-secret": False, "x-tap-instance": "name"},
                "b": {"properties": {"c": {"x-tap-secret": False, "x-tap-instance": "address"}}},
            },
            "top-level",
        ),
        (
            {
                "a": {"x-tap-secret": False, "x-tap-instance": "name"},
                "b": {
                    "properties": {"c": {"properties": {"d": {"x-tap-secret": False, "x-tap-instance": "invariant"}}}}
                },
            },
            "top-level",
        ),
        (
            {
                "a": {"x-tap-secret": False, "x-tap-instance": "name"},
                "b": {"type": "array", "items": {"x-tap-secret": False, "x-tap-instance": "address"}},
            },
            "top-level",
        ),
    ],
)
def test_marks_breaking_a_rule_are_refused(properties: dict[str, Any], problem: str) -> None:
    with pytest.raises(ii.InstanceDeclarationError, match=problem):
        ii.instance_fields_of({"properties": properties})


@pytest.mark.spec("req-tap-cares-secrets-instance-1")
def test_unmarked_kinds_are_not_checked_and_marked_ones_are_read() -> None:
    assert ii.instance_fields_of({"properties": {"token": {"type": "string"}}}) is None
    assert ii.fields_for(KIND) == ii.InstanceFields("instance_name", ("base_url",), ("network_name",))


@pytest.mark.spec("req-tap-cares-secrets-instance-1")
def test_two_components_must_mark_a_kind_identically() -> None:
    ii.declare_kind_instance(KIND, SCHEMA)  # the same marks again: fine
    other = {"properties": {**SCHEMA["properties"], "network_name": {"type": "string", "x-tap-secret": False}}}
    with pytest.raises(ii.InstanceDeclarationError, match="marks it identically"):
        ii.declare_kind_instance(KIND, other)


@pytest.mark.spec("req-tap-cares-secrets-instance-1")
def test_a_component_declaration_with_bad_marks_is_refused() -> None:
    from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration

    bad = {"properties": {"instance_name": {"type": "string", "x-tap-instance": "name"}}}

    class _Component:
        SECRET_KINDS = {"ir5_other_kind": bad}

    with pytest.raises(ConfigurationDeclarationError, match="x-tap-secret"):
        check_declaration(_Component)


# --- agreement ----------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-secrets-instance-2")
def test_envelopes_of_one_instance_must_agree(envelopes: Any) -> None:
    first = envelopes("a", **_fields(token="ta"))
    envelopes("b", **_fields(token="tb"))  # another account: different credential, same instance
    envelopes("c", **_fields(instance_name="other", base_url="https://elsewhere.example"))
    assert ii.conflicts_with(first) == []
    envelopes("d", **_fields(base_url="https://vendor.example/", network_name="n2"))
    (conflict,) = ii.conflicts_with(first)
    assert (conflict.second, conflict.fields) == (f"{SCOPE}:d", ("base_url", "network_name"))
    text = ii.describe(conflict)
    assert ii.CONFLICT_REASON in text and "differ as written" in text
    assert "https://vendor.example" not in text and "n2" not in text, "a refusal never names a value"


@pytest.mark.spec("req-tap-cares-secrets-instance-2")
@pytest.mark.django_db
def test_a_disagreeing_envelope_is_refused_at_run_start(envelopes: Any) -> None:
    from tap_cares.run_record import RunConfigurationRefusedAtStart, _check_envelope

    envelopes("a", **_fields())
    _check_envelope(f"{SCOPE}:a", {KIND: SCHEMA}, uuid.uuid4())  # alone, it runs
    envelopes("b", **_fields(network_name="n2"))
    with pytest.raises(RunConfigurationRefusedAtStart, match="instance_conflict"):
        _check_envelope(f"{SCOPE}:a", {KIND: SCHEMA}, uuid.uuid4())


@pytest.mark.spec("req-tap-cares-secrets-instance-3")
def test_the_probe_reports_each_conflict_once(envelopes: Any) -> None:
    from tap_cares.health import probe_instance_agreement

    envelopes("a", **_fields())
    assert probe_instance_agreement().status.value == "healthy"
    envelopes("b", **_fields(base_url="https://other.example"))
    result = probe_instance_agreement()
    assert result.status.value == "degraded"
    (only,) = result.context["conflicts"]
    assert sorted(only["envelopes"]) == [f"{SCOPE}:a", f"{SCOPE}:b"] and only["fields"] == ["base_url"]


# --- the vendor's id ----------------------------------------------------------------------------


def _complete_run(
    config_id: uuid.UUID, name: str, vendor_id: str, *, minutes_ago: int, started_minutes_ago: int | None = None
) -> None:
    from tap_cares.models import CollectionJob
    from tap_cares.runs import RunStatus

    at = timezone.now() - timedelta(minutes=minutes_ago)
    began = timezone.now() - timedelta(minutes=started_minutes_ago) if started_minutes_ago is not None else at
    job = CollectionJob.objects.create(
        name="ir5 run",
        description="fixture",
        status=RunStatus.COMPLETE,
        conclusion="complete",
        started_at=began,
        finished_at=at,
        run_configuration_id=config_id,
        instance_kind=KIND,
        instance_name=name,
        instance_id=vendor_id,
    )
    CollectionJob.objects.filter(pk=job.pk).update(owner_job_id=job.entity_id)  # type: ignore[misc]


@pytest.mark.spec("req-tap-cares-secrets-instance-4")
@pytest.mark.django_db
def test_an_id_another_configuration_recorded_differently_is_misconfigured() -> None:
    mine, other = uuid.uuid4(), uuid.uuid4()
    _complete_run(other, "prod", "sub-1", minutes_ago=5)
    check = ii.check_instance_id(KIND, "prod", "sub-2", mine)
    assert check.reused_by == ((str(other), "sub-1"),)
    assert ii.outcome(check) == ii.MISCONFIGURED


@pytest.mark.spec("req-tap-cares-secrets-instance-5")
@pytest.mark.django_db
def test_even_this_configurations_own_change_is_refused_and_a_first_run_agrees() -> None:
    """Owner ruling ID6 (a): an install-id change under one name is always refused."""
    mine = uuid.uuid4()
    assert ii.outcome(ii.check_instance_id(KIND, "prod", "sub-1", mine)) == ii.AGREES  # first run
    _complete_run(mine, "prod", "sub-1", minutes_ago=10)
    _complete_run(mine, "prod", "sub-0", minutes_ago=20)  # older: only the latest counts
    assert ii.outcome(ii.check_instance_id(KIND, "prod", "sub-1", mine)) == ii.AGREES
    check = ii.check_instance_id(KIND, "prod", "sub-9", mine)
    assert (check.own_previous, check.reused_by) == ("sub-1", ())
    assert ii.outcome(check) == ii.MISCONFIGURED
    message = ii.mismatch_message(KIND, "prod", "sub-9", check)
    assert ii.ID_MISMATCH_REASON in message and "acknowledge_instance_id" in message


@pytest.mark.spec("req-tap-cares-secrets-instance-6")
@pytest.mark.django_db
def test_one_id_under_two_names_is_reported() -> None:
    _complete_run(uuid.uuid4(), "staging", "sub-1", minutes_ago=5)
    check = ii.check_instance_id(KIND, "prod", "sub-1", uuid.uuid4())
    assert check.shared_with == ("staging",)
    assert ii.outcome(check) == ii.AGREES, "a shared id warns; it does not refuse"


@pytest.mark.spec("req-tap-cares-secrets-instance-4")
@pytest.mark.django_db
def test_confirm_instance_accepts_a_first_id_and_refuses_another(envelopes: Any) -> None:
    envelopes("a", **_fields())
    mine = uuid.uuid4()
    ctx = _context("a", mine)
    ctx.confirm_instance("sub-1")
    assert ctx.instance == (KIND, "prod", "sub-1")
    _complete_run(mine, "prod", "sub-1", minutes_ago=5)
    with pytest.raises(ii.InstanceIdMismatchError, match=ii.ID_MISMATCH_REASON):
        _context("a", mine).confirm_instance("sub-2")


@pytest.mark.spec("req-tap-cares-secrets-instance-7")
@pytest.mark.spec("req-tap-cares-secrets-instance-4")
@pytest.mark.django_db
def test_an_emitter_records_its_instance_and_another_configuration_reusing_the_name_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tap_cares.models import EmissionJob
    from tap_cares.tests import emitter_kit
    from tap_cares.tests.fakes import FAKE_EMITTER_ENVELOPE_KIND

    send = {"send": "upload", "answer": "delivered", "status": 200}
    with emitter_kit.emitter_world() as world:
        # The kit's envelope kind read with its non-secret base_url as the instance name, for this test only;
        # its declarations stay as the kit makes them.
        marked = ii.InstanceFields("base_url", (), ())
        monkeypatch.setattr(ii, "fields_for", lambda kind: marked if kind == FAKE_EMITTER_ENVELOPE_KIND else None)
        first = world.run(world.configure("scripted", [{"instance": "sub-1"}, send], name="first"))
        job = EmissionJob.objects.get(entity_id=first.entity_id)
        assert job.status == "complete", job.failure
        assert (job.instance_kind, job.instance_name, job.instance_id) == (
            FAKE_EMITTER_ENVELOPE_KIND,
            "https://destination.invalid",
            "sub-1",
        )
        second = world.run(world.configure("scripted", [{"instance": "sub-2"}, send], name="second"))
        assert second.failure_kind == "misconfigured" and ii.ID_MISMATCH_REASON in second.failure
        assert not EmissionJob.objects.get(entity_id=second.entity_id).sends, "the refused run sent nothing"


@pytest.mark.spec("req-tap-cares-secrets-instance-2")
@pytest.mark.parametrize("theirs", [{"network_name": 1}, {}], ids=["true-vs-1", "missing-vs-present"])
def test_agreement_compares_exact_json(envelopes: Any, theirs: dict[str, Any]) -> None:
    """true is not 1, and a missing field is not the same as one present (PR #1862 review)."""
    first = envelopes("a", **_fields(network_name=True))
    other = _fields()
    other.pop("network_name")
    envelopes("b", **(other | theirs))
    assert [c.fields for c in ii.conflicts_with(first)] == [("network_name",)]


@pytest.mark.spec("req-tap-cares-secrets-instance-6")
@pytest.mark.django_db
def test_a_superseded_record_does_not_warn() -> None:
    """Each configuration counts by its latest record: a name that has since moved on shares nothing."""
    staging = uuid.uuid4()
    _complete_run(staging, "staging", "sub-1", minutes_ago=10)
    _complete_run(staging, "staging", "sub-2", minutes_ago=1)
    assert ii.check_instance_id(KIND, "prod", "sub-1", uuid.uuid4()).shared_with == ()


def _context(secret_key: str, config_id: uuid.UUID) -> Any:
    from tap_cares.collectors.config import CollectorConfig
    from tap_cares.run_context import CollectionContext

    config = CollectorConfig(
        collector_entity_id=uuid.uuid4(),
        collection_job_entity_id=uuid.uuid4(),
        run_configuration_entity_id=config_id,
        run_configuration_history_id=1,
        run_configuration_version=1,
        settings={},
        secret_ref=f"{SCOPE}:{secret_key}",
    )
    return CollectionContext(config, collector_class=object, registry_key=f"{SCOPE}:c", run=None)


@pytest.mark.spec("req-tap-cares-secrets-instance-4")
@pytest.mark.django_db
def test_a_collector_that_catches_the_refusal_still_writes_nothing(envelopes: Any) -> None:
    envelopes("a", **_fields())
    _complete_run(uuid.uuid4(), "prod", "sub-1", minutes_ago=1)
    ctx = _context("a", uuid.uuid4())
    with pytest.raises(ii.InstanceIdMismatchError):
        ctx.confirm_instance("sub-2")
    with pytest.raises(ii.InstanceIdMismatchError, match=ii.ID_MISMATCH_REASON):
        ctx.import_grift({"metadata": {}, "_reserved": {}, "batches": []}, dangling_edge_mode="strict")
    late = _context("a", uuid.uuid4())
    late.produced_batches.append(("batch", "imported"))
    with pytest.raises(ValueError, match="before any GRIFT"):
        late.confirm_instance("sub-1")


# --- acknowledging a new id (owner ruling ID6) --------------------------------------------------


@pytest.mark.spec("req-tap-cares-secrets-instance-8")
@pytest.mark.django_db
def test_a_shared_instance_recovers_through_an_acknowledgement(envelopes: Any) -> None:
    """Grok's case on #1862: two configurations recorded sub-1, the install is replaced, every run is refused
    until an operator acknowledges sub-2; then sub-2 runs everywhere and sub-1 is refused."""
    from tap_auth.actors import acting_as
    from tap_cares.services.instance_identity import acknowledge_instance_id
    from tap_cares.tests.test_run_configuration_model import _operator

    first, second = uuid.uuid4(), uuid.uuid4()
    _complete_run(first, "prod", "sub-1", minutes_ago=10)
    _complete_run(second, "prod", "sub-1", minutes_ago=9)
    for config in (first, second):
        assert ii.outcome(ii.check_instance_id(KIND, "prod", "sub-2", config)) == ii.MISCONFIGURED
    with acting_as(_operator("cares.configure", "grid.read", "grid.write")):
        node = acknowledge_instance_id(
            secret_kind=KIND, instance_name="prod", vendor_id="sub-2", reason="reinstalled 2026-12-07"
        )
    assert (node.acknowledged_id, node.reason) == ("sub-2", "reinstalled 2026-12-07")
    for config in (first, second):
        assert ii.outcome(ii.check_instance_id(KIND, "prod", "sub-2", config)) == ii.AGREES
    stale = ii.check_instance_id(KIND, "prod", "sub-1", first)
    assert stale.reused_by == ((ii.ACKNOWLEDGED, "sub-2"),) and ii.outcome(stale) == ii.MISCONFIGURED


@pytest.mark.spec("req-tap-cares-secrets-instance-8")
@pytest.mark.django_db
def test_acknowledging_needs_the_capability_and_keeps_history() -> None:
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from tap_cares.models import InstanceIdAcknowledgement
    from tap_cares.tests.test_run_configuration_model import _operator

    reader = _operator("grid.read")  # can read, cannot configure
    with pytest.raises(CommandError, match="refused"):
        call_command("acknowledge_instance_id", KIND, "prod", vendor_id="sub-2", operator=reader.username, reason="r")
    assert not InstanceIdAcknowledgement.objects.exists()
    operator = _operator("cares.configure", "grid.read", "grid.write")
    call_command(
        "acknowledge_instance_id", KIND, "prod", vendor_id="sub-2", operator=operator.username, reason="reinstall"
    )
    call_command("acknowledge_instance_id", KIND, "prod", vendor_id="sub-3", operator=operator.username, reason="again")
    node = InstanceIdAcknowledgement.objects.get(secret_kind=KIND, instance_name="prod")
    assert node.acknowledged_id == "sub-3" and node.acknowledged_by == operator.pk
    assert [h.acknowledged_id for h in node.history.order_by("history_id")] == ["sub-2", "sub-3"]
    with pytest.raises(CommandError, match="marks no x-tap-instance name"):
        call_command(
            "acknowledge_instance_id", "unmarked_kind", "prod", vendor_id="x", operator=operator.username, reason="r"
        )


@pytest.mark.spec("req-tap-cares-secrets-instance-8")
@pytest.mark.django_db
def test_a_run_that_started_before_the_acknowledgement_does_not_undo_it(envelopes: Any) -> None:
    """#1862 review round 2: a long run confirms sub-1, the operator acknowledges sub-2, then the old run
    finishes. It started before the acknowledgement, so it does not count."""
    from tap_auth.actors import acting_as
    from tap_cares.services.instance_identity import acknowledge_instance_id
    from tap_cares.tests.test_run_configuration_model import _operator

    first, second = uuid.uuid4(), uuid.uuid4()
    _complete_run(first, "prod", "sub-1", minutes_ago=30)
    with acting_as(_operator("cares.configure", "grid.read", "grid.write")):
        acknowledge_instance_id(secret_kind=KIND, instance_name="prod", vendor_id="sub-2", reason="reinstall")
    _complete_run(second, "prod", "sub-1", minutes_ago=0, started_minutes_ago=20)  # finished after the ack
    assert ii.outcome(ii.check_instance_id(KIND, "prod", "sub-2", first)) == ii.AGREES


@pytest.mark.spec("req-tap-cares-secrets-instance-8")
@pytest.mark.django_db
def test_no_generic_write_can_move_the_acknowledged_id() -> None:
    """#1862 review round 2: a grid writer without cares.configure cannot create, change or retire the node."""
    from tap_auth.actors import acting_as
    from tap_cares.services.instance_identity import acknowledge_instance_id
    from tap_cares.tests.test_run_configuration_model import _operator
    from tap_grid.caller_context import CallerContext
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    writer = _operator("cares.configure", "grid.read", "grid.write")
    with acting_as(writer):
        node = acknowledge_instance_id(secret_kind=KIND, instance_name="prod", vendor_id="sub-2", reason="r")
    plain = _operator("grid.read", "grid.write", "grid.delete")  # may write the grid, may not configure
    ctx = CallerContext(user=plain, batch_name="generic", batch_description="a generic write")
    patch = WriteOperation(verb="patch_node", target=node.entity_id, payload={"acknowledged_id": "sub-x"})
    create = WriteOperation(
        verb="create_node",
        type_slug="instance_id_acknowledgement",
        payload={
            "name": "x",
            "secret_kind": KIND,
            "instance_name": "other",
            "acknowledged_id": "sub-x",
            "reason": "r",
            "acknowledged_by": writer.pk,
            "acknowledged_at": "2026-12-07T00:00:00+00:00",
        },
    )
    retire = WriteOperation(verb="delete_node", target=node.entity_id)
    for op in (patch, create, retire):
        with acting_as(plain):
            result = write_batch([op], caller_context=ctx)
        assert not result.success, op.verb
        assert ii.ACK_WRITE_CODE in repr(result), (op.verb, result)
    node.refresh_from_db()
    assert node.acknowledged_id == "sub-2"
