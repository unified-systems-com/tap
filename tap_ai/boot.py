"""AI boot section: settings-time reader for the boot profile's ``ai`` section (req-boot-ai-section).

Mirrors ``tap_web/boot.py``: reads ``boot/<profile>.boot.json`` with NO Django model imports, so
``tap/settings.py`` can fold the operator's tool bounds into ``TAP_AI_BOUNDS`` at import time.
The profile declares them as::

    "ai": {"bounds": {"requests_per_window": 60, "window_seconds": 60,
                      "concurrent_calls": 4, "statement_timeout_ms": 30000}}

Each bound rides the boot-variable ladder key by key (``req-boot-variable-resolution``: flag > env >
profile > default; a flag is refused, the running server reads these), with env names flattened the way ``web.branding`` is:
``TAP_BOOT_AI__BOUNDS__REQUESTS_PER_WINDOW`` and so on. The last rung is ABSENT, never a value: a bound
neither the environment nor the profile sets stays unset (``req-tap-ai-bounds-1``, owner ruling
2026-12-07: "the right way to do it is in the boot profile").

This reader validates nothing. An environment value is coerced to an integer when it reads as one and
otherwise kept as the raw string, and a profile value is kept as written, so a bad value reaches
``tap_ai.bounds.configured()``, which refuses it loudly; nothing is dropped silently.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from tap.boot_naming import profile_path
from tap.jsonfiles import JsonFileError, load_json_file
from tap.preboot import resolve_var

logger = logging.getLogger(__name__)

SECTION = "ai"
BOUNDS_BLOCK = "bounds"
_KEY_PREFIX = f"{BOUNDS_BLOCK}__"

# The four bound names, spelled here rather than imported from tap_ai.bounds: that module reads
# django.conf.settings, which this settings-time reader must not touch. A test holds the two equal.
BOUND_KEYS: tuple[str, ...] = ("requests_per_window", "window_seconds", "concurrent_calls", "statement_timeout_ms")

_INTEGER = re.compile(r"[+-]?[0-9]+")


def _profile_path(profile_id: str) -> Path:
    # Computed from this file's location (repo_root/tap_ai/boot.py -> repo_root/boot/), not
    # settings.BASE_DIR: this runs DURING tap.settings import (the tap_web / tap_auth precedent).
    repo_root = Path(__file__).resolve().parent.parent
    return profile_path(repo_root / "boot", profile_id)


def read_ai_section(profile_id: str) -> dict[str, Any]:
    """Return the raw ``ai`` section of ``boot/<profile_id>.boot.json`` ({} if absent).

    Tolerant by design, like ``tap_web.boot.read_web_section``: a malformed profile is the boot
    command's to refuse (its schema validation is the strict guard); settings import must not crash
    on a bad file. Returns {} on any read or parse problem, with a warning.
    """
    if not profile_id:
        return {}
    path = _profile_path(profile_id)
    if not path.is_file():
        logger.warning("[6a1f] ai section not read: boot profile %s does not exist", path)
        return {}
    try:
        data = load_json_file(path)
    except JsonFileError as exc:
        logger.warning("[6a1e] could not read ai section from %s: %s", path, exc)
        return {}
    section = data.get(SECTION)
    return section if isinstance(section, dict) else {}


def _coerce_env(raw: Any) -> Any:
    """An environment value as an integer when it reads as one; otherwise the raw value, unchanged."""
    if isinstance(raw, str) and _INTEGER.fullmatch(raw.strip()):
        try:
            return int(raw.strip())
        except ValueError:  # past Python's int-digit limit: keep it raw, so configured() refuses it loudly
            return raw
    return raw


def bounds_from_section(section: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve ``ai.bounds`` through the env > profile ladder, key by key; absent means unset.

    TAP-IMPLEMENTS: req-boot-ai-section@fba57798b3d6/62c39f478d6a (derivation) — the one place the
        profile's ``ai.bounds`` block and the ``TAP_BOOT_AI__BOUNDS__*`` variables become effective
        tool bounds with provenance; settings and the boot record both call it.

    Returns ``{"bounds": {<name>: <value>}, "source": {<name>: env|profile|default}}``. ``bounds``
    holds only the bounds that are set; a bound with source ``default`` is unset and absent from it.
    A key in the profile's block that is not one of the four is carried into ``bounds`` as written
    (source ``profile``), so ``tap_ai.bounds.configured()`` refuses it rather than this reader
    dropping it.
    """
    present = BOUNDS_BLOCK in (section or {})
    raw_block = (section or {}).get(BOUNDS_BLOCK)
    if present and not isinstance(raw_block, dict):
        # A present block that is not an object is kept visible under its own name, so configured() refuses it
        # loudly ("unknown bound 'ai.bounds'") and an environment override cannot hide it (req-boot-ai-section).
        return {"bounds": {f"{SECTION}.{BOUNDS_BLOCK}": raw_block}, "source": {f"{SECTION}.{BOUNDS_BLOCK}": "profile"}}
    block = raw_block or {}
    flat = {f"{_KEY_PREFIX}{name}": value for name, value in block.items()}
    bounds: dict[str, Any] = {}
    source: dict[str, str] = {}
    for name in BOUND_KEYS:
        resolved = resolve_var(SECTION, f"{_KEY_PREFIX}{name}", profile_section=flat, default=None)
        source[name] = resolved.source
        if resolved.source == "env":
            bounds[name] = _coerce_env(resolved.value)
        elif resolved.source == "profile":
            bounds[name] = resolved.value
    for name, value in block.items():
        if name not in BOUND_KEYS:
            bounds[name] = value
            source[name] = "profile"
    return {"bounds": bounds, "source": source}


def bounds_for_settings(profile_id: str) -> dict[str, Any]:
    """The resolved bounds for ``tap/settings.py``: ``bounds_from_section`` on the active profile."""
    return bounds_from_section(read_ai_section(profile_id) or None)
