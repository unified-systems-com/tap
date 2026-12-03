"""Progress of a run in flight, published as it changes (req-tap-cares-run-progress).

TAP-IMPLEMENTS: req-tap-cares-run-progress@3289170f904a/b4f9fd6bf85b (derivation) — the one place a run's progress is written,
    read and cleared.

A collector or emitter reports through `ctx.report` while it runs: it declares its scopes, gives
each one a terminal status, and sets counts. The report is written once, at the seal. This module
lets the scope completions and counts leave the worker before then, so a page can say how far a
running run has got.

Owner rulings (cares-config Q54, 2026-12-02):

- the store is TAP's existing default cache (Django's DatabaseCache, table ``tap_cache``), keyed
  by run id, so no migration (Q54b);
- the report publishes on every ``scope_done`` and ``count`` call, with no batching interval; any
  rate is chosen after measuring the largest real run (Q54c).

The rules this module keeps:

- **Advisory, never the record.** Progress is never the report's source and is never written to
  the run row (the Kubernetes Lease split, KEP-589). The sealed report replaces it at the close.
- **A failure here never fails a run.** Every cache error is logged and swallowed.
- **No expiry of our own.** The entry is stored without a timeout and cleared when the run closes.
  A reader shows it only while the run's row is ``running``, so an entry outliving its run (the
  mop-up closed a worker that kept publishing) is never shown; the cache's own cull removes it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

_KEY_PREFIX = "tap_cares:run_progress:"


def _key(run_id: str) -> str:
    return f"{_KEY_PREFIX}{run_id}"


def publisher(run_id: str) -> Callable[[dict[str, Any]], None]:
    """The `on_progress` hook for one run: writes each snapshot the report hands it."""

    def write(snapshot: dict[str, Any]) -> None:
        publish(run_id, snapshot)

    return write


def publish(run_id: str, snapshot: dict[str, Any]) -> None:
    """Store `snapshot` as the run's progress; a cache failure is logged, never raised."""
    from django.core.cache import cache

    try:
        cache.set(_key(str(run_id)), snapshot, timeout=None)
    except Exception as exc:  # noqa: BLE001 — progress is advisory; no cache error may reach the run
        logger.warning("[4e17] run %s: progress not published (%s)", run_id, type(exc).__name__)


def read(run_id: str) -> dict[str, Any] | None:
    """The run's last published progress, or None when there is none or the cache can't be read."""
    from django.core.cache import cache

    try:
        value = cache.get(_key(str(run_id)))
    except Exception as exc:  # noqa: BLE001 — a reader falls back to "running" without progress
        logger.warning("[b52c] run %s: progress not readable (%s)", run_id, type(exc).__name__)
        return None
    return value if isinstance(value, dict) else None


def clear(run_id: str) -> None:
    """Drop the run's progress once it has closed; a cache failure is logged, never raised."""
    from django.core.cache import cache

    try:
        cache.delete(_key(str(run_id)))
    except Exception as exc:  # noqa: BLE001 — the reader ignores entries of closed runs anyway
        logger.warning("[c9a3] run %s: progress not cleared (%s)", run_id, type(exc).__name__)
