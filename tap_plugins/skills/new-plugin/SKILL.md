---
name: new-plugin
description: Build a new TAP plugin FROM ITS SPEC — standalone repository, package-mode dist `<slug>-tap`, manifest, models, edges, GRIFT, in-package ci record and tests, CI wiring. Refuses to start without a spec; runs create-plugin-spec first when none exists.
disable-model-invocation: true
allowed-tools: Read Write Edit Glob Grep Skill AskUserQuestion
argument-hint: <slug> [<path-to-spec>]
metadata:
  tap-audience: development
---

# Build a New TAP Plugin

> **Skill source-of-truth.** Canonical location: `tap_plugins/skills/new-plugin/SKILL.md`; `.claude/skills/new-plugin`
> is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. Sibling skills: `create-plugin-spec`
> (the spec, always first), `add-model`, `add-edge`, `add-page`, `add-panel`. The canon is
> `tap_plugins/specs/spec-tap-plugin-architecture.md`; where this skill and the spec disagree, the spec wins and this
> skill is the bug. It pre-approves no shell command: files are written with `Write`/`Edit`, a `mv` or `cp`
> prompts, and every `git` and `gh` command (repository creation, push, release) prompts, because each one is an
> outward act (owner ruling 2026-12-04, Q57b/Q58e).

A TAP plugin is an **installable Python package in its own repository**: a wheel-buildable dist with a
`tap.plugins` entry point, installed by a boot record from a git source or an index. There is no monorepo
phase and no in-tree `plugins/` directory: every plugin is standalone from its first commit, owned by
whoever runs it — this organisation, a customer, an outsider — and TAP never assumes which. This skill is
independent of any one GitHub organisation; where it needs a location it asks.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Declare vocabulary contract-first** (3): start from the `BaseModel` contract and the spec, not a neighbouring model.
- **Keep projects to data** (1): an instance plugin is bundles, Searches, Pages, panel configs, tags and layout hints.
- **Treat specs as canon** (13): read the spec first and change it with the code.


## Gate 0: There is a spec, or you stop

The spec drives everything below. Resolve it before touching a file:

1. `$ARGUMENTS` names a spec path → use it.
2. Otherwise look for `specs/spec-<slug>-v0.md` in the plugin repository (or the checkout the author points
   you at). Exactly one → use it.
3. Otherwise a pre-authored planning doc may exist (`docs/misc/preplugin-<slug>-v?.md` in a TAP checkout, or
   a path the author gives). Review and graduate it (below), then continue.
4. **Otherwise invoke [`create-plugin-spec`](../create-plugin-spec/SKILL.md) and stop this skill.** That
   skill runs the author interview, the prior-art search and the requirement buy-in, and lands
   `specs/spec-<slug>-v0.md`. Re-run `new-plugin` when it exists. Scaffolding without a reviewed spec is the
   shape that never converges; this gate is how a spec is forced.

Confirm in one sentence which branch you took before proceeding.

### Graduating a pre-authored planning doc (path 3 only)

