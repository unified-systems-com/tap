"""Web boot section — settings-time reader for the boot profile's ``web`` section (req-boot-web-section).

Mirrors ``tap_auth/boot.py``: reads ``boot/<profile>.boot.json`` with NO Django model
imports so ``tap/settings.py`` can fold the operator's landing decision into
``TAP_WEB_LANDING`` at import time. One declarative source (the profile) feeds both the
running server's settings and the boot command's post-population verification
(``tap_boot.orchestrator._phase_web``), which calls ``landing_from_section`` on the
profile it is booting rather than trusting the process's own settings.

The pair — ``landing_entity_id`` (identity) + ``landing_slug`` (asserted check) — rides
the boot-variable ladder key by key (env > profile > absent), so the result carries a
per-key provenance the boot record and the ``web.landing`` health probe report.
Contract: ``tap_web/specs/spec-web-page.md`` ``req-web-page-landing``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tap.boot_naming import profile_path
from tap.jsonfiles import JsonFileError, load_json_file
from tap.preboot import env_var_name, resolve_var

logger = logging.getLogger(__name__)

SECTION = "web"
KEY_ENTITY_ID = "landing_entity_id"
KEY_SLUG = "landing_slug"


def _profile_path(profile_id: str) -> Path:
    # Computed from this file's location (repo_root/tap_web/boot.py -> repo_root/boot/)
    # rather than settings.BASE_DIR: this runs DURING tap.settings import, where the
    # lazy settings object is still mid-initialization (the tap_auth precedent).
    repo_root = Path(__file__).resolve().parent.parent
    return profile_path(repo_root / "boot", profile_id)


def read_web_section(profile_id: str) -> dict[str, Any]:
    """Return the raw ``web`` section of ``boot/<profile_id>.boot.json`` ({} if absent).

    Tolerant by design — a malformed profile is the boot command's problem to surface
    loudly (schema validation there is the strict guard); settings-time reading must
    not crash the process on a bad file. Returns {} on any read/parse problem (logged).
    """
    if not profile_id:
        return {}
    path = _profile_path(profile_id)
    if not path.is_file():
        return {}
    try:
        data = load_json_file(path)
    except JsonFileError as exc:
        logger.warning("[d93a] could not read web section from %s: %s", path, exc)
        return {}
    section = data.get(SECTION)
    return section if isinstance(section, dict) else {}


def landing_from_section(section: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve the landing pair through the env > profile ladder; None when undeclared.

    TAP-IMPLEMENTS: req-boot-web-section@7ef946f55f18/7d87ccd2c77d (derivation) — the one place the
        profile's `web` pair becomes an effective value with provenance; settings and the
        boot's web phase both call it, so the running server and the verification cannot
        disagree about what was declared.

    Returns ``{"entity_id", "slug", "source": {"entity_id": <env|profile>, "slug": ...}}``.
    A pair with only one key present is returned as-is (the other value None) so the
    resolver reports it as *malformed* rather than this reader silently dropping it.
    """
    entity_id = resolve_var(SECTION, KEY_ENTITY_ID, profile_section=section, default=None)
    slug = resolve_var(SECTION, KEY_SLUG, profile_section=section, default=None)
    if entity_id.value is None and slug.value is None:
        return None
    return {
        "entity_id": entity_id.value,
        "slug": slug.value,
        "source": {"entity_id": entity_id.source, "slug": slug.source},
    }


def landing_for_settings(profile_id: str) -> dict[str, Any] | None:
    """``TAP_WEB_LANDING`` for ``tap/settings.py``: the resolved pair with provenance, or None."""
    return landing_from_section(read_web_section(profile_id) or None)


# --- Web branding (req-boot-web-branding) -------------------------------------------------
#
# The profile's ``web.branding`` block — ``{"name": ..., "glyph": {"plugin": ..., "path": ...}}`` —
# rides the same env > profile ladder as the landing pair. The ladder keys one flat name per
# value, so the nested block is flattened to the double-underscore spelling the env mapping
# already uses: ``TAP_BOOT_WEB__BRANDING__NAME`` / ``__GLYPH_PLUGIN`` / ``__GLYPH_PATH``.

KEY_BRAND_NAME = "branding__name"
KEY_BRAND_GLYPH_PLUGIN = "branding__glyph_plugin"
KEY_BRAND_GLYPH_PATH = "branding__glyph_path"

_PLUGIN_SLUG = re.compile(r"[a-z][a-z0-9_]*")
# One relative path of safe segments ending in .svg. A segment may not start with a dot, which
# excludes ``..`` and hidden files; the character class excludes backslash, colon (URL scheme,
# drive letter) and whitespace.
_GLYPH_PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*\.svg")


def glyph_pointer_problem(plugin: str, path: str) -> str | None:
    """Why ``plugin`` + ``path`` is not an acceptable glyph pointer, or None when it is.

    A glyph is a plugin slug plus a path relative to that plugin's static directory; never a URL,
    an absolute path or a path containing ``..`` (req-boot-web-branding-3).
    """
    if not _PLUGIN_SLUG.fullmatch(plugin):
        return f"glyph plugin {plugin!r} is not a plugin slug"
    if not _GLYPH_PATH.fullmatch(path):
        return f"glyph path {path!r} is not a relative .svg path (no URL, absolute path or '..')"
    return None


def _flatten_branding(section: dict[str, Any] | None) -> dict[str, Any] | None:
    block = (section or {}).get("branding")
    if not isinstance(block, dict):
        return None
    flat: dict[str, Any] = {}
    if "name" in block:
        flat[KEY_BRAND_NAME] = block["name"]
    glyph = block.get("glyph")
    if isinstance(glyph, dict):
        if "plugin" in glyph:
            flat[KEY_BRAND_GLYPH_PLUGIN] = glyph["plugin"]
        if "path" in glyph:
            flat[KEY_BRAND_GLYPH_PATH] = glyph["path"]
    return flat


