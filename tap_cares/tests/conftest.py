"""Shared tap_cares test fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap.pytest_harness import isolated_registry
from tap_cares.registry import _ACTION_NODE_METADATA, action_registry, collector_registry, register_action


@pytest.fixture
def isolate_collector_registry() -> Iterator[None]:
    """Snapshot + empty the collector registry for the test, restore on exit.

    Formerly copied in four test modules; the body is the harness's
    ``isolated_registry`` idiom applied to ``collector_registry``.
    """
    with isolated_registry(collector_registry):
        yield


@pytest.fixture
def actions() -> Iterator[None]:
    """Three registered test actions (`tap_cares.tests.fakes`), in a registry of their own.

    Registration only: no `Action` node exists until a test calls `reconcile_action_nodes()`.
    """
    from tap_cares.tests.fakes import ACTION_SCOPE, ConfigurableAction, FixedAction, OutboundAction

    saved = dict(_ACTION_NODE_METADATA)
    with isolated_registry(action_registry):
        register_action("conf", ConfigurableAction, scope=ACTION_SCOPE, name="Configurable", description="d")
        register_action("fixed", FixedAction, scope=ACTION_SCOPE, name="Fixed", description="d")
        register_action("outbound", OutboundAction, scope=ACTION_SCOPE, name="Outbound", description="d")
        yield
    _ACTION_NODE_METADATA.clear()
    _ACTION_NODE_METADATA.update(saved)


@pytest.fixture
def world() -> Iterator[Any]:
    """The action kit's registered, materialized actions (`tap_cares.tests.action_kit.action_world`)."""
    from tap_cares.tests.action_kit import action_world

    with action_world() as handle:
        yield handle


@pytest.fixture
def action_types(transactional_db: Any) -> Iterator[tuple[type[Any], type[Any], type[Any]]]:
    """The action kit's three test-local node types, for a transactional test."""
    from tap_cares.tests.action_kit import kit_types

    with kit_types() as types:
        yield types


@pytest.fixture
def held_enqueue(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Admit runs without executing their task: each enqueue's arguments are captured instead."""
    captured: list[tuple[str, ...]] = []

    class _Queued:
        id = ""

    class _Queue:
        @staticmethod
        def enqueue(*args: str) -> Any:
            captured.append(args)
            return _Queued()

    # The task object is frozen, so the name `run_action` enqueues through is replaced instead.
    monkeypatch.setattr("tap_cares.services.action.run_action_job", _Queue)
    return captured
