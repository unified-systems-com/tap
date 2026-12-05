"""What the run-configuration pages read: status, runs, revisions, validity and the limit (the rules).

req-tap-cares-runconfig-web-1, -3, -5, req-tap-cares-runconfig-schema-migration-7
(tap_cares/specs/spec-tap-cares-run-configuration.md). CARES owns these rules; the pages that show
them (the Administrivia plugin) call these functions and reimplement none of them. Each takes a
configuration, or an iterable or queryset of them, and returns rows, so a Search runner can wrap
them unchanged. None of them writes, and none caps or pages what it reads: paging is the caller's.

- `run_status`: per configuration, the last successful run, the last run's status and the current
  failure streak (-web-5). Only full runs count: a self-test-only job is a readiness probe, not a
  run of the configuration's work (owner ruling 2026-11-29, cares-config Q28a). A start refused at
  a limit (`overlap_refused`) or for import workers (`import_workers_refused`) never ran, so it
  is not the last run, does not add to the streak and does not reset it (owner ruling 2026-11-27).
  Runs are ordered by `enqueued_at`, then entity id (owner ruling 2026-11-29, cares-config Q28c):
  a success is a run that concluded `complete`, and the streak is the number of runs enqueued after
  the last success that closed failed or abandoned or concluded partial or failed (owner ruling
  2026-12-01, Q112d), whenever each finished;
  a run still in flight neither adds to it nor resets it (Q28d).
- `runs_of_configuration` / `configuration_revisions`: the runs that used a configuration, each with
  the revision it pinned, and the configuration's history rows (-web-1).
- `configuration_state(s)`: valid, contradictory, awaiting migration, newer than the code (-web-1,
  -schema-migration). The settings are migrated in memory before they are judged, and nothing is
  written (-schema-migration-7); only a run writes a migrated revision.
- `admission_blocker`: whether a start would be refused at a limit now, naming the blocking run
  (-web-3, -concurrency-8). It is the same judgement admission makes, read without its locks, so it
  is advisory: the kickoff judges again under the locks and records any refusal.

The secret reference is shown as a reference only; nothing here reads an envelope's contents.
The gated entry points a page calls are in `tap_cares.services.run_configuration_status`; this module
is the rules they share, importable by a Search runner that sits behind its own gate.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from django.db.models import Count, F, IntegerField, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce

from tap_cares.models import (
    ActionJob,
    ActionRunMode,
    CollectionJob,
    CollectionJobRunMode,
    EmissionJob,
    EmissionRunMode,
    RunConfiguration,
    RunConfigurationConfigurability,
)
from tap_cares.run_record import AdmissionRefusal
from tap_cares.runs import RunConclusion, RunStatus

COLLECTOR = "collector"
EMITTER = "emitter"
ACTION = "action"

# A success is a run that finished its code and concluded `complete`; a run that concluded `partial`
# or `failed`, or closed `failed` or `abandoned`, is not one, and counts toward the streak
# (req-tap-cares-run-conclusion-9: `status = complete` never means "did what it was asked").
_SUCCESS = Q(status=RunStatus.COMPLETE.value, conclusion=RunConclusion.COMPLETE.value)
_NOT_SUCCESS = Q(status__in=(RunStatus.FAILED.value, RunStatus.ABANDONED.value)) | (
    Q(status=RunStatus.COMPLETE.value) & ~Q(conclusion=RunConclusion.COMPLETE.value)
)

# Per kind: the job model, the success filter, the not-a-success filter, the self-test-only mode.
_KINDS: dict[str, tuple[type[Any], Q, Q, str]] = {
    COLLECTOR: (CollectionJob, _SUCCESS, _NOT_SUCCESS, CollectionJobRunMode.SELF_TEST_ONLY.value),
    EMITTER: (EmissionJob, _SUCCESS, _NOT_SUCCESS, EmissionRunMode.SELF_TEST_ONLY.value),
    ACTION: (ActionJob, _SUCCESS, _NOT_SUCCESS, ActionRunMode.SELF_TEST_ONLY.value),
}


@dataclass(frozen=True, slots=True)
class RunStatusSummary:
    """One configuration's run status (req-tap-cares-runconfig-web-5).

    `last_run_status` is the job's stored status, one of the run states running / complete /
    failed / abandoned for both kinds (req-tap-cares-run-collection-job); `last_run_conclusion` and
    `last_run_conclusion_reason` are that same run's conclusion (complete / partial / failed) and
    reason code, empty while it runs (req-tap-cares-run-conclusion), so a reader can tell a partial
    run from a complete one without reading the job again. `component_kind` says
    which kind ran. Every field but the id, the kind and the streak is None until a run of that kind exists.
    Runs are ordered by `enqueued_at`, then entity id (owner ruling 2026-11-29, cares-config Q28c);
    `last_success_at` is the `finished_at` of the latest-enqueued successful run.
    """

    configuration_id: uuid.UUID
    component_kind: str
    last_success_at: datetime | None
    last_success_job_id: uuid.UUID | None
    last_run_job_id: uuid.UUID | None
    last_run_status: str | None
    last_run_conclusion: str | None
    last_run_conclusion_reason: str | None
    last_run_enqueued_at: datetime | None
    failure_streak: int


@dataclass(frozen=True, slots=True)
class ConfigurationState:
    """Whether a configuration can run as it stands, and why not (req-tap-cares-runconfig-web-1).

    - `contradictory`: its `configurability` is not what its component now declares
      (req-tap-cares-runconfig-mode-switch-2).
    - `awaits_migration`: stored at an older schema version than the code's; the next run migrates
      it. `settings` holds the migrated settings when the steps succeed.
    - `newer_than_code`: stored at a schema version above the code's (-schema-migration-4).
    - `component_unavailable`: no single live component, or its class is not registered in this
      process, so its declaration cannot be read; the configuration cannot be judged and is not valid.
    - `valid`: it would pass core's configuration check at run start, the envelope apart (an envelope
      is checked at run start, where secrets are loaded, req-tap-cares-runconfig-credential-2).
    - `problems`: `(field, message)` for each reason it is not valid; the field is dotted
      (`settings.scope.regions`), `""` for the configuration as a whole.
    """

    configuration_id: uuid.UUID
    component_registry_key: str
    component_kind: str
    configurability: str
    not_configurable: bool
    valid: bool
    contradictory: bool
    awaits_migration: bool
    newer_than_code: bool
    component_unavailable: bool
    problems: tuple[tuple[str, str], ...]
    stored_schema_version: int | None
    current_schema_version: int | None
    settings: dict[str, Any]
    secret_ref: str
    seeded_by: str


def _ids(configurations: Iterable[RunConfiguration] | QuerySet[RunConfiguration]) -> list[uuid.UUID]:
    if isinstance(configurations, QuerySet):
        return list(configurations.values_list("entity_id", flat=True))
    return [c.entity_id for c in configurations]


def _kinds_of(config_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Each configuration's component kind, from its one live CONFIGURES edge."""
    from tap_grid.models import Edge

    rows = Edge.objects.filter(  # type: ignore[misc]  # django-stubs types the manager as the history one
        from_entity_id__in=config_ids, edge_type="CONFIGURES", entity__deleted_at__isnull=True
    ).values_list("from_entity_id", "to_entity__entity_type")
    return dict(rows)


