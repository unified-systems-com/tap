# TAP Offline Boot

## Philosophy

Some TAP instances come online where there is no internet, and sometimes no local network either.
An instance like that must still finish booting by itself. This spec is about **not relying on
outside systems to get through boot**. It is not about stopping network traffic: a collector or any
other process the record's author configured to use the network may still use whatever network it
has (owner ruling 2026-12-28, Q341a).

TAP mostly gets through an offline boot today, but by accident. Pre-boot installs from the uv cache
first and goes online only on a cache miss (Issue# 1551 - tap). A `wheelhouse` plugin source
installs with `--offline --no-index`. The forge tag check waits out its timeout and logs a WARNING.
Each is a fallback, and none of them is declared. So there is no way to test ahead of time that a
given record will boot with no outside system, and no way to keep that true as plugins change.

This spec adds a declared setting to the boot record, `install.offline`. With it on, the plugin
install path in pre-boot makes no outside call and never fails over to one. If a plugin cannot
already be installed from what is on the host, pre-boot says so, by name, before it installs
anything. A CI lane boots such a record with no network at all, so the claim is tested, not trusted.

The boot record is a prompt, not a mandate (Q341c). The setting rides the normal ladder, so a flag or
the environment can turn it on or off for one launch. Anything else the record configures to reach
out, such as a secret held in a cloud store, a sign-in provider or a collector set to fire, stays
exactly as configured (Q342b, Q342c). Under the flag, pre-boot lists those so the person testing can
see what the boot still relies on. It never refuses them (Q343b).

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Declared | Every boot record says whether its boot may rely on an outside system to install plugins, and no record leaves it to be inferred. |
| 2. | No Bail-Out | With the setting on, the plugin install path in pre-boot never fails a boot for want of an outside system it could have done without, and never reaches for one. |
| 3. | One Verdict First | A record that cannot boot offline is named, with every plugin entry that stops it, before any install runs. |
| 4. | Tested Ahead | The claim is proved in CI by booting a flagged record with no network at all, and a record author can read the offline preflight's verdict on a staging host before the record reaches the constrained environment. |

## Scope

In scope, for this first pass (owner ruling 2026-12-28, Q343a "i) for now"): **pre-boot's plugin
install path**. That covers installing each `install.plugins[]` entry, the forge tag check, and uv's
online retry. The first target, in the owner's words, is that "the plugin system isn't going to bail
out and fail on the boot".

Out of scope for now, and named so a later pass can pick them up: core's own fetches outside
pre-boot. These are the image pull and its build fallback, the spawn script's fetch of main, the
container's `uv sync` of core dependencies, and the `TAP_SECRET_SOURCE_DISTS` provider install. An
offline test environment satisfies them by having the image and the wheel seed present, which the CI
lane ([`req-boot-offline-ci-lane`](#proved-in-ci)) does.

Also out of scope: anything the record itself configures to reach out. Those stay as configured and
are listed, never refused ([`req-boot-offline-warn-configured`](#configured-dependencies-listed)).

"No outside call" means TAP's and uv's own fetches: pre-boot's forge check, and uv resolving,
downloading or cloning anything. A plugin's own build code, such as a hatch build hook, runs as the
plugin wrote it, and uv's `--offline` does not stop it from opening a connection. Pre-boot adds no
in-process tripwire for that (owner ruling 2026-12-28, Q343c). What covers it is narrower:
the preflight names every `editable` or `path` entry that declares hatch build hooks, as a warning
(`req-boot-offline-preflight-7`), and the CI lane ([`req-boot-offline-ci-lane`](#proved-in-ci))
proves the boot completes on a network with no route anywhere, so a hook whose failed connection
fails the boot turns the lane red. A hook that ignores a failed connection and carries on is not
detected by the lane or by pre-boot.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-boot-offline-declared | [Offline Is Declared](#offline-is-declared) | Implemented | `install.offline` is required in every boot record, with no default; it rides the ladder. Breaking minor (Q341b) |
| req-boot-offline-bool-values | [Boolean Settings Refuse Unknown Words](#boolean-settings-refuse-unknown-words) | Implemented | Every boolean boot setting refuses a value that is neither a true nor a false word, from any layer, naming the layer |
| req-boot-offline-recorded | [The Mode Is Recorded](#the-mode-is-recorded) | Implemented | The resolved value and its source reach the boot run record's `variables` (Q347a) |
| req-boot-offline-preflight | [One Verdict Before Any Install](#one-verdict-before-any-install) | Implemented | With the flag on, every plugin entry is checked against the host first; every one that cannot be satisfied is named in one verdict before any install, except a missing build backend the check cannot see, which fails at install, named and never retried online |
| req-boot-offline-no-fetch | [No Outside Call, No Fallback](#no-outside-call-no-fallback) | Implemented | With the flag on, no plugin install contacts a forge or a package index, and a cache miss is fatal and named |
| req-boot-offline-forge-check | [Tag Check Not Attempted](#tag-check-not-attempted) | Implemented | With the flag on, the forge tag check is not attempted, and says so once at INFO |
| req-boot-offline-warn-configured | [Configured Dependencies Listed](#configured-dependencies-listed) | Implemented | With the flag on, one WARNING lists every outside dependency the record itself configures; none is refused |
| req-boot-offline-ci-lane | [Proved In CI](#proved-in-ci) | Proposed | A CI lane boots an `install.offline: true` record on a network with no route anywhere |

### Offline Is Declared
----
RID: `req-boot-offline-declared`  

Status: `Implemented`

Every boot record declares `install.offline` as `true` or `false`. There is no default (owner ruling
2026-12-28, Q341b; explicit over silent, Q85c). A record without the key is refused, naming the key,
before pre-boot installs anything.

**The setting.**

| Field | Value |
| --- | --- |
| Record key | `install.offline`, a boolean |
| Default | None. A record that omits it is refused |
| Environment | `TAP_BOOT_INSTALL__OFFLINE` |
| Flag | `python -m tap.preboot --set install.offline=<true or false>`. Only pre-boot reads it, so under [`req-boot-variable-resolution`](spec-tap-boot-v0.md#boot-variable-resolution) it takes the generic `--set` flag there and is refused on `manage.py boot` |
| Ladder | The normal one: a flag over the environment over the record, either way (Q341c). A flag or the environment may turn it on or off for one launch |
| Settings table | One row in `tap/boot_settings.py`: section `install`, key `offline`, read by pre-boot, values the boolean words |

**Required, even when a layer above sets it.** The record must carry the key even when a flag or the
environment supplies the value for this launch. The ladder decides which value wins; it does not
excuse the record from declaring one. So a record never has a `default` source for this setting, and
the decision a record ships with is always visible in the record itself.

**The `install` section becomes required.** Today a record for an instance whose plugins are all
baked into the build may omit `install` entirely (`tap_boot/schemas/boot.schema.json`; see
[`req-boot-install-section`](spec-tap-boot-v0.md#install-section)). Because `install.offline` is
required, `install` is required too, and such a record carries `"install": {"offline": false}` or
`true`. The schema change: `install` joins the top-level `required` list, and the `install` object
gains an `offline` boolean property listed in its own `required`.

**Breaking.** This is a breaking minor for tap and for every shipped record, plugin records included:
a record that does not declare the key stops booting. Every in-tree record and every plugin's shipped
records declare `false` in the same release, through the fleet bump.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-declared-1 | Missing Key Refused | Implemented | Pre-boot refuses a record with no `install.offline`, naming the key, before any install; the same record fails schema validation. | |
| req-boot-offline-declared-2 | Missing Section Refused | Implemented | A record with no `install` section is refused the same way, naming `install.offline`. | Q347b, ruled 2026-12-28 |
| req-boot-offline-declared-3 | Layers Do Not Excuse The Record | Implemented | A record with no `install.offline` is refused even when `--set install.offline=` or `TAP_BOOT_INSTALL__OFFLINE` is given. | |
| req-boot-offline-declared-4 | Ladder Both Ways | Implemented | A record declaring `false` boots offline under `--set install.offline=true`, and a record declaring `true` boots with today's fallbacks under `--set install.offline=false`; the environment does the same when no flag is given. | Q341c |
| req-boot-offline-declared-5 | Flag On The Reader Only | Implemented | `--set install.offline=` is accepted by `python -m tap.preboot` and refused by `manage.py boot` with the message that names pre-boot. | Existing `parse_set_flags` behaviour once the row exists |
| req-boot-offline-declared-6 | Never Accepted Before It Is Enforced | Implemented | No release accepts `install.offline: true` from any layer unless the same release enforces [`req-boot-offline-preflight`](#one-verdict-before-any-install), [`req-boot-offline-no-fetch`](#no-outside-call-no-fallback) and [`req-boot-offline-forge-check`](#tag-check-not-attempted). A release that took `true` while still falling back online would be the failure this setting exists to rule out. | See Build Order |

#### Status Details

Q341b settled that the key is required. The consequence, that `install` itself becomes required
even though records for fully baked instances may omit it today, was confirmed by the owner on
2026-12-28 (Q347b, "b yes").

### Boolean Settings Refuse Unknown Words
----
RID: `req-boot-offline-bool-values`  

Status: `Implemented`

Every boolean boot setting refuses a value that is neither one of the true words (`true`, `1`,
`yes`, `on`) nor one of the false words (`false`, `0`, `no`, `off`), case ignored, whichever layer
supplied it. The refusal names the setting, the layer (flag, environment or record, with the
variable or record path) and the value. A string, a number or null is shown as given, so a typo can
be fixed from the message; an object or list in the record is named by its JSON type only, so a
configuration block pasted into a boolean field stays out of the log (owner ruling 2026-12-28, Q400,
which replaced Q396).

The record takes only a JSON `true` or `false`; a string there, even `"false"`, is refused. Pre-boot
reads the record before its schema is checked, and the schema types these settings as booleans, so a
string would otherwise let a record the schema refuses switch a safety setting, such as the pre-migrate
snapshot, off first. No record the schema accepts is affected.

Before this requirement, only the flag layer refused an unknown word
(`tap.boot_settings.parse_set_flags`). The environment layer read any word it did not recognise as false, so
`TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE=ture` silently turned the pre-migrate snapshot off. For
`install.offline` the same typo would silently boot with every outside fallback on, which is the
failure this spec exists to remove. So the rule is written for every boolean setting, not this one
alone. An empty environment value still means unset (the compose `${VAR:-}` case in
[`req-boot-variable-resolution`](spec-tap-boot-v0.md#boot-variable-resolution)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-bool-values-1 | Environment Typo Refused | Implemented | A boolean setting whose environment value is not a boolean word aborts the stage that reads it, naming the setting, the environment variable and the value. | Q400 |
| req-boot-offline-bool-values-2 | Record Typo Refused | Implemented | A boolean setting whose record value is not a JSON `true` or `false` aborts the same way, naming the record path; a string, even a boolean word, is refused and shown as given, as is a number or null, and an object or list is named by its JSON type only. | The schema already types these as booleans; this covers a stage that reads before validation. Q400 |
| req-boot-offline-bool-values-3 | Empty Still Unset | Implemented | An empty or whitespace-only environment value is still read as unset and falls through to the record. | |

### The Mode Is Recorded
----
RID: `req-boot-offline-recorded`  

Status: `Implemented`

The resolved `install.offline` and its source (flag, environment or record) appear in the boot run
record's `variables` (`tap_boot/schemas/boot-record.schema.json`), so the record of a boot says
which mode it ran in. Pre-boot also logs the value and its source when it resolves it.

Today no pre-boot setting reaches the run record. Pre-boot runs before Django and only logs what it
resolves (for example `snapshot_before_migrate`); `manage.py boot` writes the run record and records
only the settings it resolves itself. So this requirement needs pre-boot to hand its resolved values
on to the boot that follows, and the boot to record them with their sources. The `variables` item
shape does not change: `section`, `key`, `value`, `source`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-recorded-1 | Logged By Pre-Boot | Implemented | Pre-boot logs the resolved value and its source once, before the preflight. | |
| req-boot-offline-recorded-2 | In The Run Record | Implemented | A boot run record carries one `variables` entry for `install` / `offline` with the value pre-boot resolved and its source. | Q347a, ruled 2026-12-28 |

#### Status Details

Ruled by the owner on 2026-12-28 (Q347a, "a yes"): the mode is recorded in the run record, handed
on from pre-boot, and not only logged as other pre-boot settings are today. The run record is what
proves which mode a boot ran in, which is the point of the flag.

Built: pre-boot writes what it resolved, with the profile id, to `/run/tap/preboot-resolved.json`
(`TAP_PREBOOT_RESOLVED_FILE` overrides it), beside the persisted plugin set, and stops if it cannot.
`manage.py boot` records each entry before any phase. A boot with no matching pre-boot hand-off (none
at all, as for a `manage.py boot` run by hand, or one pre-boot wrote for a different record) records
no `install.offline` entry and logs a WARNING saying why; the item shape is unchanged. The boot
deletes the hand-off as it reads it, so a later boot with no fresh pre-boot finds none and records
nothing, rather than an earlier launch's value. A damaged hand-off aborts the boot and is left in
place.

### One Verdict Before Any Install
----
RID: `req-boot-offline-preflight`  

Status: `Implemented`

With the flag on, pre-boot first checks that every `install.plugins[]` entry can be satisfied from
what is on the host, and names every entry that cannot in one verdict, before any install runs. This
extends the enumerate-first credential preflight pre-boot already runs
(`req-tap-plugin-arch-source-secret-7`) to the question "can this install with no outside system".

What counts as satisfiable, by source:

| Source | Satisfiable offline when |
| --- | --- |
| `git` | The plugin is installed at the pinned `commit` (no install needed, as today), or the pinned commit and its whole install closure (its dependencies and, where it builds in isolation, its build backend) resolve from the uv cache, so it installs with no forge or index contact |
| `editable`, `path` | The directory is present, and the install, including its dependencies and its build, resolves from the uv cache and the venv alone |
| `wheelhouse` | As today: the wheel and its dependencies are in the wheelhouse directory |
| Product image | Unchanged: the install manifest decides and nothing installs |

The installs run in record order, so an entry's dependencies may also come from an earlier entry in
the record that is satisfiable but not installed yet: a plugin that depends on a sibling plugin is
satisfiable on a fresh venv when the sibling comes first. An earlier entry that is itself named does
not count.

An entry that cannot be satisfied is named with what it needs and the fixes that would satisfy it:

- A `git` entry not installed and not cached, or pinned by tag alone, needs the forge. It is never
  fetched (owner ruling 2026-12-28, Q342a). The verdict gives the fix that fits the case:
  - A commit-pinned entry that is not installed and not cached: install it ahead of time, or bring
    the commit and its install closure into the uv cache, or use a `wheelhouse` source.
  - A tag-only entry, other than a record's self entry: pin a `commit`, or use a `wheelhouse` source.
    Installing it ahead of time does not help, because a tag-only pin is never satisfied: it
    reinstalls on every boot until it pins a `commit` (tap#512,
    [`req-boot-bootstrap-install-commit-pin`](spec-tap-boot-bootstrap.md#commit-pinned-install-entries)).
  - A tag-only self entry of a record shipped inside a plugin: use a `wheelhouse` or `path` source
    for it. Such an entry may omit `commit` by design, because the record cannot contain the commit
    that contains it (owner ruling Q62, `req-boot-bootstrap-install-commit-pin`), so pinning one
    cannot be the fix. Pre-boot cannot tell a self entry from any other, so the verdict names both
    remedies for any tag-only entry. Handing the commit that stage-0 fetched the record from to the
    self entry would close this case; that is not built.
- An entry pre-boot would build in isolation needs the package index for its build backend whenever
  that backend is not in the uv cache. Pre-boot builds in isolation for any of these reasons: no usable
  `[project] name`, a build backend other than `hatchling.build`, hatch build hooks or target
  dependencies, no `[build-system] requires`, or `requires` the venv does not satisfy (log site
  `[b245]`). Each entry the preflight names carries the reason. The preflight sees a missing backend
  only when it must build the entry to read its metadata; otherwise the install is where it fails,
  fatal and named, and it is never retried with the network (owner ruling 2026-12-29, Q426c).
- An `editable` or `path` entry whose dependencies are not all in the uv cache names the packages that
  are missing.

How the check is made is the build's choice, provided it contacts nothing outside the host: for
example an offline dry run of the install each entry would perform.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-preflight-1 | All Named Before Any Install | Implemented | With the flag on and two entries that cannot be satisfied, pre-boot aborts naming both, and no install has run. | |
| req-boot-offline-preflight-2 | Installed Git Entry Satisfied | Implemented | A git entry installed at its pinned commit passes the preflight with no forge contact. | Q342a |
| req-boot-offline-preflight-3 | Cached Git Commit Satisfied | Implemented | A git entry not installed, whose pinned commit and whole install closure are in the uv cache, passes the preflight and installs with no forge or index contact; the same entry with one dependency missing from the cache is named by the preflight, with the missing package. With its build backend missing from the cache, it is named by the preflight only when uv must build it to read its metadata; otherwise its install fails, fatal and naming the missing backend, and is never retried online. | Q348, ruled 2026-12-28; build backend Q426c, ruled 2026-12-29 |
| req-boot-offline-preflight-4 | Tag-Only Pin Named | Implemented | A git entry with no `commit` is named as needing the forge, with the fixes for a tag-only entry: pin a `commit` or use a `wheelhouse` source, and for a record's self entry, which may omit `commit` (Q62), a `wheelhouse` or `path` source. It does not offer installing ahead of time. | |
| req-boot-offline-preflight-5 | Isolated Build Named | Implemented | An entry that would build in isolation and whose backend is not cached is stopped, never built with the network. When the preflight's dry run reaches the backend, the entry is named in the verdict with its isolation reason; when it does not (static metadata), the install fails, fatal and naming the entry and the missing backend, with no online retry. | Q426c, ruled 2026-12-29 |
| req-boot-offline-preflight-6 | Flag Off Unchanged | Implemented | With the flag off, the preflight does not run and pre-boot behaves as today. | |
| req-boot-offline-preflight-7 | Build Hooks Named | Implemented | With the flag on, every `editable` or `path` entry whose `pyproject.toml` declares hatch build hooks or target dependencies is named in the verdict as code that may make its own outside call. It is a warning, and it does not fail the preflight. A `git` entry is not named: its `pyproject.toml` is not on the host until it installs, and uv's cache is not read (Q426c). | The in-process limit is Q343c; the CI lane is the catch, for `git` entries too |
| req-boot-offline-preflight-8 | Earlier Entries Count | Implemented | With the flag on, an entry that depends on an earlier entry not yet installed passes the preflight when that earlier entry passes its own; when the earlier entry is named, it is not counted for the later one. | The installs run in record order |

#### Status Details

Ruled by the owner on 2026-12-28 (Q348, "348 yes"): a git entry whose pinned commit and whole install
closure are in the host's uv cache counts as locally installed under Q342a. Installing it makes no
outside call, which is the test Q341a set.

Built: each entry that is not already satisfied is checked with the install pre-boot would run, as
`uv pip install --offline --dry-run`, which resolves and builds metadata from the venv and the uv
cache only and installs nothing. Each dry run also carries the earlier entries whose own dry run
passed, ahead of the entry, so it resolves the way the ordered install would. A tag-only entry is named without a dry run, since it can never be
satisfied, and still raises its unpinned Flaw.

Built, and its limit (owner ruling 2026-12-29, Q426c): the dry run catches a dependency or a git commit
missing from the cache, but not a build backend missing from it when uv can read the entry's metadata
without a build. That entry passes the preflight and fails at its install: fatal, named with the
missing backend, and never retried with the network
([`req-boot-offline-no-fetch`](#no-outside-call-no-fallback)). Earlier entries may already be
installed by then. No second offline check of build requirements is made, and uv's cache layout is not
read.

### No Outside Call, No Fallback
----
RID: `req-boot-offline-no-fetch`  

Status: `Implemented`

With the flag on, no plugin install contacts a forge or a package index. Every install runs with uv's
`--offline`, and the online retry pre-boot makes today after a cache miss (Issue# 1551 - tap) is not
made. A cache miss that the preflight did not foresee is fatal and names the entry and the missing
package or commit; it is never retried with the network.

This covers TAP's and uv's own fetches. A plugin's own build code is not stopped in process (see
Scope). The CI lane turns red only when such a call makes the boot fail; a call whose failure is
ignored is not detected.

| Source | Today | With the flag on |
| --- | --- | --- |
| `git` installed at the pinned `commit` | Satisfied, no install | Unchanged |
| `git` otherwise | Installed from the uv cache, then from the forge on a cache miss | From the uv cache only; a miss is fatal and named |
| `editable`, `path` | Dependencies from the uv cache, then from the index on a cache miss | From the uv cache only; a miss is fatal and named |
| `wheelhouse` | `--offline --no-index` | Unchanged |
| Product image | The manifest decides and nothing installs | Unchanged |

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-no-fetch-1 | No Online Retry | Implemented | With the flag on, a cache miss on an `editable`, `path` or `git` install fails the boot naming the entry, and no second, online install is attempted. | |
| req-boot-offline-no-fetch-2 | Offline On Every Install | Implemented | With the flag on, every `uv pip install` pre-boot runs carries `--offline`. | |
| req-boot-offline-no-fetch-3 | Flag Off Unchanged | Implemented | With the flag off, the cache-first install and its online retry behave as today. | |

### Tag Check Not Attempted
----
RID: `req-boot-offline-forge-check`  

Status: `Implemented`

With the flag on, the forge tag check (`git ls-remote` per git entry, tap#512) is not attempted. Today
it runs for every git entry before the satisfied check, so even an already-installed entry contacts
the forge, and a forge that does not answer costs its timeout (10 s, cached per endpoint for
unreachable hosts only, tap#2122) and a WARNING. With the flag on, pre-boot logs once at INFO that
the tag check was not made because of `install.offline`, and logs no WARNING for it.

The security Flaw for a git entry that pins no `commit` needs no network and is still raised.
tap#2134 (no forge contact when every plugin is already installed) is the general case of this rule,
with the flag off.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-forge-check-1 | No Ls-Remote | Implemented | With the flag on, pre-boot runs no `git ls-remote` for any entry. | |
| req-boot-offline-forge-check-2 | One INFO Line | Implemented | With the flag on and at least one git entry, pre-boot logs exactly one INFO line saying the tag check was not made because of `install.offline`, and no tag-check WARNING. | |
| req-boot-offline-forge-check-3 | Unpinned Flaw Still Raised | Implemented | With the flag on, a git entry with no `commit` still raises the `git_source_pins_commit` security Flaw. | |

### Configured Dependencies Listed
----
RID: `req-boot-offline-warn-configured`  

Status: `Implemented`

With the flag on, pre-boot logs one WARNING listing every outside dependency the record itself
configures, and refuses none of them (owner ruling 2026-12-28, Q343b). These are the record author's
choices and stay exactly as configured (Q342b, Q342c). The list is so the person testing can see what
the boot still relies on.

The list covers, where the record has them:

- secret envelopes, and an `identity.secret_key` pointer, whose source is a cloud store;
- sign-in providers marked `critical_for_boot` that need a remote party;
- the collector preflight's live lane (`population.collector_preflight`);
- enabled `fire-collector` steps.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-warn-configured-1 | One Warning, Each Named | Implemented | With the flag on and a record configuring a cloud-store secret and a `fire-collector` step, pre-boot logs one WARNING naming both, and the boot continues. | |
| req-boot-offline-warn-configured-2 | Nothing Refused | Implemented | No item on the list changes whether the boot proceeds. | Q343b |
| req-boot-offline-warn-configured-3 | Quiet When None | Implemented | With the flag on and nothing to list, no WARNING is logged. | |

### Proved In CI
----
RID: `req-boot-offline-ci-lane`  

Status: `Proposed`

A CI lane, `offline-boot` (owner ruling 2026-12-28, Q343c), boots a record with `install.offline: true`
on a network with no route anywhere. The images are built and loaded on the runner, and the wheel
seed and the record's plugins are put on the host. The stack is brought up on a compose network with
`internal: true`, so it has no route to the internet or to any local host. The lane fails unless
pre-boot completes, migrations run, the instance serves, and every readiness probe reads ok.

There is no in-process tripwire and no network isolation in normal running (Q343c). Configured
processes may use whatever network they have.

Ahead of the lane, a record author can run the offline preflight on a staging host before shipping,
with `python -m tap.preboot --set install.offline=true`, and read the verdict of
[`req-boot-offline-preflight`](#one-verdict-before-any-install). That is an earlier, weaker check, not
the no-network proof: the host still has its network, and the boot does not run to serving.

The same lane can later prove the product-image case,
[`req-tap-bake-immutable-env-3`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images)
(No Network To Start).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-boot-offline-ci-lane-1 | No Route Anywhere | Proposed | The lane's compose network is `internal: true`, and a step in the lane proves a connection fails both to an outside address and to the runner host's own address on that network's bridge. | |
| req-boot-offline-ci-lane-2 | Boot Completes | Proposed | The lane goes red unless pre-boot completes, migrations run, the instance serves and every readiness probe reads ok. | |
| req-boot-offline-ci-lane-3 | Catches A Regression | Proposed | Removing a plugin's cached dependency before the boot turns the lane red with the preflight's verdict naming it. | |
| req-boot-offline-ci-lane-4 | Known Fallbacks Absent | Proposed | The lane goes red if the boot log carries a forge tag-check WARNING (log site `[2e67]`) or an online-retry line (log site `[bfb6]`), so those two known fallbacks fail the lane even when their outside call fails and is ignored. Other ignored connection attempts are not detected (see Scope). | If either log site changes, this criterion's test changes with it |
| req-boot-offline-ci-lane-5 | Something Is Installed | Proposed | The lane's record has at least one commit-pinned `git` entry that is not installed and whose pinned commit and whole install closure are in the uv cache, so the boot exercises both the skipped forge check and an install from the cache. It may also have `editable`, `path` or `wheelhouse` entries; without the git entry it does not meet this. | A lane with no git entry never reaches the forge check |

## Relationship To Other Specs

- [`spec-tap-boot-v0.md`](spec-tap-boot-v0.md): `req-boot-variable-resolution` gains the
  `install.offline` row in its settings table (`tap/boot_settings.py`, read by pre-boot), and
  `req-boot-install-section` gains the required `offline` key, which makes the section required.
- [`spec-tap-boot-bootstrap.md`](spec-tap-boot-bootstrap.md):
  `req-boot-bootstrap-install-commit-pin`. An offline record's git entries pin a `commit`, since a
  tag-only pin can never be satisfied offline.
- [`spec-tap-baked-instance.md`](spec-tap-baked-instance.md): `req-tap-bake-immutable-env-3` (No Network
  To Start) is the product-image case of the same goal. The CI lane can prove both.
- tap#2134 (no forge contact when nothing installs) is the general case of
  [`req-boot-offline-forge-check`](#tag-check-not-attempted).

## Build Order

1. This spec.
2. The setting, required, with [`req-boot-offline-bool-values`](#boolean-settings-refuse-unknown-words).
   Every in-tree record and every plugin's shipped records declare `false` in the same release,
   through the fleet bump on tap#1760.
3. The preflight, the no-fetch install, the skipped tag check, the configured-dependency warning and
   the recorded mode, in `tap/preboot.py` and the boot.

Steps 2 and 3 ship in one release (`req-boot-offline-declared-6`): no release accepts
`install.offline: true` while pre-boot still falls back online.
4. The CI lane. Making it a required check is a branch-protection change, made once the lane is green.

## Later

- Core's own fetches outside pre-boot (see Scope).
- A middle ground where only local-network hosts are used, such as a site package mirror or an internal
  forge.
