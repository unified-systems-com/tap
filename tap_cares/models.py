"""tap_cares models.

req-tap-cares-collector-model, req-tap-cares-collector-job-model,
req-tap-cares-collector-job-edge, req-tap-cares-collector-job-lifecycle
(spec-tap-cares-collector.md).

req-tap-cares-scheduler-model, req-tap-cares-scheduler-fire-model,
req-tap-cares-scheduler-edges (spec-tap-cares-scheduler.md). The Schedule
model is the on-grid policy node for recurring collector execution. The
ScheduleFire model is the durable decision record for one evaluated cron
slot. Schedule --SCHEDULED_TARGET--> Collector binds a schedule to its
collector. Schedule --HAS_FIRED--> ScheduleFire records the fire history.
ScheduleFire --TRIGGERED_JOB--> CollectionJob bridges scheduled fires to
collector runs.

The Collector model is the on-grid representation of a tap_cares collector
capability. The CollectionJob model is the run record for one attempted
execution of a collector. Collector --HAS_COLLECTION_JOB--> CollectionJob ties the two
together. Status mirrors Django's TaskResultStatus for v0; future TAP-specific
states extend the local TextChoices rather than the upstream Django enum.
"""

from __future__ import annotations

import contextlib
import contextvars
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, ClassVar, cast

from croniter import croniter
from django.core.exceptions import ValidationError
from django.db import models

from tap_cares.exceptions import InvalidCollectorRegistryKeyError
from tap_cares.registry import _validate_collector_token
from tap_cares.runs import (
    PARENT_LINK_CRUD_SCHEMA,
    PARENT_LINK_VALIDATION_SCHEMA,
    RUN_FIELD_CRUD_SCHEMA,
    RUN_FIELD_VALIDATION_SCHEMA,
    ParentLinkMixin,
    RunMixin,
)
from tap_grid.event_time import NO_EVENT_TIME, NoEventTime
from tap_grid.models import BaseModel, Entity
from tap_grid.natural_key import KEYLESS, Keyless


class Collector(BaseModel):
    """An on-grid tap_cares collector capability.

    The collector_registry field stores a `scope:key` referencing a registered
    CollectorBase subclass. Persisting a Collector with a short key (no `:`),
    a malformed scope/key, or a duplicate collector_registry value all fail
    validation. The Python class itself is never resolved or imported at
    persist time — that happens at execution time via
    `tap_cares.registry.get_collector`.

    Spec: tap_cares/specs/spec-tap-cares-collector.md
    """

    ENTITY_TYPE: ClassVar[str] = "collector"
    # Identity on the registry key (req-tap-cares-collector-model-13, owner ruling 2026-11-25): a plugin's
    # not-configurable seed names its collector through GRIFT's natural-key endpoint
    # (req-tap-cares-runconfig-not-configurable). The derived id stays until the cut-over retires it
    # (req-tap-cares-collector-model-10).
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("collector_registry",)
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    # Version 2: the natural key above (was KEYLESS) and the inbound CONFIGURES edge from a run
    # configuration (req-tap-cares-runconfig-edge). No stored value changes (model_links).
    # 3: `reconcile_budget` is dropped; the budget is the run configuration's
    # (req-tap-cares-runconfig-reconcile-4). The switch, `reconcile_authority`, stays.
    MODEL_VERSION: ClassVar[int] = 3
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "collector"}
    INTERNAL_ONLY: ClassVar[bool] = True

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "collection_job"}], "edges": [{"type": "HAS_COLLECTION_JOB"}]},
    ]
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "run_configuration"}], "edges": [{"type": "CONFIGURES"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "collector_registry": {"type": "string", "minLength": 1},
        "reconcile_authority": {"type": "boolean"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "collector_registry"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {
            "validation": "jsonschema",
            "schema": {"type": "string", "minLength": 1},
        },
        "description": {
            "validation": "jsonschema",
            "schema": {"type": "string"},
        },
        "collector_registry": {
            "validation": "jsonschema",
            # Loose JSON-schema check; the strict scope:key format check lives in
            # validate() so the error speaks in terms of scope/key rather than regex.
            "schema": {"type": "string", "minLength": 3},
        },
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    collector_registry = models.CharField(max_length=512, unique=True)
    # The collector's reconcile switch (req-grid-reconcile-verb): OFF by default, so no run of
    # THIS collector retires anything until an operator turns it on. It is one of two switches: a
    # run retires only when this and its run configuration's `reconcile_authority` are both on,
    # and the budget is the configuration's alone (req-tap-cares-runconfig-reconcile).
    reconcile_authority = models.BooleanField(default=False)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_collector"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """Enforce the scope:key format on collector_registry.

        Short keys (no `:`) are rejected per req-tap-cares-collector-model-4.
        Both halves of the scope:key are validated with
        `_validate_collector_token`, the same helper the registry calls — so
        model-side and registry-side enforcement cannot drift
        (req-tap-cares-collector-registry-10).
        """
        value = self.collector_registry or ""
        if ":" not in value:
            raise ValidationError(
                {
                    "collector_registry": [
                        "Must use scope:key format; short keys are not allowed.",
                    ]
                }
            )
        scope_part, key_part = value.rsplit(":", 1)
        try:
            _validate_collector_token(scope_part)
            _validate_collector_token(key_part)
        except InvalidCollectorRegistryKeyError as exc:
            raise ValidationError({"collector_registry": [str(exc)]}) from exc


class Emitter(BaseModel):
    """An on-grid tap_cares emitter capability (req-tap-cares-v0-emitter-4).

    Materialized only by `reconcile_emitter_nodes()` from what `register_emitter` recorded at
    `ready()`. Its id is assigned at create, never derived; reconcile finds it by its unique
    `emitter_registry`. Arming is not a field here: it lives on each of the emitter's run
    configurations (req-tap-cares-runconfig-emitter-arming).

    Spec: tap_cares/specs/spec-tap-cares-v0.md (Emitters)
    """

    ENTITY_TYPE: ClassVar[str] = "emitter"
    ENTITY_NAME: ClassVar[str] = "Emitter"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "A registered capability that sends data out of TAP. Each run is an Emission Job; each of its "
        "run configurations is armed separately by an operator before it may send."
    )
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("emitter_registry",)
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "emitter"}
    INTERNAL_ONLY: ClassVar[bool] = True

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "emission_job"}], "edges": [{"type": "HAS_EMISSION_JOB"}]},
    ]
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "run_configuration"}], "edges": [{"type": "CONFIGURES"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "emitter_registry": {"type": "string", "minLength": 3},
        "secret_kind": {"type": "string", "minLength": 1},
        "deadline_seconds": {"type": "number", "exclusiveMinimum": 0},
        "emitter_version": {"type": "integer", "minimum": 1},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = [
        "name",
        "emitter_registry",
        "secret_kind",
        "deadline_seconds",
        "emitter_version",
    ]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        name: {"validation": "jsonschema", "schema": schema} for name, schema in FIELD_CRUD_SCHEMA.items()
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    emitter_registry = models.CharField(max_length=512, unique=True)
    secret_kind = models.CharField(max_length=255)
    # The class's DEADLINE, in seconds, so the bound is visible on the grid; arming does not bind it.
    deadline_seconds = models.FloatField()
    emitter_version = models.PositiveIntegerField()

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_emitter"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """The scope:key format on `emitter_registry`, through the registry's own token check."""
        value = self.emitter_registry or ""
        if ":" not in value:
            raise ValidationError({"emitter_registry": ["Must use scope:key format; short keys are not allowed."]})
        scope_part, key_part = value.rsplit(":", 1)
        try:
            _validate_collector_token(scope_part)
            _validate_collector_token(key_part)
        except InvalidCollectorRegistryKeyError as exc:
            raise ValidationError({"emitter_registry": [str(exc)]}) from exc


class Action(BaseModel):
    """An on-grid tap_cares action: a registered unit of work that runs against the grid (req-tap-cares-action-node).

    Materialized only by `reconcile_action_nodes()` from what `register_action` recorded at
    `ready()`. Its id is assigned at create, never derived; reconcile finds it by its unique
    `action_registry`, and a bundle names it only through GRIFT's natural-key endpoint. An action
    has no arming: every one of its run configurations may run.

    Spec: tap_cares/specs/spec-tap-cares-action.md
    """

    ENTITY_TYPE: ClassVar[str] = "action"
    ENTITY_NAME: ClassVar[str] = "Action"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "A registered unit of work that runs against the grid: it reads what the grid holds and writes "
        "the result back. Each run is an Action Job."
    )
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("action_registry",)
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "action"}
    INTERNAL_ONLY: ClassVar[bool] = True

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "action_job"}], "edges": [{"type": "HAS_ACTION_JOB"}]},
    ]
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "run_configuration"}], "edges": [{"type": "CONFIGURES"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "action_registry": {"type": "string", "minLength": 3},
        "secret_kinds": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "deadline_seconds": {"type": "number", "exclusiveMinimum": 0},
        "action_version": {"type": "integer", "minimum": 1},
    }
    # `secret_kinds` is required too: an action with no envelope kind states [], never nothing.
    CREATE_REQUIRED: ClassVar[list[str]] = [
        "name",
        "action_registry",
        "secret_kinds",
        "deadline_seconds",
        "action_version",
    ]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        name: {"validation": "jsonschema", "schema": schema} for name, schema in FIELD_CRUD_SCHEMA.items()
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    action_registry = models.CharField(max_length=512, unique=True)
    # The envelope kinds the class declares in SECRET_KINDS, by name and sorted; [] where it declares
    # SECRETS = NO_SECRETS. Names only: no schema and no envelope value is stored here.
    secret_kinds = models.JSONField(default=list, blank=True)
    # The class's DEADLINE, in seconds, so the bound is visible on the grid.
    deadline_seconds = models.FloatField()
    action_version = models.PositiveIntegerField()

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_action"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """The scope:key format on `action_registry`, through the registry's own token check."""
        value = self.action_registry or ""
        if ":" not in value:
            raise ValidationError({"action_registry": ["Must use scope:key format; short keys are not allowed."]})
        scope_part, key_part = value.rsplit(":", 1)
        try:
            _validate_collector_token(scope_part)
            _validate_collector_token(key_part)
        except InvalidCollectorRegistryKeyError as exc:
            raise ValidationError({"action_registry": [str(exc)]}) from exc


class Workflow(BaseModel):
    """An on-grid tap_cares workflow: a registered component that starts other components and waits for them
    (req-tap-cares-workflow-node).

    Materialized only by `reconcile_workflow_nodes()` from what `register_workflow` recorded at `ready()`. Its id is
    assigned at create, never derived; reconcile finds it by its unique `workflow_registry`. It is what a workflow's
    run configuration `CONFIGURES` (Q500, 2027-01-01). Its `REACHES` edges and the `HAS_WORKFLOW_JOB` edge to its
    runs are deferred (Q496b, Q127): a run is found from its workflow through the run's `run_configuration_id`.

    Spec: tap_cares/specs/spec-tap-cares-workflow.md
    """

    ENTITY_TYPE: ClassVar[str] = "workflow"
    ENTITY_NAME: ClassVar[str] = "Workflow"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "A registered component that starts collectors and actions in order and waits for each. Each run is a "
        "Workflow Job."
    )
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("workflow_registry",)
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "workflow"}
    INTERNAL_ONLY: ClassVar[bool] = True

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "run_configuration"}], "edges": [{"type": "CONFIGURES"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "workflow_registry": {"type": "string", "minLength": 3},
        "secret_kinds": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "deadline_seconds": {"type": "number", "exclusiveMinimum": 0},
        "workflow_version": {"type": "integer", "minimum": 1},
    }
    # `secret_kinds` is required too: a workflow with no envelope kind states [], never nothing.
    CREATE_REQUIRED: ClassVar[list[str]] = [
        "name",
        "workflow_registry",
        "secret_kinds",
        "deadline_seconds",
        "workflow_version",
    ]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        name: {"validation": "jsonschema", "schema": schema} for name, schema in FIELD_CRUD_SCHEMA.items()
    }

    # The reverse accessor on Entity, named explicitly: a plugin may have a model called Workflow too, and the
    # default name (the lowercased class name) would clash with it on Entity (fields.E304/E305), as
    # WorkflowJob's did.
    entity = models.OneToOneField(
        Entity,
        on_delete=models.CASCADE,
        related_name="cares_workflow",
    )

    name = models.CharField(max_length=255)
    workflow_registry = models.CharField(max_length=512, unique=True)
    # The envelope kinds the class declares, by name and sorted; [] where it declares SECRETS = NO_SECRETS.
    secret_kinds = models.JSONField(default=list, blank=True)
    # The class's DEADLINE, in seconds, so the bound is visible on the grid.
    deadline_seconds = models.FloatField()
    workflow_version = models.PositiveIntegerField()

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_workflow"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """The scope:key format on `workflow_registry`, through the registry's own token check."""
        value = self.workflow_registry or ""
        if ":" not in value:
            raise ValidationError({"workflow_registry": ["Must use scope:key format; short keys are not allowed."]})
        scope_part, key_part = value.rsplit(":", 1)
        try:
            _validate_collector_token(scope_part)
            _validate_collector_token(key_part)
        except InvalidCollectorRegistryKeyError as exc:
            raise ValidationError({"workflow_registry": [str(exc)]}) from exc


