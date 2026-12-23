"""TAP full backup: ``python -m tap.backup <create|verify>`` (`specs/spec-tap-backup.md`).

A full backup is the archive that recreates this instance as it was when it was taken: the database
inside one exported snapshot, the boot profile byte for byte, every registered environment variable,
and a manifest that says what the archive holds, what it leaves out and why. This module is the
**settings-free primitive** (`req-tap-backup-command`): it never calls ``django.setup()``, never
imports a plugin, and needs only the database's address, the installation volume and the file tree.
``manage.py backup`` (``tap_boot``) is a thin wrapper over :func:`main`, and ``scripts/tap-backup``
drives ``--mode maintenance`` from the host.

This build is phase 1 of the spec's Build Order: ``create --only db`` and ``verify`` without
``--restore``. Every option a later phase delivers is refused, naming the phase that delivers it, so
nobody reads an absent component as captured.

The database password is never printed, logged, put on a command line or written into a member: the
dump primitive (``tap.pgdump``) hands it to ``pg_dump`` in its environment, and the environment member
carries ``DATABASE_URL`` with its password removed.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import tarfile
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from compression import zstd
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any, Final, NoReturn
from urllib.parse import unquote, urlsplit, urlunsplit

from tap import env_registry, installation_identity, pgdump
from tap.credential_patterns import scan_text

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
SCHEMA_PATH: Final = Path(__file__).resolve().parent / "schemas" / "backup-manifest.schema.json"
MANIFEST_SCHEMA_ID: Final = "tap.backup-manifest/1"
DIGEST_SCHEMA_ID: Final = "tap.backup-digest/1"
SPEC: Final = "specs/spec-tap-backup.md"

MANIFEST: Final = "MANIFEST.json"
SUMS: Final = "SHA256SUMS"
DUMP: Final = "db/tap.dump"
TOC: Final = "db/toc.txt"
PROFILE: Final = "boot/profile.boot.json"
ENV_FILE: Final = "env/tap.env"

#: Written into a staging directory the moment it is created. A later ``create`` removes a leftover
#: staging directory, and the ``.partial`` files of the same name, only when this marker names it.
STAGING_MARKER: Final = ".tap-backup-staging"
# The staging marker's line recording that the new sidecar is about to go under its final name.
PHASE_SIDECAR: Final = "phase: sidecar"
#: Held (``flock``, exclusive) by a ``create`` for its whole run, in its own output directory only, so a
#: second ``create`` into that directory never mistakes the first one's staging for a killed run's.
LOCK_FILE: Final = ".tap-backup.lock"
ARCHIVE_SUFFIX: Final = ".tar.zst"
_NAME: Final = re.compile(r"^tap-backup-[0-9a-f-]{36}-\d{8}T\d{6}Z$")

#: Exit status: 2 for a refusal before anything is touched (a declaration, a phase, a usage error),
#: 1 for a failure while capturing or checking.
EXIT_REFUSED: Final = 2
EXIT_FAILED: Final = 1


class BackupError(RuntimeError):
    """``create`` or ``verify`` failed. The message never holds a password or a secret value."""


class Refused(BackupError):
    """Refused before anything was touched: a missing declaration, a later phase, a usage error."""


# =============================================================================
# Components (req-tap-backup-forensic-default, req-tap-backup-manifest)
# =============================================================================

DB_PHASE: Final = "db"
FILES_PHASE: Final = "files"
CORE: Final = "core"

#: Every component an archive declares, and the phase that takes it. ``core`` components are in every
#: archive. There is no default-off entry here (`req-tap-backup-forensic-default-3`): a component is
#: left out only by a request (``--only``, ``--skip``, a declaration), or by one of the fixed states the
#: spec names, which :func:`contents` sets explicitly and a test holds to that list.
COMPONENTS: Final[dict[str, str]] = {
    "db": DB_PHASE,
    "db-history-data": DB_PHASE,
    "db-transient-data": DB_PHASE,
    "db-roles": DB_PHASE,
    "boot-profile": CORE,
    "environment": CORE,
    "file-store": FILES_PHASE,
    "plugin-data": FILES_PHASE,
    "plugin-caches": FILES_PHASE,
    "installation": FILES_PHASE,
    "local-plugins": FILES_PHASE,
    "logs": FILES_PHASE,
    "secrets-inventory": FILES_PHASE,
    "secret-values": FILES_PHASE,
    "secret-key": CORE,
    "dev-credentials": CORE,
    "app-logs": CORE,
}

#: ``--skip`` names a component; these cannot be skipped, and the refusal says why
#: (`req-tap-backup-forensic-default-4`).
UNSKIPPABLE: Final[dict[str, str]] = {
    "manifest": "it says what the archive holds; without it the archive cannot be read",
    "hashes": "they are how every reader detects a damaged member",
    "boot-profile": "a restore boots from it",
    "environment": "a restore starts the stack with it",
}
SKIPPABLE: Final = ("db", "file-store", "plugin-data", "local-plugins", "logs")

DB_ROLES_WHY: Final = (
    "cluster-level: the initializer re-keys the roles it needs, and boot re-provisions the search role"
)
APP_LOGS_WHY: Final = "stderr application logs are not gathered (req-tap-backup-app-logs, Backlog)"
DEV_CREDENTIALS_NOTE: Final = "a development admin password in plaintext; no flag includes it"


def phase_refusal(option: str, phase: int, what: str) -> Refused:
    """A refusal for an option a later phase of the Build Order delivers, naming that phase."""
    return Refused(
        f"{option}: {what} arrives in phase {phase} of the Build Order ({SPEC}); this build takes only "
        "the database (create --only db)"
    )


# =============================================================================
# The command line (req-tap-backup-command, req-tap-backup-declarations)
# =============================================================================


class _Parser(argparse.ArgumentParser):
    """argparse, raising instead of exiting, so every refusal leaves the same way."""

    def error(self, message: str) -> NoReturn:
        raise Refused(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m tap.backup", description="TAP full backup (specs/spec-tap-backup.md).")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    create = commands.add_parser("create", help="take a full backup")
    create.add_argument("--reason", help="why this archive exists (required, non-blank)")
    create.add_argument("--mode", choices=("live", "maintenance"), help="live, or maintenance (required)")
    create.add_argument("--secret-key", choices=("include", "exclude"), help="whether the secret key travels")
    create.add_argument("--secrets", choices=("include", "exclude"), help="whether secret values travel")
    password = create.add_mutually_exclusive_group()
    password.add_argument("--password-prompt", action="store_true", help="ask for the archive password")
    password.add_argument("--password-file", metavar="PATH", help="read the archive password from PATH")
    password.add_argument("--no-password", action="store_true", help="write an unencrypted archive")
    create.add_argument("--only", choices=(DB_PHASE, FILES_PHASE), help="take one phase: db or files")
    create.add_argument("--skip", action="append", default=[], metavar="COMPONENT", help="leave a component out")
    create.add_argument("--exclude-history", action="store_true", help="leave history tables' rows out")
    create.add_argument("--exclude-transient", action="store_true", help="leave session and task-queue rows out")
    create.add_argument("--vendor-all", action="store_true", help="also vendor downloadable plugins")
    create.add_argument("--include-caches", action="store_true", help="also take plugin cache directories")
    create.add_argument("--output", metavar="DIR", help="output directory (default .tap-backups/)")
    create.add_argument("--replace", action="store_true", help="replace an archive of the same name")

    verify = commands.add_parser("verify", help="check an archive")
    verify.add_argument("archive", help="the .tar.zst archive")
    verify.add_argument("--expected-digest", metavar="HEX", help="the archive digest kept outside the archive")
    verify.add_argument("--restore", action="store_true", help="also load the dump into a scratch database")
    verify.add_argument("--trust-unanchored", action="store_true", help="allow --restore without a digest")

    commands.add_parser("inspect", help="not built yet")
    commands.add_parser("restore-prepare", help="phase 3")
    return parser


@dataclass(frozen=True)
class Plan:
    """What one ``create`` takes, decided before anything is touched."""

    reason: str
    mode: str
    secret_key: str
    secrets: str
    #: Where the archive password comes from ("prompt", "file", "environment"), or None under
    #: --no-password. Never the password itself.
    password_source: str | None
    only: str
    skips: tuple[str, ...]
    exclude_history: bool
    exclude_transient: bool
    output: Path
    replace: bool


def plan_create(args: argparse.Namespace, environ: Mapping[str, str]) -> Plan:
    """Check every declaration and phase, and return the plan; refuse before touching anything.

    Missing declarations are named all at once (`req-tap-backup-declarations-1`). Then the rules that
    hold in every phase (secrets need a password; the core cannot be skipped), then the options a later
    phase of the Build Order delivers, each naming its phase.

    TAP-IMPLEMENTS: req-tap-backup-declarations@e83ba60585fe/e87a0d698e3b (derivation) —
        every declaration is checked here, before anything is touched.
    """
    password_sources = [
        name
        for name, given in (
            ("prompt", args.password_prompt),
            ("file", args.password_file is not None),
            ("environment", bool(environ.get("TAP_BACKUP_PASSWORD"))),
        )
        if given
    ]
    missing = []
    if not (args.reason or "").strip():
        missing.append("--reason (non-blank text)")
    if args.mode is None:
        missing.append("--mode live|maintenance")
    if args.secret_key is None:
        missing.append("--secret-key include|exclude")
    if args.secrets is None:
        missing.append("--secrets include|exclude")
    if not password_sources and not args.no_password:
        missing.append("a password (--password-prompt, --password-file PATH or TAP_BACKUP_PASSWORD) or --no-password")
    if missing:
        raise Refused("create needs every declaration; none has a default. Missing: " + "; ".join(missing))
    if args.no_password and password_sources:
        raise Refused(
            f"--no-password contradicts the password given by {', '.join(password_sources)}; declare one or the other"
        )
    if len(password_sources) > 1:
        raise Refused(f"more than one password source given ({', '.join(password_sources)}); give one")
    if args.no_password and "include" in (args.secrets, args.secret_key):
        raise Refused(
            "--secrets include and --secret-key include each need a password: a secret value never sits in an "
            "unencrypted archive"
        )
    for name in args.skip:
        if name in UNSKIPPABLE:
            raise Refused(f"--skip {name} is refused: {UNSKIPPABLE[name]}")
        if name not in SKIPPABLE:
            raise Refused(f"--skip {name}: no such component; --skip takes one of {', '.join(SKIPPABLE)}")

    if args.only is None:
        raise phase_refusal("create without --only", 2, "the files phase (everything beyond the database)")
    if args.only == FILES_PHASE:
        raise phase_refusal("--only files", 2, "the files phase")
    for name in args.skip:
        if name == "db":
            raise Refused("--skip db under --only db leaves no phase to take; --only files is phase 2")
        raise phase_refusal(f"--skip {name}", 2, f"the {name} component")
    if args.vendor_all:
        raise phase_refusal("--vendor-all", 2, "plugin vendoring")
    if args.include_caches:
        raise phase_refusal("--include-caches", 2, "plugin data")
    if password_sources:
        raise phase_refusal(f"a password ({password_sources[0]})", 4, "archive encryption")
    if "include" in (args.secrets, args.secret_key):
        raise phase_refusal("--secrets include / --secret-key include", 4, "secret values")  # unreachable today
    return Plan(
        reason=args.reason.strip(),
        mode=args.mode,
        secret_key=args.secret_key,
        secrets=args.secrets,
        password_source=password_sources[0] if password_sources else None,
        only=args.only,
        skips=tuple(args.skip),
        exclude_history=args.exclude_history,
        exclude_transient=args.exclude_transient,
        output=Path(args.output or environ.get("TAP_BACKUP_DIR") or REPO_ROOT / ".tap-backups"),
        replace=args.replace,
    )


def check_maintenance(plan: Plan, environ: Mapping[str, str]) -> str | None:
    """``--mode maintenance`` only under ``scripts/tap-backup``, which stopped the services for it.

    The wrapper stops web and workers from the host and marks the run with the time it did
    (`req-tap-backup-consistency`). A run without that mark would record a still moment that never
    happened, so it is refused. Returns the recorded stop time, or None in ``live`` mode.

    TAP-IMPLEMENTS: req-tap-backup-consistency@49dc50b2ba61/9bc6e0704294 (derivation) —
        the mode's rule inside the tool; scripts/tap-backup stops and restarts the services.
    """
    if plan.mode != "maintenance":
        return None
    stopped_at = (environ.get("TAP_BACKUP_SERVICES_STOPPED_AT") or "").strip()
    if not stopped_at:
        raise Refused(
            "--mode maintenance runs only under scripts/tap-backup, which stops the web and worker services "
            "from the host first; a process cannot stop its own stack"
        )
    return stopped_at


# =============================================================================
# Inputs: identity, the database address, the environment, the boot profile
# =============================================================================


@dataclass(frozen=True)
class Source:
    """Where the capture reads from. ``url`` carries the live password: never shown."""

    grid_id: str
    profile_id: str
    url: str = field(repr=False)
    identity_source: str


def resolve_source(environ: Mapping[str, str]) -> Source:
    """The grid id, the active profile and the database URL with the live owner password.

    Activation re-keys the owning role, so on an initialized installation the deploy config's
    ``DATABASE_URL`` still carries the dead bootstrap password. The live one is read from the
    installation volume through the reader settings uses, and only the password is replaced
    (`req-tap-backup-command-5`). Where the record declares both fields ``environment`` there is nothing
    on the volume, and the environment's ``DATABASE_URL`` stands. The secret key is never resolved here.
    """
    profile_id = (environ.get("TAP_BOOT_PROFILE") or "core_dev").strip()
    scoped = {**environ, "TAP_BOOT_PROFILE": profile_id}
    try:
        identity = installation_identity.settings_identity(scoped, resolve_secret_key=lambda _declaration: "")
    except installation_identity.IdentityError as exc:
        raise BackupError(f"the installation identity cannot be read: {exc}") from None
    url = (environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise BackupError("DATABASE_URL is not set")
    if identity.owner_password:
        url = installation_identity.with_database_password(url, identity.owner_password)
    if not installation_identity.is_uuid7(identity.grid_id):
        raise BackupError(f"this instance has no grid id ({identity.source}); an archive is named by it")
    return Source(identity.grid_id, profile_id, url, identity.source)


#: libpq connection options that carry a credential, removed from a URL's query along with its userinfo
#: password.
CREDENTIAL_OPTIONS: Final = frozenset({"password", "sslpassword"})


def without_password(url: str) -> str:
    """``url`` with every password removed: the userinfo password, and the ``password`` and
    ``sslpassword`` query options. User, host, port, database and the other query options are kept."""
    parts = urlsplit(url)
    netloc = parts.netloc
    if parts.password is not None:
        userinfo, host = netloc.rsplit("@", 1)
        netloc = f"{userinfo.split(':', 1)[0]}@{host}"
    # libpq percent-decodes a query key before reading it, so the key is compared decoded; every option
    # kept is kept byte for byte.
    query = "&".join(
        option
        for option in parts.query.split("&")
        if option and unquote(option.split("=", 1)[0]) not in CREDENTIAL_OPTIONS
    )
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def check_environment(environ: Mapping[str, str]) -> None:
    """Refuse a variable that looks like TAP's and is not registered (`req-tap-backup-env-2`)."""
    unknown = env_registry.unregistered(environ)
    if unknown:
        raise Refused(
            "these environment variables look like TAP's but are not in tap/env_registry.py, so the backup "
            f"cannot tell whether a restore needs them: {', '.join(sorted(unknown))}"
        )


