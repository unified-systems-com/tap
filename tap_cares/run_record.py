"""Which configuration a run uses, the revision it reads at start, and the code that ran.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-selection,
-delivery, -traceability) and tap_cares/specs/spec-tap-cares-collector.md
(req-tap-cares-collector-version, Issue# 1307 - tap).

- `select_configuration` is `run_collection`'s choice (-selection-2): the one configuration of a
  component that has exactly one, the named one when it configures that component, and a refusal
  otherwise. Nothing is ever chosen silently between two.
- `take_snapshot` is the task body's run-start read (-delivery rules 1 to 5): under the
  configuration's row lock it reads the row, checks it against the component's current
  declaration, and pins the exact history row read. The lock is released when it returns, before
  any plugin code runs (-delivery-7).
- `code_identity` is what the task body records about the collector code it loaded
  (req-tap-cares-collector-version rules 1 to 4).
"""

from __future__ import annotations

import contextvars
import hashlib
import importlib
import importlib.metadata
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from tap_cares.run_configuration import validation_errors

if TYPE_CHECKING:
    from tap_cares.models import RunConfiguration


class RunConfigurationSelectionError(ValueError):
    """A run could not be given a configuration; refused before any write."""


class RunConfigurationRefusedAtStart(RuntimeError):
    """The configuration read at run start cannot be run as it stands."""


def registry_key_of(component: Any) -> str:
    """A collector's, an emitter's, an action's or a workflow's `scope:key`.

    Each kind is read from its own registry field; a thing that carries none of the four is not a
    component, and is refused rather than read as one (req-tap-cares-runconfig-action).
    """
    for registry_field in ("collector_registry", "emitter_registry", "action_registry", "workflow_registry"):
        if hasattr(component, registry_field):
            return str(getattr(component, registry_field) or "")
    raise TypeError(
        f"{type(component).__name__} is not a collector, an emitter, an action or a workflow: it has no registry key"
    )


def configurations_of(collector: Any) -> list[RunConfiguration]:
    """The live configurations whose live CONFIGURES edge points at `collector` (or an emitter)."""
    from tap_cares.models import RunConfiguration
    from tap_grid.models import Edge

    return cast(
        "list[RunConfiguration]",
        list(
            RunConfiguration.objects.filter(
                entity__deleted_at__isnull=True,
                entity_id__in=Edge.objects.filter(  # type: ignore[misc]  # django-stubs types the manager as the history one
                    to_entity_id=collector.entity_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
                ).values("from_entity_id"),
            ).order_by("entity_id")
        ),
    )


def select_configuration(
    collector: Any, run_configuration: RunConfiguration | uuid.UUID | str | None
) -> RunConfiguration:
    """The configuration this run uses (req-tap-cares-runconfig-selection-2); a collector's or an emitter's."""
    configured = configurations_of(collector)
    label = registry_key_of(collector)
    if run_configuration is None:
        if len(configured) == 1:
            return configured[0]
        if not configured:
            raise RunConfigurationSelectionError(
                f"{label} has no run configuration, so it cannot run; a configurable collector needs one "
                "created, a not-configurable one gets its own from its plugin's seed "
                "(req-tap-cares-runconfig-selection-2)"
            )
        raise RunConfigurationSelectionError(
            f"{label} has {len(configured)} run configurations; name the one to run "
            f"({', '.join(str(c.entity_id) for c in configured)}) (req-tap-cares-runconfig-selection-2)"
        )
    wanted = str(getattr(run_configuration, "entity_id", run_configuration))
    for config in configured:
        if str(config.entity_id) == wanted:
            return config
    raise RunConfigurationSelectionError(
        f"run configuration {wanted} does not configure {label}, or is retired (req-tap-cares-runconfig-selection-2)"
    )


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """One coherent read of a configuration at run start (req-tap-cares-runconfig-delivery)."""

    entity_id: uuid.UUID
    history_id: int
    version: int
    settings: dict[str, Any]
    secret_ref: str
    #: The configuration's declared import workers, or None when it declares none
    #: (req-tap-cares-collector-parallel rule 11).
    import_workers: int | None = None
    #: The configuration's dimension stamp at this revision, dimension id to value; empty when it
    #: stamps nothing (req-tap-cares-runconfig-stamp-dimensions).
    stamp_dimensions: dict[str, str] = field(default_factory=dict)


