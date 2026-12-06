"""A reusable kit for tests that run actions end to end (spec-tap-cares-action.md).

The kit's actions do what a test tells them to: `BODIES[<short key>]` is the body of `act` for that
action, a plain function of `(action, ctx)`, and `SELF_TESTS[<short key>]` the body of its
self-test. A test drives any shape of run by setting one, not by writing a class. With neither set,
an action declares no scopes and returns, and a self-test passes.

`action_world()` registers the kit's actions, materializes their `Action` nodes and loads two
envelopes, and returns a handle with helpers to configure, run and hold them. `kit_types()` builds
three test-local node types, since no installed plugin ships one yet: a run-minted result (`run_id`
in its natural key), a persistent note keyed on its name, and a plugin-style run type an action
opens inside `act`. The fixtures over both are in `conftest.py` (`world`, `action_types`).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, cast

from django.db import connection, models

from tap_cares import NOT_CONFIGURABLE
from tap_cares.actions import ActionBase
from tap_cares.actions.base import NO_SECRETS, NO_SELF_TEST
from tap_cares.runs import RUN_FIELD_CRUD_SCHEMA, RunMixin
from tap_cares.tests.fakes import ACTION_CONFIG_SCHEMA, FAKE_EMITTER_ENVELOPE_KIND, FAKE_EMITTER_ENVELOPE_SCHEMA
from tap_grid.models import BaseModel
from tap_grid.natural_key import KEYLESS, Keyless

SCOPE = "action_kit"
TOKEN = "tok-act10n-s3cr3t-0042"
OTHER_TOKEN = "tok-act10n-other-0099"
DEADLINE = timedelta(minutes=5)

RESULT_TYPE = "tap_grid__action_kit_result"
NOTE_TYPE = "tap_grid__action_kit_note"
PLUGIN_RUN_TYPE = "tap_grid__action_kit_plugin_run"

# The body of `act`, and of `self_test`, per short key; set by a test.
BODIES: dict[str, Callable[[Any, Any], None]] = {}
SELF_TESTS: dict[str, Callable[[Any], Any]] = {}
# Every job the class was constructed for, every job whose `act` was called, every self-test run.
CONSTRUCTED: list[str] = []
ACTED: list[str] = []
SELF_TESTED: list[str] = []


def reset_world_state() -> None:
    BODIES.clear()
    SELF_TESTS.clear()
    CONSTRUCTED.clear()
    ACTED.clear()
    SELF_TESTED.clear()


def _declare_nothing(action: Any, ctx: Any) -> None:
    ctx.report.declare_no_scopes()


class KitAction(ActionBase):
    """What every kit action does: record that it ran, then run the body its test set."""

    KEY: ClassVar[str] = ""
    DEADLINE: ClassVar[timedelta] = DEADLINE

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        CONSTRUCTED.append(str(config.action_job_entity_id))

    def act(self, ctx: Any) -> None:
        ACTED.append(str(self.config.action_job_entity_id))
        BODIES.get(self.KEY, _declare_nothing)(self, ctx)


class ConfAction(KitAction):
    """Configurable; no overlap within one configuration, overlap allowed across them."""

    KEY: ClassVar[str] = "conf"
    ACTION_VERSION: ClassVar[int] = 3
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class SerialAction(KitAction):
    """Configurable; no overlap at all, within or across configurations."""

    KEY: ClassVar[str] = "serial"
    ACTION_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False


class TestedAction(KitAction):
    """Configurable, names an envelope kind and supplies a self-test."""

    __test__ = False  # not a test class, whatever its name starts with

    KEY: ClassVar[str] = "tested"
    ACTION_VERSION: ClassVar[int] = 2
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRET_KINDS: ClassVar[dict[str, Any]] = {FAKE_EMITTER_ENVELOPE_KIND: FAKE_EMITTER_ENVELOPE_SCHEMA}
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    @classmethod
    def self_test(cls, config: Any) -> Any:
        from tap_cares.collectors.readiness import CollectorSelfTestResult, check_pass

        SELF_TESTED.append(str(config.action_job_entity_id))
        body = SELF_TESTS.get(cls.KEY)
        if body is not None:
            return body(config)
        return CollectorSelfTestResult.from_checks([check_pass("READY", "nothing stands in the way")])


class FixedAction(KitAction):
    """Not configurable: its plugin seeds its one configuration."""

    KEY: ClassVar[str] = "fixed"
    ACTION_VERSION: ClassVar[int] = 1
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False


ACTIONS: dict[str, type[KitAction]] = {
    "conf": ConfAction,
    "serial": SerialAction,
    "tested": TestedAction,
    "fixed": FixedAction,
}


def not_runnable(config: Any) -> Any:
    """A self-test body that reports the action cannot run."""
    from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult, check_fail

    return CollectorSelfTestResult.from_checks(
        [
            check_fail(
                "DEPENDENCY", "the thing it needs is absent", readiness_status=CollectorReadinessStatus.MISCONFIGURED
            )
        ]
    )


def action_actor() -> Any:
    from tap_auth.actors import ACTION, get_builtin_actor

    return get_builtin_actor(ACTION)


def load_envelopes(kind: str = FAKE_EMITTER_ENVELOPE_KIND, **tokens: str) -> None:
    """Load (or replace) one envelope per key in the kit's scope, `token` as its credential."""
    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    current = secret_registry.all()
    for key, token in tokens.items():
        ref = SecretRef(scope=SCOPE, key=key)
        data = {"token": token, "base_url": "https://destination.invalid"}
        current.setdefault(SCOPE, {})[key] = Secret(ref, kind, "test", data, {}, Path("/dev/null"))
    secret_registry._reset_for_testing(current)