def _dotenv_value(value: str) -> str:
    """A value in the form compose's ``.env`` reads back unchanged."""
    if "'" not in value and "\n" not in value:
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("$", "$$")
    return f'"{escaped}"'


def environment_member(environ: Mapping[str, str]) -> str:
    """``env/tap.env``: every ``setting`` and ``wiring`` variable set, in compose ``.env`` form.

    ``wiring`` variables follow a marker comment, because restore prepare shows them and lets the
    operator change them for the new host. ``DATABASE_URL`` loses its password
    (`req-tap-backup-env-7`). ``secret``, ``minted`` and ``runtime`` variables are never written here.

    TAP-IMPLEMENTS: req-tap-backup-env@d06f681e615e/341f3dffbc2f (derivation) —
        the environment member, from the registry's classes.
    """
    settings, wiring = [], []
    for name in sorted(environ):
        kind = env_registry.classify(name)
        if kind == env_registry.SETTING:
            settings.append(f"{name}={_dotenv_value(environ[name])}")
        elif kind == env_registry.WIRING:
            value = without_password(environ[name]) if name == "DATABASE_URL" else environ[name]
            wiring.append(f"{name}={_dotenv_value(value)}")
    lines = [
        "# TAP full backup: the instance's registered environment (req-tap-backup-env).",
        "# setting: the instance's own settings.",
        *settings,
        "# wiring: host wiring; restore prepare shows these and lets the operator change them.",
        *wiring,
    ]
    return "\n".join(lines) + "\n"