def _admitted_runs(kind: str) -> Any:
    """Jobs of `kind` that ran: admitted (not refused at a limit) full runs."""
    model, _, _, self_test_only = _KINDS[kind]
    return model.objects.filter(refusal_reason="").exclude(run_mode=self_test_only)


def _status_for_kind(kind: str, config_ids: list[uuid.UUID]) -> dict[uuid.UUID, RunStatusSummary]:
    _, success, failure, _ = _KINDS[kind]
    own = OuterRef("entity_id")

    def latest(qs: Any, field: str, ordering: tuple[str, ...]) -> Subquery:
        return Subquery(qs.filter(run_configuration_id=own).order_by(*ordering).values(field)[:1])

    def count(qs: Any) -> Any:
        counted = (
            qs.filter(run_configuration_id=own)
            .order_by()
            .values("run_configuration_id")
            .annotate(n=Count("pk"))
            .values("n")
        )
        return Coalesce(Subquery(counted, output_field=IntegerField()), Value(0))

    runs = _admitted_runs(kind)
    successes = runs.filter(success)
    failures = runs.filter(failure)
    # One order for all three (owner ruling 2026-11-29, cares-config Q28c): enqueued_at, then entity id.
    by_start = ("-enqueued_at", "-entity_id")
    after_success = Q(enqueued_at__gt=OuterRef("success_enqueued")) | Q(
        enqueued_at=OuterRef("success_enqueued"), entity_id__gt=OuterRef("success_id")
    )
    rows = (
        RunConfiguration.all_objects.filter(entity_id__in=config_ids)
        .annotate(
            success_id=latest(successes, "entity_id", by_start),
            success_enqueued=latest(successes, "enqueued_at", by_start),
            success_at=latest(successes, "finished_at", by_start),
        )
        .annotate(
            streak_after=count(failures.filter(after_success)),
            streak_all=count(failures),
        )
        .values("entity_id", "success_id", "success_at", "streak_after", "streak_all")
    )
    last = (
        RunConfiguration.all_objects.filter(entity_id__in=config_ids)
        .annotate(
            run_id=latest(runs, "entity_id", by_start),
            run_status=latest(runs, "status", by_start),
            run_conclusion=latest(runs, "conclusion", by_start),
            run_conclusion_reason=latest(runs, "conclusion_reason", by_start),
            run_enqueued=latest(runs, "enqueued_at", by_start),
        )
        .values("entity_id", "run_id", "run_status", "run_conclusion", "run_conclusion_reason", "run_enqueued")
    )
    last_by_id = {row["entity_id"]: row for row in last}
    out: dict[uuid.UUID, RunStatusSummary] = {}
    for row in rows:
        lr = last_by_id[row["entity_id"]]
        out[row["entity_id"]] = RunStatusSummary(
            configuration_id=row["entity_id"],
            component_kind=kind,
            last_success_at=row["success_at"],
            last_success_job_id=row["success_id"],
            last_run_job_id=lr["run_id"],
            last_run_status=lr["run_status"],
            last_run_conclusion=lr["run_conclusion"],
            last_run_conclusion_reason=lr["run_conclusion_reason"],
            last_run_enqueued_at=lr["run_enqueued"],
            failure_streak=int(row["streak_after"] if row["success_id"] is not None else row["streak_all"]),
        )
    return out


