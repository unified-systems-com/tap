"""The initializer: one installation's identity, minted once and kept (req-tap-bake-initializer).

The boot record declares the installation's identity (``identity``: ``tap/installation_identity.py``,
req-tap-bake-identity-declared, tap#1731). Whenever it declares anything other than
``"environment"``, whatever the image, ``docker/entrypoint.sh`` runs this module before pre-boot,
against the installation volume ``TAP_INSTALLATION_DIR``. It mints the database role passwords once,
mints the secret key once only when the record declares ``secret_key: mint`` (a pointer's key is never
on the volume), takes the grid id the record declares (minting one for ``"mint"``), keeps them in the
installation's state store, and hands them to the rest of the start. Like pre-boot it is
settings-free: it runs before Django reads a single setting, because the settings it would read are
what it produces.

**A grid id is adopted, never overwritten** (req-tap-bake-identity-declared-3). A named grid id (or
the environment's, under ``"environment"``) is taken only by an empty installation, or by one whose
installation volume and database already carry that same id. Anything else is refused, naming both
ids. The database carries its grid id in the stamp activation leaves on it; a stamp written before
the grid id was part of it ties the database to the volume through the activation id, and is
rewritten with the grid id on the next start.

This is the first slice (tap#1328). It has no seed, so the only roads are:

- an empty database and no identity: activate, then Finish (the full initialization);
- an active identity: Finish only (a restart, or a replacement container);
- a TAP database with no identity: refused, because adopting one is not built yet;
- a pending identity: re-apply the stored values, never mint again;
- anything else: refuse, writing nothing.

Activation mints first and writes second (`req-tap-bake-activate`): every value is minted and
stored as ``pending`` before anything changes, applied idempotently from the stored value, then
marked ``active``. An interruption between any two writes therefore never mints a second value.

The whole run holds a session advisory lock on the cluster's maintenance database, keyed on the
installation's database, so a second start waits instead of racing (`req-tap-bake-initializer-1`).

CLI:

- ``python -m tap.initialize run``: classify, activate if needed, write the hand-off env file.
  Prints ``activated``, ``finish`` or ``skipped`` on stdout for the entrypoint.
- ``python -m tap.initialize locked -- <command>``: run one start-up step (the entrypoint's schema
  steps) under the installation lock.
- ``python -m tap.initialize finish``: under the same lock, run boot, record Finish, and on the
  first activation only print a one-time admin enrolment link.

Spec: specs/spec-tap-baked-instance.md (`req-tap-bake-initializer`, `req-tap-bake-activate`,
`req-tap-bake-installation-identity`).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import shlex
import subprocess  # nosec B404 — fixed argv: this interpreter running manage.py, never a shell
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, quote, unquote, urlsplit, urlunsplit

import psycopg
from psycopg import sql

from tap import installation_identity, minted_generators, minted_secrets
from tap.logging import abort, configure_script_logging

logger = logging.getLogger("tap.initialize")

STATE_SCHEMA = installation_identity.STATE_SCHEMA
IDENTITY_FILE = installation_identity.IDENTITY_FILE
HANDOFF_PATH = Path("/run/tap/installation.env")
MAINTENANCE_DB = "postgres"

# Statuses of the identity record.
PENDING = "pending"
ACTIVE = "active"

# Roads (`req-tap-bake-initializer`'s classification table, the rows this slice has).
ROAD_ACTIVATE = "activate"
ROAD_RESUME = "resume"
ROAD_FINISH = "finish"


class InitializeError(RuntimeError):
    """The initializer refuses: the stores disagree, or hold something it does not recognise."""


# =============================================================================
# The installation's state store
# =============================================================================


@dataclass(frozen=True)
class StateStore:
    """The installation's private directory: a volume of the stack, never the image's layer."""

    root: Path

    @property
    def identity_path(self) -> Path:
        return self.root / IDENTITY_FILE

    def read(self) -> dict[str, Any] | None:
        path = self.identity_path
        if not path.exists():
            return None
        record: dict[str, Any] = json.loads(path.read_text())
        if record.get("schema") != STATE_SCHEMA:
            raise InitializeError(f"{path}: schema {record.get('schema')!r}, expected {STATE_SCHEMA!r}")
        return record

    def write(self, record: dict[str, Any]) -> None:
        """Replace the record atomically, readable by this user only."""
        tmp = self.root / f".{IDENTITY_FILE}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(record, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.identity_path)
        # The rename is only durable once the directory is: the database re-key that follows must
        # never outlive the record of the password it set.
        dir_fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def mint_identity() -> dict[str, Any]:
    """Every value activation needs, minted at once from a CSPRNG (`req-tap-bake-installation-identity`).

    TAP-IMPLEMENTS: req-tap-bake-installation-identity@29f4d4d612d8/d6493e142d3a (derivation) — the one place an
        installation's secrets and grid id are minted.
    """
    return {
        "schema": STATE_SCHEMA,
        "status": PENDING,
        "activation_id": str(uuid.uuid7()),
        "grid_id": str(uuid.uuid7()),
        "secret_key": secrets.token_urlsafe(64),
        "owner_password": secrets.token_urlsafe(32),
        "search_password": secrets.token_urlsafe(32),
        "progress": {"activate": "started"},
        "first_login": "pending",
    }


# =============================================================================
# The database: connection, lock and classification
# =============================================================================


@dataclass(frozen=True)
class Target:
    """The installation's database, parsed from the deploy config's bootstrap ``DATABASE_URL``."""

    url: str

    @property
    def parts(self) -> SplitResult:
        return urlsplit(self.url)

    @property
    def dbname(self) -> str:
        return self.parts.path.lstrip("/")

    @property
    def user(self) -> str:
        return unquote(self.parts.username or "")

    @property
    def bootstrap_password(self) -> str:
        return unquote(self.parts.password or "")

    def with_password(self, password: str, dbname: str | None = None) -> str:
        p = self.parts
        host = p.hostname or ""
        netloc = f"{quote(self.user, safe='')}:{quote(password, safe='')}@{host}"
        if p.port:
            netloc += f":{p.port}"
        return urlunsplit((p.scheme, netloc, "/" + (dbname or self.dbname), p.query, p.fragment))


def connect(
    target: Target, passwords: list[str], dbname: str | None = None, *, wait: float = 60.0
) -> psycopg.Connection:
    """Connect with the first password that works, waiting for the server to come up.

    An activated installation's owner password is the stored one; until activation has re-keyed
    the role it is the deploy config's bootstrap password. Trying the stored value first means a
    restart after an interrupted re-key still gets in (`req-tap-bake-activate-5`).
    """
    deadline = time.monotonic() + wait
    last: Exception | None = None
    while True:
        for password in dict.fromkeys(p for p in passwords if p):
            try:
                return psycopg.connect(target.with_password(password, dbname), autocommit=True, connect_timeout=5)
            except psycopg.OperationalError as exc:
                last = exc
                if "password authentication failed" in str(exc):
                    continue
        if time.monotonic() > deadline:
            raise InitializeError(f"cannot connect to the installation's database server: {last}")
        time.sleep(1)


@contextmanager
def installation_lock(conn: psycopg.Connection, dbname: str) -> Iterator[None]:
    """A session advisory lock in the maintenance database, keyed on the installation's database.

    Held on a connection to ``postgres``, not to the installation's own database, so it survives
    that database being dropped and recreated (`req-tap-bake-initializer`).
    """
    key = f"tap-initializer:{dbname}"
    logger.info("[i1a0] initializer: waiting for the installation lock (%s)", key)
    conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [key])
    logger.info("[i1a1] initializer: holding the installation lock")
    try:
        yield
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


STAMP_PREFIX = "tap-installation:"
STAMP_GRID = " grid:"


def make_stamp(activation_id: str, grid_id: str) -> str:
    """The database comment naming the activation that made it and the grid id it carries."""
    return f"{STAMP_PREFIX}{activation_id}{STAMP_GRID}{grid_id}"


def parse_stamp(stamp: str) -> tuple[str, str]:
    """``(the activation part, the grid id)`` of an installation stamp; ``("", "")`` for any other comment.

    The activation part is ``tap-installation:<activation id>``; the grid id is empty for a stamp
    written before it was part of the stamp.
    """
    if not stamp.startswith(STAMP_PREFIX):
        return "", ""
    activation, _, grid = stamp.partition(STAMP_GRID)
    return activation, grid


def database_contents(conn: psycopg.Connection) -> tuple[int, bool, str]:
    """(relations outside the system schemas, whether TAP's own schema is there, the installation stamp).

    TAP's schema is recognised by its entity table, not by Django's migration table, which any Django
    database has. The stamp is the comment activation leaves on the database, naming the activation
    that made it; it is how a database and an installation volume are known to belong together.
    """
    row = conn.execute(
        """
        SELECT count(*),
               coalesce(bool_or(c.relname = 'tap_entity' AND n.nspname = 'public'), false),
               coalesce((SELECT shobj_description(d.oid, 'pg_database')
                         FROM pg_database d WHERE d.datname = current_database()), '')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
          AND n.nspname NOT LIKE 'pg_temp_%' AND n.nspname NOT LIKE 'pg_toast_temp_%'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
        """
    ).fetchone()
    if row is None:  # an aggregate always returns a row; this is the type checker's case
        raise InitializeError("the catalogue query returned no row")
    return int(row[0]), bool(row[1]), str(row[2])


def classify(identity: dict[str, Any] | None, relations: int, has_tap_schema: bool, stamp: str = "") -> str:
    """The one road for what the stores hold, or a refusal naming what was found (`-initializer-7`)."""
    stamp, _ = parse_stamp(stamp)  # a comment someone else wrote is not an installation stamp
    ours = STAMP_PREFIX + identity["activation_id"] if identity else ""
    if identity is None:
        if stamp:
            raise InitializeError(
                f"the database is stamped by another installation ({stamp}) but there is no identity here: "
                "its installation volume is missing or not mounted; refusing to initialize over it"
            )
        if relations == 0:
            return ROAD_ACTIVATE
        if has_tap_schema:
            raise InitializeError(
                "the database holds a TAP schema but there is no identity and no stamp: it was made without "
                "the initializer, or only partly. Adopting such a database is not built; refusing rather than "
                "leave it on the deploy config's bootstrap password"
            )
        raise InitializeError(
            f"the installation's database holds {relations} relation(s) but no TAP schema and there is no "
            "identity: refusing to initialize over it"
        )
    if stamp and stamp != ours:
        raise InitializeError(
            f"this installation volume belongs to activation {identity['activation_id']} but the database is "
            f"stamped {stamp}: the volume and the database are from different installations"
        )
    if identity["status"] == PENDING:
        # A pending activation was minted over an empty database. Until its stamp lands the database
        # may hold nothing, or a stamp of its own; anything else is not this installation's to claim.
        if relations and stamp != ours:
            raise InitializeError(
                "a pending activation found a database with relations and no stamp of its own: refusing to "
                "claim and re-key it"
            )
        return ROAD_RESUME
    if identity["status"] != ACTIVE:
        raise InitializeError(f"identity status {identity['status']!r} is not one this initializer knows")
    finished = identity["progress"].get("finish") == "done"
    if relations and stamp != ours:
        raise InitializeError("the database holds relations but no stamp from this installation")
    # Under this installation's own stamp and before Finish has completed once, the database is being
    # built: by a concurrent start, or one that was interrupted. It may be empty (activation creates no
    # tables) or hold only what the schema steps made so far (the cache table comes before migrate).
    if not finished:
        if stamp != ours:
            # Activation stamps the database before it marks the volume active, so an empty database
            # with no stamp is not the one this volume was tied to (PR 1751 review, Codex 1).
            raise InitializeError(
                "the installation's identity is active but its database carries no stamp from this "
                "installation: the stores disagree. If the database was deliberately reset, remove the "
                "installation volume too and start again"
            )
        return ROAD_FINISH
    if relations == 0:
        raise InitializeError(
            "the installation's identity is active but its database is empty: the stores disagree. "
            "If the database was deliberately reset, remove the installation volume too and start again"
        )
    if not has_tap_schema:
        raise InitializeError(
            f"the database holds {relations} relation(s) that are not TAP's: refusing to boot over them"
        )
    return ROAD_FINISH


def check_grid_id(declared: str | None, identity: dict[str, Any] | None, stamp: str) -> None:
    """Refuse a grid id the installation does not already carry, naming both ids (`-identity-declared-3`).

    ``declared`` is the record's named grid id (or the environment's), or None for ``mint``. An empty
    installation (no identity, no stamp) adopts it. Otherwise the volume's grid id and the database's
    must both equal it; under ``mint`` they must equal each other.

    TAP-IMPLEMENTS: req-tap-bake-identity-declared@16cb1e0b7487/ade66fa8f3d1 (enforcement) — the one place a grid id is
        adopted; settings (``installation_identity.settings_identity``) refuses the same volume mismatch for
        a process that never runs the initializer.
    """
    _, stamped = parse_stamp(stamp)
    kept = str(identity["grid_id"]) if identity else ""
    if declared is not None and kept and kept != declared:
        raise InitializeError(
            f"the boot record declares grid id {declared}, but this installation volume carries grid id {_logged_id(kept)}: "
            "refusing to start. A grid id is shared only on purpose: declare the volume's id, or start against an "
            "empty installation"
        )
    if declared is not None and stamped and stamped != declared:
        raise InitializeError(
            f"the boot record declares grid id {declared}, but the database carries grid id {_logged_id(stamped)}: refusing "
            "to start. A grid id is shared only on purpose: declare the database's id, or start against an empty "
            "installation"
        )
    if kept and stamped and kept != stamped:
        raise InitializeError(
            f"this installation volume carries grid id {_logged_id(kept)}, but the database carries grid id {_logged_id(stamped)}: "
            "the volume and the database are from different grids"
        )


# =============================================================================
# Activation and the hand-off
# =============================================================================


def apply_owner_password(conn: psycopg.Connection, user: str, password: str) -> None:
    """Set the owning role's password to the stored value; setting it again changes nothing."""
    # ALTER ROLE takes no bind parameters, so the statement is composed, not concatenated: psycopg's
    # sql.Identifier quotes the role name and sql.Literal quotes the password, both server-side safe.
    statement = sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(user), sql.Literal(password))
    conn.execute(statement)  # nosemgrep — psycopg.sql composition above, no string concatenation


