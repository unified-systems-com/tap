"""Generate pointer envelopes from a boot record's secrets section (req-tap-aws-secrets).

On a host whose secrets live in a cloud store, nothing secret is written to any filesystem.
At each start, before TAP loads its secrets, this writes one **pointer envelope** per
``aws_secrets_manager`` entry into the secrets root: the envelope identity (scope, key,
kind), the entry's note as the description, empty ``data``, and ``metadata.source`` /
``metadata.source_ref`` naming the secret. TAP then resolves the value in memory through
the secret-source seam (``tap.runtime_secrets.apply_source``). ``disk`` entries are left
alone: their envelopes are provisioned on disk as before.

Each generated file carries ``metadata.generated_by`` so a later run can remove the pointers
it wrote for entries the record no longer declares. A file without that marker is never
touched.

Settings-free and import-safe like ``tap.preboot`` and ``tap.runtime_secrets``: it runs
before Django is configured, from the raw record JSON. The record must already have passed
schema validation (stage-0 verifies it); this module re-checks only what it relies on.

    TAP_SECRETS_ROOT=<secrets root> python -m tap.secret_pointers --record boot/acme.boot.json --prefix tap/acme/

The pointers go into the secrets root TAP itself reads (``tap.secrets_root.resolve()``), never a
directory named on the command line, so they cannot land anywhere TAP would not look.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from tap import secrets_root
from tap.secret_naming import SECRET_SUFFIX

AWS_SOURCE = "aws_secrets_manager"
GENERATED_BY = "tap.secret_pointers"
# The same shapes the boot schema enforces: `secret_id` is a Secrets Manager NAME, never an ARN;
# scope and key become a directory and a file name, so they must be plain path segments.
_SECRET_ID = re.compile(r"^(?!arn:)[A-Za-z0-9/_+=.@-]{1,512}$")
_SCOPE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_KEY = re.compile(r"^[a-z][a-z0-9_-]*$")


class SecretPointerError(Exception):
    """The record's secrets section cannot be turned into pointers. Names no value."""


