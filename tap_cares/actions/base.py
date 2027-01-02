"""ActionBase: the abstract base of a tap_cares action (req-tap-cares-action-class).

An action is a unit of work that runs against the grid: the third schedulable component, beside the
collector and the emitter. It is registered with `register_action` at app `ready()`.

**The convention (req-tap-cares-action-shape).** An action is self-contained and inward-facing by
convention, not by code. Make it a processing step: its inputs are on the grid and its outputs go
to the grid or to TAP's own file store. When the work is to gather data the grid does not hold, the
first choice is a collector. When a result has to leave TAP, the first choice is an emitter. Core
does not check this and does not refuse an action that does otherwise; a plugin whose action makes
an outbound call says so in its own spec, with why the work is not a collector's or an emitter's.

A concrete action declares, in its own class body, every choice below. Registration refuses a class
that is missing one, or that makes both halves of a choice, naming each problem:

- ``ACTION_VERSION``: an integer of 1 or more, its authored version;
- ``DEADLINE``: a positive ``timedelta``, the bound on one run, chosen by the author with no core
  default;
- its run configuration: ``CONFIG_SCHEMA`` + ``CONFIG_SCHEMA_VERSION``, or
  ``RUN_CONFIGURATION = NOT_CONFIGURABLE`` (req-tap-cares-runconfig-schema);
- its secrets: ``SECRET_KINDS`` (kind -> the package path of its data schema, a schema object, or
  ``None``), or ``SECRETS = NO_SECRETS``;
- its self-test: ``self_test(cls, config)``, or ``SELF_TEST = NO_SELF_TEST``;
- ``OVERLAP_WITHIN_CONFIGURATION`` and ``OVERLAP_ACROSS_CONFIGURATIONS``
  (req-tap-cares-runconfig-concurrency).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from tap_cares.emitters.base import NO_SELF_TEST
from tap_cares.run_configuration import NO_SECRETS

if TYPE_CHECKING:
    from tap_cares.collectors.readiness import CollectorSelfTestResult

__all__ = ["NO_SECRETS", "NO_SELF_TEST", "ActionBase", "ActionConfig"]


@dataclass(frozen=True, slots=True)
class ActionConfig:
    """What one action run is given: its ids, its pinned configuration and its envelope's data.

    Frozen at the attribute level: the action cannot rebind a field mid-run
    (req-tap-cares-action-class-4). ``settings`` and ``secret_data`` are plain dicts, this run's own
    copies; changing one changes nothing stored and nothing another run sees. ``secret_data`` is
    the envelope data the run resolved and validated before any plugin code ran; it is ``{}`` when
    the configuration names no envelope, and it is never persisted.
    """

    action_entity_id: UUID
    action_job_entity_id: UUID
    run_configuration_entity_id: UUID
    run_configuration_history_id: int
    run_configuration_version: int
    settings: dict[str, Any]  # {} when the configuration is not_configurable
    secret_ref: str  # "" when the configuration names none
    secret_data: dict[str, Any] = field(repr=False)  # never printed (req-tap-cares-secrets-masker-3)
    # The configuration's dimension stamp at the pinned revision, dimension id to value. Core applies
    # it in the importer (req-tap-cares-runconfig-stamp-dimensions); the action cannot change it.
    stamp_dimensions: dict[str, str] = field(default_factory=dict)


class ActionBase(ABC):
    """Base class every registered action subclasses."""

    ACTION_VERSION: ClassVar[int]
    DEADLINE: ClassVar[timedelta]

    def __init__(self, config: ActionConfig) -> None:
        self.config = config

    @abstractmethod
    def act(self, ctx: Any) -> None:
        """Do the work: read the grid, write through ``ctx``, and report how the run went.

        Declare the run's scopes on ``ctx.report`` (or declare that it has none) before returning;
        a run that does neither concludes ``failed`` (req-tap-cares-action-execution-5).
        """

    @classmethod
    def self_test(cls, config: ActionConfig) -> CollectorSelfTestResult:
        """Check, without doing the work, that this configuration can run.

        Phase 3 of a run, after its claim, its configuration snapshot and its readiness check
        (req-tap-cares-action-execution), and the last phase of a ``self_test_only`` run. An action
        with nothing to check declares ``SELF_TEST = NO_SELF_TEST`` instead, and registration
        refuses a class that does neither.
        """
        raise NotImplementedError(f"{cls.__name__} implements no self_test and must declare SELF_TEST = NO_SELF_TEST")

    def on_abort(self, run: Any) -> None:  # noqa: B027 - optional hook, default no-op
        """Optional clean-up after the run was ended from outside (req-tap-cares-run-abort-cleanup).

        Called at most once per job, only when the run recorded an effect. It is called on a new
        instance built from what the abandoned run pinned: ``self.config`` holds that revision's
        settings and the envelope at the ``secret_ref`` the run recorded, not the configuration as
        it stands now (req-tap-cares-action-deadline-6). It must be idempotent and safe when the
        run's thread is still alive.

        ``run.effects`` lists what the run announced, one entry per effect, for a job created at
        model version 2 or later. A job written at version 1 and upgraded keeps its
        ``effects_recorded`` count and has an empty list, so the hook must tolerate a positive
        count with no entries: it then knows that the run left something behind, and not what.
        """
