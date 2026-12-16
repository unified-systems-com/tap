-- Daily deletion of expired Django sessions and expired database-cache rows, scheduled inside
-- PostgreSQL by pg_cron (req-tap-serving-session-cleanup, specs/spec-tap-serving.md).
--
-- ONE setup, two places it runs:
--   * the tap-db container: docker/postgres/initdb/50-tap-session-cleanup.sh runs this file once,
--     at first initdb, as the cluster superuser (POSTGRES_USER), connected to `postgres`;
--   * Amazon RDS for PostgreSQL: an operator runs it once, as the rds_superuser master user,
--     connected to the `postgres` database, after pg_cron is in shared_preload_libraries
--     (the RDS steps are in that requirement).
--
-- Run it with psql, connected to the database named by cron.database_name (`postgres`), passing
-- two variables. Neither has a default: a missing one is an error, never a guess.
--
--   psql -v ON_ERROR_STOP=1 -d postgres \
--        -v tap_database=<TAP's database> -v tap_role=<the role that owns django_session and tap_cache> \
--        -f session-cleanup.sql
--
-- Re-running it is safe: CREATE EXTENSION IF NOT EXISTS, and pg_cron replaces a job scheduled
-- again under the same name by the same role. A run that fails changes nothing (one transaction).
--
-- The jobs run AS tap_role, not as the administrator: the deletes need nothing beyond what TAP's
-- own role already has on its own tables, and pg_cron (unlike a superuser) lets an rds_superuser
-- schedule a job only for its own current role, so the job is scheduled after SET ROLE.
-- On RDS the administrator must be a member of tap_role (GRANT <tap_role> TO <admin>) for SET ROLE.

\set ON_ERROR_STOP on

-- Refuse a run that is missing either variable.
\if :{?tap_database}
\else
  DO $$BEGIN RAISE EXCEPTION 'session-cleanup.sql: pass -v tap_database=<TAP database>'; END$$;
\endif
\if :{?tap_role}
\else
  DO $$BEGIN RAISE EXCEPTION 'session-cleanup.sql: pass -v tap_role=<role that owns django_session and tap_cache>'; END$$;
\endif

-- Refuse to run anywhere but pg_cron's metadata database: that is where the extension lives.
-- current_setting() itself errors when pg_cron is not in shared_preload_libraries.
SELECT current_database() = current_setting('cron.database_name') AS in_cron_database \gset
\if :in_cron_database
\else
  DO $$BEGIN RAISE EXCEPTION 'session-cleanup.sql: connect to the database named by cron.database_name'; END$$;
\endif

-- Everything from here to COMMIT is one transaction: an error stops psql (ON_ERROR_STOP), the
-- transaction rolls back, and no half-installed job set or temporary grant is left behind.
BEGIN;

CREATE EXTENSION IF NOT EXISTS pg_cron;

-- tap_role schedules its own jobs (below) and, for the run-history purge, deletes its own rows
-- of cron.job_run_details, so it needs the schema; this grant stays. pg_cron grants SELECT and
-- DELETE on cron.job_run_details to PUBLIC under a row-level policy limiting each role to its own
-- rows, so the purge needs no table grant. USAGE also lets tap_role call cron.schedule, which
-- pg_cron leaves executable by PUBLIC, to schedule jobs as itself in this database; that is
-- stated in req-tap-serving-session-cleanup.
GRANT USAGE ON SCHEMA cron TO :"tap_role";

-- schedule_in_database is revoked from PUBLIC by pg_cron. When tap_role cannot already execute it
-- (a superuser always can), it is granted for the scheduling and revoked again before COMMIT; a
-- privilege tap_role held before this file ran is left exactly as it was.
SELECT has_function_privilege(:'tap_role', 'cron.schedule_in_database(text, text, text, text, text, boolean)', 'EXECUTE')
    AS tap_role_already_schedules \gset
\if :tap_role_already_schedules
\else
  GRANT EXECUTE ON FUNCTION cron.schedule_in_database(text, text, text, text, text, boolean) TO :"tap_role";
\endif

SET ROLE :"tap_role";

-- The schedule is in cron.timezone, which the tap-db image sets to UTC explicitly (RDS: GMT by
-- default). The time of day was ruled by the maintainer on 2026-12-15 (Q151).
--
-- The command is exactly what Django's `clearsessions` does for the database session backend
-- (django/contrib/sessions/backends/db.py, SessionStore.clear_expired:
-- `filter(expire_date__lt=timezone.now()).delete()`). tap/tests/test_session_cleanup.py runs the
-- statement inside the tap_session_cleanup dollar quotes and checks it against clear_expired.
SELECT cron.schedule_in_database(
    'tap-clear-expired-sessions',
    '17 3 * * *',
    $tap_session_cleanup$DELETE FROM django_session WHERE expire_date < now()$tap_session_cleanup$,
    :'tap_database'
);

-- The same delete for Django's database cache (CACHES["default"], table tap_cache, created by
-- `createcachetable` with `expires timestamp with time zone NOT NULL`), so expired rows do not wait
-- for the next cull, which runs only when a write finds more than MAX_ENTRIES rows (ruled Q174b,
-- at the same 03:17). Its own job, so a failure of one delete neither rolls back nor hides the other.
-- `expires < now()` is Django's own test for an expired row: DatabaseCache.get_many treats a row
-- with `expires < tz_now()` as missing and deletes it, and _cull's first statement is
-- `DELETE ... WHERE expires < %s` with now truncated to the second. tap/tests/test_session_cleanup.py runs the statement
-- inside the tap_cache_cleanup dollar quotes against DatabaseCache itself.
SELECT cron.schedule_in_database(
    'tap-clear-expired-cache',
    '17 3 * * *',
    $tap_cache_cleanup$DELETE FROM tap_cache WHERE expires < now()$tap_cache_cleanup$,
    :'tap_database'
);

-- pg_cron writes one cron.job_run_details row per run and never removes them. This keeps the
-- history (cron.log_run stays on, so a failed run is queryable) and deletes this role's rows once
-- they are older than the retention below: 7 days, pg_cron's own README recommendation, ruled by
-- the maintainer on 2026-12-15 (Q151).
SELECT cron.schedule_in_database(
    'tap-purge-cron-run-history',
    '47 3 * * *',
    $tap_run_history_purge$DELETE FROM cron.job_run_details WHERE username = current_user AND end_time < now() - interval '7 days'$tap_run_history_purge$,
    current_database()
);

RESET ROLE;

\if :tap_role_already_schedules
\else
  REVOKE EXECUTE ON FUNCTION cron.schedule_in_database(text, text, text, text, text, boolean) FROM :"tap_role";
\endif

COMMIT;