def run_status_of(
    configurations: Iterable[RunConfiguration] | QuerySet[RunConfiguration],
) -> dict[uuid.UUID, RunStatusSummary]:
    """Last success, last run status and failure streak per configuration (req-tap-cares-runconfig-web-5).

    TAP-IMPLEMENTS: req-tap-cares-runconfig-web@9b3528444d58/b321719edb14 (derivation) — the one place the list's run status and failure
        streak are derived.

    Keyed by configuration id. A configuration with no live CONFIGURES edge has no kind and is left
    out; its state (`judge_state`) says why. One whose edge ends at a type that is no component kind
    is refused: it is never read as another kind's.
    """
    config_ids = _ids(configurations)
    kinds = _kinds_of(config_ids)
    unknown = sorted({kind for kind in kinds.values() if kind not in (COLLECTOR, EMITTER, ACTION)})
    if unknown:
        raise ValueError(
            f"a run configuration CONFIGURES a {', '.join(unknown)}, which is not a collector, an emitter or "
            "an action; its run status cannot be read"
        )
    out: dict[uuid.UUID, RunStatusSummary] = {}
    for kind in (COLLECTOR, EMITTER, ACTION):
        wanted = [i for i in config_ids if kinds.get(i) == kind]
        if wanted:
            out.update(_status_for_kind(kind, wanted))
    return out


