"""A reusable kit for tests that run emitters end to end.

`ScriptedEmitter` does what its configuration's ``script`` setting says, step by step, and makes no
real request: each request it would make is appended to `WIRE` (the stand-in for the destination),
and only when its permit proceeds. A test (or a scenario in `scenario_kit`) drives any shape of run
by writing the script, not a new class:

    {"send": "upload", "answer": "delivered", "status": 200, "ref": "r-1"}
    {"send": "upload", "answer": None}          # request made, no answer: the attempt stays unknown
    {"send": "upload", "answer": "unknown"}     # an explicit unknown (a timeout after sending)
    {"send": "upload", "answer": "partial", "accepted": 3, "rejected": 1}
    {"send": "upload", "answer": "delivered", "counts": {"created": 4, "gap_fill_only": 2}}
    {"send": "upload", "idempotency_key": "k-1", "answer": "delivered"}
    {"account": "acct-1"}                       # ctx.confirm_account; "swallow": True catches a mismatch
    {"instance": "id-1"}                        # ctx.confirm_instance (owner ruling IR5); "swallow" as above
    {"conclude": "delivered"}
    {"versions": {"payload_format": "v2", "destination_api": "2026-01"}}
    {"raise": "RuntimeError", "message": "boom"}
    {"wait": "<gate name>"}                     # block until the test opens the gate (concurrency)
    {"answer_previous": "delivered", "status": 200}  # a late answer to the last proceeding attempt
    {"secret_in_error": true}                   # raise an error that echoes the envelope's token
    {"secret_in_interrupt": "KeyboardInterrupt"}  # the same, from a non-Exception (or "SystemExit")
    {"abort_interrupt": true}                   # not run: the clean-up hook is interrupted, echoing the token

`emitter_world()` registers the scripted emitters, reconciles their nodes, loads envelopes, and
returns a handle with helpers to create, arm, edit and run configurations. Tests under
`tap_cares/tests/` and future iterations import from here; nothing here is test-module state.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar, cast

from tap_cares import NOT_CONFIGURABLE
from tap_cares.emitters import NO_SELF_TEST, EmitterBase
from tap_cares.tests.fakes import FAKE_EMITTER_ENVELOPE_KIND, FAKE_EMITTER_ENVELOPE_SCHEMA

SCOPE = "emitter_kit"
TOKEN = "tok-s3cr3t-value-0042"
OTHER_TOKEN = "tok-other-account-0099"

SCRIPT_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/scripted_emitter.schema.json",
    "type": "object",
    "required": ["script"],
    "properties": {
        "script": {"type": "array", "items": {"type": "object"}, "title": "Script"},
        "label": {"type": "string", "title": "Label"},
    },
    "additionalProperties": False,
}

# The destination: every request a scripted emitter actually made, in order.
WIRE: list[dict[str, Any]] = []
# Every abort clean-up a scripted emitter ran.
CLEANUPS: list[dict[str, Any]] = []
# Named gates a script can wait on; a test opens one to let the run continue.
GATES: dict[str, threading.Event] = {}
# Set by a run when it reaches a `wait` step, so a test knows it is parked there.
PARKED: dict[str, threading.Event] = {}
# Every self-test a scripted emitter ran: (configuration id, verdict).
SELF_TESTS: list[tuple[str, str]] = []
# Every credential value `load_envelopes` has loaded, rotations included: what no record or log may hold.
LOADED_TOKENS: set[str] = set()


def gate(name: str) -> threading.Event:
    return GATES.setdefault(name, threading.Event())


def parked(name: str) -> threading.Event:
    return PARKED.setdefault(name, threading.Event())


def reset_world_state() -> None:
    WIRE.clear()
    SELF_TESTS.clear()
    CLEANUPS.clear()
    for event in GATES.values():
        event.set()  # release anything left waiting
    GATES.clear()
    PARKED.clear()
    LOADED_TOKENS.clear()


class ScriptedBase(EmitterBase):
    """What every scripted emitter declares; subclasses choose their configurability and overlap."""

    EMITTER_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    SECRET_KIND: ClassVar[str] = FAKE_EMITTER_ENVELOPE_KIND
    SECRET_SCHEMA: ClassVar[str] = FAKE_EMITTER_ENVELOPE_SCHEMA
    # A fixed script for not-configurable emitters (their settings are always {}).
    FIXED_SCRIPT: ClassVar[list[dict[str, Any]]] = [{"send": "upload", "answer": "delivered", "status": 200}]

    def script(self) -> list[dict[str, Any]]:
        return list(self.config.settings.get("script", self.FIXED_SCRIPT))

    def emit(self, ctx: Any) -> None:
        from tap_cares.run_report import Scope, outcome_scope

        job = str(self.config.emission_job_entity_id)
        last_permit = None
        script = self.script()
        # The destination is the run's one scope (req-tap-cares-run-conclusion, "Emitters"). A script
        # can leave it undeclared ({"undeclared": true}), declare none ({"no_scopes": true}), or report
        # it itself ({"scope": "<status>", "reason": "..."}) instead of from the outcome.
        destination = Scope("destination", "scripted")
        if any(step.get("no_scopes") for step in script):
            ctx.report.declare_no_scopes()
        elif not any(step.get("undeclared") for step in script):
            ctx.report.declare_scopes([destination])
        reported = False
        for step in script:
            if "send" in step:
                permit = ctx.record_send(step["send"], idempotency_key=step.get("idempotency_key"))
                if not permit.proceed:
                    continue
                last_permit = permit
                WIRE.append(
                    {
                        "job": job,
                        "operation": step["send"],
                        "token": self.config.secret_data.get("token"),
                        "configuration": str(self.config.run_configuration_entity_id),
                    }
                )
                answer = step.get("answer", "delivered")
                if answer is not None:
                    ctx.record_outcome(
                        permit,
                        answer,
                        response_status=step.get("status"),
                        remote_reference=step.get("ref"),
                        accepted=step.get("accepted"),
                        rejected=step.get("rejected"),
                        counts=step.get("counts"),
                    )
            elif "answer_previous" in step:
                assert last_permit is not None, "answer_previous needs a proceeding send before it"
                ctx.record_outcome(last_permit, step["answer_previous"], response_status=step.get("status"))
            elif "self_test" in step:
                continue  # phase 1's verdict; core ran it before emit
            elif "account" in step:
                try:
                    ctx.confirm_account(step["account"])
                except Exception:
                    if not step.get("swallow"):
                        raise
            elif "instance" in step:
                try:
                    ctx.confirm_instance(step["instance"])
                except Exception:
                    if not step.get("swallow"):
                        raise
            elif "abandon" in step:
                # The mop-up closes this job mid-emit, as a passed deadline would (report-12 tests).
                from tap_cares import run_lifecycle
                from tap_cares.models import EmissionJob

                run_lifecycle.abandon(EmissionJob, job, step["abandon"], "test: closed while emitting")
            elif "conclude" in step:
                ctx.conclude_delivery(step["conclude"])
            elif "scope" in step:
                ctx.report.scope_done(destination, step["scope"], reason=step.get("reason", ""))
                reported = True
            elif "conclude_run" in step:
                ctx.report.conclude(step["conclude_run"], reason=step.get("reason", ""))
            elif "warn_diag" in step:
                ctx.report.warn("e3a7", "SCRIPTED_WARNING", step["warn_diag"], message_data=step.get("data"))
            elif "summary" in step:
                ctx.report.set_summary(step["summary"])
            elif "versions" in step:
                ctx.record_versions(**step["versions"])
            elif "wait" in step:
                parked(step["wait"]).set()
                if not gate(step["wait"]).wait(timeout=step.get("timeout", 30)):
                    raise TimeoutError(f"gate {step['wait']} was never opened")
            elif "secret_in_error" in step:
                raise RuntimeError(f"destination said: bad token {self.config.secret_data.get('token')}")
            elif "secret_in_interrupt" in step:
                interrupts = {"KeyboardInterrupt": KeyboardInterrupt, "SystemExit": SystemExit}
                exc_class = interrupts[step["secret_in_interrupt"]]
                raise exc_class(f"stopped while holding {self.config.secret_data.get('token')}")
            elif "raise" in step:
                exc_type = {
                    "RuntimeError": RuntimeError,
                    "ValueError": ValueError,
                    "KeyboardInterrupt": KeyboardInterrupt,
                }[step["raise"]]
                raise exc_type(step.get("message", "scripted failure"))
        if ctx.report.declared == "declared" and not reported:
            status, reason = outcome_scope(ctx.delivery_outcome(), ctx.dry_run)
            ctx.report.scope_done(destination, status, reason=reason)

    def on_abort(self, run: Any) -> None:
        CLEANUPS.append(
            {
                "job": str(run.entity_id),
                "token": self.config.secret_data.get("token"),
                "configuration": str(self.config.run_configuration_entity_id),
            }
        )
        if any("abort_interrupt" in step for step in self.script()):
            raise KeyboardInterrupt(f"clean-up stopped while holding {self.config.secret_data.get('token')}")


class SelfTestingScript:
    """The scripted emitters' liveness check, a mixin so the not-configurable one can declare none."""

    @classmethod
    def self_test(cls, config: Any) -> Any:
        """Phase 1: the script's `{"self_test": "pass" | "warn" | "fail" | "raise" | "leak"}` step, else pass.

        "leak" raises with the credential in its message, as a client library's auth error can.
        """
        from tap_cares.collectors.readiness import CollectorReadinessStatus, check_fail, check_pass, check_warn
        from tap_cares.collectors.readiness import CollectorSelfTestResult as Result

        steps = [s for s in config.settings.get("script", ScriptedBase.FIXED_SCRIPT) if "self_test" in s]
        verdict = steps[0]["self_test"] if steps else "pass"
        SELF_TESTS.append((str(config.run_configuration_entity_id), verdict))
        if verdict == "raise":
            raise RuntimeError("scripted self-test failure")
        if verdict == "leak":
            raise RuntimeError(f"401 for token {config.secret_data.get('token')}")
        check = {
            "pass": lambda: check_pass("CREDENTIAL_ALIVE", "the destination accepted the credential"),
            "warn": lambda: check_warn("CREDENTIAL_ALIVE", "the credential expires soon"),
            "fail": lambda: check_fail(
                "CREDENTIAL_ALIVE",
                "the destination refused the credential",
                readiness_status=CollectorReadinessStatus.MISCONFIGURED,
            ),
        }[verdict]()
        return Result.from_checks([check])


