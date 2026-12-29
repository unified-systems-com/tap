# TAP Full Backup

## Philosophy

This spec owns the **full backup**: an off-grid copy of everything needed to set an instance back up
as it was when the copy was taken, on a new host or on the same one, made by one command and checked
by another. It fills a gap that canon already names. [`spec-tap-serving.md`](spec-tap-serving.md)
makes a deployment crash-safe "enough for a backup to mean something" and says that "producing and
testing backups is a separate spec and a separate claim." This is that spec.

There are three ways to carry a TAP instance somewhere else, and they answer different questions:

| Tier | Carries | Verb | Version-bound? |
| --- | --- | --- | --- |
| **Export** (GRIFT, `export_grift`) | Grid nodes and edges, re-stamped as one new captured batch | *Merge* this data into another grid | No: GRIFT is the portable interchange format ([`req-grift-format`](../tap_grid/specs/spec-grift-v0.md)) |
| **Full backup** (this spec) | The database, the file store and plugin data volumes, the boot profile, the environment, and with the with-secrets form the installation volume and the secrets | *Set back up* this instance, here or on a new host | Yes: the same TAP version and images |
| **Frozen containers** (future) | Images plus volume snapshots | *Resurrect* the machine | Yes, down to the Postgres data-file format |

**Revised 2026-12-29 (owner ruling Q411): the simple, dumb version.** The design before this one
(owner ruling Q304, 2026-12-20) took the backup while the instance served, with a consistent-copy
declaration per plugin, a restore inbox the initializer loaded at its next start, and a clone mode.
Each review round found another edge in it. George, verbatim: "is there a simpler path where we save
the boot record, the plugin volumes, the database, just batch it all up together and ship the simple,
dumb version?" This revision is that path:

- **The stack is stopped.** Every service but the database is stopped for the whole capture and the
  whole restore. Nothing is written while the copy is made, so the copy needs no consistency logic.
- **The volumes are plain tars.** The file store and plugin data are each taken as the filesystem
  holds them. The database is one `pg_dump`, because a dump is portable across Postgres versions and a
  raw data directory is not.
- **Two forms** (owner ruling Q412): with secrets, so a bare host can be set back up, and without.
- **Optional encryption under a passphrase** (owner rulings Q414, Q416), required for the
  with-secrets form.
- **Restore is the reverse**, onto the same versions, into an empty target, refusing on any mismatch
  (owner ruling Q415).

The live mode, the per-plugin consistent copy, the restore inbox, restore prepare and clone are
retired below. Their text stays as the record of what was considered.

Three convictions shape the requirements below.

**Every gap is declared.** A backup that is silently missing something is worse than one that is
openly missing it, because nobody looks for what the record says is present. Each component carries
one of three states in the manifest: included, omitted (and by whom, and why), or none exists (and
why). Absence is never silent.

**Every choice is declared.** Whether secrets travel and whether the archive is encrypted change what
an archive holds and who can read it. So each one is stated on every run, and none has a default.

