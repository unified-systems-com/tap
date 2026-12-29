# TAP Full Backup

## Philosophy

This spec owns the **full backup**: an off-grid copy of everything needed to boot an identical TAP
instance, taken by one command and checked by another. It fills a gap that canon already names.
[`spec-tap-serving.md`](spec-tap-serving.md) makes a deployment crash-safe "enough for a backup to
mean something" and says that "producing and testing backups is a separate spec and a separate
claim." This is that spec.

There are three ways to carry a TAP instance somewhere else, and they answer different questions:

| Tier | Carries | Verb | Version-bound? |
| --- | --- | --- | --- |
| **Export** (GRIFT, `export_grift`) | Grid nodes and edges, re-stamped as one new captured batch | *Merge* this data into another grid | No: GRIFT is the portable interchange format ([`req-grift-format`](../tap_grid/specs/spec-grift-v0.md)) |
| **Full backup** (this spec) | The whole database, the boot profile, the instance's identity, plugins that cannot be downloaded again, file logs | *Replace* an instance with this one, or start a clone of it | Yes: the same TAP and plugin versions |
| **Frozen containers** (future) | Images plus volume snapshots | *Resurrect* the machine | Yes, down to the Postgres data-file format |

The export is deliberately partial. `Batch` is `INTERNAL_ONLY` (`tap_grid/models.py:2504`), so an
export re-stamps everything it carries into a single captured batch, and it carries no users, no
history, no source batches and no plugin code. That is correct for merging data between grids and
wrong for getting an instance back. The full backup is the tier that keeps all of it.

**Revised 2026-12-20 (owner ruling Q304).** The first version of this spec was written before the
installation identity ([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity)),
the initializer, the file store and the plugin data directories existed. Measured against that code,
its restore could not work. It loaded the dump in pre-boot, but the entrypoint runs the initializer
before pre-boot. The initializer refuses a TAP database that carries no installation stamp, and the
stamp is a database comment that `pg_dump` without `--create` never carries (tested on Postgres 18.7:
the custom-format dump has no DATABASE or COMMENT entry, and `--create` cannot be combined with
`--single-transaction`). This revision makes four changes:

- Restore is a road of the initializer, the one component that
  [`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation) already
  allows to load a database. A host step prepares it.
- The file store, the plugin data and the installation volume become components.
- Encryption covers the whole archive, not only the secrets.
- Every choice that changes what an archive holds is a declaration with no default.

Four convictions shape the requirements below.

**Forensic by default; flags only subtract.** The default archive is the most complete copy the
tool can make. An operator removes things on purpose, by name, and the removal is written into the
archive. A component added to TAP later is included by default until someone decides otherwise,
because a forgotten inclusion is recoverable and a forgotten exclusion is discovered during the
restore that needed it.

**Every gap is declared.** A backup that is silently missing something is worse than one that is
openly missing it, because nobody looks for what the record says is present. Each component
therefore carries one of four states in the manifest: included, omitted (and by whom), not captured
(and why), or none exists. Absence is never silent.

**Verified means restored.** Reading a dump's table of contents proves the header parses, not that
the data loads. A backup is called restorable only after it has been loaded into a scratch database
and its row counts compared.

**A backup tool must work when the instance does not.** Backups are taken most urgently when
something is already wrong. The tool therefore needs only the database's address, the installation
volume and the file tree. It does not need a healthy boot, loaded plugins or Django settings. The
installation volume is on that list because activation re-keys the owning role: on an initialized
installation, the password in the deploy config's `DATABASE_URL` is the bootstrap password that no
longer works, and the live one is kept in the volume.

**Every choice is declared.** Whether the instance keeps serving, whether the secret key and the
secret values travel, and whether the archive is encrypted change what an archive holds and who can
read it. So each one is stated on every run, and none has a default (owner ruling 2026-12-20).

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Complete Copy | One command captures everything needed to boot an identical instance: database, file store, plugin data, installation identity, boot profile, environment, non-downloadable plugins, and file logs. |
| 2. | Declared Contents | The archive states what it contains, what was left out and why, and who took it for what reason, so a reader a year later can trust it without guessing. |
| 3. | Proven Restorable | A backup can be checked end to end, from member hashes through an actual restore into a scratch database. |
| 4. | Secrets Stay Controlled | The archive is encrypted under a password unless the operator declares otherwise, and secret values travel only when declared and never without a password. |
| 5. | Restore Or Clone | An archive boots back into the same instance on a new host, or into a clone with its own identity, and the operator chooses which. |
| 6. | Phases | The database, the files, or both can be taken on their own, and the manifest says which. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-backup-tiers | [Three Tiers, One Name Each](#three-tiers-one-name-each) | Proposed | Export merges, backup replaces, frozen containers resurrect |
| req-tap-backup-forensic-default | [Forensic By Default](#forensic-by-default) | Proposed | Everything in; `--only db` or `--only files` picks a phase, `--skip` subtracts by component; both recorded |
| req-tap-backup-command | [The Command](#the-command) | Proposed | Settings-free `tap/backup.py`; `manage.py backup` wrapper in `tap_boot`; owner password from the installation volume |
| req-tap-backup-declarations | [Required Declarations](#required-declarations) | Proposed | `--reason`, `--mode`, `--secret-key`, `--secrets`, and a password or `--no-password`; none has a default |
| req-tap-backup-output | [Output And Packing](#output-and-packing) | Proposed | Staging inside the output directory; `.partial` then rename; `--replace` |
| req-tap-backup-manifest | [The Manifest](#the-manifest) | Proposed | Acquisition, instance, contents; `--reason` mandatory |
| req-tap-backup-integrity | [Member Hashes](#member-hashes) | Proposed | `SHA256SUMS` detects corruption; an out-of-band archive digest is the trust anchor |
| req-tap-backup-safe-read | [Safe Archive Reading](#safe-archive-reading) | Proposed | One checked reader: no traversal, links, duplicates or unknown paths |
| req-tap-backup-database | [The Database](#the-database) | Proposed | `pg_dump -Fc` through the primitive shared with `req-boot-snapshot` |
| req-tap-backup-boot | [Boot Profile And Identity](#boot-profile-and-identity) | Proposed | The active profile byte-identical, derived profile, run records |
| req-tap-backup-env | [Environment](#environment) | Proposed | Every registered TAP variable, as a compose `.env`; an unregistered one fails `create` |
| req-tap-backup-installation | [Installation Volume](#installation-volume) | Proposed | Grid id and activation facts; secret key and minted secrets only when declared; never role passwords |
| req-tap-backup-file-store | [File Store](#file-store) | Proposed | The OCFL storage root, copied object by object after the database snapshot |
| req-tap-backup-plugin-data | [Plugin Data](#plugin-data) | Proposed | `state` directories in; `cache` directories omitted by default; live mode needs a consistent-copy method |
| req-tap-backup-plugins | [Plugins That Cannot Be Downloaded](#plugins-that-cannot-be-downloaded) | Proposed | Classify every plugin; vendor source for what a pin cannot reproduce; never execute plugin code |
| req-tap-backup-secrets | [Secrets](#secrets) | Proposed | Inventory always; values only with `--secrets include`, under a password; pointer envelopes recorded as pointers |
| req-tap-backup-secrets-encryption | [Secret Encryption](#secret-encryption) | Retired | Replaced 2026-12-20 by `req-tap-backup-encryption`: the whole archive is encrypted |
| req-tap-backup-encryption | [Archive Encryption](#archive-encryption) | Proposed | tar, then zstd, then AES-256-GCM in segments; PBKDF2-HMAC-SHA256; through the FIPS OpenSSL |
| req-tap-backup-logs | [File Logs](#file-logs) | Proposed | Everything under `logs/` |
| req-tap-backup-app-logs | [Application Logs](#application-logs) | Proposed | Backlog: consider gathering stderr logs; not critical path |
| req-tap-backup-consistency | [Consistency Point](#consistency-point) | Proposed | `--mode live` or `--mode maintenance`, required; one database snapshot, files after it; maintenance stops web and workers |
| req-tap-backup-verify | [Verify](#verify) | Proposed | Hashes and manifest always; `--restore` into a scratch DB |
| req-tap-backup-restore-prepare | [Restore Prepare](#restore-prepare) | Proposed | Host step: check, decrypt, write `.env`, the record and a `restore-pending` identity |
| req-tap-backup-restore | [Restore](#restore) | Proposed | The initializer's restore road: same grid id, new role passwords, version gate with same-or-newer Postgres |
| req-tap-backup-clone | [Clone](#clone) | Proposed | A new identity and recorded lineage; the mode for a second host while the original runs |
| req-tap-backup-periodic | [Scheduled Backups](#scheduled-backups) | Proposed | Backlog: recurring task plus retention |

### Three Tiers, One Name Each
----
RID: `req-tap-backup-tiers`  

Status: `Proposed`

TAP has three mechanisms for carrying an instance, and each has one name and one job. Documentation,
commands and code use these names and do not blur them:

- **Export**: GRIFT, merged *into* a grid. Portable across versions and grids. Partial by design.
- **Full backup**: this spec. Replaces an instance *with* the archived one, or seeds a clone of it.
  Requires matching versions. Complete by design. A **seed**
  ([`spec-tap-baked-instance.md`](spec-tap-baked-instance.md)) is a full-backup archive baked in CI
  for many new instances to start from; it is a third boot mode of this tier, not a fourth tier.
- **Frozen containers**: images plus volume snapshots. Not specified yet; the
  copy-on-write volume snapshot that [`req-boot-snapshot`](spec-tap-boot-v0.md#pre-migrate-snapshot)
  names as its scale upgrade path belongs to this tier.

A full backup never substitutes for an export, or the reverse. When an operator needs to move data
across a version boundary, the answer is a GRIFT export, not a forced restore.

The term **boot profile** means the `boot/*.boot.json` recipe. The term **run record** means the
per-run log written by `tap_boot/record.py` under `logs/boot/`
([`req-boot-obs-record`](spec-tap-boot-observability.md)). Canon currently uses "boot record" for
both; this spec uses the two distinct names.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-tiers-1 | Distinct Commands | Proposed | The backup command and the export command are separate entry points; neither accepts the other's output. | |
| req-tap-backup-tiers-2 | Mismatch Points To Export | Proposed | A restore refused for a version mismatch names the GRIFT export as the cross-version route in its error. | |

### Forensic By Default
----
RID: `req-tap-backup-forensic-default`  

Status: `Proposed`

With no `--only` and no `--skip`, `create` captures every component in this spec: the database, the
file store, plugin data, the installation volume, the boot profile, the environment, plugins that
cannot be downloaded again, and file logs. Secret values and the secret key are in or out by
declaration ([`req-tap-backup-declarations`](#required-declarations)). When they are declared out,
the manifest records them `omitted` with `by: request`, like any other subtraction.

**Phases.** `--only` takes one of two phases, so an operator can take just the database or just the
files (owner ruling 2026-12-20):

| Phase | Components |
| --- | --- |
| `db` | The database dump |
| `files` | The file store, plugin data, the installation volume, plugins that cannot be downloaded again, and file logs |

The manifest, the member hashes, the boot profile and the environment are in every archive, whatever
the phase. Every component outside the chosen phase is recorded `omitted` with `by: request`. With
no `--only`, both phases are taken.

Flags only remove things. They name components, not paths, and they subtract from whatever `--only`
selected:

| Flag | Removes |
| --- | --- |
| `--skip db` | The database dump |
| `--skip file-store` | The file store |
| `--skip plugin-data` | The plugin data directories |
| `--skip local-plugins` | Vendored source, wheels and forensics for plugins that cannot be downloaded again |
| `--skip logs` | The file logs under `logs/`, including run records |
| `--exclude-history` | Table data for history tables (schema still dumped) |
| `--exclude-transient` | Table data for sessions and task-queue state (schema still dumped) |

The boot profile, the environment, the manifest and the member hashes cannot be skipped. Without them
the archive cannot be read or restored.

Two flags *add* beyond the default, because the default is sized for "boot an identical instance on
a connected machine":

- `--vendor-all`: also bundle source for plugins that *can* be downloaded, for an air-gapped restore.
- `--include-caches`: also take plugin `cache` directories ([`req-tap-backup-plugin-data`](#plugin-data)).
  Not built until a consumer needs plugin caches (owner ruling Q398e, 2026-12-28); until then it is
  refused.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-forensic-default-1 | Default Is Complete | Proposed | `create` with no `--only` and no `--skip` produces an archive whose manifest marks every capturable component `included`. The only other states allowed are those this spec names: secret material and the secret key `omitted, by: request` when declared out; plugin `cache` directories and `.dev-credentials` `omitted, by: default`; `db-roles` and `app-logs` `not-captured`; a component this instance has none of `none-exists`. | |
| req-tap-backup-forensic-default-2 | Skips Are Recorded | Proposed | Each `--skip`/`--exclude-*` flag produces an `omitted` entry with `by: request` for its component. | |
| req-tap-backup-forensic-default-3 | New Components Default In | Proposed | The component registry has no default-off state; secret material and the secret key are in or out only by declaration, and a component added without a decision is included. | Enforced by a test over the registry |
| req-tap-backup-forensic-default-4 | Unskippable Core | Proposed | `--skip` of the manifest, hashes, boot profile or environment is refused with a message naming why. | |
| req-tap-backup-forensic-default-5 | Phases | Proposed | `--only db` produces an archive holding the database, manifest, hashes, boot profile and environment, with every `files` component `omitted, by: request`; `--only files` produces the same with the database `omitted, by: request`. | |

### The Command
----
RID: `req-tap-backup-command`  

Status: `Proposed`

The implementation lives in `tap/backup.py` as a **settings-free primitive**, the same shape as the
pre-migrate snapshot ([`req-boot-snapshot-6`](spec-tap-boot-v0.md#pre-migrate-snapshot)). It runs as
`python -m tap.backup <create|verify|inspect|restore-prepare>` and needs only the database's address,
the installation volume, the file tree, and (for plugin classification) the installed environment's
distribution metadata. It does not call `django.setup()`, import plugins, or require a completed boot.

**The owner password comes from the installation volume.** Activation re-keys the owning role
([`req-tap-bake-activate`](spec-tap-baked-instance.md#activating-a-new-installation)), so on an
initialized installation the password in the deploy config's `DATABASE_URL` is the bootstrap password,
which no longer works. The tool reads the live one from the installation volume through the same
reader settings uses (`tap.installation_identity.settings_identity`). It replaces only the password in
the deploy config's `DATABASE_URL`, keeping its user, host, port and database
(`tap.installation_identity.with_database_password`). Where the record declares both identity fields `environment` (development and
CI), there is nothing on the volume and the environment's `DATABASE_URL` stands. The password is never
printed, logged or written into the manifest.

`manage.py backup` in `tap_boot` is a thin wrapper for operators used to management commands.
`tap_boot` owns it because restore and clone are boot sources ([`req-tap-backup-restore`](#restore)).
No new Django app is added.

The default output directory is `.tap-backups/` at the repository root, overridable with
`--output` or `TAP_BACKUP_DIR`. It is gitignored, like `.tap-snapshots/`. The directory is created
with mode `0700` and the archive written with mode `0600`, because the archive holds user records
and passkey registrations even when it holds no secrets. How the archive is staged and packed is
[`req-tap-backup-output`](#output-and-packing).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-command-1 | Runs Without Django | Proposed | `python -m tap.backup create` succeeds in an environment where `django.setup()` would fail (plugin import error), given every required declaration and a reachable database. | |
| req-tap-backup-command-2 | Wrapper Is Thin | Proposed | `manage.py backup` delegates to `tap.backup` with the same arguments and adds no behaviour. | |
| req-tap-backup-command-3 | Private By Mode | Proposed | The output directory is `0700` and the archive `0600` on creation. | |
| req-tap-backup-command-4 | Ignored By Git | Proposed | `.tap-backups/` and `.tap-restore-staging/` are in `.gitignore`. | |
| req-tap-backup-command-5 | Owner Password From The Volume | Proposed | On an initialized installation whose deploy-config `DATABASE_URL` still carries the bootstrap password, `create` connects with the owner password kept in the installation volume, and that password appears in no output, log or archive member. | The case the first version of this spec missed |

### Required Declarations
----
RID: `req-tap-backup-declarations`  

Status: `Proposed`

Every `create` declares the choices that change what an archive holds or who can read it. None has a
default (owner ruling 2026-12-20). A `create` missing any of them exits non-zero before it touches the
database, and names every missing one at once:

| Declaration | Values | Decides |
| --- | --- | --- |
| `--reason` | non-blank text | Why the archive exists ([`req-tap-backup-manifest`](#the-manifest)) |
| `--mode` | `live` or `maintenance` | Whether the instance keeps serving during the capture ([`req-tap-backup-consistency`](#consistency-point)) |
| `--secret-key` | `include` or `exclude` | Whether the Django secret key travels |
| `--secrets` | `include` or `exclude` | Whether secret values travel: the secrets root's envelopes and the installation volume's minted secrets ([`req-tap-backup-secrets`](#secrets)) |
| A password | an interactive prompt (`--password-prompt`), `--password-file PATH`, or `TAP_BACKUP_PASSWORD`; or `--no-password` | Whether the archive is encrypted ([`req-tap-backup-encryption`](#archive-encryption)) |

A password is never a command-line argument: arguments show in `ps` and in shell history, and the
manifest records the command line.

`--secret-key include` and `--secrets include` each require a password. With `--no-password` they are
refused, because a secret value never sits in an unencrypted archive.

The secret key is read from where the boot record declares it
([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity)): the
installation volume for `mint`, the secret store for a pointer, and the environment for
`environment`. For a pointer, `--secret-key` alone governs the envelope the pointer names, whatever
`--secrets` says: `exclude` omits that envelope (recorded `omitted, by: --secret-key exclude`) even
under `--secrets include`, and `include` carries it inside the encrypted archive. A pointer to a
remote store carries only its pointer envelope, whose value stays in that store; a pointer to the
local secrets root carries the envelope that holds the key. The key is never written to the
installation volume. Leaving it out costs little. TAP uses the key only to sign (sessions, signed paging
cursors, Django's signed tokens), and nothing at rest is encrypted under it. A restore without it
starts with a key minted afresh where the record declares `mint`. Every login session and every
outstanding signed link is then invalid, and no stored data is lost.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-declarations-1 | None Defaulted | Proposed | `create` missing any of `--reason`, `--mode`, `--secret-key`, `--secrets`, or a password source or `--no-password`, exits non-zero naming every missing declaration, before connecting to the database. | |
| req-tap-backup-declarations-2 | Secrets Need A Password | Proposed | `--no-password` together with `--secrets include` or `--secret-key include` is refused before anything is written. | |
| req-tap-backup-declarations-3 | Declarations Recorded | Proposed | The manifest's `acquisition` block records the value of every declaration, and records only whether a password was given, never the password. | |
| req-tap-backup-declarations-4 | Key From Its Declared Source | Proposed | For `mint` and `environment`, `--secret-key include` captures the key settings would use; for a pointer, the pointed-to envelope travels exactly when `--secret-key include` is given; `--secret-key exclude` leaves no copy of the key in any member, including under `--secrets include` with a key pointer into the local secrets root. | |

### Output And Packing
----
RID: `req-tap-backup-output`  

Status: `Proposed`

`create` works inside the directory it writes to, so nothing is left in `/tmp` or anywhere else an
operator would have to remember to clean (owner ruling 2026-12-20):

1. It creates `<output>/tap-backup-<grid_id>-<UTC stamp>.staging/`, mode `0700`, and gathers the
   members there.
2. It packs them into one file beside the staging directory: `tap-backup-<grid_id>-<UTC stamp>.tar.zst`,
   or `….tar.zst.tapenc` when encrypted ([`req-tap-backup-encryption`](#archive-encryption)), written as
   `<name>.partial`.
3. It writes the digest sidecar ([`req-tap-backup-integrity`](#member-hashes)) as `<name>.digest.partial`.
4. It publishes: under `--replace`, it first renames any existing archive and sidecar of that name to
   `<name>.previous` and `<name>.digest.previous`. It then renames the sidecar into place, and the
   archive **last**, so a file under an archive's final name always has its sidecar beside it.
5. It removes the `.previous` pair and the staging directory.

A failure at any step before the archive's final rename removes the `.partial` files and the staging
directory, renames any `.previous` pair back, and leaves the output directory as it was.

**Secret material is never staged.** With `--secrets include` or `--secret-key include`, the secret
members are read from their sources and streamed into the packer. They never touch the staging
directory, so no plaintext secret is ever written to disk.

The members are packed as a POSIX tar and compressed with zstd (the standard library's
`compression.zstd` on the pinned Python) **before** any encryption, because ciphertext does not
compress. The database dump is already compressed by `pg_dump -Fc` and gains little; it is not
treated specially.

A name that already exists in the output directory is refused unless `--replace` is given. With
`--replace`, the old archive and its sidecar are kept as `.previous` until the new pair is in place,
so a failed `create` never costs the previous archive.

A `create` killed outright cannot clean up. It leaves a `.partial` file and a `.staging` directory,
which no reader accepts as an archive. The next `create` into the same directory names them and
removes them only if they carry the tool's marker.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-output-1 | Staging Inside | Proposed | During `create`, every file the tool writes lies under the output directory; nothing is written under `/tmp` or `TMPDIR`. | |
| req-tap-backup-output-2 | Nothing Half-Written | Proposed | A `create` that fails at any step leaves neither a `.partial` file nor a staging directory, and never a new archive under the final name; a previous archive kept under `--replace` stays under its name (`-output-4`). | One case per component |
| req-tap-backup-output-3 | Secrets Never Staged | Proposed | With `--secrets include`, no file written during `create` contains a secret value in plaintext. | |
| req-tap-backup-output-4 | Replace Is Explicit | Proposed | `create` refuses an existing name without `--replace`; with it, a `create` that fails at any step, including writing the sidecar, leaves the previous archive and sidecar intact under their names. | |
| req-tap-backup-output-6 | Archive Published Last | Proposed | A failure while writing or renaming the sidecar leaves no new archive under the final name: without `--replace` that name is empty, and with it the previous archive and sidecar are back under their names. | |
| req-tap-backup-output-5 | Compressed Before Encrypted | Proposed | The encrypted payload decrypts to a zstd stream, and that stream decompresses to the tar. | |

### The Manifest
----
RID: `req-tap-backup-manifest`  

Status: `Proposed`

`MANIFEST.json` is the first member of the archive and has three blocks, described by a JSON Schema
at `tap/schemas/backup-manifest.schema.json` with a description on every field.

- **`acquisition`**: who, when, where, with what, and why. It holds `reason` (from `--reason`,
  mandatory), `operator` (from git config or the environment, and marked unverified because both
  are locally mutable), `host`, the tool's TAP version and commit, `started_at`, `db_snapshot_at`,
  `finished_at`, and the exact command line. This block follows the forensic imaging practice of
  recording examiner, acquisition time, tool and notes.
- **`instance`**: the facts a restore gates on, and the facts that say what this instance is. It
  holds `grid_id`, the active boot profile id, TAP version and commit, whether the TAP tree was dirty,
  the digest of each image the stack runs (web and database), the Postgres server version and the
  `pg_dump` client version, the installed Postgres extensions with their versions, the migration head
  per Django app (read from `django_migrations`), the row count of every table (with
  `data_excluded: true` on tables whose data an exclusion flag left out), the plugin inventory summary
  ([`req-tap-backup-plugins`](#plugins-that-cannot-be-downloaded)), and every keystone
  ([`spec-grid-keystone.md`](../tap_grid/specs/spec-grid-keystone.md)), oldest first, with its name and
  description, so a reader can tell what an archive is without loading it. The keystones are read
  inside the dump's snapshot, like the row counts.
  Under `--only files` with the file store, the same facts are read in one `REPEATABLE READ`
  transaction with no dump, the read the file store is checked against, and
  `acquisition.facts_read_at` records its time (`instance.postgres.pg_dump` is null: no `pg_dump`
  runs). They are null only when the database is not read at all (`--only files --skip file-store`),
  and `instance.unknown` says why. The block
  also holds what the installation volume records about this installation's start
  (`instance.installation`, [`req-tap-backup-installation`](#installation-volume)) and the secret
  inventory's counts by form (`instance.secrets`, [`req-tap-backup-secrets`](#secrets)).
- **`contents`**: one entry per component, each in exactly one of four states:

| State | Meaning | Extra fields |
| --- | --- | --- |
| `included` | Present in the archive | `members` (the paths) |
| `omitted` | Deliberately left out | `by`: `default` or `request` |
| `not-captured` | Wanted, but the tool cannot reach it | `why` |
| `none-exists` | This instance has none of it | — |

`--reason` is mandatory for the same reason batch labels are
([`req-grid-service-batch-label-required`](../tap_grid/specs/spec-grid-service-batch.md)): an archive
with no stated purpose cannot be triaged later.

The `contents` block uses the same declare-then-check shape as the GRIFT contents declaration and the
`[fips]` block. What the manifest declares, `verify` checks against the tar.

One component is always declared even though it is not captured, so that its absence is visible:
`db-roles` (`not-captured`: cluster-level; the initializer re-keys the roles it needs, and boot
re-provisions the search role). The `media` entry the first version declared as `none-exists` is
replaced by the file store ([`req-tap-backup-file-store`](#file-store)), which is where uploaded
bytes live.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-manifest-1 | Schema Valid | Proposed | Every manifest `create` writes validates against `backup-manifest.schema.json`. | |
| req-tap-backup-manifest-2 | Reason Required | Proposed | `create` without a non-blank `--reason` exits non-zero before touching the database. | |
| req-tap-backup-manifest-3 | Four States Only | Proposed | Every component in the registry appears in `contents` with exactly one of the four states. | |
| req-tap-backup-manifest-4 | Migration Heads | Proposed | `instance.migrations` equals the latest applied migration per app in the dumped database. | |
| req-tap-backup-manifest-5 | Keystones Described | Proposed | `instance.keystones` lists every keystone in the dumped database, oldest first, with its name and description. | |

### Member Hashes
----
RID: `req-tap-backup-integrity`  

Status: `Proposed`

`SHA256SUMS` lists the SHA-256 of every other member, in `sha256sum` format so standard tools can
check it. `MANIFEST.json` is listed. The model is Postgres's `backup_manifest`, which hashes every
file and hashes itself.

Membership is exact: `verify` fails if a member is missing, if a member is present but not listed,
or if a hash differs.

**Member hashes detect corruption, not tampering.** Anyone who can rewrite the archive can rewrite
`SHA256SUMS` to match. Authenticity therefore rests on a **trust anchor held outside the archive**:
the SHA-256 of `SHA256SUMS`, called the *archive digest*. `create` prints it as its last line and
writes it to a sidecar file `<archive>.digest` beside the tar, so an operator can store it
separately (a password manager, a ticket, a second medium). `verify --expected-digest <hex>`
checks the archive against it, and restore and clone require it
([`req-tap-backup-restore`](#restore)). The sidecar travelling next to the archive is a
convenience for corruption checks only; it carries no more trust than the archive does.

A detached signature over `SHA256SUMS` is Future, and would replace the out-of-band digest as the
trust anchor once a signing key has a home.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-integrity-1 | Every Member Hashed | Proposed | `SHA256SUMS` lists every member except itself, and `sha256sum -c` passes on an extracted archive. | |
| req-tap-backup-integrity-2 | Corruption Detected | Proposed | Changing one byte of any member, without updating `SHA256SUMS`, makes `verify` fail and name that member. | |
| req-tap-backup-integrity-4 | Anchor Detects Rewrite | Proposed | An archive whose member and `SHA256SUMS` were both rewritten passes `verify` alone and fails `verify --expected-digest` with the original digest. | Proves hashes alone are not authenticity |
| req-tap-backup-integrity-5 | Digest Emitted | Proposed | `create` prints the archive digest and writes `<archive>.digest`; both equal the SHA-256 of the archived `SHA256SUMS`. | |
| req-tap-backup-integrity-3 | Extra Member Detected | Proposed | A member added to the tar after `create` makes `verify` fail. | |

#### Future
Detached signature over `SHA256SUMS` through the FIPS OpenSSL, once a signing key has a home.

### Safe Archive Reading
----
RID: `req-tap-backup-safe-read`  

Status: `Proposed`

Every read of an archive (`verify`, `inspect`, restore, clone) goes through one checked reader that
refuses, before extracting anything:

- absolute member paths, and any path containing a `..` segment;
- duplicate member names;
- symbolic links, hard links, device files, FIFOs, and anything else that is not a regular file or
  a directory;
- member paths outside the layout in [Archive Layout](#archive-layout).

Extraction happens only into a fresh staging directory created with mode `0700`, and every
extracted path is checked to resolve inside it. `tarfile.extractall` without these checks is never
used. Refusals name the offending member.

The same rules apply **recursively** to every archive nested inside the backup: plugin source tars,
installed-file tars and copied wheels (zip). Restore opens a nested archive only through the checked
reader, before any install tool sees it. The archive digest proves these bytes are the ones that
were captured; it does not make them safe to unpack.

`create` holds the same line when it builds nested archives. A source tar contains only regular
files whose resolved path lies inside the plugin's source root; symbolic links are recorded by name
in the forensics and never followed. An installed-file tar contains only `RECORD` entries that
resolve inside the distribution's install root; an entry pointing elsewhere aborts `create` and
names the plugin.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-safe-read-1 | Traversal Refused | Proposed | An archive with a member named `../x` or `/x` is refused by `verify` and restore, naming the member, with nothing written outside the staging directory. | |
| req-tap-backup-safe-read-2 | Links Refused | Proposed | An archive containing a symlink or hard link member is refused. | |
| req-tap-backup-safe-read-3 | Duplicates Refused | Proposed | An archive with two members of the same name is refused. | |
| req-tap-backup-safe-read-4 | Unknown Paths Refused | Proposed | A member outside the documented layout is refused. | |
| req-tap-backup-safe-read-5 | Nested Archives Checked | Proposed | A plugin source tar or wheel inside an otherwise valid backup that holds a `..` path, an absolute path, a link or a duplicate is refused by restore before any install tool runs. | |
| req-tap-backup-safe-read-6 | Capture Stays In Root | Proposed | A plugin tree containing a symlink to a file outside its root, or a `RECORD` entry resolving outside the install root, never puts that outside file in the archive; the `RECORD` case aborts `create`. | |

### The Database
----
RID: `req-tap-backup-database`  

Status: `Proposed`

The database is captured with `pg_dump --format=custom` into `db/tap.dump`, with the output of
`pg_restore --list` beside it as `db/toc.txt` for inspection without Postgres tools.

The dump and its table-of-contents check are **one function shared with the pre-migrate snapshot**
(`_take_snapshot()` in `tap/preboot.py`, [`req-boot-snapshot`](spec-tap-boot-v0.md#pre-migrate-snapshot)).
That function's dump-and-list core is the primitive `tap/pgdump.py`, which both callers and the
schema-parity tooling use, so connection handling, `PGPASSWORD` treatment and failure reporting cannot
drift apart.

A logical dump is the right tool for this tier: it is MVCC-consistent without an application lock,
covers the one database TAP uses, and loads into the same or a newer Postgres. Physical base
backups (`pg_basebackup`) copy the whole cluster, are tied to one Postgres major version, and belong
to the frozen-containers tier.

Cluster roles are not dumped. The owning role comes from the database image's initialisation, and
boot re-provisions the search role and its grants after migrate
([`req-boot-search-role`](spec-tap-boot-v0.md)). The manifest declares `db-roles` as
`not-captured` with that reason.

The migration heads and row counts in the manifest must describe the same data the dump holds. The
tool opens a `REPEATABLE READ` transaction, exports its snapshot (`pg_export_snapshot()`), reads the
heads and counts inside it, and passes the snapshot to `pg_dump --snapshot`. Counts taken outside
the dump's snapshot would make `verify --restore` fail on any instance that was being written to.

`--exclude-history` and `--exclude-transient` map to `pg_dump --exclude-table-data` over the history
tables and over session and task-queue tables respectively. The schema is always dumped, so a
restore still migrates cleanly.

**The client is never older than the server.** `create` refuses before dumping when the `pg_dump`
client's major version is older than the server's, and names both. GitLab's 2017 outage began with
backups that had failed on every run for this reason, unnoticed. Every failure of `create` exits
non-zero; none is reported only in a log.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-database-1 | Shared Primitive | Proposed | The backup and the pre-migrate snapshot call the same dump function; there is one `pg_dump` invocation site in `tap/`. | |
| req-tap-backup-database-2 | Whole Database | Proposed | With no exclusions, every table in the database appears as `TABLE DATA` in `db/toc.txt`. | |
| req-tap-backup-database-3 | Exclusions Keep Schema | Proposed | With `--exclude-history`, history tables appear in the TOC as tables with no `TABLE DATA` entry. | |
| req-tap-backup-database-4 | Old Client Refused | Proposed | A `pg_dump` client whose major version is older than the server's makes `create` exit non-zero, naming both versions, before any member is written. | |

### Boot Profile And Identity
----
RID: `req-tap-backup-boot`  

Status: `Proposed`

`boot/profile.boot.json` is the active boot profile, resolved from `TAP_BOOT_PROFILE` exactly as the
entrypoint resolves it. A derived development profile (`boot/<base>__dev.boot.json`) is captured too
when it exists, under `boot/derived/`, because a derived profile's plugin sources are what the
instance actually runs.

Run records under `logs/boot/` are captured under `boot/runs/` as part of the logs component.

The boot profile is captured byte for byte and restored byte for byte
([`req-tap-backup-restore-prepare`](#restore-prepare)). A restore never edits it. In particular it
does not rewrite a `grid_id: "mint"` declaration to name the archived grid id. The grid id travels
through the installation volume ([`req-tap-backup-installation`](#installation-volume)), which is
where a `mint` declaration reads it from.

The instance's environment is its own component ([`req-tap-backup-env`](#environment)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-boot-1 | Active Profile Captured | Proposed | The captured profile is byte-identical to the file boot would load for the current `TAP_BOOT_PROFILE`. | |
| req-tap-backup-boot-2 | Profile Never Edited | Proposed | After a restore, the boot profile on the new host is byte-identical to the archived one, including a `grid_id: "mint"` declaration. | |

### Environment
----
RID: `req-tap-backup-env`  

Status: `Proposed`

A restore on a separate host must start the stack with the same settings, so the backup captures
every environment variable TAP reads, by default (owner ruling 2026-12-20). It is written as
`env/tap.env`, in the dotenv form compose reads, so restore prepare can hand it to compose unchanged
([`req-tap-backup-restore-prepare`](#restore-prepare)).

**Every variable TAP reads is registered.** A registry in `tap/` names each variable that TAP's code,
its entrypoint or its compose files read, and gives it one class:

| Class | Captured | Example |
| --- | --- | --- |
| `setting` | Its value | `TAP_BOOT_PROFILE`, `TAP_BASE_URL`, `TAP_FIRST_ADMIN_LINK` |
| `wiring` | Its value, marked as host wiring that restore prepare shows and lets the operator change | `TAP_INSTALLATION_DIR`, `TAP_FILES_ROOT`, `TAP_PLUGIN_DATA_ROOT`, published ports, `DATABASE_URL` with its password removed |
| `secret` | Its value only under the matching declaration (`SECRET_KEY` under `--secret-key include`, any other secret under `--secrets include`), only inside an encrypted archive, and only in its own member, `env/secrets.env`, which is streamed into the packer and never staged, like every secret member ([`req-tap-backup-output`](#output-and-packing)) | `SECRET_KEY` under `secret_key: environment` |
| `minted` | Never: the initializer mints it again on restore (owner ruling 2026-12-20, "regenerate on a restore") | the owner and search role passwords, including the password inside `DATABASE_URL` |
| `runtime` | Never: set by the platform, by TAP for its own processes, or as the backup tool's own inputs (an archive never holds the password that opens it) | `HOSTNAME`, `PATH`, the initializer's hand-off, `TAP_BACKUP_PASSWORD`, `TAP_BACKUP_DIR` |

**An unclassified variable fails.** Before writing anything, `create` refuses any variable in the
environment that looks like TAP's (`TAP_*`, and the names Django and the database read) and is not
registered. It names each one. A guard holds the registry complete: an `os.environ` or `os.getenv`
read, or a compose or entrypoint reference, that names an unregistered variable fails the guard
suite. That is the same shape as the existing `files-root-resolution` guard. About sixty variables
are read today, and the registry is new work.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-env-1 | Every Registered Variable | Proposed | `env/tap.env` holds every `setting` and `wiring` variable set in the environment at capture, and `wiring` ones are marked. | |
| req-tap-backup-env-2 | Unclassified Fails | Proposed | A `TAP_`-prefixed variable that the registry does not name makes `create` exit non-zero naming it, before any member is written. | |
| req-tap-backup-env-3 | Registry Guarded | Proposed | A new `os.environ` read of an unregistered `TAP_` name in `tap/` or a `tap_*` app fails the guard suite, naming the file and line. | |
| req-tap-backup-env-5 | Secret Variables Never Staged | Proposed | With `--secret-key include` under `secret_key: environment`, `SECRET_KEY` appears only in the encrypted `env/secrets.env` member, no file written during `create` holds it in plaintext, and restore prepare writes the resulting `.env` mode `0600`. | |
| req-tap-backup-env-7 | Database URL Without Password | Proposed | `env/tap.env` carries `DATABASE_URL` with no password component, whether the URL's password is the bootstrap password or, under `environment` declarations, the live one; restore prepare requires the new host's bootstrap URL through `--set`. | |
| req-tap-backup-env-6 | Backup Inputs Not Captured | Proposed | With `TAP_BACKUP_PASSWORD` and `TAP_BACKUP_DIR` set, `create` neither refuses them as unclassified nor captures either in any member. | |
| req-tap-backup-env-4 | No Secret Unless Declared | Proposed | With `--secrets exclude` and `--secret-key exclude`, `env/tap.env` holds no `secret` or `minted` variable and nothing the credential-pattern scanner flags. | |

### Installation Volume
----
RID: `req-tap-backup-installation`  

Status: `Proposed`

The initializer keeps an installation's identity in its volume, `TAP_INSTALLATION_DIR`
([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation)).
A restore that keeps the instance's identity needs part of it:

| Part | Captured | Why |
| --- | --- | --- |
| The grid id, and the activation id it was stamped with | Always, as `installation/identity.json` | The restore road adopts the grid id ([`req-tap-bake-restore`](spec-tap-baked-instance.md#restoring-an-installation)) |
| The secret key, when the record declares `mint` | Only under `--secret-key include`, inside the encrypted archive | The one declaration that keeps the key on the volume |
| Minted secrets, `<volume>/secrets/<scope>/<key>.secret.json` ([`req-tap-bake-minted-secrets`](spec-tap-baked-instance.md#the-install-mints-what-it-can-generate)) | Only under `--secrets include`, inside the encrypted archive | They are not under the secrets root, so a secrets-root copy misses them. Minting one again on restore, such as the OIDC signing key, invalidates every token signed with the old one |
| The owner and search role passwords | Never | Re-minted on restore (owner ruling 2026-12-20) |
| Progress and first-admin state | Recorded in the manifest, never restored | They describe this installation's start, not the restored one's |

The archived `identity.json` never carries the secret key, even when the volume's copy does: the key,
when included, is its own encrypted member, `installation/secret_key`. The volume is read as plain
files. The tool never runs the initializer and never takes its lock.

The volume's `identity.json` fields map to that table as follows:

| Field | Rule |
| --- | --- |
| `schema`, `status` | Archived: the record's format and state, which a reader needs to interpret the rest |
| `grid_id`, `activation_id` | Archived |
| `secret_key` | Its own encrypted member, only under `--secret-key include` |
| `owner_password`, `search_password` | Never |
| `progress`, `first_login` | Manifest only |

The archived `identity.json` is built from the fields marked archived, never copied. A field in the
volume's `identity.json` that this field table does not name refuses `create`, naming the field: whether it may travel has not been decided (owner ruling Q327b, 2026-12-27), the same rule the
environment registry applies to an unregistered variable. A boot record that keeps anything in the
volume (a `mint`, named or pointer declaration) with no active identity there also refuses `create`,
because that record's identity lives nowhere else (owner ruling Q327a, 2026-12-27). A record that
declares `environment` for both fields keeps nothing there, and the manifest marks `installation`
`none-exists`. The manifest records progress, first-admin state and every minted secret's
`scope:key:kind` under `instance.installation`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-installation-1 | Identity Captured | Proposed | `installation/identity.json` holds the source's grid id and activation id, and no role password. | |
| req-tap-backup-installation-2 | Minted Secrets By Declaration | Proposed | With `--secrets include`, every minted envelope under the volume's `secrets/` is in the encrypted archive; with `exclude`, none is, and the manifest lists each by `scope:key:kind`. | |
| req-tap-backup-installation-3 | No Role Passwords | Proposed | No archive member, encrypted or not, contains either role password. | |
| req-tap-backup-installation-4 | Unclassified Fields Refused | Proposed | An `identity.json` carrying a field the table above does not name makes `create` exit non-zero, naming the field, with no archive written. | Owner ruling Q327b |
| req-tap-backup-installation-5 | Missing Volume Refused | Proposed | A record that keeps anything in the volume, with no active identity there, makes `create` exit non-zero; a record declaring `environment` for both fields gets `installation` `none-exists`. | Owner ruling Q327a |

### File Store
----
RID: `req-tap-backup-file-store`  

Status: `Proposed`

The file store ([`spec-tap-file-store.md`](spec-tap-file-store.md)) is an OCFL storage root under
`TAP_FILES_ROOT` that holds the bytes of every file entity. Graph rows without their files would look
valid and be broken, and neither the row counts nor the version gate would notice.

The store is write-once: content is never changed or deleted, and a new version or a rename only adds
([`req-tap-files-immutable`](spec-tap-file-store.md)). So a copy taken after the database snapshot
holds every byte the snapshot refers to, plus perhaps a few objects written since. An object's
root inventory is rewritten when it gains a version, so the tool does not read it: it copies each
object from its newest listed version, refusing when that version is damaged, as below, and then validates every copied object with the
store's own check. Objects the snapshot does not refer to are recorded in the
manifest as `after_snapshot` and kept.

The copy is taken from each object's newest version: a version directory enters the store whole,
its own inventory already written, so the highest version listed names exactly the versions to copy,
and its inventory pair becomes the copy's root inventory. A listed version whose own pair is missing
or does not read cleanly is therefore damage, never a write in progress: it refuses `create`, naming
the version, and an older version is never sealed in its place. Nothing is read
through a link: every source open is made relative to a directory already opened without following
one, so a directory cannot be swapped for a link between being checked and being read, and a link
met on the way refuses `create`, naming it. The configured root path's ancestors are trusted operator configuration
and are not checked; the rule starts at the configured root itself, which is opened without
following a link before `ocfl/` is looked for. The storage root may hold only what the store
writes there (its marker, its layout file and its layout extension's configuration, each with exactly
the bytes the store writes; it writes no copy of the OCFL specification text) and the hash-tuple
directories holding objects. Every one of the declared files must be present, since a copy
without one cannot be reopened, and any other entry would leave in the archive unscanned; either
refuses `create`, naming it. The objects are listed by walking the opened storage root through
directory fds, never the configured path again, and anything under the hash-tuple directories that
is not an object at its layout path refuses, naming it. A store root that cannot be read is
an error, never taken for one that does not exist. The archive's
`files/` holds the store root's `ocfl/` tree, so the copy is itself a store root the store's own check
can read. The backup tool holds the store read-only ([`spec-tap-file-store.md`](spec-tap-file-store.md),
`req-tap-files-gateway-5`): it never writes to the live store, and it finds the root through the
settings-free `tap_files/root.py`, because it runs without Django settings.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-file-store-1 | Every Referenced File | Proposed | Every file entity in the database read (the dump, or under `--only files` the read without one) resolves to an object in the archived store whose content digest matches. | |
| req-tap-backup-file-store-2 | Objects Consistent | Proposed | An object that gains a version while `create` is copying the store is archived as one consistent version set that passes the store's check. | |
| req-tap-backup-file-store-3 | Later Objects Recorded | Proposed | An object the copy's walk finds that no file entity in the database read refers to is in the archive and listed as `after_snapshot` in the manifest. The walk's one listing of the storage root is the copy's cut-off: an object published into a new hash-tuple directory after it is not taken. | tap#2163 |

### Plugin Data
----
RID: `req-tap-backup-plugin-data`  

Status: `Proposed`

Plugin data directories ([`spec-tap-plugin-data-directory.md`](../tap_plugins/specs/spec-tap-plugin-data-directory.md))
already carry the facts a backup needs
([`req-tap-plugin-datadir-backup-facts`](../tap_plugins/specs/spec-tap-plugin-data-directory.md)):
each directory's declared durability, a standard cache tag on every cache, and a report naming the
root. The tool reads the report's facts from the description files on disk, without importing a
plugin.

- `state` directories are included, under `plugin-data/<slug>/state/`, with their description file.
- `cache` directories are `omitted` with `by: default`, and the manifest names them. `--include-caches`
  would add them, for a seed build ([`req-tap-bake-seed`](spec-tap-baked-instance.md#the-seed)); it is
  not built until a consumer needs it (owner ruling Q398e).
- Per-run scratch (`.tap-runs`, `.tap-staging`) and core's other `.tap-*` names are never included;
  inside a directory, only its description file is taken from them. A `lost+found` directory at the
  volume root belongs to the filesystem and is not taken.
- The tool finds the volume from `TAP_PLUGIN_DATA_ROOT`, through its settings-free partner
  `tap_plugins/data_root.py`. Unset means no volume, and plugin data is `none-exists`. Every directory
  is opened through its parent's descriptor without following a link, as the file store's are.
- A directory whose description file is missing or does not match its schema refuses `create`, naming
  it: nothing else says whether it holds state. So does any entry at the volume root that is not named
  for a plugin slug.

A `state` directory may hold a live SQLite database or another file a plugin writes in place. In
`maintenance` mode the plugin's processes are stopped, so a file copy is consistent. In `live` mode, a
`state` directory is taken only when the plugin declares a consistent copy in its manifest, which core
records in the directory's description file
([`spec-tap-plugin-data-directory.md` § Manifest Declaration](../tap_plugins/specs/spec-tap-plugin-data-directory.md#manifest-declaration)).
The declaration names a method from a fixed list that TAP implements, today `sqlite`, and a list of
file patterns (owner ruling Q398a). Only a regular file can match, and never core's own names. TAP
copies each matching file through SQLite's online backup API, on a read-only connection, requires the
copy to pass SQLite's integrity check, and leaves out its `-wal`, `-shm` and `-journal` companions,
whose content the copy already holds. The name check applies to these files as to every other. The rest of the directory is copied as plain files while the instance serves,
and the manifest records that for each plugin (owner ruling Q398b). The declaration is data. TAP runs
its own copier and never imports or runs plugin code
([`req-tap-backup-plugins`](#plugins-that-cannot-be-downloaded)). A plugin that keeps a `state`
directory with no declared consistent copy is refused in `live` mode, by name, before the output
directory is touched, and the operator chooses `maintenance` or `--skip plugin-data`.

Plugin data contents are not pattern-scanned (owner ruling Q398d). Like the file store's objects, they
are data a plugin keeps on purpose, and a dataset that quotes example credentials would trip the
scanner without holding one. Every file name is checked for the secret-store families, and a hit
aborts `create`. The manifest records the component as `scanned: names-only`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-plugin-data-1 | State In, Cache Out | Proposed | Every `state` directory is in the archive, and every `cache` directory is `omitted, by: default` in the manifest. | |
| req-tap-backup-plugin-data-2 | Live Needs A Hook | Proposed | In `live` mode, a plugin with a `state` directory and no consistent-copy method makes `create` exit non-zero naming the plugin, before any member is written. | |
| req-tap-backup-plugin-data-3 | Declared Files Copied Consistently | Proposed | In `live` mode, every file a plugin's consistent-copy patterns match is in the archive as a database that opens and passes SQLite's integrity check, its companions are not, and the manifest lists it under the plugin's `copied_by_method`. | Owner rulings Q398a–b. |

### Plugins That Cannot Be Downloaded
----
RID: `req-tap-backup-plugins`  

Status: `Proposed`

Every installed plugin is classified from its PEP 610 `direct_url.json`, the same metadata
`tap_plugins/report.py:58` already reads. The question for each is: *could a fresh machine get these
exact bytes from the profile's pin alone?*

| Installed as | Profile source | Downloadable? | Archive carries |
| --- | --- | --- | --- |
| git, 40-hex commit pinned, matches installed | `git` + `commit` | Yes | Pin only (source too with `--vendor-all`) |
| git, no commit pin | `git` + `rev` | Pin by commit: a tag can move, so the inventory records the commit the install resolved to (`direct_url.json` `commit_id`) | That commit as the pin (source too with `--vendor-all`) |
| local wheel | `wheelhouse` | No | The wheel file, copied, and checked against the profile's `sha256` when one is declared |
| editable checkout | `editable` | No | Source tar of the working tree, plus forensics |
| path install | `path` | No | Source tar of the source path, plus forensics |
| no `direct_url.json` | — | No | The installed files listed in the distribution's `RECORD`, as a tar, flagged in the manifest |

`plugins/inventory.json` lists every plugin with its slug, distribution name, version, provenance
class, commit where known, and the downloadable verdict with its reason.

**The backup never executes plugin code.** It does not build, import or install anything. Building
a wheel would run the plugin's build backend and hooks, which is working-tree code with the backup's
environment (including `DATABASE_URL`) in reach, before any scan could look at the output. So the
archive carries **source**, and restore builds it. A source tar holds the files git tracks
(`git ls-files`), with their content as it is in the working tree, so uncommitted edits are
included; for a path install that is not a git checkout, every regular file under the source path
except `.git/`, virtual environments and `__pycache__/`. `--vendor-all` fetches each pinned
plugin's source at its commit (`git archive` over the pinned URL, with the install system's
credential when the source declares one) and stores it the same way; this is the one network step
in `create`, and it runs no fetched code. Restore then installs every vendored source through the
normal install path, which runs the build backend at a point where that code is about to run anyway
and where the archive has already been checked against its trust anchor
([`req-tap-backup-restore`](#restore)).

**Forensics** for an editable or path plugin that is a git checkout: `HEAD`, the remote URL with
any user-info (`user:token@`) stripped, `git status --porcelain`, and `git diff HEAD` (tracked
changes) under `plugins/forensics/<slug>/`. Untracked files are listed by name only and never
copied.

Plugin artifacts are the default component most likely to carry stray secret material, since they
come from arbitrary working trees. They pass the archive-wide leak gate
([`req-tap-backup-secrets`](#secrets)), which for a plugin reads every file of its source tar or
installed-file tar, every member of a copied wheel (from the zip, as data, never installed), and its
diff. A hit also suggests `--skip local-plugins` or cleaning the tree.

This is the first code in TAP that asks whether an editable plugin's tree is dirty. The dirty check
belongs in `tap_plugins`, where the plugin report can use it too, rather than inside the backup.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-plugins-1 | Every Plugin Classified | Proposed | `inventory.json` has one entry per installed TAP plugin distribution, each with a provenance class and a downloadable verdict. | |
| req-tap-backup-plugins-2 | Non-Downloadable Vendored | Proposed | Every plugin with verdict "no" has a source tar, wheel file or installed-file tar in the archive, and restoring from it installs the same version. | |
| req-tap-backup-plugins-3 | Dirty Tree Recorded | Proposed | An editable plugin with an uncommitted change has a non-empty `diff.patch` and is marked dirty in the inventory. | |
| req-tap-backup-plugins-4 | Pinned Not Vendored | Proposed | Without `--vendor-all`, a clean commit-pinned git plugin contributes no source. | |
| req-tap-backup-plugins-7 | No Plugin Code Runs | Proposed | `create` runs no build backend, hook or plugin import: a plugin whose build hook writes a marker file leaves no marker after `create`. | |
| req-tap-backup-plugins-5 | Remote Credentials Stripped | Proposed | A remote URL of the form `https://user:token@host/path` is recorded as `https://host/path`. | |
| req-tap-backup-plugins-6 | Fail Closed On Credentials | Proposed | A plugin whose diff, captured source, installed-file tar or copied wheel contains a scanner-detectable credential or a `*.secret.json` makes `create` exit non-zero with no archive written, naming the plugin and file but not the value. | Includes a wheelhouse wheel carrying `example.secret.json` |

### Secrets
----
RID: `req-tap-backup-secrets`  

Status: `Proposed`

TAP secrets are plaintext `*.secret.json` envelopes under `TAP_SECRETS_ROOT`
([`req-tap-cares-secrets-scope`](../tap_cares/specs/spec-tap-cares-secrets.md)), and their
encryption at rest is Backlog
([`req-tap-cares-secrets-future-encryption`](../tap_cares/specs/spec-tap-cares-secrets.md)). A
backup that copies them by default would create a portable plaintext copy of every credential, in a
file whose purpose is to leave the machine. GitLab excludes `gitlab-secrets.json` from its backups
for this reason, and Vault keeps its unseal keys apart from its snapshots.

So the archive always carries an **inventory**, and values travel only when declared
([`req-tap-backup-declarations`](#required-declarations)):

- `secrets/inventory.json` (always): each envelope's `scope`, `key` and `kind`, its path relative to
  the secrets root, its file mode, and its **source**. For the boot profile's `secrets` section
  ([`req-boot-required-secrets`](spec-tap-boot-v0.md)) it also records whether each one is present.
  The inventory **never hashes a secret value**: a plain hash of a low-entropy password can be
  brute-forced, so a hash would leak the value.
- `secrets/envelopes/` (only with `--secrets include`): the envelopes under the secrets root, inside
  the encrypted archive ([`req-tap-backup-encryption`](#archive-encryption)). The installation
  volume's minted secrets travel under the same declaration
  ([`req-tap-backup-installation`](#installation-volume)).
- The secret key travels only with `--secret-key include`, read from its declared source.
- The database role passwords never travel. The initializer mints new ones on restore (owner ruling
  2026-12-20).

**Not every secret is on disk.** An entry whose source is a cloud store (`aws_secrets_manager`)
leaves only a *pointer* envelope in the secrets root, with empty `data`. The value stays in that
store and is resolved in memory at each start (`tap/secret_pointers.py`). `--secrets include` carries
the pointer, not a value. The inventory marks each entry `value` or `pointer`, and the manifest says
how many of each travelled (`instance.secrets`), so an archive never implies it holds a credential it
does not. An envelope that cannot be parsed is still listed, by path and mode, as `unreadable`: the
inventory names every file even when it cannot say what one holds.
- **Never included**, whatever is declared: `.dev-credentials` (a development admin password in
  plaintext). The manifest declares it `omitted` with `by: default` and a note that no flag includes
  it.

**The leak gate is archive-wide.** Every file the tool adds to the archive is scanned before it is
added, with five exceptions. The database dump is produced by the tool from a controlled source.
`SHA256SUMS` holds only the other members' hashes and names, and every name in it was scanned with
its member.
The secret members taken under `--secrets include` or `--secret-key include` are secret by
declaration. The *contents* of the file store's objects are users' stored files (see below); their
names are still scanned. The *contents* of plugin data are data a plugin keeps on purpose, and their
names are still scanned the same way (see [Plugin Data](#plugin-data), owner ruling Q398d). That
covers boot profiles, run records, the environment file, file logs, and every plugin artifact
([`req-tap-backup-plugins`](#plugins-that-cannot-be-downloaded)). The scan uses the repository's
credential-pattern scanner and also looks for secret-store file names (`*.secret.json` and the
store's other file families). Files are read as data; nothing is executed. A hit aborts `create`
with no archive written, and names the component and file, never the matched value. The scanner
catches known credential shapes, not every secret, and the manifest says so rather than implying
the scan is a guarantee. The database dump is not scanned: it is compressed, and the database holds
no secret-store material by contract ([`req-tap-cares-secrets-scope`](../tap_cares/specs/spec-tap-cares-secrets.md)).
The file store's object contents are not pattern-scanned: they are documents people stored on
purpose, and a document about credentials would trip the scanner without holding one. Every object's
file names are scanned for the secret-store families (`*.secret.json` and the store's others), and a
hit aborts `create` like any other. The manifest records the file store as `scanned: names-only`, so
nobody reads the archive as content-scanned.

The tool follows the secrets redaction rules
([`req-tap-cares-secrets-redaction`](../tap_cares/specs/spec-tap-cares-secrets.md)): errors and log
lines name `scope:key`, never a value, and no value reaches the manifest, the inventory or stdout.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-secrets-1 | Values Only When Declared | Proposed | With `--secrets exclude` and `--secret-key exclude`, no member of the archive contains any value read from the secrets root, the installation volume's secrets, or the environment's secret settings; the credential-pattern scanner over the extracted archive finds nothing. | Plugin artifacts are covered by `req-tap-backup-plugins-6` |
| req-tap-backup-secrets-2 | Inventory Complete | Proposed | Every `*.secret.json` under the secrets root appears in `inventory.json` by `scope:key:kind`. | |
| req-tap-backup-secrets-3 | No Value Hashes | Proposed | `inventory.json` has no field derived from a secret value. | |
| req-tap-backup-secrets-4 | Password Required | Proposed | `--secrets include` with `--no-password` exits non-zero before writing anything (`req-tap-backup-declarations-2`). | |
| req-tap-backup-secrets-5 | Dev Credentials Never | Proposed | `.dev-credentials` is absent from every archive, including with `--secrets include`. | |
| req-tap-backup-secrets-8 | File Store Names Scanned | Proposed | A `*.secret.json` file placed in the file store makes `create` exit non-zero naming it, and the manifest marks the file store `scanned: names-only`. | |
| req-tap-backup-secrets-9 | Plugin Data Names Scanned | Proposed | A `*.secret.json` file placed in a plugin's `state` directory makes `create` exit non-zero naming it, and the manifest marks plugin data `scanned: names-only`. | Owner ruling Q398d. |
| req-tap-backup-secrets-7 | Pointers Named As Pointers | Proposed | For an entry whose source is a cloud store, the inventory marks it `pointer`, and the archived envelope's `data` is empty. | |
| req-tap-backup-secrets-6 | Archive-Wide Leak Gate | Proposed | A scanner-detectable credential or a `*.secret.json` placed in any scanned component (a file under `logs/`, a boot profile, a plugin artifact) makes `create` exit non-zero with no archive written, naming the component and file but not the value. | |

### Secret Encryption
----
RID: `req-tap-backup-secrets-encryption`  

Status: `Retired`

> **Retired 2026-12-20 (owner ruling Q304).** The archive as a whole is now encrypted under a password
> unless the operator declares `--no-password` ([`req-tap-backup-encryption`](#archive-encryption)).
> Encrypting only the secrets kept the rest readable for an investigator, and that was given up
> deliberately. The choices below (AES-256-GCM, PBKDF2-HMAC-SHA256 at 600,000 iterations, the FIPS
> `cryptography` build, never a password argument) carry into the replacement. The text is kept as
> the record; nothing in it is to be built.

`secrets/material.enc` is password-encrypted as follows:

| Part | Choice | Why |
| --- | --- | --- |
| Cipher | AES-256-GCM, 96-bit random nonce | FIPS-approved and authenticated: a tampered or truncated file fails to decrypt instead of producing garbage. `openssl enc` is not used because it has no authenticated mode. |
| Key derivation | PBKDF2-HMAC-SHA256, 600,000 iterations, 16-byte random salt | PBKDF2 is the FIPS-approved password-based KDF (NIST SP 800-132). The iteration count is OWASP's current floor for SHA-256. Argon2id and scrypt resist GPU attack better but are not FIPS-approved and would be flagged under [`req-fips-crypto-bom-source`](spec-fips.md). |
| Library | `cryptography` (`PBKDF2HMAC`, `AESGCM`) | Already a dependency, built from source against the system OpenSSL and its FIPS provider (`pyproject.toml:176`), and an OpenSSL-routed module under the FIPS crypto guard. |
| Format | A JSON header (format id, KDF name, iterations, salt, nonce), a newline, then the ciphertext; the header bytes are the GCM associated data | Self-describing, so iterations can rise without breaking old archives; editing the header breaks decryption. |
| Password input | Interactive prompt, `--secrets-password-file PATH`, or `TAP_BACKUP_SECRETS_PASSWORD` | Never a command-line argument: arguments show in `ps` and shell history, and the manifest records the command line. |

The plaintext inside is a tar of the envelopes plus a small JSON document holding the environment
secrets. It is built in memory, never written to disk unencrypted.

This spec includes, in its Implementation section once built, a stand-alone decryption recipe of a
few lines of Python using only `cryptography`, so recovering secrets does not depend on a working
TAP install.

Only the secrets component is encrypted. The rest of the archive stays readable, so an investigator
can inspect what an instance held without a password. Whole-archive encryption is Future and would
reuse the same primitive.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-secrets-encryption-1 | Round Trip | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-encryption`. | |
| req-tap-backup-secrets-encryption-2 | Wrong Password Fails | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-encryption`. | |
| req-tap-backup-secrets-encryption-3 | Header Bound | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-encryption`. | |
| req-tap-backup-secrets-encryption-4 | Parameters Recorded | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-encryption`. | |
| req-tap-backup-secrets-encryption-5 | No Plaintext On Disk | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-output-3`. | |
| req-tap-backup-secrets-encryption-6 | Standalone Recipe | Retired | Retired 2026-12-20 with the requirement; see `req-tap-backup-encryption`. | |

### Archive Encryption
----
RID: `req-tap-backup-encryption`  

Status: `Proposed`

Unless the operator declares `--no-password`, the packed archive is encrypted under a password (owner
ruling 2026-12-20). The order is **tar, then zstd, then encryption**: ciphertext does not compress, so
compressing first is what keeps the size down.

A whole archive can be many gigabytes. Single-shot AES-GCM would hold all of it in memory and could
release no plaintext until the whole tag was checked. So the payload is encrypted in **segments**, the
streaming-AEAD layout of Google Tink and of age, built here from FIPS-approved primitives:

| Part | Choice | Why |
| --- | --- | --- |
| Data key | A random 256-bit key, wrapped with AES-256-GCM under a key derived from the password | Changing the derivation parameters later re-wraps one small key; it never re-encrypts the payload |
| Password derivation | PBKDF2-HMAC-SHA256, 16-byte random salt, **600,000 iterations** (confirmed: George, Q305, 2026-12-20) | PBKDF2 is the FIPS-approved password-based KDF (NIST SP 800-132), and 600,000 is OWASP's current floor for SHA-256. **Failure impact:** each password guess costs one derivation, so fewer iterations make a stolen archive cheaper to brute-force. More cost each legitimate `create`, `verify` and restore one derivation, about a second at most (to be measured on the box). Argon2id and scrypt resist GPUs better but are not FIPS-approved ([`req-fips-crypto-bom-source`](spec-fips.md)) |
| Payload key | HKDF-SHA256 from the data key and a per-archive random salt | One data key never encrypts two archives' payloads directly |
| Cipher | AES-256-GCM per segment | Authenticated: a tampered segment fails instead of producing garbage. `openssl enc` is not used because it has no authenticated mode |
| Segment size | **1 MiB of plaintext** (confirmed: George, Q305, 2026-12-20) | **Failure impact:** memory held while encrypting or decrypting is one segment, and each segment adds a 16-byte tag, about 0.0015%. A smaller segment adds overhead; a much larger one holds more memory. A tampered archive is detected at the first bad segment, and nothing already read is trusted ([`req-tap-backup-safe-read`](#safe-archive-reading)) |
| Nonce | A 7-byte random prefix from the header, a 4-byte segment counter, and a 1-byte last-segment flag | No nonce repeats under one payload key. Reordered, dropped or appended segments, and a truncated archive, all fail. The counter allows 2^32 segments of 1 MiB (4 PiB) per archive |
| Header | Format id, KDF name, iterations, salt, wrapped data key, HKDF salt, nonce prefix, segment size; written in clear and bound as associated data on every segment | Self-describing, so parameters can change without breaking old archives, and editing the header breaks decryption |
| Library | `cryptography` (`PBKDF2HMAC`, `HKDF`, `AESGCM`), built against the system OpenSSL and its FIPS provider (`pyproject.toml`) | Already a dependency and under the FIPS crypto guard. Before the archive is called FIPS-protected, a check in the process confirms that the FIPS provider is the one in use |
| Password input | [`req-tap-backup-declarations`](#required-declarations) | Never an argument |

**Size.** The cost of encryption is the header plus 16 bytes per MiB, so an encrypted archive is the
size of the compressed one to within about 0.002%. The size is decided by how well the contents
compress. The dump is already compressed by `pg_dump -Fc`, and stored files such as PDFs and images
are usually compressed formats already.

**Why not a password-protected zip.** Zip's AES form (WinZip AE-2) derives its key with PBKDF2-HMAC-SHA1
at a fixed 1,000 iterations. Python's standard library cannot write it, and no FIPS route exists for
the libraries that can. The checked reader is also built for tar.

**Integrity and authenticity.** The archive digest
([`req-tap-backup-integrity`](#member-hashes)) is still the SHA-256 of the plaintext `SHA256SUMS`, so an
encrypted and an unencrypted archive of the same capture share one trust anchor. The sidecar also
carries `ciphertext_sha256`, so a copy damaged in transit is caught before anyone types a password.

A standalone decryption script, `tap/backup_decrypt.py`, uses only the standard library (Python 3.14
or later) and `cryptography`, so recovering an archive does not depend on a working TAP install. Its source is
documented in this spec's Implementation section once built.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-encryption-1 | Round Trip | Proposed | An encrypted archive decrypts with the right password to the exact tar.zst the same capture produces with `--no-password`. | |
| req-tap-backup-encryption-2 | Wrong Password Fails | Proposed | A wrong password fails at the data-key unwrap, before any payload is read, and writes nothing. | |
| req-tap-backup-encryption-3 | Tamper And Truncation Fail | Proposed | Changing any byte of any segment, removing the last segment, swapping two segments, or editing a header byte makes `verify` and restore fail, with nothing left extracted. | One case each |
| req-tap-backup-encryption-4 | Parameters Recorded | Proposed | The header records every parameter in the table, and the iteration count is the value this spec states. | |
| req-tap-backup-encryption-5 | Standalone Script | Proposed | `tap/backup_decrypt.py` decrypts a real archive in an environment with only Python and `cryptography` installed. | |
| req-tap-backup-encryption-6 | FIPS Route Confirmed | Proposed | On the product image, the encryptor confirms in-process that the FIPS provider is active, and refuses to call the archive FIPS-protected when it is not. | |
| req-tap-backup-encryption-7 | Size Bound | Proposed | An encrypted archive's size is at most its `--no-password` size plus the header plus 16 bytes per segment. | |

### File Logs
----
RID: `req-tap-backup-logs`  

Status: `Proposed`

Everything under the instance's `logs/` directory is captured under `logs/` in the archive, except
that run records go under `boot/runs/` ([`req-tap-backup-boot`](#boot-profile-and-identity)). Today
that is the spawn log and the boot run records. Their writers are secret-free by contract, but the
directory is writable and anything can be dropped into it, so every log file passes the
archive-wide leak gate ([`req-tap-backup-secrets`](#secrets)) before it is added. `--skip logs`
removes them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-logs-1 | Logs Captured | Proposed | Every regular file under `logs/` at capture time is present in the archive with its relative path preserved. | |

### Application Logs
----
RID: `req-tap-backup-app-logs`  

Status: `Proposed`

Backlog, not on the critical path (ruled 2026-09-25). Application logs go only to stderr
(`tap/logging.py:314`), so they live in the container runtime's log store, which the backup tool,
running inside the container, cannot read. Until this requirement is taken up, the manifest declares
`app-logs` as `not-captured` with the reason "stderr only; no file sink".

The likely route is the file or JSON sink proposed in
[`req-tap-logging-format-6`](spec-tap-logging.md): once logs land in a file under `logs/`,
[`req-tap-backup-logs`](#file-logs) captures them with no further work. A host-side wrapper that
collects the container runtime's logs was considered and not preferred, because it would be a
second entry point that drifts from the first.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-app-logs-1 | Declared Until Captured | Proposed | While application logs are not captured, every manifest declares `app-logs` as `not-captured` with a reason. | Holds from phase 1 |

### Consistency Point
----
RID: `req-tap-backup-consistency`  

Status: `Proposed`

`--mode` is required and has no default (owner ruling 2026-12-20).

**`live`.** The instance keeps serving. The database dump is one MVCC snapshot, and
`acquisition.db_snapshot_at` records when it was taken. File components are captured after the dump,
and each carries its capture time in the manifest. The database and the files are not captured
atomically together, and the manifest says so rather than implying otherwise. What makes `live` safe
is that the file store is write-once ([`req-tap-backup-file-store`](#file-store)) and that a plugin's
mutable `state` is taken only through its consistent-copy method ([`req-tap-backup-plugin-data`](#plugin-data)).

**`maintenance`.** The instance stops serving for the capture. This uses the stack's containers, not
a mode inside the application (owner ruling 2026-12-20). A process inside the web container cannot
stop its own container, so `maintenance` is driven from the host by `scripts/tap-backup`, a thin
wrapper over compose. It stops the web and worker services, leaving the database running. It then
runs `python -m tap.backup create` in a one-off container of the same image, with the database, the
installation volume and the data volumes mounted, and starts the services again.
`create --mode maintenance` refuses unless the wrapper has marked the run as one it stopped the
services for, inside a container or not, because only the wrapper knows the services are stopped. Nothing writes during the capture, so the database and the
files describe one moment. The manifest records when the services stopped and that the wrapper
stopped them. They restart only after `create` has sealed the archive, so the wrapper writes the
restart's outcome and time to `<name>.maintenance.json` beside the archive, outside the hashes, and
prints it as its last line. The services are started
again whether the capture succeeded or failed. A failure to start them is reported loudly, naming the
services, and is never left silent. No in-application read-only mode is built.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-consistency-1 | Snapshot Time Recorded | Proposed | When the database is included, `db_snapshot_at` is set and falls between `started_at` and `finished_at`; under `--only files` it is null. | |
| req-tap-backup-consistency-2 | Maintenance Restarts | Proposed | After `--mode maintenance`, the web and worker services are running again whether `create` succeeded or failed. | |
| req-tap-backup-consistency-3 | Mode Required | Proposed | `create` without `--mode` exits non-zero before stopping anything or touching the database. | |
| req-tap-backup-consistency-4 | Maintenance Is Still | Proposed | During a `maintenance` capture no web or worker process of the stack is running; the manifest records when they stopped, and `<name>.maintenance.json` records when they started again. | |

### Verify
----
RID: `req-tap-backup-verify`  

Status: `Proposed`

`verify <archive>` always checks:

1. `SHA256SUMS` against every member, with exact membership ([`req-tap-backup-integrity`](#member-hashes)).
2. `MANIFEST.json` against its schema, and every `included` component's members are present.
3. When the database is `included`: `pg_restore --list` succeeds on `db/tap.dump`.

An archive taken with `--only files` has no dump. It passes `verify` on steps 1 and 2, and the output
says the database was not in it. Under `--only files`, `db_snapshot_at` is null; when the file store
is taken, the keystones, the migration heads and the file entities are read in one `REPEATABLE READ`
transaction, through the same read the dump's snapshot uses, and recorded with that read's time as
`facts_read_at`. A database that cannot be reached then refuses `create`, naming `--skip file-store`
as the way to take the other file components without it. `verify --restore` and restore prepare `--as-restore` refuse an archive without a
database, naming the omission.

All reading goes through the checked reader ([`req-tap-backup-safe-read`](#safe-archive-reading)). An encrypted archive is
decrypted into that reader with the password ([`req-tap-backup-encryption`](#archive-encryption));
the sidecar's `ciphertext_sha256` is checked first, so a damaged copy is named before a password is
asked for.
With `--expected-digest <hex>`, `verify` also checks the archive digest against the trust anchor
([`req-tap-backup-integrity`](#member-hashes)); without it, a pass means "not corrupted", not "not
tampered with", and the output says which of the two was checked.

`verify --restore` also loads the dump into a scratch database (`tap_backup_verify_<random>`) on the
configured server, compares per-table row counts against the manifest's expected counts, and drops
the scratch database whether the check passed or failed. This is the only check this spec calls
*restorable*.

Loading a dump executes the SQL inside it, so `verify --restore` is gated exactly like restore: it
requires `--expected-digest` (or an explicit, recorded `--trust-unanchored`) and checks the anchor
before `pg_restore` runs. The load uses `pg_restore --no-owner --no-privileges --exit-on-error --single-transaction`, so object ownership
and grants in the dump are not applied.

For a table whose data was excluded (`--exclude-history`, `--exclude-transient`), the manifest
records both the source row count and `data_excluded: true`, and the expected restored count is
zero. The comparison uses the expected count, so a backup taken with exclusions verifies cleanly and
the source count is still on record.

Reading the table of contents (step 3) proves the dump's header parses. It does not prove the data
loads. [`req-boot-snapshot-3`](spec-tap-boot-v0.md#pre-migrate-snapshot) currently describes the same
table-of-contents check as verifying the snapshot "restorable"; that wording overstates what it checks,
and is corrected in a separate change.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-verify-1 | Hash And Manifest | Proposed | `verify` fails on any integrity or manifest-membership violation and names it. | |
| req-tap-backup-verify-2 | Real Restore | Proposed | `verify --restore` loads the dump into a scratch database and passes only if every table's row count matches its expected count: the source count, or zero for a table marked `data_excluded`. | |
| req-tap-backup-verify-5 | Anchor Before Load | Proposed | `verify --restore` without `--expected-digest` or `--trust-unanchored` refuses before invoking `pg_restore`; with a wrong digest it refuses the same way. | Loading a dump executes its SQL |
| req-tap-backup-verify-6 | Exclusions Verify | Proposed | A backup taken with `--exclude-history` passes `verify --restore`, and its manifest still carries the source row count of each excluded table. | |
| req-tap-backup-verify-3 | Scratch Cleaned | Proposed | The scratch database does not exist after `verify --restore` returns, on success or failure. | |
| req-tap-backup-verify-4 | Truncation Caught | Proposed | A dump with its data section truncated passes `pg_restore --list` and fails `verify --restore`. | The case that separates the two checks |
| req-tap-backup-verify-7 | Files-Only Verifies | Proposed | An archive taken with `--only files` passes `verify`, saying the database was not included; `verify --restore` on it refuses, naming the omission. | |

### Restore Prepare
----
RID: `req-tap-backup-restore-prepare`  

Status: `Proposed`

`python -m tap.backup restore-prepare <archive> --target <deploy directory> --as-restore|--as-clone`
runs on the new host before its stack starts. It needs only Python 3.14 or later (for the standard
library's `compression.zstd`) and `cryptography`, so it runs before any stack exists. Where the host
has neither, it runs in a one-off container of the target image, with the deploy directory and the
installation volume mounted. Its last check (step 7) reads the resolved Compose configuration, and
Compose runs on the host, which needs it to start the stack anyway: restore prepare runs
`docker compose config --format json` itself when it runs on the host, and in the one-off container
it reads that command's output, run on the host, from standard input (`--compose-config -`). It never
reads it from a file, because the output holds credentials. It exists because compose reads its `.env` before any container exists,
and the installation volume must hold the restore's identity before the initializer's first look.

In order, it:

1. Checks the sidecar's `ciphertext_sha256`, decrypts if the archive is encrypted, and checks the
   archive digest against the one the operator supplies ([`req-tap-backup-integrity`](#member-hashes)).
   Without a digest it refuses, unless the operator passes `--trust-unanchored`, which is recorded.
2. Reads the archive only through the checked reader ([`req-tap-backup-safe-read`](#safe-archive-reading)).
3. Writes `env/tap.env`, merged with `env/secrets.env` when the archive carries it, to the deploy
   directory's `.env`, mode `0600` ([`req-tap-backup-env`](#environment)). It
   shows every `wiring` variable and lets the operator change those with `--set NAME=VALUE`, because a
   new host may lay out its volumes differently. Any other variable, and any variable the registry of
   this TAP version does not know, refuses. An existing `.env` is refused.
4. Places the boot profile byte-identical under `boot/`.
5. Writes the archived secret envelopes, when the archive carries them, into the host directory the
   restored environment mounts as the secrets root (`TAP_SECRETS_ROOT`). Each file is written mode
   `0600` and each directory `0700`. A pointer envelope is written as a pointer, with empty `data`;
   the secret-source seam regenerates pointers at each start anyway. An existing envelope of the same
   `scope:key` is refused.
6. Puts the database dump and the file members into a restore inbox on the installation volume, for
   the initializer's load and files phases, and writes the included minted secrets to the volume's
   `secrets/`, except for a clone, which mints its own.
7. Checks the effective Compose configuration of the deploy directory, as `docker compose config`
   resolves it there, against what steps 3 to 6 wrote. Each variable written to `.env` that a
   service's resolved environment carries must resolve to the written value. Each variable the
   record's declarations make the initializer read (`TAP_GRID_ID` under `grid_id: "environment"`,
   `SECRET_KEY` under `secret_key: "environment"`) must be present in the resolved environment of the
   service that runs the initializer, with the written value. Each file root the archive carries
   must be mounted at the destination the restored environment names for it, on the services that
   read it. The stores restore prepare wrote must be the ones the stack mounts: the service that runs
   the initializer must mount, at `TAP_INSTALLATION_DIR` and at `TAP_SECRETS_ROOT`, the same volume or
   host directory (the mount's source) that steps 5 to 7 write to. Otherwise the initializer would
   find an empty installation volume, with no marker and no pending identity, and initialize a new,
   empty installation in place of the restore. A compose file can hardcode a variable or derive it from others (the
   repository's own compose builds `DATABASE_URL` from `POSTGRES_PASSWORD`, and a reference
   deployment hardcodes it and its mounts), and then the written value never reaches the stack. So
   any written value or root the effective configuration would not honour refuses, naming the
   service and the variable or mount, and the operator changes the compose file or the inputs it
   derives from. A configuration that cannot be resolved refuses too. The resolved configuration
   holds credentials: it is read in memory and never written or logged, and a refusal names
   variables, never values.
   Then it writes the installation volume's `identity.json` with status `restore-pending`, **last**: to a
   temporary name, then renamed into place, so the initializer never finds a pending identity whose
   inputs are incomplete. It carries the archived grid id (a new one for `--as-clone`), the archive
   digest, the mode, whether `--force` was given, and the secret key only when it was
   included and the record declares `secret_key: "mint"` (never for a clone). A pointer's key stays in
   its store, and an environment key goes only into `.env` (step 3): neither is ever kept on the volume
   ([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity)). It
   carries no role password. `identity.json` and every minted secret are written mode `0600`, and
   their directories `0700`.

**An interrupted restore prepare never becomes a new installation.** Before step 3, restore prepare
writes `restore-preparing.json` to the installation volume, naming the archive digest, the mode, and
a digest of every other input that changes what it writes: each `--set` value, the
`--secret-key-file` contents, and `--force`. It removes the marker only after step 7 has published
the pending identity. The initializer refuses any start that
finds the marker, naming it ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)).
So a pristine target left by an interrupted restore prepare is never seeded or initialized as a new
installation. Running restore prepare again with the same archive and the same inputs resumes it:
where the marker names that archive's digest, the same mode and the same input digest, it rewrites
the `.env`, profile, envelopes, inbox and the volume's `secrets/` it had written, and nothing else.
A marker naming another archive, another mode or other inputs is refused, naming what differs: a
restore interrupted after step 6 has already written the source's minted secrets, and resuming it as
a clone would hand them to an installation on a new grid. To change the mode or the inputs, the
operator removes the target's stores and starts again
([wipe, then restore](#restore-prepare)).

**It writes no plaintext outside the target.** Decryption and extraction happen only in a staging
directory named `.tap-restore-staging/` inside the deploy directory, mode `0700`. A deploy directory
that is a git work tree must ignore that name: restore prepare checks it with `git check-ignore` and
refuses before decrypting when it is not ignored, so plaintext left by a killed run cannot be
committed. That directory is removed on success
and on failure, and nothing is written under `/tmp` or `TMPDIR`, as for `create`
([`req-tap-backup-output`](#output-and-packing)).

**A clone needs a record that lets it differ.** The boot profile is placed byte-identical, so a clone
can have its own identity only where the record leaves identity to the installation:
`grid_id: "mint"` and `secret_key: "mint"`. For any other declaration (a named grid id, a key pointer,
or `environment` for either), `--as-clone` refuses before writing anything. It names each such field,
because that record would bind the clone to its source's grid id or key through the record or the
restored `.env`. Such a clone needs its own record.

**A record that declares `environment` for both fields is refused.** Such a record never runs the
initializer ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation),
as built), so no restore road would load the dump, and the start would migrate an empty database and
serve a new, empty instance. Restore prepare refuses it for `--as-restore` and `--as-clone` before
writing anything, naming both fields. Restoring such an installation needs the entrypoint to run the
initializer whenever the installation volume holds a pending identity, which is not specified yet.

**A restore honours every other declaration.** Under `--as-restore`:
- `grid_id: "mint"` takes the grid id from the pending identity;
- a named grid id must equal the archived one;
- `grid_id: "environment"` takes `TAP_GRID_ID` from the restored `.env`, which must equal the archived
  one;
- `secret_key: "environment"` takes the key from `env/secrets.env` when the archive included it.
  Otherwise restore prepare refuses unless `--secret-key-file PATH` supplies one, because that start
  would have no key.

**The target is pristine; restoring in place is wipe, then restore.** Restore prepare refuses an
installation volume that already holds an identity, an existing `.env`, and an existing envelope. The
initializer refuses a database that is not pristine and a file root the archive carries that holds
anything the restore did not stage. A root the archive omits (`--only db`, `--skip`) is neither
checked nor touched, and keeps its contents. Nothing on the restore road renames, moves aside or drops what an earlier installation
left. To restore over an existing installation on the same host, the operator first keeps a copy of
it (a full backup taken with `create`), removes its stores (`docker compose down -v`, or new volumes),
and then restores. In-place replacement with automatic rollback is deferred
(unified-systems-com/tap#2093, owner ruling Q306, 2026-12-20).

Nothing here touches the database. The initializer does all of that, under its lock.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-restore-prepare-1 | Anchor First | Proposed | Without a matching archive digest, and without `--trust-unanchored`, restore prepare writes nothing to the deploy directory or the volume. | |
| req-tap-backup-restore-prepare-2 | Env And Record Written | Proposed | After restore prepare, the deploy directory's `.env` holds the archive's variables (with any `--set` wiring changes), and the boot profile is byte-identical to the archived one. | |
| req-tap-backup-restore-prepare-3 | Pending Identity | Proposed | After restore prepare, `identity.json` has status `restore-pending`, the archived grid id, and no role password. | |
| req-tap-backup-restore-prepare-4 | Existing Target Refused | Proposed | Restore prepare refuses, before writing anything, a deploy directory holding a `.env`, a secrets root holding an envelope of an archived `scope:key`, and an installation volume holding an identity, unless its marker names the same archive, mode and inputs, which makes it a resumed prepare ([`req-tap-backup-restore-prepare-11`](#restore-prepare)); a marker that matches only the archive is refused. | One case per store |
| req-tap-backup-restore-prepare-5 | Clone Record Checked | Proposed | `--as-clone` with a record that declares anything but `mint` for `grid_id` or `secret_key` (a named id, a pointer, or `environment`) refuses before writing anything, naming each field. | |
| req-tap-backup-restore-prepare-9 | Environment Declarations Restore | Proposed | `--as-restore` of a record declaring `environment` for one field yields a `.env` whose `TAP_GRID_ID` (for `grid_id`) is the archived grid id, or whose `SECRET_KEY` (for `secret_key`) comes from the archive or `--secret-key-file`; with neither key source it refuses before writing anything. | One case per field |
| req-tap-backup-restore-prepare-10 | Both Environment Refused | Proposed | `--as-restore` and `--as-clone` of a record declaring `environment` for both fields refuse before writing anything, naming both fields. | |
| req-tap-backup-restore-prepare-6 | Envelopes Land Where Boot Reads | Proposed | On a fresh host, after restore prepare and a start, a disk envelope and a pointer envelope from the archive are each loaded by the secrets loader from the restored secrets root. | |
| req-tap-backup-restore-prepare-8 | Identity Published Last | Proposed | Killing restore prepare at each step before the last leaves no `restore-pending` identity and leaves the in-progress marker, and a start of the stack then refuses on the marker: it neither restores nor initializes a new installation. | One case per step |
| req-tap-backup-restore-prepare-11 | Resume Bound To Its Inputs | Proposed | Restore prepare `--as-restore` with minted secrets included, killed after step 6, then run again with the same archive and `--as-clone`, refuses before writing anything and names the mode; run again with a different `--set` value, it refuses and names the inputs; run again with the same mode and inputs, it completes, and no secret it wrote in the first run survives that it did not write in the second. | The scenario from a model review of PR# 2091 - tap; the clone must never hold the source's signing key (`req-tap-backup-clone-2`). |
| req-tap-backup-restore-prepare-12 | Ignored Override Refused | Proposed | With a compose file that hardcodes `DATABASE_URL` to a value other than the one restore prepare wrote, that mounts a carried file root at another destination than the restored environment names, that mounts another volume or directory than the one restore prepare wrote at `TAP_INSTALLATION_DIR` or `TAP_SECRETS_ROOT`, or that leaves `TAP_GRID_ID` out of the initializer's environment for a record declaring `grid_id: "environment"`, restore prepare refuses before publishing the pending identity, naming the service and the variable or mount, and its output holds no credential value; with the repository's `docker-compose.yml` and a `--set DATABASE_URL` that differs from the one it derives from `POSTGRES_PASSWORD`, it refuses the same way; each case refuses the same way when restore prepare runs in the one-off container and reads the configuration from standard input. | Checked against `docker compose config` of the deploy directory. |
| req-tap-backup-restore-prepare-7 | No Plaintext Left Behind | Proposed | Restore prepare of an encrypted archive writes nothing under `/tmp` or `TMPDIR`; a run killed mid-decryption leaves plaintext only in `.tap-restore-staging/` inside the deploy directory; and in a git work tree that does not ignore that name, it refuses before decrypting. | |

### Restore
----
RID: `req-tap-backup-restore`  

Status: `Proposed`

Restore is started by a human and never triggered automatically
([`req-boot-snapshot-4`](spec-tap-boot-v0.md#pre-migrate-snapshot)). Seeding a new installation is not a
restore and does not change this ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)).

**Restore is a road of the initializer, not a step of pre-boot** (owner ruling 2026-12-20). The
entrypoint runs the initializer before pre-boot, and the initializer is the only thing that loads a
database ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)).
A restored database also has to carry an installation stamp that a dump cannot carry. The first
version of this spec loaded the dump in pre-boot. On a new host the initializer would first have
refused the restored database or activated a new identity over the empty one, and either way the
restore could not finish.

A restore therefore has two halves:

1. **On the host, before the stack starts:** restore prepare
   ([`req-tap-backup-restore-prepare`](#restore-prepare)) checks the archive, then writes the
   environment, the byte-identical boot profile, and a `restore-pending` identity into the
   installation volume.
2. **In the stack, at its first start:** the initializer finds a `restore-pending` identity and takes
   the restore road ([`req-tap-bake-restore`](spec-tap-baked-instance.md#restoring-an-installation)):
   - **check:** the version gate below, before anything is installed or loaded;
   - **load:** the dump, loaded into the pristine database with
     `pg_restore --no-owner --no-privileges --exit-on-error`; a load that fails part-way is discarded
     by dropping and recreating the database, so it stays all-or-nothing;
   - **files:** the file store and plugin data, staged and renamed into place;
   - **activate as a restore:** keep the archived grid id; mint a new activation id and new role
     passwords; take the secret key and minted secrets from the archive when they were included;
     stamp the database;
   - **finish:** pre-boot installs the plugins, then the normal remainder of boot runs, which is
     idempotent against restored data ([`req-boot-idempotent`](spec-tap-boot-v0.md)). It clears
     sessions and claimed task-queue executions, because they point at logins and workers that no
     longer exist, and records how many of each it cleared. It then runs `ANALYZE`, because a freshly
     loaded database has no planner statistics.

**The target is pristine.** It has no user-defined tables, views, sequences, functions, triggers,
types or extensions beyond those the database image creates at initialisation. Having no rows is not
enough: an empty table, a function or a trigger left in place would take part in the load. A restore
never loads over live data, and never replaces an existing installation: restoring in place is wipe,
then restore ([`req-tap-backup-restore-prepare`](#restore-prepare), owner ruling Q306, 2026-12-20). A
root the archive omitted is never touched
([`req-tap-bake-restore`](spec-tap-baked-instance.md#restoring-an-installation)).

**The version gate** compares TAP's version and commit, each plugin's version and commit, each app's
migration head, the web image's digest, and the Postgres major version with the manifest. The
database image's digest is recorded and shown, never gated: what a load depends on is the Postgres
major and the extensions, which are checked. A mismatch
refuses, names every difference, and points to the GRIFT export as the cross-version route. `--force`
(given to restore prepare and carried in the pending identity) overrides it and is recorded in the
run record. **Postgres may be the same major or newer** (owner ruling 2026-12-20). A dump loads into a
same-or-newer server, and allowing that lets a host upgrade ride along with a restore. The
`pg_restore` that loads it must be at least as new as the `pg_dump` that wrote it, and an older server
is refused. The extensions the manifest names must be available on the target.

Every refusal happens before anything from the archive is installed or loaded. Vendored plugins are
code, and building them runs it. The digest proves the archive is the one that was taken. It does not
make the plugins' build hooks harmless, so nothing is built until every check that could still refuse
has passed.

**A database-only archive needs its files already present.** An archive taken with `--only db`, or
with `--skip file-store`, carries no file bytes, and a graph whose files are missing would look valid
and be broken. Such an archive restores only onto a target whose file store already holds them.
Before Finish completes, the initializer checks that every file entity's object resolves with a
matching digest. When any does not, it stops the start, naming how many are missing, and does not
serve. Plugin data omitted from the archive is checked the same way against the plugins' declared
`state` directories.

**Restore is for a host that replaces the original.** If the original is still running, two live
instances would share one grid id, which is the failure the required mode exists to prevent. A
second host beside a running original is a clone ([`req-tap-backup-clone`](#clone), owner ruling
2026-12-20).

Passkey registrations are restored with the users. They authenticate only when the restored
instance is served on the same host name, because a passkey is bound to its relying-party ID. The
restore report states the host name the backup was taken on.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-restore-1 | Identical Identity | Proposed | After a restore, the instance's grid id equals the manifest's `grid_id`, the database carries a stamp naming it with a new activation id, and the role passwords differ from the source's. | |
| req-tap-backup-restore-6 | Anchor Before Code | Proposed | A restore or clone given no archive digest, and not `--trust-unanchored`, refuses before installing any vendored plugin or loading the dump; a wrong digest refuses the same way. | |
| req-tap-backup-restore-2 | Version Gate | Proposed | A restore with any version mismatch refuses without `--force` and names each mismatch; a newer Postgres major on the target is not a mismatch, and an older one is. | |
| req-tap-backup-restore-3 | Pristine Target Only | Proposed | A restore refuses, before any vendored plugin is installed or built, into a database holding any user-defined object beyond the image's initial set, including an empty table or a lone function. | |
| req-tap-backup-restore-7 | All Or Nothing Load | Proposed | A dump that fails part-way through the load leaves the target database with no restored objects. | |
| req-tap-backup-restore-4 | Transient State Cleared | Proposed | After restore, the session table and claimed-execution table are empty, and the run record states how many rows were cleared. | |
| req-tap-backup-restore-5 | Round Trip | Proposed | Back up an initialized instance, restore it on a fresh host from its byte-identical boot profile (declaring `grid_id: "mint"`), and every Gryphon count by entity type (live and retired) matches, every file entity's bytes resolve, and the instance serves. | The end-to-end acceptance test |
| req-tap-backup-restore-8 | Minted Secrets Kept | Proposed | A restore from an archive taken with `--secrets include` keeps the source's minted secrets, so a token the source signed with its OIDC signing key still verifies. | |
| req-tap-backup-restore-10 | Missing Files Stop The Start | Proposed | Restoring a `--only db` archive onto an empty file store stops before serving, naming the number of file entities whose objects are missing; onto a file store holding every object, it completes. | |
| req-tap-backup-restore-11 | Omitted Roots Untouched | Proposed | A `--only db` restore onto a host whose file roots already hold files is not refused for them, and every file under those roots is byte-identical after the restore. | Fixes a fail-closed regression introduced by PR# 2091 - tap. |
| req-tap-backup-restore-9 | Planner Statistics | Proposed | After a restore, every restored table has planner statistics (`ANALYZE` has run). | |

### Clone
----
RID: `req-tap-backup-clone`  

Status: `Proposed`

`--as-clone` makes a **new instance** that shares the original's history. It is the mode for a second
host while the original still runs (owner ruling 2026-12-20). It runs the same steps as restore, except:

| | Restore | Clone |
| --- | --- | --- |
| Grid id | Kept | New UUIDv7 |
| Lineage | — | `cloned_from` (source grid id, archive `SHA256SUMS` digest, time) in the run record, and a lineage batch written on the new grid through the service layer |
| Entity ids | Kept | Kept |
| `SECRET_KEY` | Carried when included | Always newly generated |
| Minted secrets (installation volume) | Carried when included | Always newly minted (owner ruling 2026-12-20) |
| Role passwords | Newly minted | Newly minted |
| Collector schedules | As captured | Paused |
| Sessions, claimed jobs | Cleared | Cleared |
| Users and passkeys | Kept | Kept |

Entity ids are kept because a clone is a fork: both instances hold the same objects as of the
backup, and a later GRIFT exchange between them correctly treats a shared id as the same object.

Schedules start paused because a clone usually holds the same collector credentials. Two instances
polling the same APIs would double the load on those APIs and write the same world into two grids.
The operator resumes schedules deliberately.

The clone road is the initializer's activation of a declared clone
([`req-tap-bake-activate`](spec-tap-baked-instance.md#activating-a-new-installation)), fed by restore
prepare in place of a hosting tool.

A third mode, `--as-seed`, starts a new installation from a seed built in CI
([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)). It takes
the clone's identity rules through a separate activation step
([`req-tap-bake-activate`](spec-tap-baked-instance.md#activating-a-new-installation)), holds no users,
and may start without a person present only because the deploy config pins the seed's digest.

No mode is the default. Restore prepare with none of `--as-restore` or `--as-clone`, or a boot from
a seed without `--as-seed`, refuses and asks for one, so an operator cannot create a second live instance with the original's
identity by accident.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-clone-1 | New Identity | Proposed | After a clone, the grid id differs from the manifest's, and a lineage batch naming the source grid id exists on the grid. | |
| req-tap-backup-clone-2 | Fresh Secrets | Proposed | The clone's `SECRET_KEY` and every minted secret differ from the source's, even when the archive included them. | |
| req-tap-backup-clone-3 | Schedules Paused | Proposed | Every collector schedule on the clone is paused after boot. | |
| req-tap-backup-clone-4 | Mode Required | Proposed | A boot from an archive with no mode refuses. | |

### Scheduled Backups
----
RID: `req-tap-backup-periodic`  

Status: `Proposed`

Backlog. A recurring task runs `create` on a schedule with a configured reason prefix, and a
retention policy removes old archives. This is the "periodic system" that
[`req-boot-snapshot-6`](spec-tap-boot-v0.md#pre-migrate-snapshot) shaped its primitive for. The
schedule is on the grid like every other TAP schedule. A scheduled run declares `--mode live`,
`--secrets exclude` and `--secret-key exclude`, because it has no one to type a password; its
archive's password, if any, comes from a password file the schedule names. A scheduled
`verify --restore` drill, with its result recorded on the grid, belongs to the same item: an
untested restore path is how GitLab's 2017 outage found its backups empty.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-periodic-1 | No Scheduled Secrets | Proposed | A scheduled backup cannot be configured with `--secrets include` or `--secret-key include`. | |

## Archive Layout

```text
tap-backup-<grid_id>-<UTC stamp>.tar.zst[.tapenc]
├── MANIFEST.json                acquisition · instance · contents
├── SHA256SUMS                   every other member
├── db/
│   ├── tap.dump                 pg_dump --format=custom
│   └── toc.txt                  pg_restore --list
├── files/                       the OCFL storage root (file-store)
├── plugin-data/<plugin>/state/  state directories (plugin-data)
├── installation/
│   ├── identity.json            grid id, activation id; never role passwords
│   ├── secret_key               only with --secret-key include
│   └── secrets/                 minted envelopes, only with --secrets include
├── boot/
│   ├── profile.boot.json        active boot profile, byte-identical
│   ├── derived/<name>.boot.json derived dev profile, when present
│   └── runs/*.boot-record.json  run records (logs component)
├── env/tap.env                  every registered setting and wiring variable, compose .env form
├── env/secrets.env              secret-class variables, only when declared (encrypted archive)
├── plugins/
│   ├── inventory.json           every plugin, provenance, downloadable verdict
│   ├── source/<slug>.tar        editable/path trees (pinned too with --vendor-all)
│   ├── wheels/*.whl             wheelhouse wheels, copied
│   ├── installed/<slug>.tar     RECORD files, when provenance is unknown
│   └── forensics/<slug>/        HEAD · remote · status.txt · diff.patch
├── secrets/
│   ├── inventory.json           scope:key:kind, source, value or pointer, presence; never values
│   └── envelopes/               only with --secrets include
└── logs/                        file logs
```

Beside the archive, not inside it: `<archive>.digest`, holding the archive digest (the SHA-256 of
the archived `SHA256SUMS`) and `ciphertext_sha256` for an encrypted archive.

## Build Order

| Phase | Delivers | Requirements |
| --- | --- | --- |
| 1 | The database floor, proven on an initialized installation: `create --only db` with the required declarations, the manifest, hashes and archive digest, packed as tar.zst without encryption; the environment member with the variable registry and its guard, because every archive carries it; `verify` without `--restore`, through the checked reader; the shared dump primitive | `-tiers`, `-forensic-default`, `-command`, `-declarations`, `-output`, `-manifest`, `-integrity`, `-safe-read`, `-database`, `-boot`, `-env`, `-app-logs`, `-consistency` |
| 2 | The files phase: the file store, plugin data, the installation volume, plugins, file logs, and the secret inventory. Delivered as four pull requests, one at a time: 2a the installation volume, the secret inventory and file logs; 2b the file store; 2c plugin data; 2d plugins. Until 2d lands, `create` without `--only` stays refused, and `--only files` must `--skip` each component a later pull request delivers (after 2c, `local-plugins`), so no archive silently lacks one | `-file-store`, `-plugin-data`, `-installation`, `-plugins`, `-logs`, `-secrets` |
| 3 | Restore prepare, the initializer's restore road, clone, and `verify --restore` | `-restore-prepare`, `-restore`, `-clone`, `-verify`, and `req-tap-bake-restore` |
| 4 | Archive encryption and secret values | `-encryption`, `-secrets` (values) |
| 5 | Scheduled backups, retention and restore drills | `-periodic` |

Frozen containers (images plus volume snapshots) are a separate, later spec.

## Prior Art

| System | What this spec takes | What it does not |
| --- | --- | --- |
| GitLab `gitlab-backup create` | Component skip list recorded in the archive's metadata; restore only to the same version; secrets file kept out of the backup | No checksums; encryption only at the object store |
| Gitea `gitea dump` | Logs included by default; per-component skip flags | Secret key inside the dump; service must stop; no restore command |
| Sentry self-hosted | A separate export and backup, each named for what it is; encrypted export | Only export and raw volume copies are supported, with no middle tier |
| Discourse | Same-version restore; an explicit switch before a restore may run | Plugins redeclared, not backed up |
| Nextcloud | Quiescing; the server announcing after a restore that it went back in time | No single command |
| Vault and Consul snapshots | Keys held apart from data; read-back check after writing; restore in isolation | — |
| Velero | Exclude beats include; freeze hooks recorded with their results | Cluster-scale machinery |
| Postgres `pg_dump` / `pg_basebackup` | `pg_dump -Fc` for this tier; `backup_manifest` as the model for member hashes | `pg_basebackup` belongs to frozen containers |
| EWF/E01, AFF4 forensic images | The acquisition record (examiner, time, tool, notes) and per-member digests | The imaging formats themselves |
| django-dbbackup | Command naming | No manifest; no version gate |