def _empty_results_dict() -> dict[str, list]:
    """Default the dropped `CollectionJob.results` had; kept because the baseline migration names it.

    Module-level callable so Django migrations can import it by path. Returns a
    fresh dict per call (mutable defaults must never be shared).
    """
    return {"info": [], "warn": [], "error": []}


def _empty_self_test() -> dict[str, Any]:
    """Default for `CollectionJob.self_test`.

    Empty until phase 1 runs. The run-task body writes the structured
    `CollectorSelfTestResult.to_dict()` here at terminal state
    (req-tap-cares-collector-self-test-2). Module-level callable so Django
    migrations can import it by path; fresh dict per call.
    """
    return {}


class CollectionJobRunMode(models.TextChoices):
    """Run-mode discriminator (req-tap-cares-collector-self-test-16).

    `full` runs phase 1 (self-test) then, if runnable, phase 2 (collect).
    `self_test_only` runs phase 1 and stops — a one-off readiness probe (the
    Administrivia Self-test button, an agent probe) is simply a
    `self_test_only` `CollectionJob` on the standard async path. Manual Run
    and the scheduler create `full` jobs.
    """

    FULL = "full", "Full"
    SELF_TEST_ONLY = "self_test_only", "Self-test only"


class CollectionJob(BaseModel, RunMixin, ParentLinkMixin):
    """The on-grid run record for one attempted execution of a Collector.

    A run under the run convention (req-tap-cares-run-collection-job): it carries `RunMixin` as
    `EmissionJob` does, so its states are `running`, `complete`, `failed` and `abandoned`. It is
    its own owner job: `owner_job_id` is its entity id, written in the same create
    (req-tap-cares-run-node-5, -collection-job-1). `running` covers it from kickoff to close; a
    run its task has not started yet is `running` with `task_started_at` empty. A run whose task
    died is closed `abandoned` by the run mop-up (-collection-job-3).

    Created by the tap_cares orchestration service when a collector is
    enqueued; updated as the Django task transitions through its lifecycle.
    Collector module classes do not write to CollectionJob directly
    (req-tap-cares-collector-job-lifecycle-3) — the runtime owns lifecycle
    updates.

    `task_result_id` is the string identifier returned by Django Tasks'
    `TaskResult.id` — not a UUID. The built-in `immediate` / `dummy` backends
    use 32-char random strings; database-backed or third-party backends are
    free to choose another format. Stored as `CharField(max_length=128)` to
    accommodate any of them while staying index-friendly. Empty string means
    the task was not enqueued or enqueue raised
    (req-tap-cares-collector-job-model-6).

    Spec: tap_cares/specs/spec-tap-cares-collector.md
    """

    ENTITY_TYPE: ClassVar[str] = "collection_job"
    # Keyless (req-grid-entity-natural-key):
    # a run: a job is an execution TAP performed, not an object it observed.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "a run: a job is an execution TAP performed, not an object it observed"
    # No event time: a job's times are when TAP ran the collection, not when anything happened in the world.
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    # Version 2: the event-time declaration above, where there was none (owner ruling, Issue# 1284 - tap,
    # 2026-11-23). No stored value changes; the step is the identity (model_links).
    # 3: the run record (req-tap-cares-runconfig-traceability; req-tap-cares-collector-version).
    # 4: the run convention (req-tap-cares-run-collection-job): RunMixin's fields and states replace
    # READY / RUNNING / SUCCESSFUL / FAILED; `task_started_at` records the task's start.
    # 5: the run report (req-tap-cares-run-report): `conclusion`, `conclusion_reason` and `report`
    # on RunMixin; `summary` and `results` move into the report and are dropped.
    # 6: `refusal_reason` may also say `import_workers_refused` (req-tap-cares-collector-parallel
    # rule 20). No stored value changes; the step is the identity (model_links).
    # Version 7: `request_provenance`, the credential provenance of the request that started the run
    # (owner ruling 2026-12-06, Q13c).
    # Version 8: `instance_kind`, `instance_name`, `instance_id`, the instance confirmed by
    # `confirm_instance` (owner ruling IR5).
    MODEL_VERSION: ClassVar[int] = 9
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "collection_job"}
    SELF_OWNING: ClassVar[bool] = True
    INTERNAL_ONLY: ClassVar[bool] = True

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "collector"}], "edges": [{"type": "HAS_COLLECTION_JOB"}]},
        {"nodes": [{"type": "schedule_fire"}], "edges": [{"type": "TRIGGERED_JOB"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_CRUD_SCHEMA,
        **PARENT_LINK_CRUD_SCHEMA,
        "request_provenance": {"type": "object"},
        "instance_kind": {"type": ["string", "null"]},
        "instance_name": {"type": ["string", "null"]},
        "instance_id": {"type": ["string", "null"]},
        "name": {"type": "string"},
        "description": {"type": "string"},
        # Run-mode discriminator (req-tap-cares-collector-self-test-16). Set
        # at create by run_collection; not patched after.
        "run_mode": {"type": "string", "enum": [m.value for m in CollectionJobRunMode]},
        "task_result_id": {"type": "string"},
        # Manual run provenance — req-tap-cares-collector-job-model-21.
        # Scheduler-triggered runs leave both at defaults; the inbound
        # TRIGGERED_JOB edge from ScheduleFire is the scheduler-trigger record.
        "manual_run": {"type": "boolean"},
        "manual_run_source": {"type": "string"},
        # Lifecycle timestamps — run_collection sets enqueued_at and RunMixin's started_at at
        # kickoff; the run_collector task body sets task_started_at when it starts and RunMixin's
        # finished_at at the close. Datetimes flow in as ISO-8601 strings through the
        # service-layer patch path; Django's DateTimeField parses them on save.
        "enqueued_at": {"type": ["string", "null"], "format": "date-time"},
        "task_started_at": {"type": ["string", "null"], "format": "date-time"},
        # Phase-1 self-test result, written once at terminal state by the
        # task body from the CollectorSelfTestResult (sole-writer invariant,
        # req-tap-cares-collector-self-test-2). How the run went is RunMixin's `report`
        # (req-tap-cares-run-report); produced batches are PRODUCED_BATCH edges, not a field.
        "self_test": {"type": "object"},
        # The four-part run record (req-tap-cares-runconfig-traceability). run_collection writes
        # the configuration id and the idempotency key with the admitted job; the task body binds
        # the revision pin and the code identity in the write that moves the run to RUNNING.
        "run_configuration_id": {"type": ["string", "null"], "format": "uuid"},
        "run_configuration_history_id": {"type": ["integer", "null"], "minimum": 1},
        "run_configuration_version": {"type": ["integer", "null"], "minimum": 1},
        "idempotency_key": {"type": "string", "maxLength": 255},
        # `import_workers_refused`: the instance's import workers did not have room for the run,
        # at kickoff or at its start (req-tap-cares-collector-parallel rule 20).
        "refusal_reason": {"type": "string", "enum": ["", "overlap_refused", "import_workers_refused"]},
        "blocked_by_job_id": {"type": ["string", "null"], "format": "uuid"},
        # The collector code that ran (req-tap-cares-collector-version, rules 1-5).
        "collector_version": {"type": ["integer", "null"], "minimum": 1},
        "plugin_slug": {"type": "string", "maxLength": 255},
        "plugin_release": {"type": "string", "maxLength": 64},
        "plugin_commit": {"type": "string", "maxLength": 64},
        "source_hash": {"type": "string", "maxLength": 64},
        "source_versions": {"type": ["object", "null"], "additionalProperties": {"type": "string"}},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_VALIDATION_SCHEMA,
        **PARENT_LINK_VALIDATION_SCHEMA,
        "run_mode": {
            "validation": "jsonschema",
            "schema": {"type": "string", "enum": [m.value for m in CollectionJobRunMode]},
        },
        "task_result_id": {
            "validation": "jsonschema",
            "schema": {"type": "string", "maxLength": 128},
        },
        "manual_run_source": {
            "validation": "jsonschema",
            "schema": {"type": "string", "maxLength": 255},
        },
    }

    # The batch provenance the request that started this run had open (tap_grid.batch_provenance), for
    # the worker to re-open so the run's later batches are stamped too; {} for a run no credentialed
    # request started (owner ruling 2026-12-06, Q13c; tap_cares.run_provenance).
    request_provenance = models.JSONField(default=dict, db_default={}, blank=True)
    # The vendor instance this run reached and the id the vendor reported for it, recorded by
    # `confirm_instance` (owner ruling IR5, req-tap-cares-secrets-instance): kind and instance_name name it,
    # instance_id is the vendor's id for it. Null when the run confirmed none. Unbounded: vendor values.
    instance_kind = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    instance_name = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    instance_id = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    run_mode = models.CharField(
        max_length=16,
        choices=CollectionJobRunMode.choices,
        default=CollectionJobRunMode.FULL,
        db_index=True,
    )
    task_result_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    manual_run = models.BooleanField(default=False, db_index=True)
    manual_run_source = models.CharField(max_length=255, blank=True, default="")
    enqueued_at = models.DateTimeField(null=True, blank=True)
    # When the task body started this run; empty while it waits in the queue (-collection-job).
    task_started_at = models.DateTimeField(null=True, blank=True)
    # Batches this run produced are NOT stored on the row: at terminal state the
    # task body creates one CollectionJob --PRODUCED_BATCH--> Batch edge per
    # produced batch, with a `disposition` ∈ {imported, skipped} property
    # (req-grid-edge-produced-batch / req-tap-cares-collector-grift-import-6).
    # Read them via tap_grid.batch.produced_batches(job.entity_id).
    # How the run went (its summary and diagnostics) is RunMixin's `report`, sealed by core at the
    # close (req-tap-cares-run-report); `summary` and `results` moved into it.
    # Phase-1 self-test result (CollectorSelfTestResult.to_dict()), written
    # once at terminal state by the run-task body. Empty {} until phase 1
    # runs. Kept distinct from the report so readiness stays queryable on its
    # own: latest readiness for a collector = the most recent CollectionJob's
    # self_test. Per req-tap-cares-collector-self-test-2; redaction-safe per
    # req-tap-cares-collector-self-test-13.
    self_test = models.JSONField(default=_empty_self_test, blank=True)

    # The run record (req-tap-cares-runconfig-traceability): which configuration, which revision.
    # A plain id, not a foreign key, like run_id on run-minted nodes: the job outlives nothing it names.
    run_configuration_id = models.UUIDField(null=True, blank=True, db_index=True)
    run_configuration_history_id = models.BigIntegerField(null=True, blank=True)
    run_configuration_version = models.PositiveIntegerField(null=True, blank=True)
    # A manual Run request's client key; unique per configuration (-concurrency-8).
    idempotency_key = models.CharField(max_length=255, blank=True, default="")
    # A start refused at a limit is closed at once, naming why and the run that held it
    # (-concurrency-7, -10). Empty on every admitted run.
    refusal_reason = models.CharField(max_length=32, blank=True, default="", db_index=True)
    blocked_by_job_id = models.UUIDField(null=True, blank=True)
    # The collector code that ran (req-tap-cares-collector-version). Empty on runs before it.
    collector_version = models.PositiveIntegerField(null=True, blank=True)
    plugin_slug = models.CharField(max_length=255, blank=True, default="")
    plugin_release = models.CharField(max_length=64, blank=True, default="")
    plugin_commit = models.CharField(max_length=64, blank=True, default="")
    source_hash = models.CharField(max_length=64, blank=True, default="")
    source_versions = models.JSONField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_collection_job"
        # The instance lookup confirm_instance makes across configurations (IR5).
        indexes = [models.Index(fields=["instance_kind", "instance_name"], name="collection_job_instance")]
        constraints = [
            # One run per manual Run request: a key is unique within its configuration (-concurrency-8).
            models.UniqueConstraint(
                fields=["run_configuration_id", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="collection_job_idempotency_per_configuration",
            )
        ]

    def get_name(self) -> str:
        return self.name or f"Collection {self.entity_id}" if self.entity_id else (self.name or "Collection")

    def __str__(self) -> str:
        return self.get_name()

    @property
    def status_display(self) -> str:
        """Title-case human label for `status`.

        Companion to the raw `status` value (req-tap-cares-collector-job-model-8).
        Equivalent to Django's auto-generated `get_status_display()`; exposed as
        a property so serializers and templates can use either spelling.
        """
        return self.get_status_display()


class EmissionOutcome(models.TextChoices):
    """An attempt's or a job's delivery outcome (req-tap-cares-v0-emitter-9)."""

    NOT_SENT = "not_sent", "Not sent"
    DELIVERED = "delivered", "Delivered"
    REFUSED = "refused", "Refused"
    PARTIAL = "partial", "Partial"
    UNKNOWN = "unknown", "Unknown"


class DryRunReason(models.TextChoices):
    NONE = "", "Not a dry run"
    REQUESTED = "requested", "Requested"
    UNARMED = "unarmed", "Unarmed"
    ARM_STALE = "arm_stale", "Arming stale"
    SELF_TEST_ONLY = "self_test_only", "Self-test only"


class EmissionRunMode(models.TextChoices):
    """`full` runs the self-test then, if runnable, the emitter; `self_test_only` stops after it
    (req-tap-cares-v0-emitter-27, the twin of `CollectionJobRunMode`)."""

    FULL = "full", "Full"
    SELF_TEST_ONLY = "self_test_only", "Self-test only"


class EmissionJob(BaseModel, RunMixin, ParentLinkMixin):
    """The run record of one emitter run, and a run under the run convention (req-tap-cares-v0-emitter-2).

    Its own owner job: `owner_job_id` is its entity id, written in the same create
    (req-tap-cares-run-node-5). Created by `run_emission`; after that the task body is its sole
    writer, apart from the mop-up's abandon and the late evidence `record_outcome` may add. `sends`
    holds one record per attempt, committed before the attempt's first byte
    (req-tap-cares-v0-emitter-17); no body, digest, size, secret or response body is stored
    (req-tap-cares-v0-emitter-13).

    Spec: tap_cares/specs/spec-tap-cares-v0.md (Emitters), spec-tap-cares-run.md
    """

    ENTITY_TYPE: ClassVar[str] = "emission_job"
    # Version 2: the run report (req-tap-cares-run-report): `conclusion`, `conclusion_reason` and
    # `report` on RunMixin, and a normal return closes `complete` with the delivery in the conclusion.
    # Version 3: `request_provenance`, the credential provenance of the request that started the run
    # (owner ruling 2026-12-06, Q13c).
    # Version 4: `instance_kind`, `instance_name`, `instance_id`, the instance confirmed by
    # `confirm_instance` (owner ruling IR5).
    MODEL_VERSION: ClassVar[int] = 5
    SELF_OWNING: ClassVar[bool] = True
    ENTITY_NAME: ClassVar[str] = "Emission Job"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "One run of an emitter: whether it was a dry run and why, each send attempt it recorded before "
        "making it, and what the destination said."
    )
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "emission_job"}
    INTERNAL_ONLY: ClassVar[bool] = True
    HAS_DEADLINE: ClassVar[bool] = True

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "emitter"}], "edges": [{"type": "HAS_EMISSION_JOB"}]},
        {"nodes": [{"type": "schedule_fire"}], "edges": [{"type": "TRIGGERED_EMISSION"}]},
    ]
    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"edges": [{"type": "EMITTED_PAYLOAD"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_CRUD_SCHEMA,
        **PARENT_LINK_CRUD_SCHEMA,
        "request_provenance": {"type": "object"},
        "instance_kind": {"type": ["string", "null"]},
        "instance_name": {"type": ["string", "null"]},
        "instance_id": {"type": ["string", "null"]},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "outcome": {"type": "string", "enum": [o.value for o in EmissionOutcome]},
        "dry_run": {"type": "boolean"},
        "dry_run_reason": {"type": "string", "enum": [r.value for r in DryRunReason]},
        "manual_run": {"type": "boolean"},
        "manual_run_source": {"type": "string", "maxLength": 255},
        "sends": {"type": "array", "items": {"type": "object"}},
        "delivery_conclusion": {"type": "object"},
        "deadline_at": {"type": ["string", "null"], "format": "date-time"},
        "run_configuration_id": {"type": ["string", "null"], "format": "uuid"},
        "run_configuration_history_id": {"type": ["integer", "null"], "minimum": 1},
        "run_configuration_version": {"type": ["integer", "null"], "minimum": 1},
        "secret_ref": {"type": "string"},
        "idempotency_key": {"type": "string", "maxLength": 255},
        "refusal_reason": {"type": "string", "enum": ["", "overlap_refused"]},
        "blocked_by_job_id": {"type": ["string", "null"], "format": "uuid"},
        "emitter_version": {"type": ["integer", "null"], "minimum": 1},
        "plugin_slug": {"type": "string", "maxLength": 255},
        "plugin_release": {"type": "string", "maxLength": 64},
        "plugin_commit": {"type": "string", "maxLength": 64},
        "source_hash": {"type": "string", "maxLength": 64},
        "payload_format_version": {"type": "string"},
        "destination_api_version": {"type": "string"},
        "task_result_id": {"type": "string", "maxLength": 128},
        "enqueued_at": {"type": ["string", "null"], "format": "date-time"},
        "task_started_at": {"type": ["string", "null"], "format": "date-time"},
        "account_identity": {"type": ["string", "null"]},
        "run_mode": {"type": "string", "enum": [m.value for m in EmissionRunMode]},
        "self_test": {"type": "object"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_VALIDATION_SCHEMA,
        **PARENT_LINK_VALIDATION_SCHEMA,
        "outcome": {"validation": "jsonschema", "schema": FIELD_CRUD_SCHEMA["outcome"]},
        "dry_run_reason": {"validation": "jsonschema", "schema": FIELD_CRUD_SCHEMA["dry_run_reason"]},
        "run_mode": {"validation": "jsonschema", "schema": FIELD_CRUD_SCHEMA["run_mode"]},
    }

    # The batch provenance the request that started this run had open (tap_grid.batch_provenance), for
    # the worker to re-open so the run's later batches are stamped too; {} for a run no credentialed
    # request started (owner ruling 2026-12-06, Q13c; tap_cares.run_provenance).
    request_provenance = models.JSONField(default=dict, db_default={}, blank=True)
    # The vendor instance this run reached and the id the vendor reported for it, recorded by
    # `confirm_instance` (owner ruling IR5, req-tap-cares-secrets-instance): kind and instance_name name it,
    # instance_id is the vendor's id for it. Null when the run confirmed none. Unbounded: vendor values.
    instance_kind = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    instance_name = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    instance_id = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not confirmed"
    name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    outcome = models.CharField(
        max_length=16, choices=EmissionOutcome.choices, default=EmissionOutcome.NOT_SENT, db_index=True
    )
    dry_run = models.BooleanField(default=True)
    dry_run_reason = models.CharField(max_length=16, choices=DryRunReason.choices, blank=True, default="")
    manual_run = models.BooleanField(default=False, db_index=True)
    manual_run_source = models.CharField(max_length=255, blank=True, default="")
    sends = models.JSONField(default=list, blank=True)
    delivery_conclusion = models.JSONField(default=dict, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    # The run record (req-tap-cares-runconfig-traceability): plain ids, as on CollectionJob.
    run_configuration_id = models.UUIDField(null=True, blank=True, db_index=True)
    run_configuration_history_id = models.BigIntegerField(null=True, blank=True)
    run_configuration_version = models.PositiveIntegerField(null=True, blank=True)
    secret_ref = models.CharField(max_length=512, blank=True, default="")
    idempotency_key = models.CharField(max_length=255, blank=True, default="")
    refusal_reason = models.CharField(max_length=32, blank=True, default="", db_index=True)
    blocked_by_job_id = models.UUIDField(null=True, blank=True)
    # The emitter code that ran (req-tap-cares-v0-emitter-20).
    emitter_version = models.PositiveIntegerField(null=True, blank=True)
    plugin_slug = models.CharField(max_length=255, blank=True, default="")
    plugin_release = models.CharField(max_length=64, blank=True, default="")
    plugin_commit = models.CharField(max_length=64, blank=True, default="")
    source_hash = models.CharField(max_length=64, blank=True, default="")
    payload_format_version = models.CharField(max_length=255, blank=True, default="")
    destination_api_version = models.CharField(max_length=255, blank=True, default="")
    task_result_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    enqueued_at = models.DateTimeField(null=True, blank=True)
    task_started_at = models.DateTimeField(null=True, blank=True)
    # The account this run's credential reached, as the destination reported it to
    # `ctx.confirm_account`; null when the emitter did not say (req-tap-cares-runconfig-credential-5, -6).
    account_identity = models.TextField(null=True, blank=True)  # noqa: DJ001 - null is "not reported", "" is not a value
    # The self-test (req-tap-cares-v0-emitter-27): which phases this run does, and phase 1's result,
    # a CollectorSelfTestResult.to_dict(); {} when the emitter declares NO_SELF_TEST or phase 1 never ran.
    run_mode = models.CharField(max_length=16, choices=EmissionRunMode.choices, default=EmissionRunMode.FULL)
    self_test = models.JSONField(default=dict, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_emission_job"
        # The instance lookup confirm_instance makes across configurations (IR5).
        indexes = [models.Index(fields=["instance_kind", "instance_name"], name="emission_job_instance")]
        constraints = [
            models.UniqueConstraint(
                fields=["run_configuration_id", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="emission_job_idempotency_per_configuration",
            )
        ]

    def get_name(self) -> str:
        return self.name or (f"Emission {self.entity_id}" if self.entity_id else "Emission")

    def __str__(self) -> str:
        return self.get_name()

    def recorded_effects(self) -> bool:
        """An emitter's effect is a send made with a proceeding permit (req-tap-cares-run-abort-cleanup)."""
        return any(send.get("proceeded") for send in self.sends or [])


class ActionRunMode(models.TextChoices):
    """`full` runs the self-test then, if runnable, the action; `self_test_only` stops after it
    (req-tap-cares-action-execution, the twin of `EmissionRunMode`)."""

    FULL = "full", "Full"
    SELF_TEST_ONLY = "self_test_only", "Self-test only"


class ActionJob(BaseModel, RunMixin, ParentLinkMixin):
    """The run record of one action run, and a run under the run convention (req-tap-cares-action-job).

    Its own owner job: `owner_job_id` is its entity id, written in the same create
    (req-tap-cares-run-node-6). It records the code that ran, the configuration revision read, how
    the run was started and on whose authority, and each mutation the run announced through its
    context before making it: how many (`effects_recorded`) and which (`effects`, one entry per
    announcement, as `EmissionJob.sends` holds one per attempt). What started a run is an inbound
    edge (`TRIGGERED_ACTION` for a scheduled one), never a field here.

    Spec: tap_cares/specs/spec-tap-cares-action.md, spec-tap-cares-run.md
    """

    ENTITY_TYPE: ClassVar[str] = "action_job"
    # Version 2: `effects`, the list of announced effects beside their count
    # (req-tap-cares-action-context-8).
    # Version 3: `request_provenance`, the credential provenance of the request that started the run
    # (owner ruling 2026-12-06, Q13c).
    MODEL_VERSION: ClassVar[int] = 4
    SELF_OWNING: ClassVar[bool] = True
    ENTITY_NAME: ClassVar[str] = "Action Job"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "One run of an action: the code and configuration revision it ran with, who asked for it, and how "
        "many changes it announced before making them."
    )
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "action_job"}
    INTERNAL_ONLY: ClassVar[bool] = True
    HAS_DEADLINE: ClassVar[bool] = True
    # The count the run's context raises through `RunHandle.add` before each mutation
    # (req-tap-cares-action-context-4): a committed, checked write, refused once the run is closed.
    RUN_COUNTS: ClassVar[tuple[str, ...]] = ("effects_recorded",)

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "action"}], "edges": [{"type": "HAS_ACTION_JOB"}]},
        {"nodes": [{"type": "schedule_fire"}], "edges": [{"type": "TRIGGERED_ACTION"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_CRUD_SCHEMA,
        **PARENT_LINK_CRUD_SCHEMA,
        "request_provenance": {"type": "object"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "action_version": {"type": ["integer", "null"], "minimum": 1},
        "source_hash": {"type": "string", "maxLength": 64},
        "plugin_slug": {"type": "string", "maxLength": 255},
        "plugin_release": {"type": "string", "maxLength": 64},
        "plugin_commit": {"type": "string", "maxLength": 64},
        "run_configuration_id": {"type": ["string", "null"], "format": "uuid"},
        "run_configuration_history_id": {"type": ["integer", "null"], "minimum": 1},
        "run_configuration_version": {"type": ["integer", "null"], "minimum": 1},
        "secret_ref": {"type": "string"},
        "idempotency_key": {"type": "string", "maxLength": 255},
        "refusal_reason": {"type": "string", "enum": ["", "overlap_refused"]},
        "blocked_by_job_id": {"type": ["string", "null"], "format": "uuid"},
        "manual_run": {"type": "boolean"},
        "manual_run_source": {"type": "string", "maxLength": 255},
        "requested_by": {"type": ["integer", "null"], "minimum": 1},
        "run_mode": {"type": "string", "enum": [m.value for m in ActionRunMode]},
        "self_test": {"type": "object"},
        "deadline_at": {"type": ["string", "null"], "format": "date-time"},
        "task_result_id": {"type": "string", "maxLength": 128},
        "enqueued_at": {"type": ["string", "null"], "format": "date-time"},
        "task_started_at": {"type": ["string", "null"], "format": "date-time"},
        "effects_recorded": {"type": "integer", "minimum": 0},
        "effects": {"type": "array", "items": {"type": "object"}},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_VALIDATION_SCHEMA,
        **PARENT_LINK_VALIDATION_SCHEMA,
        "run_mode": {"validation": "jsonschema", "schema": FIELD_CRUD_SCHEMA["run_mode"]},
    }

    # The batch provenance the request that started this run had open (tap_grid.batch_provenance), for
    # the worker to re-open so the run's later batches are stamped too; {} for a run no credentialed
    # request started (owner ruling 2026-12-06, Q13c; tap_cares.run_provenance).
    request_provenance = models.JSONField(default=dict, db_default={}, blank=True)
    name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    # The action code that ran (req-tap-cares-runconfig-traceability), bound at worker start; empty on
    # a run refused at admission, which ran no code.
    action_version = models.PositiveIntegerField(null=True, blank=True)
    source_hash = models.CharField(max_length=64, blank=True, default="")
    plugin_slug = models.CharField(max_length=255, blank=True, default="")
    plugin_release = models.CharField(max_length=64, blank=True, default="")
    plugin_commit = models.CharField(max_length=64, blank=True, default="")
    # The run record: plain ids, as on CollectionJob and EmissionJob.
    run_configuration_id = models.UUIDField(null=True, blank=True, db_index=True)
    run_configuration_history_id = models.BigIntegerField(null=True, blank=True)
    run_configuration_version = models.PositiveIntegerField(null=True, blank=True)
    secret_ref = models.CharField(max_length=512, blank=True, default="")
    idempotency_key = models.CharField(max_length=255, blank=True, default="")
    refusal_reason = models.CharField(max_length=32, blank=True, default="", db_index=True)
    blocked_by_job_id = models.UUIDField(null=True, blank=True)
    manual_run = models.BooleanField(default=False, db_index=True)
    manual_run_source = models.CharField(max_length=255, blank=True, default="")
    # The id of the authenticated user whose authority admitted the run: the operator for a manual
    # run, the scheduler's program actor for a scheduled one. A plain integer, not an entity id: a
    # user is not a grid entity. Written at kickoff, never changed; the run executes as tap_cares.action.
    requested_by = models.BigIntegerField(null=True, blank=True)
    # Which phases this run does, and phase 1's result; {} when the action declares NO_SELF_TEST or
    # phase 1 never ran.
    run_mode = models.CharField(max_length=16, choices=ActionRunMode.choices, default=ActionRunMode.FULL)
    self_test = models.JSONField(default=dict, blank=True)
    # task_started_at + the class's DEADLINE, written when the task claims its start
    # (req-tap-cares-action-deadline-5): time waiting in the queue does not count.
    deadline_at = models.DateTimeField(null=True, blank=True)
    task_result_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    enqueued_at = models.DateTimeField(null=True, blank=True)
    task_started_at = models.DateTimeField(null=True, blank=True)
    # Mutations the run announced through its context before making them (req-tap-cares-action-context).
    effects_recorded = models.PositiveIntegerField(default=0)
    # One entry per announced effect, appended in the locked step that raises the count
    # (req-tap-cares-action-context-8): {"operation", "reference", "recorded_at", "via"}, the first
    # and third named as an emission's send records name theirs. Stored scrubbed. No ceiling.
    effects = models.JSONField(default=list, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_action_job"
        constraints = [
            models.UniqueConstraint(
                fields=["run_configuration_id", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="action_job_idempotency_per_configuration",
            )
        ]

    def get_name(self) -> str:
        return self.name or (f"Action run {self.entity_id}" if self.entity_id else "Action run")

    def __str__(self) -> str:
        return self.get_name()

    def recorded_effects(self) -> bool:
        """An action's effect is a mutation it announced through its context (req-tap-cares-action-deadline)."""
        return self.effects_recorded > 0


class Receiver(BaseModel):
    """One switched tap_api mount on the grid (req-tap-cares-receiver-node).

    A route that accepts a credential other than the session (``tap_api.mounts.switched_labels()``)
    has one node, keyed by its app label. It is the target of the route's run configuration, when its
    app declares settings (``AppConfig.api_route_settings()``, req-tap-api-route-switch-5), and the
    source of the ``HAS_RECEPTION_JOB`` edge of every opt-in reception job. Written only by
    ``tap_cares.receivers.nodes.reconcile_receiver_nodes()``, as the shared receiver actor.

    Spec: tap_cares/specs/spec-tap-cares-receiver.md
    """

    ENTITY_TYPE: ClassVar[str] = "receiver"
    ENTITY_NAME: ClassVar[str] = "Receiver"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "An API route that accepts a credential other than the session, such as a signed request or an "
        "OAuth bearer token: the place its operator settings attach and its receptions are recorded from."
    )
    # 3: receivers became tap_api routes (ruling l1, tap#1766). The node keeps its name and description
    # and is keyed by the route's app label; the protocol, authenticator, role, version and health
    # fields are gone.
    MODEL_VERSION: ClassVar[int] = 3
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("api_label",)
    # No field of this type says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "receiver"}
    INTERNAL_ONLY: ClassVar[bool] = True

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "reception_job"}], "edges": [{"type": "HAS_RECEPTION_JOB"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "api_label": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]*$"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "api_label"]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        name: {"validation": "jsonschema", "schema": schema} for name, schema in FIELD_CRUD_SCHEMA.items()
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    # The mount's app label, verbatim: the route is served at /api/<api_label>/ (req-tap-api-route-shape).
    # 100 is Django's own bound on an app label's column (`django_content_type.app_label`).
    api_label = models.CharField(max_length=100, unique=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_receiver"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name



class InstanceIdAcknowledgement(BaseModel):
    """An operator's acknowledgement of a vendor install's new id under an existing instance name (IR5, ID6).

    Owner ruling ID6 (a): a vendor install-id change under one ``instance_name`` is always refused
    (``instance_id_mismatch``). When the change is legitimate (a reinstall that keeps the name), an operator
    holding ``cares.configure`` records the new id here with ``manage.py acknowledge_instance_id``. Runs then
    compare against it, and against nothing recorded before it. One node per (secret kind, instance name),
    updated by each acknowledgement, so its history keeps every one: who, when, which id and why.

    Spec: tap_cares/specs/spec-tap-cares-secrets.md (req-tap-cares-secrets-instance)
    """

    ENTITY_TYPE: ClassVar[str] = "instance_id_acknowledgement"
    ENTITY_NAME: ClassVar[str] = "Instance id acknowledgement"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "An operator's acknowledgement that a vendor instance's install id changed legitimately: the id runs of "
        "that instance now compare against, who acknowledged it and why."
    )
    MODEL_VERSION: ClassVar[int] = 1
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("secret_kind", "instance_name")
    # acknowledged_at is when the operator acted in TAP, not an event in the world (req-grid-entity-event-time).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "instance_id_acknowledgement"}
    # Any write of this type, by any path (the command, the generic service layer, GRIFT, the editor), needs
    # cares.configure: the batch check tap_cares.instance_identity.check_acknowledgement_writes refuses the rest.

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "secret_kind": {"type": "string", "minLength": 1},
        "instance_name": {"type": "string", "minLength": 1},
        "acknowledged_id": {"type": "string", "minLength": 1},
        "reason": {"type": "string", "minLength": 1},
        "acknowledged_by": {"type": "integer", "minimum": 1},
        "acknowledged_at": {"type": "string", "format": "date-time"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = [
        "name",
        "secret_kind",
        "instance_name",
        "acknowledged_id",
        "reason",
        "acknowledged_by",
        "acknowledged_at",
    ]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        name: {"validation": "jsonschema", "schema": schema} for name, schema in FIELD_CRUD_SCHEMA.items()
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    # Unbounded: an operator's instance name and a vendor's id are not ours to bound.
    secret_kind = models.TextField()
    instance_name = models.TextField()
    acknowledged_id = models.TextField()
    reason = models.TextField()
    # The user who acknowledged it: their id, as `requested_by` records a run's requester.
    acknowledged_by = models.BigIntegerField()
    acknowledged_at = models.DateTimeField()

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_instance_id_acknowledgement"
        constraints = [
            models.UniqueConstraint(fields=["secret_kind", "instance_name"], name="instance_id_ack_one_per_instance")
        ]

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

class HandlerOutcome(models.TextChoices):
    """How a receiver's `handle` ended (req-tap-cares-receiver-record). Empty while it runs."""

    OK = "ok", "Ok"
    ERROR = "error", "Error"


class ReceptionJob(BaseModel, RunMixin):
    """The run of one API request that opted into a reception job (req-tap-cares-receiver-record).

    Opt-in (ruling l1): a route whose write mints run-keyed nodes opens one through
    ``tap_cares.receivers.reception.reception``; a route that writes persistent nodes needs none: its
    batches name their actor, and are to carry their credential (``tap_auth.credential``, tap_auth's
    follow-up, not built yet). The job is opened
    lazily by the request's first ``submit_grift``, through ``open_run``, as its own owner
    (req-tap-cares-run-node-7), and closed when the route's block exits. Its lifecycle is written by the
    shared ``tap_cares.receiver`` actor on a lifecycle batch of its own; the request's grid writes are the
    caller's.

    Spec: tap_cares/specs/spec-tap-cares-receiver.md, spec-tap-cares-run.md
    """

    ENTITY_TYPE: ClassVar[str] = "reception_job"
    SELF_OWNING: ClassVar[bool] = True
    ENTITY_NAME: ClassVar[str] = "Reception Job"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "One request to an API route that recorded its run: the route, who sent it and with what kind of "
        "credential, the batches it committed or had rejected, and how the route's handling ended."
    )
    # 2: receivers became tap_api routes (ruling l1, tap#1766). The route is named by its app label;
    # the receiver code identity and the bound configuration revision are gone.
    MODEL_VERSION: ClassVar[int] = 2
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "reception_job"}
    INTERNAL_ONLY: ClassVar[bool] = True

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "receiver"}], "edges": [{"type": "HAS_RECEPTION_JOB"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_CRUD_SCHEMA,
        "name": {"type": "string"},
        "description": {"type": "string"},
        "api_label": {"type": "string", "maxLength": 100},
        "correlation_id": {"type": "string", "maxLength": 64},
        "credential_kind": {"type": "string", "maxLength": 32},
        "caller": {"type": "string", "maxLength": 255},
        "caller_id": {"type": ["integer", "null"], "minimum": 1},
        "client": {"type": "string", "maxLength": 255},
        "handler_outcome": {"type": "string", "enum": ["", *(o.value for o in HandlerOutcome)]},
        "batches_committed": {"type": "array", "items": {"type": "string"}},
        "batches_rejected": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"batch": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["batch", "reason"],
                "additionalProperties": False,
            },
        },
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "api_label", "correlation_id", "credential_kind"]
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_VALIDATION_SCHEMA,
        "handler_outcome": {"validation": "jsonschema", "schema": FIELD_CRUD_SCHEMA["handler_outcome"]},
    }

    name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    # The route's app label (Receiver.api_label; Django's own bound on a label's column).
    api_label = models.CharField(max_length=100, db_index=True)
    # The request's id (`X-Request-ID`, as the request's log records carry it).
    correlation_id = models.CharField(max_length=64, db_index=True)
    # Who sent it: the credential kind `tap_auth` resolved (`session`, `oauth_bearer`, `signed_request`)
    # and the user it resolved to; identities, never credentials.
    credential_kind = models.CharField(max_length=32)
    caller = models.CharField(max_length=255, blank=True, default="")
    caller_id = models.BigIntegerField(null=True, blank=True)
    # The OAuth client, for a bearer credential; empty otherwise.
    client = models.CharField(max_length=255, blank=True, default="")
    # How the route's handling ended, written at the close (req-tap-cares-receiver-record).
    handler_outcome = models.CharField(max_length=16, blank=True, default="")
    # The batches the request committed, by id, and the ones rejected, each with its reason.
    batches_committed = models.JSONField(default=list, blank=True)
    batches_rejected = models.JSONField(default=list, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_reception_job"

    def get_name(self) -> str:
        return self.name or (f"Reception {self.entity_id}" if self.entity_id else "Reception")

    def __str__(self) -> str:
        return self.get_name()


class Schedule(BaseModel):
    """An on-grid recurring policy that says "run this collector when cron matches."

    TAP-IMPLEMENTS: req-tap-cares-scheduler-model@da4d5cabb307/8cb876715019 (derivation) — the
        on-grid recurring-policy node.

    `Schedule` is user-creatable: writes flow through the tap_cares scheduler
    service for cron validation and `enabled_at` tracking, but the type is not
    `INTERNAL_ONLY` and may be seeded via GRIFT.

    Spec: tap_cares/specs/spec-tap-cares-scheduler.md
    """

    ENTITY_TYPE: ClassVar[str] = "schedule"
    # Keyless (req-grid-entity-natural-key):
    # authored, not observed: a schedule is declared, and the declaration carries its id.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = (
        "authored, not observed: a schedule is declared, and the declaration carries its id"
    )
    # No event time: a schedule is TAP's own configuration for when to collect; nothing in the world
    # happened at its times.
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    # Version 2: the event-time declaration above, where there was none (owner ruling, Issue# 1284 - tap,
    # 2026-11-23). No stored value changes; the step is the identity (model_links).
    # Version 3: SCHEDULED_TARGET points at a run configuration, not a collector
    # (req-tap-cares-runconfig-selection-1). No stored value changes.
    MODEL_VERSION: ClassVar[int] = 3
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "schedule"}

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "run_configuration"}], "edges": [{"type": "SCHEDULED_TARGET"}]},
        {"nodes": [{"type": "schedule_fire"}], "edges": [{"type": "HAS_FIRED"}]},
    ]

    # Public CRUD surface — what users can set via create_node / patch_node.
    # `enabled_at` and `last_schedule_fired` are deliberately omitted: they are
    # scheduler-owned bookkeeping fields (the missed-count lower bound and the
    # dedupe cursor respectively). Letting users patch them would let callers
    # skip slot evaluation or fabricate missed-count gaps. The scheduler
    # service writes both via direct ORM; first-save `enabled_at` is stamped
    # automatically by Schedule.save() (req-tap-cares-scheduler-model-8).
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "enabled": {"type": "boolean"},
        "cron_expression": {"type": "string", "minLength": 1},
        "max_active_runs": {"type": "integer", "minimum": 1},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "cron_expression"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {
            "validation": "jsonschema",
            "schema": {"type": "string", "minLength": 1},
        },
        "cron_expression": {
            "validation": "jsonschema",
            # JSON-schema layer is a loose minLength check; strict croniter
            # validation lives in validate() so the error message names
            # cron_expression directly.
            "schema": {"type": "string", "minLength": 1},
        },
        "max_active_runs": {
            "validation": "jsonschema",
            "schema": {"type": "integer", "minimum": 1},
        },
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    enabled = models.BooleanField(default=True, db_index=True)
    enabled_at = models.DateTimeField(null=True, blank=True)
    cron_expression = models.CharField(max_length=255)
    last_schedule_fired = models.DateTimeField(null=True, blank=True, db_index=True)
    max_active_runs = models.PositiveIntegerField(default=1)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_schedule"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def validate(self) -> None:
        """Whole-record validation hook.

        TAP-IMPLEMENTS: req-tap-cares-scheduler-cron@1db38f24577c/6a90d100b422 (derivation) — the
            five-field cron rule enforced before croniter.

        Validates `cron_expression` with croniter at write time
        (req-tap-cares-scheduler-model-7). Invalid expressions are rejected
        before save so a bad schedule cannot enter the database and produce
        failed fires forever.

        Enforces five-field cron explicitly before delegating to croniter.
        croniter.is_valid accepts six-field (seconds) and seven-field (year)
        variants depending on version, but `req-tap-cares-scheduler-cron-1`
        pins v0 to five-field; widening the contract via library defaults
        would silently change scheduler semantics.
        """
        expr = self.cron_expression or ""
        field_count = len(expr.split())
        if field_count != 5:
            raise ValidationError(
                {
                    "cron_expression": [
                        f"Must be a five-field cron expression "
                        f"(minute hour day-of-month month day-of-week); "
                        f"got {field_count} field(s) in {expr!r}.",
                    ]
                }
            )
        if not croniter.is_valid(expr):
            raise ValidationError(
                {
                    "cron_expression": [
                        f"Invalid cron expression: {expr!r}. "
                        "Use five-field cron (minute hour day-of-month month day-of-week).",
                    ]
                }
            )

    def prepare_for_write(self) -> None:
        """Stamp `enabled_at` before a write when the schedule is enabled but unset.

        Catches the case where a schedule is written by a path that does not
        manage `enabled_at` explicitly — GRIFT import, direct ORM, or a
        future entry point — and the field would otherwise stay null
        forever. Keeps the field's semantic ("when the schedule became
        enabled") honest across all entry paths
        (req-tap-cares-scheduler-model-8).

        Does not handle the false->true transition case — that lives in
        `scheduler.set_schedule_enabled`, which sets `enabled_at` before
        save so this branch is a no-op for the service path. Two writers
        for one field is intentional: the model is the safety net for
        non-service paths, the service is the explicit transition stamp.
        We deliberately do NOT consult `self.history` to detect transitions
        because the simple-history audit log is not application logic.
        """
        # In the write hook, not a save override: a write the pipeline finds unchanged skips the
        # save, and the stamp must not be skipped with it.
        if self.enabled and self.enabled_at is None:
            self.enabled_at = datetime.now(UTC)


