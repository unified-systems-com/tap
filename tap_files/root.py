"""The settings-free lookup of the file store root.

`specs/spec-tap-file-store.md`, `req-tap-files-root`. Inside Django the root is
``tap_files.config.configured_root()``, which reads the setting ``settings.py`` projects from the
environment. Outside Django it is this module: ``python -m tap.backup`` runs without settings so that
it can capture an instance whose application cannot start, and it needs to know where the store is.
The variable's name and the read live here and nowhere else outside ``settings.py``
(guard: files-root-resolution).

Stdlib-only and import-safe. No default, for the same reason as the setting: unset or empty means the
file store is not enabled, and a default path would make "not configured" look like "configured".
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# TAP-KNOWN-DUPE(files-root): the in-Django partner lookup is the setting tap/settings.py projects,
# read through tap_files.config.configured_root(). This side exists because settings-free callers
# cannot import settings. Editing this means putting eyes on the partner.
ENV_VAR = "TAP_FILES_ROOT"


def resolve(environ: Mapping[str, str] | None = None) -> Path | None:
    """The file store root from the environment, or None when unset or empty (the store is not enabled).

    The settings-free partner of the one setting (`req-tap-files-root-1`, owner ruling Q344a); the
    derivation inside Django is ``tap_files.store.get_store`` through ``tap_files.config``.
    """
    raw = (os.environ if environ is None else environ).get(ENV_VAR) or ""
    return Path(raw) if raw else None


__all__ = ["ENV_VAR", "resolve"]
