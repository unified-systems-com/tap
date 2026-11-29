"""EmitterBase: the abstract base of a tap_cares emitter (req-tap-cares-v0-emitter).

An emitter sends data out of TAP. It is the collector's mirror: it is registered with
`register_emitter` at app `ready()`, materialized on the grid as an `Emitter` node by
`reconcile_emitter_nodes()`, and run only through `run_emission(...)`, which records an
`EmissionJob`. Core owns the registration, the arming, the run record, the deadline and the
per-attempt send record; the emitter owns its outbound work. Core ships no transport
(req-tap-cares-v0-emitter-16): an emitter makes its requests with what is on the instance or what
its plugin depends on.

A concrete emitter declares, in its own class body:

- ``EMITTER_VERSION``: an integer of 1 or more, its authored version (req-tap-cares-v0-emitter-20);
- ``DEADLINE``: a positive ``timedelta``, the overall bound on one run, chosen by the author with no
  core default or bound (req-tap-cares-v0-emitter-15);
- ``SECRET_KIND`` and ``SECRET_SCHEMA``: the envelope kind its configurations name, and the
  package path (``"package:relative/path.schema.json"``) of that kind's data JSON Schema
  (req-tap-cares-v0-emitter-7);
- its self-test: ``self_test(cls, config)``, the envelope-only liveness check, or
  ``SELF_TEST = NO_SELF_TEST`` (req-tap-cares-v0-emitter-27);
- its run-configuration choice, ``CONFIG_SCHEMA`` + ``CONFIG_SCHEMA_VERSION`` or
  ``RUN_CONFIGURATION = NOT_CONFIGURABLE``, and both overlap declarations
  (req-tap-cares-runconfig-schema-4, -concurrency-1).

Registration refuses a class missing any of them, naming each problem.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

if TYPE_CHECKING:
    from tap_cares.collectors.readiness import CollectorSelfTestResult
    from tap_cares.emission import EmissionContext
    from tap_cares.models import EmissionJob


class _NoSelfTest:
    """The declaration an emitter makes when it has no liveness check: ``SELF_TEST = NO_SELF_TEST``."""

    def __repr__(self) -> str:
        return "NO_SELF_TEST"


NO_SELF_TEST: Any = _NoSelfTest()


@dataclass(frozen=True, slots=True)
class EmitterConfig:
    """What one emitter run is given: its ids, its pinned configuration and its envelope's data.

    Frozen so the emitter cannot change it mid-run. ``secret_data`` is the envelope data the run
    resolved and validated against ``SECRET_SCHEMA`` before any plugin code ran; it is never
    persisted (req-tap-cares-v0-emitter-13).
    """

    emitter_entity_id: UUID
    emission_job_entity_id: UUID
    run_configuration_entity_id: UUID
    run_configuration_history_id: int
    run_configuration_version: int
    settings: dict[str, Any]  # {} when the configuration is not_configurable
    secret_ref: str
    secret_data: dict[str, Any] = field(repr=False)  # never printed (req-tap-cares-secrets-masker-3)


class EmitterBase(ABC):
    """Base class every registered emitter subclasses."""

    EMITTER_VERSION: ClassVar[int]
    DEADLINE: ClassVar[timedelta]
    SECRET_KIND: ClassVar[str]
    SECRET_SCHEMA: ClassVar[str]

    def __init__(self, config: EmitterConfig) -> None:
        self.config = config

    @abstractmethod
    def emit(self, ctx: EmissionContext) -> None:
        """Gather the payload, call ``ctx.record_send`` before each request attempt, make the
        request only when the permit proceeds, and report each outcome with ``ctx.record_outcome``.
        """

    @classmethod
    def self_test(cls, config: EmitterConfig) -> CollectorSelfTestResult:
        """Check, without sending anything, that this configuration's credential reaches its destination.

        Phase 1 of every run, and the whole of a ``self_test_only`` run (req-tap-cares-v0-emitter-27).
        Takes the run's `EmitterConfig`; returns a `CollectorSelfTestResult`, whose `runnable` decides
        whether the run goes on. An emitter with no check declares ``SELF_TEST = NO_SELF_TEST`` instead,
        and registration refuses a class that does neither.
        """
        raise NotImplementedError(f"{cls.__name__} implements no self_test and must declare SELF_TEST = NO_SELF_TEST")

    def on_abort(self, run: EmissionJob) -> None:  # noqa: B027 - optional hook, default no-op
        """Optional clean-up after the run was ended from outside (req-tap-cares-run-abort-cleanup).

        Called at most once per job, only when the mop-up closed it and it recorded a proceeding
        send. It must be idempotent and safe when the run's thread is still alive.
        """