def take_snapshot(config_entity_id: uuid.UUID | str, collector: Any) -> RunSnapshot:
    """Lock, read, check and pin the configuration a run is about to use.

    Refuses (RunConfigurationRefusedAtStart) a configuration that is retired, no longer configures
    `collector`, contradicts the collector's current declaration (-mode-switch-2,
    -seed-guard-4), or whose settings do not validate or cannot be migrated. A configuration at an
    older schema version is migrated here and written as a new revision, under this lock, and the
    run pins that revision (req-tap-cares-runconfig-schema-migration-1, -5).
    """
    from django.db import transaction

    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_consistency import component_of
    from tap_grid.models import Entity

    config_id = uuid.UUID(str(config_entity_id))
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).filter(pk=config_id).first()
        if locked is None or locked.deleted_at is not None:
            raise RunConfigurationRefusedAtStart(f"run configuration {config_id} is retired or missing")
        config = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))
        component = component_of(config)
        if component is None or component.entity_id != collector.entity_id:
            raise RunConfigurationRefusedAtStart(
                f"run configuration {config_id} no longer configures {registry_key_of(collector)}"
            )
        declaration = component.declaration
        if declaration is None:
            raise RunConfigurationRefusedAtStart(
                f"{registry_key_of(collector)}'s run configuration cannot be checked: {component.problem}"
            )
        if config.configurability != declaration.configurability:
            raise RunConfigurationRefusedAtStart(
                f"run configuration {config_id} is {config.configurability} but {component.registry_key} "
                f"declares {declaration.configurability} (req-tap-cares-runconfig-mode-switch-2)"
            )
        settings: dict[str, Any] = dict(config.settings or {})
        if declaration.configurable:
            stored_version = config.schema_version or 0
            current_version = declaration.schema_version or 0
            if stored_version > current_version:
                raise RunConfigurationRefusedAtStart(
                    f"misconfigured: run configuration {config_id} is at schema version {stored_version}, newer than "
                    f"{component.registry_key}'s {current_version}; it is not rewritten "
                    "(req-tap-cares-runconfig-schema-migration-4)"
                )
            if stored_version < current_version:
                settings = _migrate_at_start(config, declaration, settings, stored_version, int(locked.version))
                locked.refresh_from_db()
            problems = validation_errors(declaration, settings)
            if problems:
                raise RunConfigurationRefusedAtStart(
                    f"run configuration {config_id}'s settings do not validate: "
                    + "; ".join(f"settings.{p}: {m}" if p else m for p, m in problems)
                )
        if config.secret_ref:
            from tap_cares.run_configuration import secret_scope_problem

            # Refused before the envelope is resolved (req-tap-cares-runconfig-credential-9).
            out_of_scope = secret_scope_problem(component.registry_key, config.secret_ref, declaration)
            if out_of_scope:
                raise RunConfigurationRefusedAtStart(f"misconfigured: run configuration {config_id}: {out_of_scope}")
            _check_envelope(config.secret_ref, declaration.secret_kinds, config_id)
        history = RunConfiguration.history.model.objects.filter(entity_id=config_id).order_by("-history_id")
        row = history.values_list("history_id", flat=True).first()
        if row is None:
            raise RunConfigurationRefusedAtStart(f"run configuration {config_id} has no history row to pin")
        from tap_cares.stamp_dimensions import resolved_stamp

        try:
            # Resolved once, here, with the rest of the revision: the run carries these ids and
            # values to its end. A stamp that no longer resolves (a dimension retired since the
            # save) refuses the run before it writes anything.
            stamp = resolved_stamp(config.stamp_dimensions)
        except ValueError as exc:
            raise RunConfigurationRefusedAtStart(f"misconfigured: run configuration {config_id}: {exc}") from exc
        return RunSnapshot(
            config_id, int(row), int(locked.version), settings, config.secret_ref or "", config.import_workers, stamp
        )


def code_identity(cls: type, registry_key: str, *, version_attr: str = "COLLECTOR_VERSION") -> dict[str, Any]:
    """What a run records about the collector code it loaded (req-tap-cares-collector-version).

    Rule 1: `COLLECTOR_VERSION` from the class's own body only. Rule 2: the plugin's slug (the
    registry scope), its manifest's release and its PEP 610 commit. Rule 4: the source hash.
    Nothing here fails a run; a value that cannot be read is left empty.
    """
    own = cls.__dict__.get(version_attr)
    version = own if isinstance(own, int) and not isinstance(own, bool) and own >= 1 else None
    slug = registry_key.split(":", 1)[0]
    release, commit = _plugin_build(slug)
    return {
        version_attr.lower(): version,
        "plugin_slug": slug,
        "plugin_release": release,
        "plugin_commit": commit,
        "source_hash": source_hash(cls),
    }


def _plugin_build(slug: str) -> tuple[str, str]:
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    try:
        plugin = resolve_tap_plugin(slug)
    except PluginNotFound:
        return "", ""
    release = str(getattr(plugin.manifest, "plugin_version", "") or "")
    commit = ""
    try:
        from tap.plugin_identity import dist_name_for_slug, installed_plugin_dist_name
        from tap.preboot import direct_url_vcs_rev

        dist = importlib.metadata.distribution(installed_plugin_dist_name(slug) or dist_name_for_slug(slug))
        raw = dist.read_text("direct_url.json")
        if raw:
            commit = str(direct_url_vcs_rev(json.loads(raw)) or "")
    except Exception:
        commit = ""
    return release, commit[:64]


_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp"}


def source_hash(cls: type) -> str:
    """SHA-256 over the collector's source (req-tap-cares-collector-version rule 4); "" if unreadable.

    The package directory holding the class's module when that module is part of a package,
    otherwise the module's one file. Bytecode, caches and run output are excluded.
    """
    try:
        module = importlib.import_module(cls.__module__)  # nosemgrep — a registered class's own, already-loaded module
        path = Path(module.__file__ or "")
        root = path.parent if module.__package__ and path.parent.joinpath("__init__.py").exists() else path
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        pairs = []
        for f in files:
            rel = f.name if root.is_file() else f.relative_to(root).as_posix()
            if _SKIP_DIRS & set(Path(rel).parts) or f.suffix in _SKIP_SUFFIXES:
                continue
            pairs.append(f"{rel}\0{hashlib.sha256(f.read_bytes()).hexdigest()}")
        return hashlib.sha256("\n".join(sorted(pairs)).encode()).hexdigest()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Admission (req-tap-cares-runconfig-concurrency)
# ---------------------------------------------------------------------------

OVERLAP_REFUSED = "overlap_refused"
#: A run refused because the instance's import workers are all in use, or it sets none
#: (req-tap-cares-collector-parallel rule 20). Distinct from an overlap: no run of this
#: configuration or component need be live (maintainer ruling, make-it-fast Q181a, 2026-12-05).
IMPORT_WORKERS_REFUSED = "import_workers_refused"


def occupying_statuses() -> tuple[str, ...]:
    """The one occupancy predicate (-concurrency-6): a job occupies capacity while non-terminal.

    Admission and the scheduler's overlap count both read this. A collection job is a run
    (req-tap-cares-run-collection-job), so it occupies capacity while `running`, queued or started.
    """
    from tap_cares.runs import RunStatus

    return (RunStatus.RUNNING.value,)


#: The run mode that never occupies capacity and is never refused (-concurrency-13): a readiness
#: probe, not the configuration's work. Collection and emission jobs store the same value.
SELF_TEST_ONLY = "self_test_only"


def occupying_collection_jobs() -> Any:
    """Collection jobs that occupy capacity (-concurrency-6): non-terminal, and not a self-test
    (-concurrency-13). Admission and the scheduler's overlap count both read this."""
    from tap_cares.models import CollectionJob

    # django-stubs resolves a chained call against the BaseModel spine, not the typed table's columns.
    live = CollectionJob.objects.filter(status__in=occupying_statuses())
    return live.exclude(run_mode=SELF_TEST_ONLY)  # type: ignore[misc]  # django-stubs: BaseModel manager