class ScriptedEmitter(SelfTestingScript, ScriptedBase):
    """Configurable; no overlap within one configuration, overlap allowed across them."""

    EMITTER_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCRIPT_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class SerialEmitter(SelfTestingScript, ScriptedBase):
    """Configurable; no overlap at all, within or across configurations."""

    EMITTER_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCRIPT_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False


class ParallelEmitter(SelfTestingScript, ScriptedBase):
    """Configurable; overlap allowed within a configuration (a cap may be set) and across them."""

    EMITTER_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCRIPT_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class FixedScriptEmitter(ScriptedBase):
    """Not configurable: its plugin seeds its one configuration."""

    EMITTER_VERSION: ClassVar[int] = 1
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST  # the kit's emitter with no liveness check


EMITTERS: dict[str, type[ScriptedBase]] = {
    "scripted": ScriptedEmitter,
    "serial": SerialEmitter,
    "parallel": ParallelEmitter,
    "fixed": FixedScriptEmitter,
}


@dataclass
class EmitterWorld:
    """Handle on the registered scripted emitters and their configurations."""

    emitters: dict[str, Any] = field(default_factory=dict)  # short key -> Emitter row

    def key(self, short: str) -> str:
        return f"{SCOPE}:{short}"

    def configure(
        self,
        short: str = "scripted",
        script: list[dict[str, Any]] | None = None,
        *,
        name: str | None = None,
        secret: str = "main",
        max_concurrent_runs: int | None = None,
    ) -> Any:
        """Create a configurable configuration of emitter `short` running `script`."""
        from tap_cares.services import create_run_configuration

        return create_run_configuration(
            component=self.key(short),
            name=name or f"{short} {uuid.uuid4().hex[:6]}",
            settings={"script": script if script is not None else [{"send": "upload", "answer": "delivered"}]},
            secret_ref=f"{SCOPE}:{secret}" if secret else "",
            max_concurrent_runs=max_concurrent_runs,
        )

    def seeded(self, short: str = "fixed", *, secret: str = "main") -> Any:
        """Seed the not-configurable emitter's one configuration, as its plugin's bundle would."""
        from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
        from tap_cares.models import RunConfiguration
        from tap_grid.caller_context import CallerContext
        from tap_grid.seed_scope import plugin_seed_scope
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        config_id = uuid.uuid7()
        actor = get_builtin_actor(BOOTLOADER)
        with acting_as(actor), plugin_seed_scope(SCOPE):
            result = write_batch(
                [
                    WriteOperation(
                        verb="create_node",
                        type_slug="run_configuration",
                        entity_id=config_id,
                        payload={
                            "name": f"{short} seeded",
                            "configurability": "not_configurable",
                            "settings": {},
                            "secret_ref": f"{SCOPE}:{secret}",
                            "seeded_by": f"plugin:{SCOPE}",
                        },
                    ),
                    WriteOperation(
                        verb="create_edge",
                        from_target=config_id,
                        to_target=self.emitters[short].entity_id,
                        edge_type="CONFIGURES",
                    ),
                ],
                caller_context=CallerContext(user=actor),
                batch_name=f"test seed: {self.key(short)}",
                batch_description="The configuration a plugin's seed would ship (emitter kit)",
            )
        assert result.success, [r.errors for r in result.results]
        return RunConfiguration.objects.get(entity_id=config_id)

    def arm(self, config: Any, *, on: bool = True) -> dict[str, Any]:
        from tap_cares.services import arm_emitter

        return arm_emitter(config.entity_id, on=on)

    def edit(self, config: Any, **fields: Any) -> Any:
        from tap_cares.services import update_run_configuration

        return update_run_configuration(config.entity_id, **fields)

    def run(self, config: Any, *, dry_run: bool = False, short: str | None = None, **kw: Any) -> Any:
        """Run `config`'s emitter with it (under ImmediateBackend the run is finished on return)."""
        from tap_cares.run_configuration_consistency import component_of
        from tap_cares.services import run_emission

        component = component_of(config)
        assert component is not None, "the configuration configures nothing"
        emitter = next(e for e in self.emitters.values() if e.entity_id == component.entity_id)
        job = run_emission(emitter, dry_run=dry_run, run_configuration=config, **kw)
        job.refresh_from_db()
        return job


