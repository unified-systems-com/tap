"""Hold the drive-browser venv to the pinned, hash-checked install (drive-browser skill).

``scripts/drive-browser install`` installs ``requirements.txt`` with ``pip --require-hashes`` into a
fresh venv and then runs ``stamp``, which writes a marker into the venv. ``drive`` runs ``check``
before it starts a browser. A venv the pinned install did not make (one left over from the older,
unpinned setup, or one ``TAP_PLAYWRIGHT_VENV`` points at) has no marker, or one that does not match,
and is refused. ``check`` holds, against the marker and the requirements file on disk now:

* the requirements file's sha256 is the one the install used, so a bumped pin needs a fresh install;
* each pinned distribution is installed at exactly its pinned version, and nothing is installed
  besides the pins and the venv's own installer (pip, setuptools, wheel);
* each distribution's ``RECORD`` is byte-for-byte the one written by the hash-checked install, and every
  file a pinned distribution's ``RECORD`` hashes still has that hash, so a later ``pip install`` or an
  edited file is caught;
* the ``.pth`` files (which run code at interpreter start) are exactly the ones present at install;
* the interpreter ``drive`` hands the minted session to is the one ``install`` stamped: ``bin/python``
  resolves (through every symlink) to the same real path, that file has the same sha256, and the venv's
  ``pyvenv.cfg`` (which tells that interpreter where its base and site-packages are) has the same
  sha256. A swapped ``bin/python``, a re-pointed symlink, or an upgraded base interpreter is refused
  until ``install`` runs again into a fresh venv.

What it does not prove: that the marker was written by ``install`` rather than by hand. The marker is
the binding between the hash-checked download and the files on disk; anyone who can write the venv can
rewrite it. It refuses drift and leftovers, not a deliberate forgery by the venv's owner, and a file
swapped between ``check`` and the wrapper's exec is outside what a check can see.

Usage: ``scripts/py venv_check.py stamp|check <venv> <requirements.txt>``. Exit 0 when the venv holds,
2 with the reason on stderr when it does not. Standard library only; runs on the host at the
repository's syntax floor.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import sys
from email.parser import HeaderParser
from pathlib import Path

MARKER = "tap-drive-browser-install.json"
#: Installed by the venv tooling itself, never by a pin; still bound to the marker by RECORD hash.
INSTALLER_DISTS = frozenset({"pip", "setuptools", "wheel"})
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")


class VenvRefused(Exception):
    """The venv is not the pinned, hash-checked install."""


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def pins(requirements: Path) -> dict[str, str]:
    """``{normalised name: version}`` for every ``name==version`` line."""
    found: dict[str, str] = {}
    for line in requirements.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(line.strip())
        if match:
            found[_norm(match.group(1))] = match.group(2)
    if not found:
        raise VenvRefused(f"{requirements} pins nothing")
    return found


def site_packages(venv: Path) -> Path:
    """The venv's one ``lib/python3.N/site-packages``."""
    found = sorted((venv / "lib").glob("python3*/site-packages"))
    if len(found) != 1:
        raise VenvRefused(f"{venv} has {len(found)} lib/python3*/site-packages directories; expected one")
    return found[0]


def installed(site: Path) -> dict[str, tuple[str, Path]]:
    """``{normalised name: (version, dist-info dir)}`` for every distribution in ``site``."""
    dists: dict[str, tuple[str, Path]] = {}
    for info in sorted(site.glob("*.dist-info")):
        meta = info / "METADATA"
        if not meta.is_file():
            raise VenvRefused(f"{info.name} has no METADATA")
        headers = HeaderParser().parsestr(meta.read_text(encoding="utf-8", errors="replace"))
        name, version = headers.get("Name"), headers.get("Version")
        if not name or not version:
            raise VenvRefused(f"{info.name} has no Name or Version")
        if _norm(name) in dists:
            raise VenvRefused(f"{name} is installed twice")
        dists[_norm(name)] = (version, info)
    for egg in site.glob("*.egg-info"):
        raise VenvRefused(f"{egg.name}: an egg install is not from the hash-checked wheels")
    return dists