def live_emission_jobs() -> Any:
    """Emission jobs that occupy capacity (req-tap-cares-runconfig-concurrency-6, req-tap-cares-run-mopup-4).

    A job occupies while it is `running`, and also after the mop-up closed it for its deadline
    while its task is still claimed by a live process: its thread may still be sending, so the slot
    is held until the task has finished (owner ruling 2026-11-25). The admission count and the
    scheduler's overlap count both read this.
    """
    from tap_cares.models import EmissionJob
    from tap_cares.runs import ClosedBy, RunStatus

    work = EmissionJob.objects.exclude(run_mode=SELF_TEST_ONLY)  # a self-test takes no slot (-concurrency-13)
    running = work.filter(status=RunStatus.RUNNING.value)  # type: ignore[misc]  # django-stubs: BaseModel manager
    held = [
        job.entity_id
        for job in work.filter(  # type: ignore[misc]  # django-stubs: BaseModel manager
            status=RunStatus.ABANDONED.value, closed_by=ClosedBy.MOP_UP.value, failure_kind="deadline_exceeded"
        )
        if task_still_executing(job)
    ]
    return running | EmissionJob.objects.filter(entity_id__in=held)


def live_action_jobs() -> Any:
    """Action jobs that occupy capacity (req-tap-cares-runconfig-concurrency-6, req-tap-cares-action-deadline).

    The emission's predicate, for an action: a job occupies while it is `running`, and also after
    the mop-up closed it for its deadline while its task is still claimed by a live process. Core
    cannot stop that thread, so the slot is held until the task has finished. A self-test takes no
    slot (-concurrency-13). Admission and the scheduler's overlap count both read this.
    """
    from tap_cares.models import ActionJob
    from tap_cares.runs import ClosedBy, RunStatus

    work = ActionJob.objects.exclude(run_mode=SELF_TEST_ONLY)
    running = work.filter(status=RunStatus.RUNNING.value)  # type: ignore[misc]  # django-stubs: BaseModel manager
    held = [
        job.entity_id
        for job in work.filter(  # type: ignore[misc]  # django-stubs: BaseModel manager
            status=RunStatus.ABANDONED.value, closed_by=ClosedBy.MOP_UP.value, failure_kind="deadline_exceeded"
        )
        if task_still_executing(job)
    ]
    return running | ActionJob.objects.filter(entity_id__in=held)


def live_workflow_jobs() -> Any:
    """Workflow jobs that occupy capacity (req-tap-cares-runconfig-concurrency-6).

    The action's predicate, for a workflow: a job occupies while it is `running`, and also after the
    mop-up closed it for its deadline while its task is still claimed by a live process, since core
    cannot stop that thread. A start refused at its limit was never `running` and occupies nothing.
    """
    from tap_cares.models import WorkflowJob
    from tap_cares.runs import ClosedBy, RunStatus

    running = WorkflowJob.objects.filter(status=RunStatus.RUNNING.value)
    held = [
        job.entity_id
        for job in WorkflowJob.objects.filter(
            status=RunStatus.ABANDONED.value, closed_by=ClosedBy.MOP_UP.value, failure_kind="deadline_exceeded"
        )
        if task_still_executing(job)
    ]
    return running | WorkflowJob.objects.filter(entity_id__in=held)


def task_still_executing(job: Any) -> bool:
    """Whether `job`'s task is still claimed by a live, heartbeating steady_queue process.

    Reads steady_queue's own records and threshold, as the reaper does; adds no number. A task id
    steady_queue cannot resolve (another backend) is not executing.
    """
    import steady_queue as steady_queue_config
    from django.utils import timezone
    from steady_queue.models import ClaimedExecution, Job

    from tap_cares.services.reaper import _steady_queue_job_id

    task_id = _steady_queue_job_id(getattr(job, "task_result_id", ""))
    if task_id is None:
        return False
    steady_job = Job.objects.filter(pk=task_id).first()
    if steady_job is None or steady_job.finished_at is not None:
        return False
    claim = ClaimedExecution.objects.filter(job_id=steady_job.pk).select_related("process").first()
    if claim is None or claim.process is None:
        return False
    return bool(claim.process.last_heartbeat_at >= timezone.now() - steady_queue_config.process_alive_threshold)


@dataclass(frozen=True, slots=True)
class AdmissionRefusal:
    """Why a start was refused at the limit, naming the run that holds it (-concurrency-7)."""

    #: The run that holds the limit. None only under "import_workers", when no live run holds a
    #: worker: the instance sets no total, or the run alone asks for more than the total.
    blocking_job_id: uuid.UUID | None
    rule: str  # "within", "across", "cap" or "import_workers"
    #: For "import_workers": what was asked, what is held and what the instance allows.
    detail: str = ""

    @property
    def reason(self) -> str:
        """The refusal reason the job records: the import workers', or an overlap's."""
        return IMPORT_WORKERS_REFUSED if self.rule == IMPORT_WORKERS_RULE else OVERLAP_REFUSED

    def summary(self) -> str:
        if self.rule == IMPORT_WORKERS_RULE:
            blocked = f"; blocked by job {self.blocking_job_id}" if self.blocking_job_id else ""
            return f"Refused ({IMPORT_WORKERS_REFUSED}): {self.detail}{blocked}"
        what = {
            "within": "another run of this configuration is live and the collector forbids overlap within it",
            "across": "a run of another of this collector's configurations is live and it forbids overlap across them",
            "cap": "this configuration's max_concurrent_runs is reached",
        }[self.rule]
        return f"Refused ({OVERLAP_REFUSED}): {what}; blocked by job {self.blocking_job_id}"


def check_admission(collector: Any, configuration: RunConfiguration) -> AdmissionRefusal | None:
    """Lock the configuration, then the collector, and judge the limits (-concurrency-2/-3/-4/-5).

    Must run inside the transaction that then creates the admitted job (the reservation), so two
    concurrent starts serialize on the configuration row (within, cap) and the collector row
    (across): of two that together exceed a limit, exactly one is admitted.
    """
    from django.db import transaction

    from tap_grid.models import Entity

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("check_admission must run inside the admission transaction")
    Entity.objects.select_for_update(no_key=True).filter(pk=configuration.entity_id).first()
    Entity.objects.select_for_update(no_key=True).filter(pk=collector.entity_id).first()
    return judge_admission(collector, configuration)


