"""Core JS names no plugin's route (req-viz-info-window-row-link-2, tap#425, tap#996).

A plugin's page is the plugin's to declare — on its panel instance (`row_url_template`), its badge
set (`info_window.row_url_template`) or its nav rules — never a string literal in tap_viz / tap_web
JavaScript. On 2026-09-10 `info-window.js` was found carrying a hardcoded `/fedramp-ksi/finding`
route and `panel-table.js` a per-type map of ten plugin routes. Both are gone (2026-12-19): this
test fails on any absolute path literal in core static JS that is not a core route.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CORE_JS = [*(REPO / "tap_viz" / "static").rglob("*.js"), *(REPO / "tap_web" / "static").rglob("*.js")]

# Routes core itself owns. Anything else that starts with "/" is a plugin's.
CORE_PREFIXES = ("/object/", "/static/", "/api/", "/panel/", "/auth/", "/__", "/favicon")

_LITERAL = re.compile(r"""(["'`])(/[A-Za-z0-9_\-][^"'`\s]*)\1""")


def _strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"^\s*//.*$|(?<=\s)//(?!/)[^\n]*$", "", source, flags=re.M)


def _plugin_routes(source: str) -> set[str]:
    found: set[str] = set()
    for _, path in _LITERAL.findall(_strip_comments(source)):
        if path.startswith(CORE_PREFIXES) or path.startswith("//"):
            continue
        if "." in path.rsplit("/", 1)[-1] and "?" not in path:  # a file (x.svg, x.js), not a route
            continue
        found.add(path)
    return found


def test_core_js_names_no_plugin_route() -> None:
    seen: dict[str, set[str]] = {}
    for js in CORE_JS:
        routes = _plugin_routes(js.read_text(encoding="utf-8"))
        if routes:
            seen[str(js.relative_to(REPO))] = routes
    assert not seen, f"plugin route(s) hardcoded in core JS — declare them on the consumer instead: {seen}"


def test_info_window_runtime_carries_no_route_at_all() -> None:
    """The fedramp-ksi `finding_id` fallback is gone (tap#996): a row links only through a template."""
    source = (REPO / "tap_viz" / "static" / "tap_viz" / "js" / "runtime" / "info-window.js").read_text(encoding="utf-8")
    assert _plugin_routes(source) == set()