def branding_from_section(section: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve ``web.branding`` through the env > profile ladder.

    TAP-IMPLEMENTS: req-boot-web-branding@fb07fc9cf72f/15121e641706 (derivation) — the one place the
        profile's ``web.branding`` block becomes effective values with provenance; the header (at
        request time) and the boot's web phase both call it. The three ``TAP_BOOT_WEB__BRANDING__*``
        variables win over the profile; the empty string counts as absent (resolve_var).

    Returns ``{"name", "glyph_plugin", "glyph_path", "source": {<key>: env|profile|default}}``; an
    absent value is None. Never raises: a non-string value is dropped (the schema is the strict guard).
    """
    flat = _flatten_branding(section)
    out: dict[str, Any] = {"source": {}}
    for field, key in (
        ("name", KEY_BRAND_NAME),
        ("glyph_plugin", KEY_BRAND_GLYPH_PLUGIN),
        ("glyph_path", KEY_BRAND_GLYPH_PATH),
    ):
        resolved = resolve_var(SECTION, key, profile_section=flat, default=None)
        value = resolved.value
        if isinstance(value, str):
            value = value.strip() or None
        else:
            value = None
        out[field] = value
        out["source"][field] = resolved.source if value is not None else "default"
    return out


def branding_for_profile(profile_id: str) -> dict[str, Any]:
    """Resolved branding for ``boot/<profile_id>.boot.json`` plus the environment; settings-free.

    The reader needs no Django and returns the defaults (all None), with a warning logged by
    ``read_web_section``, on a bad file (req-boot-web-branding-5).
    """
    return branding_from_section(read_web_section(profile_id) or None)


# --- Django admin (req-tap-auth-django-admin) ---------------------------------------------
#
# Whether ``/admin/`` is mounted. Off unless a layer turns it on: the owner chose off as the
# value when nothing declares it (Q150 a, 2026-12-15), an explicit exception to the rule that a
# choice is declared rather than defaulted (Q85c). On the ladder as the environment
# ``TAP_BOOT_WEB__DJANGO_ADMIN_ENABLED`` over the record's ``web.django_admin_enabled``. It lives in
# the ``web`` section, beside the other served-surface decisions, because declaring a ``web``
# section has no other effect at boot; an ``auth`` section would also apply the auth phase
# (providers, the last-admin invariant) to every record that only wanted admin on.

KEY_DJANGO_ADMIN = "django_admin_enabled"
_TRUE_WORDS = ("true", "1", "yes", "on")
_FALSE_WORDS = ("false", "0", "no", "off")
#: What the boot record holds in place of a value that was refused.
UNUSABLE_VALUE = "(unusable value, not recorded)"


@dataclass(frozen=True)
class DjangoAdmin:
    """Whether Django admin is mounted, the layer that decided it, and why a supplied value was refused."""

    enabled: bool
    #: ``env``, ``profile`` or ``default``.
    source: str
    #: Set when a layer supplied a value that is not a boolean; the admin then stays off.
    problem: str | None = None


def django_admin_from_section(section: dict[str, Any] | None) -> DjangoAdmin:
    """Resolve ``web.django_admin_enabled``: the environment over the record, off when neither sets it.

    A value that is not a boolean (the record) or a true or false word (the environment) is a
    problem, and the admin stays off: it is never read as on. Settings and the boot both call
    this, so the served URLConf and the boot's check cannot disagree.
    """
    resolved = resolve_var(SECTION, KEY_DJANGO_ADMIN, profile_section=section or {}, default=False)
    if resolved.source == "default":
        return DjangoAdmin(False, "default")
    value: Any = resolved.value
    if resolved.source == "env":
        text = str(value).strip().lower()
        value = True if text in _TRUE_WORDS else False if text in _FALSE_WORDS else None
    if isinstance(value, bool):
        return DjangoAdmin(value, resolved.source)
    layer = "the environment" if resolved.source == "env" else "the record"
    where = f"{env_var_name(SECTION, KEY_DJANGO_ADMIN)} or the record's {SECTION}.{KEY_DJANGO_ADMIN}"
    problem = f"{where}, set by {layer}, is not one of {', '.join((*_TRUE_WORDS, *_FALSE_WORDS))}"
    return DjangoAdmin(False, resolved.source, problem)


def django_admin_enabled_for_settings(profile_id: str) -> bool:
    """``TAP_DJANGO_ADMIN_ENABLED`` for ``tap/settings.py``. Tolerant: a refused value logs and stays off."""
    resolved = django_admin_from_section(read_web_section(profile_id))
    if resolved.problem:
        logger.warning("[76e0] Django admin stays off: %s", resolved.problem)
    return resolved.enabled


def record_django_admin(section: dict[str, Any] | None, record_variable: Callable[[str, str, Any, str], None]) -> None:
    """Hand the resolved Django admin setting to ``record_variable``, with the layer it came from."""
    resolved = django_admin_from_section(section)
    record_variable(
        SECTION, KEY_DJANGO_ADMIN, UNUSABLE_VALUE if resolved.problem else resolved.enabled, resolved.source
    )


def django_admin_problem(section: dict[str, Any] | None, *, echo: Callable[[str], None]) -> str | None:
    """Why the Django admin setting cannot be used (the boot refuses it), or None; says whether admin is mounted."""
    resolved = django_admin_from_section(section)
    if resolved.problem:
        return f"Django admin: {resolved.problem}"
    state = "mounted at /admin/" if resolved.enabled else "not mounted"
    echo(f"Django admin: {state} ({resolved.source})")
    return None