def judge_admission(collector: Any, configuration: RunConfiguration) -> AdmissionRefusal | None:
    """The limits judgement itself, on the rows as they stand: no transaction, no lock.

    `check_admission` calls it under its locks, which is what makes admission atomic. Read alone it
    is what a page shows ("at limit, blocked by run X", req-tap-cares-runconfig-web): advisory,
    since a run may start or end before the next kickoff takes the locks and judges again.
    """
    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_consistency import component_of

    fresh = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=configuration.entity_id))
    component = component_of(fresh)
    declaration = component.declaration if component is not None else None
    if declaration is None:
        raise RunConfigurationSelectionError(
            f"{registry_key_of(collector)}'s declaration cannot be read here, so its overlap rules cannot be "
            f"checked: {component.problem if component else 'no component'}"
        )
    live: Any
    # Each kind is matched explicitly: nothing falls through to the collector's count.
    #
    # Import workers are judged only where they are counted (rule 20): `held_import_workers`
    # counts live collection runs, and only a collection run's start judges again. A kind whose
    # runs are not counted is not admitted on a count that leaves it out; it is refused by name,
    # here, before any overlap rule is read: an overlap refusal returned first would let the caller
    # record a refused job for a configuration that must be rejected with nothing written
    # (Codex on PR# 1752 - tap). `RunConfiguration.validate` refuses such a configuration when it
    # is written, so these two refusals are reached only by a row stored some other way.
    kind = component.entity_type if component is not None else ""
    if kind == "collector":
        live = occupying_collection_jobs()
    elif kind == "emitter":
        if fresh.import_workers is not None:
            raise RunConfigurationSelectionError(
                f"run configuration {fresh.entity_id} declares import_workers = {fresh.import_workers} for the "
                f"emitter {registry_key_of(collector)}; an emitter's run cannot hold import workers yet: only "
                "collection runs are counted against the instance's import workers "
                "(req-tap-cares-collector-parallel rule 20)"
            )
        live = live_emission_jobs()
    elif kind == "action":
        if fresh.import_workers is not None:
            raise RunConfigurationSelectionError(
                f"run configuration {fresh.entity_id} declares import_workers = {fresh.import_workers} for the "
                f"action {registry_key_of(collector)}; an action's run cannot hold import workers yet: only "
                "collection runs are counted against the instance's import workers "
                "(req-tap-cares-collector-parallel rule 20)"
            )
        live = live_action_jobs()
    elif kind == "workflow":
        if fresh.import_workers is not None:
            raise RunConfigurationSelectionError(
                f"run configuration {fresh.entity_id} declares import_workers = {fresh.import_workers} for the "
                f"workflow {registry_key_of(collector)}; a workflow imports nothing, and only collection runs are "
                "counted against the instance's import workers (req-tap-cares-collector-parallel rule 20)"
            )
        live = live_workflow_jobs()
    else:
        raise RunConfigurationSelectionError(
            f"run configuration {fresh.entity_id} configures a {kind or 'thing of no kind'}, which is not a "
            "collector, an emitter, an action or a workflow; its occupancy cannot be counted"
        )
    within = list(
        live.filter(run_configuration_id=fresh.entity_id).order_by("enqueued_at").values_list("entity_id", flat=True)
    )
    if within and not declaration.overlap_within_configuration:
        return AdmissionRefusal(within[0], "within")
    if fresh.max_concurrent_runs is not None and len(within) >= fresh.max_concurrent_runs:
        return AdmissionRefusal(within[0], "cap")
    if not declaration.overlap_across_configurations:
        others = [c.entity_id for c in configurations_of(collector) if c.entity_id != fresh.entity_id]
        across = (
            live.filter(run_configuration_id__in=others).order_by("enqueued_at").values_list("entity_id", flat=True)
        )
        first = across.first()
        if first is not None:
            return AdmissionRefusal(first, "across")
    # The count of import workers is a collection run's only: an emitter's or an action's
    # configuration that declares them was refused above, before the overlap rules.
    if kind == "collector":
        return admit_import_workers(fresh, declaration)
    return None


#: The admission rule for in-run import workers (req-tap-cares-collector-parallel rule 20).
IMPORT_WORKERS_RULE = "import_workers"


def pool_workers(import_workers: int | None) -> int:
    """How many worker processes a declared `import_workers` starts: none for one, which is inline."""
    return int(import_workers) if import_workers is not None and import_workers > 1 else 0


def held_import_workers(*, besides: uuid.UUID | None = None) -> list[tuple[uuid.UUID, int]]:
    """Each live collection run that holds import workers, oldest first, with how many.

    A run that has started is counted at the revision it pinned; one still queued, which has
    pinned none, at its configuration as it stands. `besides` leaves one run out: the run
    being judged at its own start.
    """
    from tap_cares.models import RunConfiguration

    occupying = occupying_collection_jobs().exclude(run_configuration_id=None)
    if besides is not None:
        occupying = occupying.exclude(entity_id=besides)
    live = list(
        occupying.order_by("enqueued_at").values_list(
            "entity_id", "run_configuration_id", "run_configuration_history_id"
        )
    )
    if not live:
        return []
    # django-stubs resolves the manager against the BaseModel spine, not the typed table's columns.
    current = dict(
        cast("Any", RunConfiguration)
        .all_objects.filter(entity_id__in={c for _j, c, _h in live})
        .values_list("entity_id", "import_workers")
    )
    pinned = dict(
        RunConfiguration.history.model.objects.filter(history_id__in={h for _j, _c, h in live if h}).values_list(
            "history_id", "import_workers"
        )
    )
    held = [(job, pool_workers(pinned[h] if h in pinned else current.get(c))) for job, c, h in live]
    return [(job, workers) for job, workers in held if workers]


