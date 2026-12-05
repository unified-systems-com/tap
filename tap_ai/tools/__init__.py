"""The phase 1 agent tools that ``tap_ai`` still registers itself (req-tap-ai-registry).

Each tool module declares its tools as :class:`tap_ai.registry.Tool` values; :func:`register_all`
adds them to the registry once, at app start, as app ``tap_ai``. A tool calls the service
functions of the app that owns the data it reads and holds no data logic of its own.

Any other app declares and registers its own tools from its own ``ready()``
(req-tap-ai-plugin-tools; ``tap_health.agent_tools`` is the first). Moving these modules to the
apps that own their data is a follow-up (owner ruling 2026-12-04, Q44c).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tap_ai import registry

if TYPE_CHECKING:
    from django.apps import AppConfig

_registered = False


def register_all(app: AppConfig) -> None:
    """Register every tool ``tap_ai`` declares, as ``app``.

    Idempotent: ``AppConfig.ready`` may run more than once in tests.
    """
    global _registered
    if _registered:
        return
    from tap_ai.tools import dialect, grid, history, plugins, runs, searches

    for module in (grid, dialect, searches, history, runs, plugins):
        for tool in module.TOOLS:
            registry.register(tool, app=app)
    _registered = True
