"""The workflow queue's pool: a required boot setting, outside the thread table (req-tap-cares-workflow-queue-1, Q128a).

Covers: the pool is read from TAP_WORKFLOW_POOL with no default; a missing or malformed value refuses; the thread
table is unchanged; the connection budget counts the workflow queue; and the production worker configuration serves
the queue at the declared pool.
"""

from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

from tap import serving

pytestmark = pytest.mark.spec("req-tap-cares-workflow-queue-1")  # the refusal and the syntax criteria


@pytest.mark.parametrize("raw", ["", "   ", None, "0", "00", "04", " 4 ", " 4", "4 ", "-1", "+4", "2.5", "four"])
def test_a_missing_or_malformed_pool_refuses(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    monkeypatch.delenv(serving.WORKFLOW_POOL_ENV, raising=False)
    with pytest.raises(ValueError, match="TAP_WORKFLOW_POOL"):
        serving.workflow_pool(raw)


def test_the_declared_pool_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, "4")
    assert serving.workflow_pool() == 4


ENTRYPOINT = Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh"


def _entrypoint_refuses(value: str) -> bool:
    """Run the entrypoint's own pool check (its `case` block, extracted) and say whether it refuses the value."""
    lines = ENTRYPOINT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('case "${TAP_WORKFLOW_POOL:-}" in'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "esac")
    script = 'emit_abort() { :; }\n' + "\n".join(lines[start : end + 1]) + "\necho ACCEPTED\n"
    # A static argv: bash reads the script under test from stdin, so no dynamic string reaches the command line.
    result = subprocess.run(
        ["bash", "-s"],
        input=script,
        env={"TAP_WORKFLOW_POOL": value, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    return "ACCEPTED" not in result.stdout


@pytest.mark.parametrize("value", ["", "0", "00", "04", " 4 ", " 4", "4 ", "-1", "+4", "2.5", "four"])
def test_the_entrypoint_and_python_refuse_the_same_values(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, value)
    with pytest.raises(ValueError):
        serving.workflow_pool()
    assert _entrypoint_refuses(value), f"the entrypoint accepted {value!r}, which Python refuses"


@pytest.mark.parametrize("value", ["1", "4", "10"])
def test_the_entrypoint_and_python_accept_the_same_values(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, value)
    assert serving.workflow_pool() == int(value)
    assert not _entrypoint_refuses(value), f"the entrypoint refused {value!r}, which Python accepts"


def test_there_is_no_code_default() -> None:
    assert inspect.signature(serving.workflow_pool).parameters["raw"].default is None


@pytest.mark.spec("req-tap-cares-workflow-queue-2")
def test_the_thread_table_is_unchanged_and_does_not_hold_the_pool() -> None:
    assert serving.WORKFLOW_QUEUE not in serving.QUEUE_THREADS
    assert serving.QUEUE_THREADS == {"preflight": 1, "scheduler": 1, "default": 3}


@pytest.mark.spec("req-tap-cares-workflow-queue-2")
def test_the_workflow_queue_is_served_at_the_declared_pool() -> None:
    assert serving.queue_threads(4)[serving.WORKFLOW_QUEUE] == 4


@pytest.mark.spec("req-tap-cares-workflow-queue-2")
def test_the_connection_budget_counts_the_workflow_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, "2")
    low = serving.connection_budget(web_workers=3, aliases=2)
    monkeypatch.setenv(serving.WORKFLOW_POOL_ENV, "4")
    assert serving.connection_budget(web_workers=3, aliases=2) > low


@pytest.mark.spec("req-tap-cares-workflow-queue-2")
def test_production_serves_the_workflow_queue_at_the_declared_pool() -> None:
    configured = {worker.queues[0]: worker.threads for worker in settings.STEADY_QUEUE.workers}
    assert configured[serving.WORKFLOW_QUEUE] == serving.workflow_pool()
    assert serving.WORKFLOW_QUEUE in settings.TASKS["default"]["QUEUES"]