def boot_profiles(profile_id: str) -> list[tuple[str, Path]]:
    """The active boot profile, and the derived development profile when it exists (`req-tap-backup-boot`).

    Resolved as the entrypoint resolves ``TAP_BOOT_PROFILE`` (unset means ``core_dev``), and read byte
    for byte from ``boot/``.

    TAP-IMPLEMENTS: req-tap-backup-boot@8d28358eac31/5d18391bf51c (derivation) —
        the active boot profile, resolved as the entrypoint resolves it.
    """
    boot = REPO_ROOT / "boot"
    active = boot / f"{profile_id}.boot.json"
    if not active.is_file():
        raise BackupError(f"the active boot profile {profile_id!r} is not at {active}")
    members = [(PROFILE, active)]
    base = profile_id.removesuffix("__dev")
    derived = boot / f"{base}__dev.boot.json"
    if derived.is_file() and derived != active:
        members.append((f"boot/derived/{derived.name}", derived))
    return members


def leak_check(member: str, text: str) -> None:
    """Abort when a member about to be written holds a credential shape (`req-tap-backup-env-4`).

    Names the member and the pattern, never the matched value.
    """
    hits = scan_text(text, path=member)
    if hits:
        found = ", ".join(sorted({f"{hit.pattern} (line {hit.line})" for hit in hits}))
        raise BackupError(f"{member} holds what looks like a credential: {found}; no archive was written")


# =============================================================================
# The database, inside one exported snapshot (req-tap-backup-database, req-tap-backup-consistency)
# =============================================================================


@dataclass
class DatabaseFacts:
    server_version: str
    server_major: int
    client_version: str
    extensions: dict[str, str]
    migrations: dict[str, str]
    tables: dict[str, dict[str, Any]]
    keystones: list[dict[str, Any]]
    snapshot_at: str
    toc: str = ""


def pg_dump_version() -> tuple[str, int]:
    """``pg_dump --version`` and its major version, through the shared primitive."""
    try:
        return pgdump.client_version()
    except pgdump.DumpError as exc:
        raise BackupError(str(exc)) from None


def _history_tables(cur: Any) -> set[str]:
    """Tables simple-history writes: those carrying its ``history_id``, ``history_date`` and ``history_type``."""
    cur.execute(
        """
        SELECT table_schema || '.' || table_name FROM information_schema.columns
        WHERE column_name IN ('history_id', 'history_date', 'history_type')
          AND table_schema NOT IN ('pg_catalog', 'information_schema')
        GROUP BY table_schema, table_name HAVING count(DISTINCT column_name) = 3
        """
    )
    return {row[0] for row in cur.fetchall()}


