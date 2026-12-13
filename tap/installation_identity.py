"""The boot record declares the installation's identity (req-tap-bake-identity-declared, tap#1731).

Every boot record carries a required ``identity`` block. Nothing about an installation's grid id or
secret key is inferred any more, not from the image type and not from what the environment happens
to hold (aws-box Q113, explicit over silent defaults):

- ``grid_id``: ``"mint"`` (the initializer mints a UUIDv7 on the first start and keeps it in the
  installation volume), a named UUIDv7 (adopted only by an empty installation, or by one whose
  installation volume and database already carry that same id), or ``"environment"`` (``TAP_GRID_ID``
  from the environment: development and CI).
- ``secret_key``: ``"mint"`` (minted and kept in the installation volume), a pointer
  ``{"secret": "<scope>:<key>"}`` naming an entry of the record's ``secrets`` section whose kind is
  ``django_secret_key`` (the value is resolved into memory at each process start, never written to
  disk), or ``"environment"`` (``SECRET_KEY`` from the environment).

The initializer (``tap/initialize.py``) runs when anything is declared other than ``"environment"``,
whatever the image. It always mints the database role passwords: those are never declared.

This module is stdlib-only and settings-free, so the entrypoint can run it with the system interpreter
before any venv exists (``python -m tap.installation_identity``). Resolving a secret-key pointer needs
the secret resolver and lives in ``tap/installation_secret.py``; settings hands it to
:func:`settings_identity`.

The record is found by the environment's ``TAP_BOOT_PROFILE`` under the repository's ``boot/``
directory, the same file pre-boot reads; no command-line argument names a file.
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit, urlunsplit

MINT: Final = "mint"
ENVIRONMENT: Final = "environment"
NAMED: Final = "named"
POINTER: Final = "secret"

#: The built-in source (``tap.secret_sources.DISK_SOURCE``, not imported: this floor is stdlib-only).
DISK_SOURCE: Final = "disk"

#: The kind a ``secret_key`` pointer's entry must declare, and the one field of its ``data``.
SECRET_KEY_KIND: Final = "django_secret_key"
SECRET_KEY_FIELD: Final = "secret_key"

#: The file the initializer keeps in ``TAP_INSTALLATION_DIR`` (``tap.initialize.IDENTITY_FILE``).
IDENTITY_FILE: Final = "identity.json"
STATE_SCHEMA: Final = "tap.installation-identity/1"

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
_RECORD_SUFFIX: Final = ".boot.json"  # tap.boot_naming.RECORD_SUFFIX, not imported: this floor is stdlib-only
_PROFILE_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_SECRET_REF = re.compile(r"^([a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*):([a-z][a-z0-9_-]*)$")
_STORE_ROOT = re.compile(r"^/[A-Za-z0-9._/-]+$")


class IdentityError(Exception):
    """The record's identity declaration is missing or malformed, or a declared value cannot be read.

    Its message names what was declared and what is missing; it never carries a secret value.
    """


@dataclass(frozen=True)
class IdentityDeclaration:
    """What one boot record declares about its installation's identity."""

    profile_id: str
    #: ``"mint"``, ``"environment"``, or the named UUIDv7 itself.
    grid_id: str
    #: Where the key comes from: ``"mint"``, ``"environment"``, or ``"secret"`` for a pointer. Never the key.
    key_source: str
    #: For a pointer: the ``scope:key`` of the ``secrets`` entry it names; empty otherwise.
    secret_ref: str = ""
    #: For a pointer: where the entry says the value lives (its ``source``; ``disk`` when a deprecated
    #: ``required_secrets`` entry omits it) and, for ``aws_secrets_manager``, its ``secret_id``.
    secret_source: str = ""
    secret_id: str = ""

    @property
    def grid_mode(self) -> str:
        return self.grid_id if self.grid_id in (MINT, ENVIRONMENT) else NAMED

    @property
    def needs_initializer(self) -> bool:
        """True when anything is declared that the initializer keeps: every field but ``environment``."""
        return self.grid_id != ENVIRONMENT or self.key_source != ENVIRONMENT


def is_uuid7(value: object) -> bool:
    """A UUIDv7 in its canonical lowercase hyphenated spelling, nothing else."""
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 7 and str(parsed) == value