def admit_import_workers(configuration: RunConfiguration, declaration: Any) -> AdmissionRefusal | None:
    """Count a collection run's declared import workers against the instance's total (rule 20, Q175a).

    For a collector's configuration only: the count it is judged against (`held_import_workers`)
    is of collection runs, so `judge_admission` calls this on that branch and no other.

    The total is one required instance setting with no default (`tap.serving.import_workers_total`):
    the import workers every live run may hold together. A run that declares one worker imports in
    its own process and asks for nothing. A run that would take the total past the setting is
    refused, and so is any run asking for workers on an instance that sets no total. Under
    `check_admission` the count is serialised by one row claim, so of two starts that together
    overdraw the total exactly one is admitted.
    """
    wanted = pool_workers(configuration.import_workers) if getattr(declaration, "parallel_import", False) else 0
    return _judge_import_workers(wanted)


def readmit_import_workers(job_id: uuid.UUID, import_workers: int | None) -> AdmissionRefusal | None:
    """Judge a run's import workers again as it starts, at the revision it pins (rule 20).

    The start is the authoritative moment. Admission at kickoff judged the configuration as it
    stood then; the run uses the revision it pins when its task starts, which may declare more,
    and the instance's total may have changed. So the total must hold here, with every other
    live run counted and this one counted at what it is about to use. It is called inside a
    transaction, and refuses to judge outside one: the count is taken under the same claim as
    admission's, and a claim taken outside a transaction holds nothing.
    """
    from django.db import transaction

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "readmit_import_workers judges under a claim held to the end of the caller's transaction; "
            "call it inside transaction.atomic(), with the write that publishes the run's pin"
        )
    return _judge_import_workers(pool_workers(import_workers), besides=job_id)


def _judge_import_workers(wanted: int, *, besides: uuid.UUID | None = None) -> AdmissionRefusal | None:
    from django.db import transaction

    from tap import serving

    if not wanted:
        return None
    if transaction.get_connection().in_atomic_block:
        from tap_grid.identity_lock import claim_identity_keys

        # Namespaced, so it cannot name a grid identity; held to the end of the admission transaction.
        claim_identity_keys(["tap_cares.admission.import_workers"])
    total = serving.import_workers_total()
    if total is None:
        return AdmissionRefusal(
            None,
            IMPORT_WORKERS_RULE,
            f"this configuration declares import_workers = {wanted} and this instance sets no "
            f"{serving.IMPORT_WORKERS_TOTAL_ENV}, which has no default",
        )
    # The database must have the connections the total asks for; a budget it does not honour
    # admits nothing (Q185a). Read here, where workers are counted, so a run is not queued
    # against a database that was never given the connections.
    short = serving.import_workers_database_shortfall()
    if short:
        return AdmissionRefusal(None, IMPORT_WORKERS_RULE, short)
    held = held_import_workers(besides=besides)
    in_use = sum(workers for _job, workers in held)
    if in_use + wanted > total:
        return AdmissionRefusal(
            held[0][0] if held else None,
            IMPORT_WORKERS_RULE,
            f"this configuration declares import_workers = {wanted}, live runs hold {in_use}, and this "
            f"instance's {serving.IMPORT_WORKERS_TOTAL_ENV} is {total}",
        )
    return None


# ---------------------------------------------------------------------------
# The batch copy (req-tap-cares-runconfig-traceability-2; req-tap-cares-collector-version-6/-7/-13)
# ---------------------------------------------------------------------------

RUN_CONFIGURATION_KEY = "run_configuration"
# Inside `run_configuration`: the dimension stamp the run applied, or STAMP_NONE.
STAMP_DIMENSIONS_KEY = "stamp_dimensions"
STAMP_NONE = "none"
COLLECTOR_KEY = "collector"
ACTION_KEY = "action"
# Reserved ahead of their writers: each is specified as core's own statement on a batch and no code
# on this branch writes it yet. `job` names the job that submitted a batch
# (req-tap-cares-runconfig-traceability-7), which crash recovery of a parallel import reads
# (req-tap-cares-collector-parallel, rule 3); `reception` is an opt-in reception job's stamp
# (req-tap-cares-receiver-record). Holding them here means a component's document or a caller's
# batch metadata cannot set one in the meantime, and core's stamp supplies it when it is built.
JOB_KEY = "job"
# An emitter's identity key, named beside `collector` as the component's stamp
# (req-tap-cares-runconfig-traceability: "`run_configuration`, `emitter` and `job` are reserved keys
# like it"). An emitter imports no batch through a context today, so nothing writes it.
EMITTER_KEY = "emitter"
# No longer written (ruling l1, tap#1766), but batches from before it carry it: it stays reserved so no
# caller can write a look-alike of that old receiver provenance on a new batch (#1807).
RECEIVER_KEY = "receiver"
RECEPTION_KEY = "reception"
# The audit record of an arming, on the batch `arm_reconcile` mints for it
# (`tap_cares.services.ARM_RECONCILE_AUDIT_KEY`, the same word; req-tap-cares-collector-version's
# status details list it among the batch keys core holds). Written there through `create_batch`,
# never through a caller context, so reserving it changes nothing for its writer.
ARM_RECONCILE_KEY = "arm_reconcile"
# Who asked for a schedule to be created, enabled or disabled, on the batch the scheduler program
# actor writes it in (req-tap-cares-scheduler-command, `tap_cares.services.scheduler`).
SCHEDULE_WRITE_KEY = "schedule_write"
# One tuple, two uses: `stamp_document` refuses a component's document that sets any of these, and
# `tap_cares.apps` reserves them with the grid, which refuses them in a caller context's
# `batch_metadata`. `batch_stamp` does not read it: the stamp names its own keys.
RESERVED_BATCH_KEYS = (
    RUN_CONFIGURATION_KEY,
    COLLECTOR_KEY,
    ACTION_KEY,
    JOB_KEY,
    EMITTER_KEY,
    RECEIVER_KEY,
    RECEPTION_KEY,
    ARM_RECONCILE_KEY,
    SCHEDULE_WRITE_KEY,
)
# The name these keys are reserved under with the grid (`tap_grid.caller_context`), at app load.
# Only core's own code opens `supplying_reserved_batch_metadata(BATCH_KEYS_OWNER)`, around the one
# call that mints a batch its stamp belongs on (the action context's file calls).
BATCH_KEYS_OWNER = "tap_cares"


class ReservedBatchKeyError(ValueError):
    """A component's own document set a key that is core's statement about the run."""