def runs_of(configuration: RunConfiguration) -> QuerySet[Any]:
    """Every job of `configuration`, newest first, refusals included (req-tap-cares-runconfig-web-1).

    A `CollectionJob`, `EmissionJob` or `ActionJob` queryset by the component's kind. Each row's
    `run_configuration_history_id` and `run_configuration_version` are the revision the run used;
    both are null on a start refused at a limit, which never bound one. Unpaged: the caller pages.
    """
    kind = _kinds_of([configuration.entity_id]).get(configuration.entity_id)
    if kind is None:
        # A configuration whose edge is gone may still have jobs of any kind: the kind is the one
        # whose job model holds a job of it. With no job anywhere there is no kind to tell and
        # nothing to list, so the answer is an empty set (of collection jobs, the first model read).
        for candidate in (COLLECTOR, EMITTER, ACTION):
            if _KINDS[candidate][0].objects.filter(run_configuration_id=configuration.entity_id).exists():
                kind = candidate
                break
        else:
            return cast("QuerySet[Any]", CollectionJob.objects.none())
    if kind not in _KINDS:
        raise ValueError(
            f"run configuration {configuration.entity_id} CONFIGURES a {kind}, which is not a collector, an "
            "emitter or an action; its runs cannot be listed"
        )
    model = _KINDS[kind][0]
    return cast(
        "QuerySet[Any]",
        model.objects.filter(run_configuration_id=configuration.entity_id).order_by(
            F("enqueued_at").desc(nulls_last=True), "-entity_id"
        ),
    )


def revisions_of(configuration: RunConfiguration) -> QuerySet[Any]:
    """The configuration's history rows, oldest first, by `history_id` (req-tap-cares-runconfig-model-3).

    A run's revision is the row whose `history_id` equals the job's `run_configuration_history_id`.
    """
    return cast(
        "QuerySet[Any]",
        RunConfiguration.history.model.objects.filter(entity_id=configuration.entity_id).order_by("history_id"),
    )


def state_of(configuration: RunConfiguration) -> ConfigurationState:
    """Whether `configuration` is valid, contradictory or awaits migration; writes nothing.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-schema-migration@6978ffd057ce/f757889214aa (derivation) — the list and the page judge a
        configuration on its settings migrated in memory, never written.
    """
    from tap_cares.run_configuration import (
        SettingsInvalidError,
        migrate_settings,
        secret_scope_problem,
        validation_errors,
    )
    from tap_cares.run_configuration_consistency import component_of

    component = component_of(configuration)
    declaration = component.declaration if component is not None else None
    stored = dict(configuration.settings or {})
    problems: list[tuple[str, str]] = []
    contradictory = awaits = newer = False
    settings = stored
    current: int | None = None
    if component is None:
        problems.append(("", "it configures no single live collector, emitter or action"))
    elif declaration is None:
        problems.append(("", component.problem))
    else:
        current = declaration.schema_version
        if configuration.configurability != declaration.configurability:
            contradictory = True
            problems.append(
                (
                    "configurability",
                    f"it is {configuration.configurability} but {component.registry_key} declares "
                    f"{declaration.configurability} (req-tap-cares-runconfig-mode-switch-2)",
                )
            )
        elif declaration.configurable:
            stored_version = configuration.schema_version or 0
            if stored_version > (current or 0):
                newer = True
                problems.append(
                    (
                        "",
                        f"its settings are at schema version {stored_version}, newer than the code's {current} "
                        "(req-tap-cares-runconfig-schema-migration-4)",
                    )
                )
            elif stored_version < (current or 0):
                awaits = True
                try:
                    settings = migrate_settings(declaration, stored, stored_version)
                except SettingsInvalidError as exc:
                    problems.append(("", f"it cannot be migrated from schema version {stored_version}: {exc}"))
                    problems.extend((f"settings.{p}" if p else "settings", m) for p, m in exc.errors)
            else:
                problems.extend(
                    (f"settings.{p}" if p else "settings", m) for p, m in validation_errors(declaration, stored)
                )
        else:
            problems.extend(
                (f"settings.{p}" if p else "settings", m) for p, m in validation_errors(declaration, stored)
            )
        # An envelope outside the component's scopes makes it invalid (req-tap-cares-runconfig-credential-9).
        out_of_scope = secret_scope_problem(component.registry_key, configuration.secret_ref or "", declaration)
        if out_of_scope:
            problems.append(("secret_ref", out_of_scope))
    return ConfigurationState(
        configuration_id=configuration.entity_id,
        component_registry_key=component.registry_key if component is not None else "",
        component_kind=component.entity_type if component is not None else "",
        configurability=configuration.configurability,
        not_configurable=configuration.configurability == RunConfigurationConfigurability.NOT_CONFIGURABLE,
        valid=not problems,
        contradictory=contradictory,
        awaits_migration=awaits,
        newer_than_code=newer,
        component_unavailable=declaration is None,
        problems=tuple(problems),
        stored_schema_version=configuration.schema_version,
        current_schema_version=current,
        settings=settings,
        secret_ref=configuration.secret_ref or "",
        seeded_by=configuration.seeded_by or "",
    )


