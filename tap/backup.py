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
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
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

from tap import env_registry, installation_identity, minted_secrets, pgdump, secrets_root
from tap.credential_patterns import scan_text
from tap.secret_naming import SECRET_SUFFIX
from tap_files import root as files_root
from tap_plugins import data_root as plugin_data_root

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
IDENTITY_MEMBER: Final = "installation/identity.json"
SECRETS_INVENTORY: Final = "secrets/inventory.json"
SECRETS_INVENTORY_SCHEMA_ID: Final = "tap.backup-secrets-inventory/1"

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
FILE_STORE: Final = "file-store"

DB_ROLES_WHY: Final = (
    "cluster-level: the initializer re-keys the roles it needs, and boot re-provisions the search role"
)
APP_LOGS_WHY: Final = "stderr application logs are not gathered (req-tap-backup-app-logs, Backlog)"
DEV_CREDENTIALS_NOTE: Final = "a development admin password in plaintext; no flag includes it"

#: The files-phase components later phase-2 PRs deliver. Until each lands, ``--only files`` must skip it,
#: so no archive is ever taken that silently lacks one: the manifest records each ``omitted, by:
#: request``.
NOT_YET_BUILT: Final[dict[str, str]] = {
    "local-plugins": "plugins",
}
THIS_BUILD: Final = (
    "this build takes the database (create --only db) and, under --only files with --skip local-plugins, "
    "the file store, plugin data, the installation volume, the secrets inventory and file logs"
)


def phase_refusal(option: str, phase: int, what: str) -> Refused:
    """A refusal for an option a later phase of the Build Order delivers, naming that phase."""
    return Refused(f"{option}: {what} arrives in phase {phase} of the Build Order ({SPEC}); {THIS_BUILD}")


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

    TAP-IMPLEMENTS: req-tap-backup-declarations@e83ba60585fe/8c3f13937b66 (derivation) —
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
        raise phase_refusal("create without --only", 2, "a full archive (the file store, plugin data and plugins)")
    if args.only == DB_PHASE:
        for name in args.skip:
            if name == "db":
                raise Refused("--skip db under --only db leaves no phase to take; use --only files")
            raise Refused(f"--skip {name} under --only db: the files phase is not taken, so there is nothing to skip")
    else:
        if "db" in args.skip:
            raise Refused("--skip db under --only files: the database is not taken, so there is nothing to skip")
        if args.exclude_history or args.exclude_transient:
            raise Refused(
                "--exclude-history and --exclude-transient need the database, which --only files does not take"
            )
        unbuilt = [name for name in NOT_YET_BUILT if name not in args.skip]
        if unbuilt:
            raise phase_refusal(
                "--only files without " + " ".join(f"--skip {name}" for name in unbuilt),
                2,
                ", ".join(NOT_YET_BUILT[name] for name in unbuilt),
            )
    if args.vendor_all:
        raise phase_refusal("--vendor-all", 2, "plugin vendoring")
    if args.include_caches:
        # Deferred until a consumer needs plugin caches (owner ruling Q398e); the seed build is the one named.
        raise Refused(
            "--include-caches is not built: plugin cache directories are left out until a consumer needs them"
        )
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


#: File names that belong to the secret store, wherever they turn up (`req-tap-backup-secrets-6`): the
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

    TAP-IMPLEMENTS: req-tap-backup-secrets@ce8ed9218369/1ed92653e9ad (enforcement) —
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


#: Every field the initializer writes to ``identity.json`` (`tap/initialize.py`, ``mint_identity``), and
#: where each goes (`req-tap-backup-installation`). A field not named here refuses the backup, naming it
#: (owner ruling Q327b): nobody has decided whether it may travel.
ARCHIVED: Final = "archived"
MANIFEST_ONLY: Final = "manifest"
NEVER_TRAVELS: Final = "never: re-minted on restore"
OWN_MEMBER: Final = "its own encrypted member under --secret-key include (phase 4); never identity.json"
IDENTITY_FIELDS: Final[dict[str, str]] = {
    "schema": ARCHIVED,
    "grid_id": ARCHIVED,
    "activation_id": ARCHIVED,
    "status": ARCHIVED,
    "secret_key": OWN_MEMBER,
    "owner_password": NEVER_TRAVELS,
    "search_password": NEVER_TRAVELS,
    "progress": MANIFEST_ONLY,
    "first_login": MANIFEST_ONLY,
}
ROLE_PASSWORD_FIELDS: Final = ("owner_password", "search_password")


@dataclass(frozen=True)
class Installation:
    """What the backup takes from the installation volume. Never repr'd with a password."""

    identity: bytes
    facts: dict[str, Any]
    role_passwords: tuple[str, ...] = field(repr=False)


def _walk_error(where: str, root: Path) -> Callable[[OSError], NoReturn]:
    """A walk's error handler: a directory that cannot be read stops the backup, naming it."""

    def raise_(exc: OSError) -> NoReturn:
        name = exc.filename
        rel = Path(name).relative_to(root).as_posix() if isinstance(name, str) and name.startswith(str(root)) else name
        raise BackupError(
            f"{where}: {rel or '.'} cannot be read ({type(exc).__name__}); nothing under it can be listed"
        )

    return raise_


def _envelope_names(root: Path, where: str) -> list[tuple[str, dict[str, Any] | None, os.stat_result]]:
    """Every ``*.secret.json`` under ``root``: its path relative to ``root``, its parsed envelope (None
    when it cannot be read), and its stat. The envelope is read as data; nothing of it is returned
    to a caller that writes it, except the fields that caller picks."""
    found = []
    paths = []
    # os.walk with an error handler, not Path.rglob: rglob skips a directory it cannot read without a
    # word, and the inventory would then claim to be complete (`req-tap-backup-secrets-2`).
    for dirpath, _dirs, files in os.walk(root, onerror=_walk_error(where, root)):
        paths += [Path(dirpath) / name for name in files if name.endswith(SECRET_SUFFIX)]
    for path in sorted(paths):
        rel = path.relative_to(root).as_posix()
        if not path.is_file():
            raise BackupError(f"{where}: {rel} is not a regular file")
        try:
            doc = json.loads(path.read_bytes())
        except OSError, ValueError:
            doc = None
        found.append((rel, doc if isinstance(doc, dict) else None, path.stat()))
    return found


def _ref(doc: Mapping[str, Any] | None) -> tuple[str | None, str | None, str | None]:
    if doc is None:
        return None, None, None
    scope, key, kind = (doc.get(f) for f in ("scope", "key", "kind"))
    return tuple(v if isinstance(v, str) else None for v in (scope, key, kind))  # type: ignore[return-value]


