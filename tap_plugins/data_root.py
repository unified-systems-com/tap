"""The settings-free lookup of the plugin data volume root.

`tap_plugins/specs/spec-tap-plugin-data-directory.md`, `req-tap-plugin-datadir-root`. Inside Django the
root is ``settings.TAP_PLUGIN_DATA_ROOT``, read through ``tap_plugins.datadir._placement.volume_root``.
Outside Django it is this module: ``python -m tap.backup`` runs without settings so that it can capture
an instance whose application cannot start, and it needs to know where plugin data lives. The
variable's name and the read live here and in ``settings.py`` only (guard: plugin-data-root-resolution).

Stdlib-only and import-safe: this package's ``__init__`` loads nothing until a plugin asks. No default,
for the same reason as the setting: unset or empty means the plugin data volume is not enabled.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# TAP-KNOWN-DUPE(plugin-data-root): the in-Django partner lookup is the setting tap/settings.py projects,
# read through tap_plugins.datadir._placement.volume_root(). This side exists because settings-free
# callers cannot import settings. Editing this means putting eyes on the partner.
ENV_VAR = "TAP_PLUGIN_DATA_ROOT"

#: Names core reserves under a root and inside a plugin directory begin with this prefix
#: (`req-tap-plugin-datadir-provision`), apart from :data:`CACHE_TAG_FILENAME`. Defined here, the
#: stdlib-only side, so the provisioning code and the backup read one spelling.
RESERVED_PREFIX = ".tap-"
#: The description file core writes at the top of every plugin data directory.
DESCRIPTION_FILENAME = ".tap-plugin-dir.json"
#: The Cache Directory Tagging Specification's file name.
CACHE_TAG_FILENAME = "CACHEDIR.TAG"


def resolve(environ: Mapping[str, str] | None = None) -> Path | None:
    """The plugin data volume root from the environment, or None when unset or empty (no volume)."""
    raw = (os.environ if environ is None else environ).get(ENV_VAR) or ""
    return Path(raw) if raw else None


def consistent_copy_pattern_problem(pattern: Any) -> str | None:
    """Why *pattern* cannot name files in a plugin data directory, or None when it can.

    Shared by the manifest load and the backup's read of the description file, so the two cannot
    disagree about what a declaration may name.
    """
    if not isinstance(pattern, str) or not pattern:
        return "must be a non-empty string"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in pattern) or "\\" in pattern:
        return "holds a control character or a backslash"
    parts = pattern.split("/")
    if pattern.startswith("/") or any(part in ("", ".", "..") for part in parts):
        return "must be a relative path inside the directory, with no empty, '.' or '..' component"
    if any(part == "**" for part in parts):
        return "uses '**'; each pattern names one level per component"
    if parts[0].startswith(RESERVED_PREFIX) or parts[0] == CACHE_TAG_FILENAME:
        return "names a file core reserves in the directory"
    return None


__all__ = [
    "CACHE_TAG_FILENAME",
    "DESCRIPTION_FILENAME",
    "ENV_VAR",
    "RESERVED_PREFIX",
    "consistent_copy_pattern_problem",
    "resolve",
]
