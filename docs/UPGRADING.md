# Upgrading TAP

Spec: [req-cicd-product-releases-4](../specs/spec-cicd-hardening.md#product-releases)

This file lists the steps an operator must take by hand when moving an existing TAP deployment to a
new release. Read the section for every release between the one you run and the one you are moving
to, oldest first.

**What counts as an upgrade step.** Anything an existing deployment must do by hand, or it breaks or
silently loses a feature: a new required setting, a database setting that is written only when a
volume is first created, a resource limit the new release needs raised. A change that takes effect
by pulling the new images and restarting is not an upgrade step and is not listed here; the
[CHANGELOG](../CHANGELOG.md) covers it.

**Where entries come from.** Every pull request that introduces such a step adds its entry to the
`Unreleased` section in the same pull request (the PR template carries the checkbox). When a release
is cut, `Unreleased` is renamed to that release and a new empty `Unreleased` section opens above it.
The release notes are the release's `CHANGELOG.md` section, so when a release has entries here, the
release PR adds a line there linking to this file's section for that release.
Each entry says what to do, why, how to check it, and which pull request introduced it.

Commands below use `scripts/dc`, the repository's Compose wrapper. A deployment that renders its own
Compose file (the AWS box, from
[tap-deploy-aws](https://github.com/unified-systems-com/tap-deploy-aws)) runs the same steps in its
own declaration and with `docker compose`.

## Unreleased (next: v0.10.0)

This release is v0.10.0, and it is a breaking change for every existing grid: TAP 0.10 starts only
on a fresh grid, and boot refuses a database that holds grid data from an older release (owner
ruling, 2026-12-29). Read entry 1 before you upgrade.

### 1. Back up, reset and collect again: 0.10 does not read grid data from 0.9.x or earlier

**What to do.** Follow [Upgrading to TAP 0.10](upgrading-to-0.10.md): stop the stack and copy its
data, decide what you need from it, reset, boot 0.10 with plugins released for 0.10, and collect
again. TAP gives the guidance only, and does not validate the data a deployment holds.

**Why.** 0.10 records which batch set each key of a dimension map or tracked field
(`req-grid-flip-nested`), and data written before it carries no such record. Rather than
reconstruct one, 0.10 breaks older grids on purpose.

**How to check.** A 0.10 boot on an old database stops at the schema preflight with exit 3 and the
message "This database holds grid data written by a TAP release older than 0.10.0", before anything
is migrated. After the reset, `manage.py showmigrations tap_grid` lists `0005_grid_data_floor` as
applied.

Introduced by PR# 2166 - tap.

### 2. Check for a group named `tap_grid_writer` before you upgrade; granting the new role is optional

**Before you upgrade, check for an existing group named `tap_grid_writer`.** Boot sync adopts a
group that already has a built-in role's name: it becomes the protected group for the role and its
members keep their membership. If your install has an ordinary group with exactly this name, every
member of it would gain `grid.read`, `grid.write` and `grid.import_grift` at the first boot on this
release, with no new grant. Rename that group or remove its members first. An install with no group
of that name has nothing to do.

**Granting the role is optional.** A new human role, `tap_grid_writer`, holds `grid.read`,
`grid.write` and `grid.import_grift`: enough to submit a GRIFT document that creates and updates grid
data, subject to each service's own checks. It holds no `grid.delete`, so a writer's document cannot
retire or delete anything. No existing role changes,
and apart from the case above nobody holds the role until an administrator grants it. It is a value of `auth.initial_grants` and
of an identity provider's `group_roles` in the boot record, beside `tap_viewer` and
`tap_agent_reader`.

To write through an agent over `/api/mcp/`, a person holds `tap_agent_reader` as well: every bearer
caller needs `ai.delegate`, and the writer role does not carry it.

**How to check.** Before upgrading, the admin's group list shows no group named `tap_grid_writer`,
or one with no members. After the first boot on this release the group is in that list, with the
members you expect.

## v0.9.0

This release is v0.9.0, not v0.8.1, because entry 2 is a breaking change: the boot record field
`auth.agent_oauth.signing_key_secret` is renamed `signing_key_ref`, with no alias, so a record that
still uses the old name, or a non-blank `TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET`, stops boot
(owner ruling Q215a). Do entry 2 before you upgrade if your record has an `auth.agent_oauth` block or
your environment sets that variable.

### 1. tap-db adds a third pg_cron job, for the cache: re-run the setup file on an existing volume

**What to do.** The pg_cron setup now schedules `tap-clear-expired-cache` beside the two jobs in
[v0.8.0 entry 2](#2-tap-db-runs-pg_cron-an-existing-data-volume-needs-its-settings-and-jobs).
A fresh volume gets all three at initdb. An existing volume gets the new job only when the setup
file runs again, with the new tap-db image running:

- **The volume already has the two jobs from v0.8.0 entry 2:** move the db container to the new
  image as in step 0 of that entry (`scripts/dc pull db`, `scripts/dc up -d db`, keeping the
  volume), wait for it to accept connections, then run its step 3 again. The pg_cron settings are already in place, so
  steps 1 and 2 are not needed. The file is one transaction and safe to re-run: the two existing jobs
  are replaced by identical ones under the same names.
- **The volume never had pg_cron:** follow v0.8.0 entry 2 with the new image; it schedules all three jobs.
- **Recreating the volume** (as in v0.8.0 entry 2) also gives all three.

On Amazon RDS, re-run the setup file as in `req-tap-serving-session-cleanup`, step 3.

**Why.** This release raises the cache's `MAX_ENTRIES` from Django's default of 300 to 100,000, so
allauth's live rate-limit counters are far less likely to be evicted before they expire (George,
Q174). It is headroom, not a guarantee: once a write finds more than 100,000 rows, Django's cull
still evicts a third of the live entries, rate-limit counters included. TAP's cache
(`DatabaseCache`, table `tap_cache`) deletes an expired row only when a read finds it or in that
cull, so with the higher limit expired rows would otherwise stay until the table reaches that size.
Without this step TAP works, but expired cache rows are not deleted daily. The `MAX_ENTRIES` change
itself needs no step: it takes effect when the web container runs the new image.

**How to check.**

```bash
scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "SELECT jobname, schedule FROM cron.job"'
```

lists `tap-clear-expired-sessions` and `tap-clear-expired-cache` at `17 3 * * *` and
`tap-purge-cron-run-history` at `47 3 * * *`. To see the cache job's runs after 03:17 UTC, add
`SELECT jobid, status, return_message, end_time FROM cron.job_run_details ORDER BY end_time DESC`.

**Introduced by** [tap#2005](https://github.com/unified-systems-com/tap/pull/2005), for
issue [tap#2002](https://github.com/unified-systems-com/tap/issues/2002)
(`req-tap-serving-session-cleanup-9` and `req-tap-serving-cache-capacity-1` in
[spec-tap-serving.md](../specs/spec-tap-serving.md)).

### 2. Rename `auth.agent_oauth.signing_key_secret` to `signing_key_ref` in the boot record

**What to do.** If your boot record has an `auth.agent_oauth` block, rename its
`signing_key_secret` field to `signing_key_ref` and keep the value as it is. If you set
`TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_SECRET` (to anything but blank), rename that variable to
`TAP_BOOT_AUTH__AGENT_OAUTH__SIGNING_KEY_REF`. The secret itself (for example `auth:agent-oauth`)
keeps its key and its file name.

**Why.** Code scanners treat any `*_secret` field holding a string as a hard-coded credential. They
flagged records whose field only names a secret (George, Q215). There is no alias: a record or
environment that still uses the old name is refused, with the server on or off. Boot stops with
`the record's auth.agent_oauth.signing_key_secret was renamed auth.agent_oauth.signing_key_ref`, or
the same message for the variable. The web server leaves the agent authorization server off.

**How to check.** `scripts/dc exec -T web uv run --no-sync python manage.py boot --check` passes, and
`git grep -n signing_key_secret -- boot/` (or a search of your own record) finds nothing.

**Introduced for** issue [tap#2030](https://github.com/unified-systems-com/tap/issues/2030)
(`req-boot-variable-resolution-10` in [spec-tap-boot-v0.md](../specs/spec-tap-boot-v0.md)).


### 3. `link_external_identity` takes `--provider`, `--user-id`, `--as` and `--reason`; the v0.8.0 flags are gone

**What to do.** If a script or runbook calls `manage.py link_external_identity` with v0.8.0's flags,
change it. One command now links both kinds of upstream identity, an `auth.idp_jwt` issuer and a
`saml` provider, and every link is attributed to an administrator and audited (owner ruling Q181c):

| v0.8.0 | v0.9.0 |
| --- | --- |
| `--issuer <id>` | `--provider <id>` (an `auth.idp_jwt` issuer or a `saml` provider) |
| `--user <username>` | `--user-id <TAP user id>` |
| `--unlink` | `manage.py unlink_external_identity --provider <id> --subject <value> --as <admin> --reason "<why>"` |
| (none) | `--as <admin username>`, required: an active user holding `auth.manage_users` |
| (none) | `--reason "<why>"`, required: written to the audit record |

```bash
scripts/dc exec web uv run --no-sync python manage.py link_external_identity \
  --provider teleport --subject <value> --user-id <TAP user id> --as <your admin username> --reason "<why>"
```

The old flags are not accepted: each names its replacement and the command stops. Existing links are
unchanged; only the command's interface moved.

**Why.** SAML needs the same linking, and a link decides who someone is, so it is now always
attributed to a named administrator with a reason, for both kinds.

**How to check.** `manage.py link_external_identity --issuer x` stops with "use --provider". A link
writes one log record `identity linked: kind=... provider=... user=... actor=... reason=...`.

**Introduced by** the SAML identity PR, [tap#1982](https://github.com/unified-systems-com/tap/issues/1982)
(`req-tap-auth-idp-jwt-4`, `req-tap-auth-saml-identity-3`).

### 4. An `auth.idp_jwt` email match now writes a link the first time; to stop someone, unlink them

**What to do.** Only if an `auth.idp_jwt` issuer in your record states `email_match` (an object, not
`null`). Nothing in the record changes. What changes is how you stop a person: remove their access with
`manage.py unlink_external_identity --provider <issuer id> --subject <value> --as <admin> --reason "<why>"`.
Removing `email_match`, or changing the user's email, no longer stops someone who has already signed in
by email, because their first matched call wrote a link.

**Why.** Owner rulings Q184d and Q216 (2026-12-17) put `idp_jwt` on the same rule as a `saml`
provider's email auto-join. The first email match writes an `ExternalIdentity` link, audited like a
manual one, and every later call uses only that link. Unlinking deactivates the link, and an email
match never bypasses a deactivated link, so an unlinked person is not re-joined by email. Before this
release the email was matched again on every call and nothing was written.

**How to check.** After a caller's first call admitted by email, the log has one
`identity linked by email match: kind=idp_jwt provider=<issuer id> user=<id> ... reason='email_match'`
record, and `link_external_identity`'s unlink counterpart finds that subject as linked.

**Introduced by** the SAML identity PR, [tap#1982](https://github.com/unified-systems-com/tap/issues/1982)
(`req-tap-auth-idp-jwt-10`).

### 5. Optional: an `idp_jwt` issuer may vouch for the email itself (`issuer_vouches_for_email`)

**What to do.** Nothing, unless an `auth.idp_jwt` issuer matches users by email
([v0.8.0 entry 5](#5-optional-accept-an-upstream-identity-providers-signed-token-on-the-mcp-route-authidp_jwt)),
its tokens carry no verified-flag claim, **and you know the issuer only ever puts an email it has
itself verified in that claim** (its documentation says so, or you control what it emits). A missing
flag alone is not a reason: with vouching on, TAP treats the signed email as proof the caller owns
it, and an unverified address would let someone match an existing user within your allow-lists. For
such an issuer, replace `email_verified_claim` with `"issuer_vouches_for_email": true`:

```json
"email_match": {
  "email_claim": "email",
  "issuer_vouches_for_email": true,
  "allowed_domains": ["example.com"],
  "allowed_emails": []
}
```

State exactly one of `email_verified_claim` and `issuer_vouches_for_email`. Only `true` is
accepted, and it is never assumed from a missing `email_verified_claim` (owner ruling Q178a). Every
other rule is unchanged: the allowed domains and emails, the first match writes a link (entry 4), an email two active users share matches
neither, a link always wins, and a deactivated link still refuses the person. Every MCP user still
needs `tap_agent_reader`.

**Why.** Some issuers put only an email they have verified in the token and send no flag saying so.
Without this option, such an issuer could match no one by email.

**How to check.** `manage.py boot` refuses an `email_match` that states both, neither, or `false`.
A token whose email names one active user in an allowed domain then runs as that user, with no
verified-flag claim in it.

**Introduced by** [tap#2007](https://github.com/unified-systems-com/tap/issues/2007)
(`req-tap-auth-idp-jwt-11` in
[spec-tap-auth-agent-oauth-v0.md](../tap_auth/specs/spec-tap-auth-agent-oauth-v0.md)).

## v0.8.0

Released by [tap#1875](https://github.com/unified-systems-com/tap/pull/1875).

### 1. Declare `TAP_TRUSTED_PROXY_COUNT`: the web container does not start without it

**What to do.** Set `TAP_TRUSTED_PROXY_COUNT` to the number of proxies in front of TAP that each add
one `X-Forwarded-For` entry.

- **Behind one proxy** (for example `tap-nginx` on the AWS box): set `TAP_TRUSTED_PROXY_COUNT=1`,
  together with the proxy declaration it is read through: `TAP_TRUSTED_PROXY_IPS` (the proxy's
  addresses) and `TAP_SECURE_PROXY_SSL_HEADER` (the scheme header in Django's form, for example
  `HTTP_X_FORWARDED_PROTO,https`). A count above 0 with no proxy declared refuses to start.
- **Nothing in front** (a local development stack): 0. The checked-in `.env` already sets
  `TAP_TRUSTED_PROXY_COUNT=0`, and `scripts/spawn-session.sh`, `scripts/codespace-env` and the CI
  overlay write 0, so these stacks need no action.

The AWS box already declares 1 beside its trusted proxy
([tap-deploy-aws#7](https://github.com/unified-systems-com/tap-deploy-aws/pull/7)). Images older
than this release ignore the variable, so it can be set before the image is moved.

**Why.** TAP now reads the client address from `X-Forwarded-For`, and only from a declared proxy at
the declared count; allauth's login rate limits key on that address. The count has no default: the
setting is required by `docker-compose.yml` (`${TAP_TRUSTED_PROXY_COUNT:?...}`), by
`docker/entrypoint.sh` and by `tap/settings.py`. A deployment behind a proxy that leaves the count at
0 still starts, but every client then has the proxy's address and shares one rate-limit bucket.

**How to check.** `scripts/dc config | grep TAP_TRUSTED_PROXY_COUNT` shows the value; with the
variable unset, Compose refuses to render the file and names it. A malformed value stops the web
container with a `TAP-ABORT: proxy:` line naming `TAP_TRUSTED_PROXY_COUNT` in `scripts/dc logs web`.

**Introduced by** [tap#1974](https://github.com/unified-systems-com/tap/pull/1974)
(`req-tap-serving-proxy-5`, `req-tap-serving-proxy-6` in
[spec-tap-serving.md](../specs/spec-tap-serving.md)).

### 2. tap-db runs pg_cron: an existing data volume needs its settings and jobs

**What to do.** The pg_cron settings and the two scheduled jobs are written only when the database
is first created (initdb), so an existing data volume has neither. Both roads below need a tap-db
image that includes [tap#1984](https://github.com/unified-systems-com/tap/pull/1984): the image
published from tap#1975 alone cannot read the setup file, so its first initdb fails. On a
repository stack the image comes from `TAP_VERSION` in `.env` (or `TAP_DB_IMAGE` in `.env.local`), so
move that to the release first. Pick one:

- **Recreate the volume.** Fine for a deployment with no users to keep, such as a staging box; this
  is what the AWS box does (George, Q151 c). Locally: `scripts/dc down -v`, then `scripts/dc up -d`.
  Everything in the database is lost, so re-run the boot afterwards.
- **Apply the settings and the setup by hand**, keeping the data. Two things must hold before any
  setting changes: the db container runs the **new** tap-db image (an older image has no pg_cron, so
  preloading it there stops the database from starting), and PostgreSQL is accepting connections.
  The settings must then be in place, with PostgreSQL restarted, before the setup file runs, because
  the file reads `cron.database_name`, which exists only once pg_cron is preloaded. Wait for
  readiness after every restart. The order:

  ```bash
  # A helper used below: wait until PostgreSQL in the db container accepts connections.
  wait_db() { until scripts/dc exec -T db sh -c 'pg_isready -q -U "$POSTGRES_USER" -d postgres'; do sleep 2; done; }

  # 0. Move the db container to the new image, KEEPING the data volume (never `down -v` on this path).
  #    `up -d` recreates the container on the newly pulled image and reattaches the same volume.
  scripts/dc pull db
  scripts/dc up -d db
  wait_db
  # Confirm the running image has pg_cron: this must return one row. No row means the old image is
  # still running; stop here and fix the image before going on.
  scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "SELECT name, default_version FROM pg_available_extensions WHERE name = '\''pg_cron'\''"'

  # 1. See what is preloaded now.
  scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -tAc "SHOW shared_preload_libraries"'
  ```

  If that prints nothing, preload pg_cron alone:

  ```bash
  scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -c "ALTER SYSTEM SET shared_preload_libraries = '\''pg_cron'\''"'
  ```

  If it prints libraries, keep them and add pg_cron: for `pg_stat_statements`, set
  `'pg_stat_statements,pg_cron'` in the same command. Then:

  ```bash
  scripts/dc restart db
  wait_db

  # 2. The four pg_cron settings the image states at initdb, then restart again (two take effect only at start).
  scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres \
    -c "ALTER SYSTEM SET cron.database_name = '\''postgres'\''" \
    -c "ALTER SYSTEM SET cron.use_background_workers = on" \
    -c "ALTER SYSTEM SET cron.timezone = '\''UTC'\''" \
    -c "ALTER SYSTEM SET cron.log_run = on"'
  scripts/dc restart db
  wait_db

  # 3. The setup file, as the image's init hook runs it.
  scripts/dc exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
    -v tap_database="$POSTGRES_DB" -v tap_role="$POSTGRES_USER" \
    -f /opt/tap/postgres/session-cleanup.sql'
  ```

  The file is `docker/postgres/session-cleanup.sql`; the image installs it at
  `/opt/tap/postgres/session-cleanup.sql`. It runs as one transaction and is safe to re-run. This
  order is stated in `req-tap-serving-session-cleanup` and is being reworded there
  ([tap#1976](https://github.com/unified-systems-com/tap/issues/1976), item 1); it has not been run
  on a volume created before this release. Amazon RDS has its own procedure in that requirement.

**Why.** TAP keeps sessions in the database and nothing deleted expired ones, so `django_session`
grew for the life of an installation. tap-db now includes pg_cron, which deletes expired sessions
daily (`tap-clear-expired-sessions`) and purges its own run history (`tap-purge-cron-run-history`).
Without this step the database starts and TAP works, but the cleanup never runs.

**How to check.**

```bash
scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres \
  -c "SELECT jobname, schedule, database, username, active FROM cron.job"'
```

lists `tap-clear-expired-sessions` in TAP's database and `tap-purge-cron-run-history` in `postgres`,
both under TAP's role and active.

**Introduced by** [tap#1975](https://github.com/unified-systems-com/tap/pull/1975), fixed by
[tap#1984](https://github.com/unified-systems-com/tap/pull/1984)
(`req-tap-serving-session-cleanup` in [spec-tap-serving.md](../specs/spec-tap-serving.md)).

### 3. Declare `TAP_WORKFLOW_POOL` and raise `max_connections` for the workflow queue

**What to do.**

- Set `TAP_WORKFLOW_POOL` on the web service. It is the workflow queue's pool size: a whole number of
  at least 1, digits only, no default. Every shipped deployment uses 4 (George, Q128a). The
  repository's `docker-compose.yml` declares it, so local stacks need no action; the AWS box declares
  it ([tap-deploy-aws#6](https://github.com/unified-systems-com/tap-deploy-aws/pull/6)).
- Raise PostgreSQL's `max_connections` to at least the deployment's connection budget, which the new
  queue increases. The repository's `docker-compose.yml` went from 162 to 182 (the development
  budget, which includes the test lane); the AWS box went to 170 (tap-deploy-aws#6).

**Why.** Workflow runs now run on their own worker queue, so a waiting parent never holds a
collector thread. The entrypoint and the settings refuse a stack that does not declare the pool. The
queue's worker process and threads hold database connections, so a database left at its old ceiling
can run out of connections under load.

**How to check.** A missing or malformed pool stops the web container with a `TAP-ABORT: queue:` line
naming `TAP_WORKFLOW_POOL` in `scripts/dc logs web`. Compare the budget with the database's ceiling; the
second number must be at least the first:

```bash
scripts/dc exec -T web uv run --no-sync python -c 'from tap.serving import connection_budget; print(connection_budget())'
scripts/dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d postgres -tAc "SHOW max_connections"'
```

**Introduced by** [tap#1963](https://github.com/unified-systems-com/tap/pull/1963)
(`req-tap-cares-workflow-queue` in
[spec-tap-cares-workflow.md](../tap_cares/specs/spec-tap-cares-workflow.md);
`req-tap-serving-connection-budget` in [spec-tap-serving.md](../specs/spec-tap-serving.md)).

### 4. Django admin is off unless the boot profile turns it on

**What to do.** If you use Django admin at `/admin/`, add `web.django_admin_enabled: true` to your
boot record:

```json
"web": {
  "django_admin_enabled": true
}
```

The environment can set it over the record: `TAP_BOOT_WEB__DJANGO_ADMIN_ENABLED=true`. The committed
development records `boot/core_dev.boot.json` and `boot/core_dev_agent.boot.json` already turn it on,
so stacks booted from them need no action. A local copy of an older record (for example a gitignored
`boot/*__dev.boot.json`) does not have it. No other committed record turns it on, and a shipped or
customer record should leave it off. If you do not use `/admin/`, do nothing.

**Why.** TAP has its own user management, and an operator has `manage.py` on the host, so the admin
login was a second password login surface (George, Q150). Undeclared now means off. With it off,
every `/admin/` path, the admin login included, answers 404 to a signed-in user, and an anonymous
visitor is sent to TAP's sign-in instead. A value that is not a boolean (in the record) or a true or
false word (in the environment) leaves admin off. Settings logs it and `manage.py boot` refuses it.
Recovering an account does not depend on admin. Use `manage.py` in the web container:

```bash
scripts/dc exec web uv run --no-sync python manage.py createsuperuser
scripts/dc exec web uv run --no-sync python manage.py changepassword <username>
```

**How to check.** The boot record shows the resolved `web.django_admin_enabled` and the layer that
set it. From outside, signed in (send your session cookie):
`curl -s -o /dev/null -w '%{http_code}' <host>/admin/` gives `404` when admin is off. Signed out, the
same request is a `302` either way, so look at where it goes instead:
`curl -s -o /dev/null -w '%{redirect_url}' <host>/admin/` points to TAP's sign-in when admin is off,
and to `/admin/login/` when it is on.

**Introduced by** [tap#1988](https://github.com/unified-systems-com/tap/pull/1988)
(`req-tap-auth-django-admin` in
[spec-tap-auth-v0.md](../tap_auth/specs/spec-tap-auth-v0.md)).

### 5. Optional: accept an upstream identity provider's signed token on the MCP route (`auth.idp_jwt`)

**What to do.** Nothing, unless TAP sits behind a front door that signs in the user and forwards its
own signed token, as Teleport MCP access does (`Authorization: Bearer {{internal.id_token}}`). For that
case, declare the issuer in the boot record's `auth` section. Every field is required, and nothing is
defaulted:

```json
"auth": {
  "idp_jwt": [
    {
      "id": "teleport",
      "description": "Teleport MCP access in front of /api/mcp/",
      "issuer": "https://<proxy>",
      "jwks_url": "https://<proxy>/.well-known/jwks-oidc",
      "audience": "<the exact aud your tokens carry>",
      "user_claim": "sub",
      "scopes": ["grid.read", "grid.discover", "health.read", "plugins.read"],
      "leeway_seconds": 0,
      "jwks_cache_seconds": 300,
      "email_match": null
    }
  ]
}
```

Read `issuer`, `audience` and `user_claim` off one decoded token (header and payload only). `scopes`
may name only read capabilities. `leeway_seconds` 0 and `jwks_cache_seconds` 300 are TAP's
conventions (owner ruling 2026-12-15). Then link each person once, as a user who already exists in TAP:

```bash
scripts/dc exec web uv run --no-sync python manage.py link_external_identity \
  --issuer teleport --subject <user_claim value> --user <TAP username>
```

From v0.9.0 this command takes different flags; see
[Unreleased entry 3](#3-link_external_identity-takes---provider---user-id---as-and---reason-the-v080-flags-are-gone).

Every MCP user, linked or matched by email, needs the `tap_agent_reader` role: it carries `ai.delegate`,
which every agent call requires (owner ruling Q178b). To match by email
instead of linking each person, set `email_match` to an object stating all four of its fields:
`email_claim`, `email_verified_claim`, a non-empty `allowed_domains`, and `allowed_emails`
(`[]` means no per-address restriction within those domains). An entry missing any of them is
refused at boot (`req-tap-auth-idp-jwt-8` in the spec). An installed MCP plugin accepts these tokens
from mcp-tap v0.1.3, the first release whose `requires_tap` names this one.

**Why.** Teleport authenticates the user and forwards a token its cluster signed. Before this release
TAP read every bearer value as an OAuth token it had issued itself, and refused Teleport's as
`revoked`. Nothing changes for an install that declares no `auth.idp_jwt`.

**How to check.** `manage.py boot` prints `[auth] idp_jwt issuer <id>: trusted for ...` and refuses a
record with a missing field, a write scope, or a repeated id. With `email_match: null`, as in the example,
a call with an unlinked subject is refused `401`, with one `tap_auth.auth_failed` log record of kind `idp_jwt` and reason
`unknown_principal`. A linked user's `tsh mcp connect` then completes an MCP `initialize`.

**Introduced by** [tap#1991](https://github.com/unified-systems-com/tap/pull/1991)
(`req-tap-auth-idp-jwt` in
[spec-tap-auth-agent-oauth-v0.md](../tap_auth/specs/spec-tap-auth-agent-oauth-v0.md)), with the
follow-up from [tap#1998](https://github.com/unified-systems-com/tap/issues/1998).
