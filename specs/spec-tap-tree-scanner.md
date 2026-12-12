# Tree-Scanner Substrate

## Philosophy

TAP has a handful of build-time **tree-scanners** — they read the first-party source with
Python's `ast` module and flag things: ungated privileged sinks (`authz_coverage`), direct
ORM writes outside the service layer (`direct_write_coverage`), malformed log-site tokens
(`logging`), plugin-dependency mismatches (`plugin_deps`), ungated service-gateway
functions (`service_gateway`).

They all do the same low-level work — walk the files, parse each one, figure out a
decorator's name, track which function or class you're currently inside — and today each
one re-rolls that work by hand. `_decorator_name` is written **twice** already, with two
different return types; the scope-stack walk got copy-pasted from one scanner into another;
there are five separate "for each `.py`, parse it" loops.

This spec says: that low-level work lives in **one** place, and scanners build on it.

The reason to bother isn't tidiness — it's correctness. When two security guards each carry
their own decorator-resolution and the two drift apart, one of them is quietly wrong, and
"quietly wrong" in a guard means a gap that still shows green. One shared substrate is one
place to get it right, and every scanner inherits the fix.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Parse Layer | Every tree-scanner parses through the same shared primitives. |
| 2. | No Drift | Decorator / scope / call-name resolution is written once, not per scanner. |
| 3. | Pre-Boot, No Deps | Stdlib `ast` only; runs before Django is loaded. |
| 4. | Safe To Consolidate | Migrating a scanner onto the substrate does not change what it flags. |

## Design notes (honest — not a fresh survey)

