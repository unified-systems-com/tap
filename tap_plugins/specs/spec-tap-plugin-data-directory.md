# Plugin Data Directory Specification

## Philosophy

Some plugins need a place on disk that is theirs: a SQLite database they update in place, a bare git
clone, a downloaded scanner binary, a cache of large files fetched from a public source. None of that
is graph data, and none of it can be expressed as "store these bytes, read these bytes back". It needs
a real directory on a real local filesystem.

Until now a plugin that needed one resolved its own: its own environment variable, its own default
under the runtime user's home, inside the container's writable layer. The data vanished whenever the
container was recreated, nothing in core knew the directory existed, and every plugin answered "where
do I put my stuff" a different way. Issue# 456 - tap recorded this as a pattern to standardise once it
had appeared twice. It has now appeared more than twice.

This specification gives every plugin one answer. Core owns the place, on a mounted volume when the
operator enabled one. A plugin declares in its
manifest that it needs a directory and says what kind of data it holds. Core creates
`<root>/<slug>/`, hands the plugin the path, and reports what is there. Inside its directory the plugin
uses ordinary file calls and structures things however it likes.

Two boundaries keep this small:

- **This is sub-grid.** A plugin data directory has no node on the grid and no file inside it is
  represented on the grid (ruled 2026-11-16). Core can see the directory's outline (it exists, who
  owns it, how big it is); it does not see individual writes. Files that should be catalogued,
  versioned, downloadable and logged belong in the on-grid file store, which is a separate
  specification and a separate mounted volume.
- **The trust boundary is the instance, not the plugin.** Plugins are trusted code. Nothing here
  sandboxes a plugin or prevents one plugin from touching another's directory. The guards in this
  specification exist to stop accidents (data silently written to a disk that is thrown away, a
  directory deleted by mistake, a cache copied into every backup), not to contain hostile code.

### Prior Art

Surveyed 2026-11-16 by a research agent; each line says whether the source was read in that survey or
recalled. Inspiration only: no code was taken.

