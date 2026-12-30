"""The version links of ``tap_viz``'s types (``req-grid-entity-model-version`` rules 9 to 17).

Read by ``tap_grid.version_links``. A step takes what one record asserts at version N and returns it
at N+1, and never imports a model.
"""

from __future__ import annotations

from typing import Any

from tap_grid.version_links import RecordRefused, Step, TypeLinks
from tap_viz.layout_module_path import LAYOUT_MODULE_PATH_FORM, is_layout_module_path


def _layout_2(record: dict[str, Any]) -> dict[str, Any]:
    """layout 1 -> 2: ``definition.js_file`` takes one form (req-viz-layout-dual-mode-5).

    Nothing is rewritten. A record that names no module, or names one in the accepted form, carries
    over as it is. Any other value is refused by name: there is no safe path to turn it into.
    """
    definition = record.get("definition")
    if isinstance(definition, dict) and "js_file" in definition:
        js_file = definition["js_file"]
        if not is_layout_module_path(js_file):
            raise RecordRefused(f"layout definition.js_file {js_file!r} is not {LAYOUT_MODULE_PATH_FORM}")
    return record


LINKS: dict[str, TypeLinks] = {
    # 2: definition.js_file is a relative static path and nothing else (req-viz-layout-dual-mode-5).
    "layout": TypeLinks(
        {
            2: Step(
                _layout_2,
                may_refuse="a record whose definition.js_file is not a relative static path in the accepted form",
            ),
        }
    ),
}