def unload_envelope(key: str) -> None:
    from tap_cares.secrets.registry import secret_registry

    current = secret_registry.all()
    current.get(SCOPE, {}).pop(key, None)
    secret_registry._reset_for_testing(current)


@dataclass
class ActionWorld:
    """Handle on the registered kit actions and their configurations."""

    actions: dict[str, Any] = field(default_factory=dict)  # short key -> Action row

    def key(self, short: str) -> str:
        return f"{SCOPE}:{short}"

    def configure(
        self,
        short: str = "conf",
        *,
        greeting: str = "hello",
        name: str | None = None,
        secret: str = "",
        max_concurrent_runs: int | None = None,
    ) -> Any:
        """Create a configuration of the configurable action `short`."""
        from tap_cares.services import create_run_configuration

        return create_run_configuration(
            component=self.key(short),
            name=name or f"{short} {uuid.uuid4().hex[:6]}",
            settings={"greeting": greeting},
            secret_ref=f"{SCOPE}:{secret}" if secret else "",
            max_concurrent_runs=max_concurrent_runs,
        )

    def seeded(self, short: str = "fixed") -> Any:
        """Seed the not-configurable action's one configuration, as its plugin's bundle would."""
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
                            "seeded_by": f"plugin:{SCOPE}",
                        },
                    ),
                    WriteOperation(
                        verb="create_edge",
                        from_target=config_id,
                        to_target=self.actions[short].entity_id,
                        edge_type="CONFIGURES",
                    ),
                ],
                caller_context=CallerContext(user=actor),
                batch_name=f"test seed: {self.key(short)}",
                batch_description="The configuration a plugin's seed would ship (action kit)",
            )
        assert result.success, [r.errors for r in result.results]
        return RunConfiguration.objects.get(entity_id=config_id)

    def edit(self, config: Any, **fields: Any) -> Any:
        from tap_cares.services import update_run_configuration

        return update_run_configuration(config.entity_id, **fields)

    def action_of(self, config: Any) -> Any:
        from tap_cares.run_configuration_consistency import component_of

        component = component_of(config)
        assert component is not None, "the configuration configures nothing"
        return next(a for a in self.actions.values() if a.entity_id == component.entity_id)

    def run(self, config: Any, **kw: Any) -> Any:
        """Run `config`'s action with it (under ImmediateBackend the run is finished on return)."""
        from tap_cares.services import run_action

        job = run_action(self.action_of(config), run_configuration=config, **kw)
        job.refresh_from_db()
        return job

    def hold(self, config: Any) -> Any:
        """A `running` ActionJob of `config` whose task never starts: it holds the slot.

        Opened as `run_action` opens one (the one opener, its own owner), with no task enqueued, so
        the mop-up leaves it alone: a reservation with no task id is never judged dead.
        """
        from tap_auth.actors import acting_as
        from tap_cares.models import ActionJob
        from tap_cares.runs import SELF, open_run

        with acting_as(action_actor(), batch_name="held action job", batch_description="A job holding its slot."):
            run = open_run(
                ActionJob,
                owner_job_id=SELF,
                name="held",
                enqueued_at=datetime.now(UTC).isoformat(),
                run_mode="full",
                run_configuration_id=str(config.entity_id),
            )
        return ActionJob.objects.get(entity_id=run.run_id)


