"""Emitter runs end to end: arming, dry runs, outcomes, late evidence, records and redaction.

Spec: tap_cares/specs/spec-tap-cares-v0.md (req-tap-cares-v0-emitter-2, -3, -9, -11, -12, -13, -15,
-17, -20, -25, -26), spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-emitter-arming-1..4,
-credential-3), spec-tap-cares-run.md (req-tap-cares-run-lifecycle-3, -node-5).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest

from tap_cares.tests import emitter_kit as kit
from tap_cares.tests.emitter_kit import WIRE, EmitterWorld, emitter_world

SEND: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200, "ref": "remote-1"}]


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


def _armed(world: EmitterWorld, script: list[dict[str, Any]] | None = None, **kw: Any) -> Any:
    config = world.configure("scripted", SEND if script is None else script, **kw)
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
    @pytest.mark.spec("req-tap-cares-run-conclusion-8")
    @pytest.mark.parametrize(
        ("script", "conclusion", "reason", "outcome"),
        [
            (SEND, "complete", "", "delivered"),
            ([{"send": "u", "answer": "refused", "status": 403}], "failed", "scope_failed", "refused"),
            ([{"send": "u", "answer": "partial", "accepted": 3, "rejected": 1}], "partial", "scope_partial", "partial"),
            ([{"send": "u", "answer": None}], "failed", "scope_failed", "unknown"),
            ([{"send": "u", "answer": "unknown"}], "failed", "scope_failed", "unknown"),
            (
                [{"send": "a", "answer": "delivered"}, {"send": "b", "answer": "refused"}],
                "partial",
                "scope_partial",
                "partial",
            ),
            ([], "failed", "scope_failed", "not_sent"),
        ],
    )
    def test_outcome_and_close(self, world, script, conclusion, reason, outcome):
        """A normal return closes the lifecycle `complete`; the delivery result is the conclusion."""
        job = world.run(_armed(world, script))
        assert (job.status, job.failure_kind) == ("complete", "")
        assert (job.conclusion, job.conclusion_reason, job.outcome) == (conclusion, reason, outcome)
        (destination,) = job.report["scopes"]
        assert destination["kind"] == "destination"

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
        script: list[dict[str, Any]] = [
            {"send": "u", "answer": "delivered"},
            {"conclude": "delivered"},
            {"send": "v", "answer": None},
        ]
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
        job = world.run(_armed(world, [{"send": "u", "answer": "delivered", "ref": "bad\u202eref"}]))
        assert job.status == "failed"
        assert "remote_reference" in job.failure

    def test_counts_the_emitter_labels_are_kept_on_the_attempt(self, world):
        """Q10 (George r15): extra tallies under the emitter's own labels; core never reads them."""
        counts = {"accepted": 6, "created": 4, "rejected": 0, "gap_fill_only": 2}
        script = [{"send": "ingest", "answer": "delivered", "status": 202, "counts": counts}]
        job = world.run(_armed(world, script))
        assert (job.status, job.outcome) == ("complete", "delivered")
        assert job.sends[0]["counts"] == counts
        assert "accepted" not in job.sends[0]  # a label in counts is not the core accepted field

    def test_counts_do_not_decide_the_outcome(self, world):
        script = [{"send": "u", "answer": "delivered", "counts": {"rejected": 9}}]
        assert world.run(_armed(world, script)).outcome == "delivered"

    def test_no_counts_leaves_none_on_the_attempt(self, world):
        assert "counts" not in world.run(_armed(world)).sends[0]

    def test_a_label_that_is_not_a_string_is_refused(self):
        # Unreachable through the kit's JSON script, so checked on the validator itself.
        from tap_cares.emission import checked_count_mapping

        with pytest.raises(ValueError, match="non-empty string"):
            checked_count_mapping({3: 1})  # type: ignore[dict-item]

    @pytest.mark.parametrize(
        ("counts", "problem"),
        [
            ({"": 1}, "non-empty string"),
            ({"bad\u202elabel": 1}, "not printable"),
            ({"tab\tlabel": 1}, "not printable"),
            ({"created": -1}, "non-negative integer"),
            ({"created": 1.5}, "non-negative integer"),
            ({"created": True}, "non-negative integer"),
            ({"created": "4"}, "non-negative integer"),
            ([("created", 4)], "mapping"),
        ],
    )
    def test_malformed_counts_are_refused(self, world, counts, problem):
        job = world.run(_armed(world, [{"send": "u", "answer": "delivered", "counts": counts}]))
        assert job.status == "failed"
        assert problem in job.failure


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
        assert (job.status, job.failure_kind, job.conclusion_reason) == ("failed", "misconfigured", "misconfigured")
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
        assert (
            close_run(
                str(job.entity_id),
                "failed",
                conclusion="failed",
                conclusion_reason="error",
                report={},
                failure_kind="error",
            )
            is False
        )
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

    def test_run_emitter_self_test(self, world):
        import io

        from django.core.management import call_command

        from tap_cares.tests.test_run_configuration_model import _operator

        config = world.configure("scripted", [{"self_test": "pass"}, *SEND])
        out = io.StringIO()
        user = _operator("cares.run_emitters")
        args = ["run_emitter", world.key("scripted"), "--configuration", str(config.entity_id)]
        call_command(*args, "--self-test", "--as", user.username, stdout=out)
        assert "self-test ready; complete" in out.getvalue() and WIRE == []

    def test_arm_emitter_command(self, world):
        from django.core.management import call_command

        from tap_cares.tests.test_run_configuration_model import _operator

        config = world.configure("scripted", SEND)
        call_command("arm_emitter", str(config.entity_id), "--on", "--as", _operator("cares.arm_emitters").username)
        assert world.run(config).dry_run is False