#: Session and task-queue state (`--exclude-transient`): login sessions, and the task queue's jobs,
#: claims, processes and schedules, which a restored instance starts without.
TRANSIENT: Final = re.compile(r"^public\.(django_session|steady_queue_[a-z_]+)$")


def capture_database(
    url: str,
    dump_path: Path,
    *,
    exclude_history: bool,
    exclude_transient: bool,
    before_dump: Callable[[], None] = lambda: None,
) -> DatabaseFacts:
    """Dump the database inside one exported ``REPEATABLE READ`` snapshot, and read its facts there.

    The migration heads, the row counts and the keystones describe exactly the data the dump holds
    (`req-tap-backup-database`): they are read in the transaction whose snapshot ``pg_dump --snapshot``
    is handed. A ``pg_dump`` client older than the server is refused before anything is dumped
    (`req-tap-backup-database-4`).
    """
    import psycopg
    from psycopg import sql

    client_version, client_major = pg_dump_version()
    try:
        conn = psycopg.connect(url, autocommit=False)
    except psycopg.Error as exc:
        raise BackupError(f"cannot connect to the database: {type(exc).__name__}: {_first_line(exc)}") from None
    with conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute("SELECT current_setting('server_version'), current_setting('server_version_num')::int")
            server_version, server_num = _row(cur)
            server_major = server_num // 10000
            if client_major < server_major:
                raise BackupError(
                    f"pg_dump {client_major} is older than the server's Postgres {server_major} "
                    f"({client_version}; server {server_version}): a dump would fail or be incomplete"
                )
            cur.execute("SELECT pg_export_snapshot(), clock_timestamp()")
            snapshot, snapshot_at = _row(cur)
            cur.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname")
            extensions: dict[str, str] = dict(cur.fetchall())
            cur.execute("SELECT DISTINCT ON (app) app, name FROM django_migrations ORDER BY app, applied DESC, id DESC")
            migrations: dict[str, str] = dict(cur.fetchall())
            history = _history_tables(cur)
            cur.execute(
                "SELECT schemaname, tablename FROM pg_tables "
                "WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY schemaname, tablename"
            )
            tables: dict[str, dict[str, Any]] = {}
            excluded: list[str] = []
            for schema, table in cur.fetchall():
                qualified = f"{schema}.{table}"
                # Composed with psycopg.sql.Identifier, which quotes each name: no string concatenation.
                count = sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
                cur.execute(count)  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — names quoted by psycopg.sql.Identifier  # fmt: skip
                entry: dict[str, Any] = {"rows": _row(cur)[0]}
                if (exclude_history and qualified in history) or (exclude_transient and TRANSIENT.match(qualified)):
                    entry["data_excluded"] = True
                    excluded.append(f'"{schema}"."{table}"')
                tables[qualified] = entry
            cur.execute("SELECT name, description FROM grid_keystone ORDER BY id")
            keystones = [{"name": name, "description": description} for name, description in cur.fetchall()]
            before_dump()
            try:
                toc = pgdump.dump_custom(url, dump_path, snapshot=snapshot, exclude_table_data=excluded)
            except pgdump.DumpError as exc:
                raise BackupError(f"database dump failed: {exc}") from None
        conn.rollback()
    return DatabaseFacts(
        server_version=server_version,
        server_major=server_major,
        client_version=client_version,
        extensions=extensions,
        migrations=migrations,
        tables=tables,
        keystones=keystones,
        snapshot_at=_iso(snapshot_at),
        toc=toc,
    )


def _row(cur: Any) -> tuple[Any, ...]:
    """The one row a query returns; a query that returns none is a broken server, said so."""
    row = cur.fetchone()
    if row is None:  # pragma: no cover — every query here returns exactly one row
        raise BackupError("the database returned no row where one was expected")
    return tuple(row)


def _first_line(exc: BaseException) -> str:
    return (str(exc).strip().splitlines() or [""])[0]


