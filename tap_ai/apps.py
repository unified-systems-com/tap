"""tap_ai application configuration (req-tap-ai-app)."""

from __future__ import annotations

from django.apps import AppConfig


class TapAiConfig(AppConfig):
    """The core app that owns the agent tool registry, its tools and its adapters.

    TAP-IMPLEMENTS: req-tap-ai-app@93a6ceb7bb12/e3bbde33b4d1 (surface) —
        the installed core app; its ready() is where the registry and the phase 1 tools come up.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_ai"
    verbose_name = "TAP AI"

    def ready(self) -> None:
        """Register the phase 1 tools.

        Registration validates every declaration (described schemas, a known capability, the
        read class), so a malformed tool fails the process at start, not at its first call.
        """
        from tap_ai import tools

        tools.register_all()
