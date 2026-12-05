"""Canonical TAP capability registry (req-tap-auth-capabilities).

TAP capabilities are the platform's public authorization vocabulary; Django
permissions are the backend projection. The **source of truth** is the
version-controlled declarative file ``tap_auth/tap_auth.capabilities.json`` (schema:
``tap_auth/schemas/capabilities.schema.json``); this module is the thin loader
that validates it and exposes the in-memory registry. The `Capability` DB table
and the projected `auth.Permission` rows are hard-synced from `CAPABILITIES`
(tap_auth/sync.py), and runtime authorization checks resolve capabilities by
their public name (e.g. ``grid.read``).

The public name is the contract (``grid.read``); the projected Django permission
codename is an implementation detail (``grid_read``), via `codename_for()`.

Role bundles (the least-privilege capability sets granted to the protected
built-in groups) live in ``tap_auth/tap_auth.roles.json`` (loaded by `tap_auth.roles`),
**not here** — moving them out of this file is `req-tap-auth-roles`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from tap.jsonfiles import JsonFileError, load_json_file

_DATA_PATH = Path(__file__).resolve().parent / "tap_auth.capabilities.json"
_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "capabilities.schema.json"


class RiskLevel(StrEnum):
    """Risk/classification metadata for a capability (req-tap-auth-capabilities-7).

    Queryable from the DB so a future AI/Paladin actor can reason about how
    dangerous an action is without code access.
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass(frozen=True)
class CapabilitySpec:
    """One capability definition in the canonical registry."""

    name: str
    """Public TAP vocabulary, e.g. ``grid.read``."""
    description: str
    """Human-readable meaning, stored on the Capability row."""
    risk: RiskLevel
    description_json: dict[str, Any] = field(default_factory=dict)
    """Optional structured context, synced to ``Capability.description_json``."""


def _load_capabilities() -> tuple[CapabilitySpec, ...]:
    """Load + validate ``tap_auth.capabilities.json`` into the canonical registry.

    Fails loud (`ImproperlyConfigured`) on a missing/unreadable file, schema
    violation, or duplicate capability name — never a silent partial registry.
    """
    try:
        data = load_json_file(_DATA_PATH, schema=_SCHEMA_PATH)
    except JsonFileError as exc:
        raise ImproperlyConfigured(f"tap_auth.capabilities.json: {exc}") from exc

    specs = tuple(
        CapabilitySpec(
            name=c["name"],
            description=c["description"],
            risk=RiskLevel(c["risk"]),
            description_json=c.get("description_json", {}),
        )
        for c in data["capabilities"]
    )
    names = [s.name for s in specs]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ImproperlyConfigured(f"tap_auth.capabilities.json has duplicate capability names: {duplicates}")
    return specs


# Canonical v1 capability registry, loaded from tap_auth.capabilities.json at import.
# Operation-level (not model-level) in v1.
CAPABILITIES: tuple[CapabilitySpec, ...] = _load_capabilities()

ALL_CAPABILITY_NAMES: tuple[str, ...] = tuple(c.name for c in CAPABILITIES)

# The capability each op-class requires at the write backstop (req-tap-auth-policy
# On By Default), checked statelessly against what the actor holds. A create/update
# op requires grid.write; a delete op requires grid.delete *specifically*. Broad
# covers (grid.import_grift, grid.admin) deliberately do NOT satisfy the delete
# check — so a bootloader cannot tombstone through an import cover (the collector
# role holds grid.delete directly, interim and global)
# (doc-auth-per-app-standards "split cover semantics"). The grift importer
# authorizes grid.delete explicitly in its own scope when its batch contains
# removals, so an actor lacking it gets a clean denial rather than tripping this
# structural net.
WRITE_CAPABILITY: str = "grid.write"
DELETE_CAPABILITY: str = "grid.delete"
# Reconciliation authority: the reconcile verb's own capability, distinct from delete — a
# collector never deletes; the verb does, on evidence (req-grid-reconcile-verb).
RECONCILE_CAPABILITY: str = "grid.reconcile"

# The remaining write-class capabilities: hard-purge and GRIFT batch import. Named
# here with the other grid.* names so every consumer derives the spelling from one
# place (tap_grid/write_guard.py reads them on call, not at import, to keep clear of
# the import cycle through tap_auth.enforcement).
PURGE_CAPABILITY: str = "grid.purge"
IMPORT_GRIFT_CAPABILITY: str = "grid.import_grift"

# The single capability every graph READ requires (the read backstop checks for
# exactly this on the Search dispatch chokepoint).
READ_CAPABILITY: str = "grid.read"

# History reads on the search connection need this on top of grid.read
# (req-grid-history-read-capability.sec): the read backstop refuses a history-table
# read on search_readonly without it, and tap_grid.history.timeline() checks it first.
READ_HISTORY_CAPABILITY: str = "grid.read_history"

# Discovery of registered types/schemas via the service layer (read-adjacent,
# separately named so read and discover stay independently grantable).
DISCOVER_CAPABILITY: str = "grid.discover"

# Running the health probes and reading their full report through an authorized surface
# (req-tap-health-agent-tool): operator detail, admin-only.
HEALTH_READ_CAPABILITY: str = "health.read"

# The bookkeeping capability a receiver's program actor holds beside its ROLE
# (req-tap-cares-receiver-actor). It is not part of a receiver's ceiling: under the
# bookkeeping marker (tap_auth.restriction) it is the only capability policy allows that
# actor, and the write backstop then accepts only that receiver's own rows.
RECORD_RECEPTIONS_CAPABILITY: str = "cares.record_receptions"

_BY_NAME: dict[str, CapabilitySpec] = {c.name: c for c in CAPABILITIES}

# Every Python-side name constant must exist in the JSON registry — fail loud at
# import so a constant cannot drift from tap_auth.capabilities.json (whose entries
# are the source of truth) and silently authorize nothing.
for _constant in (
    WRITE_CAPABILITY,
    DELETE_CAPABILITY,
    RECONCILE_CAPABILITY,
    PURGE_CAPABILITY,
    IMPORT_GRIFT_CAPABILITY,
    READ_CAPABILITY,
    READ_HISTORY_CAPABILITY,
    DISCOVER_CAPABILITY,
    HEALTH_READ_CAPABILITY,
    RECORD_RECEPTIONS_CAPABILITY,
):
    if _constant not in _BY_NAME:
        raise ImproperlyConfigured(f"capability constant '{_constant}' is not defined in tap_auth.capabilities.json")
del _constant


def get_capability(name: str) -> CapabilitySpec | None:
    """Return the registered CapabilitySpec for ``name``, or None if unknown."""
    return _BY_NAME.get(name)


def codename_for(name: str) -> str:
    """Project a public capability name to its Django permission codename.

    ``grid.read`` -> ``grid_read``. The public name is the contract; the codename
    is storage. Checked via ``has_perm("tap_auth.grid_read")`` semantics, but TAP
    authorization never calls ``has_perm`` directly (it ignores ``is_superuser``).
    """
    return name.replace(".", "_")
