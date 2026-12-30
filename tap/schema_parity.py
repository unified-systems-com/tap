"""Prove a model-built database equals a migrated one (req-boot-schema-from-models-5, tap#1258), and a
shallow-reload migrated one equals a stock-migrated one (req-boot-shallow-reload-5, tap#1275).

TAP-IMPLEMENTS: req-boot-schema-from-models@caf1aaca1278/fc4c672643ed (enforcement) — the CI
    check, on every from-zero trigger and every release, that the real migrations still run from
    zero and still produce exactly the schema the models build.

CI, dev stacks and test databases build their schema from the models (``manage.py
migrate_from_models``) and no longer replay the migrations. Two things could then rot unseen:
a migration that no longer applies from zero, and a migration history whose end state has drifted
from the models (a hand-edited migration, a ``RunPython`` that seeds rows, SQL a model cannot
describe). And ``manage.py migrate`` re-renders less than Django would (``tap_boot.shallow_reload``),
which must not change what it builds. This replays three roads into three scratch databases (a
migrate with Django's own reload, a migrate with the shallow reload, a build from the models) and
compares the first with each of the others:

* the schema, as ``pg_dump --schema-only`` text, one statement per entry, order-insensitive, with
  column order and generated object names taken out (``canonical``) and the understood
  differences in ``KNOWN_DIFFERENCES`` accepted by name: both reported, neither failed;
* the rows each road leaves behind (post_migrate's content types, permissions, the default
  site, …), per table, with surrogate ``id`` and timestamp columns left out;
* the ``django_migrations`` rows, by (app, name).

Between the two migrated roads nothing is set aside: every statement must match as dumped, generated
names and column order included, since both create every object in the same order. The dump is
compared as a multiset because ``pg_dump`` orders by object, not by execution; the order the schema
editor ran in is held by ``tap_boot/tests/test_shallow_reload.py``'s replay.

``--upgraded`` runs the upgraded road instead (req-boot-upgrade-parity): a POPULATED source
database (the fixture of ``tap_boot.upgrade_fixture``, written through the service and GRIFT
surface, or a dump of one minted at an earlier release with ``--mint-fixture`` and replayed with
``--source-dump``) is cloned twice and upgraded to head by ``migrate``, once with Django's reload
and once with the shallow one, beside a fresh model-built head. Two checks, kept apart:

* schema: the upgraded schema equals the fresh head's, as above;
* meaning: every row the source held is still there, every column equal, ids and timestamps
  INCLUDED (``meaning``, ``compare_meaning``), except the columns an applied migration declares it
  transforms (``tap.migration_transforms``); and the fixture still verifies under the head models.

The two upgrades must then match each other exactly, schema and rows. Until the reset release
exists the source is the current code's own model-built database, so the road applies nothing
real; its test upgrades through a synthetic ``0002`` (``tap_boot/tests/upgrade_probe``).

Runs INSIDE the web container, settings-free on purpose (the builds are separate
``manage.py`` processes pointed at their own scratch database), with the stack's
``DATABASE_URL`` naming the server and credentials. Exit 0 on parity, 1 on any difference with
the difference printed, 2 when a build itself fails. Usage::

    uv run --no-sync python -m tap.schema_parity [--keep]
    uv run --no-sync python -m tap.schema_parity --upgraded [--source-dump DIR] [--keep]
    uv run --no-sync python -m tap.schema_parity --mint-fixture DIR
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 — fixed argv only (this interpreter + manage.py, pg_dump), never a shell
import sys
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATED = "migrated"
SHALLOW = "shallow"
MODELS = "models"
SHALLOW_RELOAD_ENV = "TAP_MIGRATE_SHALLOW_RELOAD"  # tap_boot.shallow_reload.ENV; this module stays settings-free


@dataclass
class Build:
    road: str
    database: str
    command: str
    env: dict[str, str] = field(default_factory=dict)
    args: tuple[str, ...] = ("--noinput",)
    seconds: float = 0.0
    returncode: int | None = None
    output: str = ""


@dataclass
class Snapshot:
    statements: list[str]
    tables: dict[str, tuple[int, str]] = field(default_factory=dict)
    migrations: set[tuple[str, str]] = field(default_factory=set)


def _url_for(database: str) -> str:
    url = urlparse(os.environ["DATABASE_URL"])
    return urlunparse(url._replace(path="/" + database))


def _admin_connection() -> Any:
    import psycopg

    url = urlparse(os.environ["DATABASE_URL"])
    return psycopg.connect(
        host=url.hostname,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname="postgres",
        autocommit=True,
    )


def _recreate(database: str, *, drop_only: bool = False) -> None:
    from psycopg import sql

    with _admin_connection() as admin, admin.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            (database,),
        )
        drop = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database))
        cursor.execute(drop)  # nosemgrep  # nosec B608 — the name is quoted by psycopg.sql.Identifier
        if not drop_only:
            create = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database))
            cursor.execute(create)  # nosemgrep  # nosec B608 — the name is quoted by psycopg.sql.Identifier


def _start(build: Build) -> subprocess.Popen[str]:
    env = {**os.environ, **build.env, "DATABASE_URL": _url_for(build.database)}
    # The cache table first, as the entrypoint does (the tap_health check needs it); it takes a second.
    subprocess.run(  # nosec B603  # nosemgrep — fixed argv: this interpreter + manage.py, no shell
        [sys.executable, "manage.py", "createcachetable"], cwd=REPO_ROOT, env=env, check=True
    )
    return subprocess.Popen(  # nosec B603  # nosemgrep — fixed argv: this interpreter + manage.py + a Build constant, no shell
        [sys.executable, "manage.py", build.command, *build.args],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def run_builds(builds: list[Build]) -> None:
    """Run the builds at once: the stock migrate is the long one, and the others overlap it."""
    started = time.monotonic()

    def wait(build: Build, process: subprocess.Popen[str]) -> None:
        build.output, _ = process.communicate()
        build.returncode = process.returncode
        build.seconds = time.monotonic() - started

    threads = [threading.Thread(target=wait, args=(build, _start(build))) for build in builds]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


# pg_dump text that varies run to run without saying anything about the schema.
_NOISE = re.compile(r"^(--.*|SET .*|SELECT pg_catalog\.set_config.*|\\(un)?restrict .*)$")

# Names PostgreSQL or Django GENERATE, which depend on the order objects were created in, not on
# what they are: a NOT NULL constraint's name (PostgreSQL 18 names them, and a truncated name
# collides into `_not_null1`), an identity column's sequence name (same truncation), and a
# Django-generated constraint or index name (a unique added by AlterField is `<col>_<hash>_uniq`,
# the same unique in CREATE TABLE is `<col>_key`). A difference in these alone is reported, not
# failed: nothing reads them by name.
_GENERATED_NAMES = (
    (re.compile(r"CONSTRAINT \S+ NOT NULL"), "NOT NULL"),
    (re.compile(r"SEQUENCE NAME \S+ "), "SEQUENCE NAME <generated> "),
    (re.compile(r"ADD CONSTRAINT \S+ "), "ADD CONSTRAINT <generated> "),
    (re.compile(r"^CREATE (UNIQUE )?INDEX \S+ ON "), r"CREATE \1INDEX <generated> ON "),
)
_CREATE_TABLE = re.compile(r"^(CREATE TABLE \S+ \( )(.*)( \))$")
_TOP_LEVEL_COMMA = re.compile(r", (?![^()]*\))")

_M2M_QUIRK = "auto-created M2M id: bigint migrated, integer from the models (Django state quirk)"

#: Differences that are real, understood, and accepted — each with the reason. Keyed by table, but
#: only the id width is accepted: a table's statements must match exactly once the id column's
#: bigint/integer is set aside (``_id_width_neutral``), so any other drift there still fails.
#: Django renders the migration state with stub app configs that carry no ``default_auto_field``,
#: so an auto-created many-to-many table of an app whose AppConfig pins ``AutoField`` (auth,
#: socialaccount) gets ``settings.DEFAULT_AUTO_FIELD`` (bigint) when MIGRATED and the app's own
#: AutoField (integer) when built from the MODELS. Both ids work; the models are the truth.
KNOWN_DIFFERENCES: dict[str, str] = {
    "public.auth_group_permissions": _M2M_QUIRK,
    "public.socialaccount_socialapp_sites": _M2M_QUIRK,
}


_ID_WIDTH = re.compile(r"\b(id (?:bigint|integer)|AS (?:bigint|integer))\b")


def _id_width_neutral(statement: str) -> str:
    """The statement with the id column's width (and its identity sequence's) set aside."""
    return _ID_WIDTH.sub(lambda m: m.group(1).rsplit(" ", 1)[0] + " <int>", statement)


def schema_statements(dump: str) -> list[str]:
    """``pg_dump --schema-only`` text as a sorted list of whitespace-normalised statements."""
    lines = [line for line in dump.splitlines() if line.strip() and not _NOISE.match(line.strip())]
    statements = [" ".join(chunk.split()) for chunk in "\n".join(lines).split(";\n")]
    return sorted(s.rstrip(";") for s in statements if s.strip())


def canonical(statement: str) -> str:
    """The statement with column order and generated names taken out of it.

    Column order: a migration appends an added column at the end, the models list it where it is
    declared, and PostgreSQL addresses columns by name.
    """
    for pattern, replacement in _GENERATED_NAMES:
        statement = pattern.sub(replacement, statement)
    table = _CREATE_TABLE.match(statement)
    if table:
        columns = sorted(_TOP_LEVEL_COMMA.split(table.group(2)))
        statement = table.group(1) + ", ".join(columns) + table.group(3)
    return statement


def _table_of(statement: str) -> str | None:
    match = re.match(r"^(?:CREATE TABLE|ALTER TABLE(?: ONLY)?) (\S+)", statement)
    return match.group(1) if match else None


def _dump_schema(database: str) -> str:
    from tap.pgdump import run_pg_dump

    return run_pg_dump(_url_for(database), ["--schema-only", "--no-owner", "--no-privileges"]).stdout


def _table_rows(cursor: Any, table: str) -> tuple[int, str]:
    """(row count, digest of the rows), order-insensitive.

    Left out: the surrogate ``id`` (a sequence is an accident of insertion order) and every
    timestamp column (``applied``, ``synced_at``: when this run wrote the row, not what it wrote).
    """
    from psycopg import sql

    cursor.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s ORDER BY column_name",
        (table,),
    )
    columns = [name for name, kind in cursor.fetchall() if name != "id" and not kind.startswith("timestamp")]
    if not columns:
        count = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        cursor.execute(count)  # nosemgrep  # nosec B608 — the name is quoted by psycopg.sql.Identifier
        return int(cursor.fetchone()[0]), ""
    selected = sql.SQL(", ").join(sql.Identifier(c) for c in columns)
    query = sql.SQL("SELECT {} FROM {}").format(selected, sql.Identifier(table))
    cursor.execute(query)  # nosemgrep  # nosec B608 — every name is quoted by psycopg.sql.Identifier
    rows = sorted(json.dumps(row, default=str, sort_keys=True) for row in cursor.fetchall())
    return len(rows), hashlib.sha256("\n".join(rows).encode()).hexdigest()


def snapshot(database: str) -> Snapshot:
    import psycopg

    shot = Snapshot(statements=schema_statements(_dump_schema(database)))
    with psycopg.connect(_url_for(database)) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
        for (table,) in cursor.fetchall():
            shot.tables[table] = _table_rows(cursor, table)
        cursor.execute("SELECT app, name FROM django_migrations")
        shot.migrations = {(app, name) for app, name in cursor.fetchall()}
    return shot


def compare(
    migrated: Snapshot, models: Snapshot, *, names: tuple[str, str] = (MIGRATED, MODELS), strict: bool = False
) -> tuple[list[str], list[str]]:
    """(problems, notes) between two roads; no problems means parity.

    Notes name what differs only in column order or generated names, and the accepted
    KNOWN_DIFFERENCES: reported so a reader sees them, never failed. ``strict`` sets none of that
    aside: every statement must match as dumped (the two migrated roads).
    """
    problems: list[str] = []
    notes: list[str] = []
    form = (lambda statement: statement) if strict else canonical
    left = Counter(form(s) for s in migrated.statements)
    right = Counter(form(s) for s in models.statements)
    only_migrated, only_models = left - right, right - left
    for table, reason in sorted({} if strict else KNOWN_DIFFERENCES.items()):
        mine = [s for s in only_migrated if _table_of(s) == table]
        theirs = [s for s in only_models if _table_of(s) == table]
        if (mine or theirs) and Counter(map(_id_width_neutral, mine)) == Counter(map(_id_width_neutral, theirs)):
            notes.append(f"accepted difference in {table}: {reason}")
            for statement in mine:
                del only_migrated[statement]
            for statement in theirs:
                del only_models[statement]
    if only_migrated or only_models:
        diff = difflib.unified_diff(
            sorted(only_migrated.elements()), sorted(only_models.elements()), *names, lineterm="", n=0
        )
        aside = "" if strict else "; column order and generated names aside"
        problems.append(f"schema differs (pg_dump --schema-only{aside}):")
        problems.extend("  " + line for line in diff if not line.startswith("@@"))
    cosmetic = [
        s
        for s in sorted(set(migrated.statements) ^ set(models.statements))
        if canonical(s) not in only_migrated
        and canonical(s) not in only_models
        and canonical(s) in left
        and canonical(s) in right
    ]
    if cosmetic:
        notes.append(f"{len(cosmetic)} statement(s) differ only in column order or generated names, e.g.:")
        notes.extend("  " + s[:200] for s in cosmetic[:6])
    for table in sorted(set(migrated.tables) | set(models.tables)):
        a, b = migrated.tables.get(table), models.tables.get(table)
        if a != b:
            problems.append(f"rows differ in {table}: {names[0]} {a and a[0]} row(s), {names[1]} {b and b[0]}")
    for app, name in sorted(migrated.migrations ^ models.migrations):
        side = names[0] if (app, name) in migrated.migrations else names[1]
        problems.append(f"django_migrations: {app}.{name} recorded only by the {side} road")
    return problems, notes


# ----------------------------------------------------------------------------------------------
# The upgraded road (req-boot-upgrade-parity): a POPULATED source database, upgraded in place.

SOURCE = "source"
UPGRADED = "upgraded"
UPGRADED_SHALLOW = "upgraded-shallow"
HEAD = "head"
MANIFEST = "upgrade-fixture.json"

#: Tables the meaning check does not read row by row, each with the reason.
MEANING_UNREAD: dict[str, str] = {
    "django_migrations": "the migration record: compared as a set (every source row kept), and its `applied` is when this run applied a row",
    "tap_cache": "the database cache: its entries are disposable by design and expire on their own",
}

#: Tables in which an upgrade may ADD rows (never change or remove one), each with the reason.
ROWS_ADDED_BY_POST_MIGRATE: dict[str, str] = {
    "django_content_type": "post_migrate creates the content type of a model a migration adds",
    "auth_permission": "post_migrate creates the permissions of a model a migration adds",
    # tap_grid's own post_migrate handlers register a type a migration adds: its version row
    # (tap_grid.model_version), its natural-key recipe (tap_grid.spine_natural_key) and its spine
    # table mapping (tap_grid.spine_copies). A migration that adds a model or an edge type cannot
    # upgrade without them, and a model-built head has the same rows.
    "tap_entity_type": "post_migrate records the version row of a type a migration adds",
    "tap_natural_key_recipe": "post_migrate records the natural-key recipe of a type a migration adds",
    "tap_spine_type_table": "post_migrate records the spine table of a type a migration adds",
}

#: Columns that say WHEN a post_migrate handler wrote a row, each with the reason. Two upgrades of
#: one source write those rows at different moments, so the upgrade-against-upgrade comparison
#: sets these aside. The source-to-upgraded comparison still reads them: an upgrade must not
#: change one on a row the source held.
WRITE_TIME_COLUMNS: dict[str, dict[str, str]] = {
    "tap_natural_key_recipe": {"synced_at": "when the natural-key sync last wrote the recipe"},
}


#: Django's two post_migrate tables, matched in the upgrade-against-upgrade comparison by what a row
#: NAMES rather than by its surrogate id. post_migrate creates the content types and permissions
#: of the models a migration adds; when it adds more than one, Django's reload and the shallow one
#: create them in a different order, so the same permission gets a different id in each. The id is
#: an accident of insertion order (as ``_table_rows`` already holds); what the row names is not.
NAMED_BY: dict[str, tuple[str, ...]] = {
    "django_content_type": ("app_label", "model"),
    "auth_permission": ("content_type_id", "codename"),
}


def _named(meaning: Meaning, table: str) -> dict[str, dict[str, str]] | None:
    """``table``'s rows keyed by what they name: no ``id``, a content type by app label and model."""
    rows = meaning.rows.get(table)
    if rows is None:
        return None
    types = {
        row.get("id", ""): f"{row.get('app_label', '')}.{row.get('model', '')}"
        for row in meaning.rows.get("django_content_type", {}).values()
    }
    named: dict[str, dict[str, str]] = {}
    for row in rows.values():
        kept = {column: value for column, value in row.items() if column != "id"}
        if "content_type_id" in kept:
            kept["content_type_id"] = types.get(kept["content_type_id"], kept["content_type_id"])
        ident = ", ".join(f"{column}={kept.get(column, '')}" for column in NAMED_BY[table])
        while ident in named:  # two rows naming the same thing stay distinct, and so are reported
            ident += "'"
        named[ident] = kept
    return named