def verify_record(site: Path, venv: Path, info: Path) -> None:
    """Every file the distribution's RECORD hashes exists inside the venv with that hash."""
    root = os.path.realpath(venv)
    with (info / "RECORD").open(encoding="utf-8", newline="") as handle:
        rows = [row for row in csv.reader(handle) if row]
    for row in rows:
        if len(row) != 3:
            raise VenvRefused(f"{info.name}/RECORD has a malformed row: {row!r}")
        path, digest, _size = row
        if not digest:
            continue
        algo, _, expected = digest.partition("=")
        if algo != "sha256":
            raise VenvRefused(f"{info.name}/RECORD uses {algo!r}, not sha256: {path}")
        target = os.path.realpath(os.path.join(site, path))
        if os.path.commonpath([root, target]) != root:
            raise VenvRefused(f"{info.name}/RECORD names a file outside the venv: {path}")
        if not os.path.isfile(target):
            raise VenvRefused(f"{info.name}: {path} is missing")
        raw = bytes.fromhex(_sha256_file(Path(target)))
        actual = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        if actual != expected:
            raise VenvRefused(f"{info.name}: {path} does not match its RECORD hash; it changed after install")


def interpreter(venv: Path) -> dict[str, str]:
    """The interpreter ``bin/python`` runs: its real path and sha256, and ``pyvenv.cfg``'s sha256."""
    exe = venv / "bin" / "python"
    real = os.path.realpath(exe)
    if not os.path.isfile(real):
        raise VenvRefused(f"{exe} does not resolve to a regular file")
    cfg = venv / "pyvenv.cfg"
    if cfg.is_symlink() or not cfg.is_file():
        raise VenvRefused(f"{cfg} is missing or is not a regular file")
    return {"path": real, "sha256": _sha256_file(Path(real)), "pyvenv_cfg_sha256": _sha256_file(cfg)}


def snapshot(venv: Path, requirements: Path) -> dict[str, object]:
    """What the marker records, computed from disk; refuses a venv that is not the pinned closure."""
    wanted = pins(requirements)
    site = site_packages(venv)
    dists = installed(site)
    for name, version in wanted.items():
        if name not in dists:
            raise VenvRefused(f"{name}=={version} is not installed")
        if dists[name][0] != version:
            raise VenvRefused(f"{name} is {dists[name][0]}, but requirements.txt pins {version}")
    extra = sorted(set(dists) - set(wanted) - INSTALLER_DISTS)
    if extra:
        raise VenvRefused(f"installed but not pinned: {extra}")
    for name in wanted:
        verify_record(site, venv, dists[name][1])
    return {
        "requirements_sha256": _sha256_file(requirements),
        "dists": {
            name: {"version": version, "record_sha256": _sha256_file(info / "RECORD")}
            for name, (version, info) in sorted(dists.items())
        },
        "pth": {p.name: _sha256_file(p) for p in sorted(site.glob("*.pth"))},
        "interpreter": interpreter(venv),
    }


def stamp(venv: Path, requirements: Path) -> None:
    """Write the marker. Run by ``install`` right after the hash-checked ``pip install``, never by ``drive``."""
    data = json.dumps(snapshot(venv, requirements), indent=2, sort_keys=True) + "\n"
    tmp = venv / f".{MARKER}.tmp"
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, venv / MARKER)


def check(venv: Path, requirements: Path) -> None:
    """Refuse unless the venv is still exactly what ``stamp`` recorded for this requirements file."""
    marker = venv / MARKER
    if not marker.is_file():
        raise VenvRefused(
            f"{venv} was not made by the pinned, hash-checked install (no {MARKER}); a leftover or hand-made venv "
            "is refused"
        )
    try:
        recorded = json.loads(marker.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise VenvRefused(f"{marker} does not parse: {exc}") from None
    if recorded.get("requirements_sha256") != _sha256_file(requirements):
        raise VenvRefused("requirements.txt changed since this venv was installed; install again")
    now = snapshot(venv, requirements)
    if now["interpreter"] != recorded.get("interpreter"):
        raise VenvRefused(
            "the venv's interpreter (bin/python's real path or hash, or pyvenv.cfg) is not the one the "
            "hash-checked install stamped; remove the venv and install again"
        )
    if now != recorded:
        raise VenvRefused("the venv's distributions or .pth files changed since the hash-checked install")


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in ("stamp", "check"):
        print("usage: venv_check.py stamp|check <venv> <requirements.txt>", file=sys.stderr)
        return 2
    action, venv, requirements = argv[1], Path(argv[2]), Path(argv[3])
    try:
        (stamp if action == "stamp" else check)(venv, requirements)
    except (VenvRefused, OSError) as exc:
        print(f"drive-browser: venv {venv} refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
