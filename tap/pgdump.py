"""The one place TAP runs ``pg_dump`` (`req-tap-backup-database`, `req-boot-snapshot`).

The pre-migrate snapshot, the full backup and the schema-parity tooling all dump through here, so
connection handling, ``PGPASSWORD`` treatment and failure reporting cannot drift apart. The password is
handed to ``pg_dump`` in its environment, never on its command line (where ``ps`` shows it), and no
error raised here contains it.

Stdlib-only and settings-free: pre-boot and the backup tool call it before Django exists.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 — fixed argv: the resolved pg_dump / pg_restore binaries
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit


class DumpError(RuntimeError):
    """A dump could not be taken or verified. The message never contains a password."""


@dataclass(frozen=True)
class Connection:
    """``pg_dump`` connection flags and the environment overlay carrying the password."""

    flags: tuple[str, ...]
    env: dict[str, str] = field(repr=False)
    #: Query options left out under ``drop_unsupported`` (names only; never values).
    dropped: tuple[str, ...] = ()


#: libpq connection options a URL may carry as query parameters, and the environment variable libpq
#: reads for each (PostgreSQL docs, "Environment Variables"). An option travels to pg_dump in its
#: environment variable, never on the command line, so a credential among them (the password) is never
#: in process arguments. An option with no environment variable is refused, by name and never by value.
LIBPQ_ENVIRONMENT: dict[str, str] = {
    "application_name": "PGAPPNAME",
    "channel_binding": "PGCHANNELBINDING",
    "client_encoding": "PGCLIENTENCODING",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "gssdelegation": "PGGSSDELEGATION",
    "gssencmode": "PGGSSENCMODE",
    "gsslib": "PGGSSLIB",
    "hostaddr": "PGHOSTADDR",
    "krbsrvname": "PGKRBSRVNAME",
    "load_balance_hosts": "PGLOADBALANCEHOSTS",
    "options": "PGOPTIONS",
    "passfile": "PGPASSFILE",
    "password": "PGPASSWORD",  # nosec B105 — the name of libpq's environment variable, not a password
    "require_auth": "PGREQUIREAUTH",
    "requirepeer": "PGREQUIREPEER",
    "service": "PGSERVICE",
    "ssl_max_protocol_version": "PGSSLMAXPROTOCOLVERSION",
    "ssl_min_protocol_version": "PGSSLMINPROTOCOLVERSION",
    "sslcert": "PGSSLCERT",
    "sslcertmode": "PGSSLCERTMODE",
    "sslcompression": "PGSSLCOMPRESSION",
    "sslcrl": "PGSSLCRL",
    "sslcrldir": "PGSSLCRLDIR",
    "sslkey": "PGSSLKEY",
    "sslmode": "PGSSLMODE",
    "sslnegotiation": "PGSSLNEGOTIATION",
    "sslrootcert": "PGSSLROOTCERT",
    "sslsni": "PGSSLSNI",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
}
#: Options that name the connection's endpoint: they become the explicit flags, as libpq lets a query
#: option override the URL's own component.
_ENDPOINT_OPTIONS = frozenset({"host", "port", "user", "dbname"})


def _query_options(query: str) -> list[tuple[str, str]]:
    """``key=value`` pairs, percent-decoded as libpq decodes a URI (a ``+`` stays a ``+``)."""
    pairs: list[tuple[str, str]] = []
    for item in filter(None, query.split("&")):
        key, _, value = item.partition("=")
        pairs.append((unquote(key), unquote(value)))
    return pairs


def connection(database_url: str | None, *, drop_unsupported: bool = False) -> Connection:
    """Connection flags for ``pg_dump`` and the environment overlay carrying everything else.

    The command line holds only ``--host``, ``--port``, ``--username`` and ``--dbname``, with the
    pre-migrate snapshot's long-standing defaults (``localhost``, ``5432``, ``postgres``) where the URL
    names none; a query option naming one of them wins, as in libpq. The password, from the userinfo
    or from a ``password`` query option (which wins, as in libpq), and every other query option travel
    in libpq's environment variables. An option libpq cannot read from the environment
    (``sslpassword``, the keepalive settings) is refused, naming the option and never its value; under
    ``drop_unsupported`` it is left out instead and named in ``Connection.dropped``, for the pre-migrate
    snapshot, which always dumped without the URL's options and must not stop a boot that worked
    (owner ruling Q312a, 2026-12-21).
    """
    if not database_url:
        raise DumpError("DATABASE_URL is not set")
    parsed = urlsplit(database_url)
    if not parsed.path or parsed.path == "/":
        raise DumpError("DATABASE_URL has no database name")
    endpoint = {
        "host": parsed.hostname or "localhost",
        "port": str(parsed.port or 5432),
        "user": unquote(parsed.username or "postgres"),
        "dbname": parsed.path.lstrip("/"),
    }
    env = {"PGPASSWORD": unquote(parsed.password)} if parsed.password else {}
    unsupported: list[str] = []
    for key, value in _query_options(parsed.query):
        if key in _ENDPOINT_OPTIONS:
            endpoint[key] = value
        elif key in LIBPQ_ENVIRONMENT:
            env[LIBPQ_ENVIRONMENT[key]] = value
        else:
            unsupported.append(key)
    if unsupported and not drop_unsupported:
        names = ", ".join(sorted({repr(k) for k in unsupported}))
        raise DumpError(
            f"DATABASE_URL carries connection option(s) {names} that pg_dump can only take on its command line, "
            "where any process can read it; set it another way (a libpq service file, PGSERVICE)"
        )
    flags = (
        "--host",
        endpoint["host"],
        "--port",
        endpoint["port"],
        "--username",
        endpoint["user"],
        "--dbname",
        endpoint["dbname"],
    )
    return Connection(flags, env, tuple(sorted(set(unsupported))))


def _binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise DumpError(f"{name} is not on PATH")
    return path


def run_pg_dump(
    database_url: str | None, args: Sequence[str], *, drop_unsupported: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run ``pg_dump <args> <connection flags>`` and return it; a non-zero exit raises ``DumpError``.

    TAP-IMPLEMENTS: req-tap-backup-database@513fc80edcbb/9894be5e95df (derivation) — the one pg_dump invocation
        site in tap/: the pre-migrate snapshot, the backup and the parity tooling all dump here.
    """
    conn = connection(database_url, drop_unsupported=drop_unsupported)
    result = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_dump binary
        [_binary("pg_dump"), *args, *conn.flags],
        capture_output=True,
        text=True,
        env={**os.environ, **conn.env},
    )
    if result.returncode != 0:
        raise DumpError(f"pg_dump failed (exit {result.returncode}): {result.stderr.strip()}")
    return result


