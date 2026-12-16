"""Expired Django sessions and cache rows are deleted inside PostgreSQL by pg_cron.

req-tap-serving-session-cleanup.

The setup is one psql file, ``docker/postgres/session-cleanup.sql``, shared by the tap-db image (an
init hook runs it at first initdb) and an RDS operator (who runs it by hand). These tests read the
committed files: each scheduled delete is taken from the SQL file and run against the test database
beside Django's own code for the same rows (``clear_expired`` for sessions, ``DatabaseCache`` for
the cache), and the image's pin, settings and hook are read from the
Dockerfile. CI does not build tap-db from a PR's tree, so the running job is observed on a locally
built image, not here.
"""

from __future__ import annotations

import re
import shlex
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.cache.backends.db import DatabaseCache
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DOCKERFILE = _REPO_ROOT / "docker" / "postgres" / "Dockerfile"
_SQL = _REPO_ROOT / "docker" / "postgres" / "session-cleanup.sql"
_HOOK = _REPO_ROOT / "docker" / "postgres" / "initdb" / "50-tap-session-cleanup.sh"


def _sql_text() -> str:
    return _SQL.read_text(encoding="utf-8")


def _dollar_quoted(tag: str) -> str:
    """The text between ``$<tag>$`` markers in the SQL file; exactly one such block must exist."""
    found = re.findall(rf"\${tag}\$(.*?)\${tag}\$", _sql_text(), flags=re.DOTALL)
    assert len(found) == 1, f"expected one ${tag}$ block in {_SQL.name}, found {len(found)}"
    command: str = found[0]
    return command


def _dockerfile_text() -> str:
    return _DOCKERFILE.read_text(encoding="utf-8")


def _initdb_args() -> list[str]:
    match = re.search(r'^ENV POSTGRES_INITDB_ARGS="(?P<args>[^"]*)"$', _dockerfile_text(), flags=re.MULTILINE)
    assert match, "POSTGRES_INITDB_ARGS not found in docker/postgres/Dockerfile"
    return shlex.split(match.group("args"))


def _initdb_settings() -> dict[str, str]:
    args = _initdb_args()
    settings: dict[str, str] = {}
    for flag, value in zip(args, args[1:], strict=False):
        if flag in ("-c", "--set"):
            name, _, setting = value.partition("=")
            settings[name] = setting
    return settings


def _session(expire_date: datetime) -> str:
    """Save a database session and set its expiry column directly to ``expire_date``."""
    store = SessionStore()
    store["probe"] = True
    store.create()
    key = store.session_key
    assert key is not None
    with connection.cursor() as cursor:
        cursor.execute("UPDATE django_session SET expire_date = %s WHERE session_key = %s", [expire_date, key])
    return key


def _keys() -> set[str]:
    return set(Session.objects.values_list("session_key", flat=True))


@pytest.mark.django_db
@pytest.mark.spec("req-tap-serving-session-cleanup-1")
def test_the_scheduled_delete_removes_exactly_what_clearsessions_removes() -> None:
    now = timezone.now()
    expired = {_session(now - timedelta(days=30)), _session(now - timedelta(seconds=5))}
    unexpired = {_session(now + timedelta(days=14)), _session(now + timedelta(hours=1))}
    assert _keys() == expired | unexpired

    # The rows Django's clearsessions would delete, computed with its own filter before anything runs.
    django_would_delete = set(
        Session.objects.filter(expire_date__lt=timezone.now()).values_list("session_key", flat=True)
    )
    assert django_would_delete == expired

    with connection.cursor() as cursor:
        cursor.execute(_dollar_quoted("tap_session_cleanup"))
        deleted = cursor.rowcount

    assert deleted == len(expired)
    assert _keys() == unexpired

    # Nothing is left for clearsessions to do afterwards, and it removes nothing the job kept.
    SessionStore.clear_expired()
    assert _keys() == unexpired


@pytest.mark.django_db
@pytest.mark.spec("req-tap-serving-session-cleanup-1")
def test_clearsessions_and_the_scheduled_delete_agree_on_the_same_rows() -> None:
    """Run each on an identical set of rows; they leave the same survivors."""
    now = timezone.now()
    shapes = [now - timedelta(days=1), now + timedelta(days=1), now - timedelta(minutes=1)]

    first = {_session(at): at for at in shapes}
    SessionStore.clear_expired()
    kept_by_django = {at for key, at in first.items() if key in _keys()}
    Session.objects.all().delete()

    second = {_session(at): at for at in shapes}
    with connection.cursor() as cursor:
        cursor.execute(_dollar_quoted("tap_session_cleanup"))
    kept_by_job = {at for key, at in second.items() if key in _keys()}

    assert kept_by_job == kept_by_django == {now + timedelta(days=1)}


