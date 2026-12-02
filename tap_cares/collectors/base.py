"""CollectorBase — abstract base class for tap_cares collector implementations.

req-tap-cares-collector-module-class, req-tap-cares-run-report (spec-tap-cares-collector.md,
spec-tap-cares-run.md).

Concrete collector classes register with `collector_registry` via
`tap_cares.registry.register_collector`. The runtime resolves the registered class, builds a
CollectorConfig, instantiates with that config, and calls `run(ctx)`.

#### The run context

A collector reports through the `CollectionContext` core hands to `run(self, ctx)`, never through
attributes of its own: `ctx.report` takes its scopes, diagnostics, summary, counts, extension blocks
and an optional stated conclusion; `ctx.submit_grift` imports its data; `ctx.record_surface` /
`ctx.declare_no_surfaces` state its completeness; `ctx.confirm_account` names the account its
credential reached. The context lives in core's frame, so a run that raises still leaves core holding
everything it recorded, and core reads nothing off the instance after `run` returns or raises
(req-tap-cares-run-report-2, -3).

Every run declares its scopes (`ctx.report.declare_scopes([...])`) or that it has none
(`ctx.report.declare_no_scopes()`); a run that says neither fails (req-tap-cares-run-conclusion-2).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

from tap_cares.collectors.config import CollectorConfig
from tap_cares.collectors.readiness import (
    LIVE_CHECK_TIMEOUT_SECONDS,
    SELF_TEST_DEADLINE_SECONDS,
    CollectorSelfTestResult,
    check_pass,
)

if TYPE_CHECKING:
    from tap_cares.run_context import CollectionContext


class CollectorBase(ABC):
    """Abstract base for tap_cares collector implementations.

    Subclasses implement `run(ctx)` and report everything through the `CollectionContext` they are
    given; the instance carries only its `config`.
    """

    # Per-collector self-test latency budget (req-tap-cares-collector-self-test-12).
    # Defaults are the bounded-latency baseline; a collector that depends on an
    # external tool with unavoidable cold-start MAY raise these, but MUST
    # document the justification at the override site. Slower is acceptable
    # when it is controlled and non-hacky; never unbounded, never false-green.
    SELF_TEST_LIVE_CHECK_TIMEOUT_SECONDS: ClassVar[int] = LIVE_CHECK_TIMEOUT_SECONDS
    SELF_TEST_AGGREGATE_DEADLINE_SECONDS: ClassVar[int] = SELF_TEST_DEADLINE_SECONDS
    #: The falsifier budget a run of this collector gets when its Collector node sets none
    #: (req-grid-reconcile-verb-3). The sensible number depends on the source's economics, so a
    #: concrete collector overrides it; the base default is deliberately small.
    RECONCILE_BUDGET_DEFAULT: ClassVar[int] = 100

    def __init__(self, config: CollectorConfig) -> None:
        self.config = config

    @abstractmethod
    def run(self, ctx: CollectionContext) -> None:
        """Execute one collection, reporting through `ctx` (req-tap-cares-run-report).

        Declare the run's scopes (or that it has none) on `ctx.report`, submit data through
        `ctx.submit_grift`, and give each declared scope its terminal status. Do not mutate grid
        state through any other path.
        """
        ...

    @classmethod
    def self_test(cls, config: CollectorConfig) -> CollectorSelfTestResult:
        """Return collector readiness diagnostics for the configuration the run will use.

        Receives the same `CollectorConfig` the run gets: its settings and secret_ref
        (req-tap-cares-runconfig-self-test-1); core has already checked the configuration itself.
        Subclasses override this when they can validate configuration, credentials, local tools,
        or read-only upstream reachability. The base implementation only proves that a registered
        runner class exists.
        """
        return CollectorSelfTestResult.from_checks(
            [
                check_pass(
                    "RUNNER_REGISTERED",
                    "Collector runner is registered; no collector-specific self-test is defined.",
                )
            ],
            summary="Collector runner is registered.",
        )

    def on_abort(self, run: Any) -> None:  # noqa: B027 - optional hook, default no-op
        """Optional clean-up after one of this collector's run nodes was closed from outside.

        Called at most once per run node the mop-up abandons, and only when it recorded an effect
        (req-tap-cares-run-abort-cleanup). Must be idempotent and safe when the run was alive.
        """