def apply_stamp(conn: psycopg.Connection, dbname: str, activation_id: str, grid_id: str) -> None:
    """Mark the database as this installation's, with its grid id; writing the same stamp again changes nothing."""
    statement = sql.SQL("COMMENT ON DATABASE {} IS {}").format(
        sql.Identifier(dbname), sql.Literal(make_stamp(activation_id, grid_id))
    )
    conn.execute(statement)  # nosemgrep — psycopg.sql composition, no string concatenation


def handoff_env(target: Target, identity: dict[str, Any]) -> dict[str, str]:
    """What the rest of the start reads: the identity, never a deploy-config default.

    The secret key is not handed on: settings reads it from where the record declares it (the
    installation volume for ``mint``, the secret store for a pointer, the environment), in every
    process, a ``docker exec`` beside the server included (``tap.installation_identity``).
    """
    return {
        "DATABASE_URL": target.with_password(identity["owner_password"]),
        "TAP_SEARCH_READONLY_PASSWORD": identity["search_password"],
        "TAP_GRID_ID": identity["grid_id"],
        "TAP_INSTALLATION_ACTIVATION_ID": identity["activation_id"],
    }


def write_handoff(env: dict[str, str], path: Path) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        for key, value in env.items():
            fh.write(f"{key}={shlex.quote(value)}\n")


