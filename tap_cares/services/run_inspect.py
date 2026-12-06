"""The gated read behind the `cares.run.inspect` agent tool (req-tap-ai-run-inspect).

One question: how did this run go, and what did it produce? It is answered from two stored things
only (owner ruling 2026-12-01, Q119d):

- **the run's sealed report**, as core wrote it in the close (req-tap-cares-run-report), with the
  run's lifecycle status, conclusion and conclusion reason beside it, and the configuration
  revision the run pinned, as its job holds it. Nothing is derived from it; the report was
  sanitized at seal, so it is returned as stored;
- **the nodes the run minted**: every node of a type that keys on `run_id`
  (req-tap-cares-run-id-1) whose `run_id` is the run's id, read through Gryphon on the read-only
  role, the same read path `grid.query` uses. Nothing is inferred from timestamps.

It does **not** say which persistent entities a run created, re-observed or retired: that history
is not stored per run (`last_observed_batch_id` moves on every later observation), so there is
nothing to return here that would still be true after the next run.

Selection is by run, by owning job, or by run configuration with a count of its newest runs. None
of it writes, caps or pages: the caller (the tool registry) applies the row and byte bounds to the
whole answer and refuses an answer over them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from tap_auth.capabilities import READ_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_grid.caller_context import CallerContext
from tap_grid.exceptions import ServiceNotFoundError

RUN_ID_FIELD = "run_id"


@dataclass(frozen=True)
class RunInspection:
    """One run as `inspect_runs` returns it: the stored record and the nodes it minted.

    `report` is the run's `report` field byte-for-byte (empty while the run is running).
    `minted` holds whole nodes in the GRIFT subgraph shape of the requested layer, ordered by type
    then entity id; `minted_by_type` counts them per type. `run_configuration_history_id` and
    `run_configuration_version` are the configuration revision the run pinned, as its job row holds
    them: both null for a job that bound no revision, and for a run type that pins none.
    """

    run_id: uuid.UUID
    run_type: str
    owner_job_id: uuid.UUID | None
    status: str
    conclusion: str
    conclusion_reason: str
    started_at: Any
    finished_at: Any
    run_configuration_history_id: int | None
    run_configuration_version: int | None
    report: dict[str, Any]
    minted: list[dict[str, Any]] = field(default_factory=list)
    minted_by_type: dict[str, int] = field(default_factory=dict)


def _run_minted_types() -> list[str]:
    """The node types a run mints: those that declare `run_id` in their `NATURAL_KEY` (-run-id-1).

    Read from the model registry (declarations, not rows), sorted by slug.
    """
    from tap_grid.registry import get_model_class, list_entity_types

    found = []
    for slug in list_entity_types():
        model = get_model_class(slug)
        key = getattr(model, "NATURAL_KEY", ())
        if isinstance(key, (tuple, list)) and RUN_ID_FIELD in key:  # a keyless type declares no fields
            found.append(slug)
    return sorted(found)


def _run_types() -> list[type[Any]]:
    from tap_cares.run_lifecycle import run_types

    return sorted(run_types(), key=lambda m: str(m.ENTITY_TYPE))


def _pinned_revision(run: Any) -> tuple[int | None, int | None]:
    """The configuration revision `run` pinned: `(history_id, version)` as its job row holds them.

    A collection job, an emission job and an action job each record the revision they read at
    worker start, and a reception job the revision its receiver's activation bound; each kind is
    read by name. Any other run type (a plugin's own run node) pins no revision and reads as
    `(None, None)`, as does a job that never bound one.
    """
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob

    if isinstance(run, CollectionJob):
        return run.run_configuration_history_id, run.run_configuration_version
    if isinstance(run, EmissionJob):
        return run.run_configuration_history_id, run.run_configuration_version
    if isinstance(run, ActionJob):
        return run.run_configuration_history_id, run.run_configuration_version
    if isinstance(run, ReceptionJob):
        return run.run_configuration_history_id, run.run_configuration_version
    return None, None


def _as_uuid(value: uuid.UUID | str, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise ValueError(f"{what} {value!r} is not a UUID") from None


def _select_by_run(run_id: uuid.UUID) -> list[Any]:
    for model in _run_types():
        row = model.objects.filter(entity_id=run_id).first()
        if row is not None:
            return [row]
    raise ServiceNotFoundError(f"no run has id {run_id}")


def _select_by_job(job_id: uuid.UUID) -> list[Any]:
    """The job's own run first, then every other run it owns, oldest started first.

    A job is a collection job, an emission job, an action job or a reception job: each kind is
    looked up by name, and an id that is none of the four is refused, never read as another kind's.
    """
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob

    job: Any = CollectionJob.objects.filter(entity_id=job_id).first()
    if job is None:
        job = EmissionJob.objects.filter(entity_id=job_id).first()
    if job is None:
        job = ActionJob.objects.filter(entity_id=job_id).first()
    if job is None:
        job = ReceptionJob.objects.filter(entity_id=job_id).first()
    if job is None:
        raise ServiceNotFoundError(f"no collection, emission, action or reception job has id {job_id}")
    owned: list[Any] = []
    for model in _run_types():
        owned.extend(model.objects.filter(owner_job_id=job_id).exclude(entity_id=job_id))
    owned.sort(key=lambda r: (r.started_at is None, r.started_at, str(r.entity_id)))
    return [job, *owned]


def _select_by_configuration(configuration_id: uuid.UUID, count: int) -> list[Any]:
    """The configuration's `count` most recent runs, newest first: the run-configuration pages' order."""
    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_status import runs_of

    # Retired configurations included: their runs still happened.
    configuration = RunConfiguration.all_objects.filter(entity_id=configuration_id).first()
    if not isinstance(configuration, RunConfiguration):
        raise ServiceNotFoundError(f"no run configuration has id {configuration_id}")
    return list(runs_of(configuration)[:count])


def _minted(run_ids: list[uuid.UUID], layer: str) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Every node whose `run_id` is one of `run_ids`, per run, read through Gryphon.

    One query per run and minted type, so a node is attributed by the query that found it and
    every return layer works (the lite layer carries no data lane to group by).
    """
    from tap_grid.gryphon.executor import execute_gryphon_raw

    types = _run_minted_types()
    by_run: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for run_id in run_ids:
        nodes: list[dict[str, Any]] = []
        for slug in types:
            query = f"MATCH (n:{slug}) WHERE n.data.{RUN_ID_FIELD} = $run_id RETURN n"
            envelope = execute_gryphon_raw(query, {"run_id": str(run_id)}, layer=layer)  # type: ignore[arg-type]
            nodes.extend(sorted(envelope.get("nodes") or [], key=lambda n: str(n.get("entity_id", ""))))
        by_run[run_id] = nodes
    return by_run


@requires_capability(READ_CAPABILITY)
def inspect_runs(
    *,
    run_id: uuid.UUID | str | None = None,
    job_id: uuid.UUID | str | None = None,
    run_configuration_id: uuid.UUID | str | None = None,
    count: int | None = None,
    layer: str = "full",
    caller_context: CallerContext | None = None,
) -> list[RunInspection]:
    """The selected runs' stored reports, pinned revisions and the nodes each minted (req-tap-ai-run-inspect).

    TAP-IMPLEMENTS: req-tap-ai-run-inspect@8c9c4958d666/16b767fb5709 (derivation) —
        the one gated read: selection by run, job or configuration, the report as stored, minted nodes by run_id.

    Exactly one selector:

    - `run_id`: the run of any type carrying `RunMixin` with that id (a `CollectionJob`, an
      `EmissionJob`, an `ActionJob`, a `ReceptionJob` or a plugin's run node);
    - `job_id`: that collection, emission, action or reception job's own run, then every other run
      whose `owner_job_id` names it;
    - `run_configuration_id` with `count`: that many of the configuration's most recent jobs,
      newest first. `count` is required with it and has no default.

    Raises:
        ValueError: not exactly one selector, a selector that is not a UUID, or a count missing,
            given without a configuration, or below 1.
        ServiceNotFoundError: the run, job or configuration does not exist.
    """
    chosen = [
        name
        for name, value in (("run_id", run_id), ("job_id", job_id), ("run_configuration_id", run_configuration_id))
        if value is not None
    ]
    if len(chosen) != 1:
        raise ValueError(f"select by exactly one of run_id, job_id or run_configuration_id (got {chosen or 'none'})")
    if run_configuration_id is None and count is not None:
        raise ValueError("count applies only with run_configuration_id")
    if run_id is not None:
        runs = _select_by_run(_as_uuid(run_id, "run_id"))
    elif job_id is not None:
        runs = _select_by_job(_as_uuid(job_id, "job_id"))
    else:
        if count is None or count < 1:
            raise ValueError(
                "run_configuration_id needs a count of its most recent runs, 1 or more; there is no default"
            )
        runs = _select_by_configuration(_as_uuid(run_configuration_id, "run_configuration_id"), count)  # type: ignore[arg-type]

    minted = _minted([r.entity_id for r in runs], layer)
    out = []
    for run in runs:
        nodes = minted[run.entity_id]
        by_type: dict[str, int] = {}
        for node in nodes:
            slug = str(node.get("entity_type", ""))
            by_type[slug] = by_type.get(slug, 0) + 1
        history_id, version = _pinned_revision(run)
        out.append(
            RunInspection(
                run_id=run.entity_id,
                run_type=str(run.ENTITY_TYPE),
                owner_job_id=run.owner_job_id,
                status=run.status,
                conclusion=run.conclusion,
                conclusion_reason=run.conclusion_reason,
                started_at=run.started_at,
                finished_at=run.finished_at,
                run_configuration_history_id=history_id,
                run_configuration_version=version,
                report=run.report,
                minted=nodes,
                minted_by_type=by_type,
            )
        )
    return out