# =============================================================================
# The manifest (req-tap-backup-manifest)
# =============================================================================


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    """The archive name's UTC stamp."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def now() -> str:
    return _iso(datetime.now(UTC))


def operator(environ: Mapping[str, str]) -> dict[str, Any]:
    """Who ran the capture, as the host says; unverified, because every source is locally mutable."""
    for source in ("TAP_BACKUP_OPERATOR", "USER", "LOGNAME"):
        value = (environ.get(source) or "").strip()
        if value:
            return {"name": value, "source": source, "verified": False}
    return {"name": None, "source": None, "verified": False}


def tap_version() -> str | None:
    try:
        from tap.core_version import core_tap_version

        return core_tap_version()
    except Exception:  # noqa: BLE001 — a version that cannot be read is recorded unknown, not fatal
        return None


def contents(plan: Plan, members: Mapping[str, list[str]]) -> dict[str, dict[str, Any]]:
    """One entry per component, each in exactly one of the four states (`req-tap-backup-manifest-3`).

    TAP-IMPLEMENTS: req-tap-backup-forensic-default@90c202a474ce/ec1152ddb236 (derivation) —
        every component's state, from the registry and the request.
    """
    out: dict[str, dict[str, Any]] = {}
    for name, phase in COMPONENTS.items():
        if name in members:
            out[name] = {"state": "included", "members": members[name]}
        elif name == "db-roles":
            out[name] = {"state": "not-captured", "why": DB_ROLES_WHY}
        elif name == "app-logs":
            out[name] = {"state": "not-captured", "why": APP_LOGS_WHY}
        elif name == "dev-credentials":
            out[name] = {"state": "omitted", "by": "default", "note": DEV_CREDENTIALS_NOTE}
        elif name == "secret-key":
            out[name] = {"state": "omitted", "by": "request", "note": "--secret-key exclude"}
        elif name == "secret-values":
            out[name] = {"state": "omitted", "by": "request", "note": "--secrets exclude"}
        elif name == "db-history-data" and plan.exclude_history:
            out[name] = {"state": "omitted", "by": "request", "note": "--exclude-history; schema still dumped"}
        elif name == "db-transient-data" and plan.exclude_transient:
            out[name] = {"state": "omitted", "by": "request", "note": "--exclude-transient; schema still dumped"}
        elif phase != plan.only and phase != CORE:
            out[name] = {"state": "omitted", "by": "request", "note": f"--only {plan.only}"}
        else:  # pragma: no cover — a component in the phase taken is always captured
            raise BackupError(f"component {name!r} was neither captured nor declared left out")
    return out


def build_manifest(
    *,
    plan: Plan,
    source: Source,
    facts: DatabaseFacts,
    members: Mapping[str, list[str]],
    started_at: str,
    services_stopped_at: str | None,
    environ: Mapping[str, str],
    argv: Sequence[str],
) -> dict[str, Any]:
    """MANIFEST.json: acquisition, instance and contents. Facts that cannot be read are null, and
    ``instance.unknown`` says why for each.

    TAP-IMPLEMENTS: req-tap-backup-manifest@273a28556e84/acb3e901501c (derivation) —
        the one place MANIFEST.json is built.
    """
    unknown: dict[str, str] = {}
    commit = (environ.get("TAP_BACKUP_HOST_COMMIT") or "").strip() or None
    dirty_flag = (environ.get("TAP_BACKUP_HOST_DIRTY") or "").strip()
    dirty = {"true": True, "false": False}.get(dirty_flag)
    images = {
        "web": (environ.get("TAP_BACKUP_IMAGE_WEB") or "").strip() or None,
        "db": (environ.get("TAP_BACKUP_IMAGE_DB") or "").strip() or None,
    }
    if commit is None:
        unknown["tap_commit"] = "no git checkout is readable here; scripts/tap-backup records it from the host"
    if dirty is None:
        unknown["tap_dirty"] = "no git checkout is readable here; scripts/tap-backup records it from the host"
    for role, digest in images.items():
        if digest is None:
            unknown[f"images.{role}"] = "a container cannot read its image digest; scripts/tap-backup records it"
    unknown["plugins"] = "the plugin inventory is taken by the files phase (phase 2 of the Build Order)"
    version = tap_version()
    if version is None:
        unknown["tap_version"] = "no installed metadata and no pyproject.toml"
    return {
        "schema": MANIFEST_SCHEMA_ID,
        "acquisition": {
            "reason": plan.reason,
            "operator": operator(environ),
            "host": socket.gethostname(),
            "tool": {"name": "tap.backup", "tap_version": version, "tap_commit": commit},
            "mode": plan.mode,
            "services_stopped_at": services_stopped_at,
            "services_stopped_by": "scripts/tap-backup" if services_stopped_at else None,
            "declarations": {
                "secret_key": plan.secret_key,
                "secrets": plan.secrets,
                "password_given": plan.password_source is not None,
                "only": plan.only,
                "skip": list(plan.skips),
                "exclude_history": plan.exclude_history,
                "exclude_transient": plan.exclude_transient,
            },
            "started_at": started_at,
            "db_snapshot_at": facts.snapshot_at,
            "finished_at": now(),
            "command_line": list(argv),
            "consistency": (
                "the database is one MVCC snapshot; this archive holds no file components"
                if plan.only == DB_PHASE
                else "the database is one MVCC snapshot; file components were captured after it"
            ),
        },
        "instance": {
            "grid_id": source.grid_id,
            "boot_profile": source.profile_id,
            "identity_source": source.identity_source,
            "tap_version": version,
            "tap_commit": commit,
            "tap_dirty": dirty,
            "images": images,
            "postgres": {"server": facts.server_version, "pg_dump": facts.client_version},
            "extensions": facts.extensions,
            "migrations": facts.migrations,
            "tables": facts.tables,
            "plugins": None,
            "keystones": facts.keystones,
            "unknown": unknown,
        },
        "contents": contents(plan, members),
    }


def load_schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema


def validate_manifest(manifest: Any) -> None:
    """Raise :class:`BackupError` naming the first violation of ``backup-manifest.schema.json``."""
    import jsonschema

    validator = jsonschema.Draft202012Validator(load_schema())
    errors = sorted(validator.iter_errors(manifest), key=lambda e: list(e.absolute_path))
    if errors:
        where = "/".join(str(p) for p in errors[0].absolute_path) or "(root)"
        raise BackupError(f"MANIFEST.json does not match its schema at {where}: {errors[0].message}")


# =============================================================================
# Output: staging, packing, publishing (req-tap-backup-output, req-tap-backup-integrity)
# =============================================================================


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sums_text(staging: Path, names: Sequence[str]) -> str:
    """``SHA256SUMS`` in ``sha256sum`` format: every member but itself, ``MANIFEST.json`` included.

    TAP-IMPLEMENTS: req-tap-backup-integrity@01a65705527c/90aa874699e1 (derivation) —
        the member hashes, whose SHA-256 is the archive digest.
    """
    return "".join(f"{sha256_file(staging / name)}  {name}\n" for name in sorted(names))


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def pack(staging: Path, names: Sequence[str], target: Path) -> None:
    """A POSIX tar of the members, ``MANIFEST.json`` first and ``SHA256SUMS`` second, through zstd."""
    order = [MANIFEST, SUMS, *sorted(n for n in names if n not in (MANIFEST, SUMS))]
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw, zstd.ZstdFile(raw, "w") as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name in order:
                path = staging / name
                info = tarfile.TarInfo(name)
                info.size = path.stat().st_size
                info.mode = 0o600
                info.mtime = int(path.stat().st_mtime)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as handle:
                    tar.addfile(info, handle)


@dataclass
class Output:
    """The paths of one ``create`` in its output directory."""

    directory: Path
    name: str

    @property
    def staging(self) -> Path:
        return self.directory / f"{self.name}.staging"

    @property
    def archive(self) -> Path:
        return self.directory / f"{self.name}{ARCHIVE_SUFFIX}"

    @property
    def sidecar(self) -> Path:
        return self.directory / f"{self.name}{ARCHIVE_SUFFIX}.digest"

    def partial(self, path: Path) -> Path:
        return path.with_name(path.name + ".partial")

    def previous(self, path: Path) -> Path:
        return path.with_name(path.name + ".previous")


def prepare_output(directory: Path) -> list[str]:
    """Create the output directory ``0700``, and clear what a killed ``create`` left behind.

    A leftover is removed only when its staging directory carries the tool's marker naming it; a
    ``.previous`` pair whose archive never arrived is put back under its name. Returns what it did,
    for the operator to read.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    done = []
    for staging in sorted(directory.glob("tap-backup-*.staging")):
        name = staging.name.removesuffix(".staging")
        marker = staging / STAGING_MARKER
        lines = marker.read_text(encoding="utf-8").splitlines() if marker.is_file() else []
        if not (_NAME.match(name) and lines and lines[0] == name):
            continue
        out = Output(directory, name)
        # Written before the new sidecar's rename: from then on a sidecar under the final name is the
        # new one, and before it never is. Durable across a SIGKILL, unlike anything in memory.
        sidecar_published = PHASE_SIDECAR in lines[1:]
        for path in (out.partial(out.archive), out.partial(out.sidecar)):
            if path.exists():
                path.unlink()
                done.append(f"removed the leftover {path.name}")
        # The archive's rename is the commit point, so the pair is recovered together, keyed on it.
        old_archive, old_sidecar = out.previous(out.archive), out.previous(out.sidecar)
        if sidecar_published and out.archive.exists():  # the new pair was published: the old one is superseded
            for kept in (old_archive, old_sidecar):
                if kept.exists():
                    kept.unlink()
                    done.append(f"removed the superseded {kept.name}")
        else:  # the new archive never arrived: its sidecar goes, and any old pair comes back
            done += _roll_back(out, drop_sidecar=sidecar_published)
        shutil.rmtree(staging)
        done.append(f"removed the leftover {staging.name}")
    return done


