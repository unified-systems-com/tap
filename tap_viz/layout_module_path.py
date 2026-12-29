"""The one form a layout module path takes (req-viz-layout-dual-mode-5).

A Layout's ``definition.js_file`` names a JavaScript file the browser imports and runs. It is a
relative path to a static file, written as the file sits in its package:

    <one or more segments>/static/<one or more segments ending in .js>

for example ``tap_plugin/aws_core/static/aws_core/js/projections/aws-estate.js`` or
``tap_viz/static/tap_viz/js/projections/overview.js``. A segment is one or more of the characters
``A-Z a-z 0-9 . _ -`` and is never ``.`` or ``..``. Nothing else is a module path: no scheme, no
leading ``/``, no ``\\``, no query or fragment, no percent-encoding, no whitespace, and no path
without a ``static`` segment.

The browser applies the same rule before it imports
(``tap_viz/static/tap_viz/js/runtime/layout-loader.js``, ``resolveLayoutUrl``); the two patterns are
kept identical by ``tap_viz/tests/test_layout_module_path.py``.

This module imports nothing from Django, so the version link (``tap_viz/model_links.py``) can use it.
"""

from __future__ import annotations

import re

_SEGMENT = r"(?!\.{1,2}/)[A-Za-z0-9._-]+"

#: The rule as a JSON Schema ``pattern`` (ECMA 262 syntax, which Python's ``re`` also reads).
#: ``(?![\s\S])`` is the end of the value: unlike ``$`` it does not also match before a final newline.
LAYOUT_MODULE_PATH_PATTERN = rf"^(?:{_SEGMENT}/)+static/(?:{_SEGMENT}/)*{_SEGMENT}\.js(?![\s\S])"

LAYOUT_MODULE_PATH_FORM = (
    "a relative static path, <package path>/static/<path>.js, whose segments use only "
    "A-Z a-z 0-9 . _ - and are never '.' or '..'"
)

_COMPILED = re.compile(LAYOUT_MODULE_PATH_PATTERN)


def is_layout_module_path(value: object) -> bool:
    """Whether ``value`` is a layout module path in the one accepted form."""
    return isinstance(value, str) and _COMPILED.match(value) is not None