This is internal plumbing, so this isn't an external prior-art pass. The substrate is the
Python standard library `ast` module (the `NodeVisitor` pattern). Richer options exist and
are deliberately **not** adopted: `libcst` (lossless CST, aimed at rewriting), `astroid`
(pylint's inference engine), and `Semgrep` (external pattern engine). Stdlib `ast` is enough
for "find and flag," adds no dependency, and runs pre-boot — the same reasoning
`authz_coverage.py` already records for choosing an in-house scanner over Semgrep.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-tree-scanner-substrate | [Shared Scan Substrate](#shared-scan-substrate) | Proposed | The parse/decorator/scope primitives live in one module (`tap/source_scan.py`) |
| req-tap-tree-scanner-single-shape | [Scanners Compose It, Don't Re-Roll](#scanners-compose-it-dont-re-roll) | Proposed | A scanner builds on the substrate; it doesn't re-implement parsing |
| req-tap-tree-scanner-preboot | [Pre-Boot, Dependency-Free](#pre-boot-dependency-free) | Proposed | Stdlib `ast` only; runs pre-boot, registry-independent |
| req-tap-tree-scanner-consolidation | [Consolidation Worklist](#consolidation-worklist) | Proposed | The current duplication, and the rule that migrations don't change what a scanner flags |
| req-tap-tree-scanner-scope | [Scope Is Decided Below The Root](#scope-is-decided-below-the-root) | Implemented | Exclusion and skip predicates see the path from the scan root down; an absolute path is refused; an empty walk raises |
| req-tap-tree-scanner-memo | [Derivations Are Reused Only On Identical Inputs](#derivations-are-reused-only-on-identical-inputs) | Implemented | The traceability derivations are kept once per process and reused only while every input file's bytes are unchanged |

---

### Shared Scan Substrate
----
RID: `req-tap-tree-scanner-substrate`

Status: `Proposed`

The shared parsing primitives live in `tap/source_scan.py` — already the home of
`first_party_source_roots()`, `CallSite`, and `CallsiteIdentity`. This adds the parsing
mechanics that scanners currently hand-roll:

- **A file/parse driver** — walk the first-party `.py` files, parse each once, hand back
  `(path, tree)`. One loop, not five.
- **Decorator resolution** — turn a decorator node (`@x`, `@x(...)`, `@a.b.c`) into its
  name, and a `has_decorator(node, names)` helper. This replaces the two `_decorator_name`
  functions (in `authz_coverage.py` and `service_gateway.py`, which return `str | None` and
  `str` respectively).
- **Call-name resolution** — the called function's name from a `Call` node (`foo(...)`,
  `x.foo(...)`). This replaces `authz_coverage.py`'s `_call_name`.
- **A scope-stack visitor base** — a `NodeVisitor` subclass that tracks the enclosing
  `def`/`class` qualname as it walks, so a scanner overrides `visit_Call` and just reads the
  current qualname. This replaces the copy-pasted scope walks (`authz_coverage` →
  `direct_write_coverage`); the callsite anchors (`spec-tap-callsite-identity.md`) already
  need this same walk.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-substrate-1 | One Home | Proposed | The shared parse/decorator/call-name/scope primitives live in `tap/source_scan.py`. | |
| req-tap-tree-scanner-substrate-2 | The Four Mechanics | Proposed | The substrate provides a parse driver, decorator resolution, call-name resolution, and a scope-stack visitor base. | |

---

### Scanners Compose It, Don't Re-Roll
----
RID: `req-tap-tree-scanner-single-shape`

Status: `Proposed`

A tree-scanner builds on the substrate instead of re-implementing parsing. A scanner
overrides the shared visitor and reads the shared helpers; it does not call `ast.parse`
itself, write its own `_decorator_name`, or re-derive an enclosing-scope walk. Adding a new
scanner means composing the primitives, not copying another scanner's boilerplate.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-single-shape-1 | No Re-Rolling | Proposed | No tree-scanner carries its own parse loop, decorator resolver, or scope walk once the substrate exists. | |
| req-tap-tree-scanner-single-shape-2 | New Scanners Compose | Proposed | A new scanner is written by composing the substrate's primitives. | |

---

### Pre-Boot, Dependency-Free
----
RID: `req-tap-tree-scanner-preboot`

Status: `Proposed`

The substrate uses only the standard library `ast` module — no `import-linter`, `libcst`,
`astroid`, or `Semgrep` — and runs **pre-boot**, independent of Django's app registry, the
same as `first_party_source_roots()` and `discover_guards()`. That is what lets the scanners
run inside the pre-boot gate and at pytest collection time, before settings and apps load.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-preboot-1 | Stdlib Only | Proposed | The substrate adds no third-party dependency; it uses stdlib `ast`. | |
| req-tap-tree-scanner-preboot-2 | Runs Pre-Boot | Proposed | The substrate runs before `django.setup()`, independent of the app registry. | |

---

### Consolidation Worklist
----
RID: `req-tap-tree-scanner-consolidation`

Status: `Proposed`

This records the current duplication and the one rule that governs removing it: a migration
must not change what a scanner flags.

#### The worklist
Migrate onto the substrate:

- `tap/authz_coverage.py` — `_AuthzVisitor` (scope walk), `_decorator_name`, `_call_name`.
- `tap/direct_write_coverage.py` — `_DirectWriteVisitor` (scope walk copied from authz).
- `tap/logging.py` — the log-site scanner's file/parse loop.
- `tap/plugin_deps.py` — its parse loop.
- `tap_grid/guards/service_gateway.py` — its own `_decorator_name`, its `tree.body` loop.

Duplication to remove: two `_decorator_name` implementations, one copy-pasted scope walk,
five separate parse loops.

Consolidated onto the substrate since the worklist was recorded:

- Exclusion sets + out-of-scope predicates (landed 2026-08-22): `DEFAULT_EXCLUDE_DIRS` /
  `is_excluded_dir()` / `default_out_of_scope()` in `tap/source_scan.py` replace six
  hand-copied `_EXCLUDE_DIRS` variants (secret-leak, secret-pattern, known-dupes,
  secrets-root, record-site, the JSON naming scanner — whose variant was missing
  `tap_secrets`) and three copy-pasted tests/migrations predicates (authz, direct-write,
  credential-bind; authz adopted the standard migrations skip, verified no-op).
  `iter_parsed_sources` honors the shared set. Set-diff per
  req-tap-tree-scanner-consolidation-2: zero differences across 2,871 captured rows —
  flagged sets AND walked sets identical.

- ORM write-shape vocabulary (landed 2026-08-22): `MANAGER_WRITES` / `TERMINAL_WRITES` /
  `orm_write_target()` in `tap/source_scan.py` — one write-shape grammar for
  `tap/direct_write_coverage.py` and `tap_auth/credential_bind_coverage.py`, which had
  drifted (`update_or_create` in one, `aupdate_or_create` in neither); consumers keep
  their own model-resolution. Verified behavior-preserving by set-diff per
  req-tap-tree-scanner-consolidation-2 — with the one *intended* vocabulary change
  (the two `*_or_create` additions) confirmed to flag nothing new on the current tree.

#### Behavior preservation (the load-bearing rule)
A migration MUST NOT change what any scanner flags. The check is the scanner's
**flagged/measured set before == after** — not merely "the tests pass." These are security
guards: one that silently flags *fewer* things still passes its own tests while quietly
weakening a boundary. So the migration is verified by snapshotting each scanner's output set
on the pre-refactor tree, refactoring, and asserting the sets are identical — alongside the
guard suite staying green and `black`/`ruff`/`mypy` clean.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-consolidation-1 | Worklist Recorded | Proposed | The scanners to migrate and the duplication to remove are named. | |
| req-tap-tree-scanner-consolidation-2 | Behavior-Preserving | Proposed | Each migration leaves the scanner's flagged set identical (before == after), verified by set-diff, not only by a green suite. | |
| req-tap-tree-scanner-consolidation-3 | Duplication Removed | Proposed | After migration there is one decorator resolver, one scope walk, and one parse driver. | |

---

### Scope Is Decided Below The Root
----
RID: `req-tap-tree-scanner-scope`

Status: `Implemented`

What a scanner reads is decided by the tree being scanned, never by where that tree happens to sit on disk.

#### Status Details
Implemented 2026-09-17 for tap#501. The shared exclusion check and `default_out_of_scope` used to test directory names against the **absolute** path. So a checkout under `.claude/worktrees/`, a plugin installed under `.venv/`, or any repo beneath a directory named `tests` or `migrations` had every file excluded. Every scanner built on `iter_parsed_sources` then reported a clean result having read nothing. Measured before the fix: github_core, installed in site-packages, scanned **0 of 41** files, so `validate_plugin` and the plugin report could never observe an undeclared cross-plugin import. Locally, `implements-tag --check` reported "0 claims, all current" where CI found 11 stale.

#### Implementation
- **Scope relative to the root.** `iter_parsed_sources` hands the exclusion test and a scanner's `skip` predicate the path *as named from the root down*: the root's own directory name, then everything under it (`tap_grid/services/x.py`). Directories above the root play no part. The yielded `ParsedSource.path` stays the real path, so reporting does not change.
- **Absolute paths are refused.** `is_excluded_dir` and `default_out_of_scope` raise `ValueError` on an absolute path. The next caller that forgets `relative_to` fails loudly instead of silently mis-scoping. The rglob walkers in the guards already passed repo-relative paths and are unaffected.
- **A vacuous walk is an error.** A root that is missing, or yields no scannable `.py` after exclusion, or where every examined file fails to read or parse, raises `EmptyScanRootError`. A root whose files a scanner's own `skip` drops is fine; that is the scanner's declared decision.

Behaviour-preserving on a normal checkout (`req-tap-tree-scanner-consolidation-2`): set-diffed per consumer before and after the fix, the files read by the first-party walk, the claim/citation walk, and the authz, direct-write and credential-bind scanners were identical. The one addition is the new test module.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-scope-1 | Location does not hide the tree | Implemented | A tree beneath `.claude/`, `.venv/`, `tests/` or `migrations/` is scanned in full, and an installed plugin under `.venv` has its cross-plugin imports observed. | `tap/tests/test_source_scan_scope.py` |
| req-tap-tree-scanner-scope-2 | Exclusion still applies inside the root | Implemented | An excluded directory, `tests/` or `migrations/` *inside* a root is still skipped or out of scope. | |
| req-tap-tree-scanner-scope-3 | Absolute paths refused | Implemented | `is_excluded_dir` and `default_out_of_scope` raise on an absolute path. | |
| req-tap-tree-scanner-scope-4 | Empty walk raises | Implemented | A missing root, one with no scannable `.py`, or one where every examined file fails to parse, raises `EmptyScanRootError`; a root emptied only by `skip` does not. | All-parse-fail case added on review (Codex, #511). |

---

### Derivations Are Reused Only On Identical Inputs
----
RID: `req-tap-tree-scanner-memo`

Status: `Implemented`

A derivation over the tree that many guards share is computed once per process and reused, but only while every file it reads is byte-for-byte unchanged.

#### Status Details
Implemented 2026-12-06 for the guard-suite speed work (tap#1679). Measured before: one serial run of `tap/tests/test_guards.py` took 206 s. In it the spec corpus was parsed about 130 times (0.5 s each), and the whole first-party Python tree about 15 times (claims 6 s, spec markers 4 s, citations 6 s each).

#### Implementation
- **What is memoised.** `load_corpus`, `collect_claims`, `collect_spec_markers` and `collect_citations` in `tap/spec_trace.py`, through one memo (`_memoised`). Each keeps one slot, replaced whenever its arguments, its input list or its observations change.
- **The key is what the derivation itself observed.** Every input it consumes goes through `tap/source_scan.py`. Each directory listing its walks take (`_walk_python_root`, `spec_files`, `living_markdown`, via `note_listing`), each file read (`read_source_bytes`, `read_source_text`) and each existence check (`observe_exists`) notes its observation in a `ReadRecord` inside `recording()`: the listing's names, the file's sha256 or an unreadable marker, or whether the path exists. The held result is keyed on that record, never on a separate walk or read that could disagree with the derivation's own, and never on modification time. A hit re-observes every entry, re-taking each listing with its registered lister.
- **Conflicting observations are never held.** A path observed two ways during one derivation, such as a `Trace: non-python` payload two requirements name that appears between their checks, marks the record conflicted. The result is returned but not held.
- **Refusals still run.** A hit re-takes every listing, so a symlinked spec or an empty scan root differs from the held clean listing, and the derivation runs again and raises.
- **Held values are not exposed for mutation.** The list-returning derivations return a fresh list each call. The corpus is a frozen dataclass whose requirements are a read-only mapping.

Behaviour-preserving (`req-tap-tree-scanner-consolidation-2`). On the live tree each memoised result equals a fresh parse, and the guard results are identical before and after.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-tree-scanner-memo-1 | Reused on identical inputs | Implemented | A repeat call with unchanged inputs returns the held result without re-parsing. | `tap/tests/test_spec_trace_memo.py` |
| req-tap-tree-scanner-memo-2 | Any input change re-derives | Implemented | An edited, added or removed input file re-derives, including an edit that keeps the size and the modification time. A `Trace: non-python` payload appearing or vanishing re-derives the corpus. A file the parse failed to read, or its walk did not list, re-derives once it is back, and a derivation that observed one path two ways is not held. | |
| req-tap-tree-scanner-memo-3 | Refusals are never skipped | Implemented | A symlinked spec or an emptied scan root raises even when a result is held. | |
| req-tap-tree-scanner-memo-4 | Held results stay intact | Implemented | A caller cannot change what the next call returns: lists are fresh copies and the corpus's requirements are read-only. | |

---

## Relationship To Other Specs

- **`spec-tap-callsite-identity.md`** — the finding-identity layer (anchor / location /
  discriminator) sits *on top of* this parse layer; both live in `tap/source_scan.py`.
- **`spec-dev-validation.md`** — owns the guard harness; most tree-scanners are guards run
  via `tap/tests/test_guards.py`.
- **`spec-service-layer-boundary.md`** — its reusable boundary guard is a tree-scanner and
  is built on this substrate (`req-service-boundary-guard`).
- **`spec-tap-logging.md`** — the log-site scanner is one of the tree-scanners on this
  substrate.

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed | Requirement has been designed but not yet accepted for implementation. |
| Approved for Development | Requirement is accepted and ready to be implemented. |
| In Development | Actively being worked on. |
| Implemented | Has been written. |
| Verified | Has met the acceptance criteria. |
| Refactoring | In the process of being re-worked. |
| Deprecating | In the process of being deprecated. |
| Deprecated | No longer part of the current architecture. |
