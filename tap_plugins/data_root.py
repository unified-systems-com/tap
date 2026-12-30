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

# TAP-KNOWN-DUPE(plugin-data-root): the in-Django partner lookup is the setting tap/settings.py projects,
# read through tap_plugins.datadir._placement.volume_root(). This side exists because settings-free
# callers cannot import settings. Editing this means putting eyes on the partner.
ENV_VAR = "TAP_PLUGIN_DATA_ROOT"


def resolve(environ: Mapping[str, str] | None = None) -> Path | None:
    """The plugin data volume root from the environment, or None when unset or empty (no volume)."""
    raw = (os.environ if environ is None else environ).get(ENV_VAR) or ""
    return Path(raw) if raw else None


__all__ = ["ENV_VAR", "resolve"]
