# Upgrading to TAP 0.10

TAP 0.10.0 is the release. Upgrading from 0.9.x is a move to a fresh grid, as described below: 0.10 starts only on a fresh grid and does not carry grid data over. A plugin declares `requires_tap = ">=0.10.0"`.

The sections on the release candidates, `v0.10.0-rc.N`, are kept as history of what each candidate added. Each candidate was a prerelease and was never marked latest.

## What 0.10.0-rc.2 adds over rc.1

rc.2 is the first candidate that carries the 0.10 preflight and edge fixes below. It changes nothing
about the fresh-grid rule that follows: 0.10 still starts only on a fresh grid.

- **A node name over the column limit is refused at preflight** (#2253). The entity name column holds
  255 characters. A node whose name is longer is refused at the schema phase, before anything is
  written, naming the entity and its path. Both the payload's name and the envelope's name are
  measured as written. Before rc.2 the batch failed later, at the database. Edge names are not refused
  by this check; their limit is deferred to tap#743.
- **A re-imported edge keeps the name the grid derived for it** (#2246). The import no longer
  overwrites an existing edge's name from its envelope.
- **A type can declare that its producer or a cascade ends it** (#2244). A type may declare that its
  producer, or a cascade, ends it. An inherited `ENDED_BY` is checked and acts only on its two values.
  A cascade-ended type with no visible container is a validation warning, not a failure.
- **The may-require step-up is tested end to end** (#2245). The step-up path is walked from request to
  refusal, including the refusal a bearer caller gets.
- **The agent-write step-up criteria are marked built** (#2240). The auth and AI specs state the
  required set wherever they name a gating set.

A plugin whose tests need the re-imported-edge fix (#2246), for example qualys's convergence test,
should pin `>=0.10.0-rc.2`. A pin of `>=0.10.0-rc.1` would also admit rc.1, which does not have the fix.

**Upgrading to 0.10 is a breaking change.** TAP 0.10 starts only on a fresh grid. It does not read,
migrate or carry over grid data written by 0.9.x or any earlier release. A 0.10 boot on a database
that holds older grid data stops at its schema preflight, before anything is migrated or written,
with this refusal:

> This database holds grid data written by a TAP release older than 0.10.0 … Back up this data
> first, then follow docs/upgrading-to-0.10.md (req-boot-schema-floor).

The cause is per-key provenance (`req-grid-flip-nested`). From 0.10 on, every key of a dimension map
or a tracked field records the batch that set it, and a writer removes only its own keys. Data
written before 0.10 carries no such record, and TAP does not reconstruct one.

## Back up first, then decide

Before anything else, back up the current data. Then decide what to do with it.

TAP provides this guidance only. It does not validate, inspect or migrate the data a field
deployment holds. Only you know what on your grid can be collected again and what cannot: data a
collector gathered can be collected again. Data entered by hand, such as exceptions, risk
decisions, recommendations or anything written in the UI, cannot. Decide what you need from the
backup before you reset.

A database whose migrations were recorded by an older release is refused even when it holds no
grid data, for example an empty 0.9.x install. The cure is the same reset.

## 1. Stop the stack and copy its data (0.9.x)

`tap-backup` is new in 0.10, and it runs only on 0.10. On a 0.9.x install, back up by stopping the
stack and copying what it holds, as below, or by taking a snapshot of the disk while the stack is
stopped. These steps are for the compose stack in this repository. A deployment that overrides
compose should read its own `docker compose config`.

1. Stop everything, the database included, so its files do not change while they are copied:

   ```sh
   scripts/dc stop
   ```

   Optional but recommended: before stopping, also take a `pg_dump -Fc` of the database, which is
   portable across Postgres versions.

2. Copy the named volumes. Each is named `<compose project>_<name>`; `docker volume ls` lists them.
   For each volume below, check that it exists first: `docker run -v` creates a volume it cannot
   find, so a mistyped name copies an empty one without complaint. Then copy it, and check that the
   archive holds files before going on:

   ```sh
   docker volume inspect <project>_<name> >/dev/null    # fails if the name is wrong
   docker run --rm -v <project>_<name>:/v -v "$PWD":/out alpine tar -C /v -cpf /out/<name>.tar .
   tar -tf <name>.tar | head                              # must list files, not only ./
   ```

   - `postgres_data` (the `db` service, at `/var/lib/postgresql/data`): the database. It is a raw
     Postgres data directory, so it restores only onto the same Postgres major version, the 0.9.x
     `db` image.
   - `files` (the `web` service, at `/var/lib/tap/files`, `TAP_FILES_ROOT`): the file store.
   - `plugin_data` (the `web` service, at `/var/lib/tap/plugin-data`, `TAP_PLUGIN_DATA_ROOT`):
     plugin state.
   - Not needed, because they are rebuilt: `venv`, `uv_cache` and `tailwind_bin`.

3. Copy these from the host, outside the volumes:
   - the boot profile in use, `boot/<TAP_BOOT_PROFILE>.boot.json`, and `boot/derived/` if it exists;
   - `.env` and `.env.local`, and any deploy-config env file that supplies `DATABASE_URL` and
     `SECRET_KEY`. These are secret: keep the copy private (mode `0600`);
   - the secrets root, the host directory compose binds read-only at `/run/tap-secrets`
     (`TAP_SECRETS_ROOT`; `./tap_secrets` in the dev compose). These files are secret;
   - the installation directory, where there is one: the directory named by `TAP_INSTALLATION_DIR`
     (`identity.json`, the minted secret key and the role passwords). The dev compose does not set
     it; `operator_sso` and baked deployments do. It is secret;
   - optionally `logs/` (file logs and boot run records), if you want the history.

4. Write down the image tags: `TAP_VERSION`, and `docker image ls` for the `web` and `db` images. A
   copy restores only onto the same versions.

5. If you are staying on 0.9.x for now, run `scripts/dc up -d` and stop here.

## 2. Reset and boot 0.10

Only once the copy is complete and checked, and you have decided what you need from it:

1. Remove the old grid. For the compose stack this deletes the volumes, and with them the data:

   ```sh
   scripts/dc down -v
   ```

2. Move to 0.10: check out or install the 0.10 release, with plugins released for 0.10. Every
   plugin moves to 0.10 together.
3. Start it and boot it, as for a new install: `scripts/dc up -d`, then `manage.py boot` with your
   profile (`scripts/spawn-session.sh` does both for a session stack).

## 3. Collect again

- Run your collectors again. A collector's data comes back as it was gathered, stamped per key from
  its first write.
- Import again any GRIFT you wrote by hand.
- Re-enter, from your backup, anything entered by hand that you decided to keep.

History from before 0.10 is not carried over. A backup taken before 0.10 is refused on restore into
0.10, which reads only its own backups.

## What changes in what you write

### Reconcile authority and budget are set per run configuration

A collector's run retires what it no longer observes only when two switches are both on: the
collector's own, set by an operator with `manage.py arm_reconcile`, and its run configuration's
`reconcile_authority`. The budget, the most candidates one run hands to falsifiers, is the run
configuration's `reconcile_budget`. Core supplies no value for either.

- **Every collector configuration states both.** `reconcile_authority` is `true` or `false`, and
  `reconcile_budget` is an integer of at least 0. Nothing fills either in: a configuration without
  one is refused on that field, in the editor, through the API, in a boot profile and in a plugin's
  seed. A collector entry of a boot profile's `configurations` section that omits either stops the
  boot when the profile is loaded, before anything is written.
- **No other configuration states either.** An action's, an emitter's or a receiver's configuration
  that carries one of the fields is refused, with a message such as "reconcile_authority is not
  valid on an action configuration". Remove the field.
- **There is no unlimited budget.** A budget of 0 probes nothing. Before 0.10 a collector with no
  budget set used its class's default, and core used 100 behind that. Both are gone, and so is the
  collector's own `reconcile_budget` field.
- **`manage.py arm_reconcile` takes no `--budget`.** It sets the collector's switch only. A
  collector armed with it retires nothing until its configuration's `reconcile_authority` is also
  `true`, so arming is now two steps: arm the collector, and switch the configuration on.
- **A queued run keeps what it was opened with.** Authority and budget are read when the run is
  started from the page, the schedule or the command, not when a worker picks it up. Switching a
  configuration off, or lowering its budget, while a run waits affects the next run.
- **A configuration that holds no value refuses its run.** This can only be a row written outside
  the supported write paths. The run is refused when it is started, naming the field.

A plugin whose collector is not configurable ships that collector's one configuration in its seed,
so the plugin's seed is where its two values are stated. Every plugin released for 0.10 declares
them.

### A node name is measured as the model stores it

The preflight name check measures the name the writer stores, the model's `get_name()` on the row the
write will produce, not the raw field. A vendor node whose model cuts its name to fit the column now
imports, where rc.2 refused the raw value. A node whose stored name is still over 255 characters is
refused at the schema phase, before anything is written, with a `schema_validation_failed` issue that
names the entity, its path and its length. A partial update is measured on the merged row, so a value
it keeps counts too. A name the model cannot compute is refused, naming the model and the exception,
rather than measured raw. No operator action is needed. A plugin that sends long names should check its
import result for this issue.

## After the upgrade

From 0.10 on, back up with `tap-backup`.