def run(
    store: StateStore,
    target: Target,
    *,
    declared_grid_id: str | None,
    mint_secret_key: bool,
    handoff: Path = HANDOFF_PATH,
    minter: Callable[[], dict[str, Any]] = mint_identity,
    mint: tuple[minted_secrets.MintEntry, ...] = (),
) -> str:
    """Classify the stores, activate if needed, and write the hand-off; return the road taken.

    ``declared_grid_id`` is the grid id the record declares (named, or the environment's), or None
    for ``mint``: it is checked against both stores before anything is written.

    ``mint`` is the record's ``secrets`` entries that declare ``source: mint``
    (req-tap-bake-minted-secrets): each is made if absent and otherwise left exactly as it is, under
    the same lock, after the identity is stored. A stored one that is damaged stops the start.

    ``mint_secret_key`` is True only when the record declares ``secret_key: mint``. For a pointer or
    ``environment`` no key is minted or kept: the volume never holds a key settings does not read
    (req-tap-bake-identity-declared-2). A key minted earlier, before the record moved to a pointer, is
    left in place and unused. A record that moves to ``mint`` on a volume holding no key mints one once
    and keeps it.

    TAP-IMPLEMENTS: req-tap-bake-initializer@f87fd8c8b149/263df7b752b8 (derivation) — the one place an installation
        is classified and its road chosen, under the installation lock.
    TAP-IMPLEMENTS: req-tap-bake-activate@5f5b81ffc73a/263df7b752b8 (enforcement) — values are stored pending
        before any is applied, applied from the stored values, and never minted twice.
    """
    _first_admin_link_mode()  # refuse an undeclared first-admin road before anything is minted
    identity = store.read()
    stored = identity["owner_password"] if identity else ""
    maint = connect(target, [stored, target.bootstrap_password], MAINTENANCE_DB)
    with maint, installation_lock(maint, target.dbname):
        identity = store.read()  # another start may have activated while this one waited
        # Before anything is minted, stored or re-keyed: a damaged minted secret stops the start here.
        minted_generators.check_stored(store.root, mint)
        stored = identity["owner_password"] if identity else ""
        with connect(target, [stored, target.bootstrap_password]) as conn:
            relations, has_tap_schema, stamp = database_contents(conn)
            road = classify(identity, relations, has_tap_schema, stamp)
            check_grid_id(declared_grid_id, identity, stamp)
            logger.info("[i1a2] initializer: road %s", road)
            if road == ROAD_ACTIVATE:
                identity = minter()
                if declared_grid_id is not None:
                    identity["grid_id"] = declared_grid_id  # adopted, not minted
                if not mint_secret_key:
                    del identity["secret_key"]  # it lives where the record points, never on this volume
                store.write(identity)  # pending: from here the store is the source of truth
            if identity is None:  # classify returns resume or finish only with an identity present
                raise InitializeError("no identity to apply")
            if mint_secret_key and not identity.get("secret_key"):
                # The record moved to `mint` on a volume activated without a key: minted once, then kept.
                identity = {**identity, "secret_key": minter()["secret_key"]}
                store.write(identity)
                logger.info("[i1b3] initializer: the record declares secret_key mint; minted one and kept it")
            elif not mint_secret_key and identity.get("secret_key"):
                logger.info(
                    "[i1b4] initializer: the record no longer declares secret_key mint; the key minted earlier "
                    "stays in the installation volume, unused"
                )
            if road in (ROAD_ACTIVATE, ROAD_RESUME):
                apply_owner_password(conn, target.user, identity["owner_password"])
                apply_stamp(conn, target.dbname, identity["activation_id"], identity["grid_id"])
                identity = {**identity, "status": ACTIVE, "progress": {**identity["progress"], "activate": "done"}}
                store.write(identity)
                logger.info(
                    "[i1a4] initializer: activated installation (grid id %s, activation %s)",
                    _logged_id(identity["grid_id"]),
                    _logged_id(identity["activation_id"]),
                )
            elif parse_stamp(stamp) == (f"{STAMP_PREFIX}{identity['activation_id']}", ""):
                # A stamp from before the grid id was part of it, naming THIS volume's activation: that
                # activation id already ties the database to the volume, so it carries the volume's grid
                # id; say so in the stamp. Only that: an unstamped database, or one stamped by another
                # activation, is never stamped here (PR 1751 review, Codex 1).
                apply_stamp(conn, target.dbname, identity["activation_id"], identity["grid_id"])
            logger.info(
                "[i1b2] initializer: grid id %s (%s)",
                _logged_id(identity["grid_id"]),
                "the record declares mint: minted once, kept" if declared_grid_id is None else "named by the record",
            )
        for entry, outcome in minted_generators.ensure(store.root, mint):
            logger.info(
                "[i1c1] initializer: minted entry %s (kind %s): %s",
                entry.qualified,
                entry.kind,
                "minted once, kept in the installation volume"
                if outcome == minted_secrets.MINTED
                else "found in the installation volume, left as it is",
            )
        write_handoff(handoff_env(target, identity), handoff)
    return "activated" if road in (ROAD_ACTIVATE, ROAD_RESUME) else ROAD_FINISH