@pytest.mark.spec("req-tap-serving-session-cleanup-1")
def test_the_scheduled_command_is_the_one_statement() -> None:
    assert _dollar_quoted("tap_session_cleanup") == "DELETE FROM django_session WHERE expire_date < now()"


@pytest.mark.spec("req-tap-serving-session-cleanup-2")
def test_pg_cron_is_pinned_exactly_for_the_same_postgres_major() -> None:
    text = _dockerfile_text()
    postgres = re.search(r"^\s*postgresql-(?P<major>\d+)=\S+ \\$", text, flags=re.MULTILINE)
    assert postgres, "postgresql-<major>=<version> pin not found"
    pg_cron = re.findall(r"^\s*(pg_cron-(?P<major>\d+))(?P<pin>=\S+)? \\$", text, flags=re.MULTILINE)
    assert len(pg_cron) == 1, f"expected one pg_cron package on the apk line, found {pg_cron}"
    _name, major, pin = pg_cron[0]
    assert major == postgres.group("major")
    assert re.fullmatch(r"=\d+\.\d+\.\d+-r\d+", pin), f"pg_cron-{major} must carry an exact =version-rN pin"


@pytest.mark.spec("req-tap-serving-session-cleanup-3")
def test_initdb_states_every_pg_cron_setting() -> None:
    settings = _initdb_settings()
    assert settings.get("shared_preload_libraries") == "pg_cron"
    assert settings.get("cron.database_name") == "postgres"
    assert settings.get("cron.use_background_workers") == "on"
    assert settings.get("cron.timezone") == "UTC"
    assert settings.get("cron.log_run") == "on"


@pytest.mark.spec("req-tap-serving-session-cleanup-3")
def test_initdb_keeps_the_existing_cluster_arguments() -> None:
    args = _initdb_args()
    assert "--encoding=UTF8" in args
    assert "--locale=C" in args


@pytest.mark.spec("req-tap-serving-session-cleanup-4")
def test_the_image_installs_the_sql_file_and_the_init_hook() -> None:
    text = _dockerfile_text()
    assert "COPY --chmod=0644 docker/postgres/session-cleanup.sql /opt/tap/postgres/session-cleanup.sql" in text
    # Wolfi's oci-entrypoint processes /var/lib/postgres/initdb/*; 0644 means it is sourced, not executed.
    assert (
        "COPY --chmod=0644 docker/postgres/initdb/50-tap-session-cleanup.sh "
        "/var/lib/postgres/initdb/50-tap-session-cleanup.sh" in text
    )


#: Directories the tap-db image already has, 0755, before any `COPY --chmod` (read from the published
#: image): `/opt` from the Wolfi base, `/var/lib/postgres/initdb` (and its parents) from
#: postgresql-18-oci-entrypoint. Any other directory a `COPY --chmod` writes into is created first.
_EXISTING_DIRECTORIES = frozenset({"/opt", "/var", "/var/lib", "/var/lib/postgres", "/var/lib/postgres/initdb"})


@pytest.mark.spec("req-tap-serving-session-cleanup-4")
def test_every_copy_chmod_destination_directory_is_created_0755_before_the_copy() -> None:
    """A `COPY --chmod` that creates its own parents may give them the file's mode, without execute.

    That is what the published tap-db did after PR# 1975 - tap: `/opt/tap` and `/opt/tap/postgres`
    came out `drw-r--r--`, the postgres user could not reach the SQL file, and initdb failed.
    """
    lines = _dockerfile_text().splitlines()
    created: set[str] = set()
    copies = 0
    for line in lines:
        install = re.match(r"^RUN install -d -m 0755 (?P<dirs>.+)$", line)
        if install:
            created.update(install.group("dirs").split())
        copy = re.match(r"^COPY --chmod=\S+ \S+ (?P<dest>/\S+)$", line)
        if copy:
            copies += 1
            # The destination's parent and each of its ancestors, e.g. /opt/tap/postgres, /opt/tap, /opt.
            ancestors = [copy.group("dest").rsplit("/", 1)[0]]
            while ancestors[-1].count("/") > 1:
                ancestors.append(ancestors[-1].rsplit("/", 1)[0])
            missing = [d for d in ancestors if d not in created and d not in _EXISTING_DIRECTORIES]
            assert not missing, f"{copy.group('dest')}: create {missing} with `install -d -m 0755` before the COPY"
    assert copies >= 2, "no COPY --chmod lines found (the check would pass vacuously)"


@pytest.mark.spec("req-tap-serving-session-cleanup-4")
def test_the_hook_runs_the_file_against_postgres_with_both_variables() -> None:
    hook = _HOOK.read_text(encoding="utf-8")
    # docker_process_sql is the entrypoint's psql runner: POSTGRES_USER, the local socket, ON_ERROR_STOP=1.
    assert "docker_process_sql" in hook
    assert "--dbname postgres" in hook
    assert '-v tap_database="$POSTGRES_DB"' in hook
    assert '-v tap_role="$POSTGRES_USER"' in hook
    assert "-f /opt/tap/postgres/session-cleanup.sql" in hook