def read_installation(environ: Mapping[str, str], profile_id: str, grid_id: str) -> Installation | None:
    """The installation volume, read as plain files (`req-tap-backup-installation`); None when this
    instance has none.

    The initializer is never run and its lock never taken. ``installation/identity.json`` is built from
    the fields :data:`IDENTITY_FIELDS` marks archived, never copied, so a role password or the secret
    key cannot ride along. A record that needs the volume (any ``mint``, named or pointer declaration)
    with no active identity there is refused (owner ruling Q327a), and so is a field no rule names
    (Q327b). A record that declares ``environment`` for both fields keeps nothing there, so a volume
    mounted anyway is not read. Minted secrets are listed by ``scope:key:kind`` only; their values are phase 4.

    TAP-IMPLEMENTS: req-tap-backup-installation@99b22dcc92bf/39d207f177ee (derivation) —
        the one reader of the installation volume.
    """
    try:
        declaration = installation_identity.read_declaration(profile_id)
    except installation_identity.IdentityError as exc:
        raise BackupError(f"the boot record's identity declaration cannot be read: {exc}") from None
    needed = declaration.needs_initializer
    why = (
        f"boot record {profile_id!r} declares grid_id {declaration.grid_mode} and secret_key "
        f"{declaration.key_source}, which the installation volume holds"
    )
    if not needed:
        # The record keeps nothing in the volume: whatever a mounted volume holds is not this instance's
        # identity (a leftover from another installation, say), so it is neither read nor archived.
        return None
    raw = (environ.get("TAP_INSTALLATION_DIR") or "").strip()
    if not minted_secrets.is_installation_dir(raw):
        raise Refused(f"{why}, but TAP_INSTALLATION_DIR is {raw or 'unset'!r}")
    root = Path(raw)
    path = root / installation_identity.IDENTITY_FILE
    try:
        stored = json.loads(path.read_bytes())
    except FileNotFoundError:
        raise Refused(f"{why}, but {path} does not exist: the installation was never activated") from None
    except (OSError, ValueError) as exc:
        raise BackupError(f"{path} cannot be read: {type(exc).__name__}") from None
    if not isinstance(stored, dict):
        raise BackupError(f"{path} is not a JSON object")
    unknown = sorted(set(stored) - set(IDENTITY_FIELDS))
    if unknown:
        raise Refused(
            f"{path} carries {'a field' if len(unknown) == 1 else 'fields'} no backup rule classifies: "
            f"{', '.join(unknown)}. Whether it may travel is undecided; add it to IDENTITY_FIELDS in "
            f"tap/backup.py (and {SPEC} § Installation Volume) before this installation can be backed up"
        )
    active = stored.get("schema") == installation_identity.STATE_SCHEMA and stored.get("status") == "active"
    if not active:
        raise Refused(f"{why}, but {path} is not an active installation identity")
    if stored.get("grid_id") != grid_id:
        raise BackupError(f"{path} changed during the backup: its grid id is no longer {grid_id}")
    identity = {name: stored[name] for name, rule in IDENTITY_FIELDS.items() if rule == ARCHIVED and name in stored}
    minted = []
    for rel, doc, _stat in _envelope_names(minted_secrets.minted_root(root), "installation/secrets"):
        scope, key, kind = _ref(doc)
        if None in (scope, key, kind):
            raise BackupError(f"installation/secrets: {rel} is not a readable envelope")
        minted.append(f"{scope}:{key}:{kind}")
    facts = {
        "status": stored.get("status"),
        "progress": stored.get("progress"),
        "first_login": stored.get("first_login"),
        "minted_secrets": minted,
    }
    passwords = tuple(str(stored[f]) for f in ROLE_PASSWORD_FIELDS if stored.get(f))
    return Installation((json.dumps(identity, indent=2, sort_keys=True) + "\n").encode("utf-8"), facts, passwords)


#: A source whose envelope on disk is a pointer: the value stays in the cloud store
#: (``tap.secret_pointers``). ``disk`` is the default when an envelope names none.
DISK: Final = "disk"


def secrets_inventory(profile_id: str, minted: Sequence[str]) -> tuple[bytes, dict[str, int]]:
    """``secrets/inventory.json`` and the manifest's counts (`req-tap-backup-secrets`).

    Every ``*.secret.json`` under the secrets root by ``scope``, ``key`` and ``kind``, its path and
    mode, its source, and ``value`` or ``pointer``; the boot profile's ``secrets`` entries, each marked
    present or absent. No field is derived from a value: no hash, length or prefix
    (`req-tap-backup-secrets-3`). An envelope that cannot be read is listed by path as ``unreadable``,
    so the inventory still names every file.

    TAP-IMPLEMENTS: req-tap-backup-secrets@ce8ed9218369/c65c27c39735 (derivation) —
        the secrets inventory, read without keeping a value.
    """
    # The one settings-free lookup (req-tap-cares-secrets-root-resolution). Unset means this process has
    # no secrets store: the inventory says so rather than guess at a mount path.
    root = secrets_root.resolve()
    entries = []
    counts = {"value": 0, "pointer": 0, "unreadable": 0}
    held: set[tuple[str, str]] = set()
    for rel, doc, st in _envelope_names(root, "secrets root") if root and root.is_dir() else []:
        scope, key, kind = _ref(doc)
        if doc is None or None in (scope, key, kind):
            form, source = "unreadable", None
        else:
            metadata = doc.get("metadata")
            source = metadata.get("source") if isinstance(metadata, dict) else None
            source = source if isinstance(source, str) and source else DISK
            form = "pointer" if source != DISK and doc.get("data") in ({}, None) else "value"
            held.add((scope, key))  # type: ignore[arg-type]
        counts[form] += 1
        entries.append(
            {"scope": scope, "key": key, "kind": kind, "path": rel, "mode": f"{st.st_mode & 0o7777:04o}",
             "source": source, "form": form}
        )  # fmt: skip
    minted_refs = {tuple(ref.split(":")[:2]) for ref in minted}
    declared = []
    record = installation_identity.read_record(profile_id)
    raw = record.get("secrets", record.get("required_secrets", []))
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, Mapping):
            continue
        scope, key = entry.get("scope"), entry.get("key")
        source = entry.get("source") or DISK
        present = (scope, key) in (minted_refs if source == minted_secrets.MINT_SOURCE else held)
        declared.append({"scope": scope, "key": key, "kind": entry.get("kind"), "source": source, "present": present})
    doc = {
        "schema": SECRETS_INVENTORY_SCHEMA_ID,
        "root": str(root) if root else None,
        "root_present": bool(root and root.is_dir()),
        "values_included": False,
        "entries": entries,
        "declared": declared,
        "never_included": {DEV_CREDENTIALS_FILE: DEV_CREDENTIALS_NOTE},
    }
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"), counts


LOGS_DIR: Final = REPO_ROOT / "logs"
_RUN_RECORD: Final = re.compile(r"boot/([^/]+\.boot-record\.json)")


def read_logs(root: Path) -> list[tuple[str, bytes]]:
    """Every regular file under ``logs/``, as ``(member, bytes)`` (`req-tap-backup-logs`).

    Run records go under ``boot/runs/`` (`req-tap-backup-boot`), everything else under ``logs/`` with
    its relative path. A link or any other non-regular file is refused by path: the directory is
    writable, and a link would archive whatever it points at. The bytes returned are the bytes the
    leak gate scans and the bytes archived.

    TAP-IMPLEMENTS: req-tap-backup-logs@338f4d5340a9/27f442e6cd05 (derivation) —
        the file logs, read once.
    """
    if root.is_symlink():
        raise Refused("logs/ is a link; the backup takes the instance's own logs directory only")
    if not root.is_dir():
        return []
    out = []
    # Walked by directory descriptor, and each file opened relative to its directory with O_NOFOLLOW and
    # checked on the descriptor: an entry swapped for a link after it was listed is refused at the open,
    # never followed. A directory that cannot be read stops the backup rather than drop out unseen.
    for dirpath, dirnames, filenames, dirfd in os.fwalk(root, onerror=_walk_error("logs", root)):
        where = Path(dirpath).relative_to(root)
        for name in dirnames:
            if stat.S_ISLNK(os.stat(name, dir_fd=dirfd, follow_symlinks=False).st_mode):
                raise Refused(f"logs/{(where / name).as_posix()} is a link; the backup takes regular files only")
        for name in filenames:
            rel = (where / name).as_posix()
            if "\\" in rel or not rel.isprintable():
                raise Refused(f"logs/{rel!r} has a name an archive member cannot carry")
            match = _RUN_RECORD.fullmatch(rel)
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dirfd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise Refused(f"logs/{rel} is a link; the backup takes regular files only") from None
                raise BackupError(f"logs/{rel} cannot be read ({type(exc).__name__})") from None
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise Refused(f"logs/{rel} is not a regular file")
                body = handle.read()
            out.append((f"boot/runs/{match.group(1)}" if match else f"logs/{rel}", body))
    return sorted(out)