def _logged_id(value: object) -> str:
    """An id read from the installation volume, as logged (``installation_identity.shown_id``, S5145)."""
    return installation_identity.shown_id(value)


_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}$")
_BASE_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$")


def _run_child(argv: list[str]) -> int:
    """Run a start-up step as a child, its output going straight to the container log.

    The argv comes from this module (``manage.py`` under this interpreter) or from the entrypoint's
    own fixed lines through ``locked``; it is never a shell string.
    """
    return subprocess.run(argv, cwd="/app", check=False, shell=False).returncode  # nosec B603  # nosemgrep


def locked(
    store: StateStore, target: Target, argv: list[str], *, runner: Callable[[list[str]], int] = _run_child
) -> int:
    """Run one start-up step under the installation lock, so a second start waits for it.

    The entrypoint wraps its schema steps (``createcachetable``, ``migrate``) in this, because the
    initializer is the only thing that may change the installation's schema, one start at a time.
    """
    if not argv:
        raise InitializeError("locked needs a command")
    identity = store.read()
    if identity is None or identity["status"] != ACTIVE:
        raise InitializeError("a locked step needs an activated installation")
    maint = connect(target, [identity["owner_password"]], MAINTENANCE_DB)
    with maint, installation_lock(maint, target.dbname):
        return runner(argv)