def _roll_back(out: Output, *, drop_sidecar: bool) -> list[str]:
    """Put the old pair back: the one sequence ``publish()``'s rollback and recovery both run.

    Our sidecar goes (when the caller knows the final one is ours), the phase is withdrawn, then the old
    sidecar comes back, then the old archive. Each step is safe to repeat, so a kill at any point leaves
    a state the next recovery settles the same way. Returns what it did, for the operator to read.
    """
    done = []
    if drop_sidecar and out.sidecar.exists():
        out.sidecar.unlink()
        done.append(f"removed {out.sidecar.name}, whose archive never arrived")
    _withdraw_phase(out.staging, out.name)
    for kept, path in ((out.previous(out.sidecar), out.sidecar), (out.previous(out.archive), out.archive)):
        if kept.exists() and not path.exists():
            kept.rename(path)
            done.append(f"put {path.name} back from {kept.name}")
    return done


def _withdraw_phase(staging: Path, name: str) -> None:
    """Take the sidecar phase off the staging marker, atomically, before any old file comes back.

    A recovery or rollback killed part-way then never reads a restored old digest as the new one.
    """
    if not staging.is_dir():
        return
    fresh = staging / (STAGING_MARKER + ".new")
    fresh.write_text(name + "\n", encoding="utf-8")
    fresh.replace(staging / STAGING_MARKER)


def publish(out: Output, *, replace: bool, digest_doc: bytes, fail_at: str | None = None) -> None:
    """Write the sidecar, then publish: sidecar into place first, the archive **last**.

    Under ``--replace`` the old pair is kept as ``.previous`` until the new pair is in place, and put
    back on any failure (`req-tap-backup-output-4`, `-6`). ``fail_at`` names a step to fail at, for tests.
    """
    archive_partial = out.partial(out.archive)
    sidecar_partial = out.partial(out.sidecar)
    moved: list[tuple[Path, Path]] = []
    try:
        _step(fail_at, "sidecar-write")
        _write_private(sidecar_partial, digest_doc)
        if replace:
            for path in (out.archive, out.sidecar):
                if path.exists():
                    moved.append((out.previous(path), path))  # recorded first: a stop after the rename is undone
                    path.rename(out.previous(path))
        with (out.staging / STAGING_MARKER).open("a", encoding="utf-8") as marker:
            marker.write(PHASE_SIDECAR + "\n")  # before the rename; see prepare_output
        _step(fail_at, "sidecar-rename")
        sidecar_partial.rename(out.sidecar)
        _step(fail_at, "archive-rename")
        archive_partial.rename(out.archive)
    except BaseException:
        # The sidecar under the final name is this call's exactly when it holds this call's digest
        # document: a stop between any two steps leaves either that or the old sidecar, never in doubt.
        ours = not out.archive.exists() and out.sidecar.exists() and out.sidecar.read_bytes() == digest_doc
        _roll_back(out, drop_sidecar=ours)
        raise
    for kept, _original in moved:
        kept.unlink(missing_ok=True)


def _step(fail_at: str | None, step: str) -> None:
    if fail_at == step:
        raise BackupError(f"injected failure at {step}")


def create(
    plan: Plan,
    environ: Mapping[str, str],
    argv: Sequence[str],
    *,
    fail_at: str | None = None,
    print_: Callable[[str], None] = print,
) -> Path:
    """Take the archive the plan describes and return its path. Leaves nothing behind on failure.

    TAP-IMPLEMENTS: req-tap-backup-output@bc586e65972a/81f0f1a99d7a (derivation) —
        staging inside the output directory, packing and publishing, and the clean-up on failure.
    """
    services_stopped_at = check_maintenance(plan, environ)
    check_environment(environ)
    source = resolve_source(environ)
    env_text = environment_member(environ)
    leak_check(ENV_FILE, env_text)
    # Each profile is read once: the bytes scanned are the bytes archived, whatever edits the file later.
    profiles = [(member, path.read_bytes()) for member, path in boot_profiles(source.profile_id)]
    for member, body in profiles:
        leak_check(member, body.decode("utf-8"))

    started_at = now()
    stamp = _stamp()
    with output_lock(plan.output):
        return _create_locked(
            plan, environ, argv, source, env_text, profiles, started_at, stamp, services_stopped_at, fail_at, print_
        )


