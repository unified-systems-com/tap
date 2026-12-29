"""The one form a layout module path takes (req-viz-layout-dual-mode-5).

A Layout's ``definition.js_file`` names a JavaScript file the browser imports and runs. It is a
relative path to a static file, written as the file sits in its package:

    <one or more segments, none of them "static">/static/<one or more segments ending in .js>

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

_SEGMENT = r"(?!\.{1,2}/)[A-Za-z0-9._-]+"

#: The rule as a JSON Schema ``pattern`` (ECMA 262 syntax, which Python's ``re`` also reads).
#: ``(?![\s\S])`` is the end of the value: unlike ``$`` it does not also match before a final newline.
#:
#: The segments before ``static`` may not themselves be ``static``, so the match commits to the FIRST
#: ``static`` segment, the one the loader cuts at, and there is one way to read any value. Without that,
#: a refused value holding many ``static`` segments was rescanned once per segment (quadratic work).
LAYOUT_MODULE_PATH_PATTERN = rf"^(?:(?!static/){_SEGMENT}/)+static/(?:{_SEGMENT}/)*{_SEGMENT}\.js(?![\s\S])"

LAYOUT_MODULE_PATH_FORM = (
    "a relative static path, <package path>/static/<path>.js, whose segments use only "
    "A-Z a-z 0-9 . _ - and are never '.' or '..'"
)

_SEGMENT_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def is_layout_module_path(value: object) -> bool:
    """Whether ``value`` is a layout module path in the one accepted form.

    The same rule as ``LAYOUT_MODULE_PATH_PATTERN``, read segment by segment in one pass and with no
    regular expression; ``tap_viz/tests/test_layout_module_path.py`` holds the two to the same answers.
    """
    if not isinstance(value, str) or not value.endswith(".js"):
        return False
    segments = value.split("/")
    if "static" not in segments:
        return False
    first_static = segments.index("static")
    if first_static == 0 or first_static == len(segments) - 1:
        return False
    for segment in segments:
        if not segment or segment in (".", "..") or not _SEGMENT_CHARACTERS.issuperset(segment):
            return False
    # The file's own name: at least one character before ".js".
    return len(segments[-1]) > len(".js")