@dataclass
class Meaning:
    """Every row of every table, keyed by primary key, every column kept as JSON text."""

    rows: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    migrations: set[tuple[str, str]] = field(default_factory=set)


def _primary_key(cursor: Any, table: str) -> list[str]:
    cursor.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
        "WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY a.attname",
        (f'public."{table}"',),
    )
    return [name for (name,) in cursor.fetchall()]


def meaning(database: str) -> Meaning:
    """What a populated database holds: every column, ids and timestamps included."""
    import psycopg
    from psycopg import sql

    held = Meaning()
    with psycopg.connect(_url_for(database)) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
        for (table,) in cursor.fetchall():
            if table in MEANING_UNREAD:
                continue
            key = _primary_key(cursor, table)
            query = sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))
            cursor.execute(query)  # nosemgrep  # nosec B608 — the name is quoted by psycopg.sql.Identifier
            columns = [column.name for column in cursor.description or ()]
            rows: dict[str, dict[str, str]] = {}
            for values in cursor.fetchall():
                row = {c: json.dumps(v, default=str, sort_keys=True) for c, v in zip(columns, values, strict=True)}
                ident = ", ".join(f"{c}={row[c]}" for c in key) if key else json.dumps(sorted(row.items()))
                while ident in rows:  # a table without a primary key: identical rows stay distinct
                    ident += "'"
                rows[ident] = row
            held.rows[table] = rows
        cursor.execute("SELECT app, name FROM django_migrations")
        held.migrations = {(app, name) for app, name in cursor.fetchall()}
    return held