def client_version() -> tuple[str, int]:
    """``pg_dump --version``, and the client's major version (a backup refuses a client older than the server)."""
    out = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_dump binary
        [_binary("pg_dump"), "--version"],
        capture_output=True,
        text=True,
    )
    match = re.search(r"(\d+)(?:\.\d+)?", out.stdout)
    if out.returncode != 0 or match is None:
        raise DumpError(f"pg_dump --version failed: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout.strip(), int(match.group(1))


def table_of_contents(dump: Path) -> str:
    """``pg_restore --list`` of a custom-format dump: proof its header parses, not that its data loads."""
    listing = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_restore binary  # NOSONAR (S8705) — argument list, shell=False; the dump is a file under the operator-supplied CLI path; the operator already holds the host  # fmt: skip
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
    drop_unsupported: bool = False,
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
    run_pg_dump(database_url, args, drop_unsupported=drop_unsupported)
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise DumpError(f"pg_dump produced no/empty file at {out_path}")
    return table_of_contents(out_path)


def restore_custom(database_url: str | None, dump: Path) -> None:
    """Load a custom-format dump into the (empty) database, all or nothing: one transaction, stopping
    at the first error.

    Ownership and grants are not restored: the connecting role owns what it loads, and boot provisions
    the search role and its grants again (``tap_grid.search_role``), so a new cluster that has no such
    role yet loads the same as the old one.
    """
    conn = connection(database_url)
    result = subprocess.run(  # nosec B603  # nosemgrep — fixed argv: the resolved pg_restore binary  # NOSONAR (S8705) — argument list, shell=False; the dump is a file under the operator-supplied CLI path; the operator already holds the host  # fmt: skip
        [
            _binary("pg_restore"),
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            *conn.flags,
            str(dump),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, **conn.env},
    )
    if result.returncode != 0:
        raise DumpError(f"pg_restore failed (exit {result.returncode}): {result.stderr.strip()}")
