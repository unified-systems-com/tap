"""tap_ai application configuration (req-tap-ai-app)."""

from __future__ import annotations

from django.apps import AppConfig


class TapAiConfig(AppConfig):
    """The core app that owns the agent tool registry, its tools and its adapters.

    TAP-IMPLEMENTS: req-tap-ai-app@652d43836bfb/8d63fd55ba9c (surface) —
        the installed core app; its ready() is where the registry and the phase 1 tools come up.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_ai"
    verbose_name = "TAP AI"

    def ready(self) -> None:
        """Mark the registry ready, applying what other apps queued, then register tap_ai's own tools.

        Registration validates every declaration (described schemas, a known capability, the
        read class), so a malformed tool fails the process at start, not at its first call. An
        app ordered before tap_ai registered into a queue; ``mark_ready`` applies it here
        (req-tap-ai-plugin-tools, owner ruling 2026-12-04, Q44b).
        """
        from tap_ai import registry, tools

        registry.mark_ready()
        tools.register_all(self)
