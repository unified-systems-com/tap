"""Secrets an installation makes for itself (req-tap-bake-minted-secrets, tap#1904).

A boot record's ``secrets`` entry may declare ``"source": "mint"`` for a kind that has a generator
here. The initializer then makes the secret once, on the first start, and keeps it in the
installation volume as an ordinary secret envelope::

    <TAP_INSTALLATION_DIR>/secrets/<scope>/<key>.secret.json

**Create if absent, never replace** (owner note 2026-12-13: "it should not overwrite an existing
secret if it was set on a previous boot"). A later start finds the envelope and leaves it byte for
byte as it is. A valid envelope already at that place is kept whoever put it there. An envelope that
cannot be read, or is not valid for its kind, stops the start: a replacement would silently
invalidate everything the old secret signed (owner ruling 2026-12-13, Q86, D8).

Only kinds listed in :data:`GENERATORS` can be minted. A kind an outside party issues (an API token,
a client secret) has no generator, and a record naming ``mint`` for it is refused when the record is
loaded (``tap_boot.profile``).

Import-safe before Django is configured: the standard library only at import. ``cryptography`` is
imported inside the one generator that needs it, so the stdlib-only readers of a record can import
the names here.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

#: The ``source`` value of a ``secrets`` entry the installation mints.
MINT_SOURCE: Final = "mint"
#: The directory, under the installation volume, that holds minted envelopes.
MINTED_DIR: Final = "secrets"
#: The file suffix every secret envelope carries (``tap.secret_naming.SECRET_SUFFIX``).
_SECRET_SUFFIX: Final = ".secret.json"

#: RSA modulus of a minted signing key: the size ``mint_dev_oidc_signing_key`` makes, above the
#: 2048-bit floor ``req-tap-auth-oauth-server`` enforces (NIST SP 800-57: 128-bit strength).
OIDC_SIGNING_KEY_BITS: Final = 3072

MINTED: Final = "minted"
FOUND: Final = "found"


class MintedSecretError(Exception):
    """A minted secret could not be made or the stored one is unusable. Names no key material."""


@dataclass(frozen=True)
class MintEntry:
    """One ``secrets`` entry of a boot record that declares ``source: mint``."""

    scope: str
    key: str
    kind: str
    note: str = ""

    @property
    def qualified(self) -> str:
        return f"{self.scope}:{self.key}"


@dataclass(frozen=True)
class Generator:
    """How one kind is made, and how a stored one is told from a damaged one."""

    make: Callable[[], dict[str, Any]]
    check: Callable[[Mapping[str, Any]], None]


def _make_oidc_signing_key() -> dict[str, Any]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=OIDC_SIGNING_KEY_BITS)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return {"private_key_pem": pem}


def _check_oidc_signing_key(data: Mapping[str, Any]) -> None:
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    pem = data.get("private_key_pem")
    if not isinstance(pem, str) or not pem.strip():
        raise MintedSecretError("its data holds no private_key_pem")
    try:
        private_key = load_pem_private_key(pem.encode("utf-8"), password=None)
    except (ValueError, TypeError) as exc:  # parenthesised: this module parses on the host's Python 3.12
        raise MintedSecretError(
            f"its private_key_pem is not a readable unencrypted PEM private key ({type(exc).__name__})"
        ) from None
    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise MintedSecretError("its private_key_pem is not an RSA key")


#: The kinds an installation can mint. Adding a kind here is the whole of opting it in.
GENERATORS: Final[dict[str, Generator]] = {
    "oidc_signing_key": Generator(make=_make_oidc_signing_key, check=_check_oidc_signing_key),
}


def mint_entries(record: Mapping[str, Any]) -> tuple[MintEntry, ...]:
    """The record's ``secrets`` entries that declare ``source: mint``, in record order.

    Read from the raw record JSON, so the initializer can call it before any validated loader runs.
    An entry that is not an object, or lacks a string scope, key or kind, is refused: the validated
    loader refuses the same record, and the initializer must not mint from a shape it cannot name.
    """
    raw = record.get("secrets", [])
    if not isinstance(raw, list):
        raise MintedSecretError("the record's secrets section is not a list")
    entries = []
    for position, entry in enumerate(raw, start=1):
        if not isinstance(entry, Mapping) or entry.get("source") != MINT_SOURCE:
            continue
        scope, key, kind = entry.get("scope"), entry.get("key"), entry.get("kind")
        if not (isinstance(scope, str) and isinstance(key, str) and isinstance(kind, str) and scope and key and kind):
            raise MintedSecretError(f"secrets entry #{position} declares source mint without a scope, key and kind")
        if not _is_path_segment(scope) or not _is_path_segment(key):
            raise MintedSecretError(f"secrets entry #{position}: scope and key must be plain path segments")
        if kind not in GENERATORS:
            raise MintedSecretError(
                f"secrets entry {scope}:{key} declares source mint, but kind {kind!r} has no generator; "
                f"an installation can mint only: {', '.join(sorted(GENERATORS))}"
            )
        note = entry.get("note")
        entries.append(MintEntry(scope=scope, key=key, kind=kind, note=note if isinstance(note, str) else ""))
    return tuple(entries)


def _is_path_segment(value: str) -> bool:
    return value not in (".", "..") and "/" not in value and "\\" not in value and "\x00" not in value


def minted_root(installation_dir: Path) -> Path:
    """The directory under the installation volume that holds minted envelopes."""
    return installation_dir / MINTED_DIR


def envelope_path(installation_dir: Path, scope: str, key: str) -> Path:
    return minted_root(installation_dir) / scope / f"{key}{_SECRET_SUFFIX}"


def ensure(installation_dir: Path, entries: Iterable[MintEntry]) -> list[tuple[MintEntry, str]]:
    """Make each entry's secret if it is absent; leave a stored one exactly as it is.

    Returns ``(entry, "minted" | "found")`` per entry. Raises :class:`MintedSecretError`, having
    changed nothing for that entry, when a stored envelope is unreadable or not valid for its kind.
    The caller holds the installation lock, so two starts never mint the same secret.

    TAP-IMPLEMENTS: req-tap-bake-minted-secrets@477166ae2c63/adea87664dc7 (enforcement) — the one place a declared secret is
        minted: created when absent, never replaced, and refused when the stored one is damaged.
    """
    outcomes: list[tuple[MintEntry, str]] = []
    for entry in entries:
        path = envelope_path(installation_dir, entry.scope, entry.key)
        if path.exists() or path.is_symlink():
            _check_stored(path, entry)
            outcomes.append((entry, FOUND))
            continue
        generator = GENERATORS.get(entry.kind)
        if generator is None:
            raise MintedSecretError(f"secret {entry.qualified}: kind {entry.kind!r} has no generator")
        _write_new(path, _envelope(entry, generator.make()))
        outcomes.append((entry, MINTED))
    return outcomes


def _envelope(entry: MintEntry, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "scope": entry.scope,
        "key": entry.key,
        "kind": entry.kind,
        "description": entry.note or f"Minted by this installation at its first start (kind {entry.kind}).",
        "data": data,
        "metadata": {"minted_by": "tap.minted_secrets"},
    }


def _check_stored(path: Path, entry: MintEntry) -> None:
    where = f"minted secret {entry.qualified} at {path}"
    if path.is_symlink() or not path.is_file():
        raise MintedSecretError(f"{where} is not a regular file; nothing was minted and the file was left as it is")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MintedSecretError(
            f"{where} cannot be read ({type(exc).__name__}); nothing was minted and the file was left as it is"
        ) from None
    if not isinstance(document, dict) or not isinstance(document.get("data"), dict):
        raise MintedSecretError(f"{where} is not a secret envelope; nothing was minted and the file was left as it is")
    for field, expected in (("scope", entry.scope), ("key", entry.key), ("kind", entry.kind)):
        if document.get(field) != expected:
            raise MintedSecretError(
                f"{where} names {field} {document.get(field)!r}, expected {expected!r}; nothing was minted and "
                "the file was left as it is"
            )
    generator = GENERATORS.get(entry.kind)
    if generator is None:
        raise MintedSecretError(f"{where}: kind {entry.kind!r} has no generator")
    try:
        generator.check(document["data"])
    except MintedSecretError as exc:
        raise MintedSecretError(f"{where} is not valid for its kind: {exc}; nothing was minted") from None


def _write_new(path: Path, envelope: dict[str, Any]) -> None:
    """Create the envelope, readable by this user only; never over an existing file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(envelope, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        # link() fails if the target exists, so a file that appeared since the check is never replaced.
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
