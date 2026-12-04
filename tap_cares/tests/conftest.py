"""Shared tap_cares test fixtures."""

from __future__ import annotations

from collections.abc import Iterator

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