class ScheduleFireStatus(models.TextChoices):
    """ScheduleFire lifecycle states (req-tap-cares-scheduler-fire-model).

    `PENDING` is the initial value at Stage 1 (slot claim) and is transient —
    Stage 2 transitions to one of the three terminal values. A fire stuck in
    `PENDING` for more than a tick indicates the scheduler crashed between
    Stage 1 commit and Stage 2 completion.
    """

    PENDING = "PENDING", "Pending"
    TRIGGERED = "TRIGGERED", "Triggered"
    SKIPPED = "SKIPPED", "Skipped"
    FAILED = "FAILED", "Failed"


class ScheduleFire(BaseModel):
    """The on-grid execution-decision record for one evaluated cron slot.

    TAP-IMPLEMENTS: req-tap-cares-scheduler-fire-model@3c7180cf74e0/2615ec9a4c92 (derivation) —
        the per-slot execution-decision record.

    Created in Stage 1 of the scheduler tick (slot claim, status=PENDING) and
    updated to a terminal status (TRIGGERED/SKIPPED/FAILED) in Stage 2. Only
    the scheduler subsystem may create or modify fires — `INTERNAL_ONLY = True`
    (req-tap-cares-scheduler-fire-model-2).

    The relationship back to `Schedule` is the canonical `HAS_FIRED` edge,
    matching the `Collector --HAS_COLLECTION_JOB--> CollectionJob` pattern. "One fire per
    slot" is enforced by the atomic claim on `Schedule.last_schedule_fired`
    plus `INTERNAL_ONLY` (req-tap-cares-scheduler-dedupe-3); no denormalized
    `schedule` FK is needed for v0.

    Spec: tap_cares/specs/spec-tap-cares-scheduler.md
    """

    ENTITY_TYPE: ClassVar[str] = "schedule_fire"
    # Keyless (req-grid-entity-natural-key):
    # an event: a fire is something TAP did at a time.
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "an event: a fire is something TAP did at a time"
    # No event time: a fire is TAP's own scheduler acting, so its time is grid time, not a time in the world.
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    # Version 2: the event-time declaration above, where there was none (owner ruling, Issue# 1284 - tap,
    # 2026-11-23). No stored value changes; the step is the identity (model_links).
    # 3: the outbound TRIGGERED_EMISSION edge to an emission job (req-tap-cares-v0-emitter-2). No stored value changes.
    # 4: the outbound TRIGGERED_ACTION edge to an action job (req-tap-cares-action-job). No stored value changes.
    # 5: the outbound TRIGGERED_WORKFLOW edge to a workflow job (req-tap-cares-workflow-schedule). No stored value changes.
    MODEL_VERSION: ClassVar[int] = 5
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "schedule_fire"}
    INTERNAL_ONLY: ClassVar[bool] = True

    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "schedule"}], "edges": [{"type": "HAS_FIRED"}]},
    ]
    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "collection_job"}], "edges": [{"type": "TRIGGERED_JOB"}]},
        {"nodes": [{"type": "emission_job"}], "edges": [{"type": "TRIGGERED_EMISSION"}]},
        {"nodes": [{"type": "action_job"}], "edges": [{"type": "TRIGGERED_ACTION"}]},
        {"nodes": [{"type": "workflow_job"}], "edges": [{"type": "TRIGGERED_WORKFLOW"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "status": {"type": "string", "enum": [s.value for s in ScheduleFireStatus]},
        "scheduled_for": {"type": "string", "format": "date-time"},
        "fired_at": {"type": "string", "format": "date-time"},
        "missed_count": {"type": "integer", "minimum": 0},
        "summary": {"type": "string"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "scheduled_for", "fired_at"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "status": {
            "validation": "jsonschema",
            "schema": {"type": "string", "enum": [s.value for s in ScheduleFireStatus]},
        },
        "missed_count": {
            "validation": "jsonschema",
            "schema": {"type": "integer", "minimum": 0},
        },
        "summary": {
            "validation": "jsonschema",
            "schema": {"type": "string", "maxLength": 2048},
        },
    }

    name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=ScheduleFireStatus.choices,
        default=ScheduleFireStatus.PENDING,
        db_index=True,
    )
    scheduled_for = models.DateTimeField(db_index=True)
    fired_at = models.DateTimeField()
    missed_count = models.PositiveIntegerField(default=0)
    summary = models.CharField(max_length=2048, blank=True, default="")

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_schedule_fire"

    def get_name(self) -> str:
        if self.name:
            return self.name
        if self.scheduled_for:
            return f"Fire {self.scheduled_for.isoformat()}"
        return "Fire"

    def __str__(self) -> str:
        return self.get_name()

    @property
    def status_display(self) -> str:
        """Title-case human label for `status`."""
        return self.get_status_display()


class RunConfigurationConfigurability(models.TextChoices):
    """`RunConfiguration.configurability` (req-tap-cares-runconfig-model)."""

    CONFIGURABLE = "configurable", "Configurable"
    NOT_CONFIGURABLE = "not_configurable", "Not configurable"


class RunConfiguration(BaseModel):
    """What a collector, an emitter or an action is to do on a run: one generic, history-tracked node.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-model@40a3626605bd/4f533264d687 (derivation) — the one generic configuration
        node every collector and emitter runs through.

    User-creatable on the `Schedule` precedent: every write path (the CRUD API, the editor, boot,
    GRIFT) is held to the same rules by the pre-commit consistency check in
    `tap_cares.run_configuration_consistency`, which needs the post-batch graph (the
    `CONFIGURES` edge lands in the same batch as a new configuration). `schema_id` and
    `schema_version` are stamped by that check from the component's declaration, never taken
    from a caller. The arming fields are written only by `arm_emitter`
    (req-tap-cares-runconfig-emitter-arming) and are not in the CRUD schema.

    Spec: tap_cares/specs/spec-tap-cares-run-configuration.md
    """

    ENTITY_TYPE: ClassVar[str] = "run_configuration"
    ENTITY_NAME: ClassVar[str] = "Run Configuration"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "What a collector, an emitter or an action does on a run: its settings, validated against the "
        "component's declared schema, and the secret it uses."
    )
    # Version 2: CONFIGURES may also target an action (req-tap-cares-runconfig-action). No stored value changes.
    # 3: `import_workers` (req-tap-cares-collector-parallel rule 11). No stored value changes; the
    # step is the identity (model_links).
    # 4: CONFIGURES may also target a receiver (req-tap-cares-receiver-amendments).
    # 5: receivers became tap_api routes (ruling l1, tap#1766): the receiver limits, the desired state
    # and the activation binding are gone. A receiver's configuration is its route's settings and
    # nothing else (req-tap-api-route-switch-5).
    # 6: `reconcile_authority` and `reconcile_budget` (req-tap-cares-runconfig-reconcile): required on
    # a collector's configuration and refused on any other kind's. No stored value changes; the step
    # is the identity (model_links), and no migration sets either field.
    # 7: CONFIGURES may also target a workflow (req-tap-cares-workflow-node, Q500). No stored value changes.
    # 8: `stamp_dimensions` (req-tap-cares-runconfig-stamp-dimensions): optional on every kind that
    # writes GRIFT, refused when non-empty on any other. No stored value changes; the step is the
    # identity (model_links), and no migration sets the field.
    MODEL_VERSION: ClassVar[int] = 8
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = (
        "authored, not observed: a configuration is declared, and the declaration carries its id"
    )
    # No event time: a configuration is TAP's own statement of what to do; nothing in the world happened at its times.
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "run_configuration"}

    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {
            "nodes": [
                {"type": "collector"},
                {"type": "emitter"},
                {"type": "action"},
                {"type": "receiver"},
                {"type": "workflow"},
            ],
            "edges": [{"type": "CONFIGURES"}],
        },
    ]
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "schedule"}], "edges": [{"type": "SCHEDULED_TARGET"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "configurability": {"type": "string", "enum": [c.value for c in RunConfigurationConfigurability]},
        "settings": {"type": "object"},
        "secret_ref": {"type": "string"},
        "seeded_by": {"type": "string"},
        "max_concurrent_runs": {"type": ["integer", "null"], "minimum": 1},
        "import_workers": {"type": ["integer", "null"], "minimum": 1},
        # The reconcile switch and budget of a collector's configuration. Null is "not stated":
        # the batch-close check refuses it on a collector's configuration and refuses a value on
        # any other kind's, where the kind is known (req-tap-cares-runconfig-reconcile-2, -8).
        "reconcile_authority": {"type": ["boolean", "null"]},
        "reconcile_budget": {"type": ["integer", "null"], "minimum": 0},
        # The dimension stamp: dimension name or id to a fixed value. Null or {} stamps nothing.
        # Its members are judged at batch close, where dimensions resolve and the component kind
        # is known (req-tap-cares-runconfig-stamp-dimensions-1, -9).
        # The shape only: the member check names the member and the field, which a schema refusal does not.
        "stamp_dimensions": {"type": ["object", "null"]},
        # The arming fields: in the schema so arm_emitter's patch is well-formed; validate() refuses
        # any change to them outside arming_write() (req-tap-cares-runconfig-emitter-arming-3).
        "send_authority": {"type": "boolean"},
        "armed_emitter_version": {"type": "string"},
        "armed_source_hash": {"type": "string"},
        "armed_history_id": {"type": ["integer", "null"]},
        "armed_version": {"type": ["integer", "null"]},
        "armed_secret_ref": {"type": "string"},
    }
    CREATE_REQUIRED: ClassVar[list[str]] = ["name", "configurability"]

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        "name": {"validation": "jsonschema", "schema": {"type": "string", "minLength": 1}},
        "description": {"validation": "jsonschema", "schema": {"type": "string"}},
        "configurability": {
            "validation": "jsonschema",
            "schema": {"type": "string", "enum": [c.value for c in RunConfigurationConfigurability]},
        },
        # The shape is the component's CONFIG_SCHEMA, checked at batch close where the component is known.
        "settings": {"validation": "jsonschema", "schema": {"type": "object"}},
        "secret_ref": {"validation": "jsonschema", "schema": {"type": "string"}},
        "seeded_by": {"validation": "jsonschema", "schema": {"type": "string"}},
        "max_concurrent_runs": {"validation": "jsonschema", "schema": {"type": ["integer", "null"], "minimum": 1}},
        "import_workers": {"validation": "jsonschema", "schema": {"type": ["integer", "null"], "minimum": 1}},
        "reconcile_authority": {"validation": "jsonschema", "schema": {"type": ["boolean", "null"]}},
        "reconcile_budget": {"validation": "jsonschema", "schema": {"type": ["integer", "null"], "minimum": 0}},
        "stamp_dimensions": {
            "validation": "jsonschema",
            "schema": {"type": ["object", "null"]},
        },
    }

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    configurability = models.CharField(max_length=32, choices=RunConfigurationConfigurability.choices)
    settings = models.JSONField(default=dict, blank=True)
    schema_id = models.CharField(max_length=512, blank=True, default="")
    schema_version = models.PositiveIntegerField(null=True, blank=True)
    secret_ref = models.CharField(max_length=512, blank=True, default="")
    # An open list of conventions (`plugin:<slug>`, `boot_profile:<name>`); set by the seed, never derived.
    seeded_by = models.CharField(max_length=255, blank=True, default="")
    max_concurrent_runs = models.PositiveIntegerField(null=True, blank=True)
    # How many worker processes `ctx.submit_grift_batches` imports a phase on; 1 imports in the
    # run's own process. No default: a component that declares PARALLEL_IMPORT cannot use the call
    # until a configuration says (req-tap-cares-collector-parallel rule 11). Each worker costs
    # about 300 MB resident and one database connection.
    import_workers = models.PositiveIntegerField(null=True, blank=True)
    # Reconcile (req-tap-cares-runconfig-reconcile). The configuration's switch, and the most
    # candidates one run hands to falsifiers. Both columns are nullable and carry no default,
    # because the fields exist only on a collector's configuration: there both are required, and
    # on an action's, an emitter's or a receiver's either is refused (the batch-close check, where
    # the component kind is known). Nothing fills either in.
    reconcile_authority = models.BooleanField(null=True, blank=True)
    reconcile_budget = models.PositiveIntegerField(null=True, blank=True)
    # The dimension stamp (req-tap-cares-runconfig-stamp-dimensions): dimension name or id to a fixed
    # value, set by core on every node and edge the configuration's runs write. Nullable with no
    # default: null, like {}, stamps nothing, and nothing fills it in.
    stamp_dimensions = models.JSONField(null=True, blank=True)

    # Emitter arming (req-tap-cares-runconfig-emitter-arming): written only by arm_emitter.
    send_authority = models.BooleanField(default=False)
    armed_emitter_version = models.CharField(max_length=255, blank=True, default="")
    armed_source_hash = models.CharField(max_length=128, blank=True, default="")
    armed_history_id = models.BigIntegerField(null=True, blank=True)
    armed_version = models.PositiveIntegerField(null=True, blank=True)
    armed_secret_ref = models.CharField(max_length=512, blank=True, default="")

    ARMING_FIELDS: ClassVar[tuple[str, ...]] = (
        "send_authority",
        "armed_emitter_version",
        "armed_source_hash",
        "armed_history_id",
        "armed_version",
        "armed_secret_ref",
    )

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_run_configuration"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.name

    def _stored(self) -> dict[str, Any] | None:
        """This row as the database holds it before the write, or None on a create."""
        if self.entity_id is None:
            return None
        cached = getattr(self, "_stored_row", _UNSET)
        if cached is _UNSET:
            cached = (
                type(self)
                .objects.filter(entity_id=self.entity_id)
                .values(
                    "settings",
                    "schema_id",
                    "schema_version",
                    *self._CONTENT_FIELDS,
                    *self.ARMING_FIELDS,
                )
                .first()
            )
            self._stored_row = cached
        return cast("dict[str, Any] | None", cached)

    def _settings_written(self) -> bool:
        stored = self._stored()
        return stored is None or stored["settings"] != self.settings

    #: The fields an operator's edit, a seed or a run's migration writes.
    _CONTENT_FIELDS: ClassVar[tuple[str, ...]] = (
        "name",
        "description",
        "configurability",
        "secret_ref",
        "seeded_by",
        "max_concurrent_runs",
        "import_workers",
        "reconcile_authority",
        "reconcile_budget",
    )

    def prepare_for_write(self) -> None:
        """Stamp `schema_id` / `schema_version` from the component's declaration (-validation-2).

        Whatever a caller sent for them is overwritten: on a write that sets the settings, the stamp
        is the schema they are validated against; on one that leaves them alone, the stored stamp
        stays (only a run writes a migrated revision, req-tap-cares-runconfig-schema-migration).
        """
        super().prepare_for_write()
        from tap_cares.run_configuration_consistency import component_of

        stored = self._stored()
        if self.configurability == RunConfigurationConfigurability.NOT_CONFIGURABLE:
            self.schema_id, self.schema_version = "", None
            return
        if not self._settings_written() and stored is not None:
            self.schema_id, self.schema_version = stored["schema_id"], stored["schema_version"]
            return
        component = component_of(self)
        declaration = component.declaration if component else None
        if declaration is not None and declaration.configurable:
            self.schema_id, self.schema_version = declaration.schema_id, declaration.schema_version
        else:
            # Unknown yet; validate() refuses, or the batch-close check reports the missing edge.
            self.schema_id, self.schema_version = "", None

    def validate(self) -> None:
        """Row-local rules, and the settings against the component; edge rules run at batch close."""
        from tap.registry import validate_scoped_token
        from tap_cares.run_configuration import validation_errors
        from tap_cares.run_configuration_consistency import component_of

        errors: dict[str, list[str]] = {}
        if self.configurability == RunConfigurationConfigurability.NOT_CONFIGURABLE and self.settings != {}:
            errors.setdefault("settings", []).append("a not_configurable configuration's settings are always {}")
        if self.secret_ref:
            scope, sep, key = self.secret_ref.rpartition(":")
            try:
                if not sep:
                    raise ValueError("must be scope:key")
                validate_scoped_token(scope, error_cls=ValueError, label="secret_ref scope")
                validate_scoped_token(key, error_cls=ValueError, label="secret_ref key")
            except ValueError as exc:
                errors.setdefault("secret_ref", []).append(f"secret_ref {self.secret_ref!r} is malformed: {exc}")

        # Arming fields are written only by arm_emitter (-validation-3, -emitter-arming-3).
        stored = self._stored()
        if not _arming_write_allowed(self.entity_id or getattr(self, "_pending_entity_id", None)):
            for name in self.ARMING_FIELDS:
                before = (
                    stored[name]
                    if stored is not None
                    else cast("models.Field[Any, Any]", RunConfiguration._meta.get_field(name)).get_default()
                )
                if getattr(self, name) != before:
                    errors.setdefault(name, []).append(f"{name} is written only by arm_emitter")

        component = component_of(self)
        declaration = component.declaration if component else None
        if component is not None and declaration is None:
            errors.setdefault("__all__", []).append(component.problem)
        if declaration is not None:
            if self.configurability != declaration.configurability:
                errors.setdefault("configurability", []).append(
                    f"{component.registry_key} declares {declaration.configurability}"  # type: ignore[union-attr]
                )
            elif declaration.configurable and self._settings_written():
                for path, message in validation_errors(declaration, self.settings):
                    errors.setdefault(f"settings.{path}" if path else "settings", []).append(message)
            if self.max_concurrent_runs is not None and not declaration.overlap_within_configuration:
                errors.setdefault("max_concurrent_runs", []).append(
                    "a cap is allowed only where the component declares OVERLAP_WITHIN_CONFIGURATION = True"
                )
            if self.import_workers is not None:
                # Only a collection run is counted against the instance's import workers and judged
                # again at its start (req-tap-cares-collector-parallel rule 20). Each other kind is
                # refused by name until its runs are counted; nothing is admitted on silence. The
                # kind is said before the component's own declaration is asked about, so an emitter
                # or an action is never told that declaring PARALLEL_IMPORT would be enough.
                kind = component.entity_type  # type: ignore[union-attr]
                if kind == "emitter":
                    errors.setdefault("import_workers", []).append(
                        "an emitter's run cannot hold import workers yet: only collection runs are counted "
                        "against the instance's import workers"
                    )
                elif kind == "action":
                    errors.setdefault("import_workers", []).append(
                        "an action's run cannot hold import workers yet: only collection runs are counted "
                        "against the instance's import workers"
                    )
                elif not declaration.parallel_import:
                    errors.setdefault("import_workers", []).append(
                        "import workers are allowed only where the component declares PARALLEL_IMPORT = True"
                    )
                elif kind != "collector":
                    errors.setdefault("import_workers", []).append(
                        f"import workers are counted for collection runs only, and this configures a {kind or 'thing of no kind'}"
                    )
            if self.secret_ref and "secret_ref" not in errors:
                from tap_cares.run_configuration import secret_scope_problem

                # The scope first: an envelope outside it is refused before it is looked up (-credential-7).
                problem = secret_scope_problem(
                    component.registry_key, self.secret_ref, declaration  # type: ignore[union-attr]
                ) or _secret_ref_problem(self.secret_ref, declaration.secret_kinds)
                if problem:
                    errors.setdefault("secret_ref", []).append(problem)
        if errors:
            raise ValidationError(errors)


