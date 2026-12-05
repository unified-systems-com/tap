"""A throwaway app that registers one agent tool from its ``ready()``, for the registration-order test.

``test_registry.TestAppDeclaredTools`` builds a fresh ``django.apps.registry.Apps`` with this app
before and after ``tap_ai`` (req-tap-ai-plugin-tools-7). It is never in ``INSTALLED_APPS``.
"""

from __future__ import annotations

from typing import Any

from django.apps import AppConfig

from tap_ai import registry
from tap_ai.registry import Tool, ToolClass, ToolResult

TOOL_NAME = "ai_order_probe.echo"


def _echo(inputs: dict[str, Any]) -> ToolResult:
    return ToolResult(output={"echo": inputs["text"]})


TOOL = Tool(
    name=TOOL_NAME,
    description="Echo the input text; registered by a test app to prove registration order does not matter.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["text"],
        "properties": {"text": {"type": "string", "description": "Text to echo."}},
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["echo"],
        "properties": {"echo": {"type": "string", "description": "The input's text."}},
    },
    capability="grid.read",
    tool_class=ToolClass.READ,
    fn=_echo,
)


class OrderProbeConfig(AppConfig):
    """Registers ``TOOL`` from ``ready()`` and records whether the registry was ready at that moment."""

    name = "tap_ai.tests"
    label = "ai_order_probe"
    registry_was_ready: bool | None = None

    def ready(self) -> None:
        type(self).registry_was_ready = registry._ready
        registry.register(TOOL, app=self)