def _entries(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = record.get("secrets", record.get("required_secrets", []))
    if not isinstance(raw, list):
        raise SecretPointerError("the record's secrets section is not a list")
    return [e for e in raw if isinstance(e, Mapping)]


def pointer_envelopes(record: Mapping[str, Any], *, prefix: str) -> list[dict[str, Any]]:
    """The pointer envelopes for the record's ``aws_secrets_manager`` entries.

    Refuses (req-tap-aws-secrets-2) any ``secret_id`` that is missing, is an ARN, or lies
    outside ``prefix``. ``prefix`` is required and non-empty: there is no "anywhere" default.

    ``prefix`` is a path segment boundary, not a string prefix: ``tap/acme`` and ``tap/acme/``
    both confine to names under ``tap/acme/``, so ``tap/acme-other/x`` is outside either. The
    deployment schema already ends the prefix in ``/``; this does not rely on its caller (tap#1782).
    """
    if not prefix or not prefix.strip().strip("/"):
        raise SecretPointerError("a Secrets Manager prefix is required (the deployment's secrets.prefix)")
    if "" in (prefix[:-1] if prefix.endswith("/") else prefix).split("/"):
        raise SecretPointerError(f"the prefix {prefix!r} has an empty path segment")
    under = prefix.rstrip("/") + "/"
    envelopes = []
    for entry in _entries(record):
        if entry.get("source") != AWS_SOURCE:
            continue
        scope, key = entry.get("scope"), entry.get("key")
        if not (isinstance(scope, str) and _SCOPE.match(scope) and isinstance(key, str) and _KEY.match(key)):
            raise SecretPointerError("a secrets entry has a scope or key that is not a plain name")
        ref = f"{scope}:{key}"
        secret_id = entry.get("secret_id")
        if not isinstance(secret_id, str) or not _SECRET_ID.match(secret_id):
            raise SecretPointerError(f"secret {ref}: secret_id must be a Secrets Manager name, not an ARN")
        if not secret_id.startswith(under):
            raise SecretPointerError(f"secret {ref}: secret_id {secret_id!r} lies outside the prefix {under!r}")
        envelopes.append(
            {
                "scope": entry["scope"],
                "key": entry["key"],
                "kind": entry["kind"],
                "description": entry.get("note", ""),
                "data": {},
                "metadata": {
                    "source": AWS_SOURCE,
                    "source_ref": {"secret_id": secret_id},
                    "generated_by": GENERATED_BY,
                },
            }
        )
    return envelopes


def _generated(path: Path) -> bool:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return (
        isinstance(doc, dict)
        and isinstance(doc.get("metadata"), dict)
        and (doc["metadata"].get("generated_by") == GENERATED_BY)
    )


def _hand_made_identities(root: Path) -> set[tuple[str, str]]:
    """The ``(scope, key)`` of every envelope under ``root`` that this module did not generate."""
    found: set[tuple[str, str]] = set()
    for path in root.rglob(f"*{SECRET_SUFFIX}"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        if isinstance(doc, dict) and not _generated(path):
            found.add((str(doc.get("scope")), str(doc.get("key"))))
    return found


def write_pointer_envelopes(envelopes: Iterable[Mapping[str, Any]], out: Path) -> list[Path]:
    """Write ``envelopes`` under ``out`` as ``<scope>/<key>.secret.json`` (mode 0600), and remove
    pointers an earlier run generated that are no longer wanted. Returns the written paths.

    Refuses, before writing anything, when a hand-made envelope with the same identity exists
    anywhere under ``out``: overwriting it would destroy a provisioned credential, and leaving
    it would let it shadow the pointer (the lookup takes the first match). Migrating an entry
    from ``disk`` means removing its old envelope first."""
    out.mkdir(parents=True, exist_ok=True)
    root = out.resolve()
    planned: list[tuple[Path, Mapping[str, Any], bool]] = []
    occupied: list[str] = []
    for env in envelopes:
        scope, key = str(env["scope"]), str(env["key"])
        if not (_SCOPE.match(scope) and _KEY.match(key)):
            raise SecretPointerError("a pointer's scope or key is not a plain name")
        path = root / scope / f"{key}{SECRET_SUFFIX}"
        # Never follow a link: a symlinked scope directory or file would redirect the write
        # to whatever it names (tap#1782).
        if path.parent.is_symlink() or path.is_symlink():
            raise SecretPointerError(f"the pointer for {scope}:{key} would be written through a symlink")
        if not path.resolve().is_relative_to(root):
            raise SecretPointerError("a pointer would land outside the secrets root")
        # The identity check below only sees envelopes that declare this scope and key. A file
        # already at the destination that this module did not generate is replaced by nothing,
        # whatever it declares: overwriting it would destroy a provisioned credential.
        existed = path.exists()
        if existed and not _generated(path):
            occupied.append(f"{scope}:{key}")
        planned.append((path, env, existed))
    clashes = sorted(
        f"{s}:{k}" for s, k in _hand_made_identities(root) & {(str(e["scope"]), str(e["key"])) for _, e, _ in planned}
    )
    if clashes:
        raise SecretPointerError(
            f"{len(clashes)} pointer(s) would replace or be shadowed by a hand-made envelope; remove the "
            "old envelope(s) before switching those entries to aws_secrets_manager"
        )
    if occupied:
        raise SecretPointerError(
            f"{len(occupied)} pointer(s) would replace a hand-made file at its destination "
            f"({', '.join(sorted(occupied))}); move or remove those files first"
        )
    wanted: list[Path] = []
    for path, env, existed in planned:
        path.parent.mkdir(parents=True, exist_ok=True)
        # A unique, exclusively created staging file: always 0600, and never an existing file
        # or a symlink someone else placed.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(env, fh, indent=2, sort_keys=True)
                fh.write("\n")
            if existed:
                os.replace(tmp, path)  # replaces a pointer this module generated, checked above
            else:
                # Nothing was there at planning. Link, never replace, so a credential someone
                # creates at this path in the meantime is refused and kept, not overwritten.
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    raise SecretPointerError(
                        f"a file appeared at {path.relative_to(root)} while pointers were written; "
                        "it is kept, and nothing replaced it"
                    ) from None
                Path(tmp).unlink()
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        wanted.append(path)
    keep = set(wanted)
    for path in root.rglob(f"*{SECRET_SUFFIX}"):
        if path.resolve() not in keep and _generated(path):
            path.unlink()
    return wanted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--record", required=True, type=Path, help="the boot record JSON (already verified)")
    parser.add_argument("--prefix", required=True, help="the Secrets Manager prefix every secret_id must sit under")
    args = parser.parse_args(argv)
    out = secrets_root.resolve()
    if out is None:
        print("secret pointers: refused: TAP_SECRETS_ROOT is not set", file=sys.stderr)
        return 1
    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise SecretPointerError("the record is not a JSON object")
        written = write_pointer_envelopes(pointer_envelopes(record, prefix=args.prefix), out)
    except (OSError, ValueError, SecretPointerError) as exc:
        print(f"secret pointers: refused: {exc}", file=sys.stderr)
        return 1
    print(f"secret pointers: wrote {len(written)} pointer envelope(s) under {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