@contextmanager
def action_world() -> Iterator[ActionWorld]:
    """Register the kit's actions, reconcile their nodes, load two envelopes; restore on exit."""
    from tap.pytest_harness import isolated_registry
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Action
    from tap_cares.registry import _ACTION_NODE_METADATA, action_registry, reconcile_action_nodes, register_action
    from tap_cares.secrets.registry import secret_registry

    saved_meta = dict(_ACTION_NODE_METADATA)
    saved_secrets = secret_registry.all()
    reset_world_state()
    try:
        with isolated_registry(action_registry):
            for short, cls in ACTIONS.items():
                register_action(short, cls, scope=SCOPE, name=f"kit {short}", description="action kit")
            with acting_as(get_builtin_actor(BOOTLOADER)):
                reconcile_action_nodes()
            load_envelopes(main=TOKEN, other=OTHER_TOKEN)
            yield ActionWorld(
                {short: cast("Action", Action.objects.get(action_registry=f"{SCOPE}:{short}")) for short in ACTIONS}
            )
    finally:
        reset_world_state()
        secret_registry._reset_for_testing(saved_secrets)
        _ACTION_NODE_METADATA.clear()
        _ACTION_NODE_METADATA.update(saved_meta)


# ---------------------------------------------------------------------------
# Test-local node types
# ---------------------------------------------------------------------------


@contextmanager
def kit_types() -> Iterator[tuple[type[Any], type[Any], type[Any]]]:
    """(run-minted result, persistent note, plugin-style run type), their tables created committed.

    The pattern `run_inspect_kit.minted_types` uses: created committed and dropped on the way out,
    before the transactional flush. For a transactional test only (the `action_types` fixture).
    """
    from tap_cares import run_lifecycle
    from tap_cares.tests.run_inspect_kit import forget_models
    from tap_grid.registry import _entity_model_registry

    saved = _entity_model_registry.all()
    created: list[type[Any]] = []
    try:

        class ActionKitResult(BaseModel):
            ENTITY_TYPE: ClassVar[str] = RESULT_TYPE
            ENTITY_NAME: ClassVar[str] = "Action Kit Result"
            NATURAL_KEY: ClassVar[tuple[str, ...]] = ("run_id", "name")
            TRACK_HISTORY: ClassVar[bool] = False
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                "name": {"type": "string", "minLength": 1},
                "run_id": {"type": "string", "format": "uuid"},
            }
            CREATE_REQUIRED: ClassVar[list[str]] = ["name", "run_id"]

            name = models.CharField(max_length=255, blank=True, default="")
            run_id = models.UUIDField(db_index=True)

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = RESULT_TYPE

            def get_name(self) -> str:
                return self.name

        class ActionKitNote(BaseModel):
            ENTITY_TYPE: ClassVar[str] = NOTE_TYPE
            ENTITY_NAME: ClassVar[str] = "Action Kit Note"
            NATURAL_KEY: ClassVar[tuple[str, ...]] = ("name",)
            TRACK_HISTORY: ClassVar[bool] = False
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                "name": {"type": "string", "minLength": 1},
                "body": {"type": "string"},
            }
            CREATE_REQUIRED: ClassVar[list[str]] = ["name"]

            name = models.CharField(max_length=255, unique=True)
            body = models.TextField(blank=True, default="")

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = NOTE_TYPE

            def get_name(self) -> str:
                return self.name

        class ActionKitPluginRun(BaseModel, RunMixin):
            ENTITY_TYPE: ClassVar[str] = PLUGIN_RUN_TYPE
            ENTITY_NAME: ClassVar[str] = "Action Kit Plugin Run"
            NATURAL_KEY: ClassVar[Keyless] = KEYLESS
            NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
            TRACK_HISTORY: ClassVar[bool] = False
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                **RUN_FIELD_CRUD_SCHEMA,
                "name": {"type": "string", "minLength": 1},
            }

            name = models.CharField(max_length=255, blank=True, default="")

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = PLUGIN_RUN_TYPE

            def get_name(self) -> str:
                return self.name

        with connection.schema_editor() as editor:
            for model in (ActionKitResult, ActionKitNote, ActionKitPluginRun):
                editor.create_model(model)
                created.append(model)
        yield ActionKitResult, ActionKitNote, ActionKitPluginRun
    finally:
        if created:
            with connection.schema_editor() as editor:
                for model in created:
                    editor.delete_model(model)
        run_lifecycle._REGISTERED.difference_update(created)
        forget_models("ActionKitResult", "ActionKitNote", "ActionKitPluginRun")
        _entity_model_registry._reset_for_testing(saved)


