"""The settings-free canonical lookup of the TAP secrets root.

req-tap-cares-secrets-root-resolution (tap_cares/specs/spec-tap-cares-secrets.md):
``TAP_SECRETS_ROOT`` has exactly two canonical lookups, one per world. Inside
Django it is ``settings.TAP_SECRETS_ROOT`` — settings.py's normal env-projection
style, carrying the container-mount default. Outside Django (pre-boot, the
stage-0 host tools, mid-settings-import moments) it is this module: the env-var
name and the read live here, and **nothing else** — no default. Each
settings-free caller applies its own documented unset-policy at its own edge:
preboot proceeds with "no credential store", the auth providers raise, and
boot_pointer falls back to its GnuPG-style host default (``~/tap-secrets``,
whose literal lives only there).

Stdlib-only and import-safe (the ``tap/runtime_secrets.py`` discipline): safe to
import from preboot, from ``python3 -m tap.boot_pointer`` on a bare host, and
during settings initialization.
"""

from __future__ import annotations

import os
from pathlib import Path

# TAP-KNOWN-DUPE(secrets-root): the in-Django partner lookup is settings.TAP_SECRETS_ROOT
# (tap/settings.py, house env-projection style with the container-mount default) — this side
# exists because settings-free callers cannot import settings
# (req-tap-cares-secrets-root-resolution). Editing this means putting eyes on the partner.
ENV_VAR = "TAP_SECRETS_ROOT"


def resolve() -> Path | None:
    """The secrets root from the environment, or None when unset/empty.

    TAP-IMPLEMENTS: req-tap-cares-secrets-root-resolution@988353849129/f37d20dd40dc (derivation) — the
        one place the environment is consulted for the secrets root. Five entry points
        previously each decided where to look, so a credential could resolve from a
        different directory depending on which one you came in through.

    No default on purpose: the supervised-runtime default (the container mount
    path) belongs to settings.py's env projection, and the host-tool default is
    :func:`host_default` below. A None here means the calling context must decide
    what "no store" means for it.
    """
    raw = os.environ.get(ENV_VAR)
    return Path(raw) if raw else None


INSTALLATION_ENV_VAR = "TAP_INSTALLATION_DIR"


def minted() -> Path | None:
    """Where this installation keeps the secrets it minted, or None when it has no installation volume.

    The second place a runtime reads secret envelopes from (req-tap-bake-minted-secrets): the
    initializer writes there, under the installation volume, and never under ``TAP_SECRETS_ROOT``,
    which a stack mounts read-only. The one place the environment is consulted for it.
    """
    from tap.minted_secrets import minted_root

    raw = os.environ.get(INSTALLATION_ENV_VAR)
    # Only a path the initializer itself would write under (`tap.initialize._store_from_env`): absolute,
    # with no parent step. Anything else names no minted secrets, so nothing is read from it.
    if not raw or not raw.startswith("/") or ".." in Path(raw).parts:
        return None
    return minted_root(Path(raw))


def for_host_tool(explicit: Path | None = None) -> Path:
    """The store a host tool must use: an explicit flag, else the env, else the host default.

    The full resolution ORDER, spelled once. Every host-side entry point that touches the
    store — the stage-0 fetcher, ``--dev-plugins`` derivation, and the install-credential
    preflight — has to agree on it, or the preflight checks a different directory than the
    step it is predicting and its verdict is worthless (`req-tap-plugin-arch-source-secret-7`).
    """
    return explicit or resolve() or host_default()


def host_default() -> Path:
    """The store a HOST tool falls back to when the environment names none.

    Lives here rather than in one host tool because there are now several — the
    stage-0 fetcher, the ``--dev-plugins`` workspace derivation, and the install-
    credential preflight (`req-tap-plugin-arch-source-secret-7`) — and they must
    agree on where "the store" is or a preflight can pass against a different
    directory than the step it is predicting. Not folded into :func:`resolve`: a
    supervised runtime must NOT silently fall back to a developer's home directory.
    """
    return Path.home() / "tap-secrets"
