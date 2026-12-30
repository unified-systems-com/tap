"""The run convention's model mixin (req-tap-cares-run-node, req-tap-cares-run-lifecycle).

`RunMixin` contributes the shared lifecycle fields every run node type carries. A run node type is
an ordinary `BaseModel` that also inherits it; the plugin adds its own fields beside them. The
`open_run` helper, the mop-up and the abort clean-up live in `tap_cares.run_lifecycle`.

Spec: tap_cares/specs/spec-tap-cares-run.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, TypeGuard

from django.db import models

from tap_cares.exceptions import GriftRejectedError
from tap_grid.reserved_prefix import declare_supplied_field
from tap_grid.write_once import declare_write_once_field

if TYPE_CHECKING:
    from tap_cares.run_lifecycle import RunHandle


class RunStatus(models.TextChoices):
    """The four run states (req-tap-cares-run-lifecycle-2). Terminal is sticky."""

    RUNNING = "running", "Running"
    COMPLETE = "complete", "Complete"
    FAILED = "failed", "Failed"
    ABANDONED = "abandoned", "Abandoned"


TERMINAL_RUN_STATUSES = (RunStatus.COMPLETE, RunStatus.FAILED, RunStatus.ABANDONED)


class RunConclusion(models.TextChoices):
    """Did the run do what it was asked to do (req-tap-cares-run-conclusion-1). Empty while running."""

    COMPLETE = "complete", "Complete"
    PARTIAL = "partial", "Partial"
    FAILED = "failed", "Failed"


# Which conclusions each terminal status allows (req-tap-cares-run-conclusion, the status table).
ALLOWED_CONCLUSIONS: dict[str, tuple[str, ...]] = {
    RunStatus.RUNNING.value: ("",),
    RunStatus.COMPLETE.value: (RunConclusion.COMPLETE.value, RunConclusion.PARTIAL.value, RunConclusion.FAILED.value),
    RunStatus.FAILED.value: (RunConclusion.FAILED.value,),
    RunStatus.ABANDONED.value: (RunConclusion.FAILED.value,),
}


def conclusion_problem(status: str, conclusion: str, reason: str) -> str:
    """Why this (status, conclusion, conclusion_reason) may not be stored, or ""."""
    allowed = ALLOWED_CONCLUSIONS.get(status)
    if allowed is None:
        return f"status {status!r} is not a run status"
    if conclusion not in allowed:
        return f"a {status} run takes conclusion {allowed}, not {conclusion!r}"
    if conclusion == RunConclusion.COMPLETE.value and reason:
        return "a complete conclusion carries no conclusion_reason"
    if conclusion in (RunConclusion.PARTIAL.value, RunConclusion.FAILED.value) and not reason:
        return f"a {conclusion} conclusion needs a conclusion_reason"
    if status == RunStatus.RUNNING.value and reason:
        return "a running run has no conclusion_reason"
    return ""


class ClosedBy(models.TextChoices):
    RUN = "run", "The run"
    MOP_UP = "mop_up", "The mop-up"


class CleanupStatus(models.TextChoices):
    """Abort clean-up states (req-tap-cares-run-abort-cleanup). Empty when no clean-up is involved."""

    PENDING = "pending", "Pending"
    ENQUEUED = "enqueued", "Enqueued"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    REFUSED = "refused", "Refused"


# Core's failure kinds; the list is open, and a plugin documents its own (req-tap-cares-run-node).
FAILURE_ERROR = "error"
FAILURE_INVALID_OUTPUT = "invalid_output"
FAILURE_ABANDONED = "abandoned"
FAILURE_CANCELLED = "cancelled"
FAILURE_DEADLINE_EXCEEDED = "deadline_exceeded"
FAILURE_STOPPED = "stopped"  # ended by `stop_run` killing its worker process (req-tap-cares-cancel-stop)


# The mixin's fields as the CRUD schema states them, for a run type to merge into its own
# FIELD_CRUD_SCHEMA so the trusted-internal patch path can write them.
RUN_FIELD_CRUD_SCHEMA: dict[str, dict[str, Any]] = {
    "status": {"type": "string", "enum": [s.value for s in RunStatus]},
    "started_at": {"type": ["string", "null"], "format": "date-time"},
    "finished_at": {"type": ["string", "null"], "format": "date-time"},
    "owner_job_id": {"type": ["string", "null"], "format": "uuid"},
    "closed_by": {"type": "string", "enum": ["", *(c.value for c in ClosedBy)]},
    "failure_kind": {"type": "string"},
    "failure": {"type": "string"},
    "results_written": {"type": "integer", "minimum": 0},
    "cleanup_status": {"type": "string", "enum": ["", *(c.value for c in CleanupStatus)]},
    "cleanup_task_id": {"type": "string"},
    "cleanup_started_at": {"type": ["string", "null"], "format": "date-time"},
    "cleanup_failure": {"type": "string"},
    "conclusion": {"type": "string", "enum": ["", *(c.value for c in RunConclusion)]},
    "conclusion_reason": {"type": "string", "maxLength": 64},
    "report": {"type": "object"},
    # The scopes the component declared, persisted when it declared them (owner ruling 2026-12-01,
    # Q112a): null until a declaration, [] for declare_no_scopes. Only the declaration; the report
    # itself is still written once, at the close.
    "declared_scopes": {
        "type": ["array", "null"],
        "items": {
            "type": "object",
            "properties": {"kind": {"type": "string"}, "key": {"type": "string"}},
            "required": ["kind", "key"],
            "additionalProperties": False,
        },
    },
}

# The parent link a workflow step carries (spec-tap-cares-workflow, "Parent Link"): the run that started
# this one, and the name the parent gave it in `ctx.start_run`. Null and empty for a top-level run. Plain
# UUID, no foreign key, the same convention as `tap_run_id` on run-minted nodes.
PARENT_LINK_CRUD_SCHEMA: dict[str, dict[str, Any]] = {
    "parent_run_id": {"type": ["string", "null"], "format": "uuid"},
    "step_name": {"type": "string"},
}

PARENT_LINK_VALIDATION_SCHEMA: dict[str, dict[str, Any]] = {
    name: {"validation": "jsonschema", "schema": schema} for name, schema in PARENT_LINK_CRUD_SCHEMA.items()
}


class ParentLinkMixin(models.Model):
    """The parent link of a run that a workflow started (spec-tap-cares-workflow, "Parent Link").

    Abstract: the four run types a workflow can start or be (collection, emission, action, workflow)
    carry it. `(parent_run_id, step_name)` identifies a step within its parent; the run tree is a search
    over `parent_run_id`.
    """

    parent_run_id = models.UUIDField(null=True, blank=True, db_index=True)
    # Unbounded, as the house stores vendor-given text (no cap without a measured limit; George's rule).
    # db_default as request_provenance does (0020): an older state's writer, which predates this column,
    # still inserts a row, and the column is NOT NULL.
    step_name = models.TextField(blank=True, default="", db_default="")

    class Meta:
        abstract = True


RUN_FIELD_VALIDATION_SCHEMA: dict[str, dict[str, Any]] = {
    "status": {"validation": "jsonschema", "schema": RUN_FIELD_CRUD_SCHEMA["status"]},
    "closed_by": {"validation": "jsonschema", "schema": RUN_FIELD_CRUD_SCHEMA["closed_by"]},
    "cleanup_status": {"validation": "jsonschema", "schema": RUN_FIELD_CRUD_SCHEMA["cleanup_status"]},
    "conclusion": {"validation": "jsonschema", "schema": RUN_FIELD_CRUD_SCHEMA["conclusion"]},
}


class RunMixin(models.Model):
    """The shared fields of a run node (req-tap-cares-run-node-1).

    It declares no trigger, actor or code-identity field (req-tap-cares-run-node-3): those are on
    the owner job, reached through `owner_job_id`. `failure` and `cleanup_failure` are stored
    whole after the secrets redaction (req-tap-cares-run-node-4).
    """

    # Further counts a run type keeps, each its own integer field (req-tap-cares-run-node).
    RUN_COUNTS: ClassVar[tuple[str, ...]] = ()
    # Overlap for run types whose owner is not a component's job (req-tap-cares-run-overlap). A
    # type that declares it is refused under a component's job, and an owner job may not declare it
    # at all (req-tap-cares-run-overlap-3, owner ruling 2026-12-04 Q53a).
    ALLOW_OVERLAP: ClassVar[bool] = True
    # Whether this type records `deadline_at` (req-tap-cares-run-mopup step 2).
    HAS_DEADLINE: ClassVar[bool] = False
    # Whether a row of this type may name itself as its owner job. Only the three owner jobs,
    # `CollectionJob`, `EmissionJob` and `ActionJob`, may (req-tap-cares-run-node-5, -node-6,
    # req-tap-cares-run-collection-job-1); any other run type naming itself is refused.
    SELF_OWNING: ClassVar[bool] = False

    status = models.CharField(max_length=16, choices=RunStatus.choices, default=RunStatus.RUNNING, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    owner_job_id = models.UUIDField(null=True, blank=True, db_index=True)
    closed_by = models.CharField(max_length=16, blank=True, default="")
    failure_kind = models.CharField(max_length=64, blank=True, default="")
    failure = models.TextField(blank=True, default="")
    results_written = models.PositiveIntegerField(default=0)
    cleanup_status = models.CharField(max_length=16, blank=True, default="", db_index=True)
    cleanup_task_id = models.CharField(max_length=128, blank=True, default="")
    cleanup_started_at = models.DateTimeField(null=True, blank=True)
    cleanup_failure = models.TextField(blank=True, default="")
    # How the run went (req-tap-cares-run-report, -conclusion): written by core in the close, in the
    # same row update as the terminal status, and empty while the run is running.
    conclusion = models.CharField(max_length=16, blank=True, default="", db_index=True)
    conclusion_reason = models.CharField(max_length=64, blank=True, default="")
    report = models.JSONField(default=dict, blank=True)
    # What the component declared, written at declare time, not at the close (owner ruling
    # 2026-12-01, Q112a; req-tap-cares-run-report-5, -12). Null until it declares; [] for none.
    declared_scopes = models.JSONField(null=True, blank=True, default=None)

    class Meta:
        abstract = True

    def recorded_effects(self) -> bool:
        """Whether this run recorded an effect a clean-up may need to undo (req-tap-cares-run-abort-cleanup).

        Default: a committed batch attributed to this run wrote a row (owner ruling 2026-12-05, Q78b).
        `results_written` is raised inside each batch's own transaction by the rows it created or
        updated, on every path a run's results are imported (req-tap-cares-run-results-written), so
        it is exact: a run that only updated rows counts, one that only re-observed unchanged rows
        does not. A run type with another kind of effect overrides it (`EmissionJob`, `ActionJob`).
        """
        return self.results_written > 0


def refuse_foreign_self_owner(sender: Any, instance: Any, **kwargs: Any) -> None:
    """A `pre_save` check: only an owner job names itself as its owner (req-tap-cares-run-node-5).

    `CollectionJob`, `EmissionJob` and `ActionJob` are created in one write with `owner_job_id` equal
    to their own entity id (req-tap-cares-run-collection-job-1, req-tap-cares-run-node-6); any other
    run type naming itself is refused
    before the row is written. A signal, not a field validator, so no run type's recorded
    definition changes (req-grid-entity-model-version).
    """
    del sender, kwargs
    if not isinstance(instance, RunMixin) or type(instance).SELF_OWNING:
        return
    entity_id = getattr(instance, "entity_id", None)
    if instance.owner_job_id is None or entity_id is None:
        return
    if str(instance.owner_job_id) == str(entity_id):
        from django.core.exceptions import ValidationError

        raise ValidationError(
            {
                "owner_job_id": [
                    f"{type(instance).__name__} names itself as its owner job; only CollectionJob, "
                    "EmissionJob and ActionJob own themselves (req-tap-cares-run-node-5, -node-6)"
                ]
            }
        )


def refuse_bad_conclusion(sender: Any, instance: Any, **kwargs: Any) -> None:
    """A `pre_save` check on every run row (req-tap-cares-run-conclusion-1, req-tap-cares-run-report-1).

    The conclusion takes only the combinations the status table allows, `conclusion_reason` is
    required for `partial` and `failed` and refused for `complete`, and a run still `running`
    carries no conclusion and no report: both are written in the close.
    """
    del sender, kwargs
    if not isinstance(instance, RunMixin):
        return
    from django.core.exceptions import ValidationError

    problem = conclusion_problem(instance.status, instance.conclusion or "", instance.conclusion_reason or "")
    if problem:
        raise ValidationError({"conclusion": [f"{problem} (req-tap-cares-run-conclusion-1)"]})
    if instance.status == RunStatus.RUNNING.value and instance.report:
        raise ValidationError(
            {"report": ["a run's report is written in its close, never while it is running (req-tap-cares-run-report-1)"]}
        )


RUN_CHECKS = (refuse_foreign_self_owner, refuse_bad_conclusion)


def is_run_type(model: Any) -> TypeGuard[type[RunMixin]]:
    """A concrete model carrying `RunMixin`: the one test for "a run type", whatever it is named.

    A history model is not one, and needs no exception here: simple-history copies a model's
    fields onto its history model and does not make it inherit the model's mixins.
    """
    return isinstance(model, type) and issubclass(model, RunMixin) and not model._meta.abstract


def _connect_run_checks_to(model: Any) -> None:
    from django.db.models.signals import pre_save

    for check in RUN_CHECKS:
        pre_save.connect(check, sender=model, dispatch_uid=f"tap_cares.runs.{check.__name__}:{model._meta.label_lower}")


def _connect_a_later_run_type(sender: Any, **kwargs: Any) -> None:
    del kwargs
    if is_run_type(sender):
        _connect_run_checks_to(sender)


def connect_run_checks() -> None:
    """Connect both run checks to every concrete run type, and to no other model.

    They used to be connected with no sender, so they ran on every save of every model and
    returned at once for anything that is not a run row. A receiver with no sender counts for
    every sender, and `write_batch` buffers a batch only when no receiver would miss a signal its
    bulk writes do not send (req-grid-service-batch-setbased-21, rule 16), so those two would have
    kept every batch unbuffered. Connected per run type, no run row loses a check: every model is
    loaded before any app is ready, and a run type prepared later (a test's own model) is
    connected as its class is prepared. Called more than once, it connects nothing twice.
    """
    from django.apps import apps
    from django.db.models.signals import class_prepared, pre_save

    # The old connections, in a process that made them before this ran (a reloaded app config).
    for check in RUN_CHECKS:
        pre_save.disconnect(dispatch_uid=f"tap_cares.runs.{check.__name__}")
    for model in apps.get_models():
        if is_run_type(model):
            _connect_run_checks_to(model)
    class_prepared.connect(_connect_a_later_run_type, dispatch_uid="tap_cares.runs.connect_a_later_run_type")


# ---------------------------------------------------------------------------
# The `open_run` helper (req-tap-cares-run-helper). Its body lives beside the mop-up it shares the
# row lock and the conditional close with, in `tap_cares.run_lifecycle`; this module is the one
# plugins import, and it stays free of database imports because `tap_cares.models` imports it.
# ---------------------------------------------------------------------------


class _SelfOwner:
    """The `owner_job_id` an owner job opens itself with: its own id, minted by the open."""

    _instance: ClassVar[_SelfOwner | None] = None

    def __new__(cls) -> _SelfOwner:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "SELF"


#: Pass as `owner_job_id` to open a `SELF_OWNING` type as its own owner, in the one write that
#: creates it (req-tap-cares-run-node-5). Any other type naming itself is refused.
SELF = _SelfOwner()


class RunOpenRefused(ValueError):
    """`open_run` refused before any write: a bad owner, a self-owner it may not be, or a reserved field."""


class RunOverlapRefused(RunOpenRefused):
    """A type with `ALLOW_OVERLAP = False` already has an executing run (req-tap-cares-run-overlap)."""


#: The rule a component-owned run type breaks by declaring `ALLOW_OVERLAP` (owner ruling 2026-12-04, Q53a).
COMPONENT_OVERLAP_RULE = (
    "a run owned by a component job (a SELF_OWNING owner: a collection, emission or action job) takes its "
    "overlap from the component's declaration, not ALLOW_OVERLAP; remove ALLOW_OVERLAP from the type "
    "(req-tap-cares-run-overlap-3, owner ruling 2026-12-04 Q53a)"
)


def declares_allow_overlap(run_type: type[Any]) -> bool:
    """Whether `run_type` or a class between it and `RunMixin` sets `ALLOW_OVERLAP` itself.

    Inheriting `RunMixin`'s default is not a declaration; any class body that writes it is.
    """
    return any("ALLOW_OVERLAP" in vars(klass) for klass in run_type.__mro__ if klass is not RunMixin)


def owner_job_overlap_problem(run_type: type[Any]) -> str:
    """Why a `SELF_OWNING` type may not exist as declared, or "": an owner job is a component's job,
    so it may not declare `ALLOW_OVERLAP` (req-tap-cares-run-overlap-3)."""
    if is_run_type(run_type) and run_type.SELF_OWNING and declares_allow_overlap(run_type):
        return f"{run_type.__name__} declares ALLOW_OVERLAP: {COMPONENT_OVERLAP_RULE}"
    return ""


# The stamp's name, and its entry in a run-minted type's effective field declarations.
TAP_RUN_ID = "tap_run_id"
TAP_RUN_ID_CRUD_SCHEMA: dict[str, Any] = {"type": "string", "format": "uuid"}
#: The GRIFT issue code of a stamp refusal: a `RunMinted` node submitted through a run names a
#: `tap_run_id` that is not the submitting run's id (req-tap-cares-run-id-7).
RUN_STAMP_REFUSED = "run_stamp_refused"


class RunMinted(models.Model):
    """The declaration that a node type is a run's result: its nodes carry the run's id as `tap_run_id`.

    Inheriting this mixin is the whole declaration (req-tap-cares-run-id): core never decides it
    from a field's name, so a plugin's own `run_id`, of any type, means only what the plugin says.
    The mixin supplies the field, a plain indexed UUID and never a foreign key, and the plugin lists
    `tap_run_id` in the type's `NATURAL_KEY` beside whatever else identifies one result of a run.
    The plugin declares the stamp nowhere else: core adds it to a per-model copy of the type's
    `FIELD_CRUD_SCHEMA`, `CREATE_REQUIRED` and `REPLACE_REQUIRED` when the class is created, before
    anything reads them (req-tap-cares-run-id-16).

    TAP-IMPLEMENTS: req-tap-cares-run-id@b96a127e4315/dae1bf0bfc33 (surface) — the marker every core question about a
        run-minted type reads, the field it supplies, and the effective declarations composed from it.
    """

    tap_run_id = models.UUIDField(db_index=True)

    class Meta:
        abstract = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # Composed before the rest of the chain runs: `BaseModel.__init_subclass__` checks the
        # declarations and synthesizes SERVICE_CRUD_SCHEMA from them, whichever base is listed first.
        declared = cls.__dict__.get("FIELD_CRUD_SCHEMA")
        if "ENTITY_TYPE" in cls.__dict__ and isinstance(declared, dict):
            cls.FIELD_CRUD_SCHEMA = {**declared, TAP_RUN_ID: dict(TAP_RUN_ID_CRUD_SCHEMA)}  # type: ignore[attr-defined]
            create = list(getattr(cls, "CREATE_REQUIRED", None) or [])
            replace = list(cls.__dict__["REPLACE_REQUIRED"]) if "REPLACE_REQUIRED" in cls.__dict__ else None
            cls.CREATE_REQUIRED = create if TAP_RUN_ID in create else [*create, TAP_RUN_ID]  # type: ignore[attr-defined]
            if replace is not None:
                cls.REPLACE_REQUIRED = replace if TAP_RUN_ID in replace else [*replace, TAP_RUN_ID]  # type: ignore[attr-defined]
        super().__init_subclass__(**kwargs)


# The first field a core app supplies under the reserved prefix (req-grid-node-reserved-prefix-10):
# with this, `tap_grid.E008` accepts `tap_run_id` on a type that inherits the mixin and refuses it
# anywhere else, or redefined.
declare_supplied_field(RunMinted, TAP_RUN_ID)
# Written once, and stored as submitted whatever a model hook returns (req-tap-cares-run-id-10, -18).
declare_write_once_field(RunMinted, TAP_RUN_ID)


def is_run_minted(model: Any) -> bool:
    """Whether `model` is a run-minted type: it inherits `RunMinted` (req-tap-cares-run-id-6).

    The one test, everywhere core asks. Never a field's name.
    """
    return isinstance(model, type) and issubclass(model, RunMinted)


def mints(entity_type: str) -> bool:
    """Whether the registered type `entity_type` is run-minted; false for a type nothing registers."""
    from tap_grid.registry import get_model_class

    try:
        return is_run_minted(get_model_class(entity_type))
    except KeyError:
        return False  # an unknown type: the importer refuses it


def run_minted_problems(model: Any) -> list[str]:
    """Why a type that inherits `RunMinted` may not exist as declared (req-tap-cares-run-id-5).

    Reads the built class only. A `tap_run_id` overridden with a different field is not reported
    here: the reserved-prefix check refuses it (`tap_grid.E008`, req-grid-node-reserved-prefix-2).
    """
    from django.core.exceptions import FieldDoesNotExist

    from tap_grid.models import Edge

    if not is_run_minted(model) or model is RunMinted or getattr(getattr(model, "_meta", None), "abstract", True):
        return []
    label = f"{model.__module__}.{model.__qualname__}"
    problems: list[str] = []
    if issubclass(model, Edge):
        problems.append(f"{label} is an edge type and inherits RunMinted: only a node type is a run's result")
    if issubclass(model, RunMixin):
        problems.append(
            f"{label} inherits both RunMinted and RunMixin: a run node reaches its owner through owner_job_id "
            "and is not itself a run's result"
        )
    try:
        model._meta.get_field(TAP_RUN_ID)
    except FieldDoesNotExist:
        problems.append(
            f"{label} inherits RunMinted and removed its {TAP_RUN_ID} field: the mixin's field is the stamp, "
            "so remove the override"
        )
    key = getattr(model, "NATURAL_KEY", None)
    if not isinstance(key, (tuple, list)) or TAP_RUN_ID not in key:
        problems.append(
            f"{label} inherits RunMinted and does not list {TAP_RUN_ID} in its NATURAL_KEY: add it, beside "
            "whatever else identifies one result of a run"
        )
    return problems


class ForeignRunIdRefused(GriftRejectedError, ValueError):
    """A `RunMinted` node names a `tap_run_id` that is not the submitting run's; the whole submission was refused.

    Raised by a run handle's `submit_grift` under `on_rejection="abort"`; under `"return"` the
    result carries the same refusal as `run_stamp_refused` issues (req-tap-cares-run-id-13).
    """


class RunNotRunning(RuntimeError):
    """The run is no longer `running` (the mop-up closed it); its result batch was refused whole."""


def open_run(run_type: type[RunMixin], *, owner_job_id: Any, **fields: Any) -> RunHandle:
    """Open a run of `run_type` and return its handle; use it as a context manager to close it.

    `with open_run(RunType, owner_job_id=job_id, **fields) as run:` opens, yields the handle, and
    closes on the way out (req-tap-cares-run-helper). The open happens when this is called, so a
    run whose close belongs to another process (an owner job opened at kickoff, closed by its task)
    calls it without `with`, and that process closes it through `attach_run`. See
    `tap_cares.run_lifecycle.RunHandle` for the handle.
    """
    from tap_cares.run_lifecycle import open_run as _open_run

    return _open_run(run_type, owner_job_id=owner_job_id, **fields)


def attach_run(run_type: type[RunMixin], run_id: Any) -> RunHandle:
    """The handle of a run already opened, in the process that will close it; it writes nothing."""
    from tap_cares.run_lifecycle import attach_run as _attach_run

    return _attach_run(run_type, run_id)