def _owner_named() -> bool:
    """True only for an owner a sign-in can match: a JSON object with a numeric `user_id`.

    That is the shape `scripts/codespace-env` writes for a resolved owner. Anything else, empty,
    `{}`, `null`, or a malformed value, names nobody; under `TAP_FIRST_ADMIN_LINK=owner` that refuses
    the start (req-tap-bake-initializer-10).
    """
    raw = os.environ.get("TAP_AUTH_INSTANCE_OWNER") or ""
    try:
        owner = json.loads(raw)
    except ValueError:
        return False
    return isinstance(owner, dict) and bool(re.fullmatch(r"[0-9]+", str(owner.get("user_id") or "")))


#: How the first admin is produced (req-tap-bake-initializer-10). Declared by every host that runs the
#: initializer, with no default: `print` prints a one-time enrolment link at first activation, `owner`
#: makes the named instance owner (`TAP_AUTH_INSTANCE_OWNER`) the first admin and refuses when it names
#: nobody, and `none` issues nothing: the deployment supplies the first admin itself. On the AWS box that
#: is the identity provider (`initial_admins`, or a `group_roles` mapping to `tap_admin`), with break-glass
#: `manage.py enroll_admin --if-admin-exists add --print-token` in a native Session Manager shell
#: (req-tap-aws-first-admin).
FIRST_ADMIN_LINK_CHOICES = ("print", "owner", "none")