Treat the doc as the author's intent, not a draft to replace. Run the checklist, report every finding in
one summary, ask at most one bounded batch of questions (≤ 4, `AskUserQuestion`), normalise, get one
explicit approval, then graduate it. Graduation crosses two repositories and is **two landings, never one
`mv`**: (a) `cp` the normalised doc to `specs/spec-<slug>-v0.md` in the plugin repository and land it there
by PR; (b) delete the planning doc from the TAP checkout in its own docs-tier PR (`No-issue:` or
`Part-of:` the plugin's epic) — never leave that checkout dirty, and never let the deletion ride an
unrelated core PR. No redirect stub at the old path; history is in git.

| # | Check | Fail looks like |
| :---: | --- | --- |
| a | Required sections (`create-plugin-spec` Step 2): Plugin Identity (four rows), Philosophy, Goals table, Requirements table, per-requirement sections with two-line metadata and ACID tables | Ad-hoc metadata block; missing Goals; a `Status:` at document level |
| b | RIDs `req-<slug>-<noun>`, unique, kebab-case; ACIDs `req-<slug>-<noun>-<n>` | Duplicates, missing prefix |
| c | Statuses ∈ Proposed · Approved for Development · In Development · Implemented · Verified · Backlog | `Draft`, `Pre-Plugin Planning` |
| d | Identity table holds only slug, display name, description, kind | Dist, entry point, repo, dev workspace restated |
| e | Planning artifacts removed: `Strategic Check`, `Initial Implementation Outline`, `Open Questions` tail (fold each into its requirement's Notes) | Any of them present |
| f | Concrete requirements, testable ACs, no "we'll figure it out" in normative text | Hand-waving |

## Step 1: Where does the plugin live? (ask; never assume)

Before creating anything, ask the author in one batch:

- **Host and owner**: which GitHub organisation or user (or other forge) owns the repository. Never default
  to the organisation that develops TAP core.
- **Repository name**: convention is the dist name, `<slug-dashed>-tap` (`git-serious-tap`, `aws-core-tap`).
  The repo name is not identity (`req-tap-plugin-arch-identity-4`), so an owner may choose otherwise; record
  the choice.
- **Visibility**: public or private.
- **Does it already exist?** If yes, work in it; if no, creating it is an outward-facing action — show the
  exact plan (owner, name, visibility, default branch, first-wave files) and create it only on an explicit yes.
- **Which CI the owner runs.** TAP offers a reusable per-repo plugin CI the owner may call (Step 10); any
  other CI, code review or scanning is the owner's own plumbing and this skill does not assume it. **If the
  owner is `unified-systems-com`, invoke [`unified-systems-plugin-conventions`](../unified-systems-plugin-conventions/SKILL.md)
  during the bootstrap wave** — that skill holds this organisation's plumbing (review shims, plugin-ci
  caller, scanner configs, DCO, release) so it never leaks into the owner-neutral steps here. Another
  organisation supplies its own equivalent.
- **Does the plugin run a third-party binary** (zizmor, Grype, Syft, anything it does not write)? If yes, the
  spec needs a binary requirement and Step 6b is the process; ask now, because the route decides what the
  spec says.
- **Does this plugin need to run in a FIPS-mode TAP deployment?** Most authors will say no, and that is
  fine: the manifest still declares a `[fips]` posture (the contract is declare-vs-decide, and absent is
  undeclared, not compatible), but you declare what the validator observes and skip the analysis. See the
  opt-out path in Step 6.
- **Where the development workspace is.** Plugins are developed against a TAP session: `spawn-session.sh
  <label> --from <record> --dev-plugins <slug>` clones the plugin repository into `_dev-plugins/<slug>/` in
  the worktree and flips its install source to editable. Confirm the author has, or wants, such a session.

The org ruleset (where one exists) applies the moment a repository is created — the default branch is
PR-only and force-push is refused — so the first commit to `main` is the bootstrap (`README.md`, `LICENSE`,
`.gitignore`) and everything else arrives by PR.

## Step 2: The identity chain — derive, never author

All four must agree; the pre-boot conformance gate fails closed otherwise (`req-tap-plugin-arch-identity`):

| Item | Value | Note |
| --- | --- | --- |
| Slug | `<slug>` (snake_case) | The one identity: manifest `slug` == entry-point key == namespace segment |
| Dist | **`<slug-dashed>-tap`** (PEP 503) | The pre-2026-08-26 `tap-plugin-<slug>` prefix is legacy: gates accept it with a warning, never emit it. `tap/plugin_identity.py:dist_name_for_slug` is the derivation |
| Import namespace | `tap_plugin.<slug>` | PEP 420: **no** `tap_plugin/__init__.py`, so dists share the namespace |
| Entry point | `<slug> = "tap_plugin.<slug>.apps:<Slug>Config"` | Under `[project.entry-points."tap.plugins"]` |

## Step 3: Repository layout (the standalone shape)

The repository root holds packaging and test collection; the **runtime package** is `tap_plugin/<slug>/` and
is the only thing that ships in the wheel. Tests, boot records and GRIFT live **inside** the package so they
ride the wheel and run against any install (`pytest --pyargs tap_plugin.<slug>`). Reference: any current
plugin repository (zizmor-tap is the cleanest leaf).

```text
<repo>/
  pyproject.toml            # dist, entry point, hatch-vcs (template below)
  __init__.py               # pytest collection MARKER for this project dir (comment only; ships in no wheel)
  README.md  LICENSE  .gitignore
  specs/spec-<slug>-v0.md   # the spec (NOT in the wheel)
  .github/workflows/        # Step 10 — the owner's CI and review callers
  tap_plugin/               # PEP 420 namespace — NO __init__.py here
    <slug>/                 # the runtime package
      __init__.py           # docstring only
      apps.py               # one TapPluginConfig subclass; registrations in ready()
      tap-plugin.toml       # the manifest
      py.typed
      boot/ci.boot.json     # the in-package `ci` record (req-boot-bootstrap-ci-record)
      models/  edges/  grift/  migrations/  static/<slug>/  templates/<slug>/  panels/  collectors/  domain/
      tests/                # the plugin's own tests, IN the wheel
```

`.gitignore` minimum: `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `dist/`,
`*.egg-info/`.

**`pyproject.toml` template** (hatchling + hatch-vcs; the version is VCS-derived, never hand-set):

```toml
# Identity chain (pre-boot conformance gate enforces agreement):
#   slug = "<slug>"  ·  distribution = "<slug-dashed>-tap"  ·  import namespace = "tap_plugin.<slug>"
#   entry-point key = "<slug>"
[project]
name = "<slug-dashed>-tap"
description = "TAP <Display Name> plugin — <one line>."
requires-python = ">=3.14"
dynamic = ["version"]
dependencies = []                    # Tier-0 RUNTIME deps (Step 6); other plugins by their dist name

[project.entry-points."tap.plugins"]
<slug> = "tap_plugin.<slug>.apps:<Slug>Config"

# The plugin's OWN dev closure (PEP 735), so its suite runs in a bare checkout. Never installed by boot.
[dependency-groups]
dev = ["pytest>=8.3", "pytest-django>=4.9", "factory-boy>=3.3"]

[build-system]
requires = ["hatchling", "hatch-vcs"]
build-backend = "hatchling.build"

[tool.hatch.version]
source = "vcs"

[tool.hatch.version.raw-options]
fallback_version = "0.0.0"

[tool.hatch.build.targets.wheel]
only-include = ["tap_plugin/<slug>"]
```

Never add `root = "../.."` (a retired monorepo artifact) and never author a version.

## Step 4: Core files

- `tap_plugin/<slug>/apps.py` — one `TapPluginConfig` subclass. No `name`/`label`/`verbose_name`: `name` is
  derived from the module path, `label`/`verbose_name` from the manifest. Collector and panel-type
  registrations go in `ready()`, imported inside it.
- `tap_plugin/<slug>/tap-plugin.toml` — per `spec-tap-plugin-manifest-v0.md`: `manifest_version`,
  `plugin_version` (the bare number, `0.1.0`; never `v0.1.0`), `requires_tap` (the core floor the plugin is tested against), `slug`, `name`,
  `description`, `depends_on` (Step 6), `[fips]`, `[models]`, `[edges]`, `[grift]`, `[[boot.records]]`.
  Class paths use `tap_plugin.<slug>.…`. **`[fips]` is required** (`spec-fips.md`): a pure-Python plugin with
  no crypto deps declares `status = "compatible"`; a non-validated provider declares
  `status = "uses-nonvalidated"` with a `reason`. Absent is undeclared, not compatible. Authors who opted out
  of FIPS in Step 1 declare whatever `validate_plugin`'s `crypto-providers` check reports and move on.
- `tap_plugin/<slug>/boot/ci.boot.json` — the `ci` record (Step 8).
- `tap_plugin/<slug>/migrations/__init__.py` — empty; `tap_plugin/<slug>/tests/__init__.py` — empty.
- Root `__init__.py` — the pytest collection marker, comment only (copy a sibling's).
- Root `README.md` — what this plugin owns, what lives elsewhere, what to read first, how to stand it up.
  Keep it true as the plugin grows; a stale README is spec drift.

Every requirement in the spec that lands flips to `Implemented` in the same change.

## Step 5: Models, edges, pages, panels

**Every model goes through `add-model` and every edge through `add-edge`, one at a time. No exceptions.** Do not write a generator, script or template that emits models or edges in bulk, and do not copy them from another plugin and rename them. Both skills derive each type from the BaseModel and edge contracts. A generator derives from whatever it was copied from. A stub generator built from `aws_core`'s model shape copied its `configuration` field, which holds raw boto3 responses in `aws_core` and nothing at all in the copies, onto about 45 models across six plugins. Removing it took six PRs.

- Models: the [`add-model`](../../../tap_grid/skills/add-model/SKILL.md) skill, one per model; re-export via
  `tap_plugin.<slug>.models`. Every TAP-managed type declares `DEFAULT_DIMENSIONS` per the spec's default
  dimensions table (a dimension-less type is a design error to justify in the spec).
- **Every model declares how one of its rows is found again**: `NATURAL_KEY` naming the constituting
  properties, or `KEYLESS` with a reason (`req-grid-entity-natural-key`). This is not optional and it is not
  cosmetic — `resolve_identity` **refuses** a ref to an undeclared type ("undeclared is never keyless"), so a
  collector cannot address its own nodes until this is done. `KEYLESS` is not a safe default: a keyless ref
  mints a new node **every run**, so a re-collect duplicates rather than re-observes. Judge each type; the
  declared names are **payload field names**, because the generated search reads them off the payload.
- **A key may only rest on facts the model carries.** If identity depends on something computed in the
  collector — a host, a case fold, a normalized form — the generated search cannot filter it, and a second
  spelling mints a second node behind an unchanged edge, stranding a row. Put the fact in a column and key on
  the column; keep the reported value beside the canonical one when they differ. Node DIMENSIONS are not an
  escape hatch: the search ignores them on purpose (`req-grid-entity-natural-key-10`). Ruled 2026-09-20 on
  `tap-plugin-github-core#164` / `#165`; the reasoning is in the `add-model` skill's delete-tree section.
- Edges: the [`add-edge`](../../../tap_grid/skills/add-edge/SKILL.md) skill; slugs `<ACTION>_<OBJECT>__<slug>`
  (the edge-naming guard rejects bare verbs).
- Pages and panel types: every one already has a requirement in the spec (`req-<slug>-page-*`,
  `req-<slug>-panel-*`); [`add-page`](../../../tap_web/skills/add-page/SKILL.md) / [`add-panel`](../../../tap_web/skills/add-panel/SKILL.md)
  fill it, they do not create it. Templates changing Tailwind classes need `/tailwind-rebuild`.
- Icons: `spec-grid-icon.md`; every `ENTITY_ICON` has an SVG at `static/<slug>/icons/<key>.svg`.

### Dimension vocabulary — who owns a key

A dimension key is **neutral** if more than one plugin will ever filter on it, and **plugin-namespaced** if
only that plugin gives it meaning. Four rules, each of which has been broken in this fleet:

- **Dotted, namespaced by VOCABULARY, not by plugin slug.** `github.surface`, `git.host`, `zizmor.scanner_version`.
  Bare keys (`cloud`, `compliance`) and underscore keys (`aws_account`; core's own `tap_cares` until it became `tap.cares`) are strays.
- **Never stamp a vocabulary you do not own.** A plugin writing another's namespace onto its own nodes —
  `zizmor` stamping `github.*`, `github_core` stamping a bare `compliance` — is the same defect as deriving
  another plugin's identity: the writer asserting someone else's meaning.
- **Never duplicate the entity type as a dimension value.** `git.object: repository` on
  `git_core__git_repository` is the same fact twice, with nothing reading it and the copy already drifting
  (a fourth value exists that the owner never declared).
- **Shared / neutral types are the ones that must not carry a forge-specific vocabulary.** One repository is
  two nodes: the neutral `git_core__git_repository` and the forge's own hosting record. Another forge's
  plugin will mint the SAME neutral type, so a vocabulary stamped there by one forge makes the type
  unqueryable across forges.
- **Query a key by bracket, never by dotted path.** `n.dimensions["git.host"]`, not `n.dimensions.git.host`:
  the dots in a key are part of the name, and the dotted path reads them as nesting and returns a silent
  zero until tap#781 turns it into an error (`spec-grid-dimension.md`, `req-grid-dimension-query-form`).
  Every query in a spec, a page bundle or a test uses the bracketed form.

### The `dcom` axis — say what KIND of fact a node is

`dcom` (`unified-systems-com/dcom-tap`) is the design / configuration / operation axis, and a plugin inherits
it by declaring `dcom` in `depends_on` and stamping one value, or none, per type. Absence is the third state;
there is no "unknown" sentinel.

It is worth adopting for a reason beyond tidiness: **only facts derived from `configuration` can go stale,
because only configuration changes, and facts derived from an `operation` never go stale.** That is the same
distinction a reconcilable type has to make anyway — `github_core` arrived at it independently and called it
shapes A, B and C — so stamping the axis makes "which of my types can be reconciled" derivable from a
declaration instead of a judgement re-made in each plugin's docstrings.

The plugin's own spec gains a dcom section listing every node and edge type with its value or its exemption.

## Step 6: Dependencies and configuration (hard rules)

- **No plugin config in core infrastructure** (`req-tap-plugin-arch-runtime-4`): not in compose, not in
  core settings. Plugins self-configure through plugin-owned mechanisms (secrets under `TAP_SECRETS_ROOT`).
- **Core never names your plugin** (`req-tap-plugin-arch-core-names-no-plugin`; AP-18, AP-23, AP-24 in
  [`specs/spec-tap-antipatterns.md`](../../../specs/spec-tap-antipatterns.md)). Your routes are Pages in your own
  bundles, your links are your panels' config, your exemptions and dispositions live in your repository, and you
  reuse pages and panels only of plugins in your `depends_on`. **If your plugin needs core to know about it, stop
  and ask the author for a generic mechanism** that any plugin declares and core reads; do not add your slug, type,
  route or a row about you to a `tap_*` file. The `core-names-no-plugin` guard fails a core change that does.
- **No new third-party dependency without the author's explicit approval.**
- **FIPS — two paths, chosen in Step 1.** *Opted out (most authors):* run `validate_plugin --strict`, declare
  in `[fips]` exactly what its `crypto-providers` check reports (`compatible` when it finds nothing;
  `uses-nonvalidated` naming the providers with reason "not targeting FIPS deployments" when it does), and
  add the `fips_waivers` entry the check derives for your own `ci` record so that stack boots. Nothing else;
  a FIPS-mode operator who later wants your plugin does the waiving on their side. *Targeting FIPS
  deployments:* check every dependency before adding it (`spec-fips.md`) — bundled-OpenSSL wheels and
  non-OpenSSL crypto (`ring`/`aws-lc-rs`, `libsodium`, Go binaries, JVMs) run silently non-FIPS; prefer the
  system-OpenSSL build or a validated equivalent, and declare honestly when unavoidable.
- **Three tiers** (`req-tap-plugin-arch-dependencies`): Tier 0 package deps in `pyproject` `dependencies`
  (other plugins by dist name, e.g. `"github-core-tap"`; a dependency still published under a legacy
  `tap-plugin-<slug>` name is referenced by that name until it renames). Tier 1 load order in the manifest
  `depends_on` — if you `from tap_plugin.<other> import …`, declare it with a `note`; the pre-boot gate fails
  closed on an undeclared import. Tier 2 data order (you read nodes another collector produced) is
  profile-explicit, never a `depends_on`.
- **Tier 1b — vocabulary references are also a `depends_on`, and nothing enforces it yet.** Naming another
  plugin's entity type as a *string* (an `.edge.json` `sources`/`targets` entry, a model's
  `OUTBOUND_EDGES`/`INBOUND_EDGES` `nodes[].type`, a GRIFT `entity_type`) is a dependency with no import.
  `validate_plugin` scans Python imports only (`tap_plugins/validate/service.py:924` →
  `plugin_deps.scan_observed_imports`) and the pre-boot gate shares the blind spot (`unified-systems-com/tap#466`),
  so you are the control. First ask whether the reference is wrong — a closed list of a peer's vendor types
  usually is: (1) prefer a substrate type both sides can target (`identity_core__oidc_issuer`, not
  `aws_core__aws_iam_oidc_provider`); (2) if the end is genuinely open, omit that side and explain it in the
  description (`AFFECTS_RESOURCE__fedramp_20x_ksi`); (3) only then a closed foreign list, declared here with a
  `note` naming it a vocabulary dependency. Worked example: `unified-systems-com/github-core-tap#148`.

## Step 6b: A third-party binary the plugin runs (when Step 1 said yes)

A binary the plugin invokes is a dependency like any other: it has to be pinned, bumped, listed in an SBOM and
accounted for in the crypto posture. The route you can take decides how much of that is automatic. Read it in
this order; the first row that fits wins, because **we adopt a tool's own distribution and never roll our own**.

| The tool is published as | Route | The pin lives in | Renovate sees it through | An SBOM lists it through |
| --- | --- | --- | --- | --- |
| A PyPI wheel carrying the binary (zizmor) | **A** | `pyproject.toml`: `dependencies = ["tool==X.Y.Z"]` | the fleet preset's `pep621` manager | the wheel's declared requirements, `pkg:pypi/tool@X.Y.Z`, in the plugin's attested release SBOM |
| A release archive only, no PyPI wheel (Grype) | **B** | `tap_plugin/<slug>/binary.json` | a regex custom manager in the repo's `renovate.json5` | **nothing today**: see the gap below |
| A container image | **C** | the image digest | the dockerfile or compose manager | not designed; record it as a Backlog requirement and wait for sidecars |

**Route A.** Pin `tool==X.Y.Z` exactly (a range is a defect). The collector finds the binary with
`shutil.which`, runs `<tool> --version`, and refuses before doing any work when the version is not the pin;
every run and every finding carries the version that ran. Hand it a scrubbed environment, a fixed argument
list with no shell, a timeout and a per-run scratch directory. Declare `[fips]` honestly (a Rust or Go binary
is `uses-nonvalidated`). The requirement and its criteria are `req-zizmor-binary` in zizmor-tap's spec. The
wheel's own embedded SBOM (PEP 770) is not read by the pinned Syft (observed 2026-09-02, anchore/syft#737); the
spec says the release lane merges it (tap#302), and whether that landed has not been checked here.

**Route B**, step by step. Each step is a requirement or an acceptance criterion in the plugin's spec, because
"it is in the code" is not a control:
1. **A pin file, with a schema.** `binary.json`: the version, and per platform the archive URL, its `sha256`,
   and the `binary_sha256` of the executable inside it. A `description` on the top level and every entry. The
   loader checks each URL against the version, so a URL cannot drift from it, and it fails loud on anything
   else. Never type a digest: a tool copies it from the release's own published checksums file and re-checks
   it against the downloaded archive.
2. **An installer, run by an operator, never during a scan.** Standard library only. It refuses a digest
   mismatch; it refuses an archive carrying a link, a device, an absolute path or a `..` segment even when the
   digest matches the pin; it extracts one named member with a size cap; it replaces and repoints atomically;
   and it counts an already-installed binary as installed only when its digest equals `binary_sha256`, so a
   replaced file does not survive a reinstall.
3. **The home and the settings are operator files, never read from the grid.** A path or a setting on a
   user-editable node would let anyone who can edit the node point the collector at another binary, and the
   version gate cannot catch it because a fake prints the right version. The scanner node may record the
   path for readers and must never use it.
4. **Observe the real binary before writing a parser for it.** Run it in a container, read-only and with no
   network, and put what it printed in the spec (`--version`, any status or JSON shape you will parse). A parser
   written from the documentation alone is a guess.
5. **A version gate in the collector**, as in route A, reading `<home>/bin/<tool> --version`.
6. **`[fips]` is declared honestly, and the spec says nothing verifies it.** An out-of-band binary is neither
   a shipped file nor a declared dependency, so the crypto-BOM check cannot see it.
7. **Renovate.** Put a regex custom manager in the repository's `renovate.json5` over the pin file
   (`github-releases`, the tool's repository as `depNameTemplate`, semver), and give the repository the
   `tap-plugin` topic so the fleet's bot discovers it. Add a test that the manager's regex matches the shipped
   pin file. Renovate can move only the version: it cannot compute digests, and the fleet allows one
   post-upgrade command, so the bump PR is red until the pin tool rewrites the digests. That red PR is the
   intended state, not a defect. Renovate's own option table marks `customManagers` as mergeable, so the file
   adds to the fleet preset's managers; that is read from source, not shown by a run.
8. **Tests that run anywhere.** Plain `unittest` over stdlib-only modules, archives built in memory, every
   download a fake. Seed a defect into each safety check and watch a test fail; a green suite that cannot fail
   proves nothing.
9. **A sandbox, when it exists.** A Landlock plus seccomp wrapper is settled in tap#858 and not built. Record
   `req-<slug>-sandbox` as a Backlog requirement that fails closed when adopted, and say which interim controls
   (scrubbed environment, argument list, timeout, output cap) apply meanwhile.

**The SBOM gap for route B, stated plainly (tap#1057).** The plugin's release SBOM is derived from the wheel
and its declared requirements; a binary an operator step installs is in neither, and images have a supplemental
mechanism that plugins do not. Until #1057 is decided, **do not claim the binary appears in any SBOM**: record
it, its version and its digests in the spec's Philosophy provenance and in the pin file, and add the
declaration the day #1057 defines one. A route-A tool does not have this gap, which is a reason to prefer it.

**Reference implementations.** Route A: zizmor-tap, `specs/spec-zizmor-v0.md` § The Pinned Binary. Route B:
grype-tap, `specs/spec-grype-v0.md` `req-grype-binary` and `req-grype-database`, and
`tap_plugin/grype/{binary_pin,installer,pin_tool,settings}.py`, as of grype-tap commit `62dfaa12` (it has no
release yet). If a second plugin takes route B, extract those modules into `tap_plugins` instead of copying
them again, and say so in the PR.

## Step 6c: A directory on disk the plugin keeps (when it needs one)

A SQLite database updated in place, a bare clone, a downloaded tool, a cache of fetched datasets: none of that
is graph data, and none of it goes in an environment variable or a directory under the runtime user's home.
Core owns the place (`tap_plugins/specs/spec-tap-plugin-data-directory.md`). Declare it:

```toml
[data_directory]
purpose = "Local copies of public datasets, refreshed hourly."   # one sentence, shown to operators
durability = "cache"        # "cache": all of it can be re-fetched; "state": something cannot be rebuilt
max_bytes = 2147483648      # the largest you expect; recorded and reported, not enforced
# executes = true           # only if the plugin runs programs from the directory
```

Then ask for the path, every time, and never build it: `tap_plugins.data_dir("<slug>")` returns the canonical
real path, and `tap_plugins.data_dir_is_ephemeral("<slug>")` says whether it is lost on a container recreate.
Do not read `TAP_PLUGIN_DATA_ROOT` and do not keep your own variable for the location. Core creates the
directory at boot; the accessor never does, and it raises `PluginDataDirectoryError` when the plugin did not
declare the table. Raise `requires_tap` to the first core release with the table, because an older core
rejects the unknown key.

- **`"state"` needs the volume.** An instance with no plugin data volume refuses to boot with a plugin that
  declares state. A plugin that only wants scratch space it never keeps uses the system temporary directory
  and declares nothing.
- **Names beginning `.tap-`, and `CACHEDIR.TAG`, are core's.** Do not create, change or delete them.
- **With `executes = true`, set the executable bit on exactly the files you run.** Without it, set it on none.
  The report lists every executable file it finds.
- **Another plugin's data is reached through that plugin's interface, never its files.** If you need what a
  plugin keeps, call a read function it publishes; do not open its directory. And **only the owning plugin
  writes its directory**: every lock and staged swap a plugin builds assumes it is the only writer. Nothing
  enforces either half, which is why both are stated here (`req-tap-plugin-datadir-sharing`).
- **Nothing is deleted for you.** Clear your own cache when you like. Removing the plugin leaves its directory
  as an orphan until an operator runs `manage.py plugin_data purge <slug>`.

## Step 7: GRIFT seed data

Per `spec-grift-v0.md`; validate against `tap_grid/schemas/grift-document.schema.json`. Entity ids from
`scripts/uuid7`, minted once. Revising content: **version bump** (new `batch_entity.entity_id`, bumped name;
node/edge ids stable) is the shipping path; `import_plugin_grift <slug> --force-batches=<id>` is DEBUG-only
dev iteration. Editing a bundle in place without either is silently ignored.

## Step 8: The `ci` boot record (in-package, required)

`tap_plugin/<slug>/boot/ci.boot.json`, named `ci` (`req-boot-bootstrap-ci-record`): the stack the plugin's
own tests run in and the one claim per-plugin CI may make — that the plugin is correct against the
dependencies it DECLARES and nothing else. Its `install` is exactly the `depends_on` closure (pinned to
released tags of each dependency, with a `note` saying so) plus the plugin itself pinned at a commit (the
consumer flips self to editable). `population` seeds the plugin's own GRIFT and only the dependency bundles
its pages mount. Deliberately excluded: every other plugin, all credentials, anything that reaches the
network. It declares `"identity": {"grid_id": "environment", "secret_key": "environment"}`: every record
carries the block and a CI stack takes both from its environment (`req-tap-bake-identity-declared`, tap#1731).
Declare it under `[[boot.records]]` in the manifest with its `sha256`; `validate_plugin --strict`
checks that the record installs the whole closure, optional dependencies included.

## Step 9: Tests (in the package)

`tap_plugin/<slug>/tests/test_<slug>_manifest.py` runs `validate_plugin` at structure and strict levels
against `Path(__file__).resolve().parents[1]` (the package dir — resolves the same from a checkout and an
installed wheel). Add behaviour tests named for what they test (`test_<slug>_edges.py`, `test_<slug>_pack.py`),
building collectors via `__new__` where a credential would otherwise be needed. Do not re-implement what the
validation system already checks.

## Step 10: CI wiring (owner-specific; first PR wave)

TAP assumes nothing about the owner's CI, code review or scanners; wire whatever the owner runs (Step 1).
The one piece TAP itself offers is its **reusable per-repo plugin CI** (`req-tap-plugin-extdev-repo-ci`): a
thin `.github/workflows/ci.yml` that calls `<tap-core-owner>/tap/.github/workflows/plugin-ci.yml@<sha>` with
`plugin_slug` and a read-only PAT the owner provides for fetching the core harness; the calling job grants
`permissions: {contents: read, security-events: write}` (the workflow's SARIF upload job needs the second, and
GitHub refuses the whole call at startup without it — tap#772). Two independent pins:
the workflow SHA picks the validation logic; the manifest's `requires_tap` picks the core it runs against.
It boots the plugin's in-package `ci` record and runs its tests — the same gates as Step 12, on every PR.
Optional; an owner with their own CI runs the same commands there.

## Step 11: Release automation (optional — ASK, default yes for your own plugins)

release-please runs centrally from `org-bots` against any repository carrying its own config +
manifest pair — no local workflow file needed, just the two files the central job reads.
Confirmed 2026-10-08: this is already standardized fleet-wide, 24/24 plugins carry the pair;
`repo-release-please-pair` in `validate_plugin --repo` reports BOTH files absent as a WARNING,
never a failure, so anyone building their own plugin is free to decline it — but exactly ONE
file present, or either unparseable, is a FAILURE: a half-wired pair looks done from a directory
listing and isn't, so it is never treated as a lesser form of warning.

Renovate needs no per-plugin file at all: `org-bots`'s shared preset already covers every
repository fleet-wide with no config of its own (`renovate/preset.js`, spread in by
`renovate/global.js`'s `requireConfig: "optional"`) — nothing to scaffold here.

**Ask the author, every time, rather than assume either way:** "Want release-please wired up for
this plugin?" Default the recommendation to **yes** when the author is the plugin standard's own
maintainer building on the happy path; anyone else is free to say no and carry neither file;
`repo-release-please-pair` simply stays silent (warn-only) if they do.

If yes: `release-please-config.json` + `.release-please-manifest.json` — the shape every plugin
already carries (`release-type: "python"`, `packages: {".": {"package-name": "<dist>"}}`); copy
an existing plugin's pair and change the name. `validate_plugin --repo --strict` then reports
`repo-release-please-pair` as `pass`, not `warn`.

**The manifest starts at `0.1.0`, and the plugin is tagged `v0.1.0` when it lands** (Step 13).
`.release-please-manifest.json` is `{".": "0.1.0"}`, and `plugin_version = "0.1.0"` in
`tap-plugin.toml` is written bare, with no `v`, and carries the `# x-release-please-version` marker, as
every plugin's does. release-please reads the manifest as "the last release" and finds that release by
its tag, so a manifest with no matching tag has no baseline.

## Step 12: Validate, in layers

1. Structure, no Django: `python -m tap_plugins.validate_plugin tap_plugin/<slug> --strict` (inside the
   session's `web` container — never host Python).
2. Boot the `ci` record with the checkout editable: `spawn-session.sh <label> --from
   'git+<repo-url>@<rev>#ci' --dev-plugins <slug>` — this exercises the conformance gate, the reconciliation
   guard, the dependency gate and the crypto-BOM gate.
3. `manage.py plugins` in that stack: identity, surfaces, load health, both dependency directions.
4. `pytest --pyargs tap_plugin.<slug>` in that stack.

Fix every gate failure before opening the PR; they fail closed by design.

## Step 13: Land and release

Every change rides a PR to the plugin repository's default branch; the org ruleset (where one exists)
refuses direct pushes. Commit trailers name the issue (`Closes:` / `Part-of:`). Releases are immutable
`v<x.y.z>` tags. A plugin with the release-please pair (Step 11) is released by merging its release PR;
`scripts/release-plugin.sh` cuts one for a plugin without the pair, from a `--dev-plugins` workspace
(pre-release guard: `validate_plugin --strict` + the plugin's tests; PR-based landing; tag). A release
changes no boot pin — consumers bump their own records deliberately.

### Every plugin lands tagged: `v0.1.0` is part of landing it

The first landing is not finished until the default-branch commit that carries `plugin_version =
"0.1.0"` and (with Step 11's pair) `.release-please-manifest.json` `{".": "0.1.0"}` has the immutable
tag `v0.1.0` and a published GitHub Release. The Release is also what starts the repository's tag-push
workflows (`release-sbom.yml`). This is the one release cut by hand, because release-please has no
baseline to propose from until it exists:

```bash prompts
git fetch origin
gh release create v0.1.0 --target "$(git rev-parse origin/main)" --title v0.1.0 --notes "Initial release."
```

Run it once the landing PR has merged, with `origin/main` at the commit that carries the manifest and
`plugin_version` above, and confirm `git ls-remote --tags origin v0.1.0` shows that commit. After that,
every release is a release PR: a human merges it and the org's `release-please` job (org-bots) tags the
merge commit and publishes the Release. Never cut a later version by hand, and never advance the
manifest without the tag or the tag without the manifest.

**`scripts/release-plugin.sh` is not this path.** It is for a plugin without the release-please pair.
On a plugin that has the pair it does not move `.release-please-manifest.json`, which is how a manifest
and its tags drift apart. Read from the script; the release PR is the release. Only tags carry the `v`
(`v0.1.0`); every version field in a manifest or record is the bare number (`0.1.0`). Either spelling of
the script's argument works: it derives the tag `v<x.y.z>` and writes the bare number into
`plugin_version` (`req-dev-workspace-release-7`), and `validate_plugin` fails a manifest that carries a
`v` (`req-tap-plugin-validate-version`). Before that, the script wrote its argument as typed, which is
how `aws_core` and `vuln_mosaic` came to carry `v0.8.0` and `v0.7.0` for a month (tap#1198).

Why this is a step and not an option: with no tag, release-please has no baseline and proposes the
plugin's entire history as its first release, and a manifest that drifts from the tags makes it propose
a version that already exists. A 2026-11-05 audit of the plugin fleet found 7 plugins at manifest
`0.1.0` with no tag at all, and 6 whose manifest was behind, or ahead of, their latest tag after
releases were cut by hand. This step prevents both.

## AI affordances (before the PR)

Ask two questions about what you just built (owner ruling 2026-12-07; roster
[tap#1870](https://github.com/unified-systems-com/tap/issues/1870)):

- **Use and operate (priority a):** what would an agent need to read to help someone use this, or to run the
  product built on it?
- **Manage and diagnose (priority b):** what would an agent need to read to manage this on a running instance, or
  to tell why it failed?

Development on TAP from within TAP is a distant priority c: note it only when it is obvious. List each candidate
in the PR body: the question, the data it needs, the owning app or plugin, the capability, the priority. "None" is
a fine answer, and it goes in the PR body only. Then draft the same rows for the owner's roster and post them only
on the user's yes: tap#1870 for work on TAP and unified-systems-com plugins, or wherever another owner tracks such
things (ask; never post another organisation's design to ours). Do not build one unasked:
[`create-ai-affordance`](../../../tap_ai/skills/create-ai-affordance/SKILL.md) is the build path, and it starts
from written user questions.

## Step 14: Spec back in sync

Flip every implemented requirement to `Implemented`; head the design-time Model catalog / Edge types
sections "Superseded by the manifest as of v<x>" and keep only rows that record a decision
(`create-plugin-spec` Step 2). Spec drift is a bug.
