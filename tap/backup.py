"""TAP full backup: ``python -m tap.backup <create|verify>`` (`specs/spec-tap-backup.md`).

A full backup is the archive that recreates this instance as it was when it was taken, on a new host
or on this one (owner ruling Q411). With every service but the database stopped, it takes the database
as one ``pg_dump``, the file store and plugin data volumes each as a plain tar, the boot profile byte
for byte, the registered environment and the image versions, and writes a manifest and every member's
hash beside them.

It comes in two forms (owner ruling Q412). ``--secrets include`` also carries the installation volume,
the secrets root and the environment's secret values, so a bare host can be set back up.
``--secrets exclude`` carries everything else, and a restore of it needs the secrets already on the
target. Either form is encrypted under a passphrase or declared unencrypted (``tap.backup_crypto``,
owner ruling Q414); neither has a default.

This module is the **settings-free primitive** (`req-tap-backup-command`): it never calls
``django.setup()``, never imports a plugin, and needs only the database's address and the volumes.
``manage.py backup`` (``tap_boot``) is a thin wrapper over :func:`main`, and ``scripts/tap-backup``
stops every service but the database around it.

The database password is never printed, logged or put on a command line. The dump primitive
(``tap.pgdump``) hands it to ``pg_dump`` in its environment, and ``env/tap.env`` carries ``DATABASE_URL``
with its password removed; only the with-secrets form's ``env/secrets.env`` carries it.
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

from tap import backup_crypto, env_registry, installation_identity, minted_secrets, pgdump, secrets_root
from tap.credential_patterns import scan_text
from tap.secret_naming import SECRET_SUFFIX
from tap_files import root as files_root
from tap_plugins import data_root as plugin_data_root

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
SCHEMA_PATH: Final = Path(__file__).resolve().parent / "schemas" / "backup-manifest.schema.json"
MANIFEST_SCHEMA_ID: Final = "tap.backup-manifest/2"
DIGEST_SCHEMA_ID: Final = "tap.backup-digest/1"
SPEC: Final = "specs/spec-tap-backup.md"

MANIFEST: Final = "MANIFEST.json"
SUMS: Final = "SHA256SUMS"
DUMP: Final = "db/tap.dump"
TOC: Final = "db/toc.txt"
PROFILE: Final = "boot/profile.boot.json"
ENV_FILE: Final = "env/tap.env"
SECRET_ENV_FILE: Final = "env/secrets.env"
FILES_TAR: Final = "volumes/files.tar"
PLUGIN_DATA_TAR: Final = "volumes/plugin-data.tar"
INSTALLATION_TAR: Final = "secrets/installation.tar"
SECRETS_ROOT_TAR: Final = "secrets/secrets-root.tar"

#: Written into a staging directory the moment it is created. A later ``create`` removes a leftover
#: staging directory, and the ``.partial`` files of the same name, only when this marker names it.
STAGING_MARKER: Final = ".tap-backup-staging"
# The staging marker's line recording that the new sidecar is about to go under its final name.
PHASE_SIDECAR: Final = "phase: sidecar"
# The staging marker's line recording that this run's archive is encrypted, so a recovery finds it.
SEALED_LINE: Final = "sealed"
#: Held (``flock``, exclusive) by a ``create`` for its whole run, in its own output directory only, so a
#: second ``create`` into that directory never mistakes the first one's staging for a killed run's.
LOCK_FILE: Final = ".tap-backup.lock"
ARCHIVE_SUFFIX: Final = ".tar.zst"
#: Appended to an encrypted archive's name: ``<name>.tar.zst.tapenc``.
SEALED_SUFFIX: Final = ".tapenc"
#: ``--secrets`` and the form it names, which the archive's name and its manifest both carry.
FORMS: Final[dict[str, str]] = {"include": "with-secrets", "exclude": "no-secrets"}
#: ``restore --secrets``: install the archive's secrets, or keep the target's own (no default).
RESTORE_SECRETS_CHOICES: Final = ("install", "keep")
_NAME: Final = re.compile(r"^tap-backup-[0-9a-f-]{36}-\d{8}T\d{6}Z-(with|no)-secrets$")

#: Exit status: 2 for a refusal before anything is touched (a declaration, a usage error), 1 for a
#: failure while capturing or checking.
EXIT_REFUSED: Final = 2
EXIT_FAILED: Final = 1


class BackupError(RuntimeError):
    """``create`` or ``verify`` failed. The message never holds a password, a passphrase or a secret value."""


class Refused(BackupError):
    """Refused before anything was touched: a missing declaration, a usage error."""


# =============================================================================
# Components (req-tap-backup-manifest)
# =============================================================================

#: Every component an archive declares, in the manifest's order. Each is in exactly one state:
#: included, omitted (by request or by default), or none-exists; absence is never silent.
COMPONENTS: Final = (
    "db",
    "file-store",
    "plugin-data",
    "boot-profile",
    "environment",
    "installation",
    "secrets-root",
    "secret-environment",
    "logs",
    "dev-credentials",
)
#: The components only the with-secrets form carries (`req-tap-backup-secrets`).
SECRET_COMPONENTS: Final = ("installation", "secrets-root", "secret-environment")
LOGS_NOTE: Final = "file logs and run records are not taken (owner ruling Q411)"
DEV_CREDENTIALS_NOTE: Final = "a development admin password in plaintext; no flag includes it"
#: A volume's own entry that is the filesystem's, not TAP's, and is never taken.
LOST_AND_FOUND: Final = "lost+found"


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

    create = commands.add_parser("create", help="take a full backup, with the stack stopped (scripts/tap-backup)")
    create.add_argument("--reason", help="why this archive exists (required, non-blank)")
    create.add_argument(
        "--secrets",
        choices=tuple(FORMS),
        help="include: the installation volume, the secrets root and secret environment values travel; "
        "exclude: they do not (required)",
    )
    encryption = create.add_mutually_exclusive_group()
    encryption.add_argument("--encrypt", action="store_true", help="encrypt the archive under a passphrase")
    encryption.add_argument("--no-encrypt", action="store_true", help="write an unencrypted archive")
    create.add_argument(
        "--passphrase-stdin", action="store_true", help="read the passphrase from standard input's first line"
    )
    create.add_argument("--output", metavar="DIR", help="output directory (default .tap-backups/)")
    create.add_argument("--replace", action="store_true", help="replace an archive of the same name")

    verify = commands.add_parser("verify", help="check an archive")
    verify.add_argument("archive", help="the .tar.zst or .tar.zst.tapenc archive")
    verify.add_argument("--expected-digest", metavar="HEX", help="the archive digest kept outside the archive")
    verify.add_argument(
        "--passphrase-stdin", action="store_true", help="read the passphrase from standard input's first line"
    )
    verify.add_argument("--extract", metavar="DIR", help="keep the checked members, in the clear, in DIR (new)")

    restore = commands.add_parser("restore", help="restore an archive onto this host (scripts/tap-backup restore)")
    restore.add_argument("archive", help="the .tar.zst or .tar.zst.tapenc archive")
    restore.add_argument(
        "--secrets",
        choices=RESTORE_SECRETS_CHOICES,
        required=True,
        help="install: the archive's secrets onto a bare host; keep: this host's own (required)",
    )
    restore.add_argument("--expected-digest", metavar="HEX", help="the archive digest kept outside the archive")
    restore.add_argument(
        "--trust-unanchored",
        action="store_true",
        help="load an unencrypted archive with no --expected-digest: you vouch for where it came from (Q431)",
    )
    restore.add_argument(
        "--passphrase-stdin", action="store_true", help="read the passphrase from standard input's first line"
    )
    restore.add_argument("--secrets-staging", metavar="DIR", help=argparse.SUPPRESS)
    restore.add_argument("--check-staging", metavar="DIR", help=argparse.SUPPRESS)
    return parser


@dataclass(frozen=True)
class Plan:
    """What one ``create`` takes, decided before anything is touched."""

    reason: str
    secrets: str
    encrypt: bool
    output: Path
    replace: bool

    @property
    def form(self) -> str:
        return FORMS[self.secrets]


def plan_create(args: argparse.Namespace, environ: Mapping[str, str]) -> Plan:
    """Check every declaration and return the plan; refuse before touching anything.

    Missing declarations are named all at once (`req-tap-backup-declarations-1`): none has a default.

    TAP-IMPLEMENTS: req-tap-backup-declarations@60d86851d051/b3a7bd386bcf (derivation) —
        every declaration is checked here, before anything is touched.
    """
    missing = []
    if not (args.reason or "").strip():
        missing.append("--reason (non-blank text)")
    if args.secrets is None:
        missing.append("--secrets include|exclude")
    if not (args.encrypt or args.no_encrypt):
        missing.append("--encrypt or --no-encrypt")
    if missing:
        raise Refused("create needs every declaration; none has a default. Missing: " + "; ".join(missing))
    if args.secrets == "include" and args.no_encrypt:
        raise Refused(
            "--secrets include --no-encrypt is refused: secret values never sit in an unencrypted archive "
            "(owner ruling Q416); pass --encrypt"
        )
    if args.passphrase_stdin and not args.encrypt:
        raise Refused("--passphrase-stdin reads an encryption passphrase, and --no-encrypt asks for none")
    return Plan(
        reason=args.reason.strip(),
        secrets=args.secrets,
        encrypt=args.encrypt,
        output=Path(args.output or environ.get("TAP_BACKUP_DIR") or REPO_ROOT / ".tap-backups"),
        replace=args.replace,
    )


def check_services_stopped(environ: Mapping[str, str]) -> str:
    """``create`` runs only under ``scripts/tap-backup``, which stopped every service but the database.

    The wrapper stops them from the host and marks the run with the time it did
    (`req-tap-backup-consistency`). A run without that mark would record a still moment that never
    happened, so it is refused. Returns the recorded stop time.

    TAP-IMPLEMENTS: req-tap-backup-consistency@cfbaec9591c5/9bec6682ff8e (derivation) —
        the stopped-stack rule inside the tool; scripts/tap-backup stops and restarts the services.
    """
    stopped_at = (environ.get("TAP_BACKUP_SERVICES_STOPPED_AT") or "").strip()
    if not stopped_at:
        raise Refused(
            "create runs only under scripts/tap-backup, which stops every service but the database from the "
            "host first; a process cannot stop its own stack"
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

    TAP-IMPLEMENTS: req-tap-backup-env@cbc3fc24fd25/341f3dffbc2f (derivation) —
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

    TAP-IMPLEMENTS: req-tap-backup-boot@51c912fd21a0/5d18391bf51c (derivation) —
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


#: File names that belong to the secret store, wherever they turn up (`req-tap-backup-secrets-3`): the
#: envelope suffix, the dev passkey record's family, and the development admin password file.
SECRET_STORE_SUFFIXES: Final = (SECRET_SUFFIX, ".dev-passkey.json")
DEV_CREDENTIALS_FILE: Final = ".dev-credentials"
#: The fields of a secret envelope (``tap.runtime_secrets.REQUIRED_FIELDS``, not imported: that module
#: needs the venv's jsonschema). A ``.json`` file carrying all of them is an envelope under another name.
ENVELOPE_FIELDS: Final = ("scope", "key", "kind", "description", "data")


def leak_check(member: str, text: str, *, component: str | None = None) -> None:
    """Abort when a member about to be written holds a credential shape (`req-tap-backup-env-4`).

    Names the component, the member and the pattern, never the matched value.
    """
    hits = scan_text(text, path=member)
    if hits:
        found = ", ".join(sorted({f"{hit.pattern} (line {hit.line})" for hit in hits}))
        where = f"{component}: {member}" if component else member
        raise BackupError(f"{where} holds what looks like a credential: {found}; no archive was written")


def leak_gate(component: str, member: str, body: bytes) -> None:
    """The archive-wide leak gate for one file about to be added (`req-tap-backup-secrets`).

    A secret-store file name, a credential shape the repository's scanner knows, or a secret envelope
    under another name aborts ``create``, naming the component and the file and never the value. The
    scanner knows credential shapes, not every secret; the manifest says so.

    TAP-IMPLEMENTS: req-tap-backup-secrets@4dda229ce944/1ed92653e9ad (enforcement) —
        the archive-wide leak gate every scanned member passes.
    """
    name = PurePosixPath(member).name
    if name.endswith(SECRET_STORE_SUFFIXES) or name == DEV_CREDENTIALS_FILE:
        raise BackupError(f"{component}: {member} has a secret-store file name; no archive was written")
    text = body.decode("utf-8", errors="replace")
    leak_check(member, text, component=component)
    # Any file that parses as a JSON object is checked for the envelope's shape, whatever its name: a
    # renamed envelope need not keep its extension.
    if text.lstrip().startswith("{"):
        try:
            doc = json.loads(text)
        except ValueError:
            return
        if isinstance(doc, dict) and all(f in doc for f in ENVELOPE_FIELDS):
            raise BackupError(f"{component}: {member} is a secret envelope under another name; no archive was written")


def secret_environment_member(environ: Mapping[str, str]) -> str:
    """``env/secrets.env``, the with-secrets form only: every ``secret`` and ``minted`` variable set, and
    ``DATABASE_URL`` with its password, in compose ``.env`` form (`req-tap-backup-secrets`)."""
    lines = ["# TAP full backup: the instance's secret environment values (req-tap-backup-secrets)."]
    for name in sorted(environ):
        if env_registry.classify(name) in (env_registry.SECRET, env_registry.MINTED) or name == "DATABASE_URL":
            lines.append(f"{name}={_dotenv_value(environ[name])}")
    return "\n".join(lines) + "\n"


# =============================================================================
# The volumes (req-tap-backup-volumes, req-tap-backup-secrets)
# =============================================================================


def tar_tree(root: Path, target: Path, label: str) -> None:
    """Every entry under ``root`` into a POSIX tar at ``target`` (``0600``), as the filesystem holds it.

    The stack is stopped, so the tree is still: nothing is checked, filtered or reread
    (`req-tap-backup-volumes`). Links are kept as links, never followed; ``lost+found`` at the top is
    the filesystem's, not TAP's, and is left out. A root that is a link, or not a directory, refuses.

    TAP-IMPLEMENTS: req-tap-backup-volumes@2a82e9b7bf7e/3307554c359e (derivation) —
        the one plain copy of each volume.
    """
    if root.is_symlink() or not root.is_dir():
        what = "a symbolic link" if root.is_symlink() else "missing" if not root.exists() else "not a directory"
        raise BackupError(f"{label}: {root} is configured but {what}; no archive was written")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name in sorted(os.listdir(root)):
                if name != LOST_AND_FOUND:
                    tar.add(root / name, arcname=name, recursive=True)
    except OSError as exc:
        where = exc.filename or root
        raise BackupError(f"{label}: {where} cannot be read ({exc.strerror}); no archive was written") from None


@dataclass(frozen=True)
class VolumeSource:
    """A tree the archive takes as one tar member, or the note saying why none exists."""

    component: str
    member: str
    root: Path | None
    none_note: str


def volume_sources(plan: Plan, environ: Mapping[str, str], profile_id: str) -> list[VolumeSource]:
    """The trees this form takes: the two data volumes always, the installation volume and the secrets
    root with ``--secrets include``. A record that keeps its identity in the installation volume, with no
    volume to read, refuses the with-secrets form: it would leave out what a bare host needs."""
    files = files_root.resolve(environ)
    plugin_data = plugin_data_root.resolve(environ)
    sources = [
        VolumeSource(
            "file-store", FILES_TAR, files, f"{files_root.ENV_VAR} is not set: this instance has no file store"
        ),
        VolumeSource(
            "plugin-data",
            PLUGIN_DATA_TAR,
            plugin_data,
            f"{plugin_data_root.ENV_VAR} is not set: this instance has no plugin data volume",
        ),
    ]
    if plan.secrets != "include":
        return sources
    raw = (environ.get("TAP_INSTALLATION_DIR") or "").strip()
    installation = Path(raw) if minted_secrets.is_installation_dir(raw) else None
    try:
        declaration = installation_identity.read_declaration(profile_id)
    except installation_identity.IdentityError as exc:
        raise BackupError(f"the boot record's identity declaration cannot be read: {exc}") from None
    if declaration.needs_initializer and installation is None:
        raise Refused(
            f"boot record {profile_id!r} keeps this installation's identity in the installation volume, but "
            f"TAP_INSTALLATION_DIR is {raw or 'unset'!r}: --secrets include would leave it out"
        )
    if not declaration.needs_initializer:
        # The record takes grid id and key from the environment, so an installation volume mounted here
        # is not this installation's: it may be another one's leftover, and its passwords never leave.
        installation = None
    secrets = secrets_root.resolve()
    sources += [
        VolumeSource(
            "installation",
            INSTALLATION_TAR,
            installation,
            f"boot record {profile_id!r} takes its identity from the environment and keeps nothing in an "
            "installation volume",
        ),
        VolumeSource(
            "secrets-root",
            SECRETS_ROOT_TAR,
            secrets if secrets is not None and secrets.exists() else None,
            "no secrets root is configured here" if secrets is None else f"the secrets root {secrets} does not exist",
        ),
    ]
    return sources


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


def _read_facts(cur: Any) -> dict[str, Any]:
    """The facts an archive records about its database, read inside the transaction whose exported
    snapshot ``pg_dump`` is handed, so they describe exactly the data the dump holds."""
    from psycopg import sql

    cur.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname")
    extensions: dict[str, str] = dict(cur.fetchall())
    cur.execute("SELECT DISTINCT ON (app) app, name FROM django_migrations ORDER BY app, applied DESC, id DESC")
    migrations: dict[str, str] = dict(cur.fetchall())
    cur.execute(
        "SELECT schemaname, tablename FROM pg_tables "
        "WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY schemaname, tablename"
    )
    tables: dict[str, dict[str, Any]] = {}
    for schema, table in cur.fetchall():
        qualified = f"{schema}.{table}"
        # Composed with psycopg.sql.Identifier, which quotes each name: no string concatenation.
        count = sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        cur.execute(count)  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query — names quoted by psycopg.sql.Identifier  # fmt: skip
        tables[qualified] = {"rows": _row(cur)[0]}
    cur.execute("SELECT name, description FROM grid_keystone ORDER BY id")
    keystones = [{"name": name, "description": description} for name, description in cur.fetchall()]
    return {"extensions": extensions, "migrations": migrations, "tables": tables, "keystones": keystones}


def _connect(url: str) -> Any:
    import psycopg

    try:
        conn = psycopg.connect(url, autocommit=False)
    except psycopg.Error as exc:
        raise BackupError(f"cannot connect to the database: {type(exc).__name__}: {_first_line(exc)}") from None
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    return conn


def _server_version(cur: Any) -> tuple[str, int]:
    cur.execute("SELECT current_setting('server_version'), current_setting('server_version_num')::int")
    server_version, server_num = _row(cur)
    return server_version, server_num // 10000


def capture_database(
    url: str,
    dump_path: Path,
    *,
    before_dump: Callable[[], None] = lambda: None,
) -> DatabaseFacts:
    """Dump the database inside one exported ``REPEATABLE READ`` snapshot, and read its facts there.

    The migration heads, the row counts and the keystones describe exactly the data the dump holds
    (`req-tap-backup-database`): they are read in the transaction whose snapshot ``pg_dump --snapshot``
    is handed. A ``pg_dump`` client older than the server is refused before anything is dumped
    (`req-tap-backup-database-4`).
    """
    client_version, client_major = pg_dump_version()
    conn = _connect(url)
    with conn:
        with conn.cursor() as cur:
            server_version, server_major = _server_version(cur)
            if client_major < server_major:
                raise BackupError(
                    f"pg_dump {client_major} is older than the server's Postgres {server_major} "
                    f"({client_version}; server {server_version}): a dump would fail or be incomplete"
                )
            cur.execute("SELECT pg_export_snapshot(), clock_timestamp()")
            snapshot, snapshot_at = _row(cur)
            facts = _read_facts(cur)
            before_dump()
            try:
                toc = pgdump.dump_custom(url, dump_path, snapshot=snapshot)
            except pgdump.DumpError as exc:
                raise BackupError(f"database dump failed: {exc}") from None
        conn.rollback()
    return DatabaseFacts(
        server_version=server_version,
        server_major=server_major,
        client_version=client_version,
        snapshot_at=_iso(snapshot_at),
        toc=toc,
        **facts,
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


def contents(form: str, members: Mapping[str, list[str]], none_exists: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """One entry per component, each in exactly one state (`req-tap-backup-manifest-3`).

    TAP-IMPLEMENTS: req-tap-backup-manifest@1028e9bddc94/dee879b271b2 (derivation) —
        every component's state, from the form and what was found.
    """
    out: dict[str, dict[str, Any]] = {}
    for name in COMPONENTS:
        if name in members:
            out[name] = {"state": "included", "members": members[name]}
        elif name in none_exists:
            out[name] = {"state": "none-exists", "note": none_exists[name]}
        elif name in SECRET_COMPONENTS and form == FORMS["exclude"]:
            out[name] = {"state": "omitted", "by": "request", "note": "--secrets exclude"}
        elif name == "logs":
            out[name] = {"state": "omitted", "by": "default", "note": LOGS_NOTE}
        elif name == "dev-credentials":
            out[name] = {"state": "omitted", "by": "default", "note": DEV_CREDENTIALS_NOTE}
        else:  # pragma: no cover — every other component is always taken or found absent
            raise BackupError(f"component {name!r} was neither captured nor declared left out")
    return out


def build_manifest(
    *,
    plan: Plan,
    source: Source,
    facts: DatabaseFacts,
    members: Mapping[str, list[str]],
    none_exists: Mapping[str, str],
    started_at: str,
    services_stopped_at: str,
    environ: Mapping[str, str],
    argv: Sequence[str],
) -> dict[str, Any]:
    """MANIFEST.json: the form, acquisition, instance and contents. Facts that cannot be read are null,
    and ``instance.unknown`` says why for each."""
    unknown: dict[str, str] = {}
    commit = (environ.get("TAP_BACKUP_HOST_COMMIT") or "").strip() or None
    dirty = {"true": True, "false": False}.get((environ.get("TAP_BACKUP_HOST_DIRTY") or "").strip())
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
            unknown[f"images.{role}"] = "a container cannot read its image id; scripts/tap-backup records it"
    version = tap_version()
    if version is None:
        unknown["tap_version"] = "no installed metadata and no pyproject.toml"
    return {
        "schema": MANIFEST_SCHEMA_ID,
        "form": plan.form,
        "encrypted": plan.encrypt,
        "acquisition": {
            "reason": plan.reason,
            "operator": operator(environ),
            "host": socket.gethostname(),
            "tool": {"name": "tap.backup", "tap_version": version, "tap_commit": commit},
            "services_stopped_at": services_stopped_at,
            "services_stopped_by": "scripts/tap-backup",
            "started_at": started_at,
            "db_snapshot_at": facts.snapshot_at,
            "finished_at": now(),
            "command_line": list(argv),
            "consistency": "every service but the database was stopped for the whole capture",
            "leak_gate": (
                "the boot profile, the environment member, the dump's table of contents and this manifest passed "
                "the repository's credential-pattern scanner, the secret-store file-name check and the "
                "envelope-shape check; the volumes, the dump and the with-secrets members are taken as they are"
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
            "keystones": facts.keystones,
            "unknown": unknown,
        },
        "contents": contents(plan.form, members, none_exists),
    }


def load_schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema


def validate_manifest(manifest: Any) -> None:
    """Raise :class:`BackupError` naming the first violation of ``backup-manifest.schema.json``.

    The message names the place, the schema rule and the schema path, never the rejected value:
    ``jsonschema``'s own message quotes the instance, and a manifest carries text read from the
    installation volume and typed by the operator.
    """
    import jsonschema

    validator = jsonschema.Draft202012Validator(load_schema())
    errors = sorted(validator.iter_errors(manifest), key=lambda e: tuple(str(p) for p in e.absolute_path))
    if errors:
        error = errors[0]
        where = "/".join(str(p) for p in error.absolute_path) or "(root)"
        rule = "/".join(str(p) for p in error.schema_path)
        detail = ""
        if error.validator == "required" and isinstance(error.instance, dict):
            # The missing names come from the schema, not from the manifest.
            missing = [name for name in error.validator_value if name not in error.instance]
            detail = f" (missing {', '.join(missing)})"
        raise BackupError(
            f"MANIFEST.json does not match its schema at {where}: fails '{error.validator}'{detail} at schema {rule}"
        )


# =============================================================================
# Output: staging, packing, publishing (req-tap-backup-output, req-tap-backup-integrity)
# =============================================================================


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:  # NOSONAR (S8707) — a member this tool staged, or the archive the operator names
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sums_text(staging: Path, names: Sequence[str]) -> str:
    """``SHA256SUMS`` in ``sha256sum`` format: every member but itself, ``MANIFEST.json`` included.

    TAP-IMPLEMENTS: req-tap-backup-integrity@3a4cf3e22214/90aa874699e1 (derivation) —
        the member hashes, whose SHA-256 is the archive digest.
    """
    return "".join(f"{sha256_file(staging / name)}  {name}\n" for name in sorted(names))


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def pack(staging: Path, names: Sequence[str], target: Path, *, passphrase: bytes | None = None) -> None:
    """A POSIX tar of the members, ``MANIFEST.json`` first and ``SHA256SUMS`` second, through zstd, and
    with a passphrase sealed as it is written (``tap.backup_crypto``): the archive is never on disk in
    the clear.

    TAP-IMPLEMENTS: req-tap-backup-encryption@759b45643188/49d4e7e23876 (derivation) —
        tar, then zstd, then the sealed stream, in one pass.
    """
    order = [MANIFEST, SUMS, *sorted(n for n in names if n not in (MANIFEST, SUMS))]
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw:
        sink: Any = raw if passphrase is None else backup_crypto.SealingWriter(raw, passphrase)
        with (
            zstd.ZstdFile(sink, "w") as compressed,
            tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as tar,
        ):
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
        if passphrase is not None:
            sink.close()  # the last chunk: until it is written, no reader accepts the stream


@dataclass
class Output:
    """The paths of one ``create`` in its output directory."""

    directory: Path
    name: str
    sealed: bool = False

    @property
    def staging(self) -> Path:
        return self.directory / f"{self.name}.staging"

    @property
    def archive(self) -> Path:
        return self.directory / f"{self.name}{ARCHIVE_SUFFIX}{SEALED_SUFFIX if self.sealed else ''}"

    @property
    def sidecar(self) -> Path:
        return self.archive.with_name(self.archive.name + ".digest")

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
        out = Output(directory, name, sealed=SEALED_LINE in lines[1:])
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
    marker = staging / STAGING_MARKER
    kept = [line for line in marker.read_text(encoding="utf-8").splitlines()[1:] if line != PHASE_SIDECAR]
    fresh = staging / (STAGING_MARKER + ".new")
    fresh.write_text("".join(f"{line}\n" for line in [name, *kept]), encoding="utf-8")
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
    passphrase: bytes | None,
    fail_at: str | None = None,
    print_: Callable[[str], None] = print,
) -> Path:
    """Take the archive the plan describes and return its path. Leaves nothing behind on failure.

    TAP-IMPLEMENTS: req-tap-backup-output@21140d16dec6/61972fb72596 (derivation) —
        staging inside the output directory, packing and publishing, and the clean-up on failure.
    """
    if plan.encrypt != (passphrase is not None):
        raise Refused("--encrypt needs a passphrase, and --no-encrypt takes none")
    started_at = now()
    services_stopped_at = check_services_stopped(environ)
    check_environment(environ)
    source = resolve_source(environ)
    env_text = environment_member(environ)
    leak_check(ENV_FILE, env_text)
    # Each profile is read once: the bytes scanned are the bytes archived, whatever edits the file later.
    profiles = [(member, path.read_bytes()) for member, path in boot_profiles(source.profile_id)]
    for member, body in profiles:
        leak_gate("boot-profile", member, body)
    volumes = volume_sources(plan, environ, source.profile_id)
    stamp = _stamp()
    with output_lock(plan.output):
        return _create_locked(
            plan, environ, argv, source, env_text, profiles, volumes, passphrase,
            started_at, stamp, services_stopped_at, fail_at, print_,
        )  # fmt: skip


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
    volumes: list[VolumeSource],
    passphrase: bytes | None,
    started_at: str,
    stamp: str,
    services_stopped_at: str,
    fail_at: str | None,
    print_: Callable[[str], None],
) -> Path:
    """``create``'s writing half, under the output directory's lock."""
    for line in prepare_output(plan.output):
        print_(line)
    out = Output(plan.output, f"tap-backup-{source.grid_id}-{stamp}-{plan.form}", sealed=plan.encrypt)
    if not plan.replace and (out.archive.exists() or out.sidecar.exists()):
        raise Refused(f"{out.archive.name} already exists in {plan.output}; pass --replace to replace it")
    out.staging.mkdir(mode=0o700)
    try:
        marker = out.name + "\n" + (SEALED_LINE + "\n" if plan.encrypt else "")
        (out.staging / STAGING_MARKER).write_text(marker, encoding="utf-8")
        members: dict[str, list[str]] = {}
        none_exists: dict[str, str] = {}
        names: list[str] = []
        # The database first: a pg_dump client older than the server is refused before any member exists.
        (out.staging / "db").mkdir(mode=0o700)
        facts = capture_database(source.url, out.staging / DUMP, before_dump=lambda: _step(fail_at, "dump"))
        os.chmod(out.staging / DUMP, 0o600)
        leak_gate("db", TOC, facts.toc.encode("utf-8"))
        _write_private(out.staging / TOC, facts.toc.encode("utf-8"))
        names += [DUMP, TOC]
        members["db"] = [DUMP, TOC]
        for volume in volumes:
            if volume.root is None:
                none_exists[volume.component] = volume.none_note
                continue
            (out.staging / volume.member).parent.mkdir(mode=0o700, exist_ok=True)
            tar_tree(volume.root, out.staging / volume.member, volume.component)
            # The same check verify and restore make: an archive is never published with a volume tar
            # its own restore would refuse part-way (an absolute or escaping link, a device).
            try:
                check_tree(out.staging / volume.member, volume.member)
            except BackupError as exc:
                raise BackupError(
                    f"the {volume.component} volume ({volume.root}) holds an entry restore would refuse, so no "
                    f"archive was written: {exc}"
                ) from None
            names.append(volume.member)
            members[volume.component] = [volume.member]
        for member, body in profiles:
            _write_private(out.staging / member, body)
            names.append(member)
        members["boot-profile"] = [m for m, _ in profiles]
        _write_private(out.staging / ENV_FILE, env_text.encode("utf-8"))
        names.append(ENV_FILE)
        members["environment"] = [ENV_FILE]
        if plan.secrets == "include":
            _write_private(out.staging / SECRET_ENV_FILE, secret_environment_member(environ).encode("utf-8"))
            names.append(SECRET_ENV_FILE)
            members["secret-environment"] = [SECRET_ENV_FILE]

        manifest = build_manifest(
            plan=plan,
            source=source,
            facts=facts,
            members=members,
            none_exists=none_exists,
            started_at=started_at,
            services_stopped_at=services_stopped_at,
            environ=environ,
            argv=argv,
        )
        validate_manifest(manifest)
        manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        leak_gate("manifest", MANIFEST, manifest_bytes)
        _write_private(out.staging / MANIFEST, manifest_bytes)
        names.append(MANIFEST)
        sums = sums_text(out.staging, names)
        _write_private(out.staging / SUMS, sums.encode("utf-8"))
        digest = hashlib.sha256(sums.encode("utf-8")).hexdigest()

        _step(fail_at, "pack")
        pack(out.staging, names, out.partial(out.archive), passphrase=passphrase)
        digest_doc = json.dumps({"schema": DIGEST_SCHEMA_ID, "archive_digest": digest}, indent=2) + "\n"
        publish(out, replace=plan.replace, digest_doc=digest_doc.encode("utf-8"), fail_at=fail_at)
    except BaseException:
        for path in (out.partial(out.archive), out.partial(out.sidecar)):
            path.unlink(missing_ok=True)
        shutil.rmtree(out.staging, ignore_errors=True)
        raise
    shutil.rmtree(out.staging)
    print_(f"archive: {out.archive}")
    print_(f"form: {plan.form}; {'encrypted' if plan.encrypt else 'not encrypted'}")
    print_("archive digest (keep it apart from the archive; verify --expected-digest checks against it):")
    print_(digest)
    return out.archive


# =============================================================================
# Reading: the checked reader and verify (req-tap-backup-safe-read, req-tap-backup-verify)
# =============================================================================

#: Every path an archive may hold (spec § Archive Layout). Anything else is refused by name.
LAYOUT: Final = frozenset(
    {MANIFEST, SUMS, DUMP, TOC, PROFILE, ENV_FILE, SECRET_ENV_FILE, FILES_TAR, PLUGIN_DATA_TAR, INSTALLATION_TAR,
     SECRETS_ROOT_TAR}
)  # fmt: skip
_LAYOUT_DIRS: Final = frozenset({"db", "boot", "boot/derived", "env", "volumes", "secrets"})
_DERIVED_PROFILE: Final = re.compile(r"boot/derived/[^/]+\.boot\.json")


def _in_layout(name: str, is_dir: bool) -> bool:
    if is_dir:
        return name in _LAYOUT_DIRS
    return name in LAYOUT or _DERIVED_PROFILE.fullmatch(name) is not None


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
def open_archive(archive: Path, keys: backup_crypto.KeyCache | None = None) -> Iterator[IO[bytes]]:
    """The archive's tar stream: opened (every chunk authenticated before it is read) when ``keys`` is
    given, then zstd-decompressed."""
    if keys is not None:
        with archive.open("rb") as raw:  # NOSONAR (S8707) — operator-named archive; read through the checked reader
            opened: Any = backup_crypto.OpeningReader(raw, keys, archive.name)
            with zstd.ZstdFile(opened, "r") as stream:
                yield stream  # type: ignore[misc]  # ZstdFile is a binary stream; typeshed does not say IO[bytes]
        return
    # NOSONAR (S8707) — reading the archive the operator names is this command's job, and it crosses no
    # privilege boundary (the operator can read the file already). What it holds reaches the disk only
    # through check_member and the resolved-inside-staging check in extract_checked.
    with archive.open("rb") as raw, zstd.ZstdFile(raw, "r") as stream:  # NOSONAR (S8707) — operator-named archive; read through the checked reader  # fmt: skip
        yield stream  # type: ignore[misc]  # ZstdFile is a binary stream; typeshed does not say IO[bytes]


def _refuse_other_schema(manifest: object) -> None:
    """Refuse, by name, a manifest this version does not write. An archive from before 0.10
    (tap.backup-manifest/1) is refused naming its version: 0.10 starts a fresh grid, and no archive
    crosses versions (owner ruling, 2026-12-29)."""
    if isinstance(manifest, dict) and manifest.get("schema") == MANIFEST_SCHEMA_ID:
        return
    schema = manifest.get("schema") if isinstance(manifest, dict) else None
    instance = manifest.get("instance") if isinstance(manifest, dict) else None
    version = instance.get("tap_version") if isinstance(instance, dict) else None
    raise Refused(
        f"this archive's manifest is {schema or 'unnamed'} (TAP {version or 'version unrecorded'}); this TAP "
        f"reads {MANIFEST_SCHEMA_ID}, written from 0.10 on. An archive from before 0.10 is not restored: "
        "there is no restore across versions"
    )


def extract_checked(archive: Path, staging: Path, keys: backup_crypto.KeyCache | None = None) -> list[str]:
    """Check every member, then extract the regular files into ``staging`` (``0700``, fresh).

    Nothing is written until every member has passed (`req-tap-backup-safe-read`); every extracted path
    is resolved and must lie inside ``staging``. ``tarfile.extractall`` is never used.

    TAP-IMPLEMENTS: req-tap-backup-safe-read@d3ec16e9abfa/00312a429d47 (derivation) —
        the one checked reader every archive read goes through.
    """
    seen: set[str] = set()
    files: list[str] = []
    try:
        with open_archive(archive, keys) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
            for info in tar:
                if info.name == MANIFEST and info.isreg() and not seen:
                    # Every writer puts the manifest first. Reading it before the layout check lets an
                    # archive of another version be refused by its version, not by a member name its
                    # layout used (req-tap-backup-restore-6).
                    body = tar.extractfile(info)
                    try:
                        _refuse_other_schema(json.loads(body.read()) if body is not None else None)
                    except ValueError:
                        pass  # an unreadable manifest is reported by the full check, after extraction
                name = check_member(info, seen)
                if info.isreg():
                    files.append(name)
    except backup_crypto.EncryptionError as exc:
        raise BackupError(str(exc)) from None
    except (tarfile.TarError, zstd.ZstdError, EOFError) as exc:
        raise BackupError(f"{archive.name} is not a readable archive: {type(exc).__name__}: {exc}") from None
    root = staging.resolve()
    # The file is opened again to extract, so every check runs again on the stream written from: what
    # is extracted is exactly what passed, even if the file changed between the passes.
    again: set[str] = set()
    extracted: list[str] = []
    with open_archive(archive, keys) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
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
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; inside the 0700 staging, path checked first  # fmt: skip
            source = tar.extractfile(info)
            if source is None:  # pragma: no cover — a regular member always has a body
                raise BackupError(f"member {info.name!r} has no body")
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; inside the 0700 staging, path checked first, O_EXCL  # fmt: skip
            with os.fdopen(fd, "wb") as handle:
                shutil.copyfileobj(source, handle)
    if extracted != files:
        raise BackupError(f"{archive.name} changed while it was read; nothing is trusted")
    return files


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


#: The files a component must hold when it is included, whatever its manifest entry lists.
REQUIRED_MEMBERS: Final[dict[str, tuple[str, ...]]] = {
    "db": (DUMP, TOC),
    "file-store": (FILES_TAR,),
    "plugin-data": (PLUGIN_DATA_TAR,),
    "boot-profile": (PROFILE,),
    "environment": (ENV_FILE,),
    "installation": (INSTALLATION_TAR,),
    "secrets-root": (SECRETS_ROOT_TAR,),
    "secret-environment": (SECRET_ENV_FILE,),
}
#: Components every archive carries.
CORE_REQUIRED: Final = ("db", "boot-profile", "environment")
#: The members that are trees, each restored into its root.
TREES: Final = (FILES_TAR, PLUGIN_DATA_TAR, INSTALLATION_TAR, SECRETS_ROOT_TAR)


def check_tree(path: Path, member: str) -> int:
    """Every entry of a volume tar passes the standard library's ``data`` extraction filter, so its
    restore cannot fail part-way on an entry the filter refuses (an absolute or escaping link, a device).
    Returns the number of entries."""
    count = 0
    where = path.parent / ".tap-tree-check"  # a destination name for the filter; nothing is written there
    try:
        with tarfile.open(path, mode="r:") as tar:  # NOSONAR (S8707) — a volume tar in the checked staging directory  # fmt: skip
            for info in tar:
                tarfile.data_filter(info, str(where))
                count += 1
    except tarfile.FilterError as exc:
        raise BackupError(f"member {member!r}: an entry cannot be restored safely: {exc}") from None
    except (tarfile.TarError, EOFError) as exc:
        raise BackupError(f"member {member!r} is not a readable tar: {type(exc).__name__}") from None
    return count


@dataclass
class VerifyReport:
    archive_digest: str
    anchored: bool
    form: str
    encrypted: bool
    members: int


def _check_archive(
    archive: Path, staging: Path, *, keys: backup_crypto.KeyCache | None, expected_digest: str | None
) -> tuple[VerifyReport, dict[str, Any]]:
    """Extract ``archive`` into ``staging`` through the checked reader and check all of it: exact member
    hashes, the manifest against its schema, its form and its members, the dump's table of contents and
    every volume tar. Returns the report and the manifest.

    TAP-IMPLEMENTS: req-tap-backup-verify@6101e27a28c4/a11eee9d7880 (derivation) —
        the one check verify and restore both run.
    """
    sealed = backup_crypto.is_sealed(archive)
    if sealed and keys is None:
        raise Refused(f"{archive.name} is encrypted: give its passphrase")
    files = extract_checked(archive, staging, keys if sealed else None)
    if SUMS not in files:
        raise BackupError("the archive has no SHA256SUMS")
    sums_bytes = (staging / SUMS).read_bytes()  # NOSONAR (S8707) — a fixed member in the checked staging directory  # fmt: skip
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
        manifest = json.loads((staging / MANIFEST).read_text(encoding="utf-8"))  # NOSONAR (S8707) — a fixed member in the checked staging  # fmt: skip
    except (OSError, ValueError) as exc:
        raise BackupError(f"MANIFEST.json is unreadable: {type(exc).__name__}") from None
    _refuse_other_schema(manifest)
    validate_manifest(manifest)
    if manifest["encrypted"] != sealed:
        raise BackupError(
            f"the manifest says the archive is {'' if manifest['encrypted'] else 'not '}encrypted, and it is "
            f"{'' if sealed else 'not'}"
        )
    # Q416 on the read side too: secret values never sit in an unencrypted archive, whoever wrote it.
    if manifest["form"] == FORMS["include"] and not sealed:
        raise Refused(
            "this archive is with-secrets and not encrypted: secret values never sit in an unencrypted archive "
            "(owner ruling Q416), so it is not read; take a new one with --encrypt"
        )
    contents_ = manifest["contents"]
    for component in CORE_REQUIRED:
        if contents_[component]["state"] != "included":
            raise BackupError(f"component {component!r} is not included; every archive must carry it")
    if manifest["form"] == FORMS["exclude"]:
        carried = [name for name in SECRET_COMPONENTS if contents_[name]["state"] == "included"]
        if carried:
            raise BackupError(f"a no-secrets archive includes {', '.join(carried)}")
    for component, required in REQUIRED_MEMBERS.items():
        entry = contents_[component]
        included = entry["state"] == "included"
        for member in required:
            listed = included and member in entry["members"]
            if included and (member not in present or not listed):
                raise BackupError(f"component {component!r} is included but lacks {member!r}")
            if member in present and not listed:  # each file belongs to its own component, never another
                raise BackupError(
                    f"member {member!r} is in the archive, but component {component!r} does not include it"
                )
    described = {MANIFEST, SUMS}
    for component, entry in contents_.items():
        if entry["state"] == "included":
            for member in entry["members"]:
                if member not in present:
                    raise BackupError(f"component {component!r} is included but its member {member!r} is missing")
            described.update(entry["members"])
    stray = sorted(present - described)
    if stray:
        raise BackupError(f"member {stray[0]!r} is in the archive, but no component the manifest includes names it")
    try:
        pgdump.table_of_contents(staging / DUMP)
    except pgdump.DumpError as exc:
        raise BackupError(str(exc)) from None
    for member in TREES:
        if member in present:
            check_tree(staging / member, member)
    report = VerifyReport(digest, expected_digest is not None, manifest["form"], sealed, len(files))
    return report, manifest


def verify(
    archive: Path,
    *,
    expected_digest: str | None,
    keys: backup_crypto.KeyCache | None = None,
    extract_to: Path | None = None,
    staging_parent: Path | None = None,
) -> VerifyReport:
    """Check an archive (:func:`_check_archive`); with ``extract_to``, keep what was checked there.

    ``extract_to`` must not exist: it is created ``0700`` and holds every member as checked, in the
    clear, for an operator setting up a host from the archive (its ``env/`` and ``boot/`` members). It is
    the operator's to remove; nothing else is ever written in the clear outside a staging directory.
    """
    if not archive.is_file():
        raise BackupError(f"{archive} is not a file")
    if extract_to is not None:
        if extract_to.exists() or extract_to.is_symlink():
            raise Refused(f"--extract {extract_to} already exists; name a directory that does not")
        extract_to.mkdir(mode=0o700, parents=False)  # NOSONAR (S8707) — the operator's new 0700 extract directory  # fmt: skip
        staging = extract_to
    else:
        parent = staging_parent or archive.resolve().parent
        # mkdtemp creates the directory 0700 (owner only), as the checked reader requires.
        staging = Path(tempfile.mkdtemp(prefix=".tap-backup-verify-", dir=parent))  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a new 0700 directory beside it  # fmt: skip
    try:
        report, _manifest = _check_archive(archive, staging, keys=keys, expected_digest=expected_digest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; the directory this run created  # fmt: skip
        raise
    if extract_to is None:
        shutil.rmtree(staging, ignore_errors=True)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; the directory this run created  # fmt: skip
    return report


# =============================================================================
# Restore (req-tap-backup-restore)
# =============================================================================


def _is_empty(root: Path) -> bool:
    return not [name for name in os.listdir(root) if name != LOST_AND_FOUND]  # NOSONAR (S8707) — the volume root from the host's own environment, which the operator controls  # fmt: skip


def _empty_root(component: str, root: Path | None, variable: str) -> Path:
    """The target root a component restores into: configured, a directory, and empty."""
    if root is None:
        raise Refused(f"the archive includes {component}, but {variable} is not set here: there is nowhere to put it")
    if root.is_symlink() or not root.is_dir():
        raise Refused(f"{component}: {root} is not a directory")
    if not _is_empty(root):
        raise Refused(
            f"{component}: {root} is not empty. Restore writes only into an empty target; remove the volume "
            f"and create it again ({SPEC} § Restore)"
        )
    return root


def _connect_target(url: str, passwords: Sequence[str], dbname: str | None = None) -> tuple[Any, str]:
    """A connection to the target database with the first password that works, and that URL.

    The same order the initializer tries (``tap.initialize.connect``): the stored owner password, then
    the deploy config's bootstrap one. The URL is kept only to hand ``pg_restore`` its connection.
    """
    import psycopg

    from tap import initialize

    target = initialize.Target(url)
    last: Exception | None = None
    for password in dict.fromkeys(p for p in passwords if p):
        candidate = target.with_password(password, dbname)
        try:
            return psycopg.connect(candidate, autocommit=True), candidate
        except psycopg.OperationalError as exc:
            last = exc
    raise BackupError(f"cannot connect to the target database: {_first_line(last) if last else 'no password'}")


@dataclass(frozen=True)
class RestoreTarget:
    """Where each part of the archive goes on this host, decided and checked before anything is written."""

    trees: tuple[tuple[str, Path], ...]
    #: The installation volume whose identity the restored database is stamped with, or None when the
    #: boot record keeps nothing there.
    installation: Path | None
    secrets_staging: Path | None


def plan_restore(
    manifest: Mapping[str, Any],
    staging: Path,
    secrets: str,
    secrets_staging: Path | None,
    environ: Mapping[str, str],
) -> tuple[RestoreTarget, list[str]]:
    """Every check restore makes before it writes, each a refusal naming what it found
    (`req-tap-backup-restore`). Returns where each part goes and the passwords to try for the database."""
    from tap import initialize

    contents_ = manifest["contents"]
    instance = manifest["instance"]
    if secrets == "install" and manifest["form"] != FORMS["include"]:
        raise Refused("--secrets install needs a with-secrets archive, and this one is no-secrets; use --secrets keep")
    # The same versions: the archive is restored onto the TAP version, the images and the boot profile it
    # was taken with. There is no restore across versions (owner ruling, 2026-12-29).
    here_version = tap_version()
    if instance["tap_version"] != here_version:
        raise Refused(
            f"the archive was taken with TAP {instance['tap_version'] or 'of an unrecorded version'}, and this is "
            f"TAP {here_version or 'of an unreadable version'}; there is no restore across versions"
        )
    for role in ("web", "db"):
        archived = instance["images"][role]
        here = (environ.get(f"TAP_BACKUP_IMAGE_{role.upper()}") or "").strip() or None
        if archived is None or archived != here:
            raise Refused(
                f"the {role} image differs: the archive was taken on {archived or 'an unrecorded image'}, and this "
                f"host runs {here or 'an image scripts/tap-backup did not record'}; restore needs the same versions"
            )
    profile_id = (environ.get("TAP_BOOT_PROFILE") or "core_dev").strip()
    if profile_id != instance["boot_profile"]:
        raise Refused(f"this host boots {profile_id!r}, and the archive was taken under {instance['boot_profile']!r}")
    active = REPO_ROOT / "boot" / f"{profile_id}.boot.json"
    if not active.is_file() or active.read_bytes() != (staging / PROFILE).read_bytes():  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a fixed member name under it  # fmt: skip
        raise Refused(
            f"{active} is not the boot profile the archive holds: put the archive's {PROFILE} in place "
            "(verify --extract reads it out) and run restore again"
        )

    trees: list[tuple[str, Path]] = []
    for component, member, root, variable in (
        ("file-store", FILES_TAR, files_root.resolve(environ), files_root.ENV_VAR),
        ("plugin-data", PLUGIN_DATA_TAR, plugin_data_root.resolve(environ), plugin_data_root.ENV_VAR),
    ):
        if contents_[component]["state"] == "included":
            trees.append((member, _empty_root(component, root, variable)))

    raw = (environ.get("TAP_INSTALLATION_DIR") or "").strip()
    installation = Path(raw) if minted_secrets.is_installation_dir(raw) else None
    passwords: list[str] = []
    bootstrap = initialize.Target((environ.get("DATABASE_URL") or "").strip()).bootstrap_password
    staged_secrets = None
    if secrets == "install":
        if contents_["installation"]["state"] == "included":
            archived = _archived_identity(staging / INSTALLATION_TAR)
            if archived is not None and archived.get("grid_id") != instance["grid_id"]:
                raise Refused(
                    f"the archive's installation volume holds grid {archived.get('grid_id')}, and its manifest "
                    f"names grid {instance['grid_id']}: the volume is another installation's, so nothing is restored"
                )
            installation = _empty_root("installation", installation, "TAP_INSTALLATION_DIR")
            trees.append((INSTALLATION_TAR, installation))
        if contents_["secrets-root"]["state"] == "included":
            root = secrets_root.resolve()
            if root is not None and root.exists() and not _is_empty(root):
                raise Refused(f"secrets-root: {root} is not empty; restore installs secrets only into an empty root")
            if secrets_staging is None:
                raise Refused(
                    "the archive includes the secrets root: restore runs under scripts/tap-backup, which installs it"
                )
            if secrets_staging.exists() or secrets_staging.is_symlink():
                raise Refused(
                    f"{secrets_staging} already exists: a restore that did not finish left it. Remove it, and the "
                    "target's volumes, and run restore again"
                )
            staged_secrets = secrets_staging
            trees.append((SECRETS_ROOT_TAR, secrets_staging))
        # A host whose record takes its grid id from the environment boots that grid, whatever the
        # archive installs, so it must be the archive's. That follows the grid declaration alone, whatever
        # the record says of its secret key. Any other declaration takes the grid id from the installation
        # volume this restore writes.
        try:
            declaration = installation_identity.read_declaration(profile_id)
        except installation_identity.IdentityError as exc:
            raise BackupError(f"the boot record's identity declaration cannot be read: {exc}") from None
        if declaration.grid_id == installation_identity.ENVIRONMENT:
            host_grid = (environ.get("TAP_GRID_ID") or "").strip()
            if host_grid != instance["grid_id"]:
                raise Refused(
                    f"--secrets install: this host's environment sets grid {host_grid or 'nothing'}, and the archive "
                    f"is grid {instance['grid_id']}; set TAP_GRID_ID to the archive's (env/tap.env holds it) and "
                    "run again"
                )
        passwords = [bootstrap]
    else:
        # The target keeps its own secrets, so it must already be this grid's installation.
        try:
            host = resolve_source(environ)
        except BackupError as exc:
            raise Refused(f"--secrets keep needs this host's own identity, and it cannot be read: {exc}") from None
        if host.grid_id != instance["grid_id"]:
            raise Refused(
                f"--secrets keep: this host is grid {host.grid_id}, and the archive is grid {instance['grid_id']}; "
                "a grid is restored only onto its own installation, or onto a bare host with --secrets install"
            )
        stored = initialize.StateStore(installation).read() if installation is not None else None
        passwords = [stored["owner_password"] if stored else "", bootstrap]
    return RestoreTarget(tuple(trees), installation, staged_secrets), passwords


def _archived_identity(tar_path: Path) -> dict[str, Any] | None:
    """The identity record inside the archived installation volume, or None when it holds none."""
    with tarfile.open(tar_path, mode="r:") as tar:  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a fixed member name under it  # fmt: skip
        try:
            member = tar.getmember(installation_identity.IDENTITY_FILE)
        except KeyError:
            return None
        handle = tar.extractfile(member)
        if handle is None:
            raise Refused(f"the archive's installation volume holds {member.name}, and it is not a file")
        try:
            record = json.loads(handle.read())
        except ValueError as exc:
            raise Refused(f"the archive's installation identity cannot be read: {exc}") from None
    if not isinstance(record, dict):
        raise Refused("the archive's installation identity is not a JSON object")
    return record


def _remove_plaintext(staging: Path, *, failing: bool) -> None:
    """Remove a directory holding archive members in the clear. A failure is never silent: it fails a
    run that otherwise succeeded, and is printed beside the error of one that did not."""
    try:
        shutil.rmtree(staging)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; the directory this run created  # fmt: skip
    except FileNotFoundError:
        return
    except OSError as exc:
        said = f"{staging} could not be removed ({exc.strerror}); it holds the archive in the clear: remove it"
        if not failing:
            raise BackupError(said) from None
        print(f"tap.backup: {said}", file=sys.stderr)


def _extract_tree(tar_path: Path, root: Path) -> None:
    """A volume tar into its root, through the standard library's ``data`` filter (checked already), then
    each file and directory given back its archived permission bits, which the filter changes. The
    setuid, setgid and sticky bits stay dropped (req-tap-backup-restore, step 2)."""
    root.mkdir(mode=0o700, exist_ok=True)  # NOSONAR (S8707) — the volume root from the host's own environment, which the operator controls  # fmt: skip
    with tarfile.open(tar_path, mode="r:") as tar:  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a fixed member name under it  # fmt: skip
        tar.extractall(root, filter="data")  # nosec B202 — every entry passed data_filter in _check_archive  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; data filter, every entry checked first  # fmt: skip
        kept = [(m.name, m.mode & 0o777, m.isdir()) for m in tar.getmembers() if m.isreg() or m.isdir()]
    # Files first, then directories deepest first, so a directory archived without write or search
    # permission is set only after everything beneath it.
    for name, mode, _is_dir in sorted(kept, key=lambda k: (k[2], -k[0].count("/"))):
        os.chmod(root / name, mode)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a checked member under the volume root  # fmt: skip


def restore(
    archive: Path,
    *,
    secrets: str,
    keys: backup_crypto.KeyCache | None,
    expected_digest: str | None,
    trust_unanchored: bool,
    secrets_staging: Path | None,
    environ: Mapping[str, str],
    print_: Callable[[str], None] = print,
    check_staging: Path | None = None,
) -> None:
    """Restore an archive onto this host, with every service but the database stopped (owner ruling Q415).

    Checked first, then refused unless the target is empty (`req-tap-backup-restore`). The database is
    loaded under the initializer's own lock, with its primitives: after ``pg_restore`` the owning role
    takes the installation's password and the database its installation stamp, which ``pg_dump`` does
    not carry, so the next start takes the initializer's Finish road. The secrets root is mounted
    read-only here, so its contents go to ``secrets_staging``, and ``scripts/tap-backup`` moves them into
    place.

    TAP-IMPLEMENTS: req-tap-backup-restore@1ce438c02334/bc84425ae53e (derivation) —
        the one restore: check, refuse unless empty, load under the initializer's lock, stamp.
    """
    from tap import initialize

    check_services_stopped(environ)
    if not archive.is_file():
        raise BackupError(f"{archive} is not a file")
    # Loading a dump runs its SQL as the owner. Its checksums show it is whole, not who wrote it, so an
    # unencrypted archive is loaded only against a digest kept apart from it or on the operator's declared
    # word (owner ruling Q431). An encrypted one is authenticated by its passphrase.
    unanchored = expected_digest is None and not backup_crypto.is_sealed(archive)
    if unanchored and not trust_unanchored:
        raise Refused(
            "this archive is not encrypted and no --expected-digest was given: nothing shows who wrote its "
            "database dump, which restore runs as the owner. Pass the digest kept apart from the archive "
            "(its .digest file), or declare --trust-unanchored"
        )
    if unanchored:
        print_("restore: --trust-unanchored declared: loading an unencrypted archive with no expected digest")
    # Every member lands here in the clear. scripts/tap-backup names it (``check_staging``), refuses one
    # that exists, and removes it on every exit, even one this process never reaches; run alone, it is a
    # fresh directory beside the archive. Either way 0700, the operator's chosen place, never /tmp.
    if check_staging is not None:
        if check_staging.exists() or check_staging.is_symlink():
            raise Refused(f"{check_staging} already exists: a restore that did not finish left it; remove it")
        check_staging.mkdir(mode=0o700)  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; refused if it exists  # fmt: skip
        staging = check_staging
    else:
        staging = Path(tempfile.mkdtemp(prefix=".tap-backup-restore-", dir=archive.resolve().parent))  # NOSONAR (S8707) — operator-supplied CLI path; the operator already holds the host; a new 0700 directory beside it  # fmt: skip
    try:
        report, manifest = _check_archive(archive, staging, keys=keys, expected_digest=expected_digest)
        target, passwords = plan_restore(manifest, staging, secrets, secrets_staging, environ)
        url = (environ.get("DATABASE_URL") or "").strip()
        dbname = initialize.Target(url).dbname
        maint, _ = _connect_target(url, passwords, initialize.MAINTENANCE_DB)
        with maint, initialize.installation_lock(maint, dbname):
            conn, working_url = _connect_target(url, passwords)
            with conn:
                relations, _tap_schema, _stamp_ = initialize.database_contents(conn)
                if relations:
                    raise Refused(
                        f"the target database holds {relations} relation(s). Restore loads only into an empty "
                        f"database; remove the database volume and start the database alone ({SPEC} § Restore)"
                    )
            try:
                pgdump.restore_custom(working_url, staging / DUMP)
            except pgdump.DumpError as exc:
                raise BackupError(str(exc)) from None
            print_("database: loaded")
            for member, root in target.trees:
                _extract_tree(staging / member, root)
                print_(f"{member}: restored into {root}")
            identity = initialize.StateStore(target.installation).read() if target.installation else None
            if identity is not None:
                conn, _ = _connect_target(url, [identity["owner_password"], *passwords])
                with conn:
                    initialize.apply_owner_password(conn, initialize.Target(url).user, identity["owner_password"])
                    initialize.apply_stamp(conn, dbname, identity["activation_id"], identity["grid_id"])
                print_("installation: the database carries this installation's stamp and owner password")
    finally:
        _remove_plaintext(staging, failing=sys.exc_info()[1] is not None)
    print_(f"restored: {archive.name} ({report.form}, grid {manifest['instance']['grid_id']})")


# =============================================================================
# Entry point
# =============================================================================


def _keys_for(archive: Path, from_stdin: bool) -> backup_crypto.KeyCache | None:
    """The passphrase an encrypted archive needs, read once; None for an unencrypted one."""
    if archive.is_file() and backup_crypto.is_sealed(archive):
        return backup_crypto.KeyCache(backup_crypto.read_passphrase(from_stdin=from_stdin, confirm=False))
    if from_stdin:
        raise Refused(f"--passphrase-stdin: {archive.name} is not encrypted")
    return None


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Run one command and return its exit status: 0, ``EXIT_REFUSED`` or ``EXIT_FAILED``.

    TAP-IMPLEMENTS: req-tap-backup-command@9b6a9daa277a/0269c8d06ea2 (derivation) —
        the settings-free entry point: python -m tap.backup and manage.py backup both run it.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = dict(os.environ if environ is None else environ)
    try:
        args = build_parser().parse_args(argv)
        if args.command == "create":
            plan = plan_create(args, environ)
            passphrase = (
                backup_crypto.read_passphrase(from_stdin=args.passphrase_stdin, confirm=True) if plan.encrypt else None
            )
            create(plan, environ, ["python -m tap.backup", *argv], passphrase=passphrase)
        elif args.command == "verify":
            archive = Path(args.archive)
            report = verify(
                archive,
                expected_digest=args.expected_digest,
                keys=_keys_for(archive, args.passphrase_stdin),
                extract_to=Path(args.extract) if args.extract else None,
            )
            print(f"verified: {args.archive}")
            print(f"  form: {report.form}; {'encrypted' if report.encrypted else 'not encrypted'}")
            print(
                f"  {report.members} members, every hash matches SHA256SUMS; the manifest matches its schema; the "
                "dump's table of contents reads; every volume tar can be restored safely"
            )
            print(
                "  checked against the expected digest: not corrupted and not tampered with"
                if report.anchored
                else "  no --expected-digest given: checked for corruption only, not for tampering"
            )
            print(f"  archive digest: {report.archive_digest}")
            if args.extract:
                print(f"  extracted, in the clear, into {args.extract}: remove it when the host is set up")
        else:
            archive = Path(args.archive)
            restore(
                archive,
                secrets=args.secrets,
                keys=_keys_for(archive, args.passphrase_stdin),
                expected_digest=args.expected_digest,
                trust_unanchored=args.trust_unanchored,
                secrets_staging=Path(args.secrets_staging) if args.secrets_staging else None,
                check_staging=Path(args.check_staging) if args.check_staging else None,
                environ=environ,
            )
    except backup_crypto.PassphraseRefused as exc:
        print(f"tap.backup: refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except backup_crypto.EncryptionError as exc:
        print(f"tap.backup: failed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except Refused as exc:
        print(f"tap.backup: refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except BackupError as exc:
        print(f"tap.backup: failed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