def blocker_of(configuration: RunConfiguration) -> AdmissionRefusal | None:
    """The run a start of `configuration` would be refused behind now, or None (req-tap-cares-runconfig-web-3).

    Advisory and lock-free: the same judgement `run_collection` and `run_emission` make under their
    admission locks (`tap_cares.run_record.judge_admission`), read as the rows stand.

    An action has no admission yet (`run_action` is not built), so nothing can start one and no
    `ActionJob` can occupy a slot. While that holds the answer for an action is None, read from the
    `ActionJob` rows themselves; the moment a running `ActionJob` of the action exists, this refuses
    to judge rather than apply a collector's or an emitter's rule to it.
    """
    from tap_cares.models import Action, Collector, Emitter
    from tap_cares.run_configuration_consistency import component_of
    from tap_cares.run_record import (
        RunConfigurationSelectionError,
        configurations_of,
        judge_admission,
        occupying_statuses,
    )

    component = component_of(configuration)
    if component is None:
        raise RunConfigurationSelectionError(
            f"run configuration {configuration.entity_id} configures no single live collector, emitter or action"
        )
    if component.entity_type == COLLECTOR:
        return judge_admission(Collector.objects.get(entity_id=component.entity_id), configuration)
    if component.entity_type == EMITTER:
        return judge_admission(Emitter.objects.get(entity_id=component.entity_id), configuration)
    if component.entity_type == ACTION:
        action = Action.objects.get(entity_id=component.entity_id)
        siblings = [c.entity_id for c in configurations_of(action)]
        occupied = ActionJob.objects.filter(
            run_configuration_id__in=siblings, status__in=occupying_statuses()
        ).exists()
        if occupied:
            raise NotImplementedError(
                f"{component.registry_key} has a running ActionJob, and admission for actions is not built; "
                "whether a start would be refused cannot be judged here (req-tap-cares-runconfig-action)"
            )
        return None
    raise ValueError(
        f"run configuration {configuration.entity_id} CONFIGURES a {component.entity_type}, which is not a "
        "collector, an emitter or an action"
    )


