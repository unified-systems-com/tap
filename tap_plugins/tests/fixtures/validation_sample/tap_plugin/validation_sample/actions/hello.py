"""HelloAction — the sample action: one small action that uses every part of the action contract.

It is the reference an author copies (req-tap-cares-action-sample). On each run it:

1. declares one scope, its own run configuration;
2. writes one run-minted node (`validation_sample__sample_greeting`) holding the configured
   greeting and the id of the previous run of the same series (`ctx.previous_run()`), which
   `ctx.submit_grift` stamps with this run's `ActionJob` id;
3. maintains one persistent node (`validation_sample__sample_standing_greeting`), marked with its
   configuration's id: it reads the node, works out what it should hold, and writes only the
   difference, conditional on the version it read;
4. completes the scope.

It follows the convention for actions (req-tap-cares-action-shape): its input is on the grid and
its output goes to the grid. It names no secret, makes no outbound call and stores no file.

**Safe to run again.** The two writes are two batches, each committed when it is submitted. A run
that dies between them leaves its own greeting and an unchanged standing node; the next run reads
the standing node and repairs it. Running twice over an unchanged grid leaves the standing node as
one run would (req-tap-cares-action-writes, "Safe to run again").

**One limitation, stated because this file is copied.** The update of an existing standing node
is conditional on the version read. The first write, when there is none, is not: GRIFT's
precondition is the version of a row that exists and it has none for "must not exist". If another
writer creates this configuration's node between the read and the import, the import finds it by
its natural key and updates it. Two runs of one configuration cannot race this way (no overlap
within a configuration); a writer that is not a run of it can.

Spec: tap_cares/specs/spec-tap-cares-action.md
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, ClassVar

from tap_cares.actions import NO_SECRETS, NO_SELF_TEST, ActionBase

GREETING_TYPE = "validation_sample__sample_greeting"
STANDING_TYPE = "validation_sample__sample_standing_greeting"
BATCH_SOURCE = "plugins.validation_sample.actions.hello"

CONFIG_SCHEMA: dict[str, Any] = {
    "$id": "https://tap.example/validation_sample/hello_action.config.schema.json",
    "type": "object",
    "properties": {"greeting": {"type": "string", "title": "Greeting", "minLength": 1}},
    "required": ["greeting"],
    "additionalProperties": False,
}


class HelloAction(ActionBase):
    """Say the configured greeting once per run, and keep the configuration's standing greeting current.

    TAP-IMPLEMENTS: req-tap-cares-action-sample@fa6148d78b80/95997192a490 (derivation) —
        the sample action itself: one setting, no secret, no self-test, one run-minted node, one
        persistent node marked with its configuration, one scope declared and completed.
    """

    # Every choice is declared; registration refuses a class missing one (req-tap-cares-action-class-1).
    ACTION_VERSION: ClassVar[int] = 1
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)
    # One setting, so it is configurable: an operator (or a boot profile entry) creates its
    # configurations; no bundle may seed one (req-tap-cares-runconfig-seed-guard-2).
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = CONFIG_SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    SECRETS: ClassVar[Any] = NO_SECRETS
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    # One run of a configuration at a time (two would race for its standing node); two
    # configurations are two series and may run together.
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def act(self, ctx: Any) -> None:
        from tap_cares.run_report import Scope

        configuration_id = str(self.config.run_configuration_entity_id)
        from tap_plugin.validation_sample.models.sample_greeting import display_name

        greeting = str(self.config.settings["greeting"])
        # The whole greeting goes in the node's own field. The entity's name is a bounded column,
        # so it carries the display name the model derives, which is what the import checks it
        # against: a setting with no upper bound must never be copied into a name as it is.
        name = display_name(greeting)
        scope = Scope("run_configuration", configuration_id)
        ctx.report.declare_scopes([scope])

        # The series is the configuration's: the last complete run of it, or None on a first run.
        previous = ctx.previous_run()
        previous_run_id = str(previous.entity_id) if previous is not None else None

        # 1. The run's own result. `tap_run_id` is left out: ctx.submit_grift stamps it with the job's id.
        ctx.submit_grift(
            _document(
                "greeting",
                {
                    "entity": {
                        "entity_id": str(uuid.uuid4()),
                        "entity_type": GREETING_TYPE,
                        "name": name,
                        "dimensions": {},
                    },
                    "node": {"greeting": greeting, "previous_run_id": previous_run_id},
                },
            )
        )

        # 2. The persistent node: read the current state, work out what should exist, write the difference.
        standing = self.read_standing(configuration_id)
        if standing is None:
            # Nothing to decide from: named by a batch-local ref, the import finds or creates it by
            # its natural key. Not conditional on its absence: GRIFT has no such precondition (see
            # the module docstring).
            entity: dict[str, Any] = {"ref": "standing", "entity_type": STANDING_TYPE, "name": name}
        elif standing["greeting"] == greeting:
            entity = {}
        else:
            # A decision made from what was read carries the version read (req-tap-cares-action-writes-5):
            # if another writer changed the row since, the batch is rejected whole and this run fails;
            # the next run reads again and repairs it.
            entity = {
                "entity_id": standing["entity_id"],
                "entity_type": STANDING_TYPE,
                "name": name,
                "entity_expected_version": standing["version"],
            }
        if entity:
            ctx.submit_grift(
                _document(
                    "standing greeting",
                    {
                        "entity": {**entity, "dimensions": {}},
                        "node": {"run_configuration_id": configuration_id, "greeting": greeting},
                    },
                )
            )

        ctx.report.scope_done(scope, "complete")
        ctx.report.set_summary(f"validation_sample hello action: said {greeting!r}.")

    def read_standing(self, configuration_id: str) -> dict[str, Any] | None:
        """This configuration's standing greeting as the grid holds it now, or None when it has none.

        Read through Gryphon as the action actor, the grid's own read path: the context adds no read
        API (req-tap-cares-action-context). Only this configuration's node is read, so another
        configuration's is never touched (req-tap-cares-action-sample-5).
        """
        from tap_grid.gryphon.executor import execute_gryphon_raw

        envelope = execute_gryphon_raw(
            f"MATCH (n:{STANDING_TYPE}) WHERE n.data.run_configuration_id = $configuration_id RETURN n",
            {"configuration_id": configuration_id},
            layer="full",
        )
        nodes = envelope.get("nodes") or []
        if not nodes:
            return None
        if len(nodes) > 1:
            raise RuntimeError(f"{len(nodes)} standing greetings carry configuration {configuration_id}; expected one")
        node = nodes[0]
        return {"entity_id": node["entity_id"], "version": node["version"], "greeting": node["data"]["greeting"]}


def _document(what: str, node: dict[str, Any]) -> dict[str, Any]:
    """One GRIFT document of one batch holding `node`, its header stated for the types it carries."""
    from tap_grid.grift.upgrade import build_header

    name = f"validation_sample hello action: {what}"
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {
                    "entity_id": str(uuid.uuid4()),
                    "entity_type": "batch",
                    "name": name,
                    "dimensions": {},
                },
                "batch_node": {
                    "source": BATCH_SOURCE,
                    "name": name,
                    "description": f"Written by one run of the sample action: its {what}.",
                },
                "nodes": [node],
                "edges": [],
            }
        ],
    }
    document["metadata"] = build_header(document)
    return document
