"""The gated read operations the run-configuration pages call (req-tap-cares-runconfig-web).

Each authorizes `grid.read`, then applies the rules in `tap_cares.run_configuration_status`, which
says what each one means. None of them writes. Spec:
tap_cares/specs/spec-tap-cares-run-configuration.md (Web Surfaces).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet

from tap_auth.capabilities import READ_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_cares import run_configuration_status as rules
from tap_cares.models import RunConfiguration
from tap_cares.run_configuration_status import ConfigurationName, ConfigurationState, RunStatusSummary
from tap_cares.run_record import AdmissionRefusal
from tap_grid.caller_context import CallerContext


@requires_capability(READ_CAPABILITY)
def run_status(
    configurations: Iterable[RunConfiguration] | QuerySet[RunConfiguration],
    *,
    caller_context: CallerContext | None = None,
) -> dict[uuid.UUID, RunStatusSummary]:
    """Last success, last run status and failure streak per configuration (-web-5), keyed by id."""
    return rules.run_status_of(configurations)


@requires_capability(READ_CAPABILITY)
def runs_of_configuration(
    configuration: RunConfiguration, *, caller_context: CallerContext | None = None
) -> QuerySet[Any]:
    """Every job of `configuration`, newest first, refusals included, each with its revision (-web-1)."""
    return rules.runs_of(configuration)


@requires_capability(READ_CAPABILITY)
def configuration_revisions(
    configuration: RunConfiguration, *, caller_context: CallerContext | None = None
) -> QuerySet[Any]:
    """The configuration's history rows, oldest first, by `history_id` (-model-3)."""
    return rules.revisions_of(configuration)


@requires_capability(READ_CAPABILITY)
def configuration_state(
    configuration: RunConfiguration, *, caller_context: CallerContext | None = None
) -> ConfigurationState:
    """Valid, contradictory, awaits migration, newer than the code (-web-1, -schema-migration-7)."""
    return rules.state_of(configuration)


@requires_capability(READ_CAPABILITY)
def configuration_states(
    configurations: Iterable[RunConfiguration] | QuerySet[RunConfiguration],
    *,
    caller_context: CallerContext | None = None,
) -> dict[uuid.UUID, ConfigurationState]:
    """`configuration_state` for each configuration, keyed by its id."""
    return {c.entity_id: rules.state_of(c) for c in configurations}


@requires_capability(READ_CAPABILITY)
def admission_blocker(
    configuration: RunConfiguration, *, caller_context: CallerContext | None = None
) -> AdmissionRefusal | None:
    """The run a start would be refused behind now, or None (-web-3); advisory, lock-free."""
    return rules.blocker_of(configuration)


@requires_capability(READ_CAPABILITY)
def schedule_target(
    schedule: Any, *, caller_context: CallerContext | None = None
) -> tuple[RunConfiguration | None, Any, str]:
    """A schedule's run configuration, the collector, emitter or action it configures, and the problem if any.

    The non-raising form of the scheduler's own resolution: `(config, component, "")` when it
    resolves, else `(config or None, None, problem)` (req-tap-cares-runconfig-selection-1, -mode-switch-3).
    """
    return rules.resolve_schedule_target(schedule)


@requires_capability(READ_CAPABILITY)
def configurations_by_id(
    config_ids: Iterable[uuid.UUID | str], *, caller_context: CallerContext | None = None
) -> dict[uuid.UUID, ConfigurationName]:
    """Name, configurability and `deleted_at` per configuration id, retired configurations included (-web-4)."""
    return rules.names_of(config_ids)


@requires_capability(READ_CAPABILITY)
def schedule_active_runs(schedule: Any, *, caller_context: CallerContext | None = None) -> int:
    """How many runs this schedule triggered still occupy a slot: the scheduler's own overlap count."""
    return rules.active_runs_of(schedule)
