"""Shared fixtures for the run-inspect read (tap_cares.services.run_inspect, req-tap-ai-run-inspect).

No installed plugin ships a run-minted node type or a plugin run type yet, so both are built here,
registered for one test. Gryphon reads on the ``search_readonly`` connection, which sees only
committed rows and tables, so ``minted_types`` is transactional: it creates the tables committed
and drops them on the way out, before the transactional flush (``tap_grid/tests/test_history_scope.py``
creates a test-local type the same way, inside a transaction).

Used by ``tap_cares/tests/test_run_inspect.py`` and ``tap_ai/tests/test_tools.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast

import pytest
from django.apps import apps
from django.db import connection, models

from tap.pytest_harness import isolated_registry
from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_report import core_report
from tap_cares.runs import RunMixin
from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations
from tap_grid.models import BaseModel
from tap_grid.natural_key import KEYLESS, Keyless
from tap_grid.registry import _entity_model_registry

TRANSACTIONAL = pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])

MINTED_TYPE = "tap_grid__run_inspect_finding"
PROBE_RUN_TYPE = "tap_grid__run_inspect_probe_run"
SCOPE = "tap_cares.tests.runinspect"
_CLOCK = datetime(2026, 12, 1, tzinfo=UTC)


def forget_models(*model_names: str) -> None:
    for name in model_names:
        apps.all_models["tap_grid"].pop(name.lower(), None)
    apps.clear_cache()


@pytest.fixture
def minted_types(transactional_db: Any) -> Iterator[tuple[type[Any], type[Any]]]:
    """A run-minted node type (``run_id`` in its natural key) and a plugin-style run type.

    Their tables are created committed (Gryphon's connection must see them) and dropped on the way
    out, before the transactional flush runs.
    """
    saved = _entity_model_registry.all()
    created: list[type[Any]] = []
    try:

        class RunInspectFinding(BaseModel):
            ENTITY_TYPE: ClassVar[str] = MINTED_TYPE
            ENTITY_NAME: ClassVar[str] = "Run Inspect Finding"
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
                db_table = MINTED_TYPE

            def get_name(self) -> str:
                return self.name

        class RunInspectProbeRun(BaseModel, RunMixin):
            ENTITY_TYPE: ClassVar[str] = PROBE_RUN_TYPE
            ENTITY_NAME: ClassVar[str] = "Run Inspect Probe Run"
            NATURAL_KEY: ClassVar[Keyless] = KEYLESS
            NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
            TRACK_HISTORY: ClassVar[bool] = False
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {"name": {"type": "string", "minLength": 1}}

            name = models.CharField(max_length=255, blank=True, default="")

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = PROBE_RUN_TYPE

            def get_name(self) -> str:
                return self.name

        with connection.schema_editor() as editor:
            for model in (RunInspectFinding, RunInspectProbeRun):
                editor.create_model(model)
                created.append(model)
        yield RunInspectFinding, RunInspectProbeRun
    finally:
        if created:
            with connection.schema_editor() as editor:
                for model in created:
                    editor.delete_model(model)
        forget_models("RunInspectFinding", "RunInspectProbeRun")
        _entity_model_registry._reset_for_testing(saved)


class _Inspected(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()


@pytest.fixture
def run_configuration_id() -> Iterator[uuid.UUID]:
    """The seeded configuration of a not-configurable collector registered for this test."""
    from tap_cares.registry import collector_registry
    from tap_cares.run_record import configurations_of

    with isolated_registry(collector_registry):
        register_collector(key="inspected", cls=_Inspected, scope=SCOPE, name="inspected", description="run inspect")
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:inspected"))
        yield configurations_of(collector)[0].entity_id


PARTIAL_REPORT = core_report(
    summary="Two accounts asked, one answered",
    scopes=[
        {"kind": "account", "key": "a", "status": "complete"},
        {"kind": "account", "key": "b", "status": "failed", "reason": "scope_failed"},
    ],
    diagnostics=[("error", "1a2b", "ACCOUNT_UNREACHABLE", "account b did not answer", {"account": "b"})],
)


def closed_job(minute: int, *, configuration: uuid.UUID | None = None, **fields: Any) -> CollectionJob:
    """A closed, self-owning collection job concluded partial with `PARTIAL_REPORT`, at `minute`."""
    at = _CLOCK + timedelta(minutes=minute)
    values: dict[str, Any] = {
        "name": f"job {minute}",
        "description": "",
        "status": "complete",
        "conclusion": "partial",
        "conclusion_reason": "scope_partial",
        "report": PARTIAL_REPORT,
        "enqueued_at": at,
        "started_at": at,
        "finished_at": at + timedelta(seconds=30),
        "run_configuration_id": configuration,
        **fields,
    }
    job = CollectionJob.objects.create(**values)
    job.owner_job_id = job.entity_id
    job.save(update_fields=["owner_job_id"])
    return cast("CollectionJob", job)


def mint(run_id: uuid.UUID, name: str) -> str:
    """Create one run-minted node carrying `run_id`; returns its entity id."""
    from tap_grid.services import create_node

    created = create_node(MINTED_TYPE, {"name": name, "run_id": str(run_id)})
    assert created.success, created.errors
    return str(created.entity_id)