@dataclass(frozen=True)
class FilesCapture:
    """The files phase's members, read and leak-gated before the output directory is touched."""

    #: ``(component, member, body)``, in the order they are written.
    members: list[tuple[str, str, bytes]]
    none_exists: frozenset[str]
    installation: dict[str, Any] | None
    secrets: dict[str, Any]
    role_passwords: tuple[str, ...] = field(repr=False)


def capture_files(plan: Plan, environ: Mapping[str, str], source: Source) -> FilesCapture:
    """Read every files-phase component this build takes, and pass each file through the leak gate."""
    members: list[tuple[str, str, bytes]] = []
    none_exists: set[str] = set()
    installation = read_installation(environ, source.profile_id, source.grid_id)
    if installation is None:
        none_exists.add("installation")
    else:
        members.append(("installation", IDENTITY_MEMBER, installation.identity))
    minted = installation.facts["minted_secrets"] if installation else []
    inventory, counts = secrets_inventory(source.profile_id, minted)
    members.append(("secrets-inventory", SECRETS_INVENTORY, inventory))
    if "logs" not in plan.skips:
        logs = read_logs(LOGS_DIR)
        if not logs:
            none_exists.add("logs")
        members += [("logs", member, body) for member, body in logs]
    for component, member, body in members:
        leak_gate(component, member, body)
    return FilesCapture(
        members=members,
        none_exists=frozenset(none_exists),
        installation=installation.facts if installation else None,
        secrets={**counts, "travelled": {"value": 0, "pointer": 0}},
        role_passwords=installation.role_passwords if installation else (),
    )


def refuse_role_passwords(staging: Path, names: Sequence[str], passwords: Sequence[str]) -> None:
    """No member contains either role password (`req-tap-backup-installation-3`): checked on the bytes
    written, the dump aside (compressed, and the database holds no role password).

    Each member is read in chunks that overlap by one byte less than the longest password, so a file
    store object of any size is checked without being held in memory and no match is split unseen.
    """
    needles = [p.encode("utf-8") for p in passwords if p]
    if not needles:
        return
    overlap = max(len(n) for n in needles) - 1
    for name in names:
        if name == DUMP:
            continue
        tail = b""
        with (staging / name).open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                window = tail + block
                if any(needle in window for needle in needles):
                    raise BackupError(f"{name} contains an installation role password; no archive was written")
                tail = window[-overlap:] if overlap else b""


# =============================================================================
# The file store (req-tap-backup-file-store)
# =============================================================================

#: Where the store's storage root sits in the archive: ``files/`` is the store root, holding its ``ocfl/`` tree.
FILES_DIR: Final = "files"
_VERSION_DIR: Final = re.compile(r"^v[1-9][0-9]*$")


@dataclass
class FileStoreCopy:
    """What ``create`` archived of the file store: member names, and the manifest's file-store entry."""

    members: list[str]
    objects: int
    referenced: int
    after_snapshot: list[str]
    none_exists: bool = False


_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _label(member: str) -> str:
    """The component an archive member belongs to, as refusals name it: the fd-anchored helpers below
    copy both the file store (``files/``) and plugin data (``plugin-data/``)."""
    return "plugin data" if member.startswith("plugin-data/") else "file store"