@pytest.mark.spec("req-tap-serving-session-cleanup-5")
def test_the_sql_requires_both_variables_and_the_cron_database() -> None:
    sql = _sql_text()
    assert "\\set ON_ERROR_STOP on" in sql
    assert "\\if :{?tap_database}" in sql
    assert "\\if :{?tap_role}" in sql
    assert "current_database() = current_setting('cron.database_name')" in sql
    assert "CREATE EXTENSION IF NOT EXISTS pg_cron;" in sql


@pytest.mark.spec("req-tap-serving-session-cleanup-5")
def test_the_jobs_are_scheduled_as_tap_role_without_the_superuser_only_username_argument() -> None:
    sql = _sql_text()
    set_role = sql.index('SET ROLE :"tap_role";')
    reset_role = sql.index("RESET ROLE;")
    schedules = [m.start() for m in re.finditer(r"cron\.schedule_in_database\(\n", sql)]
    assert len(schedules) == 3
    assert all(set_role < at < reset_role for at in schedules)
    # Four arguments each (name, schedule, command, database): no fifth `username`, which needs a superuser.
    calls = re.findall(r"cron\.schedule_in_database\(\n(.*?)\n\);", sql, flags=re.DOTALL)
    for call in calls:
        assert len([line for line in call.splitlines() if line.strip()]) == 4, call
    assert "'tap-clear-expired-sessions'" in calls[0]
    assert ":'tap_database'" in calls[0]
    assert "'tap-clear-expired-cache'" in calls[1]
    assert ":'tap_database'" in calls[1]
    assert "'tap-purge-cron-run-history'" in calls[2]
    grant = "GRANT EXECUTE ON FUNCTION cron.schedule_in_database(text, text, text, text, text, boolean)"
    revoke = "REVOKE EXECUTE ON FUNCTION cron.schedule_in_database(text, text, text, text, text, boolean)"
    assert sql.index(grant) < set_role
    assert sql.index(revoke) > reset_role


@pytest.mark.spec("req-tap-serving-session-cleanup-6")
def test_the_run_history_purge_touches_only_tap_roles_old_rows() -> None:
    command = _dollar_quoted("tap_run_history_purge")
    assert command.startswith("DELETE FROM cron.job_run_details WHERE ")
    assert "username = current_user" in command
    assert "end_time < now() - interval '7 days'" in command


@pytest.mark.spec("req-tap-serving-session-cleanup-7")
@pytest.mark.spec("req-tap-serving-session-cleanup-9")
def test_the_cleanups_run_at_03_17_utc_and_the_purge_at_03_47_after_them() -> None:
    calls = re.findall(r"cron\.schedule_in_database\(\n(.*?)\n\);", _sql_text(), flags=re.DOTALL)
    schedules = {}
    for call in calls:
        name, schedule = (line.strip().rstrip(",") for line in call.splitlines()[:2])
        schedules[name] = schedule
    assert schedules == {
        "'tap-clear-expired-sessions'": "'17 3 * * *'",
        "'tap-clear-expired-cache'": "'17 3 * * *'",
        "'tap-purge-cron-run-history'": "'47 3 * * *'",
    }
    # The clock the schedules are read on is UTC, stated at initdb.
    assert _initdb_settings()["cron.timezone"] == "UTC"


@pytest.mark.spec("req-tap-serving-session-cleanup-5")
def test_the_setup_is_one_transaction_that_leaves_an_existing_grant_alone() -> None:
    sql = _sql_text()
    begin = sql.index("\nBEGIN;\n")
    commit = sql.index("\nCOMMIT;\n")
    statements = (
        "\nCREATE EXTENSION IF NOT EXISTS pg_cron;",
        '\nGRANT USAGE ON SCHEMA cron TO :"tap_role";',
        '\nSET ROLE :"tap_role";',
        "\nRESET ROLE;",
        "  REVOKE EXECUTE ON FUNCTION cron.schedule_in_database(",
    )
    assert all(begin < sql.index(statement) < commit for statement in statements)
    assert sql.count("cron.schedule_in_database(\n") == 3
    # The temporary grant and its revoke both sit inside the same "tap_role did not already hold it" branch.
    branch = "\\if :tap_role_already_schedules\n\\else\n  "
    assert sql.count(branch + "GRANT EXECUTE ON FUNCTION cron.schedule_in_database(") == 1
    assert sql.count(branch + "REVOKE EXECUTE ON FUNCTION cron.schedule_in_database(") == 1
    assert "has_function_privilege(:'tap_role', 'cron.schedule_in_database(" in sql


