"""Fake CollectorBase subclasses used in tap_cares tests, and the seed a real plugin would ship.

Every run has a configuration (req-tap-cares-runconfig-selection-2), so a fake that tests run is
declared like a real collector (`NotConfigurable`) and gets its one configuration the way a
plugin's seed delivers it (`seed_test_configurations`).
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, ClassVar, cast

from tap_cares import NO_SECRETS, NOT_CONFIGURABLE
from tap_cares.actions import ActionBase
from tap_cares.collectors import CollectorBase, CollectorConfig
from tap_cares.emitters import NO_SELF_TEST


class NotConfigurable:
    """The declarations of a collector with nothing to configure and no overlapping runs."""

    RUN_CONFIGURATION = NOT_CONFIGURABLE
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False


class HappyCollector(NotConfigurable, CollectorBase):
    """A collector whose run() always succeeds."""

    runs: ClassVar[list[str]] = []

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        HappyCollector.runs.append(str(self.config.collection_job_entity_id))


class BoomCollector(NotConfigurable, CollectorBase):
    """A collector whose run() always raises."""

    def run(self, ctx: Any) -> None:
        raise RuntimeError("boom from BoomCollector")


class _UnregisteredCollector(NotConfigurable, CollectorBase):
    """A collector class that is intentionally never registered."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()


#: The two fields every collector configuration states (req-tap-cares-runconfig-reconcile-2), for a
#: test that is about something else: the switch off and no budget, so its runs stay additive only.
RECONCILE_OFF: dict[str, Any] = {"reconcile_authority": False, "reconcile_budget": 0}


def seed_test_configurations(*, reconcile_authority: bool = True, reconcile_budget: int = 100) -> list[uuid.UUID]:
    """Give every registered not-configurable collector without one its seeded configuration.

    Each states the two reconcile fields a collector's configuration must
    (req-tap-cares-runconfig-reconcile-2). The configuration's switch is on unless a test says
    otherwise, so the collector's own switch (`arm_reconcile`) alone decides whether a run retires.

    Written as its plugin's own seed would be (`tap_grid.seed_scope`, the registry scope as the
    plugin), so the same rules apply as in production. Call it after `reconcile_collector_nodes()`.
    Returns the ids written.
    """
    from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
    from tap_cares.models import Collector
    from tap_cares.registry import collector_registry
    from tap_cares.run_configuration import check_declaration
    from tap_cares.run_record import configurations_of
    from tap_grid.caller_context import CallerContext
    from tap_grid.seed_scope import plugin_seed_scope
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    written: list[uuid.UUID] = []
    actor = get_builtin_actor(BOOTLOADER)
    for collector in cast("list[Collector]", list(Collector.objects.all())):
        key = collector.collector_registry
        try:
            declaration = check_declaration(collector_registry.get(key))
        except Exception:
            continue  # unregistered in this process, or undeclared: nothing a seed would ship
        if declaration.configurable or configurations_of(collector):
            continue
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
                    "reconcile_authority": reconcile_authority,
                    "reconcile_budget": reconcile_budget,
                },
            ),
            WriteOperation(
                verb="create_edge", from_target=config_id, to_target=collector.entity_id, edge_type="CONFIGURES"
            ),
        ]
        with acting_as(actor), plugin_seed_scope(key.split(":", 1)[0]):
            result = write_batch(
                ops,
                caller_context=CallerContext(user=actor),
                batch_name=f"test seed: {key}",
                batch_description="The configuration a plugin's seed would ship (tap_cares tests)",
            )
        if not result.success:
            raise AssertionError(f"seeding {key}'s configuration failed: {[r.errors for r in result.results]}")
        written.append(config_id)
    return written


def fake_config(
    *, collector_entity_id: uuid.UUID | None = None, collection_job_entity_id: uuid.UUID | None = None
) -> CollectorConfig:
    """A CollectorConfig for a collector built by hand in a test: a not-configurable configuration."""
    return CollectorConfig(
        collector_entity_id=collector_entity_id or uuid.uuid7(),
        collection_job_entity_id=collection_job_entity_id or uuid.uuid7(),
        run_configuration_entity_id=uuid.uuid7(),
        run_configuration_history_id=1,
        run_configuration_version=1,
        settings={},
        secret_ref="",
    )


# --- Emitters (req-tap-cares-v0-emitter) -------------------------------------------------------

FAKE_EMITTER_ENVELOPE_KIND = "tap_cares_test_emitter_token"
FAKE_EMITTER_ENVELOPE_SCHEMA = "tap_cares.tests:schemas/fake_emitter_secret.schema.json"


class FakeEmitterDeclarations:
    """What every test emitter declares; a subclass adds its run-configuration choice."""

    EMITTER_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    SECRET_KIND: ClassVar[str] = FAKE_EMITTER_ENVELOPE_KIND
    SECRET_SCHEMA: ClassVar[str] = FAKE_EMITTER_ENVELOPE_SCHEMA
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST


EMITTER_CONFIG_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/fake_emitter_config.schema.json",
    "type": "object",
    "required": ["channel"],
    "properties": {"channel": {"type": "string", "minLength": 1, "title": "Channel"}},
    "additionalProperties": False,
}


# --- Actions (spec-tap-cares-action.md) -----------------------------------------------------------

ACTION_SCOPE = "action_tests"

ACTION_CONFIG_SCHEMA = {
    "$id": "https://tap.example/tap_cares/tests/fake_action_config.schema.json",
    "type": "object",
    "required": ["greeting"],
    "properties": {"greeting": {"type": "string", "minLength": 1, "title": "Greeting"}},
    "additionalProperties": False,
}


class FakeActionDeclarations:
    """What every test action declares; a subclass adds its version and run-configuration choice."""

    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class ConfigurableAction(FakeActionDeclarations, ActionBase):
    ACTION_VERSION: ClassVar[int] = 1
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = ACTION_CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1

    def act(self, ctx: Any) -> None:
        return None


class FixedAction(FakeActionDeclarations, ActionBase):
    ACTION_VERSION: ClassVar[int] = 2
    RUN_CONFIGURATION = NOT_CONFIGURABLE

    def act(self, ctx: Any) -> None:
        return None


class OutboundAction(ActionBase):
    """Names a secret kind and would call out: core does not refuse it (req-tap-cares-action-shape-2)."""

    ACTION_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=1)
    RUN_CONFIGURATION = NOT_CONFIGURABLE
    SECRET_KINDS: ClassVar[dict[str, Any]] = {FAKE_EMITTER_ENVELOPE_KIND: FAKE_EMITTER_ENVELOPE_SCHEMA}
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def act(self, ctx: Any) -> None:
        import urllib.request  # noqa: F401 - an action may reach out; nothing in core inspects it

        return None


# --- Reading a run's sealed report (req-tap-cares-run-report) ------------------------------------


def diagnostics(run: Any, level: str) -> list[dict[str, Any]]:
    """The stored diagnostics of one level from a run's report."""
    return list((((run.report or {}).get("diagnostics") or {}).get(level) or {}).get("entries", []))


def codes(run: Any, level: str) -> list[str]:
    """The message codes of one level's stored diagnostics, in order."""
    return [entry["message_code"] for entry in diagnostics(run, level)]


def report_summary(run: Any) -> str:
    """The run's one-line summary, from its report."""
    return str((run.report or {}).get("summary") or "")