@contextlib.contextmanager
def output_lock(directory: Path) -> Iterator[None]:
    """Hold the output directory's lock for one ``create``; refuse at once if another run holds it.

    No waiting and no timeout: a second ``create`` into the same directory is refused and told how to
    see who holds the lock. The lock is released when the process exits, however it exits.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / LOCK_FILE
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(
                f"another create is running in {directory}: it holds {path}. `fuser {path}` (or "
                f"`lsof {path}`) names the process; wait for it to finish, or use another --output"
            ) from None
        yield
    finally:
        os.close(fd)


def _create_locked(
    plan: Plan,
    environ: Mapping[str, str],
    argv: Sequence[str],
    source: Source,
    env_text: str,
    profiles: list[tuple[str, bytes]],
    started_at: str,
    stamp: str,
    services_stopped_at: str | None,
    fail_at: str | None,
    print_: Callable[[str], None],
) -> Path:
    """``create``'s writing half, under the output directory's lock."""
    for line in prepare_output(plan.output):
        print_(line)
    out = Output(plan.output, f"tap-backup-{source.grid_id}-{stamp}")
    if not plan.replace and (out.archive.exists() or out.sidecar.exists()):
        raise Refused(f"{out.archive.name} already exists in {plan.output}; pass --replace to replace it")
    out.staging.mkdir(mode=0o700)
    try:
        (out.staging / STAGING_MARKER).write_text(out.name + "\n", encoding="utf-8")
        members: dict[str, list[str]] = {}
        names: list[str] = []
        # The database first: a pg_dump client older than the server is refused before any member exists.
        (out.staging / "db").mkdir(mode=0o700)
        facts = capture_database(
            source.url,
            out.staging / DUMP,
            exclude_history=plan.exclude_history,
            exclude_transient=plan.exclude_transient,
            before_dump=lambda: _step(fail_at, "dump"),
        )
        os.chmod(out.staging / DUMP, 0o600)
        _write_private(out.staging / TOC, facts.toc.encode("utf-8"))
        names += [DUMP, TOC]
        members["db"] = [DUMP, TOC]
        if not plan.exclude_history:
            members["db-history-data"] = [DUMP]
        if not plan.exclude_transient:
            members["db-transient-data"] = [DUMP]
        for member, body in profiles:
            _write_private(out.staging / member, body)
            names.append(member)
        members["boot-profile"] = [m for m, _ in profiles]
        _write_private(out.staging / ENV_FILE, env_text.encode("utf-8"))
        names.append(ENV_FILE)
        members["environment"] = [ENV_FILE]

        manifest = build_manifest(
            plan=plan,
            source=source,
            facts=facts,
            members=members,
            started_at=started_at,
            services_stopped_at=services_stopped_at,
            environ=environ,
            argv=argv,
        )
        validate_manifest(manifest)
        _write_private(out.staging / MANIFEST, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
        names.append(MANIFEST)
        sums = sums_text(out.staging, names)
        _write_private(out.staging / SUMS, sums.encode("utf-8"))
        digest = hashlib.sha256(sums.encode("utf-8")).hexdigest()

        _step(fail_at, "pack")
        pack(out.staging, names, out.partial(out.archive))
        digest_doc = json.dumps({"schema": DIGEST_SCHEMA_ID, "archive_digest": digest}, indent=2) + "\n"
        publish(out, replace=plan.replace, digest_doc=digest_doc.encode("utf-8"), fail_at=fail_at)
    except BaseException:
        for path in (out.partial(out.archive), out.partial(out.sidecar)):
            path.unlink(missing_ok=True)
        shutil.rmtree(out.staging, ignore_errors=True)
        raise
    shutil.rmtree(out.staging)
    print_(f"archive: {out.archive}")
    print_("archive digest (keep it apart from the archive; verify --expected-digest checks against it):")
    print_(digest)
    return out.archive


# =============================================================================
# Reading: the checked reader and verify (req-tap-backup-safe-read, req-tap-backup-verify)
# =============================================================================

#: Every path an archive may hold (spec § Archive Layout). Anything else is refused by name.
LAYOUT: Final = tuple(
    re.compile(pattern)
    for pattern in (
        r"MANIFEST\.json",
        r"SHA256SUMS",
        r"db/(tap\.dump|toc\.txt)",
        r"files/.+",
        r"plugin-data/[^/]+/state(/.+)?",
        r"installation/(identity\.json|secret_key)",
        r"installation/secrets/.+",
        r"boot/profile\.boot\.json",
        r"boot/derived/[^/]+\.boot\.json",
        r"boot/runs/[^/]+\.boot-record\.json",
        r"env/(tap|secrets)\.env",
        r"plugins/inventory\.json",
        r"plugins/(source|installed)/[^/]+\.tar",
        r"plugins/wheels/[^/]+\.whl",
        r"plugins/forensics/[^/]+/.+",
        r"secrets/inventory\.json",
        r"secrets/envelopes/.+",
        r"logs/.+",
    )
)
_LAYOUT_DIRS: Final = frozenset(
    {"db", "files", "plugin-data", "installation", "installation/secrets", "boot", "boot/derived", "boot/runs",
     "env", "plugins", "plugins/source", "plugins/installed", "plugins/wheels", "plugins/forensics", "secrets",
     "secrets/envelopes", "logs"}
)  # fmt: skip


def _in_layout(name: str, is_dir: bool) -> bool:
    if any(pattern.fullmatch(name) for pattern in LAYOUT):
        return True
    if not is_dir:
        return False
    return name in _LAYOUT_DIRS or any(
        name.startswith(prefix)
        for prefix in ("files/", "plugin-data/", "installation/secrets/", "plugins/forensics/", "secrets/envelopes/",
                       "logs/")
    )  # fmt: skip


def check_member(info: tarfile.TarInfo, seen: set[str]) -> str:
    """The member's normalized name, or a refusal naming it: no traversal, link, duplicate or stranger."""
    raw = info.name
    name = raw.rstrip("/") if info.isdir() else raw
    path = PurePosixPath(name)
    if not name or path.is_absolute() or name.startswith("/"):
        raise BackupError(f"member {raw!r} has an absolute path")
    if ".." in path.parts or "." in path.parts or "" in name.split("/") or "\\" in name:
        raise BackupError(f"member {raw!r} escapes the archive")
    if not (info.isreg() or info.isdir()):
        kind = "a symbolic link" if info.issym() else "a hard link" if info.islnk() else "not a regular file"
        raise BackupError(f"member {raw!r} is {kind}")
    if name in seen:
        raise BackupError(f"member {raw!r} appears twice")
    if not _in_layout(name, info.isdir()):
        raise BackupError(f"member {raw!r} is outside the archive layout")
    seen.add(name)
    return name


@contextlib.contextmanager
def open_archive(archive: Path) -> Iterator[IO[bytes]]:
    """The archive's tar stream: zstd-decompressed. An encrypted archive is phase 4."""
    if archive.name.endswith(".tapenc"):
        raise phase_refusal("an encrypted archive", 4, "archive encryption")
    # NOSONAR (S8707) — reading the archive the operator names is this command's job, and it crosses no
    # privilege boundary (the operator can read the file already). What it holds reaches the disk only
    # through check_member and the resolved-inside-staging check in extract_checked.
    with archive.open("rb") as raw, zstd.ZstdFile(raw, "r") as stream:  # NOSONAR (S8707) — operator-named archive; read through the checked reader  # fmt: skip
        yield stream  # type: ignore[misc]  # ZstdFile is a binary stream; typeshed does not say IO[bytes]


