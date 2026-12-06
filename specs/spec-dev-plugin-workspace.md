# Plugin Development Workspace

## Philosophy

Once plugins leave the monorepo (see `doc-plugin-eviction-plan.md` and
`spec-tap-plugin-external-development.md`), TAP core is a **core-only repository** and every
plugin lives in its own git repo. This spec defines how anyone — the TAP team first, then
external developers — actually *develops* a plugin in that world: the **plugin workspace**.

The governing constraint is **one way to develop any plugin**, and we develop ours the exact
way an external developer will. That dogfooding is the point: the friction we feel is the
friction we fix before Aug-1, and there is no second, privileged inner loop that hides it.

The workspace is deliberately thin. It is a clone of core used as a **harness** plus a set of
editable plugin checkouts plus the rest git-installed at pinned tags, booted as one mixed
profile. The prior art is `go work` and uv's `tool.uv.sources` overrides ("local checkout for
these, pinned for the rest") and Cargo `[patch]`; we are on uv, so we lean on its native
editable / source-override support and keep the TAP layer a thin integration over spawn +
boot profiles, not a new package manager.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | One loop | The TAP team and external developers use the identical develop→test→release loop. |
| 2. | Mixed source | A workspace boots N editable plugins under active edit against the rest pinned at tags. |
| 3. | Thin over uv | Reuse uv's native editable/source overrides + existing boot source types; invent as little as possible. |
| 4. | Scripted release | A plugin release is one command (tag + bump consuming profiles), not a hand-typed sequence. |
| 5. | Coupled changes | A cross-plugin change is the same mechanism (both editable in one workspace), not a special case. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-dev-workspace-model | [The Workspace Model](#the-workspace-model) | Implemented | Harness (core clone) + editable dev plugins + rest git-pinned, booted as one mixed profile. Proven 2026-07-09: a real `--dev-plugins compliance_core` spawn booted healthy. |
| req-dev-workspace-spawn | [Spawning A Workspace](#spawning-a-workspace) | Implemented | `spawn-session --dev-plugins <slugs>` resolves each slug against the base profile, clones it editable, pins the rest. `tap/dev_workspace.py` + spawn wiring. |
| req-dev-workspace-loop | [The Inner Loop](#the-inner-loop) | Proposed | edit → relevance-gated test → `validate_plugin` → release, all against the running workspace. |
| req-dev-workspace-release | [Scripted Plugin Release](#scripted-plugin-release) | Implemented | `release-plugin` lands commits via a PR (never a direct branch push), writes `plugin_version` into the manifest, and tags the repo. It does not touch boot profiles — adopting a release is a separate decision (tap#421). `scripts/release-plugin.sh` + `tap/plugin_release.py`, built 2026-07-09; PR-based landing 2026-08-23; profile sweep withdrawn 2026-09-10. |
| req-dev-workspace-coupled | [Coupled Cross-Plugin Changes](#coupled-cross-plugin-changes) | Proposed | Two coupled plugins checked out editable together; released in dependency order. |
| req-dev-workspace-uv-native | [Lean On uv Native Sources](#lean-on-uv-native-sources) | Proposed | Editable/pinned selection uses uv's own source mechanism; TAP integrates, does not reinvent. |
| req-dev-workspace-nongoals | [Non-Goals](#non-goals) | Proposed | Registry, multi-workspace orchestration, and generator scaffolding are out of scope here. |

### The Workspace Model
----
RID: `req-dev-workspace-model`

Status: `Implemented`

#### Status Details
Proven 2026-07-09: `spawn-session wsdev samsite --dev-plugins compliance_core` booted healthy —
`compliance_core` installed editable from `_dev-plugins/compliance_core` (`direct_url.json`
`editable: true`) while `fedramp_20x_ksi` stayed git-pinned at `v0.2.0`, and both the conformance
gate (12 plugins) and the compatibility gate fired at standup.

**2026-08-09 (later the same day):** the samsite record re-homed into `tap-plugin-samsite`
(`req-boot-bootstrap-samsite-rehome`), which briefly left `--dev-plugins` requiring a repo-local
base while `--from` was mutually exclusive with it. That seam is now closed: `--from` composes
with `--dev-plugins` (`req-dev-workspace-spawn-6`) — the pointer's stage-0-staged record becomes
the base profile the workspace derivation overrides, so the external-adopter dev flow is one
command:

```
scripts/spawn-session.sh sam-dev cli \
  --from git+https://github.com/unified-systems-com/samsite-tap@v0.2.0#samsite \
  --dev-plugins samsite
```

A **plugin workspace** is the unit of plugin development. It is composed of:

- **the harness** — a clone of the core TAP repo (a session worktree today; see
  `spec-dev-multisession.md`). Core is present in full, including specs and tests, because a
  developer's coding agents need them. Core is *not* installed as a package — it is the
  harness the plugins load into.
- **the dev plugins** — one or more plugin repos checked out **editable** because they are
  under active edit, **nested under the harness worktree at `_dev-plugins/<slug>/`** (a
  gitignored path, so the harness repo never tracks them). Their code is live-mounted; edits
  take effect on reload/reboot without a release. (Nested is the first-cut choice — decided
  2026-07-09 — for a self-contained, trivially-cleaned-up workspace; sibling-checkout reuse
  across workspaces is a later option if nesting proves limiting.)
- **the pinned rest** — every other plugin the booted profile needs, git-installed at a
  pinned tag via the read-only `github-plugins-ro` credential (the eviction install path).

The workspace boots **one mixed editable+git profile** against this composition. Mixed-source
boot is proven: the 2026-07-09 samsite verify booted 8 git-pinned + 4 editable plugins healthy.
`editable` and `git` are existing boot source types (`spec-tap-boot-v0.md`); the workspace does
not add a source type, it composes the two.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-model-1 | Harness Is A Core Clone | Proposed | The harness is a full core checkout (specs + tests included), not a packaged core. | Reuses the session worktree. |
| req-dev-workspace-model-2 | Dev Plugins Editable | Proposed | Plugins under active edit are checked out editable; edits need no release to take effect. | |
| req-dev-workspace-model-3 | Rest Pinned | Proposed | All other required plugins are git-installed at pinned tags via `github-plugins-ro`. | |
| req-dev-workspace-model-4 | One Mixed Profile | Proposed | The workspace boots a single profile mixing editable and git sources. | Composes existing source types; adds none. |

### Spawning A Workspace
----
RID: `req-dev-workspace-spawn`

Status: `Implemented`

#### Status Details
Implemented as `tap/dev_workspace.py` (pure stdlib, host-runnable venv-free, reusing
`tap.boot_pointer`'s credential + `GIT_ASKPASS` helpers) + `spawn-session.sh --dev-plugins`
wiring (mirrors `--from`). Unit-tested (`tap/tests/test_dev_workspace.py`) and proven by a real
spawn (see `req-dev-workspace-model` Status Details). Since 2026-08-09 the base may take any of
**three forms**, staged before the derivation runs so the staged record IS the base profile — no
change to the derivation itself: a repo-local profile (positional/`--boot`), a `--from` pointer
(`req-dev-workspace-spawn-6`, stage-0 fetched + digest-verified — the durable/versioned tier), or
a `--boot-file` path (`req-dev-workspace-spawn-7`, staged as-is under its basename id — the
trusted-local-file tier, serving the fork-cutover dev flow: an adopter edits their fork's
in-package record to point the dev slug at their own repo with rev-as-BRANCH, and works editable
against it with no release/digest ceremony; `clone_editable` resolves branch revs).

A dev workspace exists to be tested against, so the derivation also splices in the **baseline
fixture vocabulary** (`req-dev-workspace-spawn-9`) — the plugins whose node/edge types the core
suites build fixtures from. Without them a workspace boots fine and then cannot run a single core
test, which is the wound `req-dev-validation-baseline-vocabulary` reports at collection time; this
is the half that makes the generated profile able to run in the first place. The entries are read
from `core_dev`'s install list rather than restated here, so the fixture pin lives in one place —
`core_dev` is by definition core plus exactly that vocabulary. They are prepended (a dependency
ordered after its dependent fails the dependency-consistency gate) and stay git-sourced, so
pre-boot installs them like any other entry and spawn does no extra clone. A base profile that
already carries them is left untouched.

`spawn-session.sh` gains a `--dev-plugins <slug[,slug...]>` option that stands up a workspace
in one command, extending the existing spawn lifecycle (`req-dev-multisession-spawn-script`).

Each `--dev-plugins` slug is a **selector into the base profile's `install` list**, not a
source in itself. The **boot profile is the authority** for where a plugin comes from: every git
install entry already carries the exact `source.url`, `source.rev`, and `source.credential`.
Spawn resolves each named slug to its base-profile entry and clones **that exact repo at that
rev, authed with that credential**, into `_dev-plugins/<slug>/` under the harness worktree, then
flips only that entry's `source` from `git` → `editable` (path → the nested checkout) while every
other plugin stays `git` at its pinned tag. It boots the resulting profile through the normal
spawn path.

**Order within the derivation** (built 2026-08-27): slug resolution first, then the
install-credential preflight (`req-tap-plugin-arch-source-secret-7`), then the clones. A
typo'd `--dev-plugins` slug is a usage error about the *command* and must be reported as
one; an unsatisfiable credential is an error about the *environment*, and every declared
credential in the base profile is checked at once — before the first clone — so the report
names all of them rather than dying on whichever entry happened to come first. The base
profile's set is checked, not the derived one: a slug flipped to editable still needs its
credential to be cloned here, and the entries left git-pinned still need theirs in-container.

The slug is deliberately **not** used to *derive* a URL. A naming convention exists
(`dist_name_for_slug` → `<slug-dashed>-tap` → a repo), but deriving from it would hardcode
the org/naming and break on forks, renames, and private product repos in other orgs — exactly the
cases the explicit boot-record `url`/`credential` exist to handle. A `--dev-plugins` slug that is
**not present in the base profile is an error** (there is nothing to resolve or override), not a
fall-back to a guessed URL.

`_dev-plugins/` is gitignored in core so the harness never tracks the nested checkouts, and
despawn removes the whole worktree (nested checkouts included) — self-contained cleanup. The
derived profile `boot/<base>__dev.boot.json` is gitignored for the same reason: it is generated
from a committed base and points at `_dev-plugins/` paths that exist in exactly one developer's
worktree, so committing it would ship an unbootable profile.

**The workspace must not change what the core lane tests.** `_dev-plugins/` is excluded from core
pytest collection (an `--ignore=` in `addopts` mirrored in the `_IGNORED_DIRS` ledger,
`req-dev-validation-collection-complete`). Without that, standing up a workspace silently widens
the core suite to include whichever plugin repos happen to be checked out — so the lane's result
would depend on developer-local state, and a plugin repo's own conftest (written against its own
layout) can break the core run outright. Excluding them makes the workspace lane behave exactly
like a normal session, where those same plugins are git-installed into the already-pruned `.venv`.
A dev plugin's tests are gated where they belong: its own repo CI, and `release-plugin.sh`'s
pre-release gate (`pytest --pyargs tap_plugin.<slug>`), which is why that gate requires tests to
live IN the package.

`--dev-plugins` composes with a base that names the full plugin set and pinned revs;
`--dev-plugins` overrides the named subset to editable. The base is either a **repo-local
profile** (positional/`--boot`) or a **`--from` bootstrap pointer** (`spec-tap-boot-bootstrap.md`):
spawn stages the pointer's record into the worktree's `boot/` first (stage-0 fetch +
digest verification), then runs the same derivation over the staged record — the derivation
code reads `boot/<id>.boot.json` by id and never knows whether the base was committed or
staged. The trust decision, stated once: the pointer's digest verification happens at fetch
time against the record **as shipped**; the derived `__dev` workspace profile is a
post-verification **local mutation**, identical in kind to what the repo-local flow already
does. Nothing new is trusted. A bare `--dev-plugins` with no base at all is an error (there
is no install list to select from), matching the slug-absent fail-closed posture.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-spawn-1 | Flag Exists | Proposed | `spawn-session.sh --dev-plugins <slugs>` stands up a workspace. | Extends the spawn script. |
| req-dev-workspace-spawn-2 | Editable Checkout Ensured | Proposed | Each named plugin is cloned as an editable checkout at `_dev-plugins/<slug>/` under the harness worktree (gitignored); despawn removes it with the worktree. | |
| req-dev-workspace-spawn-5 | Profile Is The Source Authority | Proposed | The slug resolves against the base profile's git install entry for the authoritative `url`/`rev`/`credential`; the slug is never used to *derive* a URL. A slug absent from the base profile is an error, not a guessed clone. | Handles forks, renames, and cross-org product repos. |
| req-dev-workspace-spawn-3 | Rest Stay Pinned | Proposed | Non-named plugins in the base profile remain git-pinned at their tags. | The override is the named subset only. |
| req-dev-workspace-spawn-4 | Composes With A Base Profile | Proposed | `--dev-plugins` overrides a base profile's named subset to editable; bare use (no base at all) is an error, not a silent default. | |
| req-dev-workspace-spawn-6 | Composes With A Pointer Base | Implemented | `--dev-plugins` composes with `--from <pointer>`: the stage-0-staged (digest-verified) record is the base profile; the derivation runs over it unchanged, and a slug absent from the pointed-at record fails with the same slug-absent error. | Built 2026-08-09; closes the samsite-rehome residual. |
| req-dev-workspace-spawn-7 | Composes With A Boot-File Base | Implemented | `--dev-plugins` composes with `--boot-file <path>`: the file is staged as-is under its basename id (the trusted-local-file tier — no digest ceremony by existing contract) and the derivation runs over it unchanged; a `rev` naming a branch clones at that branch (the fork-cutover dev flow). | Built 2026-08-10; the everyday tier beside spawn-6's versioned one. |
| req-dev-workspace-spawn-9 | Baseline Vocabulary Spliced | Implemented | The derived profile gains the baseline fixture-vocabulary plugins the base profile lacks, prepended and left git-sourced, so a workspace can run the core suite. Read from `core_dev`'s install list — the pin is never restated here. Slugs already present are untouched (deriving from `core_dev`/`soak`/`core_ci` is a no-op). | The reciprocal of `req-dev-validation-baseline-vocabulary`: that gate says a stack cannot run the core suite; this makes the generated workspace one that can. Prepended because a dependency ordered after its dependent fails the dependency-consistency gate. |
| req-dev-workspace-spawn-8 | Credentials Preflighted Before The First Clone | Implemented | The derivation checks every install credential the BASE profile declares (offline, all at once, `tap.install_credentials`) after slug resolution and before any clone; an unsatisfiable one aborts with one verdict naming each credential, its consuming slugs, and both remedies. | `req-tap-plugin-arch-source-secret-7`. Slug errors still win — a command error must not be reported as an environment error. |

### The Inner Loop
----
RID: `req-dev-workspace-loop`

Status: `Proposed`

The develop loop against a running workspace:

1. **edit** the editable dev plugin(s);
2. **test** with `scripts/test`, relevance-gated to the plugin set (`req-dev-validation-suite-tiers`)
   so the inner loop runs the affected plugins' suites, not the whole corpus;
3. **validate** with `validate_plugin --strict` (the conformance gate,
   `req-tap-plugin-extdev-conformance`) — the same admission check the plugin's own CI runs;
4. **release** with `release-plugin` when green (`req-dev-workspace-release`).

Steps 2–3 are the identical entrypoints the reusable per-repo CI runs
(`req-tap-plugin-extdev-repo-ci`), so local green and CI green mean the same thing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-loop-1 | Relevance-Gated Test | Proposed | `scripts/test` runs the affected plugin set in the inner loop. | Reuses corpus relevance-gating. |
| req-dev-workspace-loop-2 | Local == CI Entrypoint | Proposed | The local validate/test entrypoints are the ones the per-repo CI runs. | No divergent local-only path. |

### Scripted Plugin Release
----
RID: `req-dev-workspace-release`

Status: `Implemented`

A plugin release is one command. `release-plugin <slug> <version>` closes the "no promote
equivalent for evicted plugins" gap (today's evicted-plugin release is a hand-typed
push + tag, which silently drifts if the tag step is skipped).

`release-plugin` performs, for the plugin repo:

- run the conformance gate (`validate_plugin --strict`) + the plugin's tests as a pre-release
  guard (refuse to release red);
- land the plugin repo's commits on the default branch **through a PR** (push to a
  `release/v<version>` branch — never a branch named bare `v<version>`, which makes later refs
  ambiguous against the tag — open a PR, merge with a **merge commit**, pinned to the gated head
  via `--match-head-commit`, so the released commit stays an ancestor of the default branch),
  then create the immutable `v<version>` tag on the released commit after asserting that
  ancestry (a **signed** tag once `req-tap-plugin-extdev-signing` lands). The **default branch
  is never written directly** — the release-branch push is the PR's source, not a landing, and
  the tag push targets `refs/tags` only, which branch rulesets do not gate — so the flow
  survives (and was built for) the org-wide require-PR ruleset (protection-by-declaration,
  `req-cicd-ai-review-least-privilege-5`): direct default-branch pushes are dead everywhere,
  the maintainer included. The script refuses a checkout that is not on the default branch or
  is behind origin (either would tag commits the default branch never gated);
- write `plugin_version`, as the bare number (`0.2.0`, never the tag's `v`), into the plugin's own `tap-plugin.toml` in the same operation that
  creates the tag (`req-dev-workspace-release-6`), so the file and the repo cannot disagree.

It does **not** advance any boot profile. That was withdrawn 2026-09-10 (tap#421): a release makes
version numbers line up, and what a stack BOOTS is a separate decision belonging to whoever owns
that stack. Substrate-first ordering remains sound advice for the operator; it is no longer a side
effect of tagging.

It is the plugin-repo analogue of `promote-to-main.sh` (which is monorepo-only).

Adoption — advancing the deployment profiles under `boot/` to a newly released version — is still
one command, run deliberately by the operator: `python3 -m tap.plugin_release --slug <slug>
--version v<version> --boot-dir boot`. `tap/plugin_release.py` keeps that capability and its unit
tests; only the automatic invocation from the release road is gone. Note the standing hazard if you
aim `--boot-dir` elsewhere: **in-package** records (`tap_plugin/<slug>/boot/`) declare a sha256 in
their `tap-plugin.toml` and are not yours to rewrite — that is the crossing the samsite migration
ruled against, and the digest going stale is only its symptom (tap#419).

Status Details (Implemented 2026-07-09): `scripts/release-plugin.sh` orchestrates the
guard → manifest-write → tag flow (the `→ bump` tail was removed 2026-09-10, tap#421); the
pure, host-runnable pin-bump core is `tap/plugin_release.py` (stdlib-only, like
`tap.dev_workspace`), unit-tested in `tap/tests/test_plugin_release.py` and now reached only
by an operator running it on purpose. Conformance + the
plugin suite run **in the harness container** against the editable checkout at
`/app/_dev-plugins/<slug>` (the plugin's real install environment); the immutable-tag and
clean-tree guards refuse a red or drifting release; `--dry-run` reports the tag/push/bump without
side effects. Signing (`req-dev-workspace-release-4`'s signed-tag half) rides
`req-tap-plugin-extdev-signing`, deferred to the GitHub-org refactor. PR-based landing
(`req-dev-workspace-release-5`) replaced the direct branch push 2026-08-23: the release PR merges
instantly on plugin repos (no CODEOWNERS / required checks until a repo holds files that warrant
them), and if repo rules ever block the merge, the script arms auto-merge, polls, and surfaces the
block loudly — a review requirement blocking a release is the control working, not a script bug.
A re-run after an out-of-band merge (zero commits ahead of origin) skips the PR and tags directly.

The version has ONE home that travels with the code. `plugin_version` in `tap-plugin.toml` is what a
consumer reads — a plugin may be pulled from a private repo on any git host, at a pinned rev, in a
shallow clone whose tags were never fetched, and a value only a tag knows is unreadable there. The
release road writes it beside the tag (`req-dev-workspace-release-6`) so the two cannot disagree;
it is not a second copy maintained by hand, which is exactly how it drifted six releases deep before.
The write happens in Step 0b, **before** the conformance gate and the plugin suite, so the bumped
manifest is part of what those gates certify — `req-dev-workspace-release-5`'s "the tag targets the
gated commit" holds without an exemption, and `RELEASE_SHA` is captured exactly once, after the
gates (Grok seat, PR# 395 - tap). The forge-specific half of the road is two steps — the release PR
that lands the commits, and publishing the Release object for the pushed tag
(`req-dev-workspace-release-8`) — and the script marks both (forge step 1 of 2, 2 of 2) for the day
a plugin releases somewhere other than github.com: a port that changed only the first would ship
tags with no release object, the outage `-8` exists for. Both are `gh` calls, so `gh` is checked
before anything is written, pushed or tagged; and because the tag is public before the Release is
published, a failed publish prints the exact command that finishes that release and fails the run.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-release-1 | One Command | Implemented | `release-plugin <slug> <version>` writes `plugin_version` into the manifest and creates the immutable tag, so the file and the repo agree. It does NOT touch any boot profile. | Closes the hand-typed-release drift gap. Scope narrowed 2026-09-10 (tap#421): a release makes version numbers line up; what a stack BOOTS is a separate decision. The sweep it used to do reached across repositories and left the harness tree dirty. |
| req-dev-workspace-release-2 | Pre-Release Guard | Implemented | Release refuses if the conformance gate or the plugin's tests are red, and refuses when the suite would gate a tree other than the one being released. | Same gate as CI; runs in-container against the editable checkout. `pytest --pyargs` collects the INSTALLED package, so the release asserts that `tap_plugin.<slug>` resolves inside the release tree before trusting a green suite — a `--repo-dir` checkout the harness does not import from would otherwise report green for code that is not shipping (tap#394). |
| req-dev-workspace-release-3 | Substrate-First Ordering | ~~Implemented~~ **Withdrawn** | A substrate plugin releases and its consumers' pins bump before the consumers release. | Built, then **withdrawn 2026-09-10 by operator decision** (tap#421). The automation was the problem, not the ordering: releasing in one repo silently rewrote pins in another and left them uncommitted, and `--boot-dir` could be aimed at a plugin's in-package record — the crossing already ruled against in the samsite migration (`spec-tap-boot-bootstrap.md`). No ecosystem couples these: npm/`semantic-release`, `cargo-release` and Go all stop at their own package, and consumer updates are PROPOSED by Renovate/Dependabot as a PR in the consumer's repo. The monorepo exception (changesets, Lerna, Nx) does not apply — ours is cross-repo. Substrate-first remains sound ADVICE for the operator, and adoption is still one deliberate command: `python3 -m tap.plugin_release --slug <slug> --version v<version> --boot-dir boot`. Automating it belongs in Renovate, which already runs here. |
| req-dev-workspace-release-4 | Immutable Tag | Implemented | The release creates an immutable `v<version>` tag (signed once signing lands). | Unsigned tag built; refuses to move an existing tag. Signing ties to `req-tap-plugin-extdev-signing`. |
| req-dev-workspace-release-5 | PR-Based Landing | Implemented | Release commits reach the default branch via a PR merged with a merge commit pinned to the gated head; the script never writes the default branch directly. The tag targets the gated commit only after it is proven an ancestor of the default branch. | Built 2026-08-23 for the org-wide require-PR ruleset (`req-cicd-ai-review-least-privilege-5`); refuses non-default-branch checkouts, behind-origin state, leftover `release/v<version>` branches; auto-merge fallback + loud 10-min timeout when repo rules block. Hardened same-day from PR #108's own AI-seat findings (default-branch enforcement, behind-state refusal, `--match-head-commit`, ancestry assert). Freshness against origin — tag-already-published and behind-origin — is ONE function called TWICE, at preconditions and again immediately before land+tag: both facts rot while the gates run, and a branch that fell behind during them has `AHEAD == 0` too, which is the hole PR #108 closed reopening (Grok seat, PR# 395 - tap). |
| req-dev-workspace-release-6 | The Manifest Carries The Version | Implemented | The release writes `plugin_version` into the plugin's `tap-plugin.toml` in the same operation that creates the tag, as its own commit riding the release PR — written BEFORE the conformance gate and the plugin suite, so the tag still targets a commit both gates certified (`req-dev-workspace-release-5`). A consumer pulling the plugin from a private repo on any host, at a pinned rev, in a shallow clone with no tags fetched, can still read the version from the file. | Before this, the field was hand-typed and drifted unnoticed: 2026-09-11, `github_core` declared `0.1.0` while shipping `v0.7.0` — validation asked only whether the key was present (tap#394). Ordering hardened from the Grok seat on PR# 395 - tap, which caught the bump landing after the gates. |
| req-dev-workspace-release-7 | Bare Number In The Manifest | Implemented | Whichever form `<version>` is given (`0.2.0` or `v0.2.0`), the manifest gets the bare number (`0.2.0`) and the tag is `v` plus it (`v0.2.0`). Only tags carry the `v`. | Found 2026-10-13: the script wrote the argument as typed, so `v0.1.0` put the `v` into `plugin_version` on the first release of `rampart_20x_playground`. The bare number is now derived from the normalized tag (`tap.plugin_release.normalize_version`), and `req-tap-plugin-validate-version` fails the manifest if it is ever written otherwise. |
| req-dev-workspace-release-8 | Published As The Latest Release | Implemented | After pushing the tag, the release publishes a GitHub Release object for that tag, marked latest, and only for a tag already on the remote (`--verify-tag`). The `gh` it needs is checked before anything is written, pushed or tagged. If publishing fails after the tag push, the run fails non-zero and prints the exact recovery command, `(cd <plugin checkout> && gh release create <tag> --verify-tag --latest ...)`, since a re-run refuses the existing tag. | Owner ruling 2026-12-05, Q77. The plugin nightly resolves "the released plugin" from Release objects, not tags: `rampart_20x_playground` had tags up to v0.9.1 but its latest Release was v0.4.1, so its nightly booted a record below core's 0.6.0 compatibility floor and stayed red for three days. |

### Coupled Cross-Plugin Changes
----
RID: `req-dev-workspace-coupled`

Status: `Proposed`

A change that spans two plugins (e.g. a `compliance_core` contract change and its
`fedramp_20x_ksi` consumer) is **not** a special case. Both plugins are checked out editable in
one workspace (`--dev-plugins compliance_core,fedramp_20x_ksi`), developed and tested together as
a unit against the running harness, and released in dependency order via `release-plugin`
(substrate first). The single mechanism — editable-together, release-in-order — replaces any need
for coordinated cross-repo branches or a monorepo atomic commit.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-coupled-1 | Both Editable Together | Proposed | A coupled change checks out both plugins editable in one workspace. | `--dev-plugins a,b`. |
| req-dev-workspace-coupled-2 | Released In Order | Proposed | The coupled plugins release substrate-first via `release-plugin`. | Reuses release ordering. |

### Lean On uv Native Sources
----
RID: `req-dev-workspace-uv-native`

Status: `Proposed`

The editable-vs-pinned selection is expressed through **uv's own** source mechanism (editable
installs / `tool.uv.sources` overrides), not a bespoke TAP resolver. The TAP layer's job is to
*generate* the right uv/boot configuration from `--dev-plugins` + the base profile and to
integrate it with spawn and boot — it does not re-implement dependency resolution, version
solving, or locking. This keeps the workspace a thin, debuggable layer over a tool developers
already trust, and means uv improvements accrue for free.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-uv-native-1 | uv Owns Resolution | Proposed | Editable/pinned selection and solving are uv's; TAP generates config, not a resolver. | |
| req-dev-workspace-uv-native-2 | Existing Source Types | Proposed | The boot profile uses the existing `editable`/`git` source types only. | No new source type. |

### Non-Goals
----
RID: `req-dev-workspace-nongoals`

Status: `Proposed`

Out of scope for the workspace loop (owned elsewhere or deferred):

- a **plugin registry / marketplace** — distribution is git-repo-per-plugin + boot-record pins
  (`spec-tap-plugin-external-development.md` non-goals);
- a **scaffolding generator** (`tap new-plugin`) — the plugin-creation skill fills this today;
  a first-class generator is deferred;
- **multi-workspace orchestration** — running many workspaces at once is just repeated spawn;
  no new orchestration layer;
- **CI authoring** — the per-repo CI is `spec-tap-plugin-external-development.md`
  (`req-tap-plugin-extdev-repo-ci`); the workspace consumes it, does not define it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-workspace-nongoals-1 | Named Deferrals | Proposed | Registry, generator, multi-workspace orchestration, and CI authoring are explicitly out of scope here. | Each owned elsewhere or deferred. |
