"""Making and checking the secrets an installation mints (req-tap-bake-minted-secrets, tap#1904).

The half of minting that needs ``cryptography``: one generator per kind in
``tap.minted_secrets.MINTABLE_KINDS``, and :func:`ensure`, which the initializer calls under the
installation lock.

**Create if absent, never replace** (owner note 2026-12-13: "it should not overwrite an existing
secret if it was set on a previous boot"). A later start finds the envelope and leaves it byte for
byte as it is. A valid envelope already at that place is kept whoever put it there. An envelope that
cannot be read, or is not valid for its kind, stops the start: a replacement would silently
invalidate everything the old secret signed (owner ruling 2026-12-13, Q86, D8).
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from tap.minted_secrets import FOUND, MINTED, MintedSecretError, MintEntry, envelope_path

#: RSA modulus of a minted signing key: the size ``mint_dev_oidc_signing_key`` makes, above the
#: 2048-bit floor ``req-tap-auth-oauth-server`` enforces (NIST SP 800-57: 128-bit strength).
OIDC_SIGNING_KEY_BITS: Final = 3072
#: The smallest RSA key the agent authorization server accepts (``tap_auth.idp_adapter.MIN_RSA_BITS``,
#: ``req-tap-auth-oauth-server``). A stored key below it is damaged for this purpose: found here, it
#: would be refused later by the reader, after the start had already gone on.
OIDC_SIGNING_KEY_MIN_BITS: Final = 2048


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
    if private_key.key_size < OIDC_SIGNING_KEY_MIN_BITS:
        raise MintedSecretError(
            f"its RSA key is {private_key.key_size} bits; at least {OIDC_SIGNING_KEY_MIN_BITS} are required"
        )


#: One generator per kind in ``tap.minted_secrets.MINTABLE_KINDS``; a test holds the two equal.
GENERATORS: Final[dict[str, Generator]] = {
    "oidc_signing_key": Generator(make=_make_oidc_signing_key, check=_check_oidc_signing_key),
}


def check_stored(installation_dir: Path, entries: Iterable[MintEntry]) -> dict[str, bool]:
    """Check every entry's stored envelope, writing nothing; return which entries are stored.

    Raises :class:`MintedSecretError` for a stored envelope that is unreadable or not valid for its
    kind. The initializer calls this before it writes anything at all, so a damaged secret stops a
    start before any identity is minted or any database password changed.
    """
    stored: dict[str, bool] = {}
    for entry in entries:
        path = envelope_path(installation_dir, entry.scope, entry.key)
        stored[entry.qualified] = path.exists() or path.is_symlink()
        if stored[entry.qualified]:
            _check_stored(path, entry)
        elif entry.kind not in GENERATORS:
            raise MintedSecretError(f"secret {entry.qualified}: kind {entry.kind!r} has no generator")
    return stored


def ensure(installation_dir: Path, entries: Iterable[MintEntry]) -> list[tuple[MintEntry, str]]:
    """Make each entry's secret if it is absent; leave a stored one exactly as it is.

    Returns ``(entry, "minted" | "found")`` per entry. Every stored secret is checked before any new
    one is made (:func:`check_stored`), so a damaged entry anywhere in the record raises
    :class:`MintedSecretError` with nothing written. The caller holds the installation lock, so two
    starts never mint the same secret.

    TAP-IMPLEMENTS: req-tap-bake-minted-secrets@da722b9ffea5/8a4896cd5e51 (enforcement) — the one place a declared secret is
        minted: created when absent, never replaced, and refused when the stored one is damaged.
    """
    wanted = list(entries)
    stored = check_stored(installation_dir, wanted)
    outcomes: list[tuple[MintEntry, str]] = []
    for entry in wanted:
        if stored[entry.qualified]:
            outcomes.append((entry, FOUND))
            continue
        path = envelope_path(installation_dir, entry.scope, entry.key)
        _write_new(installation_dir, path, _envelope(entry, GENERATORS[entry.kind].make()))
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
    if any(parent.is_symlink() for parent in (path.parent, path.parent.parent)):
        raise MintedSecretError(f"{where} sits under a linked directory; nothing was minted and nothing was read")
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
            # The stored value is never shown: a damaged or wrongly restored file may hold secret
            # material in any field, and this message reaches the start-up log.
            raise MintedSecretError(
                f"{where} does not name {field} {expected!r}; nothing was minted and the file was left as it is"
            )
    metadata = document.get("metadata")
    if isinstance(metadata, dict) and metadata.get("source"):
        # A minted secret holds its value inline. One that routes to a source would be validated here on
        # its inline data and then resolved by the readers from somewhere else.
        raise MintedSecretError(
            f"{where} routes its value to a secret source; a minted secret holds its value inline. "
            "Nothing was minted and the file was left as it is"
        )
    generator = GENERATORS.get(entry.kind)
    if generator is None:
        raise MintedSecretError(f"{where}: kind {entry.kind!r} has no generator")
    try:
        generator.check(document["data"])
    except MintedSecretError as exc:
        raise MintedSecretError(f"{where} is not valid for its kind: {exc}; nothing was minted") from None


def _write_new(installation_dir: Path, path: Path, envelope: dict[str, Any]) -> None:
    """Create the envelope, readable by this user only; never over an existing file."""
    _private_directory(installation_dir, path.parent)
    # A name nobody could have left there, created exclusively and never through a link: a staging file
    # must not truncate or follow anything already in a restored volume.
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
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


def _private_directory(installation_dir: Path, directory: Path) -> None:
    """Create ``directory`` under the installation volume, private to this user; never through a link.

    Every step from the installation directory down is checked, existing or not: a link anywhere
    between the volume and the envelope would send the secret somewhere else.
    """
    current = installation_dir
    for part in directory.relative_to(installation_dir).parts:
        current = current / part
        if current.is_symlink():
            raise MintedSecretError(f"{current} is a link; minted secrets are written only under real directories")
        if not current.exists():
            current.mkdir(mode=0o700)
        elif not current.is_dir():
            raise MintedSecretError(f"{current} is not a directory; minted secrets cannot be written under it")