def compare_meaning(
    before: Meaning,
    after: Meaning,
    exempt: dict[str, dict[str, list[str]]] | None = None,
    *,
    names: tuple[str, str] = (SOURCE, UPGRADED),
    strict: bool = False,
    dropped: dict[str, dict[str, list[str]]] | None = None,
) -> tuple[list[str], list[str]]:
    """(problems, notes): every row ``before`` held must be in ``after``, column for column.

    ``exempt`` is table -> column -> the applied migrations that declare they transform it
    (``tap.migration_transforms``); those values are not compared, and are noted, but each must
    still be a column of ``after``. ``dropped`` is the same shape for the columns the applied
    migrations declare they drop (``Drop``, Q121a): the source must have each and ``after`` must
    not. Any other dropped column fails. Rows ``after``
    adds fail, except in ``ROWS_ADDED_BY_POST_MIGRATE`` (noted); ``strict`` sets nothing aside
    (two upgrades of the same source) but the ``WRITE_TIME_COLUMNS``, which say when each run
    wrote a row and so differ between any two runs, and it matches the ``NAMED_BY`` tables' rows
    by what they name, not by surrogate id.
    """
    exempt, dropped = exempt or {}, dropped or {}
    problems: list[str] = []
    notes: list[str] = []

    def columns_of(meaning: Meaning, table: str) -> set[str] | None:
        return {c for row in meaning.rows.get(table, {}).values() for c in row} if table in meaning.rows else None

    for table, columns in sorted(exempt.items()):
        known, kept = columns_of(before, table), columns_of(after, table)
        for column, migrations in sorted(columns.items()):
            if known is None or (known and column not in known):
                problems.append(
                    f"{', '.join(migrations)} declares a transform of {table}.{column}, which {names[0]} does not have"
                )
            elif kept is not None and kept and column not in kept:
                problems.append(
                    f"{', '.join(migrations)} declares a transform of {table}.{column}, which {names[1]} dropped"
                    " (declare a Drop)"
                )
            else:
                notes.append(f"{table}.{column} not compared: {', '.join(migrations)} declares it transforms it")
    for table, columns in sorted(dropped.items()):
        known, kept = columns_of(before, table), columns_of(after, table)
        for column, migrations in sorted(columns.items()):
            if known is None or (known and column not in known):
                problems.append(
                    f"{', '.join(migrations)} declares a drop of {table}.{column}, which {names[0]} does not have"
                )
            elif kept and column in kept:
                problems.append(
                    f"{', '.join(migrations)} declares a drop of {table}.{column}, which {names[1]} still has"
                )
            else:
                notes.append(f"{table}.{column} dropped: {', '.join(migrations)} declares it drops it")
    for app, name in sorted(before.migrations - after.migrations):
        problems.append(f"django_migrations: {app}.{name} recorded by {names[0]} and lost by {names[1]}")
    if strict:
        for app, name in sorted(after.migrations - before.migrations):
            problems.append(f"django_migrations: {app}.{name} recorded only by {names[1]}")
    for table in sorted(set(before.rows) | set(after.rows)):
        mine, theirs = before.rows.get(table), after.rows.get(table)
        if strict and table in NAMED_BY:
            mine, theirs = _named(before, table), _named(after, table)
        if theirs is None:
            problems.append(f"{table}: dropped by {names[1]}, with {len(mine or {})} row(s)")
            continue
        mine = mine or {}
        lost = [key for key in mine if key not in theirs]
        added = [key for key in theirs if key not in mine]
        if lost:
            problems.append(f"{table}: {len(lost)} row(s) lost, e.g. key {lost[0]}")
        if added:
            if not strict and table in ROWS_ADDED_BY_POST_MIGRATE:
                notes.append(f"{table}: {len(added)} row(s) added ({ROWS_ADDED_BY_POST_MIGRATE[table]})")
            elif table not in before.rows:
                problems.append(
                    f"{table}: a new table with {len(added)} row(s) a migration wrote (a model build cannot carry them)"
                )
            else:
                problems.append(f"{table}: {len(added)} row(s) added, e.g. key {added[0]}")
        changed: dict[str, list[tuple[str, str, str]]] = {}
        skip = set(exempt.get(table, {})) | set(dropped.get(table, {}))
        if strict:
            skip |= set(WRITE_TIME_COLUMNS.get(table, {}))
        for key, row in mine.items():
            other = theirs.get(key)
            if other is None:
                continue
            for column, value in row.items():
                if column in skip:
                    continue
                if column not in other:
                    changed.setdefault(column, []).append((key, value, "<column dropped>"))
                elif other[column] != value:
                    changed.setdefault(column, []).append((key, value, other[column]))
        for column, rows in sorted(changed.items()):
            key, old, new = rows[0]
            problems.append(f"{table}.{column}: changed in {len(rows)} row(s), e.g. key {key}: {old} -> {new}")
    return problems, notes