def load_envelopes(**tokens: str) -> None:
    """Load (or replace) one envelope of the scripted emitters' kind per key, `token` as its credential."""
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    current = secret_registry.all()
    for key, token in tokens.items():
        ref = SecretRef(scope=SCOPE, key=key)
        data = {"token": token, "base_url": "https://destination.invalid"}
        LOADED_TOKENS.add(token)
        current.setdefault(SCOPE, {})[key] = Secret(ref, FAKE_EMITTER_ENVELOPE_KIND, "test", data, {}, Path("/dev/null"))
    secret_registry._reset_for_testing(current)  # replaces a loaded key too: a credential rotation


@contextmanager
def emitter_world() -> Iterator[EmitterWorld]:
    """Register the scripted emitters, reconcile their nodes, load two envelopes; restore on exit."""
    from tap.pytest_harness import isolated_registry
    from tap_cares.models import Emitter
    from tap_cares.registry import _EMITTER_NODE_METADATA, emitter_registry, reconcile_emitter_nodes, register_emitter
    from tap_cares.secrets.registry import secret_registry

    saved_meta = dict(_EMITTER_NODE_METADATA)
    saved_secrets = secret_registry.all()
    reset_world_state()
    try:
        with isolated_registry(emitter_registry):
            for short, cls in EMITTERS.items():
                register_emitter(short, cls, scope=SCOPE, name=f"kit {short}", description="emitter kit")
            reconcile_emitter_nodes()
            load_envelopes(main=TOKEN, other=OTHER_TOKEN)
            world = EmitterWorld(
                {short: cast("Emitter", Emitter.objects.get(emitter_registry=f"{SCOPE}:{short}")) for short in EMITTERS}
            )
            yield world
    finally:
        reset_world_state()
        secret_registry._reset_for_testing(saved_secrets)
        _EMITTER_NODE_METADATA.clear()
        _EMITTER_NODE_METADATA.update(saved_meta)