_UNSET: Any = object()


def _secret_ref_problem(secret_ref: str, secret_kinds: Any) -> str:
    """Why `secret_ref` may not be saved on a configuration of a component declaring `secret_kinds`.

    req-tap-cares-runconfig-credential-1: a component that declares no kind takes no secret_ref; a
    ref to a loaded envelope of an undeclared kind is refused. An envelope not loaded here is not
    refused at save: secrets are provisioned off-grid, and the run checks it again at start.
    """
    if not secret_kinds:
        return "the component declares no SECRET_KINDS, so its configurations name no secret_ref"
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret

    scope, key = secret_ref.split(":", 1)
    try:
        secret = resolve_secret(SecretRef(scope=scope, key=key))
    except Exception:
        return ""  # not loaded here: checked again at run start (-credential-2)
    if secret.kind not in secret_kinds:
        return (
            f"envelope {secret_ref} is of kind {secret.kind!r}; the component declares "
            f"{', '.join(sorted(secret_kinds))} (req-tap-cares-runconfig-credential-1)"
        )
    return ""


def _arming_write_allowed(config_id: Any) -> bool:
    """True only inside `arming_write(config_id)`, for that one configuration: arm_emitter's scope."""
    scoped = _ARMING_WRITE.get()
    return scoped is not None and config_id is not None and str(scoped) == str(config_id)


