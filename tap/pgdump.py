"""The one place TAP runs ``pg_dump`` (`req-tap-backup-database`, `req-boot-snapshot`).

The pre-migrate snapshot, the full backup and the schema-parity tooling all dump through here, so
connection handling, ``PGPASSWORD`` treatment and failure reporting cannot drift apart. The password is
handed to ``pg_dump`` in its environment, never on its command line (where ``ps`` shows it), and no
error raised here contains it.

Stdlib-only and settings-free: pre-boot and the backup tool call it before Django exists.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 — fixed argv: the resolved pg_dump / pg_restore binaries
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit


class DumpError(RuntimeError):
    """A dump could not be taken or verified. The message never contains a password."""


@dataclass(frozen=True)
class Connection:
    """``pg_dump`` connection flags and the environment overlay carrying the password."""

    flags: tuple[str, ...]
    env: dict[str, str] = field(repr=False)


def connection(database_url: str | None) -> Connection:
    """``database_url`` as a ``--dbname`` connection URI without any password, and a ``PGPASSWORD`` overlay.

    The URI keeps the database and every query option (``sslmode``, a socket directory), so libpq honours
    them as it would the full URL. A password moves to the environment wherever the URL carries it: in
    the userinfo or as a ``password`` query option, which libpq lets override the userinfo, so that one
    wins here too. Where the URL names no host, user or port (and no query option does), the snapshot's
    long-standing defaults are kept explicitly: ``localhost``, ``postgres``, ``5432``.
    """
    if not database_url:
        raise DumpError("DATABASE_URL is not set")
    parsed = urlsplit(database_url)
    if not parsed.path or parsed.path == "/":
        raise DumpError("DATABASE_URL has no database name")
    options = parse_qsl(parsed.query, keep_blank_values=True)
    query_passwords = [value for key, value in options if key == "password"]
    kept = [(key, value) for key, value in options if key != "password"]
    keys = {key for key, _ in kept}
    userinfo, _, hostport = parsed.netloc.rpartition("@")
    user = userinfo.partition(":")[0] or ("" if "user" in keys else "postgres")
    if not hostport and "host" not in keys and "hostaddr" not in keys:
        hostport = "localhost"
    if hostport and parsed.port is None and "port" not in keys:
        hostport = f"{hostport}:5432"
    netloc = f"{user}@{hostport}" if user else hostport
    query = urlencode(kept, safe="/:", quote_via=quote)
    dsn = urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))
    if query_passwords:
        password: str | None = query_passwords[-1]
    else:
        password = unquote(parsed.password) if parsed.password else None
    return Connection(("--dbname", dsn), {"PGPASSWORD": password} if password else {})


def _binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise DumpError(f"{name} is not on PATH")
    return path


def run_pg_dump(database_url: str | None, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run ``pg_dump <args> <connection flags>`` and return it; a non-zero exit raises ``DumpError``.

    TAP-IMPLEMENTS: req-tap-backup-database@0bd4d31b1e12/404bfae90fcd (derivation) — the one pg_dump invocation
        site in tap/: the pre-migrate snapshot, the backup and the parity tooling all dump here.
    """
    conn = connection(database_url)
    result = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_dump binary
        [_binary("pg_dump"), *args, *conn.flags],
        capture_output=True,
        text=True,
        env={**os.environ, **conn.env},
    )
    if result.returncode != 0:
        raise DumpError(f"pg_dump failed (exit {result.returncode}): {result.stderr.strip()}")
    return result


def table_of_contents(dump: Path) -> str:
    """``pg_restore --list`` of a custom-format dump: proof its header parses, not that its data loads."""
    listing = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_restore binary
        [_binary("pg_restore"), "--list", str(dump)],
        capture_output=True,
        text=True,
    )
    if listing.returncode != 0:
        raise DumpError(f"verification failed — {dump} not restorable: {listing.stderr.strip()}")
    return listing.stdout


def dump_custom(
    database_url: str | None,
    out_path: Path,
    *,
    snapshot: str | None = None,
    exclude_table_data: Iterable[str] = (),
) -> str:
    """Dump the database in custom format to ``out_path``, check it, and return its table of contents.

    ``snapshot`` is an exported snapshot id (``pg_export_snapshot()``), so a caller can read the same data
    the dump holds; ``exclude_table_data`` names tables whose rows are left out and whose schema is kept.
    """
    args = ["--format=custom", "--file", str(out_path)]
    if snapshot is not None:
        args += ["--snapshot", snapshot]
    for table in exclude_table_data:
        args += ["--exclude-table-data", table]
    run_pg_dump(database_url, args)
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise DumpError(f"pg_dump produced no/empty file at {out_path}")
    return table_of_contents(out_path)