def _first_admin_link_mode() -> str:
    """The declared `TAP_FIRST_ADMIN_LINK`, or a loud refusal naming the choices."""
    mode = (os.environ.get("TAP_FIRST_ADMIN_LINK") or "").strip()
    if mode not in FIRST_ADMIN_LINK_CHOICES:
        shown = repr(mode) if mode else "unset"
        raise InitializeError(
            f"TAP_FIRST_ADMIN_LINK is {shown}; declare one of {', '.join(FIRST_ADMIN_LINK_CHOICES)}: "
            "print (print a one-time enrolment link at first start), owner (the named instance owner is the "
            "first admin), none (issue no link; the deployment mints it)"
        )
    return mode


def finish(store: StateStore, target: Target, *, runner: Callable[[list[str]], int] = _run_child) -> None:
    """Finish under the installation lock: boot, then the first admin link once.

    Everything that reads or writes the installation's state after activation happens here, inside
    the same lock as activation, so two starts never boot together, never both see the first login
    as pending, and never overwrite each other's progress. A failed boot is fatal: the installation
    is not served half-initialized, and the next start runs Finish again (boot is idempotent).
    """
    identity = store.read()
    if identity is None or identity["status"] != ACTIVE:
        raise InitializeError("Finish needs an activated installation")
    link_mode = _first_admin_link_mode()  # before boot, so a missing declaration costs nothing
    email = os.environ.get("TAP_ADMIN_EMAIL") or "admin@localhost"
    base_url = os.environ.get("TAP_BASE_URL") or "http://localhost:8000"
    if not _EMAIL_RE.match(email) or not _BASE_URL_RE.match(base_url):
        raise InitializeError("TAP_ADMIN_EMAIL or TAP_BASE_URL is not a plain address")
    maint = connect(target, [identity["owner_password"]], MAINTENANCE_DB)
    with maint, installation_lock(maint, target.dbname):
        identity = store.read()
        if identity is None:
            raise InitializeError("the identity disappeared while waiting for the lock")
        logger.info("[i1a5] initializer: Finish — running boot")
        if runner([sys.executable, "manage.py", "boot"]) != 0:
            raise InitializeError("manage.py boot failed; refusing to serve a half-initialized installation")
        identity = {**identity, "progress": {**identity["progress"], "finish": "done"}}
        store.write(identity)
        if identity.get("first_login") == "issued":
            return
        if identity.get("first_login") == "issuing":
            # A start died while issuing the link. It may or may not have printed one; at most one is
            # ever issued automatically, so the operator mints the next by hand.
            logger.warning(
                "[i1a8] initializer: a first admin link may already have been issued by an interrupted start; "
                "if you have none, run: manage.py enroll_admin --email <you> --if-admin-exists refuse --print-token"
            )
            return
        if link_mode == "none":
            # The deployment supplies the first admin itself (on the AWS box, the identity provider; break-glass
            # is `enroll_admin --if-admin-exists add --print-token`), so a link on stdout would be a bearer
            # credential copied into every log destination (req-tap-aws-first-admin).
            if identity.get("first_login") != "none":
                store.write({**identity, "first_login": "none"})
                logger.info(
                    "[i1b0] initializer: TAP_FIRST_ADMIN_LINK=none; no enrolment link issued "
                    "(mint one with manage.py enroll_admin --if-admin-exists refuse)"
                )
            return
        if link_mode == "owner":
            # A named instance owner (a Codespace's opener, req-tap-serving-codespace-7) is the first
            # admin, granted on their first sign-in. Declared, so an owner that names nobody is refused
            # rather than quietly replaced by a link nobody asked for — on every start, not only the
            # first, because the owner is re-read from the environment each time.
            if not _owner_named():
                raise InitializeError(
                    "TAP_FIRST_ADMIN_LINK=owner, but TAP_AUTH_INSTANCE_OWNER names nobody; "
                    "resolve the owner, or declare TAP_FIRST_ADMIN_LINK=print to issue a link instead"
                )
            if identity.get("first_login") != "owner":
                store.write({**identity, "first_login": "owner"})
                logger.info("[i1a9] initializer: the instance owner is the first admin; no enrolment link issued")
            return
        if identity.get("first_login") in ("owner", "none"):
            # The first admin was already settled under another declaration. Switching to `print` later
            # does not mint a link on a restart: at most one link is ever issued automatically, and only at
            # first activation. The operator mints one by hand if it is wanted.
            logger.warning(
                "[i1b1] initializer: TAP_FIRST_ADMIN_LINK=print, but the first admin was settled as %r; "
                "no link issued (mint one with manage.py enroll_admin --email <you> --if-admin-exists add --print-token)",
                identity["first_login"],
            )
            return
        # Recorded before the link is minted, so a crash in between can never issue a second one.
        identity = {**identity, "first_login": "issuing"}
        store.write(identity)
        argv = [
            sys.executable,
            "manage.py",
            "enroll_admin",
            "--email",
            email,
            "--if-admin-exists",
            "refuse",
            "--base-url",
            base_url,
            "--print-token",
        ]
        if runner(argv) == 0:
            store.write({**identity, "first_login": "issued"})
            logger.info("[i1a6] initializer: open the link above within an hour to enroll the first admin's passkey")
        else:
            # Left as `issuing`: a failed enroll_admin may already have printed a link, and at most
            # one is ever issued automatically.
            logger.warning(
                "[i1a7] initializer: could not mint the first admin link; run manage.py enroll_admin by hand"
            )