def extract_checked(archive: Path, staging: Path) -> list[str]:
    """Check every member, then extract the regular files into ``staging`` (``0700``, fresh).

    Nothing is written until every member has passed (`req-tap-backup-safe-read`); every extracted path
    is resolved and must lie inside ``staging``. ``tarfile.extractall`` is never used.

    TAP-IMPLEMENTS: req-tap-backup-safe-read@7d375804abe8/ccb908aacaa4 (derivation) —
        the one checked reader every archive read goes through.
    """
    seen: set[str] = set()
    files: list[str] = []
    try:
        with open_archive(archive) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
            for info in tar:
                name = check_member(info, seen)
                if info.isreg():
                    files.append(name)
    except (tarfile.TarError, zstd.ZstdError, EOFError) as exc:
        raise BackupError(f"{archive.name} is not a readable archive: {type(exc).__name__}: {exc}") from None
    root = staging.resolve()
    # The file is opened again to extract, so every check runs again on the stream written from: what
    # is extracted is exactly what passed, even if the file changed between the passes.
    again: set[str] = set()
    extracted: list[str] = []
    with open_archive(archive) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
        for info in tar:
            name = check_member(info, again)
            if not info.isreg():
                continue
            extracted.append(name)
            if extracted != files[: len(extracted)]:
                raise BackupError(f"{archive.name} changed while it was read (member {name!r}); nothing is trusted")
            target = (root / info.name).resolve()
            if not target.is_relative_to(root):
                raise BackupError(f"member {info.name!r} resolves outside the staging directory")
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            source = tar.extractfile(info)
            if source is None:  # pragma: no cover — a regular member always has a body
                raise BackupError(f"member {info.name!r} has no body")
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                shutil.copyfileobj(source, handle)
    if extracted != files:
        raise BackupError(f"{archive.name} changed while it was read; nothing is trusted")
    return files


#: Components every archive carries (`req-tap-backup-forensic-default-4`), and the files a component
#: must hold when it is included, whatever its manifest entry lists.
CORE_REQUIRED: Final = ("boot-profile", "environment")
REQUIRED_MEMBERS: Final[dict[str, tuple[str, ...]]] = {
    "db": (DUMP, TOC),
    "boot-profile": (PROFILE,),
    "environment": (ENV_FILE,),
}


def parse_sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if match is None:
            raise BackupError(f"SHA256SUMS line {lineno} is not in sha256sum format")
        if match.group(2) in sums:
            raise BackupError(f"SHA256SUMS lists {match.group(2)!r} twice")
        sums[match.group(2)] = match.group(1)
    return sums


@dataclass
class VerifyReport:
    archive_digest: str
    anchored: bool
    database_included: bool
    members: int


def verify(archive: Path, *, expected_digest: str | None, staging_parent: Path | None = None) -> VerifyReport:
    """Check an archive: exact member hashes, the manifest against its schema and its members, and the
    dump's table of contents; with ``expected_digest``, the archive digest against the trust anchor."""
    if not archive.is_file():
        raise BackupError(f"{archive} is not a file")
    parent = staging_parent or archive.resolve().parent
    # mkdtemp creates the directory 0700 (owner only), as the checked reader requires.
    staging = Path(tempfile.mkdtemp(prefix=".tap-backup-verify-", dir=parent))
    try:
        files = extract_checked(archive, staging)
        if SUMS not in files:
            raise BackupError("the archive has no SHA256SUMS")
        sums_bytes = (staging / SUMS).read_bytes()
        digest = hashlib.sha256(sums_bytes).hexdigest()
        sums = parse_sums(sums_bytes.decode("utf-8"))
        present = set(files) - {SUMS}
        missing = sorted(set(sums) - present)
        if missing:
            raise BackupError(f"member {missing[0]!r} is listed in SHA256SUMS but missing from the archive")
        unlisted = sorted(present - set(sums))
        if unlisted:
            raise BackupError(f"member {unlisted[0]!r} is in the archive but not listed in SHA256SUMS")
        for name in sorted(present):
            if sha256_file(staging / name) != sums[name]:
                raise BackupError(f"member {name!r} does not match its hash in SHA256SUMS")
        if expected_digest is not None and digest != expected_digest.strip().lower():
            raise BackupError(
                "the archive digest does not match the expected digest: the archive is not the one that was taken"
            )
        try:
            manifest = json.loads((staging / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BackupError(f"MANIFEST.json is unreadable: {type(exc).__name__}") from None
        validate_manifest(manifest)
        for component in CORE_REQUIRED:
            if manifest["contents"][component]["state"] != "included":
                raise BackupError(f"component {component!r} is not included; every archive must carry it")
        for component, members in REQUIRED_MEMBERS.items():
            entry = manifest["contents"][component]
            included = entry["state"] == "included"
            for member in members:
                listed = included and member in entry["members"]
                if included and (member not in present or not listed):
                    raise BackupError(f"component {component!r} is included but lacks {member!r}")
                if member in present and not listed:  # each file belongs to its own component, never another
                    raise BackupError(
                        f"member {member!r} is in the archive, but component {component!r} does not include it"
                    )
        described = {MANIFEST, SUMS}
        for entry in manifest["contents"].values():
            if entry["state"] == "included":
                described.update(entry["members"])
        stray = sorted(present - described)
        if stray:
            raise BackupError(f"member {stray[0]!r} is in the archive, but no component the manifest includes names it")
        for component, entry in manifest["contents"].items():
            if entry["state"] == "included":
                for member in entry["members"]:
                    if member not in present:
                        raise BackupError(f"component {component!r} is included but its member {member!r} is missing")
        database = manifest["contents"].get("db", {}).get("state") == "included"
        if database:
            try:
                pgdump.table_of_contents(staging / DUMP)
            except pgdump.DumpError as exc:
                raise BackupError(str(exc)) from None
        return VerifyReport(digest, expected_digest is not None, database, len(files))
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# =============================================================================
# Entry point
# =============================================================================


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Run one command and return its exit status: 0, ``EXIT_REFUSED`` or ``EXIT_FAILED``.

    TAP-IMPLEMENTS: req-tap-backup-command@a801dade999a/0a6277d7fcef (derivation) —
        the settings-free entry point: python -m tap.backup and manage.py backup both run it.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = dict(os.environ if environ is None else environ)
    try:
        args = build_parser().parse_args(argv)
        if args.command == "create":
            create(plan_create(args, environ), environ, ["python -m tap.backup", *argv])
        elif args.command == "verify":
            if args.restore or args.trust_unanchored:
                raise phase_refusal("verify --restore", 3, "the restore drill")
            report = verify(Path(args.archive), expected_digest=args.expected_digest)
            print(f"verified: {args.archive}")
            print(f"  {report.members} members, every hash matches SHA256SUMS; the manifest matches its schema")
            print(
                "  database: included; its table of contents reads (restorability is verify --restore, phase 3)"
                if report.database_included
                else "  database: not in this archive"
            )
            print(
                "  checked against the expected digest: not corrupted and not tampered with"
                if report.anchored
                else "  no --expected-digest given: checked for corruption only, not for tampering"
            )
            print(f"  archive digest: {report.archive_digest}")
        elif args.command == "restore-prepare":
            raise phase_refusal("restore-prepare", 3, "restore")
        else:
            raise Refused(f"inspect is not built yet: no phase of the Build Order in {SPEC} delivers it")
    except Refused as exc:
        print(f"tap.backup: refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except BackupError as exc:
        print(f"tap.backup: failed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