def batch_stamp(config: Any, cls: type, registry_key: str) -> dict[str, Any]:
    """The two reserved keys every batch a run writes carries: which configuration revision, which code.

    A collector's batches carry `metadata.collector`, and an action's `metadata.action` in the same
    shape (req-tap-cares-action-context-1, req-tap-cares-runconfig-action-2). The kind is read from
    the config the run was given, never guessed: a config of neither kind is refused. An emitter
    imports no batch through a context, so it has no stamp.
    """
    run_configuration: dict[str, Any] = {
        "entity_id": str(config.run_configuration_entity_id),
        "history_id": config.run_configuration_history_id,
        "version": config.run_configuration_version,
        # The stamp core applied to this batch's records, by dimension id; "none" when nothing was
        # stamped, so a run that stamped nothing is told apart from a batch written before stamps
        # were recorded (req-tap-cares-runconfig-stamp-dimensions-6).
        STAMP_DIMENSIONS_KEY: dict(getattr(config, "stamp_dimensions", None) or {}) or STAMP_NONE,
    }
    if hasattr(config, "collector_entity_id"):
        identity = code_identity(cls, registry_key) if registry_key else {}
        return {
            RUN_CONFIGURATION_KEY: run_configuration,
            COLLECTOR_KEY: {
                "entity_id": str(config.collector_entity_id),
                "registry_key": registry_key,
                "collector_version": identity.get("collector_version"),
                "plugin_slug": identity.get("plugin_slug", ""),
                "plugin_release": identity.get("plugin_release", ""),
            },
        }
    if hasattr(config, "action_entity_id"):
        identity = code_identity(cls, registry_key, version_attr="ACTION_VERSION") if registry_key else {}
        return {
            RUN_CONFIGURATION_KEY: run_configuration,
            ACTION_KEY: {
                "entity_id": str(config.action_entity_id),
                "registry_key": registry_key,
                "action_version": identity.get("action_version"),
                "plugin_slug": identity.get("plugin_slug", ""),
                "plugin_release": identity.get("plugin_release", ""),
            },
        }
    raise TypeError(
        f"{type(config).__name__} is neither a collector's nor an action's config; its batches have no stamp"
    )


def stamp_document(document: Any, stamp: dict[str, Any]) -> Any:
    """A copy of a collector's GRIFT document with `stamp` on every batch's metadata.

    A document that already sets a reserved key on a batch is refused (collector-version-7,
    runconfig-traceability-2, req-tap-cares-action-context-1): the key is core's statement, not
    the author's, whichever component kind the key names. Every other
    metadata key survives. A document that is not a parsed mapping is returned unchanged, for
    the importer to reject as it would.
    """
    import copy

    if isinstance(document, (str, bytes)):
        try:
            document = json.loads(document)
        except ValueError:
            return document
    if not isinstance(document, dict):
        return document
    stamped = copy.deepcopy(document)
    batches = stamped.get("batches")
    # Any other shape is left for the importer's preflight to refuse, as it would.
    for i, batch in enumerate(batches if isinstance(batches, list) else []):
        if not isinstance(batch, dict):
            continue
        node = batch.setdefault("batch_node", {})
        if not isinstance(node, dict):
            continue
        metadata = node.get("metadata") or {}
        if not isinstance(metadata, dict):
            continue
        taken = [k for k in RESERVED_BATCH_KEYS if k in metadata]
        if taken:
            raise ReservedBatchKeyError(
                f"batches[{i}].batch_node.metadata sets {', '.join(taken)}, which core writes for every run "
                "(req-tap-cares-collector-version-7, req-tap-cares-runconfig-traceability-2, "
                "req-tap-cares-action-context-1)"
            )
        node["metadata"] = {**metadata, **stamp}
    return stamped


def stamp_lifecycle_batch(batch_entity_id: str, stamp: dict[str, Any]) -> None:
    """Add the stamp to a run's open lifecycle batch in place (collector-version-13).

    Its opening time and its other metadata keys are kept. The caller has verified the batch as
    the job's and holds the service write scope.
    """
    from tap_grid.models import Batch, BatchStatus
    from tap_grid.write_guard import below_pipeline_write

    batch = Batch.objects.get(entity_id=batch_entity_id)
    if batch.status != BatchStatus.OPEN:
        raise RuntimeError(f"lifecycle batch {batch_entity_id} is {batch.status}, not open; it cannot be stamped")
    batch.metadata = {**(batch.metadata or {}), **stamp}
    with below_pipeline_write("bookkeeping"):
        batch.save(update_fields=["metadata"])


# ---------------------------------------------------------------------------
# The observation series (req-tap-cares-runconfig-series-5, -6)
# ---------------------------------------------------------------------------


def observed_by_other_configurations(run_configuration_id: uuid.UUID | str) -> Any:
    """The `observed_elsewhere` predicate for candidate derivation of one configuration's run.

    Given entity ids, it returns those whose `last_observed_batch_id` is a batch of another
    configuration's `complete` collection job (`conclusion = complete` once the run report lands,
    tap#1447 step 3): a batch that job imported (its PRODUCED_BATCH edge)
    or its lifecycle batch. The same successful-jobs rule the watermark will use
    (req-tap-cares-progressive-watermark-8). A batch no run is known for names no other series.
    """
    from tap_cares.models import CollectionJob
    from tap_cares.runs import RunConclusion, RunStatus
    from tap_grid.models import Edge, Entity

    this = uuid.UUID(str(run_configuration_id))

    def observed_elsewhere(entity_ids: Any) -> set[uuid.UUID]:
        ids = list(entity_ids)
        if not ids:
            return set()
        last = dict(
            Entity.objects.filter(pk__in=ids, last_observed_batch_id__isnull=False).values_list(
                "pk", "last_observed_batch_id"
            )
        )
        if not last:
            return set()
        batches = set(last.values())
        job_of_batch: dict[Any, set[Any]] = {}
        for job_id, batch_id in Edge.objects.filter(  # type: ignore[misc]  # django-stubs: BaseModel manager
            edge_type="PRODUCED_BATCH", to_entity_id__in=batches
        ).values_list("from_entity_id", "to_entity_id"):
            job_of_batch.setdefault(batch_id, set()).add(job_id)
        for job_id, batch_id in CollectionJob.objects.filter(entity__last_changed_batch_id__in=batches).values_list(
            "entity_id", "entity__last_changed_batch_id"
        ):
            job_of_batch.setdefault(batch_id, set()).add(job_id)
        jobs = {j for js in job_of_batch.values() for j in js}
        other = set(
            CollectionJob.objects.filter(  # type: ignore[misc]  # django-stubs: BaseModel manager
                entity_id__in=jobs,
                status=RunStatus.COMPLETE.value,
                conclusion=RunConclusion.COMPLETE.value,  # a good run (req-tap-cares-run-conclusion)
                run_configuration_id__isnull=False,
            )
            .exclude(run_configuration_id=this)
            .values_list("entity_id", flat=True)
        )
        return {eid for eid, batch_id in last.items() if job_of_batch.get(batch_id, set()) & other}

    return observed_elsewhere