**A backup tool must work when the instance does not.** Backups are taken most urgently when something
is already wrong. The tool needs only the database's address and the volumes. It does not need a
healthy boot, loaded plugins or Django settings.

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Complete Copy | One command, with the stack stopped, takes everything needed to set the instance back up: database, file store, plugin data, boot profile, environment, image versions, and with the with-secrets form the installation volume and the secrets. |
| 2. | Declared Contents | The archive states what it contains, what was left out and why, and who took it for what reason. |
| 3. | Checked | Every member is hashed, the manifest is checked against its schema and its members, and every volume tar is checked restorable, before anything is restored. |
| 4. | Secrets Stay Controlled | Secret values travel only in the with-secrets form, and only encrypted under a passphrase that is never stored. |
| 5. | Restore Is The Reverse | An archive restores onto the same TAP version, images and boot profile, into an empty target, and refuses anything else by name. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-backup-tiers | [Three Tiers, One Name Each](#three-tiers-one-name-each) | Proposed | Export merges, backup sets back up, frozen containers resurrect |
| req-tap-backup-command | [The Command](#the-command) | Proposed | Settings-free `tap/backup.py`; `manage.py backup` wrapper in `tap_boot`; `scripts/tap-backup` from the host |
| req-tap-backup-declarations | [Required Declarations](#required-declarations) | Proposed | `--reason`, `--secrets`, and `--encrypt` or `--no-encrypt`; none has a default |
| req-tap-backup-consistency | [The Stack Is Stopped](#the-stack-is-stopped) | Proposed | `scripts/tap-backup` stops every service but the database for the whole run, and starts them again |
| req-tap-backup-output | [Output And Packing](#output-and-packing) | Proposed | Staging inside the output directory; `.partial` then rename; `--replace` |
| req-tap-backup-manifest | [The Manifest](#the-manifest) | Proposed | Form, acquisition, instance, contents; `--reason` mandatory |
| req-tap-backup-integrity | [Member Hashes](#member-hashes) | Proposed | `SHA256SUMS` detects corruption; an out-of-band archive digest is the trust anchor |
| req-tap-backup-safe-read | [Safe Archive Reading](#safe-archive-reading) | Proposed | One checked reader: no traversal, links, duplicates or unknown paths |
| req-tap-backup-database | [The Database](#the-database) | Proposed | `pg_dump -Fc` through the primitive shared with `req-boot-snapshot` |
| req-tap-backup-boot | [Boot Profile](#boot-profile) | Proposed | The active profile byte-identical, and the derived profile |
| req-tap-backup-env | [Environment](#environment) | Proposed | Every registered TAP variable, as a compose `.env`; an unregistered one fails `create` |
| req-tap-backup-volumes | [The Volumes](#the-volumes) | Proposed | The file store and plugin data, each a plain tar of the stopped volume |
| req-tap-backup-secrets | [Two Forms](#two-forms) | Proposed | With secrets: the installation volume, the secrets root and the secret environment values; without: none of them |
| req-tap-backup-encryption | [Archive Encryption](#archive-encryption) | Proposed | tar, zstd, then AES-256-GCM in STREAM chunks under PBKDF2-HMAC-SHA-512 at 600,000 iterations |
| req-tap-backup-verify | [Verify](#verify) | Proposed | Hashes, manifest, members, the dump's table of contents and every volume tar; `--extract` |
| req-tap-backup-restore | [Restore](#restore) | Proposed | The reverse, onto the same versions, into an empty target, under the initializer's lock |
| req-tap-backup-periodic | [Scheduled Backups](#scheduled-backups) | Proposed | Backlog: recurring task plus retention |
| req-tap-backup-forensic-default | [Forensic By Default](#forensic-by-default) | Retired | Retired 2026-12-29 (Q411): there are no per-component flags left to subtract with |
| req-tap-backup-installation | [Installation Volume](#installation-volume) | Retired | Retired 2026-12-29 (Q411, Q412): taken whole by the with-secrets form (`req-tap-backup-secrets`) |
| req-tap-backup-file-store | [File Store](#file-store) | Retired | Retired 2026-12-29 (Q411): a plain tar of the stopped volume (`req-tap-backup-volumes`) |
| req-tap-backup-plugin-data | [Plugin Data](#plugin-data) | Retired | Retired 2026-12-29 (Q411): a plain tar of the stopped volume; no consistent-copy declaration |
| req-tap-backup-plugins | [Plugins That Cannot Be Downloaded](#plugins-that-cannot-be-downloaded) | Retired | Retired 2026-12-29 (Q411): plugins come back through the boot profile's pins |
| req-tap-backup-secrets-encryption | [Secret Encryption](#secret-encryption) | Retired | Replaced 2026-12-20 by `req-tap-backup-encryption` |
| req-tap-backup-logs | [File Logs](#file-logs) | Retired | Retired 2026-12-29 (Q411): logs and run records stay out |
| req-tap-backup-app-logs | [Application Logs](#application-logs) | Retired | Retired 2026-12-29 (Q411) with file logs |
| req-tap-backup-restore-prepare | [Restore Prepare](#restore-prepare) | Retired | Retired 2026-12-29 (Q415): restore runs directly, under the initializer's lock |
| req-tap-backup-clone | [Clone](#clone) | Retired | Retired 2026-12-29 (Q415): no clone mode |

### Three Tiers, One Name Each
----
RID: `req-tap-backup-tiers`  

Status: `Proposed`

TAP has three mechanisms for carrying an instance, and each has one name and one job. Documentation,
commands and code use these names and do not blur them:

- **Export**: GRIFT, merged *into* a grid. Portable across versions and grids. Partial by design.
- **Full backup**: this spec. Sets an instance back up *as* the archived one. Requires the same
  versions. Complete by design.
- **Frozen containers**: images plus volume snapshots. Not specified yet; the copy-on-write volume
  snapshot that [`req-boot-snapshot`](spec-tap-boot-v0.md#pre-migrate-snapshot) names as its scale
  upgrade path belongs to this tier.

A full backup never substitutes for an export, or the reverse. When an operator needs to move data
across a version boundary, the answer is a GRIFT export, not a forced restore. Release 0.10 starts a
fresh grid, and no archive taken before it is restored (owner ruling, 2026-12-29).

The term **boot profile** means the `boot/*.boot.json` recipe.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-tiers-1 | Distinct Commands | Proposed | The backup command and the export command are separate entry points; neither accepts the other's output. | |

### The Command
----
RID: `req-tap-backup-command`  

Status: `Proposed`

`tap/backup.py` is the **settings-free primitive**: `python -m tap.backup <create|verify|restore>`. It
never calls `django.setup()` and never imports a plugin, so it runs on an instance whose application
cannot start. `manage.py backup` (`tap_boot`) is a thin wrapper that hands its arguments over
unchanged. `tap/backup_crypto.py` holds the encryption, and is settings-free too.

Operators run it through `scripts/tap-backup`, from the host:

```
scripts/tap-backup [--output DIR] create -- --reason TEXT --secrets include|exclude --encrypt|--no-encrypt [--passphrase-stdin] [--replace]
scripts/tap-backup restore ARCHIVE -- --secrets install|keep [--expected-digest HEX | --trust-unanchored] [--passphrase-stdin]
```

The wrapper runs the tool in a one-off container of the web service (the same image, environment and
volumes), with the host directory mounted, and passes the facts only the host can read: the TAP
commit, whether the tree is dirty, the image ids, and the operator's name. One run at a time per
compose project: the wrapper holds `/tmp/tap-backup-<project>.lock` for the whole run.

The archive's directory is `0700` and every file the tool writes is `0600`. `.tap-backups/` is in
`.gitignore`.

On an initialized installation the deploy config's `DATABASE_URL` carries the bootstrap password,
which activation re-keyed away. The tool reads the live owner password from the installation volume
through the reader settings uses, and never prints, logs or writes it outside the with-secrets form's
`env/secrets.env`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-command-1 | Runs Without Django | Proposed | `python -m tap.backup create` succeeds in an environment where `django.setup()` would fail, given every declaration and a reachable database, and importing `tap.backup` loads no Django module. | |
| req-tap-backup-command-2 | Wrapper Is Thin | Proposed | `manage.py backup` delegates to `tap.backup` with the same arguments and adds no behaviour. | |
| req-tap-backup-command-3 | Private By Mode | Proposed | The output directory is `0700` and the archive and its digest `0600` on creation. | |
| req-tap-backup-command-4 | Ignored By Git | Proposed | `.tap-backups/`, `.tap-restore-check/` and `.tap-restore-secrets/` are in `.gitignore`. | |
| req-tap-backup-command-5 | Owner Password From The Volume | Proposed | On an initialized installation whose deploy-config `DATABASE_URL` still carries the bootstrap password, `create` connects with the owner password kept in the installation volume, and that password appears in no output and no member of a no-secrets archive. | |

### Required Declarations
----
RID: `req-tap-backup-declarations`  

Status: `Proposed`

`create` takes three declarations, and none has a default:

- `--reason TEXT`: why the archive exists, recorded in the manifest.
- `--secrets include|exclude`: the form ([`req-tap-backup-secrets`](#two-forms)).
- `--encrypt` or `--no-encrypt` ([`req-tap-backup-encryption`](#archive-encryption)).

Every missing declaration is named at once, before anything is touched. `--secrets include
--no-encrypt` is refused (owner ruling Q416): secret values never sit in an unencrypted archive. The
no-secrets form may be either, and says which.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-declarations-1 | None Defaulted | Proposed | `create` missing any of `--reason`, `--secrets`, or `--encrypt`/`--no-encrypt` exits non-zero naming every missing declaration, before connecting to the database. | |
| req-tap-backup-declarations-2 | Secrets Need Encryption | Proposed | `--secrets include --no-encrypt` is refused, naming Q416, before anything is written. | |
| req-tap-backup-declarations-3 | Declarations Recorded | Proposed | The manifest records the form, whether the archive is encrypted, and the reason; never the passphrase. | |

### The Stack Is Stopped
----
RID: `req-tap-backup-consistency`  

Status: `Proposed`

`scripts/tap-backup` stops every running service but the database, records the time it did, runs the
tool, and starts them again whether the run succeeded, failed or was interrupted. The tool refuses
`create` and `restore` without that record (`TAP_BACKUP_SERVICES_STOPPED_AT`): a process cannot stop
its own stack, and an archive must not claim a still moment that never happened.

With nothing else running, the database dump, the volume tars and the boot profile describe one
moment, and no member needs a consistency method of its own. The cost is downtime for the length of
the capture: the dump, the tars and, when encrypted, the sealing.

Before stopping anything the wrapper refuses a web container running an older image than the one
compose would start, because the run's image is recorded and compared on restore. It refuses a
database that is not running. After a `create` it writes `<archive>.maintenance.json` beside the
archive, outside its hashes: the services it stopped, when, and whether they started again. It reads
the archive's name from the tool's output only when that name has exactly the tool's form, so the
container never chooses a host path.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-consistency-1 | Snapshot Time Recorded | Proposed | `db_snapshot_at` falls between `started_at` and `finished_at`. | |
| req-tap-backup-consistency-2 | Services Restarted | Proposed | After the wrapper's run, the services it stopped are started again whether the tool succeeded or failed, and a failure to list them stops nothing and runs nothing. | |
| req-tap-backup-consistency-3 | Wrapper Required | Proposed | `create` and `restore` without the wrapper's stop record exit non-zero before touching anything. | |
| req-tap-backup-consistency-4 | Still And Recorded | Proposed | During a run no web or worker process of the stack is running; the manifest records when they stopped, `<archive>.maintenance.json` when they started again, and a second run on the same stack is refused. | |

### Output And Packing
----
RID: `req-tap-backup-output`  

Status: `Proposed`

`create` stages every member in `<output>/<name>.staging/` (`0700`), packs them as one POSIX tar
through zstd (and, encrypted, through the sealing stream) into `<name>.tar.zst[.tapenc].partial`,
writes the digest sidecar, and renames the sidecar and then the archive into place. The name is
`tap-backup-<grid id>-<UTC stamp>-<with|no>-secrets`. A failure at any step leaves nothing behind. A
killed run's leftovers are removed by the next `create` only when the staging directory carries the
tool's marker naming them. `--replace` keeps the previous pair as `.previous` until the new pair is in
place, and puts it back on any failure.

Staging holds the members in the clear for the length of the capture, including, in the with-secrets
form, the installation volume and the secrets root: the **plaintext-at-rest window** on create. It
lies inside the operator's output directory (`0700`), never under `/tmp`, and is removed on every
exit. The packed archive itself is never on disk in the clear when encrypted. Staging needs about the
archive's size again in free space.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-output-1 | Staging Inside | Proposed | During `create`, every file the tool writes lies under the output directory; nothing is written under `/tmp` or `TMPDIR`. | |
| req-tap-backup-output-2 | Nothing Half-Written | Proposed | A `create` that fails at any step leaves neither a `.partial` file nor a staging directory, and never a new archive under the final name; a second `create` into the same directory while one runs is refused. | |
| req-tap-backup-output-4 | Replace Is Explicit | Proposed | `create` refuses an existing name without `--replace`; with it, a `create` that fails or is killed at any step leaves the previous archive and sidecar intact under their names. | |
| req-tap-backup-output-6 | Archive Published Last | Proposed | A failure while writing or renaming the sidecar leaves no new archive under the final name. | |

### The Manifest
----
RID: `req-tap-backup-manifest`  

Status: `Proposed`

`MANIFEST.json` (schema `tap.backup-manifest/2`, `tap/schemas/backup-manifest.schema.json`) records:

- `form` (`with-secrets` or `no-secrets`) and `encrypted`;
- `acquisition`: the reason, the operator (unverified), the host, the tool and its TAP version and
  commit, when the services were stopped, when the capture started and finished, the dump's snapshot
  time, the command line, and which members passed the leak gate;
- `instance`: the grid id, the boot profile, the TAP version, commit and dirtiness, the web and
  database image ids, the Postgres server and `pg_dump` versions, extensions, migration heads, every
  table's row count and the keystones; and why each fact recorded as null could not be read;
- `contents`: every component and its state.

The components are `db`, `file-store`, `plugin-data`, `boot-profile`, `environment`, `installation`,
`secrets-root`, `secret-environment`, `logs` and `dev-credentials`. The database, the boot profile and
the environment are always included. The secret components are included in the with-secrets form and
omitted by request in the other. A volume the environment does not configure is none-exists, with why.
Logs and the development credentials file are omitted by default.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-manifest-1 | Schema Valid | Proposed | Every manifest `create` writes validates against `backup-manifest.schema.json`. | |
| req-tap-backup-manifest-2 | Reason Required | Proposed | `create` without a non-blank `--reason` exits non-zero before touching the database. | |
| req-tap-backup-manifest-3 | Three States Only | Proposed | Every component appears in `contents` with exactly one of included, omitted or none-exists. | |
| req-tap-backup-manifest-4 | Migration Heads | Proposed | `instance.migrations` equals the latest applied migration per app in the dumped database. | |
| req-tap-backup-manifest-5 | Keystones Described | Proposed | `instance.keystones` lists every keystone in the dumped database, oldest first. | |

### Member Hashes
----
RID: `req-tap-backup-integrity`  

Status: `Proposed`

`SHA256SUMS` lists every member but itself in `sha256sum` format. Its SHA-256 is the **archive
digest**, printed by `create` and written to `<archive>.digest`. The hashes detect corruption; they do
not prove authenticity, because whoever can rewrite a member can rewrite the sums. The digest, kept
apart from the archive, is the trust anchor: `verify` and `restore --expected-digest` check against
it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-integrity-1 | Every Member Hashed | Proposed | `SHA256SUMS` lists every member except itself, and `sha256sum -c` passes on an extracted archive. | |
| req-tap-backup-integrity-2 | Corruption Detected | Proposed | Changing one byte of any member, without updating `SHA256SUMS`, makes `verify` fail and name that member. | |
| req-tap-backup-integrity-3 | Extra Member Detected | Proposed | A member added to the tar after `create` makes `verify` fail. | |
| req-tap-backup-integrity-4 | Anchor Detects Rewrite | Proposed | An archive whose member and `SHA256SUMS` were both rewritten passes `verify` alone and fails `verify --expected-digest` with the original digest. | |
| req-tap-backup-integrity-5 | Digest Emitted | Proposed | `create` prints the archive digest and writes `<archive>.digest`; both equal the SHA-256 of the archived `SHA256SUMS`. | |

### Safe Archive Reading
----
RID: `req-tap-backup-safe-read`  

Status: `Proposed`

Every read of an archive goes through one checked reader. It checks every member before writing
anything: no absolute path, no `..`, no link, no duplicate, nothing outside the [layout](#archive-layout).
It then opens the archive again and runs every check again on the stream it extracts from, so what is
extracted is exactly what passed. Each extracted path is resolved and must lie inside the staging
directory. The volume tars inside an archive are checked by [verify](#verify) with the standard
library's `data` extraction filter.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-safe-read-1 | Traversal Refused | Proposed | An archive with a member named `../x` or `/x`, or one that changes between the two passes, is refused, naming the member, with nothing written outside the staging directory. | |
| req-tap-backup-safe-read-2 | Links Refused | Proposed | An archive containing a symlink or hard link member is refused. | |
| req-tap-backup-safe-read-3 | Duplicates Refused | Proposed | An archive with two members of the same name is refused. | |
| req-tap-backup-safe-read-4 | Unknown Paths Refused | Proposed | A member outside the documented layout is refused. | |

### The Database
----
RID: `req-tap-backup-database`  

Status: `Proposed`

The database is one `pg_dump --format=custom` (`db/tap.dump`), through the dump primitive the
pre-migrate snapshot uses (`tap.pgdump`). The facts the manifest records are read inside the
`REPEATABLE READ` transaction whose exported snapshot the dump is handed, so they describe exactly
the data the dump holds. `db/toc.txt` is the dump's table of contents. A `pg_dump` client older than
the server is refused before any member is written.

A dump, not a copy of the data directory: a dump restores onto another Postgres major version, a
different architecture or collation, and is far smaller.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-database-1 | Shared Primitive | Proposed | The backup and the pre-migrate snapshot call the same dump function; there is one `pg_dump` invocation site in `tap/`. | |
| req-tap-backup-database-2 | Whole Database | Proposed | Every table in the database appears as `TABLE DATA` in `db/toc.txt`. | |
| req-tap-backup-database-4 | Old Client Refused | Proposed | A `pg_dump` client whose major version is older than the server's makes `create` exit non-zero, naming both versions, before any member is written. | |

### Boot Profile
----
RID: `req-tap-backup-boot`  

Status: `Proposed`

The active boot profile, resolved as the entrypoint resolves `TAP_BOOT_PROFILE`, is archived byte for
byte as `boot/profile.boot.json`, with its derived development profile when one exists. It is read
once: the bytes scanned are the bytes archived. It pins the plugins the instance runs, so plugins come
back through it. A plugin installed from a local checkout, which no pin reproduces, is not captured.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-boot-1 | Active Profile Captured | Proposed | The captured profile is byte-identical to the file boot would load for the current `TAP_BOOT_PROFILE`. | |

### Environment
----
RID: `req-tap-backup-env`  

Status: `Proposed`

`env/tap.env` holds every `setting` and `wiring` variable set in the environment
(`tap/env_registry.py`), in compose `.env` form, with the `wiring` ones after a marker. `DATABASE_URL`
loses its password. `secret`, `minted` and `runtime` variables are never written there. A variable
that looks like TAP's and is not registered fails `create`, naming it, because the tool cannot tell
whether a restore needs it.

The boot profile, `env/tap.env`, the dump's table of contents and the manifest pass the **leak gate**:
the repository's credential-pattern scanner, the secret-store file-name check and the envelope-shape
check. These are the members typed or generated on the host, where a value can be pasted by
mistake. The volumes, the dump and the with-secrets members are taken as they are.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-env-1 | Every Registered Variable | Proposed | `env/tap.env` holds every `setting` and `wiring` variable set in the environment at capture, and `wiring` ones are marked. | |
| req-tap-backup-env-2 | Unclassified Fails | Proposed | A `TAP_`-prefixed variable that the registry does not name makes `create` exit non-zero naming it, before any member is written. | |
| req-tap-backup-env-3 | Registry Guarded | Proposed | A new `os.environ` read of an unregistered `TAP_` name in `tap/` or a `tap_*` app fails the guard suite, naming the file and line. | |
| req-tap-backup-env-4 | Leak Gate | Proposed | `env/tap.env` holds no `secret` or `minted` variable and nothing the credential-pattern scanner flags, and a boot profile edited during the capture is archived as it was scanned. | |
| req-tap-backup-env-6 | Backup Inputs Not Captured | Proposed | `TAP_BACKUP_DIR` is neither refused nor captured; the retired `TAP_BACKUP_PASSWORD` is refused by name, because a passphrase never comes from the environment. | |
| req-tap-backup-env-7 | Database URL Without Password | Proposed | `env/tap.env` carries `DATABASE_URL` with no password component, in the userinfo or the query. | |

### The Volumes
----
RID: `req-tap-backup-volumes`  

Status: `Proposed`

The file store (`TAP_FILES_ROOT`, read through `tap_files.root`) and plugin data
(`TAP_PLUGIN_DATA_ROOT`, read through `tap_plugins.data_root`) are each taken as one POSIX tar of the
stopped volume: `volumes/files.tar` and `volumes/plugin-data.tar`. Every entry is taken as the
filesystem holds it: links as links, modes kept, nothing followed or filtered. `lost+found` at a
volume's top is the filesystem's and is left out. The stack is stopped, so nothing changes while the
tar is written, and no plugin declares how its files are copied.

A variable that is not set means the instance has no such volume, recorded none-exists. A variable
that names something missing, not a directory, or a link refuses, and so does any file that cannot be
read: an archive never silently lacks part of a volume. Each volume tar then passes the same `data`
extraction filter [verify](#verify) and [restore](#restore) apply, so an archive is never published
with an entry its own restore would refuse (an absolute or escaping link, a device): such a volume
refuses `create`, naming the entry. The rebuildable volumes (`venv`, `uv_cache`,
`tailwind_bin`) are not taken.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-volumes-1 | As The Filesystem Holds It | Proposed | Each volume tar lists every entry of its volume but `lost+found`, with links kept as links. | |
| req-tap-backup-volumes-2 | Nothing Silently Missing | Proposed | A volume root that is a link, missing or not a directory, a file in it that cannot be read, or an entry the `data` filter refuses, makes `create` exit non-zero naming it, with no archive written. | |

### Two Forms
----
RID: `req-tap-backup-secrets`  

Status: `Proposed`

George, verbatim (owner ruling Q412): "the with secrets backup exports and stores the secrets so the
whole host can be set back up. without secrets is just the data on the grid and the plugins and
literally everything except the secrets."

- **With secrets** (`--secrets include`, always encrypted): everything below, plus the installation
  volume (`secrets/installation.tar`: the identity, the minted secret key and role passwords, the
  minted secrets), the secrets root (`secrets/secrets-root.tar`), and `env/secrets.env`, every
  `secret` and `minted` variable set and `DATABASE_URL` in full. A boot record that keeps its identity
  in the installation volume, with no volume to read, refuses this form. One that takes both its grid
  id and its key from the environment keeps nothing there, so any installation volume mounted is not
  its own: it is left out, recorded none-exists, and its passwords never leave the host. On restore, an
  archived identity whose grid is not the manifest's is refused before anything is written.
- **Without secrets** (`--secrets exclude`): the database, the volumes, the boot profile and the
  environment. It never reads the installation volume's secrets or the secrets root. Restoring it
  needs this grid's secrets already on the target.

The plugin data and file store volumes are data, taken in both forms, whatever a plugin keeps in them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-secrets-1 | With Secrets Is Complete | Proposed | A with-secrets archive holds the installation volume, the secrets root and `env/secrets.env`, and its manifest marks each included. | |
| req-tap-backup-secrets-2 | Without Secrets Holds None | Proposed | A no-secrets archive holds none of the installation volume, the secrets root or `env/secrets.env`, and `verify` refuses one whose manifest says it does. | |
| req-tap-backup-secrets-3 | Leak Gate On Host Text | Proposed | A credential shape, a secret-store file name or an envelope in the boot profile, the environment member or the manifest aborts `create`, naming the member and never the value. | |

### Archive Encryption
----
RID: `req-tap-backup-encryption`  

Status: `Proposed`

`--encrypt` seals the archive as it is written, so it is never on disk in the clear
(`tap/backup_crypto.py`, owner ruling Q414a):

| Part | Choice | Why |
| --- | --- | --- |
| Key derivation | PBKDF2-HMAC-SHA-512, exactly 600,000 iterations (a reader accepts no other count, Q432a), a random 16-byte salt per archive, a 32-byte key | PBKDF2 is the FIPS-approved password-based KDF (NIST SP 800-132), so it works under the FIPS provider on every crypto profile. Argon2id resists GPU guessing better but is not FIPS-approved. |
| Cipher | AES-256-GCM in the STREAM construction: 1 MiB chunks, nonce `prefix(7) ‖ counter(4) ‖ last(1)`, the header as associated data | A changed header, a changed, dropped or reordered chunk, a stream cut short, or bytes after the last chunk each fail authentication (Hoang, Reyhanitabar, Rogaway and Vizár, CRYPTO 2015). |
| Format | `TAP-BACKUP-ENC\n`, a 4-byte header length, a canonical JSON header naming every parameter, then the chunks | Self-describing: a reader takes the iteration count and salt from the header, and accepts only the algorithms and chunk size this version writes. |
| Library | `cryptography` (`PBKDF2HMAC`, `AESGCM`) | Already a dependency, built against the system OpenSSL and its FIPS provider. |

The **passphrase** comes from a terminal prompt (asked twice on `create`) or the first line of
standard input with `--passphrase-stdin`, which `scripts/tap-backup` hands to the tool untouched; never
from argv or the environment, so it cannot reach `ps`,
a shell history or a process's environment. It is never stored or printed. It must be at least 16
characters (owner ruling Q414b), and is normalized to Unicode NFC so the same passphrase typed on
another system opens the archive. No key derivation protects a weak passphrase; the length rule is
the floor, not a guarantee.

An encrypted archive's name ends `.tar.zst.tapenc`, and its manifest records `encrypted: true`. The
digest sidecar is the SHA-256 of the archived `SHA256SUMS`, as for any archive, so checking it needs
the passphrase.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-encryption-1 | Never In The Clear | Proposed | An encrypted archive holds no plaintext member text, opens to the same members at every chunk boundary, and verifies with its passphrase. | |
| req-tap-backup-encryption-2 | Parameters Recorded | Proposed | The header names PBKDF2-HMAC-SHA-512, the iteration count, the salt and the cipher; `create` writes 600,000 iterations and a fresh salt every time, and a reader refuses any other count before deriving a key (owner ruling Q432a). | |
| req-tap-backup-encryption-3 | Tamper Fails | Proposed | A wrong passphrase, a changed header, a changed, dropped or reordered chunk, a cut stream or appended bytes each fail to open, and nothing unauthenticated is read. | |
| req-tap-backup-encryption-4 | Passphrase Controlled | Proposed | A passphrase shorter than 16 characters is refused by its length, never its text; it is read only from a terminal or with `--passphrase-stdin`, and no option or variable takes it. | |

### Verify
----
RID: `req-tap-backup-verify`  

Status: `Proposed`

`verify ARCHIVE [--expected-digest HEX] [--passphrase-stdin] [--extract DIR]` extracts the archive
through the checked reader (opening it first when encrypted) and checks:

- every member against `SHA256SUMS`, and the digest against `--expected-digest` when given;
- the manifest against its schema, its form and `encrypted` against the archive, and every included
  component's required members against what is present, with no stray member;
- the dump's table of contents;
- every volume tar against the standard library's `data` extraction filter, so a restore cannot fail
  part-way on an entry it would refuse (an absolute or escaping link, a device).

`--extract DIR` keeps what was checked in `DIR` (new, `0700`) for an operator setting up a bare host
from the archive: its `env/` members and boot profile are what the host's `.env` and `boot/` need
before `restore` can run. `DIR` holds everything in the clear, secrets included for the with-secrets
form, and is the operator's to remove.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-verify-1 | Hash And Manifest | Proposed | `verify` fails on any integrity or manifest-membership violation and names it. | |
| req-tap-backup-verify-2 | Volume Tars Restorable | Proposed | A volume tar holding an entry the `data` filter refuses makes `verify` fail before any restore. | |
| req-tap-backup-verify-3 | Extract Is Explicit | Proposed | `verify --extract DIR` leaves the checked members in a new `0700` `DIR`, and refuses a `DIR` that exists. | |

### Restore
----
RID: `req-tap-backup-restore`  

Status: `Proposed`

`scripts/tap-backup restore ARCHIVE -- --secrets install|keep` is the reverse of `create` (owner
rulings Q411, Q415). With every service but the database stopped, the tool checks the whole archive
as `verify` does, then checks the target, and refuses anything below before it writes:

- **A trust anchor** (owner ruling Q431). Loading a dump runs its SQL as the owner, and its checksums
  show only that it is whole, not who wrote it. So an unencrypted archive is restored only with
  `--expected-digest` (the digest kept apart from it, its `.digest` file) or a declared
  `--trust-unanchored`, which restore prints. Without either, it is refused before anything is read,
  created or stopped. An encrypted archive is authenticated by its passphrase and needs neither.
- **The same versions.** The archive's TAP version, web and database image ids and boot profile must
  equal this host's. An archive from before 0.10 (manifest `tap.backup-manifest/1`) is refused,
  naming its version: there is no restore across versions. A version move goes through a GRIFT
  export.
- **An empty target.** The database holds no relations. Each volume the archive includes is
  configured here and empty. Restore never overwrites an installation: to restore in place, remove
  the volumes and start the database alone (`scripts/dc up -d db`), then restore.
- **The form.** `--secrets install` needs a with-secrets archive, and an empty installation volume and
  secrets root, and a host whose record takes its grid id from the environment must already name the
  archive's grid. `--secrets keep` uses this host's own secrets, and needs this host to be the archive's
  grid.

Then, under the initializer's advisory lock on the maintenance database, with its primitives
(`tap.initialize`: `installation_lock`, `apply_owner_password`, `apply_stamp`):

1. **Load** the dump into the empty database: `pg_restore --single-transaction --exit-on-error
   --no-owner --no-privileges`, all or nothing. The owner role owns what it loads, and boot provisions
   the search role and its grants again.
2. **Volumes**: each volume tar into its root, through the `data` filter, then each file and directory
   given back its archived permission bits, which the filter changes. The setuid, setgid and sticky
   bits stay dropped. Under `--secrets install`,
   the installation volume into its root, and the secrets root into `<archive's directory>/.tap-restore-secrets`
   (`0700`), because the container mounts the secrets root read-only. `scripts/tap-backup` copies it
   into the host's secrets root and removes the staging directory on every exit, success or failure.
   A staging directory already there means a restore did not finish: it is refused, never reused.
3. **Stamp**: when the installation volume holds an identity, set the owning role's password to the
   identity's and write the installation stamp (`COMMENT ON DATABASE`), which `pg_dump` does not
   carry. The next start then takes the initializer's Finish road.

The **plaintext-at-rest windows** on restore: the checked extraction (`<archive's
directory>/.tap-restore-check`, `0700`) for the whole run, and the secrets staging directory until the
wrapper has copied it. `scripts/tap-backup` names both, refuses either one that already exists before
it stops anything, whatever `--secrets` says, and removes both on every exit of its own, including one
the tool never returns from. The tool removes its extraction as it finishes, and a removal that fails
is reported, never passed over.

A restore that fails part-way leaves the target partly written, and a second restore refuses it as not
empty: remove the volumes and the database volume, and restore again. Sessions and the task queue's
claims come back as they were at the capture; the next start treats them as after any restart.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-restore-1 | Database Recreated | Proposed | After `restore` onto an empty target, every table's row count equals the archive's manifest. | |
| req-tap-backup-restore-2 | Volumes Recreated, Never Overwritten | Proposed | After `restore`, each volume holds the archive's tree, links included; a second `restore` onto the same target, or onto empty volumes beside a loaded database, refuses before writing anything. | |
| req-tap-backup-restore-3 | Refused Before Writes | Proposed | A different TAP version, image id or boot profile, `--secrets install` with a no-secrets archive or onto a host whose environment names another grid, `--secrets keep` on another grid, or a volume not configured or not empty, is refused by name before anything is written. | |
| req-tap-backup-restore-4 | Secrets Installed And Stamped | Proposed | `--secrets install` writes the installation volume and stages the secrets root `0700`, sets the owner role's password to the restored identity's, and stamps the database with its activation and grid id. | |
| req-tap-backup-restore-5 | Plaintext Staging Removed | Proposed | `scripts/tap-backup restore` copies the staged secrets into the host's secrets root, removes the secrets staging and the checked extraction on success and on failure, and refuses either one that already exists, in both `--secrets` modes, before stopping anything and without removing it. | |
| req-tap-backup-restore-6 | Before 0.10 Refused | Proposed | An archive whose manifest is `tap.backup-manifest/1` is refused, naming its schema and TAP version. | |
| req-tap-backup-restore-7 | All Or Nothing Load | Proposed | A dump that fails part-way leaves the target database empty. | `--single-transaction` |
| req-tap-backup-restore-8 | Anchor Before Load | Proposed | `restore` of an unencrypted archive with neither `--expected-digest` nor `--trust-unanchored` is refused before its check directory is created. | Owner ruling Q431 |

### Scheduled Backups
----
RID: `req-tap-backup-periodic`  

Status: `Proposed`

Backlog. A recurring task runs `create` on a schedule with a configured reason prefix, and a retention
policy removes old archives. A scheduled run stops the stack like any other, so its schedule is a
maintenance window. It declares `--secrets exclude`, because it has no one to type a passphrase.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-backup-periodic-1 | No Scheduled Secrets | Proposed | A scheduled backup cannot be configured with `--secrets include`. | |

### Forensic By Default
----
RID: `req-tap-backup-forensic-default`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411).** Each component was included unless the operator removed it
> by name (`--only`, `--skip`), and the removal was recorded. The simple version takes everything for
> its form and has no per-component flags; "every gap is declared" carries on in the manifest's
> states ([`req-tap-backup-manifest`](#the-manifest)).

### Installation Volume
----
RID: `req-tap-backup-installation`  

Status: `Retired`

> **Retired 2026-12-29 (owner rulings Q411, Q412).** The installation volume was read field by field,
> with role passwords never travelling and a field no rule classified refused. The with-secrets form
> now takes the volume whole, encrypted ([`req-tap-backup-secrets`](#two-forms)); the no-secrets form
> takes none of it.

### File Store
----
RID: `req-tap-backup-file-store`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411).** The OCFL storage root was copied object by object while
> the instance served, each object checked with the store's own check against the database's
> references. With the stack stopped, the volume is one plain tar ([`req-tap-backup-volumes`](#the-volumes)).

### Plugin Data
----
RID: `req-tap-backup-plugin-data`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411).** State directories were copied while serving, through a
> consistent-copy method each plugin declared (owner rulings Q327c, Q398). With the stack stopped, the
> volume is one plain tar, caches included, and no plugin declares anything
> ([`req-tap-backup-volumes`](#the-volumes)).

### Plugins That Cannot Be Downloaded
----
RID: `req-tap-backup-plugins`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411).** Plugins whose pin could not reproduce them were to be
> vendored into the archive. Plugins come back through the boot profile's pins
> ([`req-tap-backup-boot`](#boot-profile)); a plugin installed from a local checkout is not captured.

### Secret Encryption
----
RID: `req-tap-backup-secrets-encryption`  

Status: `Retired`

> **Retired 2026-12-20 (owner ruling Q304).** Only a secrets member was to be encrypted; the whole
> archive is encrypted instead ([`req-tap-backup-encryption`](#archive-encryption)).

### File Logs
----
RID: `req-tap-backup-logs`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411).** Everything under `logs/`, and the boot run records, were
> archived. Logs stay out of the simple version.

### Application Logs
----
RID: `req-tap-backup-app-logs`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q411)** with file logs.

### Restore Prepare
----
RID: `req-tap-backup-restore-prepare`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q415).** A host step was to check and decrypt the archive into a
> restore inbox and write a `restore-pending` identity, for the initializer's restore road
> (`req-tap-bake-restore`, retired with it) to load at the next start. Restore now loads directly,
> with the stack stopped, under the initializer's lock and with its primitives
> ([`req-tap-backup-restore`](#restore)).

### Clone
----
RID: `req-tap-backup-clone`  

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q415).** An archive was to seed a second instance with its own
> grid id and recorded lineage. There is no clone mode: restore keeps the archive's grid.

## Archive Layout

| Member | Component | Form |
| --- | --- | --- |
| `MANIFEST.json` | the manifest | both |
| `SHA256SUMS` | the member hashes | both |
| `db/tap.dump`, `db/toc.txt` | `db` | both |
| `volumes/files.tar` | `file-store` | both, when configured |
| `volumes/plugin-data.tar` | `plugin-data` | both, when configured |
| `boot/profile.boot.json`, `boot/derived/<name>.boot.json` | `boot-profile` | both |
| `env/tap.env` | `environment` | both |
| `env/secrets.env` | `secret-environment` | with secrets |
| `secrets/installation.tar` | `installation` | with secrets, when the record keeps one |
| `secrets/secrets-root.tar` | `secrets-root` | with secrets, when one exists |

Any other member is refused by the checked reader.

## Build Order

1. `create` and `verify` of the database (tap#2091, merged).
2. The simple version (owner ruling Q411): the volumes, the two forms, encryption, and restore, in one
   PR. This replaces the earlier phases 2 to 5.
3. Scheduled backups ([`req-tap-backup-periodic`](#scheduled-backups)), when wanted.

## Prior Art

| System | What this spec takes | What it does not |
| --- | --- | --- |
| GitLab `gitlab-backup create` | Restore only to the same version; secrets file kept apart unless asked | No checksums; encryption only at the object store |
| Gitea `gitea dump` | The service stops; one archive of everything | Secret key inside the dump; no restore command |
| Discourse | Same-version restore; an explicit switch before a restore may run | Plugins redeclared, not backed up |
| Vault and Consul snapshots | Keys held apart from data; restore in isolation | — |
| Postgres `pg_dump` | `pg_dump -Fc` for the database, for its portability | `pg_basebackup` belongs to frozen containers |
| age, `tink` streaming AEAD | The STREAM construction: chunked AEAD with a counter and a last-chunk flag | Their key formats |
| EWF/E01, AFF4 forensic images | The acquisition record (examiner, time, tool, notes) and per-member digests | The imaging formats themselves |