def _secrets_entries(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = record.get("secrets", record.get("required_secrets", []))
    return [e for e in raw if isinstance(e, Mapping)] if isinstance(raw, list) else []


def parse_declaration(record: Mapping[str, Any], profile_id: str) -> IdentityDeclaration:
    """The record's ``identity`` block, validated, or :class:`IdentityError` naming what is wrong.

    TAP-IMPLEMENTS: req-tap-bake-identity-declared@16cb1e0b7487/2f33a7f785a9 (derivation) — the one reader of the declaration,
        shared by the entrypoint, the initializer, settings and the validated loader.
    """
    where = f"boot record {profile_id!r}"
    block = record.get("identity")
    if block is None:
        raise IdentityError(
            f"{where} declares no identity block. Every record declares one (tap#1731): "
            '"identity": {"grid_id": "mint" | "<a UUIDv7>" | "environment", '
            '"secret_key": "mint" | {"secret": "<scope>:<key>"} | "environment"}'
        )
    if not isinstance(block, Mapping):
        raise IdentityError(f"{where}: identity must be an object")
    unknown = sorted(set(block) - {"grid_id", "secret_key", "note"})
    if unknown:
        raise IdentityError(f"{where}: identity has unknown field(s) {', '.join(unknown)}")
    missing = [k for k in ("grid_id", "secret_key") if k not in block]
    if missing:
        raise IdentityError(f"{where}: identity declares no {' and no '.join(missing)}; neither has a default")
    if "note" in block and not isinstance(block["note"], str):
        raise IdentityError(f"{where}: identity.note must be a string")

    grid_id = block["grid_id"]
    if grid_id not in (MINT, ENVIRONMENT) and not is_uuid7(grid_id):
        raise IdentityError(
            f'{where}: identity.grid_id is {grid_id!r}; declare "mint", "environment" or a UUIDv7 '
            "in its canonical lowercase form"
        )

    secret_key = block["secret_key"]
    if secret_key in (MINT, ENVIRONMENT):
        return IdentityDeclaration(profile_id, grid_id, secret_key)
    if not isinstance(secret_key, Mapping) or set(secret_key) != {POINTER}:
        raise IdentityError(
            f'{where}: identity.secret_key must be "mint", "environment" or {{"secret": "<scope>:<key>"}}'
        )
    ref = secret_key[POINTER]
    match = _SECRET_REF.match(ref) if isinstance(ref, str) else None
    if match is None:
        raise IdentityError(
            f"{where}: identity.secret_key.secret is not a <scope>:<key> reference (the value is not shown: "
            "it may be a key pasted where a reference belongs)"
        )
    entry = next((e for e in _secrets_entries(record) if e.get("scope") == match[1] and e.get("key") == match[2]), None)
    if entry is None:
        raise IdentityError(
            f"{where}: identity.secret_key names a secret, but the secrets section declares no such entry (the "
            "reference is not shown: one that matches no entry may be a pasted key that happens to look like one)"
        )
    if entry.get("kind") != SECRET_KEY_KIND:
        raise IdentityError(
            f"{where}: identity.secret_key names secret {ref!r} of kind {entry.get('kind')!r}; "
            f"a secret key's entry has kind {SECRET_KEY_KIND!r}"
        )
    source = entry.get("source", DISK_SOURCE)
    if source == MINT:
        # The Django key is minted only by `secret_key: "mint"`; a pointer resolves a provisioned
        # envelope and keeps nothing (req-tap-bake-minted-secrets, "Not the Django secret key").
        raise IdentityError(
            f"{where}: identity.secret_key points at secret {ref!r}, whose source is {MINT!r}; "
            f'declare identity.secret_key "{MINT}" to have the installation mint its key'
        )
    secret_id = entry.get("secret_id", "")
    if not isinstance(source, str) or not source or not isinstance(secret_id, str):
        raise IdentityError(f"{where}: the secrets entry {ref!r} declares no usable source")
    return IdentityDeclaration(profile_id, grid_id, POINTER, ref, source, secret_id)


def _profile_id_from_env(environ: Mapping[str, str]) -> str:
    profile_id = (environ.get("TAP_BOOT_PROFILE") or "").strip()
    if not _PROFILE_ID.match(profile_id) or ".." in profile_id:
        raise IdentityError(f"TAP_BOOT_PROFILE {profile_id!r} does not name a boot record")
    return profile_id


def read_record(profile_id: str) -> dict[str, Any]:
    """Read ``boot/<profile_id>.boot.json`` as plain JSON."""
    if not _PROFILE_ID.match(profile_id) or ".." in profile_id:
        raise IdentityError(f"{profile_id!r} does not name a boot record")
    path = REPO_ROOT / "boot" / f"{profile_id}{_RECORD_SUFFIX}"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise IdentityError(f"boot record {profile_id!r} not found at {path}") from None
    except (OSError, ValueError) as exc:
        raise IdentityError(f"boot record {profile_id!r} unreadable: {exc}") from None
    if not isinstance(record, dict):
        raise IdentityError(f"boot record {profile_id!r} is not a JSON object")
    return record


def read_declaration(profile_id: str) -> IdentityDeclaration:
    """Read ``boot/<profile_id>.boot.json`` as plain JSON and parse its declaration."""
    return parse_declaration(read_record(profile_id), profile_id)


def environment_grid_id(environ: Mapping[str, str]) -> str:
    """``TAP_GRID_ID`` from the environment, for a record that declares ``grid_id: environment``."""
    value = (environ.get("TAP_GRID_ID") or "").strip()
    if not is_uuid7(value):
        raise IdentityError(
            f'the record declares grid_id "environment", but TAP_GRID_ID is {value or "unset"!r}, not a UUIDv7'
        )
    return value


def declared_grid_id(declaration: IdentityDeclaration, environ: Mapping[str, str]) -> str | None:
    """The grid id the initializer must adopt, or None for ``mint`` (whatever the volume keeps, or new)."""
    if declaration.grid_id == MINT:
        return None
    if declaration.grid_id == ENVIRONMENT:
        return environment_grid_id(environ)
    return declaration.grid_id


# =============================================================================
# Settings: the values, each from where the record says it lives
# =============================================================================


def _installation_store(environ: Mapping[str, str]) -> dict[str, Any]:
    """The initializer's kept identity, read for a ``mint`` declaration. Active, or refused."""
    root = environ.get("TAP_INSTALLATION_DIR") or ""
    if not _STORE_ROOT.match(root) or ".." in root:
        raise IdentityError(
            f"the record declares a minted value, kept in the installation volume, but TAP_INSTALLATION_DIR "
            f"is {root or 'unset'!r}"
        )
    path = Path(root) / IDENTITY_FILE
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise IdentityError(
            f"the record declares a minted value, but {path} does not exist: the initializer has not activated "
            "this installation"
        ) from None
    except (OSError, ValueError) as exc:
        raise IdentityError(f"{path} unreadable: {type(exc).__name__}") from None
    if not isinstance(stored, dict) or stored.get("schema") != STATE_SCHEMA or stored.get("status") != "active":
        raise IdentityError(f"{path} is not an active installation identity")
    return stored


@dataclass(frozen=True)
class SettingsIdentity:
    """What settings takes from the declaration. Never repr'd with a key or a password."""

    secret_key: str
    grid_id: str
    source: str
    #: The installation's role passwords, kept by the initializer; empty when it does not run (both
    #: fields ``environment``), where ``DATABASE_URL`` and ``TAP_SEARCH_READONLY_PASSWORD`` stand.
    owner_password: str = ""
    search_password: str = ""

    def __repr__(self) -> str:
        return f"SettingsIdentity(grid_id={self.grid_id!r}, source={self.source!r})"


def settings_identity(
    environ: Mapping[str, str], *, resolve_secret_key: Callable[[IdentityDeclaration], str]
) -> SettingsIdentity:
    """``SECRET_KEY`` and ``TAP_GRID_ID`` as the record declares them, for ``tap/settings.py``.

    With no record named (``TAP_BOOT_PROFILE`` unset: a host tool, or a test outside a stack) nothing
    is declared, and both values come from the environment, exactly as before the declaration; the
    entrypoint's road for an unnamed profile is ``core_dev``, which declares ``environment`` for both.
    A named record without the block, or with a value that cannot be read, raises.

    ``resolve_secret_key`` resolves a pointer (``tap.installation_secret.resolve_secret_key``). It is
    passed in rather than imported so this module stays stdlib-only: the entrypoint runs it with the
    image's interpreter before any venv exists, and the secret resolver needs the venv.

    Wherever the initializer runs it also keeps the database role passwords (always minted, never
    declared), and the owning role no longer answers to the deploy config's bootstrap password. So a
    record that needs the initializer also gives settings those two passwords from the installation
    volume, for a process that never saw the entrypoint's hand-off (the container's own health check
    is one). Such a process never ran the initializer either, so a named (or environment) grid id the
    volume contradicts is refused here too, naming both ids (req-tap-bake-identity-declared-3).
    """
    if not (environ.get("TAP_BOOT_PROFILE") or "").strip():
        return SettingsIdentity(
            (environ.get("SECRET_KEY") or "").strip(), environ.get("TAP_GRID_ID") or "", "no record named"
        )
    declaration = read_declaration(_profile_id_from_env(environ))
    stored = _installation_store(environ) if declaration.needs_initializer else {}
    if declaration.key_source == MINT:
        secret_key = str(stored.get("secret_key") or "")
        if not secret_key:
            raise IdentityError("the installation's identity holds no minted secret key")
    elif declaration.key_source == POINTER:
        secret_key = resolve_secret_key(declaration)
    else:
        secret_key = (environ.get("SECRET_KEY") or "").strip()
    if declaration.grid_id == MINT:
        grid_id = str(stored.get("grid_id") or "")
        if not is_uuid7(grid_id):
            raise IdentityError("the installation's identity holds no minted grid id")
    elif declaration.grid_id == ENVIRONMENT:
        grid_id = environ.get("TAP_GRID_ID") or ""
    else:
        grid_id = declaration.grid_id
    if declaration.needs_initializer and declaration.grid_id != MINT:
        # A process that never ran the initializer (a `docker exec`) must not stamp rows with an id
        # the installation volume contradicts: refused exactly as the initializer refuses it.
        grid_id = declared_grid_id(declaration, environ) or ""
        kept = str(stored.get("grid_id") or "")
        if kept != grid_id:
            raise IdentityError(
                f"the boot record declares grid id {grid_id}, but this installation volume carries grid id "
                f"{shown_id(kept)}: refusing to start. A grid id is shared only on purpose: declare the volume's "
                "id, or start against an empty installation"
            )
    owner_password = str(stored.get("owner_password") or "")
    search_password = str(stored.get("search_password") or "")
    if declaration.needs_initializer and not (owner_password and search_password):
        raise IdentityError("the installation's identity holds no database role passwords")
    return SettingsIdentity(
        secret_key, grid_id, f"record {declaration.profile_id!r}: grid_id {declaration.grid_mode}, "
        f"secret_key {declaration.key_source}", owner_password, search_password,
    )  # fmt: skip


def shown_id(value: object) -> str:
    """An id read from the installation volume, as shown in a refusal or a log line: its canonical UUID
    form, or a fixed marker. The volume is outside the process, so a value that is not a UUID is never
    written out as is: a tampered file cannot forge log lines (SonarCloud S5145)."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return "<not a uuid>"


def with_database_password(url: str, password: str) -> str:
    """``url`` with its password replaced (quoted); user, host, port, database and query kept."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{quote(unquote(parts.username or ''), safe='')}:{quote(password, safe='')}@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def main() -> int:
    """Print the record's declaration for the entrypoint: ``<initializer yes|no> <grid> <secret_key>``.

    The record is the one ``TAP_BOOT_PROFILE`` names (the entrypoint passes its resolved profile).
    stdout carries only that line; a missing or malformed declaration is a ``TAP-ABORT`` on stderr.
    """
    try:
        declaration = read_declaration(_profile_id_from_env(os.environ))
    except IdentityError as exc:
        print(f"TAP-ABORT: identity: {exc}", file=sys.stderr)
        return 1
    initializer = "yes" if declaration.needs_initializer else "no"
    print(f"{initializer} {declaration.grid_mode} {declaration.key_source}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
