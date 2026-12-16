# shellcheck shell=bash
# Schedule the daily expired-session and expired-cache deletes inside PostgreSQL
# (req-tap-serving-session-cleanup).
#
# The image copies this file into /var/lib/postgres/initdb/, which is the init directory Wolfi's
# postgresql-18-oci-entrypoint processes (its equivalent of docker-library's
# /docker-entrypoint-initdb.d). It runs ONCE, when the entrypoint initialises an empty data
# directory, with the temporary server already started from the initdb-written postgresql.conf
# (which preloads pg_cron; see POSTGRES_INITDB_ARGS in docker/postgres/Dockerfile).
#
# It is SOURCED, not executed (the file is not executable), so the entrypoint's own
# docker_process_sql runs psql as POSTGRES_USER over the local socket with ON_ERROR_STOP=1, and a
# failure aborts initialisation under the entrypoint's `set -e` instead of leaving a cluster
# without the job.
#
# The SQL is shared with Amazon RDS, where an operator runs the same file by hand: this script
# only supplies the two variables, from the same environment that created the database and role.

docker_process_sql \
	--dbname postgres \
	-v tap_database="$POSTGRES_DB" \
	-v tap_role="$POSTGRES_USER" \
	-f /opt/tap/postgres/session-cleanup.sql