def _schema_only(shot: Snapshot) -> Snapshot:
    return Snapshot(statements=shot.statements, migrations=shot.migrations)


def _clone(source: str, target: str) -> None:
    from psycopg import sql

    _recreate(target, drop_only=True)
    with _admin_connection() as admin, admin.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            (source,),
        )
        create = sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(source))
        cursor.execute(create)  # nosemgrep  # nosec B608 — both names are quoted by psycopg.sql.Identifier


def _manage(database: str, env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    """One ``manage.py`` command against a scratch database, stdout and stderr kept apart."""
    # argv is this interpreter + manage.py + harness constants, and env is the operator's own environment
    # with harness constants over it; there is no shell.
    return subprocess.run(  # nosec B603  # nosemgrep
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
        [sys.executable, "manage.py", *argv],
        cwd=REPO_ROOT,
        env={**os.environ, **env, "DATABASE_URL": _url_for(database)},
        capture_output=True,
        text=True,
        check=False,
    )


def _built(builds: list[Build]) -> bool:
    run_builds(builds)
    for build in builds:
        print(
            f"{build.road:>16}: manage.py {build.command} {' '.join(build.args)} finished in {build.seconds:.1f}s (exit {build.returncode})"
        )
    failed = [build for build in builds if build.returncode != 0]
    for build in failed:
        print(f"::error::the {build.road} build failed (manage.py {build.command}):\n{build.output[-6000:]}")
    return not failed


def _populated_source(database: str, env: dict[str, str], source_dump: Path | None) -> bool:
    """A populated SOURCE: restored from a minted fixture, or built from the models and written."""
    _recreate(database)
    if source_dump is not None:
        manifest = json.loads((source_dump / MANIFEST).read_text(encoding="utf-8"))
        dump = source_dump / manifest["dump"]
        digest = hashlib.sha256(dump.read_bytes()).hexdigest()
        if digest != manifest["sha256"]:
            print(f"::error::{dump} does not match its manifest (sha256 {digest}, recorded {manifest['sha256']})")
            return False
        print(f"source: upgrade fixture v{manifest['fixture_version']} minted at tap {manifest['tap_version']}")
        pg_restore = shutil.which("pg_restore")
        if pg_restore is None:
            raise RuntimeError("pg_restore is not on PATH; restoring a minted fixture needs it")
        argv = [pg_restore, "--no-owner", "--no-privileges", "--dbname", _url_for(database), str(dump)]
        subprocess.run(argv, check=True)  # nosec B603  # nosemgrep — fixed argv: the resolved pg_restore + a scratch database URL
        return True
    return _built([Build(SOURCE, database, "migrate_from_models", env)]) and _built(
        [Build(SOURCE, database, "upgrade_fixture", env, args=("write",))]
    )


def _minted_below_grid_data_floor(source_dump: Path | None) -> str | None:
    """The release a minted fixture was written by, when its data predates the grid data floor; else ``None``.

    Judged as the boot's preflight judges a database: by whether the fixture's recorded migrations
    include the floor's marker (``tap_boot.schema_floor.GRID_DATA_MARKER``), not by its version
    string. A fixture minted from a development head carries the marker while its ``pyproject``
    version still reads the last release, until release-please raises it.
    """
    if source_dump is None:
        return None  # built from the current models: head's own data
    from tap_boot.schema_floor import GRID_DATA_MARKER

    manifest = json.loads((source_dump / MANIFEST).read_text(encoding="utf-8"))
    recorded = set(manifest.get("migrations") or ())
    if not any(name.startswith(f"{GRID_DATA_MARKER[0]}.") for name in recorded):
        return None  # recorded no tap_grid migration: a fresh database, which the preflight passes too
    return None if ".".join(GRID_DATA_MARKER) in recorded else str(manifest["tap_version"])


def _refused_at_grid_data_floor(source: str, head_env: dict[str, str], minted_at: str) -> int:
    """Exit 0 when head's schema preflight refuses the restored source at the grid data floor; 1 when it does not."""
    from tap.compat_floor import GRID_DATA_FLOOR
    from tap_boot.schema_floor import REFUSED_EXIT_CODE, UPGRADE_NOTE

    print(
        f"grid data floor: the source was minted at tap {minted_at}, older than {GRID_DATA_FLOOR}, so head must "
        f"refuse it before anything migrates; checking that refusal instead of upgrade parity"
    )
    refused = _manage(source, head_env, "check_schema_floor")
    said = refused.stderr + refused.stdout
    expected = f"older than {GRID_DATA_FLOOR}"
    if refused.returncode == REFUSED_EXIT_CODE and expected in said and UPGRADE_NOTE in said:
        print(f"grid data floor: refused with exit {REFUSED_EXIT_CODE}, naming {GRID_DATA_FLOOR} and {UPGRADE_NOTE}")
        return 0
    print(
        f"::error::head did not refuse grid data from tap {minted_at} at the grid data floor: check_schema_floor "
        f"exited {refused.returncode}, wanted {REFUSED_EXIT_CODE} with {expected!r} and {UPGRADE_NOTE!r}:\n{said[-6000:]}"
    )
    return 1


def upgraded(
    prefix: str,
    *,
    source_env: dict[str, str] | None = None,
    head_env: dict[str, str] | None = None,
    source_dump: Path | None = None,
    keep: bool = False,
) -> int:
    """Upgrade a populated source to head twice (stock and shallow reload) and check the result.

    TAP-IMPLEMENTS: req-boot-upgrade-parity@4fee20a63529/51e44d6aa292 (enforcement) — the one check
        that a populated database survives an upgrade: schema against a fresh head, every row kept
        outside the declared transforms and drops, the fixture verified, stock against shallow.

    Exit 0 when: the upgraded schema equals a fresh model-built head's; every source row survives,
    column for column, outside the applied migrations' declared transforms; the fixture still
    verifies under the head models; and the stock and shallow upgrades are identical. 1 on any
    difference, 2 when a build fails. ``source_env`` / ``head_env`` are the environments the
    source and head ``manage.py`` processes run under (the pre-R probe sets them, tests do).
    """
    from tap.migration_transforms import dropped_columns, exempt_columns

    source_env, head_env = source_env or {}, head_env or {}
    source, stock, shallow, head = (f"{prefix}_{name}" for name in ("source", "upgraded", "upgraded_shallow", "head"))
    try:
        if not _populated_source(source, source_env, source_dump):
            return 2
        minted_at = _minted_below_grid_data_floor(source_dump)
        if minted_at is not None:
            # Grid data from before the grid data floor is refused at boot, never upgraded (owner
            # ruling 2026-12-29). So while the release this lane upgrades from wrote data that predates
            # the floor (it records no marker), the check is that refusal, not parity; from the first
            # release that records the marker, parity runs again with no change here
            # (req-boot-schema-floor-8).
            return _refused_at_grid_data_floor(source, head_env, minted_at)
        before = meaning(source)
        _clone(source, stock)
        _clone(source, shallow)
        _recreate(head)
        if not _built(
            [
                Build(UPGRADED, stock, "migrate", {**head_env, SHALLOW_RELOAD_ENV: "0"}),
                Build(UPGRADED_SHALLOW, shallow, "migrate", {**head_env, SHALLOW_RELOAD_ENV: "1"}),
                Build(HEAD, head, "migrate_from_models", head_env),
            ]
        ):
            return 2
        listed = _manage(head, head_env, "migration_transforms")
        if listed.returncode != 0:
            print(f"::error::manage.py migration_transforms failed:\n{listed.stderr[-6000:]}")
            return 2
        after, after_shallow = meaning(stock), meaning(shallow)
        applied = {f"{app}.{name}" for app, name in after.migrations - before.migrations}
        declarations = json.loads(listed.stdout)
        exempt, dropped = exempt_columns(declarations, applied), dropped_columns(declarations, applied)
        print(f"upgrade applied {len(applied)} migration(s): {', '.join(sorted(applied)) or 'none'}")
        upgraded_shot = snapshot(stock)
        schema_problems, schema_notes = compare(
            _schema_only(upgraded_shot), _schema_only(snapshot(head)), names=(UPGRADED, HEAD)
        )
        meaning_problems, meaning_notes = compare_meaning(before, after, exempt, dropped=dropped)
        flags = [
            f"--exempt={table}.{column}" for table, columns in sorted(exempt.items()) for column in sorted(columns)
        ]
        verified = _manage(stock, head_env, "upgrade_fixture", "verify", *flags)
        if verified.returncode != 0:
            meaning_problems.append((verified.stderr.strip() or verified.stdout.strip())[-6000:])
        shallow_problems, _ = compare(
            _schema_only(upgraded_shot),
            _schema_only(snapshot(shallow)),
            names=(UPGRADED, UPGRADED_SHALLOW),
            strict=True,
        )
        shallow_problems += compare_meaning(after, after_shallow, names=(UPGRADED, UPGRADED_SHALLOW), strict=True)[0]
    finally:
        if not keep:
            for database in (source, stock, shallow, head):
                _recreate(database, drop_only=True)
    for note in schema_notes + meaning_notes:
        print(note)
    report = (
        ("the upgraded database's schema differs from a fresh model-built head's", schema_problems),
        ("the populated fixture lost its meaning in the upgrade", meaning_problems),
        ("the shallow-reload upgrade differs from the stock one", shallow_problems),
    )
    for title, problems in report:
        if problems:
            print(f"::error::{title}:")
            print("\n".join(problems))
    if any(problems for _, problems in report):
        return 1
    print("upgrade parity: the upgraded schema equals a fresh model-built head")
    print(
        "upgrade parity: every source row survives, column for column, outside the declared transforms and drops;"
        " the fixture verifies"
    )
    print("upgrade parity: the shallow-reload upgrade equals the stock one, schema and rows")
    return 0


def mint(prefix: str, out: Path, *, env: dict[str, str] | None = None) -> int:
    """Build a source from the current models, write the fixture, and dump it with its manifest."""
    import tomllib

    from tap_boot.upgrade_fixture import FIXTURE_VERSION

    database = f"{prefix}_mint"
    try:
        if not _populated_source(database, env or {}, None):
            return 2
        # NOSONAR (S8707) — main() admits only a DIR inside the checkout or the temp directory (contained_dir).
        out.mkdir(parents=True, exist_ok=True)  # NOSONAR (S8707)
        dump = out / f"upgrade-fixture-v{FIXTURE_VERSION}.dump"
        from tap.pgdump import run_pg_dump

        run_pg_dump(_url_for(database), ["-Fc", "--no-owner", "--no-privileges", "--file", str(dump)])
        held = meaning(database)
    finally:
        _recreate(database, drop_only=True)
    version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    manifest = {
        "fixture_version": FIXTURE_VERSION,
        "tap_version": version,
        "dump": dump.name,
        "sha256": hashlib.sha256(dump.read_bytes()).hexdigest(),
        "migrations": sorted(f"{app}.{name}" for app, name in held.migrations),
    }
    (out / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"minted upgrade fixture v{FIXTURE_VERSION} at tap {version}: {dump}")
    return 0


def contained_dir(path: Path) -> Path | None:
    """The resolved directory, or None when it is outside the checkout and the temp directory.

    ``--mint-fixture`` writes a dump and ``--source-dump`` restores one. A path taken from argv
    as it stands would let a caller point either at any directory on the host (SonarCloud
    ``pythonsecurity:S8707``, PR# 1409 - tap review), so allow by exception instead, as
    ``scripts/release_cve_gate.contained`` does: resolved, and inside this checkout or the
    system temp directory, where scratch mints and the tests put them.
    """
    try:
        resolved = path.resolve()
    except OSError, RuntimeError:
        return None
    roots = (REPO_ROOT, Path(tempfile.gettempdir()).resolve())
    return resolved if any(resolved.is_relative_to(root) for root in roots) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tap.schema_parity", description=__doc__.split("\n\n")[0])
    parser.add_argument("--prefix", default="tap_parity", help="scratch database name prefix")
    parser.add_argument("--keep", action="store_true", help="leave the scratch databases for inspection")
    road = parser.add_mutually_exclusive_group()
    road.add_argument(
        "--upgraded",
        action="store_true",
        help="run the upgraded road: populate a source, upgrade it to head, check schema, meaning and stock-vs-shallow",
    )
    road.add_argument(
        "--mint-fixture",
        type=Path,
        metavar="DIR",
        help="build a populated source from the current code, dump it into DIR, and stop",
    )
    parser.add_argument(
        "--source-dump",
        type=Path,
        metavar="DIR",
        help="with --upgraded: the source is a fixture minted by --mint-fixture (default: built from the current models)",
    )
    args = parser.parse_args(argv)
    if args.source_dump is not None and not args.upgraded:
        parser.error("--source-dump needs --upgraded")
    for flag, given in (("--mint-fixture", args.mint_fixture), ("--source-dump", args.source_dump)):
        if given is not None and contained_dir(given) is None:
            parser.error(f"{flag} {given}: the directory must be inside this checkout or {tempfile.gettempdir()}")
    if args.mint_fixture is not None:
        return mint(args.prefix, args.mint_fixture)
    if args.upgraded:
        return upgraded(args.prefix, source_dump=args.source_dump, keep=args.keep)

    builds = [
        Build(MIGRATED, f"{args.prefix}_migrated", "migrate", {SHALLOW_RELOAD_ENV: "0"}),
        Build(SHALLOW, f"{args.prefix}_shallow", "migrate", {SHALLOW_RELOAD_ENV: "1"}),
        Build(MODELS, f"{args.prefix}_models", "migrate_from_models"),
    ]
    for build in builds:
        _recreate(build.database)
    try:
        run_builds(builds)
        for build in builds:
            took = f"{build.seconds:.1f}s"
            print(f"{build.road:>8}: manage.py {build.command} finished in {took} (exit {build.returncode})")
        failed = [build for build in builds if build.returncode != 0]
        for build in failed:
            print(f"::error::the {build.road} build failed (manage.py {build.command}):\n{build.output[-6000:]}")
        if failed:
            return 2
        migrated, shallow, models = (snapshot(build.database) for build in builds)
        problems, notes = compare(migrated, models)
        shallow_problems, _ = compare(migrated, shallow, names=(MIGRATED, SHALLOW), strict=True)
    finally:
        if not args.keep:
            for build in builds:
                _recreate(build.database, drop_only=True)
    if notes:
        print("\n".join(notes))
    if problems:
        print("::error::a model-built database differs from a migrated one:")
        print("\n".join(problems))
    if shallow_problems:
        print("::error::a database migrated with the shallow reload differs from one migrated with Django's:")
        print("\n".join(shallow_problems))
    if problems or shallow_problems:
        return 1
    print("parity: the model-built database equals the migrated one (schema, rows, recorded migrations)")
    print("parity: the shallow-reload migrated database equals the stock-migrated one, statement for statement")
    return 0


if __name__ == "__main__":
    sys.exit(main())
