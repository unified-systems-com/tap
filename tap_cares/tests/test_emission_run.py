"""Emitter runs end to end: arming, dry runs, outcomes, late evidence, records and redaction.

Spec: tap_cares/specs/spec-tap-cares-v0.md (req-tap-cares-v0-emitter-2, -3, -9, -11, -12, -13, -15,
-17, -20, -25, -26), spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-emitter-arming-1..4,
-credential-3), spec-tap-cares-run.md (req-tap-cares-run-lifecycle-3, -node-5).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from tap_cares.tests import emitter_kit as kit
from tap_cares.tests.emitter_kit import WIRE, EmitterWorld, emitter_world

SEND: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200, "ref": "remote-1"}]


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


def _armed(world: EmitterWorld, script: list[dict[str, Any]] = SEND, **kw: Any) -> Any:
    config = world.configure("scripted", script, **kw)
    world.arm(config)
    return config


@pytest.mark.django_db(transaction=True)
class TestArming:
    def test_a_new_configuration_is_unarmed_and_sends_nothing(self, world):
        job = world.run(world.configure("scripted", SEND))
        assert (job.status, job.dry_run, job.dry_run_reason, job.outcome) == ("complete", True, "unarmed", "not_sent")
        assert WIRE == []
        assert [s["proceeded"] for s in job.sends] == [False]

    def test_armed_configuration_sends(self, world):
        job = world.run(_armed(world))
        assert (job.status, job.dry_run, job.outcome) == ("complete", False, "delivered")
        assert [w["operation"] for w in WIRE] == ["upload"]
        assert job.sends[0]["remote_reference"] == "remote-1"

    def test_requested_dry_run_of_an_armed_configuration_sends_nothing(self, world):
        job = world.run(_armed(world), dry_run=True)
        assert (job.dry_run, job.dry_run_reason, job.outcome) == (True, "requested", "not_sent")
        assert WIRE == []

    def test_arming_is_per_configuration(self, world):
        armed = _armed(world)
        other = world.configure("scripted", SEND)
        assert world.run(other).dry_run_reason == "unarmed"
        assert world.run(armed).dry_run is False

    def test_arm_binds_the_prior_revision_and_its_own_write_is_not_stale(self, world):
        from tap_cares.models import RunConfiguration

        config = world.configure("scripted", SEND)
        prior = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("-history_id")[0]
        record = world.arm(config)
        assert record["after"]["armed_history_id"] == prior.history_id
        assert world.run(config).dry_run is False

    @pytest.mark.parametrize(
        "edit",
        [
            {"settings": {"script": [{"send": "other", "answer": "delivered"}]}},
            {"name": "renamed"},
            {"description": "changed"},
            {"secret_ref": f"{kit.SCOPE}:other"},
        ],
    )
    def test_any_change_rearms(self, world, edit):
        config = _armed(world)
        world.edit(config, **edit)
        job = world.run(config)
        assert (job.dry_run, job.dry_run_reason) == (True, "arm_stale")
        assert WIRE == []

    def test_changed_code_version_is_stale(self, world, monkeypatch):
        config = _armed(world)
        monkeypatch.setattr(kit.ScriptedEmitter, "EMITTER_VERSION", 2)
        assert world.run(config).dry_run_reason == "arm_stale"

    def test_changed_source_hash_is_stale(self, world, monkeypatch):
        config = _armed(world)
        monkeypatch.setattr("tap_cares.run_record.source_hash", lambda cls: "f" * 64)
        assert world.run(config).dry_run_reason == "arm_stale"

    def test_rearming_after_a_change_sends_again(self, world):
        config = _armed(world)
        world.edit(config, name="renamed")
        world.arm(config)
        assert world.run(config).dry_run is False

    def test_disarm(self, world):
        config = _armed(world)
        world.arm(config, on=False)
        assert world.run(config).dry_run_reason == "unarmed"

    def test_arming_writes_its_own_audit_batch(self, world):
        from tap_grid.models import Batch

        record = world.arm(world.configure("scripted", SEND))
        batch = Batch.objects.get(entity_id=record["batch"])
        assert batch.source == "cares.arm_emitters"
        assert batch.metadata["arm_emitter"]["after"]["send_authority"] is True

    def test_only_arm_emitter_writes_the_arming_fields(self, world):
        from tap_cares.services import update_run_configuration
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        config = world.configure("scripted", SEND)
        with pytest.raises(TypeError):
            update_run_configuration(config.entity_id, send_authority=True)  # type: ignore[call-arg]
        result = write_batch(
            [WriteOperation(verb="patch_node", target=config.entity_id, payload={"send_authority": True})]
        )
        assert not result.success
        assert "arm_emitter" in str([e.message for r in result.results for e in r.errors])

    def test_arming_needs_the_capability(self, world):
        from tap_auth.actors import acting_as
        from tap_auth.errors import CapabilityDenied
        from tap_cares.tests.test_run_configuration_model import _operator

        config = world.configure("scripted", SEND)
        with acting_as(_operator("cares.configure", "cares.run_emitters")), pytest.raises(CapabilityDenied):
            world.arm(config)

    def test_seeded_not_configurable_configuration_is_armed_the_same_way(self, world):
        config = world.seeded("fixed")
        assert world.run(config).dry_run_reason == "unarmed"
        world.arm(config)
        job = world.run(config)
        assert (job.dry_run, job.outcome) == (False, "delivered")


@pytest.mark.django_db(transaction=True)
class TestOutcomes:
    @pytest.mark.parametrize(
        ("script", "status", "outcome", "failure_kind"),
        [
            (SEND, "complete", "delivered", ""),
            ([{"send": "u", "answer": "refused", "status": 403}], "failed", "refused", "refused"),
            ([{"send": "u", "answer": "partial", "accepted": 3, "rejected": 1}], "failed", "partial", "partial"),
            ([{"send": "u", "answer": None}], "failed", "unknown", "unknown"),
            ([{"send": "u", "answer": "unknown"}], "failed", "unknown", "unknown"),
            (
                [{"send": "a", "answer": "delivered"}, {"send": "b", "answer": "refused"}],
                "failed",
                "partial",
                "partial",
            ),
            ([], "failed", "not_sent", "not_sent"),
        ],
    )
    def test_outcome_and_close(self, world, script, status, outcome, failure_kind):
        job = world.run(_armed(world, script))
        assert (job.status, job.outcome, job.failure_kind) == (status, outcome, failure_kind)

    def test_conclusion_after_a_timeout_then_idempotent_retry(self, world):
        script = [
            {"send": "u", "idempotency_key": "k1", "answer": "unknown"},
            {"send": "u", "idempotency_key": "k1", "answer": "delivered"},
            {"conclude": "delivered"},
        ]
        job = world.run(_armed(world, script))
        assert (job.status, job.outcome) == ("complete", "delivered")
        assert [s.get("idempotency_key") for s in job.sends] == ["k1", "k1"]

    def test_a_later_proceeding_attempt_clears_the_conclusion(self, world):
        script: list[dict[str, Any]] = [{"send": "u", "answer": "delivered"}, {"conclude": "delivered"}, {"send": "v", "answer": None}]
        job = world.run(_armed(world, script))
        assert not job.delivery_conclusion.get("outcome")
        assert job.outcome == "unknown"

    def test_definite_answer_is_never_overwritten(self, world):
        from tap_cares.emission import EmissionContext, SendPermit
        from tap_cares.models import EmissionJob

        job = world.run(_armed(world))
        ctx = EmissionContext(str(job.entity_id), dry_run=False, deadline_at=job.deadline_at)
        ctx.record_outcome(SendPermit(str(job.entity_id), 0, True), "refused")
        assert EmissionJob.objects.get(entity_id=job.entity_id).sends[0]["outcome"] == "delivered"

    def test_versions_recorded(self, world):
        script = [*SEND, {"versions": {"payload_format": "v2", "destination_api": "2026-01"}}]
        job = world.run(_armed(world, script))
        assert (job.payload_format_version, job.destination_api_version) == ("v2", "2026-01")

    def test_unprintable_remote_reference_refused(self, world):
        job = world.run(_armed(world, [{"send": "u", "answer": "delivered", "ref": "bad‮ref"}]))
        assert job.status == "failed"
        assert "remote_reference" in job.failure


@pytest.mark.django_db(transaction=True)
class TestRecord:
    def test_job_is_its_own_owner_and_linked_to_its_emitter(self, world):
        from tap_grid.models import Edge

        job = world.run(_armed(world))
        assert job.owner_job_id == job.entity_id
        assert Edge.objects.filter(
            from_entity_id=world.emitters["scripted"].entity_id,
            to_entity_id=job.entity_id,
            edge_type="HAS_EMISSION_JOB",
        ).exists()

    def test_code_identity_deadline_and_pin_recorded(self, world):
        from tap_cares.models import RunConfiguration

        config = _armed(world)
        job = world.run(config)
        latest = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("-history_id")[0]
        assert job.emitter_version == 1 and len(job.source_hash) == 64 and job.plugin_slug == kit.SCOPE
        assert job.deadline_at is not None and job.task_started_at is not None
        assert (job.deadline_at - job.task_started_at).total_seconds() == 300
        assert job.run_configuration_history_id == latest.history_id
        assert job.secret_ref == f"{kit.SCOPE}:main"

    def test_lifecycle_batch_sealed(self, world):
        from tap_grid.models import Batch, BatchStatus

        job = world.run(_armed(world))
        batch = Batch.objects.get(entity_id=job.entity.last_changed_batch_id)
        assert (batch.source, batch.status) == ("tap_cares.emitter", BatchStatus.CLOSED)

    def test_two_configurations_two_credentials(self, world):
        a = _armed(world, secret="main")
        b = _armed(world, secret="other")
        world.run(a)
        world.run(b)
        assert [w["token"] for w in WIRE] == [kit.TOKEN, kit.OTHER_TOKEN]

    def test_missing_envelope_is_misconfigured_and_sends_nothing(self, world):
        config = world.configure("scripted", SEND, secret="nowhere")
        world.arm(config)
        job = world.run(config)
        assert (job.status, job.failure_kind) == ("failed", "misconfigured")
        assert WIRE == []

    def test_exception_closes_failed_with_its_kind(self, world):
        # The task re-raises (the queue records the failure); ImmediateBackend records it as FAILED.
        job = world.run(_armed(world, [{"raise": "RuntimeError", "message": "boom"}]))
        assert (job.status, job.failure_kind, job.closed_by) == ("failed", "error", "run")
        assert "boom" in job.failure

    def test_nothing_secret_is_kept(self, world, caplog):
        from tap_cares.models import EmissionJob
        from tap_grid.models import Batch

        caplog.set_level("DEBUG")
        job = world.run(_armed(world, [*SEND, {"secret_in_error": True}]))
        stored = json.dumps(
            {
                "job": {f.name: str(getattr(job, f.name)) for f in EmissionJob._meta.fields},
                "batches": [str(b.metadata) + b.description + b.name for b in Batch.objects.all()],  # type: ignore[attr-defined]
            }
        )
        assert kit.TOKEN not in stored
        assert "REDACTED" in job.failure
        assert kit.TOKEN not in caplog.text


@pytest.mark.django_db(transaction=True)
class TestStickyClose:
    def test_terminal_status_is_sticky(self, world):
        from tap_cares.emission import close_run
        from tap_cares.models import EmissionJob

        job = world.run(_armed(world))
        assert close_run(str(job.entity_id), "failed", failure_kind="error") is False
        assert EmissionJob.objects.get(entity_id=job.entity_id).status == "complete"

    def test_record_send_refused_after_close(self, world):
        from tap_cares.emission import EmissionContext, SendRefused

        job = world.run(_armed(world))
        ctx = EmissionContext(str(job.entity_id), dry_run=False, deadline_at=job.deadline_at)
        with pytest.raises(SendRefused):
            ctx.record_send("again")


@pytest.mark.django_db(transaction=True)
class TestCommands:
    def test_run_emitter_defaults_to_a_dry_run(self, world):
        from django.core.management import call_command

        from tap_cares.tests.test_run_configuration_model import _operator

        config = _armed(world)
        user = _operator("cares.run_emitters")
        call_command(
            "run_emitter", world.key("scripted"), "--configuration", str(config.entity_id), "--as", user.username
        )
        assert WIRE == []
        call_command(
            "run_emitter",
            world.key("scripted"),
            "--configuration",
            str(config.entity_id),
            "--send",
            "--as",
            user.username,
        )
        assert len(WIRE) == 1

    def test_arm_emitter_command(self, world):
        from django.core.management import call_command

        from tap_cares.tests.test_run_configuration_model import _operator

        config = world.configure("scripted", SEND)
        call_command("arm_emitter", str(config.entity_id), "--on", "--as", _operator("cares.arm_emitters").username)
        assert world.run(config).dry_run is False
