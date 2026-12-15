"""The workflow queue's pool: a required boot setting, outside the thread table (req-tap-cares-workflow-queue-1, Q128a).

Covers: the pool is read from TAP_WORKFLOW_POOL with no default; a missing or malformed value refuses; the thread
table is unchanged; the connection budget counts the workflow queue; and the production worker configuration serves
the queue at the declared pool.
"""

from __future__ import annotations

import inspect

import pytest
from django.conf import settings

from tap import serving

pytestmark = pytest.mark.spec("req-tap-cares-workflow-queue-1")


@pytest.mark.parametrize("raw", ["", "   ", None, "0", "-1", "2.5", "four"])
def test_a_missing_or_malformed_pool_refuses(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    monkeypatch.delenv(serving.WORKFLOW_POOL_ENV, raising=False)
    with pytest.raises(ValueError, match="TAP_WORKFLOW_POOL"):
        serving.workflow_pool(raw)


def test_the_declared_pool_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, " 4 ")
    assert serving.workflow_pool() == 4


def test_there_is_no_code_default() -> None:
    assert inspect.signature(serving.workflow_pool).parameters["raw"].default is None


def test_the_thread_table_is_unchanged_and_does_not_hold_the_pool() -> None:
    assert serving.WORKFLOW_QUEUE not in serving.QUEUE_THREADS
    assert serving.QUEUE_THREADS == {"preflight": 1, "scheduler": 1, "default": 3}


def test_the_workflow_queue_is_served_at_the_declared_pool() -> None:
    assert serving.queue_threads(4)[serving.WORKFLOW_QUEUE] == 4


def test_the_connection_budget_counts_the_workflow_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, "2")
    low = serving.connection_budget(web_workers=3, aliases=2)
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, "4")
    assert serving.connection_budget(web_workers=3, aliases=2) > low


def test_production_serves_the_workflow_queue_at_the_declared_pool() -> None:
    configured = {worker.queues[0]: worker.threads for worker in settings.STEADY_QUEUE.workers}
    assert configured[serving.WORKFLOW_QUEUE] == serving.workflow_pool()
    assert serving.WORKFLOW_QUEUE in settings.TASKS["default"]["QUEUES"]
