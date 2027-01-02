"""The version links of ``tap_cares``'s types (``req-grid-entity-model-version`` rules 9 to 17).

Read by ``tap_grid.version_links``. A step takes what one record asserts at version N and returns it
at N+1, and never imports a model.

The floor. Each chain starts at the version its type had at the compatibility floor
(``tap.compat_floor.COMPAT_FLOOR``, the 0.6.0 reset): ``oldest`` is that version, a record stated
below it is refused by name, and the links below it were deleted with the pre-reset migration chain
that applied them (rule 17). A type first declared after the floor is at 1 and needs no entry until
it moves.
"""

from __future__ import annotations

from typing import Any

from tap_grid.version_links import RecordRefused, Step, TypeLinks

# Version 4 of collection_job: the run convention's states replace the old ones
# (req-tap-cares-run-collection-job). READY folds into `running`.
_COLLECTION_JOB_STATES_4 = {"READY": "running", "RUNNING": "running", "SUCCESSFUL": "complete", "FAILED": "failed"}


def _collection_job_4(record: dict[str, Any]) -> dict[str, Any]:
    """collection_job 3 -> 4: the old status becomes its run state, and the two start times move.

    Version 3's ``started_at`` was the task's start; version 4 calls that ``task_started_at`` and
    gives ``started_at`` to RunMixin's kickoff, which version 3 recorded as ``enqueued_at`` (kickoff
    writes both). Each moves only where the record asserts its source, null included: a record that
    asserts no ``enqueued_at`` asserts no kickoff, and its old task start is not taken for one.
    Every other field carries over.
    """
    out = dict(record)
    if "status" in out:
        old = out["status"]
        if old not in _COLLECTION_JOB_STATES_4:
            raise RecordRefused(f"collection_job status {old!r} is not a version-3 state")
        out["status"] = _COLLECTION_JOB_STATES_4[old]
    if "started_at" in out:
        out["task_started_at"] = out.pop("started_at")
    if "enqueued_at" in out:
        out["started_at"] = out["enqueued_at"]
    return out


def _conclusion_from_status(out: dict[str, Any]) -> dict[str, Any]:
    """The run report's conclusion fields for a record stated before them (req-tap-cares-run-report).

    A run that closed `failed` or `abandoned` concludes `failed`, its reason the `failure_kind` it
    recorded (or `error`); one that closed `complete` concludes `complete`, which is what `complete`
    meant before the report existed (owner ruling 2026-12-01, Q112e). A `running` record has no
    conclusion. The report itself starts empty: nothing a record stated before it can fill it.
    """
    status = out.get("status")
    if status in ("failed", "abandoned"):
        out["conclusion"] = "failed"
        out["conclusion_reason"] = str(out.get("failure_kind") or "error")[:64]
    elif status == "complete":
        out["conclusion"] = "complete"
        out["conclusion_reason"] = ""
    return out


def _collection_job_5(record: dict[str, Any]) -> dict[str, Any]:
    """collection_job 4 -> 5: `summary` and `results` drop; the conclusion follows from the status."""
    out = {key: value for key, value in record.items() if key not in ("summary", "results")}
    return _conclusion_from_status(out)


def _emission_job_2(record: dict[str, Any]) -> dict[str, Any]:
    """emission_job 1 -> 2: the conclusion follows from the status."""
    return _conclusion_from_status(dict(record))


def _unchanged(record: dict[str, Any]) -> dict[str, Any]:
    """A step for a version that changes nothing a record asserts."""
    return record


_RUN_CONFIGURATION_5_DROPS = (
    "receiver_limits",
    "desired_state",
    "activated_receiver_version",
    "activated_source_hash",
    "activated_history_id",
    "activated_version",
    "activated_secret_ref",
    "activated_dependencies",
    "activated_dependencies_digest",
    "activated_tools_digest",
)


def _run_configuration_5(record: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in record.items() if k not in _RUN_CONFIGURATION_5_DROPS}


_RECEIVER_3_DROPS = (
    "receiver_registry",
    "protocol",
    "protocol_config",
    "authenticator",
    "role",
    "receiver_version",
    "actor_username",
    "observed_health",
    "health_reason",
    "health_checked_at",
    "pending_reload",
    "pending_changes",
    "last_self_test",
)


def _receiver_3(record: dict[str, Any]) -> dict[str, Any]:
    raise RecordRefused(
        "a receiver recorded before receivers became tap_api routes names no route; reload the grid, and boot's "
        "reconcile writes one node per switched route"
    )


_RECEPTION_JOB_2_DROPS = (
    "receiver_registry",
    "receiver_version",
    "source_hash",
    "plugin_slug",
    "plugin_release",
    "plugin_commit",
    "run_configuration_id",
    "run_configuration_history_id",
    "run_configuration_version",
    "principal_kind",
    "delegator",
    "external_principal",
)


