"""Settings-free pre-boot stage: install package-mode plugins, snapshot the DB.

This module runs in ``docker/entrypoint.sh`` BEFORE Django reads settings — it is
what *generates* ``TAP_PLUGINS`` (which settings then consumes), so it cannot be a
Django app or a ``manage.py`` command. It is deliberately import-safe and
``django``-free (`req-boot-preboot-1`): it reads the boot profile as plain JSON and
talks to the environment directly. ``tap_boot`` owns the profile *contract*
(the schema + the population reader); ``tap/`` *executes* the pre-Django phases —
the Kubernetes ``initContainers`` shape (`req-boot-preboot-2`).

Order (`req-boot-preboot`): resolve the snapshot switch → install the profile's
``install`` plugins (idempotent) → discover their entry points into ``TAP_PLUGINS``
→ static coherence guard → pre-migrate snapshot. Any failure is fatal and aborts
before ``migrate`` runs, leaving the database untouched (`req-boot-preboot-4`).

CLI: ``python -m tap.preboot --profile <id>``. Human/progress output goes to
stderr; the single ``TAP_PLUGINS`` value is printed to stdout (last line) so the
entrypoint can capture it with ``TAP_PLUGINS="$(python -m tap.preboot ...)"``.

Spec: specs/spec-tap-boot-v0.md (`req-boot-preboot`, `req-boot-install-section`,
`req-boot-snapshot`, `req-boot-variable-resolution`, `req-boot-idempotent-3`).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from tap import boot_settings, git_pin, plugin_deps, product_image
from tap.boot_naming import profile_not_found_message, profile_path, step_enabled
from tap.flaws import HANDLING_OBSERVE_CONTINUE, AppFlaw, InstanceFlaw
from tap.git_pin import (
    COMMIT_SHA_PATTERN,
    TAG_MATCHES,
    TAG_NOT_OBSERVABLE,
    TagCheck,
    check_pin,
    detail_looks_like_auth_failure,
)
from tap.install_credentials import check as check_install_credentials
from tap.install_credentials import unsatisfied_message
from tap.logging import abort, configure_script_logging
from tap.plugin_identity import NAMESPACE_PACKAGE as NAMESPACE_PACKAGE
from tap.plugin_identity import (
    SLUG_ALPHABET_PATTERN,
    dist_names_for_slug,
    installed_plugin_dist_name,
    legacy_dist_name_for_slug,
    valid_slug,
)
from tap.plugin_identity import TAP_PLUGINS_ENTRY_POINT_GROUP as TAP_PLUGINS_ENTRY_POINT_GROUP
from tap.plugin_identity import dist_name_for_slug as dist_name_for_slug
from tap.plugin_source_auth import GitCredential, SourceAuthError, git_askpass_env, resolve_git_credential

logger = logging.getLogger(__name__)

# Narrow, declared public surface. pre-boot is an un-gateable Family-B layer
# (spec-service-layer-boundary): it runs before Django/settings and before the
# capability system exists, so it cannot be gated — its defense is a small, explicit
# public surface. `__all__` is that surface; the public-surface ceiling ratchet
# (tap/guards/public_surface.py) freezes it and only lets it shrink. It lists what an
# external module genuinely imports (settings → discover_entry_points; tap_plugins →
# dist_name_for_slug / NAMESPACE_PACKAGE / TAP_PLUGINS_ENTRY_POINT_GROUP /
# direct_url_vcs_rev, the one PEP 610 rev derivation shared with tap_plugins.report) plus the CLI
# orchestration entry (run_preboot / main) and the fatal-condition contract
# (PrebootError), plus the boot-variable resolver trio (ResolvedVar / env_var_name /
# resolve_var) — the shape req-boot-variable-resolution-4 reserved for post-Django
# reuse, consumed by tap_boot's collector-preflight toggle (req-boot-obs-preflight) —
# plus resolve_schema_from_models, which the cold-boot gate imports to make the same
# schema choice the entrypoint makes (req-boot-schema-from-models-2).
# Every other helper — install, is-satisfied, uv-install-args, the
# identity / reconciliation / dependency / coherence guards, snapshot — is `_`-sealed.
# Leaked surface is zero; the ceiling ratchet holds it there.
__all__ = [
    "PrebootError",
    "ResolvedVar",
    "env_var_name",
    "resolve_var",
    "resolve_schema_from_models",
    "NAMESPACE_PACKAGE",
    "TAP_PLUGINS_ENTRY_POINT_GROUP",
    "dist_name_for_slug",
    "direct_url_vcs_rev",
    "discover_entry_points",
    "resolved_plugin_app_configs",
    "run_preboot",
    "main",
]

# Repo root = the directory that holds `tap/` and `boot/`. tap/preboot.py lives at
# <root>/tap/preboot.py, so two parents up is the root. Settings-free — no BASE_DIR.
REPO_ROOT = Path(__file__).resolve().parent.parent

# --- Build-baked plugin transition set ---------------------------------------
# Plugins still hardcoded in settings.INSTALLED_APPS (not yet package-mode). The
# static coherence guard treats these as "available" without an `install` entry so
# a legacy profile whose population names build-baked plugins still passes.
#
# EMPTY as of 2026-07-02: the initial plugin migration is COMPLETE. Every shipped
# plugin (the samsite set + gryphon_playground) is package-mode (`tap_plugin.<slug>`),
# installed via a profile `install` section and discovered through its `tap.plugins`
# entry point. No plugin is hardcoded in INSTALLED_APPS anymore, so this set is empty
# (a future re-introduced build-baked plugin would re-add its slug here). Kept honest
# against settings by tap/tests/test_preboot.py::test_build_baked_matches_installed_apps
# (which now asserts the empty set equals zero hardcoded `plugins.*` INSTALLED_APPS entries).
BUILD_BAKED_PLUGIN_SLUGS: frozenset[str] = frozenset()

# TAP_PLUGINS_ENTRY_POINT_GROUP / NAMESPACE_PACKAGE / dist_name_for_slug are DEFINED in
# tap/plugin_identity.py (stdlib-only) and re-exported above, so the conformance gate can
# import them without pulling this module's Django-bearing dependency chain. They remain
# part of this module's public surface — callers need not care where they live.


class PrebootError(Exception):
    """Raised on any fatal pre-boot condition. Aborts the standup before migrate."""


class _BootSettingValueError(PrebootError):
    """A boolean boot setting given a value that is not a boolean word (`req-boot-offline-bool-values`).

    A PrebootError, so pre-boot aborts on it; the boot, which resolves through the same function,
    turns it into its own abort.
    """


# =============================================================================
# Boot-variable resolution (req-boot-variable-resolution)
# =============================================================================


@dataclass(frozen=True)
class ResolvedVar:
    """A resolved boot variable plus the provenance of the winning value."""

    value: Any
    source: str  # "flag" | "env" | "profile" | "default"


def env_var_name(section: str, key: str) -> str:
    """Systematic env mapping ``TAP_BOOT_<SECTION>__<KEY>`` (`req-boot-variable-resolution-2`).

    One setting keeps a name that predates the rule (``TAP_BOOT_PROFILE``); `tap.boot_settings` holds it.
    """
    return boot_settings.env_name(section, key)


def _strict_bool(section: str, key: str, raw: object, layer: str) -> bool:
    """The boolean ``raw`` means, or _BootSettingValueError naming the setting, the layer and the value.

    A word that is neither a true nor a false word is refused, never read as false: a typo such as
    ``ture`` must not silently turn a safety setting off (`req-boot-offline-bool-values-1`, `-2`). A flag
    or the environment is text, so it takes the boolean words. The record is JSON read before its schema
    is checked, so it takes only a JSON true or false: a string there, even ``"false"``, is refused rather
    than allowed to switch a safety setting off on a record the schema would reject.

    The refusal shows the value as given (owner ruling Q400): a string, a number or null. An object or list
    is named by its JSON type only, so a configuration block pasted into a boolean field stays out of the log.

    TAP-IMPLEMENTS: req-boot-offline-bool-values@b7f6f94a976b/082fa7b8793b (enforcement) — every layer of a
        boolean setting resolved through ``resolve_var`` passes here, so no layer reads an unknown word as false.
    """
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and layer != "profile":
        meant = boot_settings.bool_word(raw)
        if meant is not None:
            return meant
    declared = boot_settings.setting(section, key)
    record = declared.record if declared else f"{section}.{key}"
    where = {
        boot_settings.SOURCE_FLAG: f"the flag --set {section}.{key}",
        "env": f"the environment variable {env_var_name(section, key)}",
        "profile": f"the record's {record}",
    }[layer]
    if isinstance(raw, (dict, list)):
        shown = f"a JSON {'object' if isinstance(raw, dict) else 'array'}"
    elif raw is None:
        shown = "null"
    else:
        shown = repr(raw)
    wanted = (
        "the record takes a JSON true or false"
        if layer == "profile"
        else f"which is not one of {', '.join(boot_settings.BOOL_WORDS)}"
    )
    raise _BootSettingValueError(f"{section}.{key}: {where} is {shown}, {wanted}")


def resolve_var(
    section: str,
    key: str,
    *,
    profile_section: dict[str, Any] | None,
    default: Any,
    is_bool: bool = False,
) -> ResolvedVar:
    """Resolve a boot variable by the precedence ladder (`req-boot-variable-resolution-1`).

    TAP-IMPLEMENTS: req-boot-variable-resolution@ed4d941dc5e0/bf9b7371a6d3 (derivation) — the one function every boot setting
        is resolved by: a flag over the environment over the record, with the source of the winner.

    Precedence: flag > env > profile > default. The flag layer is the flags the running command put
    in force (`tap.boot_settings.flags_in_force`), already checked against the settings table, so a
    flag exists here only for a setting this command reads.
    Resolve-once: this returns a single effective value plus its source so the caller
    records it (no silent profile divergence, `req-boot-variable-resolution-3`).
    """
    raw_flag = boot_settings.flag_value(section, key)
    if raw_flag is not None:
        flag_value = _strict_bool(section, key, raw_flag, boot_settings.SOURCE_FLAG) if is_bool else raw_flag
        return ResolvedVar(flag_value, boot_settings.SOURCE_FLAG)

    env_name = env_var_name(section, key)
    raw_env = os.environ.get(env_name)
    # An empty/whitespace-only env value means "unset" — docker-compose materializes
    # an unmapped ${VAR:-} as "" in the container, and that must NOT read as a real
    # override (else a prod standup that leaves the var unset would parse "" as False
    # and silently disable the snapshot). Fall through to profile/default.
    if raw_env is not None and raw_env.strip() != "":
        value = _strict_bool(section, key, raw_env, "env") if is_bool else raw_env
        return ResolvedVar(value, "env")

    if profile_section is not None and key in profile_section:
        raw_profile = profile_section[key]
        return ResolvedVar(_strict_bool(section, key, raw_profile, "profile") if is_bool else raw_profile, "profile")

    return ResolvedVar(default, "default")


# =============================================================================
# Profile reading (plain JSON, settings-free — req-boot-install-section-2)
# =============================================================================


def _boot_dir() -> Path:
    return REPO_ROOT / "boot"


def _read_profile(profile_id: str) -> dict[str, Any]:
    """Read ``boot/<profile_id>.boot.json`` as plain JSON (no Django, no schema).

    Pre-boot only needs the ``install`` section; it is consumed here as plain JSON
    before settings exist, not by a ``req-boot-sections`` handler (`req-boot-install-section-2`).
    Schema validation is the Django-side ``tap_boot.profile`` reader's job at boot.
    """
    path = profile_path(_boot_dir(), profile_id)
    if not path.is_file():
        raise PrebootError(profile_not_found_message(_boot_dir(), profile_id))
    try:
        with open(path, "rb") as fh:
            data: dict[str, Any] = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise PrebootError(f"boot profile '{profile_id}' unreadable: {exc}") from exc
    return data


def _reject_malformed_slug(slug: object, *, where: str) -> str:
    """Return *slug* if it is well-formed, else abort pre-boot.

    Pre-boot reads the profile as PLAIN JSON — no schema, by design, because it runs
    before Django exists (`req-boot-preboot-1`). The schema's ``pattern`` therefore
    guards the Django-side reader and the author-time validator, and cannot guard this
    path; the profile's slugs reach subprocess argument lists, log records and
    distribution-name derivation here, earlier than any validation used to happen.

    So the alphabet is enforced at the read instead of assumed at the use. Failing
    closed is the only honest option: a slug that is not a slug names no plugin TAP
    could install, so there is no degraded mode to fall back to.

    THIS IS THE SANITIZER SONARCLOUD CANNOT SEE. Its taint analysis reports seven
    ``pythonsecurity:S5145`` (log injection) findings against the ``logger`` calls in
    ``_install_plugins`` and ``_conformance_gate``. Every one of those flows is carried
    by ``slug`` and passes through ``_install_plugin_specs`` -> here, so a newline can
    never reach them; the analyzer simply does not recognise this call as sanitizing.
    Those findings are resolved in SonarCloud as False Positive, citing this function.
    If you are looking at a NEW S5145 in this file, check whether its carrier is `slug`
    (already closed) or something else — `result.stderr`, `cred.host`, an exception
    string — because a different carrier is a different question and this note does not
    cover it.
    """
    if not valid_slug(slug):
        raise PrebootError(
            f"boot profile {where}: {slug!r} is not a valid plugin slug — expected "
            f"{SLUG_ALPHABET_PATTERN} (lowercase, digits and underscore). The slug names an "
            f"import namespace (tap_plugin.<slug>) and a distribution (<slug>-tap), so it "
            f"cannot contain anything those forbid."
        )
    return str(slug)


# The ONE absolute location a plugin source may live in, besides the repo itself. Named
# by `_resolve_wheelhouse_dir` and `boot.schema.json` as THE example of a mounted
# wheelhouse volume, so this makes an existing convention enforceable rather than
# inventing a rule. A deployment that mounts its wheelhouse elsewhere adds it HERE, as a
# reviewed code change — which is the point: the set of places TAP will install code from
# is small, known, and worth stating explicitly.
_ALLOWED_ABSOLUTE_SOURCE_ROOTS = (Path("/run/tap-wheelhouse"),)


def _reject_escaping_source_path(raw: object, *, where: str) -> str:
    """Return *raw* if it names a path pre-boot may install from, else abort.

    Every path-bearing source in a boot profile — ``wheelhouse.dir``, ``path.path``,
    ``editable.path`` — arrives as a bare string and becomes a filesystem path that
    ``uv pip install`` reads code from. A relative one is joined to ``REPO_ROOT``; an
    absolute one is used as-is. Nothing checked either, so the value choosing WHICH
    WHEELS GET INSTALLED into the image was unconstrained (SonarCloud
    ``pythonsecurity:S6549``).

    ALLOW BY EXCEPTION. The path must resolve under ``REPO_ROOT`` or under one of
    :data:`_ALLOWED_ABSOLUTE_SOURCE_ROOTS`; everything else is refused. An earlier
    revision enumerated bad shapes instead — reject ``..``, reject the mount roots
    themselves, reject the secrets store — and each round of review found another one it
    had missed (``/opt`` passing on its own, then the secrets store passing beneath an
    allowed prefix). Guessing at the bad set loses by construction; the good set is two
    entries and is knowable. Of the five shipped profiles, fifteen sources are ``git``,
    one is ``editable`` at a repo-relative path, and none is a wheelhouse at all.

    ``.resolve()`` can raise ``ValueError`` on an embedded NUL as well as ``OSError``/
    ``RuntimeError``; all three are caught so a malformed value aborts as a
    ``PrebootError`` rather than escaping as an unhandled type (Copilot, PR #280).

    ``.resolve()`` follows symlinks, so a repo-relative path pointing outside via a
    symlink resolves to its real target and fails the check. A ``..`` segment is called
    out separately only to give a clearer error — it is not load-bearing, since a
    traversal that escapes fails the containment test anyway.

    Sibling of :func:`_reject_malformed_slug` — same profile, same read, same fail-closed
    shape.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise PrebootError(f"boot profile {where}: source path must be a non-empty string, got {raw!r}")

    candidate = Path(raw)
    try:
        resolved = (candidate if candidate.is_absolute() else (REPO_ROOT / candidate)).resolve()
        allowed_roots = [REPO_ROOT.resolve(), *(r.resolve() for r in _ALLOWED_ABSOLUTE_SOURCE_ROOTS)]
        permitted = any(resolved.is_relative_to(root) for root in allowed_roots)
    except (OSError, RuntimeError, ValueError) as exc:
        # A symlink loop or an unresolvable path aborts rather than escaping as an
        # OSError the caller does not expect. Fail closed on "cannot tell" too.
        raise PrebootError(f"boot profile {where}: {raw!r} could not be resolved: {exc}") from exc

    if permitted:
        return raw

    hint = " (it contains a '..' segment)" if ".." in candidate.parts else ""
    allowed = ", ".join(str(r) for r in (REPO_ROOT, *_ALLOWED_ABSOLUTE_SOURCE_ROOTS))
    raise PrebootError(
        f"boot profile {where}: {raw!r} resolves to {resolved}{hint}, which is outside every location "
        f"pre-boot installs from ({allowed}). A plugin source is either inside the repo or a mounted "
        f"wheelhouse volume; if this deployment uses another, add it to "
        f"_ALLOWED_ABSOLUTE_SOURCE_ROOTS deliberately."
    )


# TAP-KNOWN-DUPE(boot-source-input-patterns): each pattern below is spelled again, anchored
# `^…$`, as the ``pattern`` on its field in tap_boot/schemas/boot.schema.json — JSON Schema
# cannot read a Python constant, and pre-boot cannot run a schema (req-boot-preboot-1).
# tap/tests/test_preboot_source_inputs.py fails if a pair diverges. The git url/rev/commit
# shapes are OWNED by tap.git_pin (it builds a `git` argv from them itself) and re-exported
# here, not re-spelled; the wheelhouse version is pre-boot's own. Unanchored so Python
# anchors with `\A…\Z` (a `$` would accept a trailing newline).
GIT_SOURCE_URL_PATTERN = git_pin.GIT_SOURCE_URL_PATTERN
GIT_SOURCE_REV_PATTERN = git_pin.GIT_SOURCE_REV_PATTERN
# The PEP 440 character set (public + local version), not full PEP 440 validity: the job
# here is keeping `<dist>==<version>` a single, exact requirement — no space, `;`, `,` or
# comparison operator can ride in and widen it — and a charset is what a schema can mirror.
WHEELHOUSE_VERSION_PATTERN = r"[0-9A-Za-z][0-9A-Za-z.!+_-]*"
GIT_SOURCE_COMMIT_PATTERN = COMMIT_SHA_PATTERN

_GIT_SOURCE_URL_RE = re.compile(rf"\A{GIT_SOURCE_URL_PATTERN}\Z")
_GIT_SOURCE_REV_RE = re.compile(rf"\A{GIT_SOURCE_REV_PATTERN}\Z")
_WHEELHOUSE_VERSION_RE = re.compile(rf"\A{WHEELHOUSE_VERSION_PATTERN}\Z")
_GIT_SOURCE_COMMIT_RE = re.compile(rf"\A{GIT_SOURCE_COMMIT_PATTERN}\Z")


def _reject_unsafe_source_inputs(source: dict[str, Any], *, where: str) -> None:
    """Abort pre-boot unless a source's argv-bound strings are well-formed.

    Sibling of :func:`_reject_escaping_source_path`: that one owns the path-bearing fields;
    this owns the other three strings :func:`_uv_install_args` puts into the
    ``uv pip install`` argument list (SonarCloud ``pythonsecurity:S6350``, tap#492).

    - ``git.url``: scheme ``https`` or ``ssh``, ANY host — TAP does not privilege a forge.
      ``http`` (plugin code in plaintext) and ``file`` (a local repo, which would sidestep
      the source-path allowlist entirely) are refused, as is anything uv would not parse.
    - ``git.rev``: non-empty, no leading ``-``, no whitespace or control characters. uv
      0.12.14 already prefixes the rev inside every git refspec it builds (probed, tap#492),
      so this is defence in depth against a uv refactor, not a fix for a live injection.
    - ``wheelhouse.version``: the PEP 440 character set, so ``<dist>==<version>`` stays one
      exact requirement.

    - ``git.commit`` (optional until tap#514): a full lowercase 40-hex commit id — the value
      that decides what gets installed (tap#512).

    Args:
        source: The entry's ``source`` object (already known to be a dict).
        where: Profile location for the error message.

    Raises:
        PrebootError: When a field is missing, not a string, or outside its alphabet.
    """
    if source.get("type") == "git" and "commit" in source:
        commit = source["commit"]
        if not (isinstance(commit, str) and _GIT_SOURCE_COMMIT_RE.match(commit)):
            raise PrebootError(
                f"boot profile {where}.commit: {commit!r} is not a full 40-hex lowercase commit id; "
                f"pre-boot installs git plugins by this value (tap#512)."
            )
    checks: dict[str, tuple[tuple[str, re.Pattern[str], str], ...]] = {
        "git": (("url", _GIT_SOURCE_URL_RE, "an https:// or ssh:// URL"), ("rev", _GIT_SOURCE_REV_RE, "a git rev")),
        "wheelhouse": (("version", _WHEELHOUSE_VERSION_RE, "a PEP 440 version"),),
    }
    for key, pattern, expected in checks.get(str(source.get("type")), ()):
        value = source.get(key)
        if isinstance(value, str) and pattern.match(value):
            continue
        # Never echo a rejected URL whole: a malformed one may still carry userinfo
        # (`http://user:token@host/…`), and this message reaches the log stream.
        shown = f"scheme {urlparse(value).scheme!r}" if key == "url" and isinstance(value, str) else repr(value)
        raise PrebootError(
            f"boot profile {where}.{key}: {shown} is not {expected}; pre-boot refuses to pass it to "
            f"`uv pip install` (see _reject_unsafe_source_inputs for the accepted shape)."
        )


def _install_plugin_specs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the enabled plugin entries from the ``install`` section (order preserved)."""
    install = profile.get("install") or {}
    declared = install.get("plugins", [])
    # Validate EVERY declared slug, not just the enabled ones: a malformed slug is a
    # malformed profile whether or not that entry happens to be switched on today, and
    # a bad value parked behind `enabled: false` would otherwise pass unseen until the
    # day someone flips it.
    for entry in declared:
        _reject_malformed_slug(entry.get("slug"), where="install.plugins[].slug")
        source = entry.get("source")
        if source is not None and not isinstance(source, dict):
            # `source: []` would make `"dir" in source` False and skip the path check
            # entirely; `source: "..."` turns it into a SUBSTRING test and then raises
            # TypeError on subscript. Pre-boot reads the profile without a schema by
            # design, so a malformed shape has to abort here rather than fail open.
            raise PrebootError(
                f"boot profile install.plugins[].source: expected an object, got "
                f"{type(source).__name__} ({source!r})"
            )
        for key in ("dir", "path"):
            if isinstance(source, dict) and key in source:
                _reject_escaping_source_path(source[key], where=f"install.plugins[].source.{key}")
        if isinstance(source, dict):
            _reject_unsafe_source_inputs(source, where="install.plugins[].source")
    return [p for p in declared if step_enabled(p)]


def _population_seed_slugs(profile: dict[str, Any]) -> list[str]:
    """Return enabled ``seed-plugin`` slugs from ``population`` (for the coherence guard)."""
    population = profile.get("population") or {}
    seed_steps = [s for s in population.get("steps", []) if s.get("type") == "seed-plugin"]
    for step in seed_steps:  # every declared seed slug — see _install_plugin_specs
        _reject_malformed_slug(step.get("plugin"), where="population.steps[].plugin")
    return [step["plugin"] for step in seed_steps if step_enabled(step)]


# =============================================================================
# Plugin install (req-boot-install-section, req-boot-preboot-3 idempotency)
# =============================================================================


def _installed_distribution(dist_name: str) -> importlib.metadata.Distribution | None:
    try:
        return importlib.metadata.distribution(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _installed_plugin_dist_name(slug: str) -> str | None:
    """The distribution name ``slug`` is installed under (preferred convention first), or None."""
    return installed_plugin_dist_name(slug, is_installed=lambda name: _installed_distribution(name) is not None)


def _installed_plugin_distribution(slug: str) -> importlib.metadata.Distribution | None:
    """The installed distribution carrying ``slug`` under either naming convention, or None.

    Every pre-boot site that asks "is this plugin installed?" goes through here, so the
    dual-convention transition (req-tap-plugin-arch-identity-2: ``<slug>-tap`` preferred,
    ``tap-plugin-<slug>`` deprecated) is decided in exactly one place.
    """
    name = _installed_plugin_dist_name(slug)
    return _installed_distribution(name) if name is not None else None


def direct_url_vcs_rev(info: dict[str, Any]) -> str | None:
    """The pinned commit of a parsed PEP 610 ``direct_url.json`` record, or None.

    ``commit_id`` (the resolved commit) with ``requested_revision`` fallback — the one
    derivation of install-provenance rev, shared with `tap_plugins.report` so the
    reboot-idempotency check (req-boot-preboot-3) and the install-registry report
    (req-tap-plugin-arch-install-registry-3) cannot drift on what "the pinned rev" means.
    Callers own file reading and error posture (preboot fails loud, report degrades).
    """
    vcs = info.get("vcs_info") or {}
    return vcs.get("commit_id") or vcs.get("requested_revision")


def _installed_git_rev(dist: importlib.metadata.Distribution) -> str | None:
    """Return the pinned commit id of a VCS install, or None if not a VCS install."""
    raw = dist.read_text("direct_url.json")
    if not raw:
        return None
    return direct_url_vcs_rev(json.loads(raw))


def _git_install_ref(source: dict[str, Any]) -> str:
    """The ref a git source installs from: its pinned ``commit``, else (unpinned, tap#514) its ``rev``.

    TAP-IMPLEMENTS: req-boot-bootstrap-install-commit-pin@ef70928fdbcb/bb913a237c33 (enforcement) — the
        commit, not the mutable tag, is what pre-boot installs and what the reboot no-op compares.

    The one derivation both the install argv and the idempotency check read, so "what we
    installed" and "what we compare against" cannot name different things (tap#512).
    """
    return str(source.get("commit") or source["rev"])


def _is_satisfied(entry: dict[str, Any]) -> bool:
    """True if the plugin is already installed to the requested source (`req-boot-preboot-3`).

    git: satisfied when the installed VCS commit (PEP 610 ``commit_id``) equals the pinned
    ``commit`` (reboot no-op, no re-pull). Comparing against a tag ``rev`` never matched a
    commit id, so tag-only pins reinstalled on every boot (tap#512); they still do until
    they pin a ``commit``. wheelhouse: satisfied when the installed distribution is at the pinned
    version (install-by-version from immutable wheels — the filesystem twin of `index`).
    editable/path: satisfied when the distribution is present — an editable
    install is a live source link, so it needs no reinstall to pick up code changes.
    """
    slug = entry["slug"]
    source = entry["source"]
    dist = _installed_plugin_distribution(slug)
    if dist is None:
        return False
    if source["type"] == "git":
        return bool(_installed_git_rev(dist) == _git_install_ref(source))
    if source["type"] == "wheelhouse":
        return bool(dist.version == source["version"])
    return True  # editable / path: presence is enough


# The uv-pip target environment, passed explicitly (--python) on every install
# as the venv DIRECTORY — never the interpreter path, and never left to
# discovery. Both alternatives failed on the CodeBuild CI runner with the seeded
# venv (uv 0.12.x): discovery/VIRTUAL_ENV refused the venv outright ("No
# virtual environment found"), and `--python .venv/bin/python3` canonicalized
# the symlink chain (python3 -> python -> /usr/bin/python3) and silently
# installed into the SYSTEM environment — 12 plugins into /usr while the
# identity check read the venv (runs 31325649334/31326033361). The directory
# form pins the env root with no interpreter probing. The venv location is a
# stable contract (compose volume, entrypoint, uv project layout).
_VENV_DIR = REPO_ROOT / ".venv"


def _uv_pip_install() -> list[str]:
    """The common ``uv pip install`` prefix targeting the project venv explicitly."""
    return ["uv", "pip", "install", "--python", str(_VENV_DIR)]


def _uv_install_args(entry: dict[str, Any]) -> list[str]:
    """Build the ``uv pip install`` argument list for one plugin source."""
    source = entry["source"]
    stype = source["type"]
    if stype == "git":
        # Bare direct-URL requirement: uv resolves the distribution name from the package's
        # own pyproject, so pre-boot never guesses which naming convention the checkout
        # carries (req-tap-plugin-arch-identity-2 transition). The conformance gate then
        # verifies that whatever landed is one of the two names the slug may carry.
        spec = f"git+{source['url']}@{_git_install_ref(source)}"
        return [*_uv_pip_install(), spec]
    if stype == "editable":
        src = REPO_ROOT / source["path"]
        return [*_uv_pip_install(), *_build_isolation_args(src, entry["slug"]), "--editable", str(src)]
    if stype == "path":
        src = REPO_ROOT / source["path"]
        return [*_uv_pip_install(), *_build_isolation_args(src, entry["slug"]), str(src)]
    if stype == "wheelhouse":
        # Offline / airgapped (req-tap-plugin-arch-sources-6): install by version from a
        # mounted directory of pre-built wheels. --no-index forbids PyPI so a missing
        # wheel (plugin or its Tier-0 deps) fails loud instead of silently fetching;
        # no network, no credential. The filesystem twin of the `index` path.
        find_links = _resolve_wheelhouse_dir(source["dir"])
        spec = f"{_wheelhouse_dist_name(find_links, entry['slug'], source['version'])}=={source['version']}"
        return [*_uv_pip_install(), "--no-index", "--find-links", str(find_links), spec]
    raise PrebootError(f"plugin '{entry['slug']}': unknown source type '{stype}'")


# A PEP 508 distribution name, so the one handed to uv as an argument is a name and nothing else.
_DIST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")

# The one build backend whose hook-time build requirements are known and locked (see
# _build_isolation_args); any other keeps an isolated build.
_VERIFIED_BACKEND = "hatchling.build"

# What uv prints when --offline is the only reason an install failed: a registry package or a git
# commit it has not cached. Any other failure (a build error, a bad requirement) is not retried.
# Anchored to uv's own diagnostic lines (`error:`, `cause:`, `hint:`), so build output that
# happens to contain the words cannot trigger the online retry. Case-insensitive, so a
# capitalisation change in a later uv still matches; the wording itself is pinned by
# tap/tests/test_preboot.py against output captured from uv 0.13.12.
_CACHE_MISS = re.compile(
    r"^\s*(?:error|cause|hint): .*(?:network (?:connectivity )?(?:was|is) disabled|not found in the cache)",
    re.MULTILINE | re.IGNORECASE,
)


def _offline(args: list[str]) -> list[str]:
    """``args`` (a ``uv pip install`` command) with ``--offline``, so uv reads only its cache."""
    return [*args[:3], "--offline", *args[3:]]


def _build_isolation_args(src_dir: Path, slug: str) -> list[str]:
    """``--no-build-isolation-package <the plugin>`` when the venv can build it without the index.

    The boot sync is exact, so pre-boot reinstalls every editable and path plugin on every boot
    (Issue# 1551 - tap). In an isolated build uv resolves the build backend from the package
    index each time, so a restart needed the network. Building in the venv instead uses the
    backend the lock already put there (hatchling, hatch-vcs and editables, in the ``dev``
    group), and the install needs no network. The flag names the plugin's own distribution, so
    a source distribution among its dependencies still builds in isolation with its own backend.

    Only the backend verified for this, ``hatchling.build`` (the org's plugin convention), opts
    out: a backend can ask for more build requirements from its hooks than ``[build-system]
    requires`` lists, and those are known here for hatchling alone (``editables``, locked). Any
    other backend, an unmet or direct-URL requirement, extras, or a missing ``[project] name``
    keeps isolation, and the log names why by package name only, never the raw requirement,
    which could carry a URL with credentials in it.
    """
    why, name = _isolation_reason(src_dir)
    if why is not None:
        # NOSONAR (S5145) — `_one_log_line` replaces every control character in both values.
        logger.info(
            "[b245] pre-boot: plugin '%s' builds in isolation (needs the package index): %s",
            _one_log_line(slug),
            _one_log_line(why),
        )  # NOSONAR (S5145)
        return []
    return ["--no-build-isolation-package", str(name)]


def _read_pyproject(src_dir: Path) -> dict[str, Any]:
    """The parsed ``pyproject.toml`` of a plugin directory, or ``{}`` when it is missing or unreadable."""
    import tomllib

    try:
        with open(src_dir / "pyproject.toml", "rb") as fh:
            return tomllib.load(fh)
    except OSError, tomllib.TOMLDecodeError:
        return {}


def _isolation_reason(src_dir: Path) -> tuple[str | None, str | None]:
    """Why the plugin in ``src_dir`` must build in isolation, or ``(None, its name)`` when the venv can build it.

    The reasons are the ones `_build_isolation_args` logs at ``[b245]``; the offline preflight names an
    entry with the same reason (`req-boot-offline-preflight-5`).
    """
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name

    def _isolated(why: str) -> tuple[str | None, str | None]:
        return why, None

    pyproject = _read_pyproject(src_dir)
    build_system, project = pyproject.get("build-system"), pyproject.get("project")
    build_system = build_system if isinstance(build_system, dict) else {}
    requires, backend = build_system.get("requires"), build_system.get("build-backend")
    name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(name, str) or not _DIST_NAME.match(name):
        return _isolated("no usable [project] name")
    if backend != _VERIFIED_BACKEND:
        return _isolated("its build backend is not hatchling.build")
    if _declares_hatch_build_extras(pyproject):
        return _isolated("it declares hatch build hooks or target dependencies")
    if not isinstance(requires, list) or not requires:
        return _isolated("no build-system requires")
    installed = {
        canonicalize_name(d.metadata["Name"]): d.version
        for d in importlib.metadata.distributions(path=_venv_site_packages())
        if d.metadata["Name"]
    }
    unmet: list[str] = []
    for raw in requires:
        try:
            req = Requirement(raw) if isinstance(raw, str) else None
        except InvalidRequirement:
            req = None
        if req is None:
            unmet.append("an unparsable requirement")
            continue
        if req.marker is not None and not req.marker.evaluate():
            continue
        version = installed.get(canonicalize_name(req.name))
        if req.url or req.extras or version is None or not req.specifier.contains(version, prereleases=True):
            unmet.append(canonicalize_name(req.name))
    if unmet:
        return _isolated("the venv does not satisfy " + ", ".join(unmet))
    return None, name


def _declares_hatch_build_extras(pyproject: dict[str, Any]) -> bool:
    """True when ``[tool.hatch.build]`` declares hooks or target dependencies anywhere.

    Either can make hatchling ask for build requirements beyond ``[build-system] requires``
    at build time, which the venv check cannot see; such a plugin keeps an isolated build.
    """
    tool = pyproject.get("tool")
    hatch = tool.get("hatch") if isinstance(tool, dict) else None
    build = hatch.get("build") if isinstance(hatch, dict) else None
    if not isinstance(build, dict):
        return False
    sections = [build]
    targets = build.get("targets")
    if isinstance(targets, dict):
        sections += [t for t in targets.values() if isinstance(t, dict)]
    return any(section.get("hooks") or section.get("dependencies") for section in sections)


def _wheelhouse_dist_name(find_links: Path, slug: str, version: str) -> str:
    """The name to request from a wheelhouse for ``slug`` at ``version``: whichever convention
    the wheel AT THAT VERSION carries.

    A wheel filename is ``<project>-<version>-<tags>.whl`` with the project segment being the
    PEP 503 name with ``-`` folded to ``_`` (``git_serious_tap-0.1.0-py3-none-any.whl``). Prefer
    the new convention; fall back to the legacy prefix only if that is the wheel present at the
    pinned version (a stray older wheel under the other name must not win); with neither
    present, ask for the preferred name so ``--no-index`` fails loud on the expected name.
    """
    preferred, legacy = dist_names_for_slug(slug)  # PEP 503-shaped: the alphabet is enforced by _reject_malformed_slug
    legacy_present = False
    if find_links.is_dir():
        for wheel in find_links.glob("*.whl"):
            parts = wheel.name[: -len(".whl")].split("-")
            if len(parts) < 2 or parts[1] != version:
                continue
            project = parts[0].replace("_", "-").lower()
            if project == preferred:
                return preferred  # one pass; the preferred wheel ends the scan
            legacy_present = legacy_present or project == legacy
    return legacy if legacy_present else preferred


def _verify_wheelhouse_digest(entry: dict[str, Any]) -> None:
    """Verify a wheelhouse wheel's bytes against the digest the boot record declares.

    A wheelhouse source pins a *coordinate* (``<dist>==<version>``), not content: whatever
    ``.whl`` sits in the mounted directory at that version is what installs. The git arm is
    content-addressed by its rev; this closes the same gap for the offline arm, which is the
    one an airgapped operator relies on.

    ``sha256`` is optional today so existing boot records keep booting; when absent this warns
    rather than aborting (the report-only-then-enforce pattern the DCO gate already uses).
    A declared digest that does NOT match is always fatal — a stated fact that is false is a
    different thing from an absent one.
    """
    source = entry["source"]
    expected = source.get("sha256")
    slug = entry["slug"]
    find_links = _resolve_wheelhouse_dir(source["dir"])
    version = source["version"]
    dist = _wheelhouse_dist_name(find_links, slug, version)

    matches = [w for w in sorted(find_links.glob("*.whl")) if _wheel_matches(w, dist, version)]

    if expected is None:
        for wheel in matches:
            logger.warning(
                "[7f31] pre-boot install: wheelhouse source for '%s' declares no sha256 — "
                "installing %s on coordinate alone (unverified bytes)",
                slug,
                wheel.name,
            )
        return

    # FAIL CLOSED. A declared digest with nothing to check it against means either the wheel is
    # absent or this matcher disagrees with uv's — and in the second case uv installs bytes we
    # never verified. Deferring to uv's not-found error here would be a bypass window, not
    # politeness (caught in review of the original version of this function).
    if not matches:
        raise PrebootError(
            f"plugin '{slug}': wheelhouse declares sha256 but no wheel matching "
            f"{dist}=={version} was found in {find_links} — refusing to install unverified"
        )

    # EVERY match, not just the first: a coordinate can resolve to several wheels (platform tags),
    # and verifying only one leaves the others unchecked but installable.
    for wheel in matches:
        with wheel.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        if digest != expected.lower():
            logger.error(
                "[3c8a] pre-boot install: wheelhouse digest MISMATCH for '%s': %s is %s, record declares %s",
                slug,
                wheel.name,
                digest,
                expected.lower(),
            )
            raise PrebootError(
                f"plugin '{slug}': wheelhouse wheel {wheel.name} sha256 {digest} "
                f"does not match the declared {expected.lower()}"
            )
        logger.info("[b0e7] pre-boot install: '%s' wheelhouse digest verified (%s)", slug, wheel.name)


def _wheel_matches(wheel: Path, dist: str, version: str) -> bool:
    """True when a wheel filename is ``dist`` at ``version`` (PEP 503 name, ``-`` folded to ``_``)."""
    parts = wheel.name[: -len(".whl")].split("-")
    if len(parts) < 2 or parts[1] != version:
        return False
    # PEP 503 normalisation: runs of -_. collapse to a single -, lowercased.
    return re.sub(r"[-_.]+", "-", parts[0]).lower() == re.sub(r"[-_.]+", "-", dist).lower()


def _resolve_wheelhouse_dir(raw: str) -> Path:
    """Resolve a wheelhouse ``dir``: an absolute mount path as-is, else repo-relative.

    A real airgapped wheelhouse is an attached volume at an absolute path
    (e.g. ``/run/tap-wheelhouse``); a dev/local one can sit under the repo root.
    """
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else REPO_ROOT / candidate


def _secrets_root() -> Path | None:
    """The ``TAP_SECRETS_ROOT`` directory for pre-boot credential resolution, or None.

    Settings-free (`req-boot-preboot`): delegates to the canonical outside-Django
    lookup (`tap.secrets_root`, req-tap-cares-secrets-root-resolution), since Django
    is not configured yet. Absent ⇒ no source-credential store, so only
    public/editable/path sources can install (git sources that *declare* a credential
    then fail loud in :func:`_install_plugins`).
    """
    from tap.secrets_root import resolve

    return resolve()


def _dns_hint(stderr: str) -> str:
    """A sentence naming DNS when a uv failure was name resolution, else "" (Issue# 1543 - tap)."""
    if "dns error" not in stderr and "failed to lookup address information" not in stderr:
        return ""
    return (
        " — name resolution failed. A slow resolver (often a VPN's) can answer single lookups and "
        "still fail uv's parallel ones. On macOS Podman, check the machine's gvproxy: v0.9.0 has a DNS "
        "regression fixed in v0.9.1 (restarting the machine while on the VPN works around it). "
        "Lower uv's parallelism with UV_CONCURRENT_DOWNLOADS (and UV_CONCURRENT_BUILDS) in .env.local. "
        "Booting once off the VPN or pinning hosts with --add-host also works, as a temporary workaround "
        "where your local network policy allows it (Issue# 1543 - tap)."
    )


def _run_install(args: list[str], cred: GitCredential | None) -> subprocess.CompletedProcess[str]:
    """Run one ``uv pip install``, feeding git credentials via ``GIT_ASKPASS`` when present.

    The token is passed to the child through the askpass env overlay only — never in
    ``args`` (which preboot logs) and never in the URL (`req-tap-plugin-arch-source-secret-4`).
    """
    # Scrub uv-run leakage from the child env: on the CI runner `uv run` launches
    # preboot WITHOUT activation env (no VIRTUAL_ENV, no venv-first PATH) while on
    # dev machines it sets both — inheriting that inconsistency gave uv-pip a
    # different environment-resolution starting point per machine. The child gets
    # ONLY the explicit --python target (see _VENV_DIR).
    child_env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_RUN_RECURSION_DEPTH")}
    if cred is None:
        return subprocess.run(args, cwd=str(REPO_ROOT), capture_output=True, text=True, env=child_env)
    with git_askpass_env(cred) as overlay:
        return subprocess.run(args, cwd=str(REPO_ROOT), capture_output=True, text=True, env={**child_env, **overlay})


def _one_log_line(value: object) -> str:
    """``value`` as text with CR, LF and other control characters replaced, for a log argument.

    Belt and braces at the log site: every value :func:`_check_git_pin` logs is already
    shape-checked upstream (see its docstring), but forge text and profile strings should be
    visibly clean where they meet the log stream, not only provably clean three calls away.
    """
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value))


def _auth_failure_names_this_source(stderr: str, url: str) -> bool:
    """True when ONE line carries both an auth signature and this entry's own git URL or host (tap#2122).

    Both must sit on the same line. A plugin-host line and a dependency index's 401 on separate lines are
    two facts about two sources, and joining them would advise the plugin's credential for the index's
    refusal. Only a single line that says this source refused authentication is about this plugin.
    """
    host = urlparse(url).hostname or ""
    host_pattern = re.compile(rf"(?<![A-Za-z0-9.-]){re.escape(host)}(?![A-Za-z0-9.-])", re.IGNORECASE) if host else None
    for line in stderr.splitlines():
        if not detail_looks_like_auth_failure(line):
            continue
        if url and url in line:
            return True
        # A hostname must match as a whole label run: a dependency index on forge.example.attacker.test is not this host.
        if host_pattern is not None and host_pattern.search(line):
            return True
    return False


def _endpoint(url: str) -> str:
    """The endpoint a forge check talks to: scheme and netloc (host and port) (tap#2122).

    A refused SSH connection says nothing about HTTPS to the same hostname, so the timeout cache is keyed on the
    scheme too. The netloc is used as written, not through ``urlparse(...).port``, which raises on an out-of-range
    port: an entry with a bad port must not abort a check that is only advisory.
    """
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def _no_credential_message(slug: str, url: str, rev: str) -> str:
    """The actionable error for an auth-shaped install failure on an entry with no ``credential``.

    The hint command is shell-quoted: the URL and rev come from the boot record, and a
    copy-pasted command must not be able to run anything the record put in it (tap#2122).
    """
    check = " ".join(
        [
            "GIT_CONFIG_GLOBAL=/dev/null",
            "GIT_TERMINAL_PROMPT=0",
            "git",
            "ls-remote",
            shlex.quote(url),
            shlex.quote(rev),
        ]
    )
    return (
        f"plugin '{slug}' at {url} appears to require authentication, but its install entry declares no "
        f"`credential` key. Either (1) if the source is PRIVATE: add `\"credential\": \"<name>\"` to the "
        f"install entry for '{slug}' in the boot record and place the matching envelope at "
        f"~/tap-secrets/<name>.secret.json (scope `tap_plugins.source`, key `<name>`, kind "
        f"`github_pat`, non-empty `data.token`); or (2) if the source is PUBLIC: the URL is wrong. "
        f"Confirm with: {check}"
    )


def _check_git_pin(
    entry: dict[str, Any], cred: GitCredential | None, unreachable: dict[str, str], *, offline: bool = False
) -> None:
    """Report, never block: does this git source's tag still name the commit it pins? (tap#512).

    The pinned ``commit`` decides what installs, so a moved tag cannot change the code; what
    it CAN do is make the profile's human-readable claim false, which is exactly the signal
    that someone rewrote a release. Every outcome is observe-continue (George, 2026-09-16):

    - no ``commit`` → security ``InstanceFlaw``: the operator's profile pins a mutable tag only.
    - tag moved or missing → security ``AppFlaw``: the plugin broke "releases are immutable".
    - forge not reachable → WARNING, neither verdict: an unanswered check is not a pass.

    Every value this function logs is shape-checked before it gets here — the sanitizers a
    taint analyzer cannot see: ``slug`` by :func:`_reject_malformed_slug`, ``url``/``rev``/``commit``
    by :func:`_reject_unsafe_source_inputs` (no whitespace or control characters), both run by
    :func:`_install_plugin_specs` before :func:`_install_plugins`; forge-supplied ``detail`` and
    ``observed`` by ``tap.git_pin`` (one bounded printable line; 40-hex ids only).

    ``unreachable`` maps forge endpoint (scheme, host, port) → why, for this boot: once it fails to answer, later
    entries on it skip the network call (still WARNING, still neither verdict), so a forge
    outage costs one timeout per host rather than one per plugin (Codex review, PR 516).

    ``offline`` (``install.offline`` true): the unpinned Flaw, which needs no network, is still
    raised, and the tag check is not attempted at all; the caller logs that once at INFO.
    """
    slug = entry["slug"]
    source = entry["source"]
    rev = source["rev"]
    commit = source.get("commit")
    if commit is None:
        InstanceFlaw.report(
            invariant_id="git_source_pins_commit",
            tags=["security"],
            handling=HANDLING_OBSERVE_CONTINUE,
            message=(
                f"plugin '{slug}': git source pins tag '{rev}' with no commit SHA — a moved tag would "
                f"install different code with nothing noticing; pin `commit` beside `rev` (tap#493)"
            ),
            logger=logger,
            slug=slug,
            url=source["url"],
            rev=rev,
        )
        return
    if offline:
        return
    endpoint = _endpoint(source["url"])
    if endpoint in unreachable:
        result = TagCheck(
            TAG_NOT_OBSERVABLE,
            detail=f"skipped: {endpoint} did not answer earlier this boot ({unreachable[endpoint]})",
        )
    else:
        credential = (cred.username, cred.token) if cred is not None else None
        result = check_pin(source["url"], rev, commit, credential=credential)
        # Only a host that could not be reached is remembered for the boot. An answered refusal
        # (auth, not found) is about this one repository, so the next entry on the same host still
        # gets its own check and its own verdict (tap#2122).
        if result.unreachable:
            unreachable[endpoint] = result.detail
    if result.state == TAG_MATCHES:
        logger.info(
            "[09ba] pre-boot install: '%s' tag %s still names commit %s",
            _one_log_line(slug),
            _one_log_line(rev),
            _one_log_line(commit),
        )
        return
    if result.state == TAG_NOT_OBSERVABLE:
        # Observe-continue, as every pin outcome is (George, 2026-09-16). An auth-shaped failure
        # with no declared credential is NOT an abort here: a satisfied entry must still boot, and
        # the install step below is where a missing credential is named (tap#2122).
        logger.warning(
            "[2e67] pre-boot install: '%s' could not verify tag %s against commit %s (installing by the "
            "commit regardless): %s",
            _one_log_line(slug),
            _one_log_line(rev),
            _one_log_line(commit),
            _one_log_line(result.detail),
        )
        return
    AppFlaw.report(
        invariant_id="git_source_tag_names_pinned_commit",
        tags=["security"],
        handling=HANDLING_OBSERVE_CONTINUE,
        message=(
            f"plugin '{slug}': tag '{rev}' is {result.state} at {source['url']} — the profile pins commit "
            f"{commit} and pre-boot installs that commit; the tag no longer names it ({result.detail})"
        ),
        logger=logger,
        slug=slug,
        url=source["url"],
        rev=rev,
        pinned_commit=commit,
        observed_commit=result.observed,
        tag_state=result.state,
    )


def _resolve_offline(profile: dict[str, Any]) -> ResolvedVar:
    """Resolve ``install.offline``, which every boot record must declare (`req-boot-offline-declared`).

    The record must carry the key even when a flag or the environment gives the value for this
    launch: the ladder decides which value wins, and never excuses the record from declaring one
    (Q341b). So a missing key, or a missing ``install`` section, is refused before anything
    installs, whatever the layers above say. Read before the schema is checked, so this refusal is
    pre-boot's own, and a typo'd value is refused by `resolve_var` as every boolean is.

    TAP-IMPLEMENTS: req-boot-offline-declared@db2f8f4bcf70/7c163b41bc8f (enforcement) —
        pre-boot is the first reader of the record, so the missing key is refused here before
        any install; the schema refuses the same record at load.
    """
    install = profile.get("install")
    if not isinstance(install, dict) or "offline" not in install:
        raise PrebootError(
            "install.offline: the boot record does not declare it. Every record declares it as true or false, "
            "with no default, even when --set install.offline= or "
            f"{env_var_name('install', 'offline')} gives the value for one launch. "
            'Add "install": {"offline": false} to the record to keep the install behaviour of earlier releases.'
        )
    # The record's own value is checked even when a flag or the environment wins, so a record the
    # schema would refuse (a string such as "false") never reaches an install (req-boot-offline-bool-values-2).
    _strict_bool("install", "offline", install["offline"], "profile")
    resolved = resolve_var("install", "offline", profile_section=install, default=None, is_bool=True)
    logger.info("[0f1a] install.offline = %s (source: %s)", resolved.value, resolved.source)
    return resolved


# What a uv offline failure names as missing, from its own diagnostic lines: a registry package
# ("Because toolz==0.11.0 needs to be downloaded from a registry"), a package uv reports absent
# from its cache, or a git commit it could not fetch.
_MISSING_FROM_CACHE = (
    re.compile(r"Because (\S+) needs to be downloaded from a registry"),
    re.compile(r"(\S+) was not found in the cache"),
    re.compile(r"failed to fetch commit `([0-9a-fA-F]+)`"),
)
_UV_DIAGNOSTIC = re.compile(r"^\s*(?:error|cause): (.*)$", re.MULTILINE)


def _offline_failure_detail(stderr: str) -> str:
    """What an offline uv run could not find, in one line: the packages or commits it names, else uv's error lines."""
    named: list[str] = []
    for pattern in _MISSING_FROM_CACHE:
        for match in pattern.finditer(stderr):
            item = match.group(1).strip("`'\"")
            if item not in named:
                named.append(item)
    if named:
        return "not in the uv cache: " + ", ".join(_one_log_line(n) for n in named)
    lines = [m.group(1).strip() for m in _UV_DIAGNOSTIC.finditer(stderr)]
    return _one_log_line("; ".join(lines) if lines else stderr.strip() or "uv gave no reason")


_TAG_ONLY_FIX = (
    "pin a `commit` beside `rev`, or use a `wheelhouse` source. If this is the record's own self entry, which may "
    "omit `commit` (Q62), use a `wheelhouse` or `path` source for it"
)
_UNCACHED_FIX = (
    "install it ahead of time, bring the commit and its install closure into the uv cache, or use a `wheelhouse` source"
)


def _carried_requirement(entry: dict[str, Any]) -> list[str]:
    """``entry``'s own part of its ``uv pip install`` command, to carry into a later entry's dry run.

    Everything after the shared prefix: the source and its build-isolation flags. A wheelhouse's
    ``--no-index`` is left out, because it would apply to the whole command; the dry run is offline,
    so no index is read anyway.
    """
    return [a for a in _uv_install_args(entry)[len(_uv_pip_install()) :] if a != "--no-index"]


def _offline_verdict(entry: dict[str, Any], secrets_root: Path | None, carried: list[dict[str, Any]]) -> str | None:
    """Why ``entry`` cannot be installed with no outside system, or None when it can (`req-boot-offline-preflight`).

    Satisfiable means installed already, or installable from the venv and the uv cache alone. That is
    checked by the install pre-boot would run, as an ``--offline --dry-run``: it resolves, and builds
    what it must to learn metadata, from the cache only, and installs nothing.

    The installs run in record order, so an entry may depend on an earlier one that is not installed
    yet. ``carried`` holds the earlier entries whose own dry run passed; each is resolved together with
    this one, as the ordered install would find it. An entry whose dry run passes is added to it.
    """
    slug, source = entry["slug"], entry["source"]
    stype = source["type"]
    if stype == "git" and source.get("commit") is None:
        # A tag-only pin is never satisfied (tap#512): it reinstalls from the forge on every boot. The
        # unpinned Flaw needs no network, so it is still raised here, before the verdict stops the boot.
        _check_git_pin(entry, None, {}, offline=True)
        return f"'{slug}' pins tag {source['rev']} with no commit, so it needs the forge on every boot: {_TAG_ONLY_FIX}"
    if _is_satisfied(entry):
        return None
    if stype in ("editable", "path") and not (REPO_ROOT / source["path"]).is_dir():
        return f"'{slug}': its {stype} directory {source['path']} is not present"
    if stype == "wheelhouse":
        # uv reads the wheelhouse in the dry run, so its bytes are checked first, as before the install.
        # A mismatch is one of the verdict's problems, so the entries after it are still named.
        try:
            _verify_wheelhouse_digest(entry)
        except PrebootError as exc:
            return str(exc)
    cred = resolve_git_credential(secrets_root, source)
    own = _offline(_uv_install_args(entry))
    prefix = len(_offline(_uv_pip_install()))
    earlier = [a for e in carried for a in _carried_requirement(e)]
    result = _run_install([*own[:prefix], *earlier, *own[prefix:], "--dry-run"], cred)
    if result.returncode == 0:
        carried.append(entry)
        return None
    detail = _offline_failure_detail(result.stderr)
    if stype == "git":
        return (
            f"'{slug}' is not installed at commit {source['commit']} and cannot install from the uv cache "
            f"({detail}): {_UNCACHED_FIX}"
        )
    if stype in ("editable", "path"):
        why, _name = _isolation_reason(REPO_ROOT / source["path"])
        if why is not None:
            return (
                f"'{slug}' builds in isolation ({why}), and its install, build backend included, "
                f"cannot come from the uv cache ({detail})"
            )
        return f"'{slug}' cannot install from the venv and the uv cache ({detail})"
    return f"'{slug}' cannot install offline ({detail})"


def _offline_preflight(entries: list[dict[str, Any]], secrets_root: Path | None) -> None:
    """With ``install.offline`` true: one verdict naming every entry that cannot install offline, before any install.

    TAP-IMPLEMENTS: req-boot-offline-preflight@2908631510e4/c22d09ac9960 (enforcement) —
        the one place an offline install is checked against the host before any install runs.

    Entries whose ``pyproject.toml`` declares hatch build hooks or target dependencies are named in
    a WARNING as code that may make its own outside call; that does not fail the preflight
    (`req-boot-offline-preflight-7`, Q343c).
    """
    hooks = [
        e["slug"]
        for e in entries
        if e["source"]["type"] in ("editable", "path")
        and _declares_hatch_build_extras(_read_pyproject(REPO_ROOT / e["source"]["path"]))
    ]
    if hooks:
        logger.warning(
            "[0f1b] pre-boot offline preflight: %s declare(s) hatch build hooks or target dependencies, code that "
            "may make its own outside call while it builds; pre-boot does not stop that in process",
            ", ".join(f"'{_one_log_line(h)}'" for h in hooks),
        )
    carried: list[dict[str, Any]] = []
    problems = [v for v in (_offline_verdict(e, secrets_root, carried) for e in entries) if v is not None]
    if problems:
        logger.error("[0f1c] pre-boot offline preflight: %d plugin entr(ies) cannot install offline", len(problems))
        raise PrebootError(
            f"install.offline is true, and {len(problems)} plugin entr{'y' if len(problems) == 1 else 'ies'} "
            "cannot be installed with no outside system; nothing was installed:\n"
            + "\n".join(f"  - {p}" for p in problems)
        )


def _configured_outside_dependencies(profile: dict[str, Any]) -> list[str]:
    """The outside dependencies the record itself configures (`req-boot-offline-warn-configured`).

    Listed, never refused: they are the record author's choices (Q343b, Q342b, Q342c).
    """
    found: list[str] = []
    for entry in profile.get("secrets") or []:
        if isinstance(entry, dict) and entry.get("source") == "aws_secrets_manager":
            found.append(f"secret {entry.get('scope')}/{entry.get('key')} (source aws_secrets_manager)")
    identity = profile.get("identity")
    secret_key = identity.get("secret_key") if isinstance(identity, dict) else None
    if isinstance(secret_key, dict):
        pointer = str(secret_key.get("secret", ""))
        scope, _, key = pointer.partition(":")
        sources = {
            (e.get("scope"), e.get("key")): e.get("source") for e in profile.get("secrets") or [] if isinstance(e, dict)
        }
        if sources.get((scope, key)) == "aws_secrets_manager":
            found.append(f"identity.secret_key -> {pointer} (source aws_secrets_manager)")
    auth = profile.get("auth")
    for provider in (auth.get("providers") or []) if isinstance(auth, dict) else []:
        if isinstance(provider, dict) and provider.get("critical_for_boot", True) is not False:
            found.append(f"sign-in provider {provider.get('id')} ({provider.get('type')}, critical_for_boot)")
    population = profile.get("population")
    population = population if isinstance(population, dict) else {}
    steps = population.get("steps") or []
    fires = [s for s in steps if isinstance(s, dict) and s.get("type") == "fire-collector" and s.get("enabled")]
    if fires and population.get("collector_preflight", True) is not False:
        found.append("population.collector_preflight (self-tests every enabled collector against its upstream)")
    found.extend(f"fire-collector step {s.get('key')}" for s in fires)
    return found


def _warn_configured(profile: dict[str, Any]) -> None:
    """With ``install.offline`` true: one WARNING listing every outside dependency the record configures.

    TAP-IMPLEMENTS: req-boot-offline-warn-configured@30837608ce69/69b92d04ac55 (enforcement) —
        the one WARNING that lists what the record still reaches out to, refusing none.
    """
    found = _configured_outside_dependencies(profile)
    if found:
        logger.warning(
            "[0f1d] install.offline is true, and this record still configures %d outside dependenc%s, none refused: %s",
            len(found),
            "y" if len(found) == 1 else "ies",
            "; ".join(_one_log_line(f) for f in found),
        )


def _install_plugins(entries: list[dict[str, Any]], profile_id: str, *, offline: bool = False) -> None:
    """Install each enabled plugin, skipping any already satisfied (idempotent).

    TAP-IMPLEMENTS: req-tap-plugin-arch-python-deps@c463e35937b9/fac79d6a1c3b (surface) —
        plugin-local dependency ownership lands here: each plugin's own pyproject is
        installed profile-driven via the pre-boot install section, never by blanket
        workspace membership.
    TAP-IMPLEMENTS: req-boot-offline-no-fetch@a7959ea1ce17/fac79d6a1c3b (enforcement) —
        every install runs here with --offline; with ``offline`` a cache miss is fatal and the
        online retry is never made.
    TAP-IMPLEMENTS: req-boot-offline-forge-check@2f03c51d6c6b/fac79d6a1c3b (enforcement) —
        the loop that runs the forge tag check skips it with ``offline`` and says so once.
    """
    secrets_root = _secrets_root()
    # Enumerate-first preflight (req-tap-plugin-arch-source-secret-7): every declared
    # credential is checked offline BEFORE the first install, so an unsatisfiable one is a
    # single verdict naming all of them and their consumers — not the Nth install failing
    # after N-1 have already been pulled. The per-entry `resolve_git_credential` below stays
    # the authority that actually produces the token; this only front-runs its failure mode.
    problems = check_install_credentials(entries, secrets_root)
    if problems:
        # The log line carries the REFS and their problem classes only; the full verdict
        # (paths, consumers, both remedies) rides the abort. Logging the whole multi-line
        # message into one ERROR record duplicated the abort and made the record hard to
        # read — and a static analyzer is right to look twice at a log call whose payload
        # is credential-shaped, even though this one never holds a value.
        logger.error(  # nosemgrep — refs and problem classes only; a value never reaches here
            "[d9e7] pre-boot install: %d declared source credential(s) unsatisfiable: %s",
            len(problems),
            ", ".join(f"{p.declared.key} ({p.problem})" for p in problems),
        )
        raise PrebootError(unsatisfied_message(problems, profile_id=profile_id, secrets_root=secrets_root))
    if offline:
        _offline_preflight(entries, secrets_root)
        if any(e.get("source", {}).get("type") == "git" for e in entries):
            logger.info("[0f1e] pre-boot install: the forge tag check was not made, because install.offline is true")
    unreachable: dict[str, str] = {}  # forge endpoint (scheme, host, port) → why, for the tag checks this boot
    for entry in entries:
        slug = entry["slug"]
        # Credential first: the tag check below may need it for a private repo. The
        # enumerate-first preflight above already proved every declared credential resolves.
        try:
            cred = resolve_git_credential(secrets_root, entry.get("source", {}))
        except SourceAuthError as exc:
            logger.error("[0d9b] pre-boot install: source credential error for '%s': %s", slug, exc)
            raise PrebootError(f"plugin '{slug}' source credential could not be resolved: {exc}") from exc
        if entry.get("source", {}).get("type") == "git":
            _check_git_pin(entry, cred, unreachable, offline=offline)
        if _is_satisfied(entry):
            logger.info("[a245] pre-boot install: '%s' already satisfied — no-op", slug)
            continue
        if cred is not None:
            logger.info("[9934] pre-boot install: '%s' authenticating to %s as %s", slug, cred.host, cred.username)
        if entry.get("source", {}).get("type") == "wheelhouse":
            _verify_wheelhouse_digest(entry)
        args = _uv_install_args(entry)
        logger.info("[a83c] pre-boot install: '%s' via %s", slug, " ".join(args))
        # A wheelhouse install is air-gapped by design: one attempt, --offline as well as
        # --no-index, so not even a direct URL in a wheel's metadata can be fetched.
        offline_first = entry.get("source", {}).get("type") != "wheelhouse"
        result = _run_install(_offline(args), cred)
        if offline and result.returncode != 0 and _CACHE_MISS.search(result.stderr):
            # A miss the preflight did not foresee is fatal and never retried with the network.
            logger.error(
                "[0f1f] pre-boot install: '%s' is not all in the uv cache, and install.offline is true",
                _one_log_line(slug),
            )
            raise PrebootError(
                f"plugin '{slug}' could not install from the uv cache, and install.offline is true, so it is not "
                f"installed with the network ({_offline_failure_detail(result.stderr)})"
            )
        if offline_first and result.returncode != 0 and _CACHE_MISS.search(result.stderr):
            # Cache-first, then the network: the exact boot sync removed this plugin and its own
            # dependencies, and a reinstall that reads only the uv cache survives a restart with
            # no working DNS (Issue# 1551 - tap). Only a cache miss (a first boot, a new
            # dependency) takes the second, online attempt, whose error is then the one reported;
            # any other offline failure is reported as it stands. The cost: offline, a dependency range resolves to the newest version the
            # cache holds rather than the newest published, until the cache next misses.
            # NOSONAR (S5145) — `_one_log_line` replaces every control character in the slug.
            logger.info(
                "[bfb6] pre-boot install: '%s' is not all in the uv cache; installing with the network",
                _one_log_line(slug),
            )  # NOSONAR (S5145)
            result = _run_install(args, cred)
        if result.returncode != 0:
            logger.error("[b1f5] pre-boot install FAILED for '%s': %s", slug, result.stderr.strip())
            source = entry.get("source", {})
            if cred is None and _auth_failure_names_this_source(result.stderr, source.get("url", "")):
                # The install was refused for authentication on a line that names THIS entry's own git URL or
                # host, and the entry declares no credential: name the slug, the URL and both remedies
                # (tap#2122). A failure from another source falls through unchanged below.
                raise PrebootError(_no_credential_message(slug, source.get("url", ""), source.get("rev", "")))
            raise PrebootError(f"plugin '{slug}' install failed (exit {result.returncode}){_dns_hint(result.stderr)}")
        logger.info("[c5d5] pre-boot install: '%s' installed", slug)


def _product_manifest(profile_id: str) -> dict[str, Any] | None:
    """The install manifest of a product image, checked against the record being booted; None otherwise.

    A product image carries its boot record, and the manifest names that record's digest, so
    booting it against a different record (a mounted or edited one) is refused rather than
    run against plugins built for another (req-tap-bake-product-image).
    """
    try:
        manifest = product_image.load_manifest()
        if manifest is not None:
            product_image.check_record(manifest, profile_id, profile_path(_boot_dir(), profile_id))
    except (product_image.ProductImageError, OSError, ValueError) as exc:
        raise PrebootError(f"product image: {exc}") from exc
    return manifest


def _check_product_plugins(entries: list[dict[str, Any]], manifest: dict[str, Any]) -> None:
    """Satisfaction from the install manifest, never from git metadata, and nothing installed.

    A plugin installed from a wheel carries no PEP 610 VCS record, so ``_is_satisfied`` would
    call correct code unsatisfied and reinstall it from git at every start. In a product image
    the manifest decides instead, and an unsatisfied plugin is fatal: the environment is the
    image's, so a mismatch means a tampered or mis-built image, which a reinstall would hide
    (`req-tap-bake-product-image-3`, `req-tap-bake-immutable-env-2`). The tag lookups ran once,
    at build time; their results are in the manifest, so start needs no network for them.

    TAP-IMPLEMENTS: req-tap-bake-immutable-env@5e8a0708622f/4c95da4bda9a (enforcement) — a product
        image's start checks its baked environment and installs nothing.
    """
    problems = [p for entry in entries for p in product_image.plugin_problems(entry, manifest)]
    if problems:
        for problem in problems:
            # NOSONAR (S5145) — `_one_log_line` replaces every control character, so a RECORD path
            # cannot forge a log line.
            logger.error("[e4a7] pre-boot (product image): %s", _one_log_line(problem))  # NOSONAR (S5145)
        raise PrebootError(
            f"product image: {len(problems)} plugin problem(s), first: {_one_log_line(problems[0])}; a product image installs "
            "nothing at start, so rebuild the image rather than patching it"
        )
    logger.info("[e4a8] pre-boot (product image): %d plugin(s) satisfied by the install manifest", len(entries))


# =============================================================================
# Entry-point discovery → TAP_PLUGINS (identity check: key == slug)
# =============================================================================


def discover_entry_points() -> dict[str, str]:
    """Map ``tap.plugins`` entry-point name (== slug) → AppConfig dotted path.

    Reads distribution metadata (entry_points.txt) — no package import needed, so a
    just-installed dist is visible in-process without its editable ``.pth`` being active.
    """
    importlib.invalidate_caches()
    discovered: dict[str, str] = {}
    # Scan the TARGET venv's site-packages explicitly (path=...) rather than this
    # process's sys.path view: on the CodeBuild runner, `uv run` launches preboot
    # without activation env, and installs are targeted at _VENV_DIR by flag — so
    # the only trustworthy statement of "what is installed" is the filesystem of
    # the environment we install into. distributions(path=...) builds fresh
    # Distribution objects with no FastPath caching of a stale earlier scan.
    for dist in importlib.metadata.distributions(path=_venv_site_packages()):
        for ep in dist.entry_points:
            if ep.group == TAP_PLUGINS_ENTRY_POINT_GROUP:
                discovered[ep.name] = ep.value.replace(":", ".")  # module:attr -> module.attr
    return discovered


# TAP_PLUGINS is authoritative. Pre-boot resolves the profile's package-mode set ONCE; the
# entrypoint exports it AND persists it here so sibling execs (manage.py boot,
# import_plugin_grift, pytest) that do not inherit the env var read the SAME set. Live
# entry-point discovery is a last-resort ONLY — importlib.metadata's mtime-based FastPath
# cache can disagree across processes, which let the migrate process and a boot process
# build different INSTALLED_APPS (a registered type with no migrated table — the
# plugin-loading race, 2026-08-11). Env override for tests; the file lives in the
# container's own writable layer, rewritten every boot, so it is never stale. The
# directory (not the file) is pre-created in the image — the entrypoint runs unprivileged
# since tap#754 and cannot create a path in the root-owned /run. A pre-created FILE would
# be worse than none: an empty one reads as "no plugins" instead of falling through to the
# warned discovery path below.
TAP_PLUGINS_FILE_DEFAULT = "/run/tap/plugins"


def resolved_plugin_app_configs() -> list[str]:
    """The authoritative package-mode plugin AppConfig paths for THIS process.

    Resolution order (TAP_PLUGINS-authoritative): the ``TAP_PLUGINS`` env var → the
    persisted copy the entrypoint wrote to ``TAP_PLUGINS_FILE`` → a warned last-resort
    live discovery for processes launched outside the entrypoint (a bare local
    ``manage.py``). Env/file preserve pre-boot's profile order; the discovery fallback
    sorts. Single-sourced so ``tap.settings`` (INSTALLED_APPS) and every other consumer
    resolve the identical set and cannot diverge.
    """
    env = os.environ.get("TAP_PLUGINS")
    if env is not None:
        return env.split()
    path = os.environ.get("TAP_PLUGINS_FILE", TAP_PLUGINS_FILE_DEFAULT)
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().split()
    except FileNotFoundError:
        pass
    logger.warning(
        "[3398] TAP_PLUGINS unset and no persisted set at %s — falling back to live "
        "entry-point discovery, which is NOT authoritative (importlib.metadata mtime-cache "
        "race). Launch via docker/entrypoint.sh or set TAP_PLUGINS.",
        path,
    )
    return sorted(discover_entry_points().values())


def _venv_site_packages() -> list[str]:
    """The target venv's site-packages dir(s), located on disk (never via sys.path)."""
    return [str(p) for p in sorted(_VENV_DIR.glob("lib/python*/site-packages"))]


def _resolve_tap_plugins(entries: list[dict[str, Any]], discovered: dict[str, str]) -> list[str]:
    """Return the AppConfig paths for the installed plugins, enforcing key == slug.

    Identity mismatch (a plugin whose entry-point key does not equal its declared
    slug, or that exposes no ``tap.plugins`` entry point) is fatal (`req-boot-preboot`).
    """
    app_configs: list[str] = []
    for entry in entries:
        slug = entry["slug"]
        if slug not in discovered:
            site_dirs = _venv_site_packages()
            dist_infos = sorted(p.name for d in site_dirs for p in Path(d).glob("*.dist-info"))
            raise PrebootError(
                f"plugin '{slug}' installed but exposes no '{TAP_PLUGINS_ENTRY_POINT_GROUP}' "
                f"entry point whose key equals the slug (identity mismatch). "
                f"Discovered keys: {sorted(discovered) or '(none)'}. "
                f"Scanned {site_dirs or '(no site-packages found)'}; "
                f"dist-infos present: {dist_infos or '(none)'}"
            )
        app_configs.append(discovered[slug])
    return app_configs


# =============================================================================
# Conformance gate (req-tap-plugin-arch-identity-5): dist == entry-key == namespace == manifest slug
# =============================================================================


def _namespace_segment(app_config_path: str) -> tuple[str, str]:
    """Split a dotted AppConfig path (``tap_plugin.<slug>.apps.<Cls>``) into (top, segment)."""
    parts = app_config_path.split(".")
    top = parts[0] if parts else ""
    segment = parts[1] if len(parts) > 1 else ""
    return top, segment


def _manifest_path_for(entry: dict[str, Any], dist: importlib.metadata.Distribution) -> Path:
    """Locate the plugin's shipped ``tap-plugin.toml`` WITHOUT importing the package.

    A just-installed editable package is not importable in the install process (its
    finder loads at interpreter startup, so ``find_spec`` misses it) — so we read the
    manifest from the filesystem instead. Mode-aware: editable/path installs read the
    source tree; git/index installs read the built copy the distribution shipped into
    site-packages (``dist.locate_file``). Both resolve to ``<pkg>/tap-plugin.toml``.
    """
    slug = entry["slug"]
    source = entry.get("source", {})
    if source.get("type") in ("editable", "path"):
        return REPO_ROOT / source["path"] / NAMESPACE_PACKAGE / slug / "tap-plugin.toml"
    return Path(str(dist.locate_file(f"{NAMESPACE_PACKAGE}/{slug}/tap-plugin.toml")))


def _read_manifest_slug(manifest_path: Path) -> str | None:
    """Read the ``slug`` field from a ``tap-plugin.toml`` at ``manifest_path``, or None."""
    import tomllib

    if not manifest_path.is_file():
        return None
    with open(manifest_path, "rb") as fh:
        loaded: dict[str, Any] = tomllib.load(fh)
    value = loaded.get("slug")
    return value if isinstance(value, str) else None


def _manifest_slug(entry: dict[str, Any], dist: importlib.metadata.Distribution) -> str | None:
    """Return the shipped manifest ``slug`` for an installed plugin — the "actual" side."""
    return _read_manifest_slug(_manifest_path_for(entry, dist))


def _read_manifest_requires_tap(manifest_path: Path) -> str | None:
    """Read the optional ``requires_tap`` field from a ``tap-plugin.toml``, or None.

    Raw ``tomllib`` read (no full manifest load / edge-schema import) — the same
    import-free discipline as ``_read_manifest_slug``, because the just-installed
    package is not importable in the install process.
    """
    import tomllib

    if not manifest_path.is_file():
        return None
    with open(manifest_path, "rb") as fh:
        loaded: dict[str, Any] = tomllib.load(fh)
    value = loaded.get("requires_tap")
    return value if isinstance(value, str) and value else None


def _conformance_gate(entries: list[dict[str, Any]], discovered: dict[str, str]) -> None:
    """Fail closed unless every plugin's four identities agree (`req-tap-plugin-arch-identity-5`).

    Distribution name (``<slug>-tap``, or the deprecated ``tap-plugin-<slug>`` — accepted with a
    warning until the rename wave retires it), entry-point key, import namespace segment
    (``tap_plugin.<slug>``), and manifest ``slug`` must all equal the install slug. Owners
    set the namespace/dist/entry-point in their own package; TAP enforces agreement here —
    the "verify declared matches actual" backstop against typosquat/confusion for
    hand-authored or third-party plugins (the plugin-creation skill emits conformant ones).
    Runs after ``_resolve_tap_plugins`` (which already guarantees entry-point key == slug).
    """
    for entry in entries:
        slug = entry["slug"]
        app_config = discovered[slug]

        dist_name = _installed_plugin_dist_name(slug)
        if dist_name is None:
            raise PrebootError(
                f"conformance gate: plugin '{slug}' has no installed distribution named "
                f"'{dist_name_for_slug(slug)}' (nor the deprecated '{legacy_dist_name_for_slug(slug)}') "
                f"— the distribution name must be <slug>-tap (req-tap-plugin-arch-identity-2)."
            )
        if dist_name == legacy_dist_name_for_slug(slug):
            logger.warning(
                "[fcf7] plugin '%s' is installed under the deprecated distribution name '%s'; "
                "the convention is now '%s' (req-tap-plugin-arch-identity-2) — rename at its next release",
                slug,
                dist_name,
                dist_name_for_slug(slug),
            )
        dist = _installed_distribution(dist_name)
        if dist is None:  # pragma: no cover — resolved a breath ago; defensive against a racing uninstall
            raise PrebootError(
                f"conformance gate: plugin '{slug}' distribution '{dist_name}' vanished after resolution"
            )

        top, segment = _namespace_segment(app_config)
        if top != NAMESPACE_PACKAGE or segment != slug:
            raise PrebootError(
                f"conformance gate: plugin '{slug}' AppConfig '{app_config}' is not under the "
                f"'{NAMESPACE_PACKAGE}.{slug}' namespace (got top='{top}', segment='{segment}'). "
                f"The import namespace segment must equal the slug (req-tap-plugin-arch-identity-3)."
            )

        manifest_slug = _manifest_slug(entry, dist)
        if manifest_slug != slug:
            raise PrebootError(
                f"conformance gate: plugin '{slug}' manifest slug is {manifest_slug!r}, expected "
                f"'{slug}' — tap-plugin.toml slug must equal the install slug / entry-point key."
            )

    logger.info("[be29] pre-boot conformance gate passed: %d plugin(s) identity-verified", len(entries))


# =============================================================================
# Compatibility-floor gate (req-tap-plugin-extdev-compat-floor): requires_tap
# =============================================================================


def _requires_tap_gate(entries: list[dict[str, Any]]) -> None:
    """Fail closed unless every plugin declares a ``requires_tap`` at or above the floor, satisfied by this core.

    A plugin's manifest declares ``requires_tap`` — a PEP 440 range of core (``tap``) versions it
    supports. This gate reads each shipped manifest (import-free) and refuses to proceed, naming
    what to declare, when a plugin declares no range, when its range's lower bound is below TAP's
    compatibility floor (``tap.compat_floor.COMPAT_FLOOR``), or when the running core falls outside
    it — the VS Code ``engines.vscode`` model: reject at boot with a legible message, never
    load-then-crash deep in operation. Nothing is inferred from an absent floor. The core version
    is resolved once, for the first plugin whose floor passes. See
    ``spec-tap-plugin-external-development.md`` ``req-tap-plugin-extdev-compat-floor``.
    """
    from tap.compat_floor import requires_tap_problem
    from tap.core_version import CoreVersionError, core_satisfies_requires_tap, core_tap_version

    checked = 0
    core_version: str | None = None
    for entry in entries:
        slug = entry["slug"]
        dist = _installed_plugin_distribution(slug)
        if dist is None:
            # The conformance gate (run first) already fails closed on a missing
            # distribution; nothing to add here.
            continue
        requires_tap = _read_manifest_requires_tap(_manifest_path_for(entry, dist))
        problem = requires_tap_problem(requires_tap)
        if requires_tap is None or problem is not None:  # an absent floor always has a problem
            raise PrebootError(f"compatibility gate: plugin '{slug}' {problem} — not loading.")

        if core_version is None:
            try:
                core_version = core_tap_version()
            except CoreVersionError as exc:
                raise PrebootError(
                    f"compatibility gate: plugin '{slug}' declares requires_tap={requires_tap!r} but the "
                    f"running core version cannot be determined ({exc})."
                ) from exc

        try:
            satisfied = core_satisfies_requires_tap(requires_tap, core_version=core_version)
        except ValueError as exc:
            # A malformed specifier is normally caught at manifest parse; a bad
            # value that reached an installed manifest is still fatal here.
            raise PrebootError(f"compatibility gate: plugin '{slug}': {exc}") from exc

        if not satisfied:
            raise PrebootError(
                f"compatibility gate: plugin '{slug}' requires TAP {requires_tap} but the running core is "
                f"{core_version} — not loading. Update the plugin's requires_tap, or run a core version in range."
            )
        checked += 1

    logger.info("[c96b] pre-boot compatibility gate passed: %d plugin(s), each requires_tap floor satisfied", checked)


# =============================================================================
# Install reconciliation guard (req-boot-install-section-5): declared vs actual
# =============================================================================


def _reconciliation_guard(entries: list[dict[str, Any]], discovered: dict[str, str]) -> None:
    """Fail closed if a package-mode plugin is installed on disk but not declared+enabled.

    Reconciles DECLARED (the profile's enabled ``install`` set) against ACTUAL (the
    ``tap.plugins`` entry points discovered in the venv). The *missing* direction —
    declared but not installed — is already fatal in ``_resolve_tap_plugins`` (identity
    mismatch). This closes the *other* direction: an installed package-mode distribution
    that NO enabled ``install`` entry declares — a stale install left from a prior profile,
    a plugin the profile ``enabled: false``-d but never got uninstalled, or an undeclared /
    manually-installed plugin. Loading undeclared code at standup is exactly the
    supply-chain surface the declared-vs-actual posture guards, so it fails closed
    (`spec-security-posture` `req-sec-cheap-edges`: over-restriction relaxes cheaply,
    omission retrofits expensively).

    Build-baked plugins are invisible here (they carry no ``tap.plugins`` entry point), so
    the check is scoped to package-mode plugins by construction. In the normal entrypoint
    flow ``uv sync --all-packages`` prunes package-mode dists before pre-boot reinstalls the
    enabled set, so extras are normally zero; a non-empty set means real venv/profile drift.
    """
    install_slugs = {e["slug"] for e in entries}
    extras = sorted(set(discovered) - install_slugs)
    if extras:
        raise PrebootError(
            f"install reconciliation: package-mode plugin(s) {extras} are installed (they expose a "
            f"'{TAP_PLUGINS_ENTRY_POINT_GROUP}' entry point) but are not a declared+enabled `install` "
            f"entry in this profile — undeclared code must not load at standup. Add them to `install`, "
            f"or remove the stale install (uv pip uninstall). "
            f"Declared+enabled: {sorted(install_slugs) or '(none)'}."
        )
    logger.info(
        "[226f] pre-boot install reconciliation passed: %d installed == %d declared package-mode plugin(s)",
        len(discovered),
        len(install_slugs),
    )


# =============================================================================
# Dependency consistency gate (req-tap-plugin-arch-dependencies-4)
# =============================================================================


def _installed_version(slug: str) -> str | None:
    """Best-effort installed distribution version for a plugin slug, or None."""
    dist = _installed_plugin_distribution(slug)
    return dist.version if dist is not None else None


def _dependency_consistency_guard(entries: list[dict[str, Any]]) -> None:
    """Fail closed on plugin dependency divergence (declared vs observed vs install order).

    The Tier-1 sibling of ``_reconciliation_guard`` (spec ``req-tap-plugin-arch-dependencies-4``).
    Cross-checks three facts already in hand — each plugin's manifest ``depends_on``
    (declared intent), the AST-observed ``tap_plugin.<other>`` imports (derived code graph,
    ``tap.plugin_deps``), and the profile install order — and raises ``PrebootError`` on:

    1. an undeclared cross-plugin import (declared ⊇ observed),
    2. a dependency missing from / ordered after its dependent in the install set,
    3. a violated ``min_version`` floor.

    Scoped to in-repo plugin packages by construction (a fully-extracted site-packages
    plugin is out of the scanner's reach — the same caveat the log/authz scanners carry).
    Captures CODE dependencies only; the runtime-*data* (collector-produced) ordering
    stays profile-explicit by design (``req-tap-plugin-arch-dependencies-3``).
    """
    install_order = [e["slug"] for e in entries]
    packages = plugin_deps.discover_plugin_packages(REPO_ROOT)

    declared: dict[str, list[plugin_deps.DeclaredDep]] = {}
    observed: dict[str, set[str]] = {}
    versions: dict[str, str | None] = {}
    for slug in install_order:
        pkg = packages.get(slug)
        if pkg is None:
            continue  # out-of-repo / unscannable — cannot observe, skip (documented caveat)
        declared[slug] = plugin_deps.read_declared_depends_on(pkg)
        observed[slug] = plugin_deps.scan_observed_imports(pkg, slug)
        versions[slug] = _installed_version(slug)

    violations = plugin_deps.compute_violations(install_order, declared, observed, versions)
    if violations:
        joined = "\n  - ".join(violations)
        raise PrebootError(f"plugin dependency consistency gate failed:\n  - {joined}")

    edge_count = sum(len(v) for v in observed.values())
    logger.info(
        "[3b7e] pre-boot dependency consistency gate passed: %d cross-plugin import edge(s) across %d scanned plugin(s), all declared + ordered",
        edge_count,
        len(observed),
    )


# =============================================================================
# Static coherence guard (req-boot-install-section-3)
# =============================================================================


def _static_coherence_guard(profile: dict[str, Any], install_slugs: set[str]) -> None:
    """Fail loud (pre-migrate) if a population seed-plugin slug is neither installed nor build-baked."""
    available = install_slugs | BUILD_BAKED_PLUGIN_SLUGS
    missing = [s for s in _population_seed_slugs(profile) if s not in available]
    if missing:
        raise PrebootError(
            f"static coherence guard: population seed-plugin(s) {missing} are neither in the "
            f"profile's `install` section nor build-baked. Add them to `install` or fix the typo. "
            f"(installed={sorted(install_slugs) or '(none)'}, build-baked={sorted(BUILD_BAKED_PLUGIN_SLUGS)})"
        )
    logger.info("[ff21] pre-boot static coherence guard passed")


# =============================================================================
# Pre-migrate snapshot (req-boot-snapshot)
# =============================================================================


def _snapshot_dir() -> Path:
    return Path(os.environ.get("TAP_SNAPSHOT_DIR", str(REPO_ROOT / ".tap-snapshots")))


def _take_snapshot() -> Path:
    """Take a verified full-DB snapshot (`pg_dump -Fc`) and return its path.

    Callable primitive (`req-boot-snapshot-6`): a future periodic snapshot system
    reuses this. The snapshot is verified restorable (`pg_restore --list`) before the
    caller proceeds to migrate (`req-boot-snapshot-3`). Restore is a deliberate human
    action, never automatic (`req-boot-snapshot-4`). The dump itself is the shared
    primitive the full backup uses too (`tap.pgdump`, `req-tap-backup-database-1`).
    """
    from tap import pgdump

    url = os.environ.get("DATABASE_URL")
    try:
        # Refuse a missing or nameless URL before creating the directory. An option pg_dump could take only
        # on its command line is left out, as the snapshot always left the URL's options out, and named
        # (Q312a): a boot that worked must not stop here.
        dropped = pgdump.connection(url, drop_unsupported=True).dropped
        for option in dropped:
            logger.warning(
                "[3b1e] pre-boot snapshot: DATABASE_URL option %r left out; pg_dump could take it only on its "
                "command line, where any process can read it",
                option,
            )
        out_dir = _snapshot_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        out_path = out_dir / f"pre-migrate-{stamp}.dump"
        pgdump.dump_custom(url, out_path, drop_unsupported=True)
    except pgdump.DumpError as exc:
        raise PrebootError(f"snapshot: {exc}") from None

    logger.info("[409c] pre-boot snapshot written + verified: %s (%d bytes)", out_path, out_path.stat().st_size)
    return out_path


def _maybe_snapshot(profile: dict[str, Any]) -> Path | None:
    """Resolve the snapshot switch and take a snapshot unless disabled.

    Switch defaults true on absence (`req-boot-snapshot-2`); a disabled snapshot logs
    loud (WARNING) — a disabled safety net must announce itself.
    """
    install_section = profile.get("install") or {}
    resolved = resolve_var(
        "install",
        "snapshot_before_migrate",
        profile_section=install_section,
        default=True,
        is_bool=True,
    )
    logger.info("[7d43] snapshot_before_migrate = %s (source: %s)", resolved.value, resolved.source)
    if not resolved.value:
        logger.warning(
            "[5d5d] pre-boot snapshot DISABLED (source: %s) — proceeding to migrate with NO restore point",
            resolved.source,
        )
        return None
    return _take_snapshot()


# =============================================================================
# Orchestration + CLI
# =============================================================================


def resolve_schema_from_models(profile_id: str) -> ResolvedVar:
    """Resolve ``install.schema_from_models``: build an empty database from the models (tap#1258).

    Default TRUE on absence, for every install (D3 of the 0.6.0 compatibility break): no install
    anywhere replays the migration history from zero, so an empty database is built from the
    models and every other database is checked against the compatibility floor and migrated
    normally. The profile field or the env override (``TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS``)
    sets it false, which is how the from-zero parity lane replays the real migrations. Read by the
    entrypoint before it builds the schema and by the cold-boot gate
    (`req-boot-schema-from-models-2`).
    """
    install_section = _read_profile(profile_id).get("install") or {}
    resolved = resolve_var(
        "install",
        "schema_from_models",
        profile_section=install_section,
        default=True,
        is_bool=True,
    )
    logger.info("[a7f9] schema_from_models = %s (source: %s)", resolved.value, resolved.source)
    return resolved


def _hand_on_resolved(profile_id: str, resolved: list[ResolvedVar]) -> None:
    """Leave the settings pre-boot resolved for `manage.py boot` to record (`req-boot-offline-recorded`).

    Only ``install.offline`` is handed on today. A file that cannot be written fails pre-boot: the run
    record is what proves which mode a boot ran in (Q347a), so a boot that could not say so does not start.
    """
    entries = [{"section": "install", "key": "offline", "value": r.value, "source": r.source} for r in resolved]
    try:
        path = boot_settings.write_preboot_resolved(profile_id, entries)
    except OSError as exc:
        raise PrebootError(
            "could not hand the resolved install.offline on to the boot at "
            f"{boot_settings.preboot_resolved_path()}: {exc}"
        ) from exc
    logger.info("[70b5] pre-boot: resolved settings handed on to the boot at %s", path)


def run_preboot(profile_id: str) -> list[str]:
    """Execute the pre-boot stage for a profile; return the resolved TAP_PLUGINS list.

    install → discover (identity) → static coherence guard → snapshot. Any failure
    raises PrebootError; the caller aborts before migrate (`req-boot-preboot-4`).
    """
    logger.info("[43c1] pre-boot stage starting for profile '%s'", profile_id)
    profile = _read_profile(profile_id)
    offline = _resolve_offline(profile)
    if offline.value:
        _warn_configured(profile)

    entries = _install_plugin_specs(profile)
    manifest = _product_manifest(profile_id)
    if manifest is None:
        _install_plugins(entries, profile_id, offline=bool(offline.value))
    else:
        _check_product_plugins(entries, manifest)

    discovered = discover_entry_points()
    app_configs = _resolve_tap_plugins(entries, discovered)
    _conformance_gate(entries, discovered)
    _requires_tap_gate(entries)
    _reconciliation_guard(entries, discovered)
    _dependency_consistency_guard(entries)
    install_slugs = {e["slug"] for e in entries}

    _static_coherence_guard(profile, install_slugs)

    _maybe_snapshot(profile)

    _hand_on_resolved(profile_id, [offline])

    logger.info("[70b4] pre-boot stage complete: %d package-mode plugin(s) -> TAP_PLUGINS", len(app_configs))
    return app_configs


def main(argv: list[str] | None = None) -> int:
    configure_script_logging()
    parser = argparse.ArgumentParser(prog="tap.preboot", description="TAP settings-free pre-boot stage.")
    parser.add_argument(
        "--profile",
        default=None,
        help="boot profile id (boot/<id>.boot.json). Overrides $TAP_BOOT_PROFILE; one of the two is required.",
    )
    parser.add_argument(
        "--set",
        dest="set_flags",
        action="append",
        default=[],
        metavar="SECTION.KEY=VALUE",
        help="set one boot setting this stage reads, over the environment and the record; repeatable "
        "(install.offline, install.snapshot_before_migrate, install.schema_from_models).",
    )
    parser.add_argument(
        "--schema-from-models",
        action="store_true",
        help="print only the resolved install.schema_from_models (true/false) and exit; installs nothing",
    )
    args = parser.parse_args(argv)

    try:
        flags = boot_settings.parse_set_flags(args.set_flags, command=boot_settings.READ_BY_PREBOOT)
    except boot_settings.BootFlagError as exc:
        abort(logger, "preboot", str(exc))
        return 1
    unread = sorted(f"{s}.{k}" for s, k in flags if (s, k) != ("install", "schema_from_models"))
    if args.schema_from_models and unread:
        # The query reads one setting and runs nothing; a flag it would drop is refused, not accepted.
        abort(logger, "preboot", f"--schema-from-models reads only install.schema_from_models; it takes no --set {unread[0]}")
        return 1
    if not args.schema_from_models and ("install", "schema_from_models") in flags:
        # Only the query reads this setting, and the entrypoint runs it as its own process.
        abort(
            logger,
            "preboot",
            "--set install.schema_from_models is read only by the --schema-from-models query; give it to that "
            f"call, or set {env_var_name('install', 'schema_from_models')} in the environment",
        )
        return 1
    if args.profile is not None:
        if not args.profile.strip():
            # A blank --profile names no record; the environment's is not used in its place.
            abort(
                logger,
                "preboot",
                f"--profile is blank: name a boot record, or leave the flag out to use {env_var_name('boot', 'profile')}",
            )
            return 1
        flags[("boot", "profile")] = args.profile.strip()

    with boot_settings.flags_in_force(flags):
        profile = resolve_var("boot", "profile", profile_section=None, default=None)
        if profile.value is None:
            abort(logger, "preboot", "a boot profile is required: pass --profile <id> or set $TAP_BOOT_PROFILE")
            return 1
        profile_id = str(profile.value).strip()

        if args.schema_from_models:
            try:
                resolved = resolve_schema_from_models(profile_id)
            except PrebootError as exc:
                abort(logger, "preboot", str(exc))
                return 1
            print("true" if resolved.value else "false")
            return 0

        try:
            app_configs = run_preboot(profile_id)
        except PrebootError as exc:
            abort(logger, "preboot", str(exc))
            return 1

    # stdout carries ONLY the TAP_PLUGINS value (space-separated) for the entrypoint.
    print(" ".join(app_configs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