@pytest.mark.django_db(transaction=True)
class TestAccountConfirmation:
    """req-tap-cares-runconfig-credential-5, -6: an emitter confirms the account its credential reached."""

    ACCT = [{"account": "acct-1"}, *SEND]

    def test_the_identity_is_recorded_on_the_job(self, world):
        job = world.run(_armed(world, self.ACCT))
        assert (job.status, job.account_identity) == ("complete", "acct-1")

    def test_the_same_account_again_runs(self, world):
        config = _armed(world, self.ACCT)
        world.run(config)
        assert world.run(config).status == "complete"

    def test_another_account_in_the_series_is_misconfigured_before_any_send(self, world):
        config = world.configure("scripted", self.ACCT)
        assert world.run(config).status == "complete"  # a dry run still confirms the account
        config = world.edit(config, settings={"script": [{"account": "acct-2"}, *SEND]})
        world.arm(config)
        job = world.run(config)
        assert (job.status, job.failure_kind, job.account_identity) == ("failed", "misconfigured", "acct-2")
        assert "acct-1" in job.failure and job.sends == [] and WIRE == []

    def test_a_caught_mismatch_still_cannot_send(self, world):
        config = world.configure("scripted", self.ACCT)
        world.run(config)
        config = world.edit(config, settings={"script": [{"account": "acct-2", "swallow": True}, *SEND]})
        world.arm(config)
        job = world.run(config)
        assert (job.status, job.failure_kind, job.conclusion_reason) == ("failed", "misconfigured", "misconfigured")
        assert job.sends == [] and WIRE == []

    def test_another_secret_ref_starts_a_new_series(self, world):
        config = world.configure("scripted", self.ACCT)
        world.run(config)
        config = world.edit(
            config, secret_ref=f"{kit.SCOPE}:other", settings={"script": [{"account": "acct-2"}, *SEND]}
        )
        assert world.run(config).status == "complete"

    def test_a_failed_run_is_not_the_series_previous(self, world):
        config = world.configure("scripted", [{"account": "acct-1"}, {"raise": "RuntimeError", "message": "boom"}])
        world.run(config)
        config = world.edit(config, settings={"script": [{"account": "acct-2"}, *SEND]})
        assert world.run(config).status == "complete"

    def test_after_a_proceeding_send_it_is_refused(self, world):
        job = world.run(_armed(world, [*SEND, {"account": "acct-1"}]))
        assert job.status == "failed" and "before the first send" in job.failure
        assert job.account_identity is None