def resolve_schedule_target(schedule: Any) -> tuple[RunConfiguration | None, Any, str]:
    """The run configuration a schedule targets and the collector, emitter or action it configures, or why not.

    `(configuration, component, "")` when the schedule resolves; otherwise `(configuration or None,
    None, problem)`, the problem naming what is wrong. v0 requires exactly one SCHEDULED_TARGET edge
    (req-tap-cares-scheduler-edges-2); a removed or non-configuration target is never retargeted
    (req-tap-cares-runconfig-mode-switch-3). The scheduler raises the problem; a page shows it.
    """
    from tap_cares.models import Action, Collector, Emitter
    from tap_cares.run_configuration_consistency import component_of
    from tap_grid.models import Edge

    edges = list(Edge.objects.filter(from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET"))
    if not edges:
        # Its configuration was removed (which ends the edge): name what it targeted, never retarget.
        ended = (
            Edge.all_objects.filter(from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET")  # type: ignore[misc]
            .order_by("-entity__updated_at")
            .values_list("to_entity_id", flat=True)
            .first()
        )
        if ended is not None:
            return (
                None,
                None,
                f"Schedule {schedule.entity_id}'s run configuration {ended} was removed; a schedule is never "
                "retargeted by core, so retarget or retire it (req-tap-cares-runconfig-mode-switch-3)",
            )
        return None, None, f"Schedule {schedule.entity_id} has no SCHEDULED_TARGET edge"
    if len(edges) > 1:
        return (
            None,
            None,
            f"Schedule {schedule.entity_id} has {len(edges)} SCHEDULED_TARGET edges; v0 requires exactly one",
        )
    target = edges[0].to_entity_id  # type: ignore[attr-defined]  # django-stubs sees the BaseModel manager
    config = cast("RunConfiguration | None", RunConfiguration.objects.filter(entity_id=target).first())
    if config is None:
        return (
            None,
            None,
            f"Schedule {schedule.entity_id} targets {target}, which is not a live run configuration; a schedule "
            "targets one run configuration and is never retargeted by core (req-tap-cares-runconfig-mode-switch-3)",
        )
    component = component_of(config)
    found: Any = None
    if component is not None:
        if component.entity_type == COLLECTOR:
            found = Collector.objects.filter(entity_id=component.entity_id).first()
        elif component.entity_type == EMITTER:
            found = Emitter.objects.filter(entity_id=component.entity_id).first()
        elif component.entity_type == ACTION:
            found = Action.objects.filter(entity_id=component.entity_id).first()
        else:
            raise ValueError(
                f"Schedule {schedule.entity_id}'s run configuration {target} CONFIGURES a {component.entity_type}, "
                "which is not a collector, an emitter or an action"
            )
    if found is None:
        return (
            config,
            None,
            f"Schedule {schedule.entity_id}'s run configuration {target} configures no collector, emitter or action "
            "(req-tap-cares-runconfig-mode-switch-3)",
        )
    return config, found, ""


@dataclass(frozen=True, slots=True)
class ConfigurationName:
    """Enough of a configuration, live or retired, to name it in a job table (req-tap-cares-runconfig-web-4)."""

    configuration_id: uuid.UUID
    name: str
    configurability: str
    deleted_at: datetime | None


def names_of(config_ids: Iterable[uuid.UUID | str]) -> dict[uuid.UUID, ConfigurationName]:
    """Each id's configuration, retired ones included, keyed by id; an id with no configuration is absent."""
    wanted = [uuid.UUID(str(i)) for i in config_ids]
    rows = RunConfiguration.all_objects.filter(entity_id__in=wanted).values_list(  # type: ignore[misc]
        "entity_id", "name", "configurability", "entity__deleted_at"
    )
    return {row[0]: ConfigurationName(*row) for row in rows}


def active_runs_of(schedule: Any) -> int:
    """How many runs this schedule triggered still occupy a slot (req-tap-cares-scheduler-concurrency-2).

    Walks Schedule -HAS_FIRED-> ScheduleFire -TRIGGERED_JOB-> CollectionJob (or -TRIGGERED_EMISSION->
    EmissionJob, or -TRIGGERED_ACTION-> ActionJob) and counts the runs that occupy capacity by the
    same occupancy predicates admission reads (req-tap-cares-runconfig-concurrency-6): a non-terminal
    collection job, and a running emission or one abandoned for its deadline whose task still runs
    (req-tap-cares-run-mopup-4). The scheduler's overlap check and the pages both read this one count.

    An action's runs are counted from `ActionJob` rows a `TRIGGERED_ACTION` edge reaches that are
    non-terminal and not a self-test. No scheduler path writes that edge yet, so the count is zero
    until `run_action` and its dispatch are built; that build owns the action's full occupancy
    predicate (a job abandoned for its deadline whose task still runs) and replaces this read.
    """
    from tap_cares.run_record import (
        SELF_TEST_ONLY,
        live_emission_jobs,
        occupying_collection_jobs,
        occupying_statuses,
    )
    from tap_grid.models import Edge

    fire_ids = Edge.objects.filter(  # type: ignore[misc]  # django-stubs types the manager as the history one
        from_entity_id=schedule.entity_id, edge_type="HAS_FIRED"
    ).values_list("to_entity_id", flat=True)
    ids = list(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id__in=list(fire_ids),
            edge_type__in=("TRIGGERED_JOB", "TRIGGERED_EMISSION", "TRIGGERED_ACTION"),
        ).values_list("to_entity_id", flat=True)
    )
    collections = occupying_collection_jobs().filter(entity_id__in=ids).count()
    emissions = live_emission_jobs().filter(entity_id__in=ids).count()
    actions = (
        ActionJob.objects.filter(entity_id__in=ids, status__in=occupying_statuses())  # type: ignore[misc]
        .exclude(run_mode=SELF_TEST_ONLY)
        .count()
    )
    return int(collections) + int(emissions) + int(actions)
