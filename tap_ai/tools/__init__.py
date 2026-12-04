"""The phase 1 agent tools (req-tap-ai-registry: "The phase 1 tools are tap_ai code too").

Each tool module declares its tools as :class:`tap_ai.registry.Tool` values; :func:`register_all`
adds them to the registry once, at app start. A tool calls the service functions of the app that
owns the data it reads and holds no data logic of its own.
"""

from __future__ import annotations

from tap_ai import registry

_registered = False


def register_all() -> None:
    """Register every phase 1 tool. Idempotent: ``AppConfig.ready`` may run more than once in tests."""
    global _registered
    if _registered:
        return
    from tap_ai.tools import dialect, grid, history, plugins, runs, searches

    for module in (grid, dialect, searches, history, runs, plugins):
        for tool in module.TOOLS:
            registry.register(tool)
    _registered = True
