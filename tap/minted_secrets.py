"""What a boot record asks an installation to mint for itself (req-tap-bake-minted-secrets, tap#1904).

A boot record's ``secrets`` entry may declare ``"source": "mint"`` for a kind the installation can
generate. The initializer then makes the secret once, on the first start, and keeps it in the
installation volume as an ordinary secret envelope::

    <TAP_INSTALLATION_DIR>/secrets/<scope>/<key>.secret.json

This module is the declaration half: which entries ask for it, which kinds may, and where the
envelope lives. It is **standard library only**, because host-run modules that read a record before
any container exists import it (``tap/secrets_root.py``, ``tap_boot/profile.py``). The making and
checking of the secrets themselves needs ``cryptography`` and lives in ``tap.minted_generators``,
which only the initializer imports.

Only kinds in :data:`MINTABLE_KINDS` can be minted. A kind an outside party issues (an API token, a
client secret) is not among them, and a record naming ``mint`` for it is refused when the record is
loaded (``tap_boot.profile``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

#: The ``source`` value of a ``secrets`` entry the installation mints.
MINT_SOURCE: Final = "mint"
#: The directory, under the installation volume, that holds minted envelopes.
MINTED_DIR: Final = "secrets"
#: The file suffix every secret envelope carries (``tap.secret_naming.SECRET_SUFFIX``).
_SECRET_SUFFIX: Final = ".secret.json"

MINTED: Final = "minted"
FOUND: Final = "found"

#: The kinds an installation can mint. Each has a generator in ``tap.minted_generators``, and a test
#: holds the two lists equal. Adding a kind is one line here and one generator there.
MINTABLE_KINDS: Final[frozenset[str]] = frozenset({"oidc_signing_key"})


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


def mint_entries(record: Mapping[str, Any]) -> tuple[MintEntry, ...]:
    """The record's ``secrets`` entries that declare ``source: mint``, in record order.

    Read from the raw record JSON, so the initializer can call it before any validated loader runs.
    An entry that is not an object, or lacks a string scope, key or kind, is refused: the validated
    loader refuses the same record, and the initializer must not mint from a shape it cannot name.
    """
    # The deprecated `required_secrets` alias is read as the validated loader reads it, so the two
    # never disagree about what a record asks to have minted.
    raw = record.get("secrets", record.get("required_secrets", []))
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
        if kind not in MINTABLE_KINDS:
            raise MintedSecretError(
                f"secrets entry {scope}:{key} declares source mint, but kind {kind!r} has no generator; "
                f"an installation can mint only: {', '.join(sorted(MINTABLE_KINDS))}"
            )
        note = entry.get("note")
        entries.append(MintEntry(scope=scope, key=key, kind=kind, note=note if isinstance(note, str) else ""))
    return tuple(entries)


def _is_path_segment(value: str) -> bool:
    return value not in (".", "..") and "/" not in value and "\\" not in value and "\x00" not in value


#: What an installation directory may be: absolute, plain path characters, no parent step. The one
#: rule the initializer writes by and the runtime reads by.
_INSTALLATION_DIR = re.compile(r"^/[A-Za-z0-9._/-]+$")


def is_installation_dir(raw: str) -> bool:
    """True when ``raw`` is a path the initializer would accept as ``TAP_INSTALLATION_DIR``."""
    return bool(_INSTALLATION_DIR.match(raw)) and ".." not in raw


def minted_root(installation_dir: Path) -> Path:
    """The directory under the installation volume that holds minted envelopes."""
    return installation_dir / MINTED_DIR


def envelope_path(installation_dir: Path, scope: str, key: str) -> Path:
    return minted_root(installation_dir) / scope / f"{key}{_SECRET_SUFFIX}"