@pytest.mark.django_db(transaction=True)
class TestSelfTest:
    """req-tap-cares-v0-emitter-27: phase 1 of every run, and the whole of a self_test_only run."""

    def test_a_passing_self_test_is_recorded_and_the_run_goes_on(self, world):
        job = world.run(_armed(world, [{"self_test": "pass"}, *SEND]))
        assert (job.status, job.outcome, job.run_mode) == ("complete", "delivered", "full")
        assert job.self_test["status"] == "ready" and job.self_test["runnable"] is True
        assert job.self_test["collector_registry"] == world.key("scripted")

    def test_a_warning_still_runs(self, world):
        assert world.run(_armed(world, [{"self_test": "warn"}, *SEND])).status == "complete"

    @pytest.mark.parametrize("verdict", ["fail", "raise"])
    def test_a_failing_self_test_ends_the_run_not_ready_before_any_send(self, world, verdict):
        job = world.run(_armed(world, [{"self_test": verdict}, *SEND]))
        assert (job.status, job.failure_kind, job.conclusion_reason) == ("failed", "not_ready", "not_ready")
        assert job.self_test["runnable"] is False and job.sends == [] and WIRE == []

    def test_a_credential_in_the_hooks_error_is_never_stored(self, world):
        job = world.run(_armed(world, [{"self_test": "leak"}, *SEND]))
        assert job.status == "failed"
        assert kit.TOKEN not in json.dumps(job.self_test) and kit.TOKEN not in (job.failure or "")

    def test_self_test_only_sends_nothing_and_reads_no_arming(self, world):
        config = world.configure("scripted", [{"self_test": "pass"}, *SEND])  # never armed
        job = world.run(config, self_test_only=True)
        assert (job.status, job.run_mode, job.dry_run, job.dry_run_reason) == (
            "complete",
            "self_test_only",
            True,
            "self_test_only",
        )
        assert job.self_test["runnable"] is True and job.sends == [] and WIRE == []

    def test_self_test_only_fails_when_not_runnable(self, world):
        config = world.configure("scripted", [{"self_test": "fail"}, *SEND])
        job = world.run(config, self_test_only=True)
        assert (job.status, job.failure_kind, job.conclusion_reason) == ("failed", "not_ready", "not_ready")

    def test_an_emitter_with_no_self_test_runs_without_phase_one(self, world):
        job = world.run(world.seeded("fixed"), short="fixed")
        assert job.self_test == {}

    def test_self_test_only_is_refused_for_an_emitter_with_none(self, world):
        with pytest.raises(ValueError, match="NO_SELF_TEST"):
            world.run(world.seeded("fixed"), short="fixed", self_test_only=True)


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-runconfig-seed-guard-1")
def test_a_plugin_seed_cannot_schedule_an_emitter(world):
    """PR# 1401 - tap review: a seed writing a schedule onto an emitter's configuration is refused."""
    import uuid

    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Schedule
    from tap_cares.tests.emitter_kit import SCOPE
    from tap_grid.caller_context import CallerContext
    from tap_grid.seed_scope import plugin_seed_scope
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    config = world.seeded("fixed")
    schedule_id = uuid.uuid7()
    actor = get_builtin_actor(BOOTLOADER)
    with acting_as(actor), plugin_seed_scope(SCOPE):
        result = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="schedule",
                    entity_id=schedule_id,
                    payload={
                        "name": "seeded send",
                        "description": "",
                        "enabled": False,
                        "cron_expression": "0 * * * *",
                        "max_active_runs": 1,
                    },
                ),
                WriteOperation(
                    verb="create_edge",
                    from_target=schedule_id,
                    to_target=config.entity_id,
                    edge_type="SCHEDULED_TARGET",
                ),
            ],
            caller_context=CallerContext(user=actor),
            batch_name="test seed: an emitter schedule",
            batch_description="What a plugin bundle must not ship",
        )
    assert not result.success
    assert not Schedule.objects.filter(entity_id=schedule_id).exists()