def expected_stamp(world: ActionWorld, job: Any, short: str) -> dict[str, Any]:
    """The two reserved metadata keys every batch of `job`'s run carries (req-tap-cares-action-context-1)."""
    return {
        "run_configuration": {
            "entity_id": str(job.run_configuration_id),
            "history_id": job.run_configuration_history_id,
            "version": job.run_configuration_version,
        },
        "action": {
            "entity_id": str(world.actions[short].entity_id),
            "registry_key": world.key(short),
            "action_version": ACTIONS[short].ACTION_VERSION,
            "plugin_slug": SCOPE,
            "plugin_release": "",
        },
    }


def committed(job_id: Any, column: str) -> Any:
    """One column of an action job as another connection sees it: only what is committed."""
    import threading

    # One complete, fixed statement per column this helper reads; no name is put into SQL text.
    if column == "effects_recorded":
        query = "SELECT effects_recorded FROM tap_cares_action_job WHERE entity_id = %s"
    elif column == "effects":
        query = "SELECT effects FROM tap_cares_action_job WHERE entity_id = %s"
    else:
        raise ValueError(f"{column!r} is not a column this helper reads")
    seen: list[Any] = []

    def read() -> None:
        try:
            with connection.cursor() as cursor:
                cursor.execute(query, [str(job_id)])
                value = cursor.fetchone()[0]
                seen.append(json.loads(value) if isinstance(value, str) else value)
        finally:
            connection.close()

    thread = threading.Thread(target=read)
    thread.start()
    thread.join()
    return seen[0]


def result_node(name: str, run_id: str | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"name": name}
    if run_id is not None:
        node["run_id"] = run_id
    return {
        "entity": {"entity_id": str(uuid.uuid4()), "entity_type": RESULT_TYPE, "name": name, "dimensions": {}},
        "node": node,
    }


def note_node(name: str, body: str = "") -> dict[str, Any]:
    """A persistent note named by a batch-local ref, so the import finds it by its natural key."""
    return {
        "entity": {"ref": f"note-{uuid.uuid4().hex[:8]}", "entity_type": NOTE_TYPE, "name": name, "dimensions": {}},
        "node": {"name": name, "body": body},
    }


def doc(*nodes: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """One GRIFT document of one batch holding `nodes`; `metadata` is the batch's own."""
    from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

    container = _batch_container(_batch_entity_id(), nodes=list(nodes))
    if metadata is not None:
        container["batch_node"]["metadata"] = dict(metadata)
    return _minimal_doc([container])
