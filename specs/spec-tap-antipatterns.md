# TAP Anti-Pattern Catalogue Specification

## Philosophy

TAP keeps being bent by the same few shortcuts. Each one is the quickest thing that works on the
day it is written: a map from ids to roles, a hardcoded route to another plugin's page, a default
that saves a declaration. None of them is hidden on purpose, and each survives because nothing
afterwards asks whether TAP already had a native form for it.

Until this spec the list of those shortcuts lived in two places that could not hold it. The
`tap-conformance-audit` skill carried a catalogue, but a skill is a procedure, not canon, and
nothing but that skill read it. The architecture rulings that name the rest lived in maintainers'
and agents' notes outside the repository, where no reviewer, guard or new contributor could find
them. tap#2068 is the cost: core had hardcoded plugin routes for seven months, held in place by a
test whose baseline cited an issue that had already closed, because "core names no plugin" was written
down nowhere a reviewer would look.

This spec is the catalogue. Each anti-pattern has a stable id, the rule it breaks, the burn that
taught it, how to find it, which layer catches it, and the TAP-native fix. The audit skill keeps
the method (how to hunt) and cites these ids; it no longer restates the rules. Where a skill and
this spec disagree, the spec wins and the skill is the bug.

The test for any suspicious construct is the one the audit has always asked: **does TAP already
have a native form for this?** A graph edge, a typed field, an enum, a dimension, a Search, a
natural layout, a core helper, a Gryphon predicate, a requirement id. If one exists and the code
built its own, that is a finding. If none exists, the finding is a demand signal for the platform.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | Canonical | Every anti-pattern TAP has paid for is written down once, in canon, under a stable id |
| 2. | Evidenced | Every entry names the burn that taught it: a commit, PR, issue or audit with its date |
| 3. | Enforced where possible | Every mechanically detectable entry has a guard; the rest name the review or audit that catches them |
| 4. | Closed loop | A fix, its catalogue entry and its guard land together, so the next occurrence fails in CI rather than in an audit |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-antipatterns-catalogue | [The Catalogue Is Canon](#the-catalogue-is-canon) | In Force | Stable AP ids, five parts per entry; the spec wins over any skill that cites it |
| req-tap-antipatterns-loop | [The Loop](#the-loop) | In Force | Fix, entry and guard in one PR; rulings go into canon, not notes; guard baselines cite an open issue |

---

### The Catalogue Is Canon
----
RID: `req-tap-antipatterns-catalogue`

Status: `In Force`

The [catalogue](#catalogue) below is the canonical list of TAP anti-patterns. Skills, reviews and
audits cite its ids; they do not restate its rules.

#### Implementation

- **Ids are stable.** `AP-<n>` is assigned once and never renumbered or reused. AP-1 to AP-17 keep
  the order the `tap-conformance-audit` skill gave its categories on 2026-09-24 (PR #798), so a past
  audit report's category numbers still resolve. An entry that no longer applies is marked
  **Retired** with the reason and stays in place.
- **Five parts per entry:** the **rule**, the **burn** (the commit, PR, issue or audit that taught it,
  with its date, cited and not reconstructed; where no such artifact records a maintainer ruling, the
  ruling itself, quoted and dated in the entry or in the requirement the entry's rule points at, and
  the entry says that no artifact exists), how to
  **detect** it, the **layer** that catches it, and the TAP-native **fix**. Layers are `guard` (a
  per-commit check in `manage.py guards` and `tap/tests/test_guards.py`), `review` (the human and AI review of a pull request), and `audit`
  (a `tap-conformance-audit` run over `origin/main`). An entry names every layer that applies.
- **The spec wins.** The audit skill (`tap/skills/tap-conformance-audit/SKILL.md`) keeps the detection
  method: patterns, slices, output format. Where its text and an entry here disagree, this spec is
  right and the skill is fixed.
- **What is not an anti-pattern** is part of the catalogue too ([below](#what-is-not-an-anti-pattern)),
  so an audit does not keep re-reporting a form that was checked and found native.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-antipatterns-catalogue-1 | Stable Ids | In Force | Every catalogue entry carries an `AP-<n>` id that is never renumbered or reused; a retired entry stays, marked Retired with its reason. | |
| req-tap-antipatterns-catalogue-2 | Five Parts | In Force | Every entry states its rule, burn, detection, layer and fix. The burn cites a commit, PR, issue or audit and its date, or, where no artifact records it, a dated maintainer ruling quoted in the entry or in the requirement its rule points at, and the entry then says no artifact exists. An entry whose rule is a requirement points at it rather than restating it. | AP-20 and AP-24 are burned by their ruling alone. |
| req-tap-antipatterns-catalogue-3 | Spec Over Skill | In Force | The audit skill cites AP ids for its categories and keeps only the method; a disagreement is fixed in the skill. | |

---

### The Loop
----
RID: `req-tap-antipatterns-loop`

Status: `In Force`

An anti-pattern found once is fixed in a way that stops it being found again.

#### Implementation

- **Fix, entry and guard in one pull request.** The change that removes an occurrence adds or
  updates its AP entry here in the same PR, and, where the pattern is mechanically detectable, the
  guard that fails the next one. A fix without its entry teaches nothing; an entry without its guard
  leaves the next occurrence to an audit months later. tap#2068 fixed four sites of AP-18, and the
  catalogue entry and the `core-names-no-plugin` guard followed in tap#2077 rather than in the same
  PR; that gap is the reason this rule exists.
- **Rulings go into canon, not notes.** When the maintainer rules on architecture ("core never names a
  plugin", "keep vocabularies open"), the ruling is written into this catalogue or into the owning
  spec, quoted, with its date. A ruling that lives only in a session's notes binds that session and
  nobody else, and AP-14 already says canon cannot cite it.
- **A guard baseline cites an open issue.** A guard that grandfathers existing occurrences in a
  baseline names, beside each entry, an open issue that will remove it. A baseline citing a closed or
  unrelated issue is how AP-18 survived: the JS route test froze its violations under tap#425, which
  had closed for a different reason. This is the policy; the check that enforces it is specified
  separately.
- **An audit finding is closed by the loop, not by the audit.** The audit reports; the fix PR carries
  the entry and the guard.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-antipatterns-loop-1 | Fix With Entry And Guard | In Force | A PR that removes an anti-pattern occurrence adds or updates its AP entry, and its guard where the pattern is mechanically detectable. | Review-held. |
| req-tap-antipatterns-loop-2 | Rulings Into Canon | In Force | An architecture ruling is recorded here or in the owning spec, quoted and dated, before anything cites it. | Review-held. |
| req-tap-antipatterns-loop-3 | Baselines Cite Open Issues | In Force | Every guard baseline entry cites an open issue that will remove it. | Policy; enforcement specified separately. |

---

## Catalogue

Examples below come from the seeding audit of 2026-09-24 unless they say otherwise; file and line
references are as of the cited revision and will drift.

### AP-1: Hidden id or name maps in layout code

- **Rule:** containment and position come from the graph. A layout or projection does not carry a
  constant mapping one entity to another (child to parent, node to cell, node to "outside") or add
  synthetic edges at run time.
- **Burn:** an instance plugin's landing layout held four id-keyed maps (`CONTAINS`, `CELLS`,
  `OUTSIDE`, `ABOVE_OVER`) and added synthetic `_CONTAINS` edges instead of drawing graph edges
  (seeding audit, 2026-09-24; catalogue added in PR #798).
- **Detect:** id-keyed object literals in projection JS; synthetic edge-type constants; coordinates
  attached to ids.
- **Layer:** audit, review.
- **Fix:** a real edge in the graph, placed by a natural layout
  (`req-viz-nested-projection-natural-layouts`), ordered by tags, group membership or an order field.

### AP-2: UUIDs used as role names

- **Rule:** a role is data (a typed field, a tag, a dimension, an edge). A fixed UUID may be
  referenced as that one node; it does not stand for "the backend account".
- **Burn:** the same landing layout held 23 UUIDs named for roles and placed nodes by them
  (2026-09-24).
- **Detect:** UUID literals in `.js`, `.py` and `.json` outside GRIFT bundles and fixtures; read each
  and ask whether it identifies one node or means a role.
- **Layer:** audit, review.
- **Fix:** select on the property that carries the role.

### AP-3: An entity id as a search selector standing in for a category

- **Rule:** a Search selects a class of node by the property that makes it special, never by
  `entity_id` standing for the class.
- **Burn:** an instance bundle selected "the placed workload" with `OR n.entity_id = "…"`
  (2026-09-24).
- **Detect:** `entity_id =` and `entity_id IN` in bundles and Search definitions.
- **Layer:** audit, review.
- **Fix:** a type, field, tag, dimension or edge; if none exists, the model is missing one.

### AP-4: Logic keyed to display text when a typed field exists

- **Rule:** order, grouping and behaviour key on typed fields, not on labels or names.
- **Burn:** Duo's account map matched the label `Global Policy` although the model has `is_global`;
  GitLab's deployment layout matched component names against a list although the model has a
  `component` enum (2026-09-24).
- **Detect:** label and name reads, `includes`, `startsWith` and anchored regexes in projection JS,
  each checked against the model's schema.
- **Layer:** audit, review.
- **Fix:** put the typed field on the node data the projection receives and key on it.

### AP-5: Bespoke re-implementations of core mechanisms

- **Rule:** use the core mechanism; if core lacks one, add it to core once and delete the copies.
- **Burn:** a hand-written grid with fit and move-subtree helpers duplicating `projectNested`; the
  same helpers copied into four vendor layouts; three tile-strip panel types each carrying an inline
  query (2026-09-24); a second URL-template engine, `row_url_template`, beside `href_template`
  (PR #786); five copies of the CSRF meta-tag reader (PR #775).
- **Detect:** helper names recurring across repos; panel types differing only by an inline query;
  template-filling code beside an existing engine; small readers repeated across files.
- **Layer:** audit, review.
- **Fix:** `projectNested` and its natural layouts for placement, a Search entity for a query, the
  existing template engine; a missing capability goes into core by a reviewed PR.

### AP-6: Uncommitted generators and positional id registries

- **Rule:** committed data has a producer anyone can find: a committed generator with a keyed id
  registry, or an export from a grid (`manage.py export_grift`, `req-grift-export`), whose batch names
  the exporter as its `source` (`tap_grid.grift.exporter:captured-snapshot`). Models and edges are
  never generated.
- **Burn:** an instance's bundles and several vendor plugins' models, edges and docs came from
  scripts in an ephemeral scratchpad with positional `ids.txt` pools, absolute paths and hand edits
  after generation (2026-09-24); PR #782 wrote "never generate models or edges" into `add-model` and
  `add-edge`.
- **Detect:** a large committed data file that is neither produced by a generator in the tree nor an
  export (its batch `source` is not the exporter's); `ids.txt`, absolute home or temp paths,
  `readline()` over an id file; models added in bulk with near-identical docstrings.
- **Layer:** audit, review.
- **Fix:** export the bundle from a grid (AGENTS.md, *Best practices for TAP*, item 10), or commit the
  generator with a name-to-UUID registry and a byte-for-byte regeneration test; build models and
  edges one at a time with `add-model` and `add-edge`.

### AP-7: A generator or join matching by display name

- **Rule:** joins across sources key on a registry key or an id, never a human-readable name.
- **Burn:** a generator built `by_name`; names collided and the generated design said one KMS key
  ran seven GitLab services (2026-09-24).
- **Detect:** `by_name` and name-keyed dict comprehensions in generators and importers.
- **Layer:** audit, review.
- **Fix:** key by the registry key or the id.

### AP-8: Copy-shaped stub residue

- **Rule:** every field, docstring and paragraph exists because this type or plugin needs it.
- **Burn:** bare `configuration` fields that no collector filled, on about 45 models across six
  plugins; one docstring repeated 19 times; a substrate's philosophy paragraph copied from a product
  plugin (2026-09-24).
- **Detect:** `configuration` and `tags` JSON fields with no writer; repeated docstrings; copied
  opening paragraphs.
- **Layer:** audit, review.
- **Fix:** delete it; derive each field from the BaseModel contract and the type's own source.

### AP-9: Free-form security-bearing blobs

- **Rule:** a JSON field whose contents decide access has a schema naming its fields.
- **Burn:** Teleport role `allow` / `deny` / `options` and Duo policy `sections` were bare
  `{"type": "object"}` (2026-09-24).
- **Detect:** object schemas with no `properties`; `JSONField`s named `allow`, `deny`, `options`,
  `policy`, `sections`, `rules`, `permissions`.
- **Layer:** audit, review.
- **Fix:** a schema with named, described fields, so the JSON lane and queries can see inside.

### AP-10: Name-keyed identity where a stable id exists, or scope is missing

- **Rule:** every type declares `NATURAL_KEY` or `KEYLESS` (`req-grid-entity-natural-key`), keyed on
  the source's stable id or on a name scoped by its parent.
- **Burn:** Duo policy, application and group keyed on `("name",)` unscoped by account, so two
  accounts' `Global Policy` would merge; a substrate plugin declared no natural key at all
  (2026-09-24).
- **Detect:** `NATURAL_KEY = ("name",)`; model classes with neither declaration.
- **Layer:** audit, review.
- **Fix:** the stable id, or `("account", "name")`.

### AP-11: Unobserved-as-empty defaults

- **Rule:** `null` means unobserved; an empty value means observed empty (`req-grid-node-observation`).
- **Burn:** a substrate's Lambda VPC id lists used `default=list` and a CloudFront origin field
  `default=dict` (2026-09-24).
- **Detect:** `default=list`, `default=dict`, `default=""`, `default=0`, `default=False` on observed
  fields, checked against what the collector fills.
- **Layer:** audit, review.
- **Fix:** `null=True, default=None`; the collector writes the empty value only when it observed it.

### AP-12: Workarounds kept after their fix landed

- **Rule:** a workaround is removed, and the plugin's `requires_tap` floor raised, in the change that
  can rely on the fix.
- **Burn:** Gryphon sentinel filters, `STARTS WITH` plus `ENDS WITH` standing in for equality, and
  two-variable paths stayed in a plugin after issues #360 and #780 were fixed, while its
  `requires_tap` floor predated both fixes (2026-09-24).
- **Detect:** issue references in comments next to a workaround, checked for closed; the known
  Gryphon shapes; the plugin's `requires_tap`.
- **Layer:** audit, review.
- **Fix:** remove it and raise `requires_tap` to the release carrying the fix, together.

### AP-13: Raw ORM graph reads that go around Search

- **Rule:** graph reads go through a Search (`req-grid-search-canonical-read`). An `orm` or `module`
  Search is sanctioned when the user chose it and its description names the missing Gryphon
  capability (ruled 2026-10-19, commit b3da46e0).
- **Burn:** PR #785 read `NESTS_UNDER` edges with `Edge.objects.filter(...)` in `tap_web/navigation.py`.
- **Detect:** `Edge.objects.` and `Entity.objects.` reads in non-test, non-migration code; module
  runners whose Search gives no reason, or that ignore deletion, `db_alias` or layer.
- **Layer:** audit, review.
- **Fix:** a Search, Gryphon first, with the reason recorded when it is not.

### AP-14: Session-local authority in canon

- **Rule:** canon cites what anyone can check: an issue, a PR, a requirement id on main, or a ruling
  quoted and dated in canon itself. A session's private register is not an authority.
- **Burn:** specs and comments cited a session's question numbers as the source of rules
  (2026-09-24). The same class let AP-18 survive: "core names no plugin" existed only as rulings in
  session notes until tap#2077.
- **Detect:** `\bQ\d+[a-z]?\b`, "per the register", "as ruled", "session … decided" in canon and code.
  A question number beside a ruling quoted and dated in canon, as in AP-19, AP-20 and
  `req-tap-plugin-arch-core-names-no-plugin`, is a cross-reference, not a finding: the quote is the
  authority.
- **Layer:** audit, review.
- **Fix:** cite an issue, a PR or a requirement id, or carry the ruling into canon (`req-tap-antipatterns-loop-2`).

### AP-15: Circular or dangling citations, and stale derived artifacts

- **Rule:** cite only what is on main; regenerate derived artifacts after the last change.
- **Burn:** PR #784 cited a PR that cited it back as authority, and shipped with traceability not
  regenerated (2026-09-24).
- **Detect:** `scripts/check-rids` (`req-docs-rid-integrity`); mutual citation in recent PR bodies;
  fragments compared against a regeneration.
- **Layer:** guard (rid integrity, traceability fragments in sync), review.
- **Fix:** cite only main; regenerate last.

### AP-16: Stale self-descriptions

- **Rule:** a bundle, panel or page description describes the current code.
- **Burn:** an instance's landing description still named a synthetic edge type and a "dashed box"
  after both were gone (2026-09-24).
- **Detect:** for each description naming a mechanism, grep the code for it.
- **Layer:** audit, review.
- **Fix:** rewrite it from the code.

### AP-17: Code in a project plugin

- **Rule:** an instance or project plugin carries data: bundles, Searches, Pages, panel configs, tags
  and layout hints (AGENTS.md, *No bespoke code in a project*). Collectors are the Python it may hold
  when the maintainer asked for one; a JavaScript layout only when written through `create-layout`.
- **Burn:** an instance plugin carried a hand-built layout (AP-1, AP-5) and bundle generators (AP-6)
  when the rule was adopted (2026-09-24, commit f3c076b9).
- **Detect:** every `*.py` outside `tests/` and every static `*.js` in each instance plugin, each read
  before it is exempted; a `migrations/` directory or model class (vocabulary belongs in a vocabulary
  plugin); a collector with no request on record; generator directories.
- **Layer:** audit, review.
- **Fix:** move the data into bundles and tags and the missing capability into its owning plugin; keep
  a layout only if it follows `create-layout`.

### AP-18: Core names a plugin

- **Rule:** no `tap_*` code, template, static file, setting, URL or schema names a plugin's slug,
  route, entity type or page (`req-tap-plugin-arch-core-names-no-plugin`). A plugin's page is a Page in
  its own bundle; its links are its own panel config. If a plugin needs core to know about it, core
  needs a generic mechanism.
- **Burn:** tap#2068 (merged 2026-12-19, closing tap#996) removed five routes to a demo plugin's pages
  pinned in `tap_web/urls.py`, a per-type map of ten plugin routes in `panel-table.js`, a FedRAMP KSI
  finding route as a silent fallback in `info-window.js`, and a link from every batch row to the
  administrivia plugin's page. They survived about seven months because the rule was not in canon, the
  only check scanned static JS alone and froze its violations in a baseline citing tap#425 (closed,
  for a different reason), the audit catalogue had no such category, and the AI review has only a
  security pack.
- **Detect:** the `core-names-no-plugin` guard; in an audit, grep core `tap_*` apps for plugin slugs,
  `<slug>__<type>` names and route literals outside core's set, classify each hit as behaviour or
  prose/fixture, and check each route for liveness (a route nothing serves is dead as well as
  misplaced).
- **Layer:** guard (`core-names-no-plugin`, plus the `tap_web.urls` prefix test; its installed-slug
  check runs against real plugins in `product-health`), review, audit.
- **Fix:** delete the name from core. The plugin declares the link on its own panel
  (`row_url_template`, `nav_rules`, `detail_page_slug`), seeds the page in its own bundle, and core
  falls back to something generic (`/object/`, plain text, an inert row).

### AP-19: A silent default where a declaration is required

- **Rule:** never infer a choice from absence. When a contract needs a choice from each component,
  require the declaration and fail loudly, naming the options, when it is missing, even if every
  plugin must be refactored. Maintainer ruling, 2026-11-25 (Q85c): "explicit config and failing loudly
  is better than silent defaults. always." A default the maintainer names himself, documented in the
  schema and the spec, is not a silent default.
- **Burn:** PR #1388 (merged 2026-11-27), the run-configuration spec: "no silent defaults: every
  component declares exactly one of CONFIG_SCHEMA (+ CONFIG_SCHEMA_VERSION) or RUN_CONFIGURATION =
  NOT_CONFIGURABLE; registration refuses neither or both". PR #1401 (merged 2026-11-29) applied it to
  the emitter self-test: "no self-test is a stated choice, never an inferred one."
- **Detect:** registration or validation that falls back when an attribute is absent
  (`getattr(cls, "X", <default>)` on a declaration), "if not declared, assume".
- **Layer:** review.
- **Fix:** make the declaration required, fail at registration with the options named, and file a
  cut-over per plugin.

### AP-20: A closed list for an open vocabulary

- **Rule:** dimension values and other vocabularies stay open; TAP's conventional values are
  documented (the dimension's description, the owning spec's table, a shared constant), never
  enforced as a bounded list. Maintainer ruling, 2026-11-24 (Q4c): "tap conventions with open lists is
  the way."
- **Burn:** the ruling quoted above, made during the dimensional reload design on whether dimension
  values should be a bounded list (2026-11-24). No issue or PR records it; the quoted, dated ruling is
  the burn (`req-tap-antipatterns-catalogue-2`).
- **Detect:** dimension declarations with a non-null `values`; enums standing in for a vocabulary that
  other plugins extend.
- **Layer:** review.
- **Fix:** leave `values` null; publish a constant and document the convention.

### AP-21: A net-new core concept where an existing model fits

- **Rule:** a new capability reuses the shape TAP already has. Emitters mirror collectors: core owns
  registration, the job, lifecycle and records; the plugin owns what it does on the wire and how it
  checks itself. Maintainer ruling, 2026-11-25: "we're not creating net-new concepts unless there's a
  really good reason."
- **Burn:** the emitter design kept growing core-side machinery (destination grants, side-effect
  declarations, transports, digests) that added up to a second framework (2026-11-25). PR #1401
  (merged 2026-11-29) built the emitter self-test as a mirror of the collector self-test instead
  (`req-tap-cares-v0-emitter-27`), and PR #1608 (merged 2026-12-04) specified actions as mirroring
  "the collector and the emitter".
- **Detect:** a design or PR adding a core concept with no counterpart named in the collector (or
  other existing) model.
- **Layer:** review.
- **Fix:** find the collector equivalent and reuse it; where none exists, state why the concept is
  needed, and default to leaving it to the plugin.

### AP-22: A shared table of component kinds

- **Rule:** no lookup table or registry of CARES component kinds (collector, emitter, action,
  receiver). Each subsystem keeps its own registry; each site that switches on kind gains a branch for
  a new kind, and each branch is tested. Maintainer ruling, 2026-12-04: "building the table is
  premature optimization."
- **Burn:** ruled while actions and receivers were being added, after a registry of component kinds
  was proposed (2026-12-04). PR #1608 (merged 2026-12-04) then added actions the ruled way, amending
  each spec that named two component kinds, site by site.
- **Detect:** a dict or registry keyed by kind names; a kind-dispatch refactor proposed ahead of the
  kind it serves.
- **Layer:** review.
- **Fix:** widen each existing site with a branch and a test; a missed site otherwise falls through to
  another kind's path silently.

### AP-23: Core records something about a plugin

- **Rule:** `req-tap-plugin-arch-core-names-no-plugin-5`, which states it and quotes the maintainer's
  ruling of 2026-11-29: core carries no plugin's entry (an exemption, a disposition, a review, an
  opt-out row).
- **Burn:** a substrate plugin's FIPS opt-outs were proposed as rows in core's opt-out table to
  unblock it; PR #1414 scoped the inventory to core and what core locks instead, and the
  plugin-carried mechanism is tap#1413 (2026-11-29).
- **Detect:** a plugin slug or plugin-owned name in a core table, baseline or settings; the
  `core-names-no-plugin` guard catches the installed-slug case.
- **Layer:** guard (installed slugs), review, audit.
- **Fix:** scope the core check to core; the plugin carries its own entry in its own repository, and
  the plugin-carried mechanism is follow-up work.

### AP-24: Reverse page reuse, or a cross-plugin slot

- **Rule:** `req-tap-plugin-arch-core-names-no-plugin-6`, which states it and quotes the maintainer's
  ruling of 2026-12-18: page reuse follows the dependency direction, and core offers no cross-plugin
  slot.
- **Burn:** that ruling, made when a FedRAMP plugin's exceptions page was built beside a compliance
  substrate's exception register, which cannot name FedRAMP (2026-12-18). No tap issue or PR records
  it; the ruling, quoted and dated in `req-tap-plugin-arch-core-names-no-plugin`, is the burn
  (`req-tap-antipatterns-catalogue-2`).
- **Detect:** a dependency's page or panel config naming a dependent plugin; a proposal for a core
  cross-plugin slot or a "consumers" field on a dependency.
- **Layer:** review (core already checks a page's slots exactly against its `USES_PANEL` edges).
- **Fix:** the dependent plugin gets its own page, which may embed the dependency's panels, and the
  two are linked.

## What is not an anti-pattern

Checked and found native; an audit does not report these:

- **Permanent GRIFT node UUIDs** referenced as that node.
- **`NESTS_UNDER` data edges** for page hierarchy: the graph carrying the fact.
- **Dimensions for environment membership.**
- **Plugin and vendor names in prose** (docs, descriptions, comments, docstrings) as opposed to logic.
- **Core's fixture plugins** (`grid_fixtures`, `gryphon_playground`, `validation_sample`) named in
  core code and tests.
- **Cross-plugin dependencies declared in `tap-plugin.toml`.**

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed |  |
| Approved for Development | Requirement is accepted and ready to be implemented |
| In Development |  |
| Implemented |  |
| In Force | Doctrine: binding on contributors and reviewers; no code claims it |
| Verified |  |
| Retired | An anti-pattern entry that no longer applies; kept with its reason |

## RID Format

`req-<application>-<specification>-<feature>-<sub-feature>`