@pytest.mark.django_db(transaction=True)
class TestCompleteIsNotDelivered:
    """A normal return that the destination refused closes `complete`, and no reader takes it as a
    good run (req-tap-cares-run-conclusion-9)."""

    REFUSED: ClassVar[list[dict[str, Any]]] = [{"account": "acct-1"}, {"send": "u", "answer": "refused", "status": 403}]

    @pytest.mark.spec("req-tap-cares-run-conclusion-9")
    def test_a_refused_delivery_is_no_reader_s_success(self, world):
        from tap_cares.run_configuration_status import run_status_of
        from tap_grid.models import Batch, BatchStatus

        config = _armed(world, self.REFUSED)
        job = world.run(config)
        assert (job.status, job.conclusion, job.outcome) == ("complete", "failed", "refused")
        # The lifecycle batch is failed, not closed.
        assert Batch.objects.get(entity_id=job.entity.last_changed_batch_id).status == BatchStatus.FAILED
        # The configuration's status counts no success.
        status = run_status_of([config])[config.entity_id]
        assert status.last_success_at is None and status.failure_streak == 1
        # The account-identity lookup skips it: another account is not a mismatch with a run that
        # never delivered.
        config = world.edit(config, settings={"script": [{"account": "acct-2"}, *SEND]})
        world.arm(config)
        later = world.run(config)
        assert (later.status, later.conclusion, later.account_identity) == ("complete", "complete", "acct-2")


@pytest.mark.django_db(transaction=True)
class TestDeclarationAndLateEvidence:
    """Owner ruling 2026-12-01 (Q112a): the declaration is persisted at declare time."""

    @pytest.mark.spec("req-tap-cares-run-report-5")
    def test_the_declaration_is_on_the_row_while_running(self, world):
        from tap_cares.models import EmissionJob

        script: list[dict[str, Any]] = [{"send": "upload", "answer": None}, {"abandon": "deadline_exceeded"}]
        job = world.run(_armed(world, script))
        # The declaration reached the row before the mop-up closed the job, or it could not show here.
        assert EmissionJob.objects.get(entity_id=job.entity_id).declared_scopes == [
            {"kind": "destination", "key": "scripted"}
        ]
        assert job.status == "abandoned"
        (scope,) = job.report["scopes"]
        assert (scope["kind"], scope["key"], scope["status"], scope["reason"]) == (
            "destination",
            "scripted",
            "failed",
            "run_abandoned",
        )
        assert job.report["scopes_declared"] == "lost"

    @pytest.mark.spec("req-tap-cares-run-report-12")
    def test_late_evidence_amends_the_abandoned_jobs_destination_scope(self, world):
        from tap_cares.run_report import abandoned_report

        script: list[dict[str, Any]] = [
            {"send": "upload", "answer": None},
            {"abandon": "deadline_exceeded"},
            {"answer_previous": "delivered", "status": 200},
        ]
        job = world.run(_armed(world, script))
        assert (job.status, job.conclusion, job.conclusion_reason) == ("abandoned", "failed", "deadline_exceeded")
        assert job.outcome == "delivered"
        (scope,) = job.report["scopes"]
        assert scope["status"] == "complete" and "reason" not in scope and scope["amended_at"]
        # Everything but the destination scope stays as the mop-up sealed it.
        sealed = abandoned_report(
            failure_kind="deadline_exceeded", visible_scopes=[{"kind": "destination", "key": "scripted"}]
        )
        after = dict(job.report)
        del after["scopes"]
        del sealed["scopes"]
        assert json.dumps(after, sort_keys=True) == json.dumps(sealed, sort_keys=True)
        assert [d["message_code"] for d in job.report["diagnostics"]["error"]["entries"]] == ["RUN_ABANDONED_NO_REPORT"]