# The one configuration a run is migrating at start, licensed to write it without cares.configure.
_MIGRATION_WRITE: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "tap_cares_run_migration_write", default=None
)


def run_migration_licensed(config_id: uuid.UUID) -> bool:
    """True only inside the run-start migration of `config_id` (read by the batch-close check)."""
    return _MIGRATION_WRITE.get() == config_id


def _migrate_at_start(
    config: RunConfiguration, declaration: Any, settings: dict[str, Any], from_version: int, expected_version: int
) -> dict[str, Any]:
    """Migrate a configuration's settings to the current schema and write them as a new revision.

    req-tap-cares-runconfig-schema-migration-1, -2, -5. The steps are pure; the write carries
    `entity_expected_version`, so a migration from a stale revision is refused rather than
    overwriting a newer edit. It is authored by the running component's program actor, licensed
    for this one configuration only (`run_migration_licensed`), not by `cares.configure`.
    """
    from tap_cares.run_configuration import SettingsInvalidError, migrate_settings
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    try:
        migrated = migrate_settings(declaration, settings, from_version)
    except SettingsInvalidError as exc:
        raise RunConfigurationRefusedAtStart(
            f"misconfigured: run configuration {config.entity_id} cannot be migrated from schema version "
            f"{from_version}: {exc} (req-tap-cares-runconfig-schema-migration-2)"
        ) from exc
    ambient = get_caller_context() or CallerContext()
    ctx = CallerContext(
        user=ambient.user,
        scope_ceiling=ambient.scope_ceiling,
        batch_name=f"run configuration migration: {config.entity_id}",
        batch_description=(
            f"A run migrated run configuration {config.entity_id} from schema version {from_version} to "
            f"{declaration.schema_version} before using it (req-tap-cares-runconfig-schema-migration-1)"
        ),
    )
    token = _MIGRATION_WRITE.set(config.entity_id)
    try:
        result = write_batch(  # TAP-AUTHZ-COV: run-start migration inside the collector task body, as the collector program actor; licensed for this one configuration
            [
                WriteOperation(
                    # replace, not patch: a patch merges into the stored settings object, and a
                    # migration that renames a field must not leave the old one behind.
                    verb="replace_node",
                    target=config.entity_id,
                    payload={
                        "name": config.name,
                        "description": config.description,
                        "configurability": config.configurability,
                        "settings": migrated,
                        "secret_ref": config.secret_ref,
                        "seeded_by": config.seeded_by,
                        "max_concurrent_runs": config.max_concurrent_runs,
                        "import_workers": config.import_workers,
                        # A replace restates every field: a collector's switch and budget are carried
                        # as they are (null on any other kind's configuration, which states neither).
                        "reconcile_authority": config.reconcile_authority,
                        "reconcile_budget": config.reconcile_budget,
                    },
                    entity_expected_version=expected_version,
                )
            ],
            caller_context=ctx,
        )
    finally:
        _MIGRATION_WRITE.reset(token)
    if not result.success:
        problems = "; ".join(e.message for r in result.results for e in r.errors)
        raise RunConfigurationRefusedAtStart(
            f"run configuration {config.entity_id}'s migrated revision was not written: {problems} "
            "(req-tap-cares-runconfig-schema-migration-5)"
        )
    return migrated


def _check_envelope(secret_ref: str, secret_kinds: Any, config_id: uuid.UUID) -> None:
    """At run start the envelope must resolve, be of a declared kind and validate (-credential-2)."""
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret
    from tap_cares.secrets.validation import require_secret_kind

    scope, key = secret_ref.split(":", 1)
    try:
        secret = resolve_secret(SecretRef(scope=scope, key=key))
    except Exception as exc:
        raise RunConfigurationRefusedAtStart(
            f"run configuration {config_id}'s envelope {secret_ref} is not loaded: {type(exc).__name__} "
            "(req-tap-cares-runconfig-credential-2)"
        ) from None
    if secret.kind not in (secret_kinds or {}):
        raise RunConfigurationRefusedAtStart(
            f"run configuration {config_id}'s envelope {secret_ref} is of kind {secret.kind!r}, which the component "
            "does not declare (req-tap-cares-runconfig-credential-2)"
        )
    try:
        require_secret_kind(secret, secret.kind, data_schema=secret_kinds[secret.kind])
    except Exception as exc:
        from tap.secret_masker import mask

        raise RunConfigurationRefusedAtStart(
            f"run configuration {config_id}'s envelope {secret_ref}: {mask(str(exc))} "
            "(req-tap-cares-runconfig-credential-2)"
        ) from None
    # Envelopes naming one instance must agree on its address and per-instance settings (owner ruling IR5).
    from tap_cares.instance_identity import conflicts_with, describe

    conflicts = conflicts_with(secret)
    if conflicts:
        raise RunConfigurationRefusedAtStart(f"misconfigured: {describe(conflicts[0])}")


# ---------------------------------------------------------------------------
# The series' previous run and the account it reached (req-tap-cares-runconfig-series,
# -credential-5, -6)
# ---------------------------------------------------------------------------

ACCOUNT_IDENTITY_KEY = "account_identity"


