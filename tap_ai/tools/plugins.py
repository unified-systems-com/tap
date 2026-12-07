"""``plugins.list``: which plugins this instance loaded, and from what code (req-tap-ai-plugins).

The source is the install registry's report (``tap_plugins.report.get_plugin_report``, gated on
``plugins.read``), the same report ``manage.py plugins`` and the plugin-status panel show. The tool
projects it; it imports no plugin module to find anything out.

TAP-IMPLEMENTS: req-tap-ai-plugins@5a69e9936b06/cead1ffe7553 (surface) —
    plugins.list: slug, release, commit, install source and per-surface registrations from the install report.
"""

from __future__ import annotations

from typing import Any

from tap_ai.registry import Tool, ToolClass, ToolResult
from tap_auth.capabilities import READ_CAPABILITY

_SURFACES = ("models", "edges", "searches", "collectors", "emitters", "editors", "grift")


def _list(inputs: dict[str, Any]) -> ToolResult:
    from tap_plugins.report import get_plugin_report

    report = get_plugin_report()
    plugins = [
        {
            "slug": p["slug"],
            "name": p["name"],
            "distribution": p["distribution"],
            "release": p["version"],
            "commit": p["commit"],
            "source": p["source"],
            "mode": p["mode"],
            "loaded": bool(p["load_health"]["loaded"]),
            "registers": {surface: p["surfaces"][surface] for surface in _SURFACES},
            "depends_on": list(p["dependencies"]["depends_on"]),
        }
        for p in report["plugins"]
    ]
    return ToolResult(output={"plugins": plugins})


_COUNTS = {
    "type": "object",
    "description": "Declared count and, where it is checked, how many registered.",
}

PLUGINS_LIST = Tool(
    name="plugins.list",
    description=(
        "List the plugins this instance loaded: slug, release, the commit it was installed from, how it "
        "was installed, what it registers (types, Searches, collectors, emitters) and what it depends on. "
        "Use it to say which plugin version produced the data behind an answer."
    ),
    input_schema={"type": "object", "additionalProperties": False, "properties": {}},
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["plugins"],
        "properties": {
            "plugins": {
                "type": "array",
                "description": "Every loaded plugin, by slug.",
                "items": {
                    "type": "object",
                    "description": "One loaded plugin.",
                    "required": ["slug", "release", "commit", "source", "mode", "loaded", "registers"],
                    "properties": {
                        "slug": {"type": "string", "description": "The plugin's slug (its Django app label)."},
                        "name": {"type": "string", "description": "The plugin's display name."},
                        "distribution": {
                            "type": ["string", "null"],
                            "description": "The Python distribution it was installed as.",
                        },
                        "release": {"type": ["string", "null"], "description": "The installed release version."},
                        "commit": {
                            "type": ["string", "null"],
                            "description": "The commit it was installed from, when the install records one.",
                        },
                        "source": {
                            "type": "string",
                            "description": "Where it was installed from: git, a wheel, a local path, or unknown.",
                        },
                        "mode": {
                            "type": "string",
                            "description": "package (an installed release) or checkout (an editable working copy).",
                        },
                        "loaded": {
                            "type": "boolean",
                            "description": "Whether it loaded; a plugin that is not enabled is not loaded and not listed.",
                        },
                        "registers": {
                            "type": "object",
                            "description": "What it declares and registers, by surface.",
                            "properties": {
                                surface: {**_COUNTS, "description": f"Its {surface}: declared and registered counts."}
                                for surface in _SURFACES
                            },
                        },
                        "depends_on": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Plugin slugs it declares a dependency on.",
                        },
                    },
                },
            }
        },
    },
    capability="plugins.read",
    # build_report() reads EntityType, a table the ORM read guard protects with grid.read
    # (tap_grid/read_guard.py), so a caller holding plugins.read alone is refused by the guard.
    also_requires=(READ_CAPABILITY,),
    tool_class=ToolClass.READ,
    fn=_list,
)

TOOLS = (PLUGINS_LIST,)