| Project | Mechanism | What this specification takes | What does not fit |
| --- | --- | --- | --- |
| systemd (`systemd.exec`, read) | A unit declares `StateDirectory=` / `CacheDirectory=`; the manager creates the directory, fixes ownership only when the top level mismatches, and passes the path in an environment variable. State and cache are never removed on stop; removal is the explicit `systemctl clean`. Directory quotas arrived in v258 and are silently "not set" where the filesystem lacks project quotas. | Declare the kind up front; the host creates the directory and hands over the path; purge is a separate explicit verb; a size limit is reported as enforced only where the host really enforces it. | Per-unit users and the `private/` indirection; TAP runs every plugin as one runtime user. |
| XDG Base Directory specification (read) | Separate roots for data, state and cache; directories created `0700`; applications must cope when a write fails. | The cache versus state vocabulary and the `0700` default. | Per-user home layout. |
| Cache Directory Tagging Specification (read) | A file named `CACHEDIR.TAG` whose first 43 octets are `Signature: 8a477f597d28d172789f06886806bc55` marks a directory backup tools should skip; `tar --exclude-caches` honours it. | Core writes the tag into every directory declared a cache. | Nothing. |
| Android app-specific storage (read) | An app gets a private files directory and a private cache directory; the cache quota is advisory and over-quota caches are the first cleared when space runs low. | A declared size on a cache is a budget, not a write barrier. | Automatic eviction by the host; this specification never deletes what a plugin keeps automatically (core removes only its own `.tap-runs/` scratch and orphaned `.tap-staging/` stages). |
| Snap and Flatpak (read; Flatpak's uninstall flag recalled) | Per-app data directories handed to the app by the host; removing the app keeps or snapshots its data, and deletion is an explicit flag. | Uninstall never deletes data. | Snap's per-revision copies, which are unworkable for gigabyte directories. |
| VS Code extension API (read; orphan complaint recalled) | The host hands an extension its storage location through the extension context and deprecated the string-path variants extensions rebuilt by hand. Storage left behind after uninstall has no purge verb. | One accessor is the only way to learn the path; an orphan list and a purge verb exist from the first release. | Nothing. |
| Kubernetes (read) | A volume not treated as ephemeral storage is not measured by the platform: "You need to monitor the disk usage by yourself." The default measurement is a periodic directory walk. | Core measures by a bounded walk and publishes the figure with the time it was taken. | Eviction as the response to an over-size tenant. |
| bbolt and systemd block-device locking (read) | Ordinary users of a resource hold a shared `flock`; the operation that must have it alone takes an exclusive one without waiting and gives up if it cannot. systemd states plainly that these are BSD locks and not POSIX ones. | The in-use lock, exactly: shared by every process that has the plugin loaded, exclusive for purge. | Locking the data itself; the lock here is on a separate file. |
| dpkg (read) | One lock file beside the data it guards, never unlinked; the source says removing it is always wrong, because a second process can then lock a new file of the same name while the first still holds the old one. | The lock file sits outside the directory it guards and is never deleted. | dpkg's POSIX record locks, which a process loses when it closes any descriptor on the file and which a forked child does not inherit. |
| PostgreSQL, git, restic, BorgBackup (read) | A file recording the holder's process id, with staleness judged by probing the id or by age (git 12 hours, restic 30 minutes). | Nothing: a kernel lock ends when its process does, with no id to go stale or be reused, and a process id means nothing across containers. | The whole approach, which these projects need only because they run across hosts or on storage with no kernel locks. |
| SQLite documentation (read) | Write-ahead mode "does not work over a network filesystem"; network file locks are unreliable; a plain copy of a live database can mix old and new content. | The root must be a local filesystem; the report names the filesystem type. | Nothing. |

Two regrets recur across these systems and shape the requirements below: no split between cache and
state from the first release (XDG and iOS both added it later), and data silently landing on storage
that is thrown away because the intended volume was not mounted.

## Goals

|    |                |                                                                                          |
| :---: | ---         | ---                                                                                      |
| 1. | One Answer      | Every plugin that keeps data declares it and asks core for the path; a run's scratch needs no declaration (`req-tap-plugin-datadir-scratch`) |
| 2. | Never Silent    | Data never lands on throw-away storage unnoticed. Nothing a plugin keeps is deleted automatically: core removes only inside its own reserved trees, `.tap-runs/` and `.tap-staging/` |
| 3. | Declared Kind   | A directory says whether it is a re-fetchable cache or state that must be kept           |
| 4. | Visible Outline | An operator can see which plugins hold disk, where, how much, and what is in it          |
| 5. | Small           | Core provides a directory and facts about it; it does not mediate the plugin's file I/O  |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-plugin-datadir-scope | [Scope](#scope) | Implemented | A sub-grid working directory per plugin; not the file store; no grid node |
| req-tap-plugin-datadir-root | [The Root](#the-root) | Implemented | One core setting, one mounted local volume, resolved in one place |
| req-tap-plugin-datadir-manifest | [Manifest Declaration](#manifest-declaration) | Implemented | A `[data_directory]` table: purpose, durability, declared maximum size |
| req-tap-plugin-datadir-provision | [Provisioning](#provisioning) | Implemented | Core creates `<root>/<slug>/`, private to the runtime user, with a core-written description file |
| req-tap-plugin-datadir-mount-gate | [Mount Gate](#mount-gate) | Implemented | Boot refuses when a plugin declares a directory and the root is not a mounted, writable volume |
| req-tap-plugin-datadir-accessor | [The Accessor](#the-accessor) | Implemented | One function returns a plugin's directory; an undeclared plugin is refused |
| req-tap-plugin-datadir-sharing | [Sharing Between Plugins](#sharing-between-plugins) | Implemented | Use the owning plugin's interface; not enforced |
| req-tap-plugin-datadir-lifecycle | [Lifecycle And Purge](#lifecycle-and-purge) | Implemented | Nothing a plugin keeps is deleted automatically (core's own `.tap-runs/` and `.tap-staging/` excepted); orphans are listed; purge is an explicit command |
| req-tap-plugin-datadir-report | [Reported Facts](#reported-facts) | Implemented | The plugin report carries each directory's facts and a bounded listing of its contents |
| req-tap-plugin-datadir-health | [Health Probe](#health-probe) | Implemented | A probe reports the root and each declared directory as usable or not |
| req-tap-plugin-datadir-backup-facts | [Facts A Backup Will Need](#facts-a-backup-will-need) | Implemented | Durability is recorded and caches are tagged now; building the backup is not in this specification |
| req-tap-plugin-datadir-size-use | [Using The Declared Size](#using-the-declared-size) | Backlog | What the declared maximum is compared against and what happens when it is exceeded |
| req-tap-plugin-datadir-free-floor | [Free-Space Floor](#free-space-floor) | Backlog | One floor on free space for the whole volume, checked before large writes |
| req-tap-plugin-datadir-helpers | [Shared Helpers](#shared-helpers) | Backlog | Single-writer lock and dataset age as core helpers; the staged swap is built as `req-tap-plugin-datadir-staging` |
| req-tap-plugin-datadir-scratch | [Run Scratch](#run-scratch) | Implemented | Core-owned per-run scratch, no declaration; removed at close, at abandon and by the sweep |
| req-tap-plugin-datadir-scratch-env | [The Scratch Environment](#the-scratch-environment) | Implemented | HOME, TMPDIR and the XDG homes for a run's child processes and libraries, inside its scratch |
| req-tap-plugin-datadir-staging | [Staging](#staging) | Implemented | A held stage inside the data directory; orphaned stages swept once their own lock is free |
| req-tap-plugin-datadir-scratch-hint | [Scratch Sizing Hint](#scratch-sizing-hint) | Implemented | Optional `[scratch] peak_bytes`, reported and never enforced |
| req-tap-plugin-datadir-scratch-adoption | [Scratch Adoption](#scratch-adoption) | Implemented | `validate_plugin` notes a plugin's own temporary files; never refuses |
| req-tap-plugin-datadir-nongoals | [v0 Non-Goals](#v0-non-goals) | Implemented | What this specification deliberately does not do |

### Scope
----
RID: `req-tap-plugin-datadir-scope`

Status: `Implemented`

A plugin data directory is a directory under a core-owned root, named by the plugin's slug, that the
plugin reads and writes with ordinary file calls. It is for working data whose shape only the plugin
understands: databases written in place, version-control clones, downloaded tools, caches of fetched
datasets, scratch trees.

It is **not** the file store. A file that a user should be able to find on the grid, download,
and see the history of is stored through the file store and has a node. A plugin may use both: a
directory for its working data and the file store for the documents it wants seen.

No node represents a plugin data directory, and no node represents anything inside one (ruled
2026-11-16: "this is sub-grid information"). The facts core reports about a directory
(`req-tap-plugin-datadir-report`) come from the manifest and the filesystem, not from the grid.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-scope-1 | No Grid Type | Implemented | No TAP-managed node or edge type represents a plugin data directory or its contents; provisioning, reporting and purging create no grid write. | |
| req-tap-plugin-datadir-scope-2 | Separate From The File Store | Implemented | The plugin data root and the file store root are different settings resolving to different directories; when both are set, the mount gate fails if the two resolve to the same path or one contains the other. | Two volumes, ruled 2026-11-16. |

### The Root
----
RID: `req-tap-plugin-datadir-root`

Status: `Implemented`

Plugin data directories live under one of two roots. Which one a directory lands under is decided by
whether the operator enabled a volume and by what the plugin declared
(`req-tap-plugin-datadir-mount-gate`).

**The volume root, which is optional** (ruled 2026-11-16).

- **Setting.** `settings.TAP_PLUGIN_DATA_ROOT`, projected from the environment variable
  `TAP_PLUGIN_DATA_ROOT` in `tap/settings.py`. It has **no default**. Unset or empty means the plugin
  data volume is not enabled on this instance. Set means the operator has said "this is my volume",
  and from then on it must be usable. Every consumer reads the setting; none reads the environment
  variable. The one exception is the backup tool, which runs without settings: it reads the variable
  through `tap_plugins/data_root.py`, the setting's declared partner (`TAP-KNOWN-DUPE(plugin-data-root)`). This follows the rule the secrets root arrived at (`req-tap-cares-secrets-root-resolution`),
  and its absence of a default follows the injection-first stores that spec surveyed: no setting, no
  store.
- **Why no default.** A built-in default path makes "the operator did not configure a volume" and
  "the operator configured one and it is broken" look the same. With no default they are two
  different states, and only the second is an error.
- **Compose.** The compose files in this repository enable the volume: they mount a named volume in
  the `web` service and set the variable to its path. A named volume belongs to one compose project,
  so each development session has its own plugin data and tearing a session down destroys it. An
  operator who does not want the volume removes both lines. Sharing one plugin data volume across
  sessions is not supported: it would put several writers on directories whose locks and staged swaps
  assume one.
- **Image.** The image creates the conventional mount path owned by the runtime user, so a new empty
  named volume mounted there starts with usable ownership.
- **Local filesystem.** The volume must be a local filesystem. A host directory shared into a
  container through a network or virtualised file-sharing layer is not supported, because SQLite's
  write-ahead mode and POSIX file locks are not reliable there. The report names the filesystem type
  (`req-tap-plugin-datadir-report`).

**The ephemeral root, which always exists.** A fixed, core-owned directory inside the container's own
filesystem, under the runtime user's data directory. Core creates it when it is first needed.
Everything in it is lost when the container is recreated, and that is its stated contract. Only
directories declared `"cache"` are ever placed there, and only when the volume is not enabled.

**One process family.** Only code running in a container that mounts the volume can reach a
directory on it. Today that is the `web` service, which also runs the scheduler. A future worker
service that runs plugin code must mount the same volume.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-root-1 | One Setting, No Default | Implemented | `TAP_PLUGIN_DATA_ROOT` is read from the environment in `tap/settings.py` only; with the variable unset the setting is empty and no path literal stands in for it. | Guard-pinned, as the secrets root is. |
| req-tap-plugin-datadir-root-2 | Repository Compose Enables It | Implemented | Every compose file in this repository that defines the `web` service mounts a named volume and sets the variable to that mount path. | Includes the CI and Codespaces overlays. Lands after the image that prepares the mount path (`-root-3`) is published, because spawn and the lean-boot gate run the published image: wired first, the volume is root-owned and the gate refuses it (seen on PR# 1224 - tap); wired once tap-web `sha-dfade0d`, which carries the path, was published. |
| req-tap-plugin-datadir-root-3 | Image Prepares Ownership | Implemented | In the built image the conventional mount path exists and is owned and writable by the runtime user. | So an empty named volume inherits usable ownership. |
| req-tap-plugin-datadir-root-4 | Core Never Creates The Volume Root | Implemented | No core code creates the volume root directory; a configured root that is missing is reported by the mount gate, never repaired. | Creating it would hide an unmounted volume. Core does create the ephemeral root. |
| req-tap-plugin-datadir-root-5 | Ephemeral Root Is Fixed | Implemented | The ephemeral root's location is one constant in core, is not configurable by a plugin, and is not on the configured volume. | |

### Manifest Declaration
----
RID: `req-tap-plugin-datadir-manifest`

Status: `Implemented`

A plugin that needs a directory declares it in `tap-plugin.toml` with one optional table:

```toml
[data_directory]
purpose = "Local copies of public datasets, refreshed hourly."
durability = "cache"
max_bytes = 2147483648
```

| Key | Required | Meaning |
| --- | :---: | --- |
| `purpose` | Yes | One sentence saying what the plugin keeps there. Shown to operators. Non-empty, at most 255 characters, no control characters. |
| `durability` | Yes | `"cache"`: everything in the directory can be fetched or rebuilt, and losing it costs time only. `"state"`: something in the directory cannot be rebuilt and must survive. A directory holding both is `"state"`. |
| `max_bytes` | Yes | The largest size the author expects the directory to reach, in bytes, as a positive integer. A declared convention in this release: core records and reports it and does nothing else with it (`req-tap-plugin-datadir-size-use`). |
| `executes` | No | `true` when the plugin runs programs from its directory, such as a tool it downloads. Default `false`. |
| `consistent_copy` | No | A `"state"` directory only: how a backup taken while the instance serves copies the files the plugin writes in place. A table with `method`, a copier TAP implements (today only `"sqlite"`), and `files`, a non-empty list of patterns relative to the directory, one path component per level, with shell wildcards (`*`, `?`, `[...]`) inside a component; `**`, `.` and `..` components, and names core reserves (`.tap-*`, `CACHEDIR.TAG`) are refused. See *The consistent copy* below. |

The table is absent for a plugin that needs no directory, and such a plugin gets none.

**Durability decides where the directory may live** (ruled 2026-11-16). There is no separate field
for "ephemeral or persistent", because the durability already answers it: `"state"` must be on the
volume, and `"cache"` is on the volume when the operator enabled one and under the ephemeral root
when not (`req-tap-plugin-datadir-mount-gate`). A plugin that only wants scratch space that is never
kept declares nothing: its runs ask for core-owned run scratch (`req-tap-plugin-datadir-scratch`;
owner ruling PS1, 2026-12-07, which replaces the 2026-12-05 rule that every plugin with a CARES
component declare a directory). The table is for data a plugin keeps between runs.

**Running programs** (ruled 2026-11-16). A plugin that executes anything from its directory declares
`executes = true`. The convention that goes with it:

- the plugin sets the executable bit on exactly the files it runs, and on nothing else;
- a plugin that did not declare `executes` sets the executable bit on no file in its directory;
- core tests at boot that execution is possible where the directory lives
  (`req-tap-plugin-datadir-mount-gate`), and the report lists the executable files it finds
  (`req-tap-plugin-datadir-report`), so an executable file in a directory that did not declare is
  visible. Core reports it and does not change it.

`data_directory` joins the manifest's allowed top-level keys, and unknown keys inside the table are
rejected, consistent with `req-tap-plugin-manifest-v0-validation`. Because unknown top-level keys are
rejected, a plugin that declares the table cannot load on a core that predates it; such a plugin
raises its `requires_tap` floor to the first core release that carries this specification.

One directory per plugin. A plugin that wants to separate cache from state inside its directory does
so with its own subdirectories and declares `"state"`.

**The consistent copy.** Added for the full backup (owner rulings Q327c, 2026-12-27, and Q398a–c, 2026-12-28;
[`req-tap-backup-plugin-data`](../../specs/spec-tap-backup.md#plugin-data)). A `state` directory can
hold a SQLite database the plugin writes in place, and a plain copy of one being written can mix old
and new pages. A backup taken while the instance serves therefore takes a `state` directory only when
the plugin declares how:

```toml
[data_directory]
purpose = "Local copies of public vulnerability datasets."
durability = "state"
max_bytes = 12884901888

[data_directory.consistent_copy]
method = "sqlite"
files = ["stores/*.sqlite"]
```

- The declaration is data. TAP runs its own copier, here SQLite's online backup API on a read-only
  connection, and never imports or runs plugin code.
- Each file a pattern matches is copied by the method. Its `-wal`, `-shm` and `-journal` companions
  are not copied beside it: the consistent copy already holds what they hold.
- Every other file in the directory is copied as a plain file while the instance serves, and the backup
  manifest says so (owner ruling Q398b). A plugin keeps such a file consistent by replacing it
  whole (write, then rename), which a plain copy then sees either before or after.
- A `state` directory with no declaration is taken only with the services stopped, or the operator
  leaves plugin data out of a live backup.
- Core records the declaration in the description file as `consistent_copy`. The description file
  stays at `format_version` 1 with the field optional (owner ruling Q398c), so a directory that
  declares none keeps the file it has.
- A plugin that declares it cannot load on a core that predates the key (unknown keys in the table are
  refused), so it raises its `requires_tap` floor to the first release that carries it. The fleet
  change is tracked on the plugin housekeeping epic.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-manifest-1 | Optional Table | Implemented | A manifest with no `[data_directory]` table parses, and the parsed manifest records that no directory is declared. | |
| req-tap-plugin-datadir-manifest-2 | Required Keys | Implemented | A table missing `purpose`, `durability` or `max_bytes` fails the manifest load with an error naming the missing key. | |
| req-tap-plugin-datadir-manifest-3 | Durability Is One Of Two | Implemented | Any `durability` other than `"cache"` or `"state"` fails the load. | |
| req-tap-plugin-datadir-manifest-4 | Size Is A Positive Integer | Implemented | A `max_bytes` that is zero, negative, a float, a string or a boolean fails the load. | TOML booleans are not integers. |
| req-tap-plugin-datadir-manifest-5 | Unknown Keys Rejected | Implemented | An unrecognised key inside the table fails the load and the error names it. | |
| req-tap-plugin-datadir-manifest-7 | Executes Is A Boolean | Implemented | `executes` absent parses as false; any value other than a TOML boolean fails the load. | |
| req-tap-plugin-datadir-manifest-6 | Validator Reports It | Implemented | `validate_plugin` reports the declared directory (durability, purpose, declared size) in its output, and reports a plugin whose code calls the accessor without declaring the table. | The second half is a static check and may be best-effort; say so in the report. |

### Provisioning
----
RID: `req-tap-plugin-datadir-provision`

Status: `Implemented`

Core, not the plugin, creates a declared directory.

- **Where.** `<root>/<slug>/`, where the root is the volume root or the ephemeral root as the mount gate decided. A slug matches `[a-z0-9_]+` (`tap.plugin_identity.SLUG_ALPHABET_PATTERN`),
  so it contains no path separator, no dot and no upper case, and is safe as a single directory name
  on a case-insensitive filesystem. Core validates the slug with `valid_slug` before joining it to
  the root and does not rely on the manifest loader having done so.
- **When.** During boot, after the mount gate passes, for every installed plugin that declares a
  directory. Provisioning is idempotent: an existing directory with the right owner is left as it
  is, except that a mode other than `0700` is reset to `0700` and the reset logged (ruled
  2026-11-17, in answer to the AI review on PR# 1224 - tap: a loose mode would expose the plugin's
  data, and refusing boot over it would stop the instance for one `chmod`).
- **Mode.** Created `0700` and then explicitly set to `0700`, because the process umask applies to
  creation.
- **What core refuses.** If `<root>/<slug>` exists and is a symbolic link, or is not a directory, or
  is not owned by the runtime user, provisioning fails for that plugin with an error naming the path
  and the fact found. Core does not follow the link, replace the file or change ownership.
- **Description file.** Core writes `.tap-plugin-dir.json` in the directory: the slug, the declared
  durability and purpose, the declared maximum size, the plugin version that first caused the
  directory to be created, the creation time, whether the plugin declared `executes`, the declared consistent copy when there is one, whether the directory is on the volume or ephemeral, and a format version. It is rewritten when the
  declaration changes and is otherwise left alone. It ships with a JSON Schema and is validated
  against it when read. Its purpose is that a directory found on a volume, with no instance running,
  says what it is.
- **Cache tag.** For a directory declared `"cache"`, core writes a `CACHEDIR.TAG` file with the
  standard signature line, and rewrites it if it is missing. For a directory declared `"state"`, core
  removes a `CACHEDIR.TAG` it finds at the top level, so a directory that changed from cache to state
  is not silently skipped by backup tools.
- **Reserved names.** Inside a plugin directory, names beginning `.tap-` and the name `CACHEDIR.TAG`
  belong to core. A plugin does not create, modify or delete them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-provision-1 | Created Private | Implemented | After boot, each declared directory exists, is a real directory, is owned by the runtime user and has mode `0700`. | |
| req-tap-plugin-datadir-provision-2 | Idempotent | Implemented | A second boot changes no byte and no timestamp inside an existing, correctly owned directory other than core's own files when the declaration changed. | |
| req-tap-plugin-datadir-provision-8 | Loose Mode Reset | Implemented | An existing, correctly owned directory with mode `0777` has mode `0700` after boot, its contents are unchanged, and one log record names the directory and the old mode. | Ruled 2026-11-17 in answer to the AI review on PR# 1224 - tap. |
| req-tap-plugin-datadir-provision-3 | Symlink Refused | Implemented | When `<root>/<slug>` is a symbolic link, provisioning fails, names the path, and creates or changes nothing at the link's target. | |
| req-tap-plugin-datadir-provision-4 | Wrong Owner Refused | Implemented | When the directory exists under a different owner, provisioning fails and performs no `chown`. | |
| req-tap-plugin-datadir-provision-5 | Description File Valid | Implemented | Every provisioned directory holds a `.tap-plugin-dir.json` that validates against its published schema and agrees with the manifest. | |
| req-tap-plugin-datadir-provision-6 | Cache Tag Follows Durability | Implemented | A `"cache"` directory holds a `CACHEDIR.TAG` whose first 43 octets are the standard signature; a `"state"` directory holds none at its top level after boot. | |
| req-tap-plugin-datadir-provision-7 | Undeclared Gets Nothing | Implemented | No directory is created for an installed plugin that declares no table. | |

### Mount Gate
----
RID: `req-tap-plugin-datadir-mount-gate`

Status: `Implemented`

The failure this gate exists to prevent: an operator believes plugin data is on a volume, the volume
is not actually mounted, the path exists anyway inside the container's writable layer, the plugin
writes there happily, and everything is lost when the container is recreated. Docker does nothing to
signal this case.

**The rule** (ruled 2026-11-16). During boot, core reads every installed plugin's declaration and
compares what the plugins need with what the instance provides:

|  | No plugin declares a directory | A plugin declares `"cache"` | A plugin declares `"state"` |
| --- | --- | --- | --- |
| **Volume not enabled** | Boots. | Boots. The directory is under the ephemeral root and is reported as ephemeral. | Boot aborts, naming the plugin. |
| **Volume enabled and usable** | Boots. | Boots. The directory is on the volume. | Boots. The directory is on the volume. |
| **Volume enabled but not usable** | Boot aborts. | Boot aborts. | Boot aborts. |

Three things follow.

- **State needs the volume.** A plugin that declared `"state"` has said its data cannot be rebuilt.
  Placing it where it will be thrown away would break that, so boot refuses.
- **A cache does not force a volume.** An operator who enables no volume still gets a working
  instance, with caches that are refilled after a recreate. That is how plugins with their own home
  directories behave today, made explicit and visible.
- **A configured volume is never optional.** If the setting is set, the volume must be usable,
  whoever is installed. An operator who configured a volume and did not get one must hear about it.

An abort is a standup abort (`req-boot-abort-signal`) in the `boot` domain, with a reason naming the
root, the check that failed and, where one caused it, the plugin.

**No silent fallback.** A `"cache"` directory goes to the ephemeral root only when the volume is not
enabled. It never goes there because an enabled volume failed its test.

**What "usable" means.** One function decides it, and boot, the health probe and the report all call
that function:

1. The root path exists and is a directory, not a symbolic link.
2. The root is on a different device from the container's root filesystem: `st_dev` of the root
   differs from `st_dev` of `/`. A directory that merely exists inside the image fails this.
3. A real write succeeds: create a file under a core-reserved name in the root, write, `fsync`,
   rename, remove. A permission check alone is not accepted as evidence.

`os.path.ismount` is not used as the test. Python documents that it cannot reliably detect a bind
mount on the same filesystem, and the device comparison in step 2 answers the question that matters
here, which is whether the data would land in the container's own disk.

**Running programs from a directory.** For each plugin that declares `executes = true`
(`req-tap-plugin-datadir-manifest`), boot also proves that the place its directory lives allows
execution: it writes a small script under a core-reserved name, marks it executable, runs it, and
removes it. A volume mounted so that nothing on it can run fails this, and boot aborts naming the
plugin, in place of the plugin failing in the middle of its work.

**Why boot and not process start.** Refusing at `django.setup()` would crash-loop the instance and
take away `manage.py`, the health command and a shell, which are the tools an operator needs to
diagnose the problem. That is the lesson recorded for secrets loading
(`req-tap-cares-secrets-resilient-load`). So the gate is a boot step, and the accessor independently
refuses at the moment a plugin asks (`req-tap-plugin-datadir-accessor`), which covers a process that
was started without running boot.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-mount-gate-1 | State Without A Volume Aborts | Implemented | With the setting unset and an installed plugin declaring `"state"`, boot exits non-zero after one `ABORT` record whose reason names that plugin. | |
| req-tap-plugin-datadir-mount-gate-2 | Cache Without A Volume Boots Ephemeral | Implemented | With the setting unset and an installed plugin declaring `"cache"`, boot succeeds, the plugin's directory is under the ephemeral root, and the report marks it ephemeral. | |
| req-tap-plugin-datadir-mount-gate-3 | Unmounted Configured Root Aborts | Implemented | With the setting naming a path on the same device as `/`, boot aborts and the reason says the root is not a mounted volume, whether or not any plugin declares a directory. | The case the gate exists for. |
| req-tap-plugin-datadir-mount-gate-4 | Unwritable Configured Root Aborts | Implemented | With the setting naming a mounted root whose write probe fails, boot aborts and the reason carries the operating-system error. | |
| req-tap-plugin-datadir-mount-gate-5 | Nothing Needed, Nothing Required | Implemented | With the setting unset and no installed plugin declaring a directory, boot succeeds. | |
| req-tap-plugin-datadir-mount-gate-6 | One Decision Function | Implemented | Boot, the health probe and the report obtain the verdict from the same function; no second implementation of the test exists. | |
| req-tap-plugin-datadir-mount-gate-7 | No Fallback From A Failed Volume | Implemented | With the setting set and the volume unusable, no directory is provisioned under the ephemeral root. | |
| req-tap-plugin-datadir-mount-gate-8 | Execution Proven At Boot | Implemented | With a plugin declaring `executes = true` and its directory on a volume mounted to forbid execution, boot aborts naming the plugin; with execution allowed, the probe file is gone after boot. | |

### The Accessor
----
RID: `req-tap-plugin-datadir-accessor`

Status: `Implemented`

A plugin learns its directory by calling one function, `tap_plugins.data_dir(slug)`, which returns a
`pathlib.Path`.

- It returns the canonical real path of `<root>/<slug>`. Handing out one canonical spelling matters
  for SQLite, which treats two different path names to one database as two databases.
- It returns the directory wherever the mount gate placed it, on the volume or under the ephemeral
  root. A plugin does not need to know which; `tap_plugins.data_dir_is_ephemeral(slug)` tells one that
  wants to.
- It raises `PluginDataDirectoryError` when the slug is not a valid slug, when no installed plugin
  with that slug declares a directory, when a configured volume fails its test, or when the directory has not been
  provisioned. The message says which.
- It does not create anything. Provisioning is boot's job, so that a missing directory is noticed.
- It is cheap: the mount verdict is computed once per process and reused, and the write probe is
  not repeated on every call.

**Plugins ask; they do not derive.** A plugin does not read `TAP_PLUGIN_DATA_ROOT`, does not build
the path from the setting, and does not keep its own environment variable for the location. This is
stated as the practice every plugin follows. It is not enforced by a guard in this release.

For tests, the root is an ordinary setting and is overridden with a temporary directory in the usual
way; the device comparison in the mount test is the one seam a test replaces.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-accessor-1 | Returns The Canonical Path | Implemented | For a declaring, provisioned plugin the accessor returns the real path of `<root>/<slug>`, and two calls return equal values. | |
| req-tap-plugin-datadir-accessor-2 | Undeclared Refused | Implemented | For an installed plugin with no table, and for a slug that is not installed, the accessor raises and creates nothing. | |
| req-tap-plugin-datadir-accessor-3 | Invalid Slug Refused | Implemented | A slug containing a path separator, a dot, upper case or an empty string raises before any filesystem call. | |
| req-tap-plugin-datadir-accessor-4 | Unusable Root Refused | Implemented | When the mount test fails, the accessor raises with the same reason the mount gate would give, and returns no path. | Covers a process started without boot. |
| req-tap-plugin-datadir-accessor-5 | Never Creates | Implemented | The accessor performs no `mkdir`; an unprovisioned directory is an error. | |

### Sharing Between Plugins
----
RID: `req-tap-plugin-datadir-sharing`

Status: `Implemented`

Every plugin's directory sits under the same root, so one plugin can reach another's files. That is
accepted (ruled 2026-11-16): the trust boundary is the instance, not the plugin, and no guard in this
release prevents a read or a write across plugin directories.

The practice plugins follow is the one TAP already requires of plugin-to-plugin reuse
(`req-tap-test-hermetic-plugins`): a plugin that wants another plugin's data calls an interface that
plugin publishes, such as a read function, and does not open its files. The owning plugin is the only
writer of its directory. Every lock and staged swap a plugin builds assumes that.

This requirement is doctrine. It is here so that a later decision to enforce it has a named place to
land, and so that a reviewer who sees one plugin opening another's files knows it is against stated
practice and not merely unusual.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-sharing-1 | Practice Is Stated To Authors | Implemented | The plugin-authoring guidance that covers data directories states both halves: go through the owner's interface, and only the owner writes. | Carried by the plugin-building skills when this is built. |

### Lifecycle And Purge
----
RID: `req-tap-plugin-datadir-lifecycle`

Status: `Implemented`

Nothing in a plugin data directory is ever deleted by core on its own initiative. Not on boot, not on
plugin removal, not when a directory is over its declared size, and not for a cache. There is one
named exception inside a plugin's directory: an orphaned stage in core's reserved `.tap-staging/`
(`req-tap-plugin-datadir-staging`, owner ruling PS2, 2026-12-07). Run scratch is not in a plugin's
directory at all; it is core's own tree, `.tap-runs`, and core removes it with the run
(`req-tap-plugin-datadir-scratch`).

- **Orphans.** A directory under the volume root is an orphan when no installed plugin with that slug
  declares a directory. This covers a removed plugin, a plugin whose slug changed (a new slug is a
  new directory; the old one stays), and a plugin that dropped its declaration. Orphans are listed
  in the report and by a management command. They are not touched.
- **Strays.** Anything directly under the root that is not a directory named by a valid slug, and
  not a core-reserved name, is reported as a stray and not touched.
- **Purge.** `manage.py plugin_data purge <slug>` deletes one plugin's directory. It is the only
  path by which core deletes anything a plugin keeps; core's own automatic removals are confined to
  its reserved trees, a run's `.tap-runs/` scratch (`req-tap-plugin-datadir-scratch`) and orphaned
  `.tap-staging/` stages (`req-tap-plugin-datadir-staging`). It:
  - refuses while the directory is in use (see the in-use lock below), and says so;
  - prints what it will delete (path, durability, measured size, entry count) and requires a
    confirming flag; a `"state"` directory, and any orphan whose description file is missing or says
    `"state"`, requires a second, differently named flag;
  - refuses when `<root>/<slug>` is a symbolic link, and never follows a symbolic link while walking;
  - stays on the root's device and inside the real path of the root;
  - is recorded in the log with who ran it, the slug, and what was removed;
  - when it fails after deletion has begun (a mount point inside, a filesystem error), says how much
    it removed before stopping and that the rest remains, logs that like a completed purge, and
    never reports that nothing was deleted (raised by the AI review on PR# 1224 - tap).
- **Listing.** `manage.py plugin_data list` prints every directory under the root with its owner
  status (declared, orphan, stray) and the same facts the report carries.

**The in-use lock** (ruled 2026-11-16). A confirming flag shows the operator meant it. It does not
make it safe to delete a database another process has open, and that loss is silent. So purge is
refused while any TAP process is using the directory. The mechanism is the ordinary one, a shared
and exclusive `flock` on a lock file, and nothing about it is particular to TAP.

- **The lock file.** One per plugin directory, at `<root>/.tap-locks/<slug>.lock`, under whichever
  root holds the directory. It is beside the directory and not in it, so purge does not delete what
  it is holding. Core creates it on first need and never deletes it, purge included: a lock file
  that is unlinked can be locked twice. `.tap-locks` is a core-reserved name under the root. The
  file is empty and records no process id.
- **Users hold it shared.** A process that loads a plugin with a declared directory takes the
  plugin's lock shared before it provisions or touches the directory, and keeps the descriptor open
  for as long as it lives. Any number of processes hold it together. Workers forked from a process
  that holds it share its lock, which stays held until the last of them exits. The kernel drops the
  lock when a process ends, however it ends, so no lock is ever left behind.
- **Purge takes it exclusive, without waiting.** If any other process holds the lock, purge
  refuses, deletes nothing and exits non-zero. The command's own process loaded the plugin like any
  other, so it converts the lock it already holds on that descriptor to exclusive; it does not open
  the file a second time, which would make it refuse itself. It holds the lock until the deletion
  is finished.
- **A process that starts during a purge waits** for the shared lock and then provisions a fresh,
  empty directory. It never sees a half-deleted one.
- **`flock`, and only `flock`.** Every participant uses `fcntl.flock` from the standard library.
  POSIX record locks (`fcntl.lockf`) are not used: a process loses them when it closes any
  descriptor on the file, a forked child does not inherit them, and on Linux they do not exclude
  `flock` locks. The descriptor is not passed to programs a plugin runs.
- **What the lock does and does not show.** It shows that no cooperating TAP process is running
  with the plugin loaded. It is advisory: a program a plugin started and left running holds no
  lock. It is dependable on a local filesystem shared by containers on one machine, which is the
  only arrangement this specification supports (`req-tap-plugin-datadir-root`).

To purge the directory of an installed plugin, then, an operator stops the services that load it. An
orphan's directory has no holder and purges without that step.

A plugin clears its own cache whenever it likes; that is the plugin's business inside its own
directory and is not a core operation.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-lifecycle-1 | No Automatic Deletion | Implemented | No boot step, load step, health probe or report deletes or truncates anything under the root except core's own reserved files in a declared directory. | |
| req-tap-plugin-datadir-lifecycle-2 | Removed Plugin Leaves Its Directory | Implemented | After a plugin is removed from the install set and the instance rebooted, its directory and contents are byte-identical and it is listed as an orphan. | |
| req-tap-plugin-datadir-lifecycle-3 | Purge Needs Confirmation | Implemented | `purge` without the confirming flag deletes nothing and exits non-zero; purging a `"state"` directory with only the first flag deletes nothing. | |
| req-tap-plugin-datadir-lifecycle-4 | Purge Stays Inside | Implemented | With a symbolic link inside the directory pointing at a file outside the root, purge removes the link and leaves the outside file untouched; with `<root>/<slug>` itself a link, purge refuses. | |
| req-tap-plugin-datadir-lifecycle-6 | Purge Refused While In Use | Implemented | With a second process running that has the plugin loaded, `purge` with every confirming flag deletes nothing, exits non-zero and names the directory as in use. | Across processes, and across two containers sharing the volume: that locks hold between containers is expected of one kernel and was not found stated in a primary source, so the test is the proof. Built and proven across processes in one container (`test_plugin_data_lock.py`); the two-container case is not yet tested. |
| req-tap-plugin-datadir-lifecycle-7 | Purge Proceeds When Unused | Implemented | With no other process holding the lock, `purge` of an installed plugin's directory and of an orphan's directory each succeed, and the command does not refuse on account of its own process. | |
| req-tap-plugin-datadir-lifecycle-8 | A Killed Holder Leaves No Lock | Implemented | After the only other holder is killed with `SIGKILL`, `purge` proceeds without any cleanup step. | |
| req-tap-plugin-datadir-lifecycle-9 | Forked Workers Keep It Held | Implemented | With the lock taken before a fork and the parent then exited, `purge` is still refused while a child lives. | |
| req-tap-plugin-datadir-lifecycle-10 | A Start During Purge Waits | Implemented | A process that begins loading the plugin while a purge holds the lock does not touch the directory until the purge finishes, and then finds a newly provisioned empty one. | |
| req-tap-plugin-datadir-lifecycle-11 | Lock File Outlives Purge | Implemented | After a purge the lock file exists at the same path with the same inode, and is listed neither as a stray nor as an orphan. | |
| req-tap-plugin-datadir-lifecycle-12 | Only flock | Implemented | The lock module calls `fcntl.flock` and no code under the data-directory package calls `fcntl.lockf` or the POSIX record-lock commands. | Guard-pinned. |
| req-tap-plugin-datadir-lifecycle-13 | A Partial Purge Says So | Implemented | With a filesystem error raised after the first entry is removed, `purge` exits non-zero saying how many entries and bytes were removed and that the rest remains, logs one record with that outcome, and never says nothing was deleted; with the error raised before any entry is removed, it says nothing was deleted. | Raised by the AI review on PR# 1224 - tap. |
| req-tap-plugin-datadir-lifecycle-5 | Purge Is Logged | Implemented | A completed purge writes one log record naming the actor, the slug, the durability and the byte and entry counts removed. | |

### Reported Facts
----
RID: `req-tap-plugin-datadir-report`

Status: `Implemented`

The plugin report (`tap_plugins.report.build_report`, the one source for "what plugins is this
instance running") carries the data-directory facts, so the command-line surface and the human plugin
status surface show the same thing without either walking the filesystem itself.

Per plugin:

- whether a directory is declared, and the declaration (purpose, durability, declared maximum size);
- the path, whether it exists, and whether its owner and mode are as provisioned;
- whether it is on the volume or ephemeral, and whether the plugin declared `executes`;
- the executable files found in it, by relative path, capped like the listing;
- measured size in allocated bytes, entry count, the time the measurement was taken and how long it
  took, or the reason no measurement is available;
- a bounded listing of the directory's top level: for each entry its name, kind (file, directory,
  link, other), size and modification time, capped at a fixed number of entries with a flag saying
  the listing was cut.

Once, for the instance: whether the volume is enabled; when it is, the configured path, the verdict with its reason, the filesystem type, free
bytes and free inodes on the volume, and the lists of orphans and strays.

**Measuring.** Size is measured by walking the directory without following symbolic links and
without leaving the root's device, summing allocated blocks (so a sparse file counts what it
occupies) and counting a hard-linked file once. A walk over a directory with hundreds of thousands
of entries is not instant, so the walk has a time budget; a walk that runs out reports what it
counted and says the figure is partial. The figure is always published with the time it was taken.
The report never blocks a page on an unbounded walk.

The published report schema gains these fields and its schema version is raised in the same change.
The human surface that shows them is owned by the plugin that owns the plugin status page and is
changed there; this specification defines the facts, not the page.

Reading the report requires the capability it already requires. No new capability is introduced.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-report-1 | Declaration In The Report | Implemented | For a declaring plugin the report carries its purpose, durability and declared maximum size exactly as the manifest states them; for a non-declaring plugin it says no directory is declared. | |
| req-tap-plugin-datadir-report-2 | Measured With A Timestamp | Implemented | Every measured size in the report is accompanied by the time it was measured and whether the walk completed. | |
| req-tap-plugin-datadir-report-3 | Links Not Followed | Implemented | A symbolic link inside a plugin directory pointing at a large file outside it adds the link's own size, not the target's, to the measurement. | |
| req-tap-plugin-datadir-report-4 | Bounded Listing | Implemented | A directory with more top-level entries than the cap yields exactly the cap and a flag saying the listing was cut. | |
| req-tap-plugin-datadir-report-5 | Orphans And Strays Listed | Implemented | A directory under the root with no declaring plugin appears as an orphan, and a top-level file under the root appears as a stray. | |
| req-tap-plugin-datadir-report-6 | Schema Carries It | Implemented | A report containing these fields validates against the published plugin report schema, and the schema version is higher than before this change. | |
| req-tap-plugin-datadir-report-8 | Ephemeral Is Said | Implemented | A directory under the ephemeral root is marked ephemeral in the report, and the report says the volume is not enabled. | |
| req-tap-plugin-datadir-report-9 | Undeclared Executables Shown | Implemented | An executable file in a directory whose plugin did not declare `executes` appears in that plugin's executable list. | Reported, not changed. |
| req-tap-plugin-datadir-report-7 | Budget Respected | Implemented | A walk given a budget it cannot meet returns within a small multiple of that budget with a partial figure marked as partial. | |

### Health Probe
----
RID: `req-tap-plugin-datadir-health`

Status: `Implemented`

`tap_plugins` registers one health probe for plugin data, alongside its existing probe.

- With no declaring plugin installed it reports healthy and says there is nothing to check.
- With the volume not enabled and only `"cache"` directories declared, it reports healthy and says
  those directories are ephemeral.
- With a declaring plugin installed it reports unhealthy when a configured volume fails its test, or
  a `"state"` directory has no volume, naming the reason, and unhealthy when any declared directory is missing, is a symbolic link, has the wrong
  owner, or fails a write probe, naming each directory and the fact found.
- Orphans and strays do not make the probe unhealthy. They are reported in the probe's context so an
  operator sees them.
- A directory larger than its declared maximum does not change the verdict in this release
  (`req-tap-plugin-datadir-size-use`).

The probe touches the filesystem and not the database, so it tells the truth when the database is
unreachable. It does not walk directories to measure them.

Adding the probe and the boot gate adds validation surfaces, so the implementing change adds their
rows to the Validation Map (`req-dev-validation-map`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-health-1 | Healthy When Unused | Implemented | With no declaring plugin and the volume not enabled the probe is healthy. | |
| req-tap-plugin-datadir-health-5 | Ephemeral Caches Are Healthy | Implemented | With the volume not enabled and one plugin declaring `"cache"`, the probe is healthy and its context lists that directory as ephemeral. | |
| req-tap-plugin-datadir-health-2 | Unmounted Is Unhealthy | Implemented | With a declaring plugin and a failing mount test the probe is unhealthy and its detail carries the mount test's reason. | |
| req-tap-plugin-datadir-health-3 | Each Bad Directory Named | Implemented | A missing, linked, wrongly owned or unwritable declared directory makes the probe unhealthy and appears by slug in its context. | |
| req-tap-plugin-datadir-health-4 | Orphans Do Not Fail It | Implemented | An orphan directory leaves the verdict healthy and appears in the context. | |

### Facts A Backup Will Need
----
RID: `req-tap-plugin-datadir-backup-facts`

Status: `Implemented`

Building backup and restore for plugin data is not part of this specification (ruled 2026-11-16:
"we're not building backups just yet, right now we're just including the data we'll need"). What this
specification does is make sure the facts a backup will need exist from the first release, because
adding them later is the regret other systems report:

- every directory's durability is declared, recorded in its description file and in the report;
- every cache directory carries the standard cache tag, which existing archive tools already honour;
- the report names the root, so a backup can find every directory without knowing any plugin.

Two things a future backup has to settle, written down so they are not rediscovered:

- A `"state"` directory may hold a live SQLite database, and a plain file copy of one being written
  can mix old and new content. A backup must either take the directory while its plugin is idle or
  ask the plugin for a consistent copy.
- `specs/spec-tap-backup.md` requires every component to appear in the backup manifest and defaults
  new components to included. Plugin data will need its own component there, with cache directories
  recorded as deliberately omitted.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-backup-facts-1 | Durability Is Recoverable From Disk | Implemented | With no instance running, the durability of every provisioned directory can be read from its description file alone. | |

### Using The Declared Size
----
RID: `req-tap-plugin-datadir-size-use`

Status: `Backlog`

`max_bytes` is declared now and used later (ruled 2026-11-16). When it is taken up, the questions to
settle are these.

- **What it is compared against.** The measured, allocated size from the report's walk, which is
  always slightly out of date.
- **What happens when it is exceeded.** The surveyed systems never refuse the write. They warn, mark
  the tenant unhealthy, or clear caches. Core cannot refuse the write in any case: plugins write with
  ordinary file calls and the web container runs unprivileged, so every kernel mechanism that could
  enforce a per-directory limit (a project quota on XFS or ext4, a separate sized volume) needs root
  or a mount option chosen on the host.
- **Hard enforcement as an operator choice.** systemd's model is the one to follow: where the host
  filesystem supports project quotas the declared size becomes a real limit, and where it does not
  the limit is reported as not enforced. Core must report which is true and never claim enforcement
  it does not have.

### Free-Space Floor
----
RID: `req-tap-plugin-datadir-free-floor`

Status: `Backlog`

In every system surveyed, what actually prevents a full disk is one floor on free space for the whole
volume, not a cap per tenant. The idea, parked 2026-11-16: core keeps a configured floor for the
plugin data volume and offers plugins a check for "is there room for N bytes" before a large
download. It is a hint, because another writer can take the space a moment later, so a plugin must
still handle a full disk cleanly and must treat "disk full" and "quota exceeded" the same way.

### Shared Helpers
----
RID: `req-tap-plugin-datadir-helpers`

Status: `Backlog`

Plugins that hold datasets tend to write the same three things: publish a new copy by staging it
beside the live one and switching atomically, hold a single-writer lock for the duration of a
refresh, and record how old a dataset is. Core could offer these once. Deferred until this
specification is built and a second plugin needs them; at that point the helpers are lifted from a
working plugin, not designed in the abstract.

The first of the three is now built (`req-tap-plugin-datadir-staging`): grype and vuln-mosaic both
stage a build beside the live one, and a refresh killed mid-way left its stage for good, because both
prunes skip dot-named entries (survey of 2026-12-07). The single-writer lock and the dataset age stay
here.

### Run Scratch
----
RID: `req-tap-plugin-datadir-scratch`

Status: `Implemented`

Owner ruling PS1, 2026-12-07 (unified-systems-com/tap#1728). A run's files that live only while the run
runs belong to core, not to the plugin, and need no declaration.

- **The call.** Every run context (collector, emitter, action) offers `ctx.scratch_dir()`. Core creates
  `<scratch root>/<slug>/<run id>/` on the first call, mode `0700`, and returns the same path on every
  later one. `<slug>` is the plugin that owns the component; `<run id>` is the run's job id.
- **The scratch root.** `<TAP_PLUGIN_DATA_ROOT>/.tap-runs` when the plugin data volume is enabled and
  usable; `.tap-runs` under the ephemeral root when it is not enabled. Scratch is disposable by
  definition, so it needs no volume; the report and the health probe say which root it is on. An
  enabled volume that fails its test refuses the call: scratch never falls back to the ephemeral root
  because the operator's volume is broken, as a cache never does. `.tap-runs` begins with core's
  reserved prefix, so it is never listed as an orphan or a stray.
- **Outside a run.** A context with no run behind it raises `ScratchUnavailable`. There is no fallback
  to the system temporary directory (explicit over silent defaults).
- **Removal.** Core removes a run's directory once the run's terminal status is committed: at its own
  close, whatever the status, and when the mop-up abandons it. A sweep is the backstop for a process
  that died: at boot, after the auth phase, and with every full mop-up (the scheduler's tick, the
  existing cadence, not a new one), it removes every run directory whose run is not running. It reads
  which runs are running after listing the directories, so a running run's directory is never
  removed, and a run that starts in between has no directory yet. An entry whose name is not a run id
  is left and logged: core removes only what it created.
- **Not an effect.** Scratch is not recorded on a run's effects, has no abort clean-up, and is not part
  of a plugin's declared directory, its size or its `max_bytes`.
- **Reported.** The plugin report carries, per plugin, the scratch location, the run directories present
  and their measured size (`req-tap-plugin-datadir-report`'s bounded walk); the health probe's context
  names the scratch root.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-scratch-1 | No Declaration Needed | Implemented | A run of a component whose plugin declares no `[data_directory]` gets `ctx.scratch_dir()` at `<scratch root>/<slug>/<run id>/`, a real directory with mode `0700`; a second call returns the same path. | |
| req-tap-plugin-datadir-scratch-2 | Outside A Run Refused | Implemented | A context with no run behind it raises `ScratchUnavailable` and creates nothing. | |
| req-tap-plugin-datadir-scratch-3 | Removed At Close | Implemented | Once a run's close commits, whatever its status, its scratch directory is gone. | |
| req-tap-plugin-datadir-scratch-4 | Removed At Abandon | Implemented | A run whose process died mid-way leaves its directory; when the mop-up abandons the run, the directory is gone. | |
| req-tap-plugin-datadir-scratch-5 | Live Runs Spared | Implemented | With two runs of one plugin running, closing one removes only its own directory; the sweep removes a directory whose run is terminal or does not exist and leaves a running run's directory untouched. | |
| req-tap-plugin-datadir-scratch-6 | Ephemeral Without A Volume | Implemented | With the setting unset, scratch is under the ephemeral root's `.tap-runs` and the report says `ephemeral`; with an enabled volume that fails its test, `scratch_dir()` raises. | |
| req-tap-plugin-datadir-scratch-8 | A Real Collection Run | Implemented | A collector run started through `run_collection` gets its scratch at `.tap-runs/<scope>/<collection job id>/`, mode `0700`, with every `scratch_env()` directory inside it. A sweep during the run spares it, and the run's close removes it. | tap#1859: every earlier scratch test ran on the action kit. `tap_cares/tests/test_run_scratch.py`. |
| req-tap-plugin-datadir-scratch-9 | Ended While Being Made | Implemented | `scratch_dir()` reads the run's status again after the directory exists. If the run ended in between, it removes what it made and raises `ScratchUnavailable`. `scratch_env()` never recreates a run directory that is gone. | tap#1859. |
| req-tap-plugin-datadir-scratch-10 | Never Across A Mount | Implemented | Core's automatic removal (a run's close, an abandon, a stage's exit and the sweeps) never enters a directory on another device beneath the tree. The tree is left, with a log record naming it. | tap#1859: the purge walker's device check, reused. |
| req-tap-plugin-datadir-scratch-7 | Reported, Not A Stray | Implemented | The plugin report's `scratch` object validates against the report schema and counts the run directories present; `.tap-runs` is never listed as an orphan or a stray. | |

The sweep's report carries any refusal. When a run type cannot be read, the scratch sweep removes no scratch, staging is swept as before, and the refusal names the type and the exception's class only, never the exception's text, which can quote row values. The refusal is a `warnings` entry on the sweep's report: boot prints it, and the scheduler's tick logs it at WARNING (`[5c24]`). It is never only a log line. Pinned by `tap_cares/tests/test_run_type_owner_guard.py`.

### The Scratch Environment
----
RID: `req-tap-plugin-datadir-scratch-env`

Status: `Implemented`

Owner ruling PS3, 2026-12-07. A tool a run starts (`zizmor`, `gh`, the grype CLI) and a library a run
calls (sigstore's TUF cache) keep a home directory and caches of their own. Left alone they land in
the container's writable layer, are lost on recreate and are never cleaned. `ctx.scratch_env()` returns
`HOME`, `TMPDIR`, `XDG_CACHE_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME`, each a directory inside the
run's scratch, created `0700`; a plugin passes them to its child process, or points its library at
them. They go with the run.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-scratch-env-1 | Inside The Run | Implemented | Every variable `scratch_env()` returns names an existing directory inside the run's scratch directory, and the five names are exactly `HOME`, `TMPDIR`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`. | |

### Staging
----
RID: `req-tap-plugin-datadir-staging`

Status: `Implemented`

Owner ruling PS2, 2026-12-07. `tap_plugins.data_dir_stage(slug)` is a `with` block that yields a fresh
`<data dir>/.tap-staging/<id>/`. The plugin builds a new copy there and publishes it with `os.replace`
onto its live path inside the block; whatever is left is removed when the block exits, normally or by
an exception.

**Which stages are orphans.** The plugin's in-use lock cannot say, because every process that loads
the plugin holds it shared for as long as it lives. Each stage carries its own lock instead: a sibling
`<id>.lock`, held exclusive for the life of the block. The kernel drops it when the holder ends,
however it ends, so the sweep (at boot, in the mount gate, and with every full mop-up) removes a stage
only when it can take that lock itself without waiting: its holder is gone. A stage name is never
reused, so removing its lock file cannot let two holders lock two files of one name. The sweep turns
only a lock whose name is one `data_dir_stage` makes (32 lowercase hex digits) into a path, so no
other file there can point it anywhere else. Its creator publishes the lock before taking it and
makes the stage only after; the sweep never removes a lock that has no stage, so it cannot catch a
creator in that moment. A creator killed in that moment leaves only a zero-byte lock file. Nothing
outside `.tap-staging/` is touched. This and `.tap-runs/` are the only exceptions to "nothing a plugin
keeps is deleted automatically" (`req-tap-plugin-datadir-lifecycle`).

**The block's outcome is its own.** Removing what is left when a block exits never replaces the
block's outcome. A block that published returns normally even if its leftover cannot be removed: the
failure is logged by its class only, and the stage keeps its lock file so the sweep retries. A block
that raised re-raises its own exception (tap#1859).

**Do not fork without exec while holding a stage.** The lock is a `flock` on an open file description.
A forked child that does not exec inherits it, so a stage whose creator died stays locked, and kept,
until that child exits too. That fails safe: nothing live is removed, and the space is reclaimed once
the child is gone. `O_CLOEXEC` releases it in a child that execs.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-staging-1 | Cleaned At Exit | Implemented | After a `data_dir_stage` block exits, normally or by an exception, what the block published with `os.replace` is in place; when removing the stage succeeds the stage is gone, and when unlinking the lock also succeeds the lock is gone. When removing the stage fails, `-4` governs: the lock stays for the sweep. When only the lock's unlink fails, a zero-byte lock with no stage is left; the sweep never takes a lock without a stage, so it stays until purge. | Qualified in the #1861 review (rounds 1 and 2). |
| req-tap-plugin-datadir-staging-2 | Swept Only When Its Holder Is Gone | Implemented | The sweep leaves a stage whose lock is held and removes one whose lock is free, with its lock file. | |
| req-tap-plugin-datadir-staging-3 | Nothing Else Touched | Implemented | The sweep changes nothing in a plugin directory outside `.tap-staging/`, dot-named entries included. | |
| req-tap-plugin-datadir-staging-4 | The Block's Outcome Stands | Implemented | With the leftover's removal failing, a block that published returns normally and its publication stands. A block that raised re-raises its own exception. Each failure is logged by its class only, and the stage keeps its lock. | tap#1859. |

### Scratch Sizing Hint
----
RID: `req-tap-plugin-datadir-scratch-hint`

Status: `Implemented`

Owner ruling PS4, 2026-12-07. A plugin may state the most run scratch one run holds at once, to size the
operator's plugin data volume:

```toml
[scratch]
peak_bytes = 402653184
```

The table is optional and has one key, which is required inside it and must be a positive integer.
Core reports it (`validate_plugin`, and the report's `scratch` object beside what is measured now) and
never enforces it or compares it with anything. No new limit comes with it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-scratch-hint-1 | Optional, Strict | Implemented | A manifest with no `[scratch]` table loads; a table whose `peak_bytes` is missing, zero, negative, a float, a string or a boolean, or that has any other key, fails the load naming it. | |
| req-tap-plugin-datadir-scratch-hint-2 | Reported, Never Enforced | Implemented | `validate_plugin` reports the stated `peak_bytes`, and the report's `scratch.peak_bytes` carries it; a run holding more scratch than stated is not refused. | |

### Scratch Adoption
----
RID: `req-tap-plugin-datadir-scratch-adoption`

Status: `Implemented`

`validate_plugin` notes, without failing, each non-test file of a plugin that calls `tempfile.mkdtemp`,
`mkstemp`, `TemporaryDirectory`, `NamedTemporaryFile` or `gettempdir` itself: files there are orphaned
when the process is killed. The note names `ctx.scratch_dir()` and `ctx.scratch_env()`. It is a static,
best-effort scan. The fleet moves to run scratch in its own repositories (unified-systems-com/tap#1760).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-scratch-adoption-1 | A Note, Never A Refusal | Implemented | A plugin whose code calls one of the listed functions validates, with an informational note naming the file and the function. | |

### v0 Non-Goals
----
RID: `req-tap-plugin-datadir-nongoals`

Status: `Implemented`

- **No grid representation.** No node or edge for a directory or its contents.
- **No mediation of file I/O.** Core does not see, log or limit individual reads and writes inside a
  plugin directory.
- **No isolation between plugins.** No per-plugin user, no permission barrier, no guard.
- **No automatic cleanup.** No eviction, no expiry, no deletion of orphans. The two named exceptions
  are core's own trees: run scratch (`req-tap-plugin-datadir-scratch`) and orphaned stages in
  `.tap-staging/` (`req-tap-plugin-datadir-staging`).
- **No size enforcement and no free-space floor.** Both are Backlog requirements above.
- **No remote storage.** The root is a local filesystem. An object store cannot back a directory that
  holds a SQLite database.
- **No backup or restore.** Only the facts one will need.
- **No more than one directory per plugin.**
- **No sharing of one plugin data volume between development sessions.**

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-plugin-datadir-nongoals-1 | Non-Goals Are Listed | Implemented | This section names each deliberate omission, and each omission that has a planned home names the Backlog requirement that holds it. | |

## Open Decisions

None. Every choice this specification makes has been ruled on.

Ruled 2026-11-16 and in the requirements above: the volume is optional and is enabled by the setting
being set, with no default path; durability decides whether a plugin needs the volume, with no
separate field; a configured volume that is unusable always aborts boot; a plugin declares `executes`
and marks only the files it runs; the ephemeral root is a fixed core-owned directory under the
runtime user's data directory; `max_bytes` is a required key; this repository's compose files enable
the volume; and the names `TAP_PLUGIN_DATA_ROOT`, `[data_directory]`, `executes`,
`tap_plugins.data_dir` and `manage.py plugin_data`.

Ruled 2026-12-07 (owner rulings PS1-PS4, unified-systems-com/tap#1728 and tap#1760; proposal and
fleet survey in the hard-things handoff `2026-12-07-plugin-storage`): run scratch is core's and needs
no declaration, replacing the 2026-12-05 rule (Q46) that every plugin with a CARES component declare a
directory; staging is core-swept; a library's home caches follow the scratch environment; and an
optional `[scratch] peak_bytes` is reported and never enforced. The ruling's text named the scratch
root `_runs/`; it is `.tap-runs` here, because every name core reserves under a root begins with
`.tap-` (`req-tap-plugin-datadir-lifecycle`) and any other name would be listed as a stray.

## What This Settles Elsewhere

- **Issue# 456 - tap** asked for one declaration surface and one wiring convention for TAP-managed
  storage roots. This specification settles it for the read-write, TAP-owned, plugin-facing case. The
  file store settles it for its own root in its own specification.
- A plugin whose own specification asks core for a platform data directory, or that currently
  resolves a private home directory, moves to the accessor in its own change, in its own repository.
  Its layout inside the directory does not change.

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed | Requirement has been designed but not yet accepted for implementation. |
| Approved for Development | Requirement is accepted and ready to be built. |
| In Development | Requirement is actively being implemented. |
| Implemented | Requirement has been built but not fully verified. |
| Verified | Requirement has been implemented and validated against acceptance criteria. |
| Backlog | Requirement is recorded for later and is not designed in detail. |
| Refactoring | Requirement is being reworked without changing intended behavior. |
| Deprecating | Requirement is being phased out. |
| Deprecated | Requirement is no longer active. |