def previous_series_job(collector_entity_id: Any, job_entity_id: Any) -> Any:
    """The latest `complete` run of this run's series, other than it: same configuration, same secret_ref.

    The series is the run configuration, and within it the `secret_ref` its pinned revision named
    (req-tap-cares-runconfig-series-1, -3). None when there is none.
    """
    from tap_cares.models import CollectionJob, RunConfiguration
    from tap_cares.runs import RunConclusion, RunStatus
    from tap_grid.models import Edge

    this = (
        CollectionJob.objects.filter(entity_id=job_entity_id)
        .values_list("run_configuration_id", "run_configuration_history_id")  # type: ignore[misc]  # django-stubs
        .first()
    )
    if this is None or this[0] is None or this[1] is None:
        return None
    history = RunConfiguration.history.model.objects
    secret_ref = history.filter(history_id=this[1]).values_list("secret_ref", flat=True).first()
    job_ids = Edge.objects.filter(from_entity_id=collector_entity_id, edge_type="HAS_COLLECTION_JOB").values_list(
        "to_entity_id", flat=True
    )  # type: ignore[misc]  # django-stubs sees the BaseModel manager
    candidates = cast(
        "list[CollectionJob]",
        list(
            CollectionJob.objects.filter(
                entity_id__in=list(job_ids),
                status=RunStatus.COMPLETE.value,
                conclusion=RunConclusion.COMPLETE.value,  # a good run (req-tap-cares-run-conclusion)
                run_configuration_id=this[0],
                run_configuration_history_id__isnull=False,
            )
            .exclude(entity_id=job_entity_id)
            .order_by("-finished_at", "-entity_id")
        ),
    )
    for candidate in candidates:
        pinned = history.filter(history_id=candidate.run_configuration_history_id)
        if pinned.values_list("secret_ref", flat=True).first() == secret_ref:
            return candidate
    return None


def previous_action_job(job_entity_id: Any) -> Any:
    """The previous complete run of an action run's series, or None (req-tap-cares-action-series).

    The series is the run's configuration, between two changes of `secret_ref`, read from the
    configuration's history as of the revision this run pinned and never from the live row:

    - it starts at the earliest revision of the unbroken stretch, ending at the pinned revision,
      that names the pinned revision's `secret_ref`. A run recorded at an earlier revision is never
      returned, even when a later revision names the same envelope again (-series-3);
    - it ends before the first later revision that names another `secret_ref`, so a run still in
      flight when the configuration is pointed elsewhere keeps its own series (-series-4).

    Returned is the most recently finished `ActionJob` of that configuration pinned inside the
    series with `status = complete` and `conclusion = complete`, other than this run. A
    `self_test_only` run is never one (-series-2). A run that has pinned no revision has no series.

    TAP-IMPLEMENTS: req-tap-cares-action-series@aa989f0c0ac5/ff9d31c4e636 (derivation) —
        the one lookup behind `ctx.previous_run()`: the series read from the configuration's
        history as of the run's pinned revision.
    """
    from tap_cares.models import ActionJob, RunConfiguration
    from tap_cares.runs import RunConclusion, RunStatus

    this = (
        ActionJob.objects.filter(entity_id=job_entity_id)
        .values_list("run_configuration_id", "run_configuration_history_id")  # type: ignore[misc]  # django-stubs
        .first()
    )
    if this is None or this[0] is None or this[1] is None:
        return None
    config_id, pinned = this
    revisions = list(
        RunConfiguration.history.model.objects.filter(entity_id=config_id)
        .order_by("history_id")
        .values_list("history_id", "secret_ref")
    )
    refs = dict(revisions)
    if pinned not in refs:
        return None  # the pinned revision cannot be found: nothing can show which series this is
    secret_ref = refs[pinned]
    start = pinned
    for history_id, ref in reversed([row for row in revisions if row[0] <= pinned]):
        if ref != secret_ref:
            break
        start = history_id
    end = next((history_id for history_id, ref in revisions if history_id > pinned and ref != secret_ref), None)
    candidates: Any = ActionJob.objects.filter(
        run_configuration_id=config_id,
        status=RunStatus.COMPLETE.value,
        conclusion=RunConclusion.COMPLETE.value,  # a good run (req-tap-cares-run-conclusion)
        run_configuration_history_id__gte=start,
    ).exclude(entity_id=job_entity_id)
    # `Any`: django-stubs resolves a chained call against the BaseModel spine, not ActionJob's columns.
    candidates = candidates.exclude(run_mode=SELF_TEST_ONLY)
    if end is not None:
        candidates = candidates.filter(run_configuration_history_id__lt=end)
    return candidates.order_by("-finished_at", "-entity_id").first()


class AccountMismatchError(RuntimeError):
    """The account a credential reached is not the one this configuration's series observed.

    The run ends `misconfigured`, a core refusal like the emitter's (req-tap-cares-runconfig-credential-5).
    """

    failure_kind = "misconfigured"


def previous_account_identity(config: Any) -> str | None:
    """The account identity the series' previous run recorded on its lifecycle batch, if any."""
    from tap_grid.models import Batch

    previous = previous_series_job(config.collector_entity_id, config.collection_job_entity_id)
    if previous is None:
        return None
    batch = cast("Batch | None", Batch.objects.filter(entity_id=previous.entity.last_changed_batch_id).first())
    recorded = ((batch.metadata or {}).get(RUN_CONFIGURATION_KEY) or {}) if batch is not None else {}
    value = recorded.get(ACCOUNT_IDENTITY_KEY)
    return str(value) if value is not None else None


def record_account_identity(batch_entity_id: str, identity: str) -> None:
    """Record the confirmed account under the open lifecycle batch's `metadata.run_configuration`."""
    from tap_grid.models import Batch, BatchStatus
    from tap_grid.write_guard import below_pipeline_write

    batch = Batch.objects.get(entity_id=batch_entity_id)
    if batch.status != BatchStatus.OPEN:
        raise RuntimeError(f"lifecycle batch {batch_entity_id} is {batch.status}, not open")
    metadata = dict(batch.metadata or {})
    metadata[RUN_CONFIGURATION_KEY] = {**(metadata.get(RUN_CONFIGURATION_KEY) or {}), ACCOUNT_IDENTITY_KEY: identity}
    batch.metadata = metadata
    with below_pipeline_write("bookkeeping"):
        batch.save(update_fields=["metadata"])