def _store_from_env() -> StateStore:
    root = os.environ.get("TAP_INSTALLATION_DIR", "")
    if not minted_secrets.is_installation_dir(root):
        raise InitializeError(f"TAP_INSTALLATION_DIR {root!r} is not an absolute path")
    path = Path(root)
    if not path.is_dir() or not os.access(path, os.W_OK):
        raise InitializeError(f"{path} is not a writable directory: mount the installation volume there")
    return StateStore(path)


def main(argv: list[str] | None = None) -> int:
    configure_script_logging()
    parser = argparse.ArgumentParser(prog="tap.initialize", description="Initialize this installation once.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="classify, activate if needed, write the hand-off env file")
    sub.add_parser("finish", help="under the installation lock: boot, then the first admin link once")
    lk = sub.add_parser("locked", help="run one start-up step under the installation lock")
    lk.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        store = _store_from_env()
        target = Target(os.environ.get("DATABASE_URL", ""))
        if args.command == "run":
            profile_id = os.environ.get("TAP_BOOT_PROFILE", "").strip()
            record = installation_identity.read_record(profile_id)
            declaration = installation_identity.parse_declaration(record, profile_id)
            if not declaration.needs_initializer:
                raise InitializeError(
                    f"boot record {declaration.profile_id!r} declares grid_id and secret_key both \"environment\": "
                    "there is nothing for the initializer to keep"
                )
            print(
                run(
                    store,
                    target,
                    declared_grid_id=installation_identity.declared_grid_id(declaration, os.environ),
                    mint_secret_key=declaration.key_source == installation_identity.MINT,
                    mint=minted_secrets.mint_entries(record),
                )
            )
        elif args.command == "locked":
            command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            return locked(store, target, command)
        else:
            finish(store, target)
        return 0
    except (
        InitializeError,
        installation_identity.IdentityError,
        minted_secrets.MintedSecretError,
        OSError,
        ValueError,
        psycopg.Error,
    ) as exc:
        abort(logger, "initialize", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