def _reception_job_2(record: dict[str, Any]) -> dict[str, Any]:
    raise RecordRefused(
        "a reception recorded before receivers became tap_api routes names no credential kind; reload the grid"
    )


def _collector_3(record: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in record.items() if k != "reconcile_budget"}


LINKS: dict[str, TypeLinks] = {
    # 2: keyed on collector_registry, and the inbound CONFIGURES edge (req-tap-cares-collector-model-13,
    # req-tap-cares-runconfig-edge).
    # 3: `reconcile_budget` is dropped; a run's budget is its configuration's
    # (req-tap-cares-runconfig-reconcile-4). Nothing is carried over: a collector's old budget is
    # not a statement about any one configuration.
    "collector": TypeLinks({3: Step(_collector_3, drops=("reconcile_budget",))}, oldest=2),
    # 3: the run record's columns (req-tap-cares-collector-version-9); 2 was its event-time declaration.
    # 4: the run convention (req-tap-cares-run-collection-job): RunMixin's states and fields.
    "collection_job": TypeLinks(
        {
            # The start times are declared as derivations, not a rename: `started_at` is a field of
            # both versions, and a rename would take its source attribution away from the new one.
            4: Step(
                _collection_job_4,
                may_refuse="a record whose status is not one of READY, RUNNING, SUCCESSFUL or FAILED",
                derived={"task_started_at": "started_at", "started_at": "enqueued_at"},
            ),
            # 5: the run report (req-tap-cares-run-report): `summary` and `results` move into it.
            5: Step(
                _collection_job_5,
                drops=("summary", "results"),
                derived={"conclusion": "status", "conclusion_reason": "failure_kind"},
            ),
            # 6: `refusal_reason` may also say `import_workers_refused`
            # (req-tap-cares-collector-parallel rule 20). A vocabulary widened; no stored value
            # changes, so a version-5 record is already a version-6 record.
            6: Step(_unchanged),
            # 7: `request_provenance`, the credential provenance of the request that started the run
            # (owner ruling 2026-12-06, Q13c). A record stated below 7 names none, and nothing is
            # derived for it: the field defaults to {}, a run no credentialed request started.
            7: Step(_unchanged),
            # 8: `instance_kind`, `instance_name`, `instance_id` (owner ruling IR5). A record stated below 8
            # confirmed no instance, and nothing is derived for it: the fields stay null.
            8: Step(_unchanged),
            # 9: `parent_run_id` and `step_name`, the parent link a workflow step carries (PR 5b, the
            # start call; spec-tap-cares-workflow, "Parent Link"). A top-level run has no parent, so a
            # record stated below 9 names none and nothing is derived for it: both stay null or empty.
            9: Step(_unchanged),
        },
        oldest=3,
    ),
    # 2: the run report's conclusion and report fields on RunMixin (req-tap-cares-run-report).
    # 3: `request_provenance` (owner ruling 2026-12-06, Q13c), as collection_job 7.
    "emission_job": TypeLinks(
        {
            2: Step(_emission_job_2, derived={"conclusion": "status", "conclusion_reason": "failure_kind"}),
            3: Step(_unchanged),
            # 4: the confirmed instance (owner ruling IR5), as collection_job 8.
            4: Step(_unchanged),
            # 5: `parent_run_id` and `step_name` (PR 5b, the parent link): a record below 5 has no parent.
            5: Step(_unchanged),
        },
        oldest=1,
    ),
    # 3: a schedule targets one run configuration (req-tap-cares-runconfig-selection-1).
    "schedule": TypeLinks({}, oldest=3),
    # 2: the target is a run configuration (req-tap-cares-runconfig-selection-1).
    "SCHEDULED_TARGET": TypeLinks({}, oldest=2),
    # 3: a fire may also trigger an emission (TRIGGERED_EMISSION, req-tap-cares-v0-emitter-2).
    # 4: or an action run (TRIGGERED_ACTION, req-tap-cares-action-job). An edge rule widened; no
    # field of a fire changes, so a version-3 record is already a version-4 record.
    # 5: or a workflow run (TRIGGERED_WORKFLOW, req-tap-cares-workflow-schedule). An edge rule widened again.
    "schedule_fire": TypeLinks({4: Step(_unchanged), 5: Step(_unchanged)}, oldest=3),
    # 2: a configuration may also configure an action (req-tap-cares-runconfig-action). The CONFIGURES
    # rule widened; no field of a configuration changes.
    # 3: `import_workers` (req-tap-cares-collector-parallel rule 11). A record stated below 3 says
    # nothing about workers, and nothing is derived for it: the field stays unset, which declares none.
    # 4: CONFIGURES may also target a receiver, and a receiver's configuration carries
    # `receiver_limits`, `desired_state` and the activation binding (req-tap-cares-receiver-activation).
    # A record stated below 4 sets none of them, and nothing is derived: the fields stay unset, which
    # leaves a configuration inactive with no limits, as a receiver installs.
    # 5: receivers became tap_api routes (ruling l1, tap#1766): `receiver_limits`, `desired_state` and
    # the activation binding are dropped; nothing else of a configuration changes.
    # 6: `reconcile_authority` and `reconcile_budget` (req-tap-cares-runconfig-reconcile). A record
    # stated below 6 says nothing about either, and nothing is derived for it: both stay unsent, and
    # the write is then judged as any other is, so a collector's configuration that states neither
    # is refused on the field.
    # 8: `stamp_dimensions` (req-tap-cares-runconfig-stamp-dimensions). A record stated below 8 says
    # nothing about it, and nothing is derived: the field stays unsent, which stamps nothing.
    "run_configuration": TypeLinks(
        {
            2: Step(_unchanged),
            3: Step(_unchanged),
            4: Step(_unchanged),
            5: Step(_run_configuration_5, drops=_RUN_CONFIGURATION_5_DROPS),
            6: Step(_unchanged),
            # 7: CONFIGURES may also target a workflow (req-tap-cares-workflow-node, Q500). The edge rule
            # widened; no field of a configuration changes.
            7: Step(_unchanged),
            8: Step(_unchanged),
        },
        oldest=1,
    ),
    # 2: the observed health, `pending_reload` and `last_self_test` (req-tap-cares-receiver-activation).
    # A version-1 record has observed nothing, and nothing is derived for it: the fields stay unset.
    # 3: receivers became tap_api routes (ruling l1, tap#1766). The node is keyed by its route's app
    # label, which a stored receiver never named; every protocol, code and health field is dropped.
    # No value is backfilled (pre-users, owner note 2026-11-13): every stored receiver is refused, and a
    # grid holding one is reloaded, after which boot's reconcile writes one node per switched route.
    "receiver": TypeLinks(
        {
            2: Step(_unchanged),
            3: Step(
                _receiver_3,
                drops=_RECEIVER_3_DROPS,
                may_refuse="every record: a receiver before l1 names no route",
                key_refused="a receiver before l1 is keyed by a registry key, which names no route",
            ),
        },
        oldest=1,
    ),
    # 2: receivers became tap_api routes (ruling l1, tap#1766). A reception recorded before then was
    # judged by a receiver authenticator, not a tap_auth credential, so it names no credential kind and
    # none can be derived: every such record is refused, and a grid holding one is reloaded (pre-users).
    "reception_job": TypeLinks(
        {
            2: Step(
                _reception_job_2,
                drops=_RECEPTION_JOB_2_DROPS,
                may_refuse="every record: a reception before l1 names no credential kind",
            ),
        },
        oldest=1,
    ),
    # 2: `effects`, the list of announced effects (req-tap-cares-action-context-8). A record stated at
    # version 1 names no effect, and nothing is derived for it: the field stays unsent.
    # 3: `request_provenance` (owner ruling 2026-12-06, Q13c), as collection_job 7.
    # 4: `parent_run_id` and `step_name` (PR 5b, the parent link): a record below 4 has no parent.
    "action_job": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged), 4: Step(_unchanged)}, oldest=1),
    # 3: `parent_run_id` and `step_name` (PR 5b): a record below 3 has no parent.
    # 4: the run's configuration record, idempotency key, refusal and request provenance (the start call):
    # a record below 4 names none of them, and nothing is derived.
    # It also states the job's first inbound rule (TRIGGERED_WORKFLOW from its fire), where none was stated.
    "workflow_job": TypeLinks(
        {
            2: Step(_unchanged),
            3: Step(_unchanged),
            4: Step(
                _unchanged,
                tightens_edges=(
                    "version 4 states the job's inbound rule for the first time (TRIGGERED_WORKFLOW from a "
                    "schedule fire); no edge to a workflow job exists before it, since nothing created one"
                ),
            ),
        },
        oldest=1,
    ),
    # 2: the target may also be an action (req-tap-cares-runconfig-action). The endpoint rule widened
    # (no live edge is refused by it) and the edge carries no properties.
    # 3: the target may also be a receiver (req-tap-cares-receiver-amendments). The endpoint rule
    # widened and the edge carries no properties.
    # 4: the target may also be a workflow (req-tap-cares-workflow-node, Q500). The endpoint rule widened.
    "CONFIGURES": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged), 4: Step(_unchanged)}, oldest=1),
}