# --- The cache delete (req-tap-serving-session-cleanup-9) ------------------------------------------
#
# The test settings swap the cache for LocMemCache, so these build a DatabaseCache over a `tap_cache`
# table that `createcachetable` makes inside the test's transaction, as boot makes it.

_CACHE_TABLE = "tap_cache"


def _database_cache() -> DatabaseCache:
    call_command("createcachetable", _CACHE_TABLE, database="default", verbosity=0)
    return DatabaseCache(_CACHE_TABLE, {"OPTIONS": {"MAX_ENTRIES": 100_000}})


def _cache_entry(cache: DatabaseCache, key: str, expires: datetime) -> str:
    """Write ``key`` through DatabaseCache, then set its ``expires`` column directly."""
    cache.set(key, f"value-{key}", timeout=3600)
    stored = cache.make_and_validate_key(key)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE tap_cache SET expires = %s WHERE cache_key = %s", [expires, stored])
        assert cursor.rowcount == 1
    return key


def _cache_keys() -> set[str]:
    """The user-facing keys in the table (DatabaseCache stores ``<prefix>:<version>:<key>``)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT cache_key FROM tap_cache")
        stored = {row[0] for row in cursor.fetchall()}
    return {key.split(":", 2)[2] for key in stored}


def _database_now() -> datetime:
    """PostgreSQL's ``now()``, the clock the scheduled statement reads.

    Inside the test's transaction it is fixed at the transaction's start, while DatabaseCache reads
    Python's wall clock, which is later. Expiries are placed against this clock and at least a minute
    from it, so both clocks put every row on the same side, however slowly the test runs.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT now()")
        now: datetime = cursor.fetchone()[0]
    return now


def _cache_rows(cache: DatabaseCache, now: datetime) -> dict[str, datetime]:
    """Expiries at least a minute from ``now``, well away from the sub-second boundary."""
    offsets = {
        "old": -timedelta(days=30),
        "hour-ago": -timedelta(hours=1),
        "minute-ago": -timedelta(minutes=1),
        "in-a-minute": timedelta(minutes=1),
        "in-an-hour": timedelta(hours=1),
        "in-a-week": timedelta(days=7),
    }
    return {_cache_entry(cache, key, now + offset): now + offset for key, offset in offsets.items()}


def _run_scheduled_cache_delete() -> int:
    with connection.cursor() as cursor:
        cursor.execute(_dollar_quoted("tap_cache_cleanup"))
        deleted: int = cursor.rowcount
    return deleted


@pytest.mark.spec("req-tap-serving-session-cleanup-9")
def test_the_scheduled_cache_command_is_the_one_statement() -> None:
    assert _dollar_quoted("tap_cache_cleanup") == "DELETE FROM tap_cache WHERE expires < now()"


@pytest.mark.django_db
@pytest.mark.spec("req-tap-serving-session-cleanup-9")
def test_the_scheduled_cache_delete_removes_exactly_the_rows_databasecache_treats_as_expired() -> None:
    cache = _database_cache()
    now = _database_now()
    rows = _cache_rows(cache, now)
    expired = {key for key, at in rows.items() if at < now}
    unexpired = set(rows) - expired
    assert expired and unexpired
    assert _cache_keys() == set(rows)

    # Before the job: DatabaseCache already reads the expired rows as missing and the rest as present.
    assert {key for key in rows if not cache.has_key(key)} == expired

    deleted = _run_scheduled_cache_delete()

    assert deleted == len(expired)
    assert _cache_keys() == unexpired
    # Every surviving row is still served, with its value.
    assert {key: cache.get(key) for key in unexpired} == {key: f"value-{key}" for key in unexpired}


@pytest.mark.django_db
@pytest.mark.spec("req-tap-serving-session-cleanup-9")
def test_the_cull_and_the_scheduled_cache_delete_agree_on_the_same_rows() -> None:
    """Run Django's own cull and the job on identical rows; they leave the same survivors.

    Below MAX_ENTRIES, `_cull` runs only its first statement, the expired-row delete, which is the
    set the job must match; above it, the cull goes on to evict live rows, which the job never does.
    """
    cache = _database_cache()
    now = _database_now()

    first = _cache_rows(cache, now)
    with connection.cursor() as cursor:
        # The arguments DatabaseCache._base_set passes: the alias, the cursor, now to the second, the count.
        cache._cull("default", cursor, timezone.now().replace(microsecond=0), len(first))  # type: ignore[attr-defined]
    kept_by_cull = _cache_keys()
    cache.clear()
    assert _cache_keys() == set()

    second = _cache_rows(cache, now)
    assert set(second) == set(first)
    _run_scheduled_cache_delete()
    kept_by_job = _cache_keys()

    assert kept_by_job == kept_by_cull == {key for key, at in first.items() if at > now}