def _open_dir_at(parent_fd: int | None, name: str | Path, member: str) -> int:
    """Open one directory without following a link, relative to *parent_fd* (or by path when None).

    Every source open of the file store goes through here or :func:`_open_file_at`, each anchored to a
    directory already opened this way, so no directory checked once can be swapped for a link before it
    is read (`req-tap-backup-file-store`, PR #2140 round 2).
    """
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent_fd) if parent_fd is not None else os.open(name, _DIR_FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused(f"{_label(member)}: {member} is not a real directory; the backup takes no link") from None
        if exc.errno == errno.ENOENT:
            raise BackupError(f"{_label(member)}: {member} is missing") from None
        raise BackupError(f"{_label(member)}: {member} cannot be read ({type(exc).__name__})") from None


def _open_dir_chain(parent_fd: int, rel: str, member_prefix: str) -> int:
    """Open each component of *rel* below *parent_fd* in turn, none through a link; returns the last."""
    fd = os.dup(parent_fd)
    where = member_prefix
    try:
        for part in PurePosixPath(rel).parts:
            where = f"{where}/{part}"
            child = _open_dir_at(fd, part, where)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_file_at(dir_fd: int, name: str, member: str) -> Any:
    """A regular file opened relative to *dir_fd* without following a link or waiting on a FIFO."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Refused(f"{_label(member)}: {member} is a link; the backup takes regular files only") from None
        if exc.errno == errno.ENOENT:
            raise
        raise BackupError(f"{_label(member)}: {member} cannot be read ({type(exc).__name__})") from None
    handle = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise Refused(f"{_label(member)}: {member} is not a regular file")
    return handle


def _refuse_secret_name(name: str, member: str) -> None:
    """Refuse a secret-store file name. The file store's and plugin data's contents are not pattern-scanned;
    their names are, whichever copier takes the file (req-tap-backup-secrets-8, -secrets-9)."""
    if name.endswith(SECRET_STORE_SUFFIXES) or name == DEV_CREDENTIALS_FILE:
        raise BackupError(f"{_label(member)}: {member} has a secret-store file name; no archive was written")


def _copy_file_at(dir_fd: int, name: str, dst_dir: Path, member_prefix: str, members: list[str]) -> None:
    """Copy one regular file from the directory *dir_fd*, keeping its mode; its name is checked first."""
    member = f"{member_prefix}/{name}"
    _refuse_secret_name(name, member)
    with _open_file_at(dir_fd, name, member) as source:
        mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
        target = dst_dir / name
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(source, out, 1 << 20)
        os.chmod(target, mode)
    members.append(member)


def _copy_dir_at(dir_fd: int, dst: Path, member_prefix: str, members: list[str]) -> None:
    """Copy the tree under the open directory *dir_fd* into *dst*, every open relative to its parent's fd.

    A link, FIFO or any other non-regular entry anywhere below refuses ``create``, naming it. Modes are
    kept: the store's content files are read-only, and its check requires them so.
    """
    dst.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        names = sorted(os.listdir(dir_fd))
    except OSError as exc:
        raise BackupError(f"{_label(member_prefix)}: {member_prefix} cannot be listed ({type(exc).__name__})") from None
    for name in names:
        member = f"{member_prefix}/{name}"
        kind = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
        if stat.S_ISLNK(kind):
            raise Refused(f"{_label(member)}: {member} is a link; the backup takes no link")
        if stat.S_ISDIR(kind):
            child = _open_dir_at(dir_fd, name, member)
            try:
                _copy_dir_at(child, dst / name, member, members)
            finally:
                os.close(child)
        else:
            _copy_file_at(dir_fd, name, dst, member_prefix, members)


def _read_inventory_pair(vdir_fd: int, member_prefix: str, *names: str) -> tuple[bytes, bytes] | None:
    """A version directory's inventory and sidecar, each opened relative to the directory's fd without
    following a link and checked to be a regular file before a byte is read; None when either is absent
    (a version still being written)."""
    bodies = []
    for name in names:
        try:
            with _open_file_at(vdir_fd, name, f"{member_prefix}/{name}") as handle:
                bodies.append(handle.read())
        except FileNotFoundError:
            return None
    return bodies[0], bodies[1]


_HASH_TUPLE: Final = re.compile(r"[0-9a-f]{3}")


def _declared_storage_root() -> dict[str, Any]:
    """What the store writes at its storage root, as a tree: a name maps to the exact bytes of a file, or
    to the tree under a directory. Built from :func:`tap_files.store.local.storage_root_files`, the one
    description ``initialise`` writes from, so the two cannot drift. No OCFL specification text is written
    there, so none is allowed."""
    from tap_files.store.local import storage_root_files

    tree: dict[str, Any] = {}
    for rel, body in storage_root_files().items():
        *dirs, leaf = PurePosixPath(rel).parts
        node = tree
        for part in dirs:
            node = node.setdefault(part, {})
        node[leaf] = body
    return tree


def _copy_declared(
    parent_fd: int, name: str, tree: dict[str, Any] | bytes, dst_dir: Path, member_prefix: str, members: list[str]
) -> None:
    """Copy one declared storage-root entry. A file must hold exactly the bytes the store writes there: its
    contents are not otherwise scanned, so anything else refuses. Under a declared directory any undeclared
    name refuses."""
    member = f"{member_prefix}/{name}"
    if isinstance(tree, bytes):
        with _open_file_at(parent_fd, name, member) as source:
            mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
            body = source.read(len(tree) + 1)
        if body != tree:
            raise Refused(
                f"file store: {member} does not hold what the store writes there; "
                "the backup takes nothing from the store unscanned beyond its objects"
            )
        target = dst_dir / name
        _write_private(target, body)
        os.chmod(target, mode)
        members.append(member)
        return
    fd = _open_dir_at(parent_fd, name, member)
    try:
        (dst_dir / name).mkdir(mode=0o700, exist_ok=True)
        for child in sorted(os.listdir(fd)):
            if child not in tree:
                raise Refused(
                    f"file store: {member}/{child} is not part of the storage root this store writes; "
                    "the backup takes nothing from the store unscanned beyond its objects"
                )
            _copy_declared(fd, child, tree[child], dst_dir / name, member, members)
    finally:
        os.close(fd)


def _open_store_root(root: Path) -> int | None:
    """The store root opened without following a link, or None when the store has no ``ocfl/`` storage root.

    The no-link rule starts at the configured root itself, so the root is opened ``O_NOFOLLOW`` before
    ``ocfl/`` is looked for, relative to it. Only a missing root or a missing ``ocfl/`` is absence; any other
    error refuses, naming it: a store that cannot be read is never taken for one that does not exist.
    """
    try:
        fd = os.open(root, _DIR_FLAGS)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused(
                f"file store: the store root {root} is not a real directory; the backup takes no link"
            ) from None
        raise BackupError(
            f"file store: the store root {root} cannot be read ({type(exc).__name__}: {exc.strerror}); "
            "no archive was written"
        ) from None
    try:
        os.stat("ocfl", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        os.close(fd)
        return None
    except OSError as exc:
        os.close(fd)
        raise BackupError(
            f"file store: {root}/ocfl cannot be read ({type(exc).__name__}: {exc.strerror}); no archive was written"
        ) from None
    return fd


def copy_file_store(root: Path | None, dest: Path, refs: Sequence[Mapping[str, Any]]) -> FileStoreCopy:
    """Copy the file store object by object into *dest* (the archive's ``files/``), and check the copy.

    Each object is copied from its newest complete version: a version directory is moved into the
    store whole, after its own inventory is written, so the highest ``vN`` whose inventory pair parses
    names exactly the versions to copy, and that pair becomes the copy's root inventory; the live root
    inventory is never read. A version added while ``create`` runs is left out of that object, which
    stays one consistent version set (`req-tap-backup-file-store-2`). Every source open is anchored to
    a directory fd opened without following a link, so nothing outside the store can be copied in.
    Every copied object passes the store's own deep check. Every file entity the database read refers
    to must resolve to a copied object whose recorded version holds the recorded digest
    (`req-tap-backup-file-store-1`); objects nothing refers to are kept and listed
    (`req-tap-backup-file-store-3`). Nothing is written to the live store.

    TAP-IMPLEMENTS: req-tap-backup-file-store@65fcc77e63bc/0821f15ec550 (derivation) — the one copy of the file
        store, object by object, checked by the store itself and against the database read.
    """
    root_fd = None if root is None else _open_store_root(root)
    if root is None or root_fd is None:
        if refs:
            raise BackupError(
                f"the database refers to {len(refs)} file(s), but "
                + ("the file store is not enabled here" if root is None else f"{root} holds no ocfl/ storage root")
                + "; no archive was written"
            )
        return FileStoreCopy(members=[], objects=0, referenced=0, after_snapshot=[], none_exists=True)
    from tap_files.store import inventory as inv
    from tap_files.store.layout import object_path, urn
    from tap_files.store.local import LocalBackend, storage_root_files

    members: list[str] = []
    prefix = f"{FILES_DIR}/ocfl"
    try:
        ocfl_fd = _open_dir_at(root_fd, "ocfl", prefix)
    finally:
        os.close(root_fd)
    states: dict[str, dict[str, Any]] = {}
    try:
        # The storage root holds exactly what the store writes there, and the hash-tuple directories that
        # hold its objects. Anything else would leave in the archive unscanned, outside the one exception
        # the manifest states (the objects, whose names alone are checked), so it refuses create.
        (dest / "ocfl").mkdir(mode=0o700, parents=True)
        declared = _declared_storage_root()
        declared_files = storage_root_files()
        # One listing of the root: the entries checked here are the entries the object walk takes, so
        # nothing can appear between a check and the walk unchecked.
        root_names = sorted(os.listdir(ocfl_fd))
        tuples: list[str] = []
        for name in root_names:
            if name in declared:
                _copy_declared(ocfl_fd, name, declared[name], dest / "ocfl", prefix, members)
            elif _HASH_TUPLE.fullmatch(name):
                kind = os.stat(name, dir_fd=ocfl_fd, follow_symlinks=False).st_mode
                if not stat.S_ISDIR(kind):
                    raise Refused(f"file store: {prefix}/{name} is not a real directory; the backup takes no link")
                tuples.append(name)
            else:
                raise Refused(
                    f"file store: {prefix}/{name} is not part of the storage root this store writes; "
                    "the backup takes nothing from the store unscanned beyond its objects"
                )
        # Every file the store writes at its storage root must be there: a copy without one cannot be
        # reopened by the store.
        for rel in sorted(declared_files):
            if f"{prefix}/{rel}" not in members:
                raise Refused(
                    f"file store: {prefix}/{rel} is missing; the store writes it at its storage root, "
                    "and a copy without it cannot be reopened"
                )
        # The listing only names objects; each is then opened component by component from ocfl/.
        for identifier in _list_objects(ocfl_fd, tuples, prefix):
            rel = object_path(identifier)
            obj_fd = _open_dir_chain(ocfl_fd, rel, prefix)
            try:
                states[identifier] = _copy_object(obj_fd, identifier, dest / "ocfl" / rel, f"{prefix}/{rel}", members)
            finally:
                os.close(obj_fd)
            checked = LocalBackend(dest).verify(identifier, deep=True)
            if not checked.ok:
                raise BackupError(
                    f"file store: the copy of {identifier} fails the store's check: {'; '.join(checked.findings)}"
                )
    finally:
        os.close(ocfl_fd)
    referenced: set[str] = set()
    for ref in refs:
        identifier = urn(ref["entity_id"])
        versions = states.get(identifier)
        if versions is None:
            raise BackupError(
                f"file store: file entity {ref['entity_id']} has no object in the store; no archive was written"
            )
        state = versions.get(inv.vname(int(ref["version"])), {}).get("state", {})
        if ref["sha256"] not in state:
            raise BackupError(
                f"file store: file entity {ref['entity_id']} version {ref['version']} does not resolve to its "
                "recorded digest in the store; no archive was written"
            )
        referenced.add(identifier)
    return FileStoreCopy(
        members=members,
        objects=len(states),
        referenced=len(refs),
        after_snapshot=sorted(set(states) - referenced),
    )


def _list_objects(ocfl_fd: int, tuples: Sequence[str], prefix: str) -> list[str]:
    """Every object identifier under the open ``ocfl/`` directory, found by walking it through directory fds.

    The objects are listed from the same opened directory they are read from, never by walking the
    configured path again, so a root path replaced during ``create`` cannot change what is listed
    (tap#2150). The root's own hash-tuple names come from the caller's one listing of ``ocfl/``, the one
    whose every entry it checked, so no root entry is walked that was not checked. Each hash-tuple level must be a hex tuple directory and each object directory must hold
    the object marker, be named for a ``urn:uuid`` and sit where the layout puts it; anything else refuses,
    naming it, rather than being passed over. An empty tuple directory is left by the store's own create
    and delete, and holds nothing to copy.
    """
    from urllib.parse import unquote

    from tap_files.store import inventory as inv
    from tap_files.store.errors import InvalidIdentifier
    from tap_files.store.layout import LAYOUT_CONFIG, check_identifier, object_path

    depth = LAYOUT_CONFIG["numberOfTuples"]
    assert isinstance(depth, int)  # nosec B101 — a constant of the layout
    found: list[str] = []

    def walk(dir_fd: int, rel: tuple[str, ...]) -> None:
        for name in sorted(os.listdir(dir_fd)):
            path = (*rel, name)
            member = f"{prefix}/{'/'.join(path)}"
            if len(rel) < depth:
                if not _HASH_TUPLE.fullmatch(name):
                    raise Refused(f"file store: {member} is not a hash-tuple directory of the store's layout")
                child = _open_dir_at(dir_fd, name, member)
                try:
                    walk(child, path)
                finally:
                    os.close(child)
                continue
            obj_fd = _open_dir_at(dir_fd, name, member)
            try:
                os.stat(inv.OBJECT_MARKER, dir_fd=obj_fd, follow_symlinks=False)
            except FileNotFoundError:
                raise Refused(f"file store: {member} holds no object marker; it is not an object") from None
            finally:
                os.close(obj_fd)
            identifier = unquote(name)
            try:
                check_identifier(identifier)
            except InvalidIdentifier:
                raise Refused(f"file store: {member} is not named for a urn:uuid") from None
            if object_path(identifier) != "/".join(path):
                raise Refused(f"file store: {member} is not where the store's layout puts {identifier}")
            found.append(identifier)

    for name in tuples:
        child = _open_dir_at(ocfl_fd, name, f"{prefix}/{name}")
        try:
            walk(child, (name,))
        finally:
            os.close(child)
    return found


def _copy_object(obj_fd: int, identifier: str, objdst: Path, member_prefix: str, members: list[str]) -> dict[str, Any]:
    """Copy one object from its open directory: its marker, the newest complete version's inventory pair as
    the root pair, and every version up to that one. Returns the inventory's versions block."""
    from tap_files.store import inventory as inv

    numbers = sorted(inv.vnumber(n) for n in os.listdir(obj_fd) if _VERSION_DIR.match(n))
    if not numbers:
        raise BackupError(f"file store: object {identifier} has no version to copy")
    # The newest version listed is the head. The store writes a version's own inventory pair before it moves
    # the version directory into the object, so a listed version whose pair is absent or does not parse is
    # damage, never a write in progress: it refuses, naming the version, instead of an older version being
    # sealed in its place. A version moved in after this listing is not seen, and the object stays one set.
    head = numbers[-1]
    vname = inv.vname(head)
    # Opened without following a link before anything under it is read: a linked version directory, or a
    # link or FIFO in an inventory's place, would choose what becomes the copy's root inventory.
    vdir_fd = _open_dir_at(obj_fd, vname, f"{member_prefix}/{vname}")
    try:
        pair = _read_inventory_pair(vdir_fd, f"{member_prefix}/{vname}", inv.INVENTORY, inv.SIDECAR)
    finally:
        os.close(vdir_fd)
    data = inv.parse(*pair) if pair is not None else None
    if pair is None or data is None or data.get("id") != identifier or len(data["versions"]) != head:
        raise BackupError(
            f"file store: {member_prefix}/{vname}, the newest version of {identifier}, has no complete inventory; "
            "the store moves a version in only after writing it, so this is damage. Repair or quarantine the "
            "object with the store's own check; no archive was written"
        )
    objdst.mkdir(mode=0o700, parents=True)
    _copy_file_at(obj_fd, inv.OBJECT_MARKER, objdst, member_prefix, members)
    for name, body in ((inv.INVENTORY, pair[0]), (inv.SIDECAR, pair[1])):
        _write_private(objdst / name, body)
        members.append(f"{member_prefix}/{name}")
    for number in range(1, head + 1):
        vname = inv.vname(number)
        vdir_fd = _open_dir_at(obj_fd, vname, f"{member_prefix}/{vname}")
        try:
            _copy_dir_at(vdir_fd, objdst / vname, f"{member_prefix}/{vname}", members)
        finally:
            os.close(vdir_fd)
    versions: dict[str, Any] = data["versions"]
    return versions


# =============================================================================
# Plugin data (req-tap-backup-plugin-data)
# =============================================================================

PLUGIN_DATA_DIR: Final = "plugin-data"
PLUGIN_DATA: Final = "plugin-data"
PLUGIN_CACHES: Final = "plugin-caches"
#: A slug is one directory name (`tap.plugin_identity.SLUG_ALPHABET_PATTERN`).
_SLUG: Final = re.compile(r"[a-z0-9_]+")
#: A filesystem's own directory at the top of a mounted volume; it holds no plugin data.
_LOST_AND_FOUND: Final = "lost+found"
#: The journal and shared-memory files beside a SQLite database. The consistent copy of the database
#: already holds what they hold, so a live copy never takes them as plain files beside it.
_SQLITE_COMPANIONS: Final = ("-wal", "-shm", "-journal")


@dataclass(frozen=True)
class PluginDirectory:
    """One plugin data directory as its description file states it."""

    slug: str
    durability: str
    #: ``{"method": ..., "files": [...]}`` when the plugin declared a consistent copy, else None.
    consistent_copy: dict[str, Any] | None


@dataclass(frozen=True)
class PluginDataSurvey:
    """What the plugin data volume holds, read before the output directory is touched."""

    root: Path | None
    directories: tuple[PluginDirectory, ...]

    @property
    def state(self) -> list[PluginDirectory]:
        return [d for d in self.directories if d.durability == "state"]

    @property
    def caches(self) -> list[str]:
        return [d.slug for d in self.directories if d.durability == "cache"]


@dataclass(frozen=True)
class PluginDataCopy:
    """What ``create`` archived of plugin data: member names, and per-plugin facts for the manifest."""

    members: list[str]
    plugins: dict[str, dict[str, Any]]


#: The description file's schema, shipped beside the code that writes it.
PLUGIN_DIR_SCHEMA_PATH: Final = REPO_ROOT / "tap_plugins" / "schemas" / "plugin-data-directory.schema.json"


def _description(dir_fd: int, slug: str, member: str) -> PluginDirectory:
    """The directory's description file, validated against its schema, or a refusal naming the directory.

    Read with no instance running (`req-tap-plugin-datadir-backup-facts-1`). A directory whose
    description file is missing, or does not match its schema, refuses: nothing else says whether it
    holds state, so it can be neither taken nor left out.
    """
    import jsonschema

    from tap_plugins.data_root import DESCRIPTION_FILENAME, consistent_copy_pattern_problem

    where = f"plugin data: {member}/{DESCRIPTION_FILENAME}"
    try:
        with _open_file_at(dir_fd, DESCRIPTION_FILENAME, f"{member}/{DESCRIPTION_FILENAME}") as handle:
            doc = json.loads(handle.read().decode("utf-8"))
    except FileNotFoundError:
        raise Refused(
            f"{where} is missing; without it nothing says whether {slug}'s directory holds state, so it "
            "can be neither taken nor left out"
        ) from None
    except ValueError, UnicodeDecodeError:
        raise Refused(f"{where} is not valid JSON") from None
    schema = json.loads(PLUGIN_DIR_SCHEMA_PATH.read_text(encoding="utf-8"))
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(doc))
    if error is not None:
        # Names the place and the rule, never the value: the file is on the volume, not ours.
        place = "/".join(str(part) for part in error.absolute_path) or "(root)"
        raise Refused(f"{where} does not match its schema at {place} ('{error.validator}')")
    if doc["slug"] != slug:
        raise Refused(f"{where} names another slug than its directory's {slug!r}")
    copy = doc.get("consistent_copy")
    if copy is not None:
        if doc["durability"] != "state":
            raise Refused(f"{where} declares a consistent copy for a cache directory")
        for pattern in copy["files"]:
            problem = consistent_copy_pattern_problem(pattern)
            if problem:
                raise Refused(f"{where}: consistent_copy files entry {problem}")
    return PluginDirectory(slug=slug, durability=doc["durability"], consistent_copy=copy)


def survey_plugin_data(root: Path | None, mode: str) -> PluginDataSurvey:
    """Every plugin data directory on the volume, and the live-mode refusal (`req-tap-backup-plugin-data-2`).

    Runs before the output directory is touched, so a refusal leaves nothing behind. In ``live`` mode
    every ``state`` directory without a declared consistent copy is named in one refusal.
    """
    from tap_plugins.data_root import RESERVED_PREFIX

    if root is None:
        return PluginDataSurvey(root=None, directories=())
    root_fd = _open_volume_root(root)
    directories: list[PluginDirectory] = []
    try:
        for name in sorted(os.listdir(root_fd)):
            if name.startswith(RESERVED_PREFIX) or name == _LOST_AND_FOUND:
                continue  # core's own run scratch, locks and probes, or the filesystem's
            member = f"{PLUGIN_DATA_DIR}/{name}"
            if not _SLUG.fullmatch(name):
                raise Refused(
                    f"plugin data: {member} is not named for a plugin slug; the backup takes nothing from "
                    "the volume it cannot place"
                )
            dir_fd = _open_dir_at(root_fd, name, member)
            try:
                directories.append(_description(dir_fd, name, member))
            finally:
                os.close(dir_fd)
    finally:
        os.close(root_fd)
    if mode == "live":
        unsafe = [d.slug for d in directories if d.durability == "state" and d.consistent_copy is None]
        if unsafe:
            raise Refused(
                f"plugin data: {', '.join(unsafe)} keep{'s' if len(unsafe) == 1 else ''} a state directory "
                "with no declared consistent copy, so it cannot be taken while the instance serves; use "
                "--mode maintenance, or --skip plugin-data"
            )
    return PluginDataSurvey(root=root, directories=tuple(directories))


def _open_volume_root(root: Path) -> int:
    """The plugin data volume root, opened without following a link. Configured means it must be there."""
    try:
        return os.open(root, _DIR_FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refused(f"plugin data: the volume root {root} is not a real directory") from None
        if exc.errno == errno.ENOENT:
            raise BackupError(f"plugin data: the volume root {root} is configured but missing") from None
        raise BackupError(f"plugin data: the volume root {root} cannot be read ({type(exc).__name__})") from None


def _matches(rel: str, patterns: Sequence[str]) -> bool:
    """Whether the path *rel* (relative to the plugin directory) is named by one of *patterns*."""
    import fnmatch

    parts = rel.split("/")
    return any(
        len(segs) == len(parts) and all(fnmatch.fnmatchcase(p, s) for p, s in zip(parts, segs, strict=True))
        for segs in (pattern.split("/") for pattern in patterns)
    )


def _sqlite_integrity(conn: Any) -> str:
    """SQLite's own verdict on a database: ``ok``, or the first problem it reports (`-plugin-data-3`)."""
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    return "ok" if rows == [("ok",)] else str(rows[0][0] if rows else "no verdict")


def _sqlite_copy(dir_fd: int, name: str, dst_dir: Path, member: str, members: list[str]) -> None:
    """Copy one SQLite database through SQLite's online backup API, opened read-only.

    SQLite opens files by name and cannot be handed a descriptor: given ``/proc/self/fd/<n>`` it resolves
    the link to the current path of the file behind ``n`` and opens that, and it finds the ``-wal`` and
    ``-shm`` companions by name beside it (checked in the stack on SQLite 3.55). So the file is first
    opened here, relative to its directory's descriptor without following a link, and checked to be a
    regular file; SQLite is given that descriptor's path, which names the checked file wherever it now
    is. The file SQLite reports it opened (``PRAGMA database_list``) must be that same file (device and
    inode) before and after the copy, and the directory entry must still be it afterwards; anything else
    refuses. What remains is a path changed and changed back between SQLite's resolution and its open,
    inside the plugin's own directory, and the companions, which SQLite finds by name; even then only a
    valid SQLite database can come out of the backup API.
    """
    import sqlite3
    from urllib.parse import quote

    _refuse_secret_name(name, member)

    def same(path: str, ref: os.stat_result) -> bool:
        try:
            now = os.stat(path)
        except OSError:
            return False
        return (now.st_dev, now.st_ino) == (ref.st_dev, ref.st_ino)

    replaced = f"plugin data: {member} was replaced while it was copied; no archive was written"
    with _open_file_at(dir_fd, name, member) as handle:
        before = os.fstat(handle.fileno())
        target = dst_dir / name
        try:
            source = sqlite3.connect(f"file:{quote(f'/proc/self/fd/{handle.fileno()}')}?mode=ro", uri=True)
            try:
                opened = str(source.execute("PRAGMA database_list").fetchone()[2])
                if not same(opened, before):
                    raise BackupError(replaced)
                dest = sqlite3.connect(target)
                try:
                    source.backup(dest)
                    verdict = _sqlite_integrity(dest)
                finally:
                    dest.close()
                if verdict != "ok":
                    raise BackupError(
                        f"plugin data: the copy of {member} fails SQLite's integrity check; no archive was written"
                    )
                if not same(opened, before):
                    raise BackupError(replaced)
            finally:
                source.close()
        except sqlite3.Error as exc:
            target.unlink(missing_ok=True)
            raise BackupError(
                f"plugin data: {member} is declared a SQLite database and cannot be copied as one ({exc})"
            ) from None
        except BackupError:
            target.unlink(missing_ok=True)
            raise
    after = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        target.unlink(missing_ok=True)
        raise BackupError(replaced)
    os.chmod(target, stat.S_IMODE(before.st_mode))
    members.append(member)


def _copy_plugin_tree(
    dir_fd: int,
    dst: Path,
    member_prefix: str,
    rel: str,
    patterns: Sequence[str],
    members: list[str],
    by_method: list[str],
) -> None:
    """Copy a plugin directory's tree, each declared database by its method and the rest as plain files.

    At the top of the directory (*rel* empty) core's own ``.tap-*`` scratch and staging are never taken,
    apart from the description file, which says what the directory is.
    """
    from tap_plugins.data_root import DESCRIPTION_FILENAME, RESERVED_PREFIX

    dst.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        names = sorted(os.listdir(dir_fd))
    except OSError as exc:
        raise BackupError(f"plugin data: {member_prefix} cannot be listed ({type(exc).__name__})") from None
    if not rel:
        names = [n for n in names if not n.startswith(RESERVED_PREFIX) or n == DESCRIPTION_FILENAME]
    kinds = {name: os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode for name in names}
    # Only a regular file the plugin writes can be a declared database: a directory a pattern matches is
    # walked, and core's own names at the top (the description file) are never the plugin's to declare.
    declared = {
        name
        for name in names
        if stat.S_ISREG(kinds[name])
        and not (not rel and name.startswith(RESERVED_PREFIX))
        and _matches(f"{rel}{name}", patterns)
    }
    for name in names:
        member = f"{member_prefix}/{name}"
        if name in declared:
            _sqlite_copy(dir_fd, name, dst, member, members)
            by_method.append(member)
            continue
        if any(name == f"{db}{suffix}" for db in declared for suffix in _SQLITE_COMPANIONS):
            continue  # the database's consistent copy already holds it
        kind = kinds[name]
        if stat.S_ISLNK(kind):
            raise Refused(f"plugin data: {member} is a link; the backup takes no link")
        if stat.S_ISDIR(kind):
            child = _open_dir_at(dir_fd, name, member)
            try:
                _copy_plugin_tree(child, dst / name, member, f"{rel}{name}/", patterns, members, by_method)
            finally:
                os.close(child)
        else:
            _copy_file_at(dir_fd, name, dst, member_prefix, members)


def copy_plugin_data(survey: PluginDataSurvey, dest: Path, mode: str) -> PluginDataCopy:
    """Copy every ``state`` directory the survey found into ``plugin-data/<slug>/state/``.

    Contents are not pattern-scanned; names are checked for the secret-store families, as the file
    store's are (owner ruling Q398d). In ``live`` mode each database the plugin declared is copied
    through its method and the rest of the directory as plain files while the instance serves (owner
    ruling Q398b), which the manifest records; in ``maintenance`` mode nothing writes, so every file is
    copied plain.

    TAP-IMPLEMENTS: req-tap-backup-plugin-data@563dc59a4eae/f64d72b9739d (derivation) —
        the one place a plugin's state directory becomes archive members.
    """
    members: list[str] = []
    plugins: dict[str, dict[str, Any]] = {}
    if survey.root is None or not survey.state:
        return PluginDataCopy(members=members, plugins=plugins)
    live = mode == "live"
    root_fd = _open_volume_root(survey.root)
    try:
        for directory in survey.state:
            where = f"{PLUGIN_DATA_DIR}/{directory.slug}"
            dir_fd = _open_dir_at(root_fd, directory.slug, where)
            try:
                if _description(dir_fd, directory.slug, where) != directory:
                    raise BackupError(
                        f"plugin data: {directory.slug}'s description file changed during create; no archive "
                        "was written"
                    )
                patterns = directory.consistent_copy["files"] if live and directory.consistent_copy else []
                by_method: list[str] = []
                _copy_plugin_tree(
                    dir_fd, dest / directory.slug / "state", f"{where}/state", "", patterns, members, by_method
                )
            finally:
                os.close(dir_fd)
            plugins[directory.slug] = {
                "consistent_copy": directory.consistent_copy["method"] if directory.consistent_copy else None,
                "copied_by_method": by_method,
                "plain_files_copied": "while serving" if live else "services stopped",
            }
    finally:
        os.close(root_fd)
    return PluginDataCopy(members=members, plugins=plugins)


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
    #: Every file entity's store object, version and digest, as the snapshot holds them (`req-tap-backup-file-store`).
    file_refs: list[dict[str, Any]] = field(default_factory=list)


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


def _read_facts(cur: Any, *, exclude_history: bool, exclude_transient: bool) -> tuple[dict[str, Any], list[str]]:
    """The facts an archive records about its database, read inside the caller's ``REPEATABLE READ`` transaction.

    The one read both roads take (`req-tap-backup-consistency`): ``create`` with the database reads it in the
    transaction whose snapshot ``pg_dump`` is handed, and ``--only files`` reads it in a transaction of its own
    with no dump. Returns the facts and the tables whose data the dump leaves out.
    """
    from psycopg import sql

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
    # The file store is optional per instance: without its table no file entity exists to resolve.
    cur.execute("SELECT to_regclass('public.tap_file') IS NOT NULL")
    file_refs: list[dict[str, Any]] = []
    if _row(cur)[0]:
        # Every row, tombstoned included: the dump holds them, so a restore needs their bytes.
        cur.execute("SELECT entity_id::text, file_version, sha256 FROM tap_file ORDER BY entity_id")
        file_refs = [
            {"entity_id": eid, "version": version, "sha256": digest} for eid, version, digest in cur.fetchall()
        ]
    facts = {
        "extensions": extensions,
        "migrations": migrations,
        "tables": tables,
        "keystones": keystones,
        "file_refs": file_refs,
    }
    return facts, excluded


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
            facts, excluded = _read_facts(cur, exclude_history=exclude_history, exclude_transient=exclude_transient)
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
        snapshot_at=_iso(snapshot_at),
        toc=toc,
        **facts,
    )


def read_database(url: str) -> DatabaseFacts:
    """``--only files``: the same facts, read in one ``REPEATABLE READ`` transaction with no dump.

    The file store needs the set of file entities to check its copy against (`req-tap-backup-file-store-1`),
    and the archive records the migration heads and keystones that set belongs to (`req-tap-backup-verify`).
    ``snapshot_at`` is the read's time; the manifest records it as ``facts_read_at``, never as ``db_snapshot_at``.
    No ``pg_dump`` client is needed, so none is asked for.
    """
    try:
        conn = _connect(url)
    except BackupError as exc:
        raise BackupError(
            f"{exc}. --only files reads the database once, to check the file store against the files it refers "
            "to; bring the database up, or pass --skip file-store to take the other file components without it"
        ) from None
    with conn:
        with conn.cursor() as cur:
            server_version, server_major = _server_version(cur)
            cur.execute("SELECT clock_timestamp()")
            (read_at,) = _row(cur)
            facts, _excluded = _read_facts(cur, exclude_history=False, exclude_transient=False)
        conn.rollback()
    return DatabaseFacts(
        server_version=server_version,
        server_major=server_major,
        client_version="",
        snapshot_at=_iso(read_at),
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


def contents(
    plan: Plan,
    members: Mapping[str, list[str]],
    none_exists: frozenset[str] = frozenset(),
    store: FileStoreCopy | None = None,
    plugin_data: PluginDataCopy | None = None,
    survey: PluginDataSurvey | None = None,
) -> dict[str, dict[str, Any]]:
    """One entry per component, each in exactly one of the four states (`req-tap-backup-manifest-3`).

    TAP-IMPLEMENTS: req-tap-backup-forensic-default@f25b85bfc9a4/441c91bc2680 (derivation) —
        every component's state, from the registry and the request.
    """
    out: dict[str, dict[str, Any]] = {}
    for name, phase in COMPONENTS.items():
        if name == FILE_STORE and store is not None and not store.none_exists:
            out[name] = {
                "state": "included",
                "members": store.members,
                "scanned": "names-only",
                "objects": store.objects,
                "referenced": store.referenced,
                "after_snapshot": store.after_snapshot,
            }
        elif name == PLUGIN_DATA and plugin_data is not None and plugin_data.members:
            out[name] = {
                "state": "included",
                "members": plugin_data.members,
                "scanned": "names-only",
                "plugins": plugin_data.plugins,
            }
        elif name == PLUGIN_DATA and plugin_data is not None:
            out[name] = {"state": "none-exists"}
        elif name == PLUGIN_CACHES and survey is not None and survey.caches:
            out[name] = {
                "state": "omitted",
                "by": "default",
                "note": "cache directories are left out by default: " + ", ".join(survey.caches),
            }
        elif name == PLUGIN_CACHES and survey is not None:
            out[name] = {"state": "none-exists"}
        elif name in members:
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
        elif name in none_exists:
            out[name] = {"state": "none-exists"}
        elif name in plan.skips:
            out[name] = {"state": "omitted", "by": "request", "note": f"--skip {name}"}
        elif name == "plugin-caches" and "plugin-data" in plan.skips:
            out[name] = {"state": "omitted", "by": "request", "note": "--skip plugin-data"}
        else:  # pragma: no cover — a component in the phase taken is always captured
            raise BackupError(f"component {name!r} was neither captured nor declared left out")
    return out


def build_manifest(
    *,
    plan: Plan,
    source: Source,
    facts: DatabaseFacts | None,
    files: FilesCapture | None,
    members: Mapping[str, list[str]],
    started_at: str,
    store: FileStoreCopy | None = None,
    plugin_data: PluginDataCopy | None = None,
    survey: PluginDataSurvey | None = None,
    services_stopped_at: str | None,
    environ: Mapping[str, str],
    argv: Sequence[str],
) -> dict[str, Any]:
    """MANIFEST.json: acquisition, instance and contents. Facts that cannot be read are null, and
    ``instance.unknown`` says why for each.

    TAP-IMPLEMENTS: req-tap-backup-manifest@be664d6f0b95/4d411ce347df (derivation) —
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
    unknown["plugins"] = "the plugin inventory arrives in a later phase-2 PR of the Build Order"
    files_read = plan.only == FILES_PHASE and facts is not None
    if facts is None:
        for name in ("postgres", "extensions", "migrations", "tables", "keystones"):
            unknown[name] = "--only files with --skip file-store: the database was not read"
    consistency = {
        DB_PHASE: "the database is one MVCC snapshot; this archive holds no file components",
        FILES_PHASE: "this archive holds no database; each file component was read once, at capture time",
    }.get(plan.only, "the database is one MVCC snapshot; file components were captured after it")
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
            "db_snapshot_at": facts.snapshot_at if facts and not files_read else None,
            "facts_read_at": facts.snapshot_at if facts and files_read else None,
            "finished_at": now(),
            "command_line": list(argv),
            "consistency": consistency,
            "leak_gate": (
                "every member but the database dump and SHA256SUMS (the other members' hashes)"
                + (
                    ", and but the file store's objects, whose names alone were checked (scanned: names-only),"
                    if store is not None and not store.none_exists
                    else ""
                )
                + " passed the repository's credential-pattern scanner, the secret-store file-name check and the "
                "envelope-shape check; the scanner knows credential shapes, not every secret"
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
            "postgres": (
                {"server": facts.server_version, "pg_dump": None if files_read else facts.client_version}
                if facts
                else None
            ),
            "extensions": facts.extensions if facts else None,
            "migrations": facts.migrations if facts else None,
            "tables": facts.tables if facts else None,
            "plugins": None,
            "keystones": facts.keystones if facts else None,
            "installation": files.installation if files else None,
            "secrets": files.secrets if files else None,
            "unknown": unknown,
        },
        "contents": contents(
            plan,
            members,
            (files.none_exists if files else frozenset()) | ({FILE_STORE} if store and store.none_exists else set()),
            store,
            plugin_data,
            survey,
        ),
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

    TAP-IMPLEMENTS: req-tap-backup-output@bc586e65972a/9f5ad4bac9b5 (derivation) —
        staging inside the output directory, packing and publishing, and the clean-up on failure.
    """
    started_at = now()
    services_stopped_at = check_maintenance(plan, environ)
    check_environment(environ)
    source = resolve_source(environ)
    env_text = environment_member(environ)
    leak_check(ENV_FILE, env_text)
    # Each profile is read once: the bytes scanned are the bytes archived, whatever edits the file later.
    profiles = [(member, path.read_bytes()) for member, path in boot_profiles(source.profile_id)]
    for member, body in profiles:
        leak_gate("boot-profile", member, body)
    files = capture_files(plan, environ, source) if plan.only == FILES_PHASE else None
    # Before the output directory is touched: a live-mode refusal leaves nothing behind.
    survey = (
        survey_plugin_data(plugin_data_root.resolve(environ), plan.mode)
        if plan.only == FILES_PHASE and PLUGIN_DATA not in plan.skips
        else None
    )

    stamp = _stamp()
    with output_lock(plan.output):
        return _create_locked(
            plan,
            environ,
            argv,
            source,
            env_text,
            profiles,
            files,
            survey,
            started_at,
            stamp,
            services_stopped_at,
            fail_at,
            print_,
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
    files: FilesCapture | None,
    survey: PluginDataSurvey | None,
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
        facts = None
        if plan.only == FILES_PHASE and FILE_STORE not in plan.skips:
            # One read, no dump: the file store is checked against the files the database refers to.
            facts = read_database(source.url)
        if plan.only == DB_PHASE:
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
            leak_gate("db", TOC, facts.toc.encode("utf-8"))
            _write_private(out.staging / TOC, facts.toc.encode("utf-8"))
            names += [DUMP, TOC]
            members["db"] = [DUMP, TOC]
            if not plan.exclude_history:
                members["db-history-data"] = [DUMP]
            if not plan.exclude_transient:
                members["db-transient-data"] = [DUMP]
        store = None
        if plan.only == FILES_PHASE and FILE_STORE not in plan.skips:
            # After the database read, so every object it refers to is already in the store.
            assert facts is not None  # nosec B101 — read just above under the same condition
            store = copy_file_store(files_root.resolve(environ), out.staging / FILES_DIR, facts.file_refs)
            names += store.members
        plugin_data = None
        if survey is not None:
            plugin_data = copy_plugin_data(survey, out.staging / PLUGIN_DATA_DIR, plan.mode)
            names += plugin_data.members
        for component, member, body in files.members if files else []:
            _write_private(out.staging / member, body)
            names.append(member)
            members.setdefault(component, []).append(member)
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
            files=files,
            members=members,
            started_at=started_at,
            services_stopped_at=services_stopped_at,
            environ=environ,
            argv=argv,
            store=store,
            plugin_data=plugin_data,
            survey=survey,
        )
        validate_manifest(manifest)
        manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        leak_gate("manifest", MANIFEST, manifest_bytes)
        _write_private(out.staging / MANIFEST, manifest_bytes)
        names.append(MANIFEST)
        refuse_role_passwords(out.staging, names, files.role_passwords if files else ())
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
    "installation": (IDENTITY_MEMBER,),
    "secrets-inventory": (SECRETS_INVENTORY,),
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