_ARMING_WRITE: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar("tap_cares_arming_write", default=None)


@contextlib.contextmanager
def arming_write(config_id: uuid.UUID) -> Iterator[None]:
    """Open one configuration's arming fields to the writes in this scope (req-tap-cares-runconfig-emitter-arming-3).

    The one writer is `arm_emitter` (P4, tap#1357), which opens this around its own audit batch
    after authorizing `cares.arm_emitters`. Nothing else may: the configuration service and every
    seed import write with it closed, so an arming field they change is refused per field. The
    scope names the configuration being armed, and every other configuration's writes in it are
    authorized as usual, so it cannot be borrowed to write another one (PR# 1401 - tap review).
    """
    token = _ARMING_WRITE.set(config_id)
    try:
        yield
    finally:
        _ARMING_WRITE.reset(token)


class WorkflowJob(BaseModel, RunMixin, ParentLinkMixin):
    """The record of one workflow run (req-tap-cares-workflow-kind, spec-tap-cares-workflow).

    A run type since PR 5a: it carries RunMixin, so the mop-up sweep enrols it, and its owner branch is
    run_lifecycle._as_owner with the workflow program actor. Created only by `run_workflow`
    (tap_cares/services/workflow.py), the one start of a workflow run.
    Spec: tap_cares/specs/spec-tap-cares-workflow.md.
    """

    ENTITY_TYPE: ClassVar[str] = "workflow_job"
    # Version 2: the run convention (RunMixin) joins the record (PR 5a). Its apply_version migration is 0027.
    # 3: the parent link (PR 5b). 4: the run's configuration record, its idempotency key, its refusal and its
    # request provenance, as an action run has them (the start call, Q498). No stored row exists to change.
    MODEL_VERSION: ClassVar[int] = 4
    SELF_OWNING: ClassVar[bool] = True
    ENTITY_NAME: ClassVar[str] = "Workflow Job"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "The record of one workflow run: the configuration it ran with, the workflow version and plugin build, "
        "and how it ended."
    )
    NATURAL_KEY: ClassVar[Keyless] = KEYLESS
    NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"tap.cares": "workflow_job"}
    INTERNAL_ONLY: ClassVar[bool] = True

    HAS_DEADLINE: ClassVar[bool] = True

    # What started a scheduled run is an inbound edge from its fire, as for an action job.
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {"nodes": [{"type": "schedule_fire"}], "edges": [{"type": "TRIGGERED_WORKFLOW"}]},
    ]

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_CRUD_SCHEMA,
        **PARENT_LINK_CRUD_SCHEMA,
        "workflow_version": {"type": ["integer", "null"], "minimum": 1},
        "plugin_slug": {"type": "string", "maxLength": 255},
        "plugin_release": {"type": "string", "maxLength": 64},
        "plugin_commit": {"type": "string", "maxLength": 64},
        "source_hash": {"type": "string", "maxLength": 64},
        "requested_by": {"type": ["integer", "null"], "minimum": 1},
        "deadline_at": {"type": ["string", "null"], "format": "date-time"},
        "enqueued_at": {"type": ["string", "null"], "format": "date-time"},
        "task_started_at": {"type": ["string", "null"], "format": "date-time"},
        "run_configuration_id": {"type": ["string", "null"], "format": "uuid"},
        "run_configuration_history_id": {"type": ["integer", "null"], "minimum": 1},
        "run_configuration_version": {"type": ["integer", "null"], "minimum": 1},
        "idempotency_key": {"type": "string", "maxLength": 255},
        "refusal_reason": {"type": "string", "enum": ["", "overlap_refused"]},
        "blocked_by_job_id": {"type": ["string", "null"], "format": "uuid"},
        "request_provenance": {"type": "object"},
        "task_result_id": {"type": "string", "maxLength": 128},
    }

    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, dict[str, Any]]] = {
        **RUN_FIELD_VALIDATION_SCHEMA,
        **PARENT_LINK_VALIDATION_SCHEMA,
    }

    # The reverse accessor on Entity. The base link's default name is the lowercased class name, which
    # github_core's own WorkflowJob also takes: the Entity.workflowjob clash fails the system check on any
    # install that has both (fields.E304/E305). Explicit, so this model's name is its own. The name is
    # checked against every recorded plugin model name in tap_grid/tests/test_reverse_names.py.
    entity = models.OneToOneField(
        Entity,
        on_delete=models.CASCADE,
        related_name="cares_workflow_job",
    )

    workflow_version = models.PositiveIntegerField(null=True, blank=True)
    plugin_slug = models.CharField(max_length=255, blank=True, default="")
    plugin_release = models.CharField(max_length=64, blank=True, default="")
    plugin_commit = models.CharField(max_length=64, blank=True, default="")
    source_hash = models.CharField(max_length=64, blank=True, default="")
    requested_by = models.BigIntegerField(null=True, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    enqueued_at = models.DateTimeField(null=True, blank=True)
    task_started_at = models.DateTimeField(null=True, blank=True)
    # The run record: plain ids, as on ActionJob. The configuration is what ties a run to its workflow while
    # HAS_WORKFLOW_JOB is deferred: the configuration's CONFIGURES edge names the Workflow node.
    run_configuration_id = models.UUIDField(null=True, blank=True, db_index=True)
    run_configuration_history_id = models.BigIntegerField(null=True, blank=True)
    run_configuration_version = models.PositiveIntegerField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=255, blank=True, default="")
    refusal_reason = models.CharField(max_length=32, blank=True, default="", db_index=True)
    blocked_by_job_id = models.UUIDField(null=True, blank=True)
    # The credential provenance of the request that started the run, as on ActionJob (Q13c); {} for none.
    request_provenance = models.JSONField(default=dict, db_default={}, blank=True)
    task_result_id = models.CharField(max_length=128, blank=True, default="", db_index=True)

    class Meta(BaseModel.Meta):
        db_table = "tap_cares_workflow_job"
        constraints = [
            # One run per request: a key is unique within its configuration, as for the other run kinds
            # (req-tap-cares-workflow-entry-5). Two starts at once with one key cannot both commit.
            models.UniqueConstraint(
                fields=["run_configuration_id", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="workflow_job_idempotency_per_configuration",
            )
        ]

    def get_name(self) -> str:
        return f"Workflow job {self.entity_id}"

    def __str__(self) -> str:
        return self.get_name()
