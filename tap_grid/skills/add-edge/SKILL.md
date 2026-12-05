---
name: add-edge
description: Add a new TAP edge type to a plugin. Use when introducing a new relationship between entity types (e.g. HAS_EVIDENCE from finding to evidence).
allowed-tools: Read Write Edit Glob Grep Bash(scripts/dc exec -T web uv run --no-sync *) Bash(scripts/uuid7 *)
argument-hint: <plugin_slug> <EDGE_SLUG>
metadata:
  tap-audience: development
---

# Add a New Edge Type

> **Skill source-of-truth.** Canonical location: `tap_grid/skills/add-edge/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_grid/specs/spec-grid-edge.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

You are introducing a new edge type that connects two entity types in the TAP graph. The edge becomes a first-class type that GRIFT can seed, the service layer can create/replace/delete, and queries (gryphon, hotlink) can traverse.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Give each relationship its own edge** (6): one specific mechanical relationship per edge type.
- **Declare vocabulary contract-first** (3): start from the `BaseModel` contract and the spec, not a neighbouring model.
- **Place and group from the graph** (7): containment from edges, arrangement from data-carried tags and typed fields.


## Authoritative Sources (read these first; do not guess from memory)

- **[`tap_grid/specs/spec-grid-edge.md`](../../specs/spec-grid-edge.md)** — Edge model, type system, source/target enforcement, dimensions on edges.
- **[`tap_grid/schemas/edge-definition.schema.json`](../../schemas/edge-definition.schema.json)** — JSON Schema for `.edge.json` files. Validate against this.
- **[`tap_plugins/specs/spec-tap-plugin-manifest-v0.md`](../../../tap_plugins/specs/spec-tap-plugin-manifest-v0.md)** — manifest registration of edge types.
- **[`tap_grid/specs/spec-grid-hotlink.md`](../../specs/spec-grid-hotlink.md)** — read this if the edge is the materialization of a JSON reference inside a hotlink-bearing field.
- **[`tap_grid/specs/spec-grid-service-write.md`](../../specs/spec-grid-service-write.md)** — `create_edge` / `replace_edge` semantics, idempotency, dimension defaults.

If a spec contradicts a pattern in code, flag it to the user — do not silently work around it.

## Step 1: Confirm the Shape With the User

**Work from the edge contract, not from examples.** Do not copy another `.edge.json`, including one in the plugin you are working on or one you just read. Derive the slug, endpoints, `property_schema` and dimensions from the specs above and from the relationship this edge records. Use existing edges only to check what you derived. A copied edge carries its neighbour's endpoints and properties whether or not they fit. An edge property follows the same rule as a model's free-form JSON field (`add-model` Step 1, item 5b): no named source, no property.

Before authoring the edge file, gather:

1. **Plugin slug** the edge belongs to (e.g. `fedramp_20x_ksi`).
2. **Edge slug** (`SCREAMING_SNAKE_CASE`, e.g. `HAS_EVIDENCE`). The slug is the canonical edge type — used in service-layer calls, GRIFT, and gryphon queries. Edge slugs should be compact semantic predicates that help `source node + edge + target node` read like a coherent sentence.
3. **Human-readable name** and **description** (one or two sentences explaining what the edge represents and when to use it).
4. **`sources` and `targets`** — list the entity-type slugs allowed at each end. Wildcard (`omit`) is permitted but should be justified; explicit lists are strongly preferred for typed plugins. **The constrain-by-default rule applies to types YOUR plugin owns.** The moment an endpoint list names another plugin's types (`aws_core__*` in a github_core edge), stop: a closed list of foreign types is a hidden cross-plugin dependency, it makes every new peer type an edit to YOUR plugin, and it is usually the wrong endpoint. Work the three-step order in "Cross-plugin endpoints" below.
5. **`property_schema`** — MANDATORY if the edge will ever carry properties; omit only for property-free edges (req-grid-edge-schema-required: properties are optional, carrying them is not — writing non-empty properties to a schema-less edge type warns today and fails closed from core 0.2.0). Use it whenever the edge carries semantically meaningful data (e.g. an enum that classifies the relationship — a `support_kind` enum is a textbook example). EXCEPTION: never declare the `hotlink` key — it is system-owned, validated centrally by the hotlink machinery, and the registry rejects schemas that redeclare it (req-grid-edge-schema-required-5). A hotlink-only edge type needs no schema at all.
6. **`default_dimensions`** — what dimensions does every new edge of this type carry? Edges should match the dimension convention of their participating entities. Dimension-less edges, like dimension-less nodes, are a design red flag.
7. **Hotlink integration** — is this edge the materialization of a JSON reference on a model? If yes, plan the `HOTLINKS` declaration on the model alongside the edge.
8. **Containment or reference?** If the far node should retire when the near node does, the *source model* lists this edge type in its `CONTAINMENT_EDGES` (`req-grid-service-delete-cascade`); otherwise it is a reference and cascade never follows it. This is a declaration on the model, not on the edge file, and not on `OUTBOUND_EDGES`. Decide it with the questions in the [`add-model`](../add-model/SKILL.md) skill's "Designing the delete tree": does the far node exist only as a part of the near one, could it have a second live parent, does the chain stop where you intend? A **rename of this edge's slug** must be carried into every model's `OUTBOUND_EDGES` and `CONTAINMENT_EDGES` that names it — `validate_plugin` (`edge-declarations`) and the boot check `tap_grid.E004` refuse a declaration that no longer resolves (Issue# 583 - tap).


**Before you rely on it, check that both endpoints can be found again.** Containment is a walk
between nodes, so it inherits their identity. If either endpoint's natural key rests on a fact
the model does not carry — a host, a case fold, a normalized form computed inside a collector's
id recipe — the generated search cannot filter it, and a second spelling mints a second node
behind an unchanged edge: the edge still points at the old row while new observations land on
the new one. Put the fact in a column and key on the column, keeping the reported value beside
the canonical one when they differ. A column is cheap and buys precision the key needs. Node
dimensions do not help — the generated search ignores them deliberately
(`req-grid-entity-natural-key-10`). Ruled 2026-09-20 on `tap-plugin-github-core#164` / `#165`.
9. **Identity: edges carry no natural key today and their ids are assigned** (`req-grid-entity-natural-key`). Never encode a discriminator, a timestamp or a positional index into an edge id; whether more than one edge of this type may exist between one pair is the `EDGE_KEY` decision in tap#458, made per edge type, and a step or occurrence that needs its own identity is a node.

Write down the agreed shape before generating the file; it becomes the spec section in Step 5.

### Edge naming checklist

Edge slugs follow one form: **`<ACTION>_<OBJECT>`** — a mechanical verb plus the noun it acts on. The edge **points in the direction of action initiation** (the initiator is the `source`), independent of which way data flows.

- **Mechanical, not philosophical.** Name what physically happens, not a role or interpretation. Prefer `RETRIEVES_CERT_FROM` over `PROTECTS`, `RETRIEVES_CONTENT_FROM` over `BACKED_BY`. "Protects", "backed by", "depends on" describe a philosophical relationship, not a mechanism.
- **Keep the object noun.** A bare verb with an obvious missing object is wrong: `ROUTES_TRAFFIC` not `ROUTES`, `WRITES_LOGS` not `WRITES`, `PULLS_IMAGE` not `PULLS`, `ASSUMES_ROLE` not `ASSUMES`.
- **`_TO` is never used.** Forward — action direction matches data direction, or there is no data — is the unmarked default. `ROUTES_TRAFFIC`, never `ROUTES_TRAFFIC_TO`.
- **`_FROM` is reserved.** Append `_FROM` **iff** the edge carries data *and* that data flows opposite the action/edge direction (a "data-backwards" edge). Example: `aws_cloudfront_distribution RETRIEVES_CONTENT_FROM aws_s3_bucket` — CloudFront initiates the pull (edge points CloudFront→S3) but content flows S3→CloudFront. Non-data edges (auth, containment, association) **never** take `_FROM`: `ASSUMES_ROLE`, `PARTITIONED_INTO_SUBNET` stay bare. This keeps data-reversal visible everywhere the slug appears (queries, GRIFT, logs, rendered graph) with no hidden edge field.
- **Don't repeat endpoint type names — but don't collapse distinct relationships into one bare verb either.** If the endpoints already supply the nouns, keep the slug compact (`PARTITIONED_INTO_SUBNET`, not `VPC_PARTITIONED_INTO_SUBNET`) — don't turn a slug into a paragraph. The failure mode to avoid is the opposite one: a bare generic verb is acceptable *only* when the edge is one specific relationship over a coherent endpoint set. See "One edge, one relationship" next.
- **One edge, one relationship.** An edge type represents a single relationship over a coherent set of endpoint pairs. A verb standing in for *several distinct relationships* across many concrete type pairs is the real defect — the same sin as a philosophical name, because it hides what actually connects to what. A `CONTAINS` covering region→AZ *and* VPC→subnet *and* cluster→service, or a `RESIDES_IN` spanning 15 source types → 4 targets, is not one edge; split it into specific per-relationship edges (`DIVIDED_INTO_AZ`, `PARTITIONED_INTO_SUBNET`, `RUNS_TASK`). Generalized "X is inside Y" across many pairs is **not an edge at all** — it is a transitive, derived **reified-path** concept (`docs/misc/grid-native-paths-notes.md`): assert the specific local edges and let paths compute the general case. Do not introduce a generic containment/`CONTAINS` edge.
- **Locative/relational prepositions are not flow markers** and are out of scope of the `_TO` rule. `BELONGS_TO_ACCOUNT`, `RESIDES_IN`, `HAS_POLICY_ACCESS_TO`, `BOUND_TO_AZ` keep their inherent preposition — that `_TO`/`_IN` is part of a membership/locative predicate, not a redundant direction marker.

**The one official exception: a compound edge's role edges** (`req-grid-edge-compound-4`). When the relationship has a thing in the middle with an identity of its own — a flow, a session, a reachability finding — it is a **compound edge**: a middle-node type of its own kind (made with [`add-model`](../add-model/SKILL.md), owned by the plugin that owns the concept) plus ordinary edges, declared by `COMPOUND_EDGE` on the middle model (`tap_grid/specs/spec-grid-edge.md` § Compound Edges). Its edges name **roles**, not actions, because the middle node carries the action:

- `<KIND>_SOURCE` — sender → middle node. The sender is always the initiator.
- `<KIND>_DESTINATION` — middle node → receiver.
- `<KIND>_CARRIER` — middle node → the compound edge one level down that carries it (optional).
- `TRAVERSES_COMPONENT` — middle node → each component the traffic passes through (optional; a reference that never retires anything).

One kind and one owning plugin for the first three (`REACHABILITY_SOURCE__aws_core`, `REACHABILITY_DESTINATION__aws_core`), after computing_core's `APPLICATION_FLOW_SOURCE` / `APPLICATION_FLOW_DESTINATION`. The `COMPOUND_EDGE` parser refuses any other name, so the exception exists only for a declared compound edge's role edges; every other edge stays `<ACTION>_<OBJECT>`. Never mint a plain flow edge to stand for one, and never `_FROM` a role edge: data that flows destination-to-source is a property of the kind. Decide `retires_with` (which ends retire the middle node) as you would containment: a session ends with either host; a backup may outlive its vault.

`_FROM` collision footnote: `_FROM` is reserved for data-reversal on mechanical resource edges. If a future edge legitimately wants a *relational* `_FROM` (e.g. `INHERITS_FROM`) that is not data-backwards, the incumbent data-reversal meaning wins by weight of existing edges — the new edge picks a synonym. Flag it and reassess the convention if it recurs; do not silently overload `_FROM`.

### Property schema design checklist

When the edge carries an enum (e.g. `support_kind: passing | violation | informational`), confirm with the user:

- **Required vs. optional?** If the edge has no useful default, list it under `required`.
- **`additionalProperties: false`?** Default to true (yes, forbid extras). New properties should be explicit additions, not silent expansions.
- **Vocabulary alignment** with sibling enums elsewhere in the plugin (e.g. don't use `passing` here if the rest of the plugin uses `compliant`).

## Step 2: Author the `.edge.json` File

Create `<plugin>/edges/<EDGE_SLUG>.edge.json` matching `edge-definition.schema.json`:

```json
{
  "slug": "<EDGE_SLUG>",
  "name": "<Human Name>",
  "description": "<Sentence explaining what the edge represents.>",
  "sources": ["<source_entity_type>"],
  "targets": ["<target_entity_type>"],
  "property_schema": {
    "type": "object",
    "required": ["<key>"],
    "additionalProperties": false,
    "properties": {
      "<key>": {"type": "string", "enum": ["<v1>", "<v2>"]}
    }
  },
  "default_dimensions": {
    "<dim_key>": "<dim_value>"
  }
}
```

### Field rules (per `edge-definition.schema.json`)

- `slug`, `name`, `description` are required and must be non-empty.
- `slug` **must** equal both the filename (minus `.edge.json`) and the manifest key.
- `sources` and `targets` are arrays of entity-type slugs; omit either to allow wildcard at that end.
- `property_schema` is a JSON Schema object; the service layer validates edge properties against it on create/update (net of the system-owned `hotlink` key, which it must not declare). Required whenever the edge carries properties; a schema-less type may only ever write empty properties.
- `default_dimensions` is a flat string-to-string map applied at edge creation when the caller doesn't specify dimensions.

### The edge type's event time

An edge type may state when the relationship happened or held, in its definition beside `property_schema`. None is the default and needs no statement (`req-grid-entity-event-time` rule 20).

```json
"event_time": { "shape": "moment", "field": "since", "kind": "first_seen" }
"event_time": { "shape": "interval", "start": "from", "end": "until", "kind": "created",
                "reader": "tap_grid.event_time:from_epoch_seconds", "end_reader": "tap_plugin.mine.times:until_or_unset" }
```

`field`, `start` and `end` are keys of the edge's properties, and each must be defined by `property_schema`. Keep the property as the source sent it; do not convert a time in the collector. Where a property is not already a date and time with a zone or text in a FHIR `dateTime` form, name a reader function by its import path, `package.module:function` (an edge type has no class, so it cannot hold the function itself). The function is at module level and pure; it returns a date, a date-time with a zone, FHIR text, or `None` for "no time". Core's two are `tap_grid.event_time:from_epoch_seconds` and `tap_grid.event_time:from_epoch_milliseconds`. A path that does not resolve stops the plugin loading and fails validation. An interval's `end` is only a time the source states as the end; a last sighting is not one.

**A time inside an object property.** Where the time sits inside a property that is an object, add `"member": ["key", ...]` (and `"end_member"` for an interval's end) to `event_time`: a list of text keys from the property's value to the member. A reader named beside it is given the member's value (`req-grid-entity-event-time` rules 29 and 30).

### The edge type's version

A new edge type states no `version` and is at version 1. When you later change an existing edge type's property rules, endpoint rules, event-time declaration or identity declaration, raise `version` in its `.edge.json` by one (it sits beside `property_schema`), ship the migration that moves the stored edges and ends by calling `tap_grid.model_version.set_applied_version("<SLUG>", <new version>)` in the same transaction, and record the new version with `manage.py model_versions --record --app <plugin>`; plugin validation fails a recorded type whose definition changed while its version did not. The check cannot see a change of meaning that leaves the definition alone, such as a property that now holds a different unit: raise the version by hand for that too. See `req-grid-entity-model-version` in `tap_grid/specs/spec-grid-entity.md`.

Every version after the first needs a link from the version before it, or plugin validation fails. An edge type has no class, so its links live where a node type's do: `model_links.py` at the root of the plugin package, `LINKS[<edge type slug>]`, keyed by the version the link arrives at. The step is given one edge's `properties` and returns them at the next version; see the `add-model` skill for the form and for what a step must declare (`drops`, `renames`, `may_refuse`) or when to declare a `Break` (`req-grid-entity-model-version` rules 9 to 17).

**The migration that ships a version.** Stored edges reach the new version through core's adapter: `apply_version(apps, schema_editor, "<edge type slug>", to_version=2)` from a `RunPython` in your plugin's migration (`tap_grid.version_migration`; the `add-model` skill shows the whole migration). It puts each stored edge's properties through your step, and gives each changed edge a new revision, a history row and a maintenance batch event. A version that narrows the type's `sources` or `targets` declares it on the step (`tightens_edges="<why>"`), and the adapter then refuses to migrate while a live edge of the type breaks the new rules, naming the edges; retire or correct them through an ordinary batch and migrate again. A version that changes the identity declaration declares `key` or `key_refused` on the step, as a node type does for its natural key.

### Cross-plugin endpoints (read before naming a foreign type)

An endpoint list is a **vocabulary dependency**. Before writing another plugin's type slug into
`sources` or `targets`, work down this list and stop at the first that applies:

1. **Does a substrate already own the concept?** A neutral `*_core` plugin whose type both sides can
   target is the right endpoint — `identity_core__oidc_issuer` for an OIDC issuer,
   `git_core__git_repository` for a repository. Naming a *peer's* vendor type instead hardcodes that
   vendor into your vocabulary: a second cloud or forge then needs a second edge in your plugin.
   Check the substrate's edges too — several already have a wildcard side precisely so you can be its
   source (`TRUSTS_ISSUER__identity_core` names "an AWS IAM OIDC provider, a GCP workload-identity
   pool, an Azure federated credential" in its description as intended sources).
2. **Is the open end genuinely open-ended?** Then **omit that side**. A generic pointer — "this finding
   affects some resource", "this plumbing names some resource" — is a wildcard, and the description
   carries the explanation. `AFFECTS_RESOURCE__fedramp_20x_ksi` and
   `CONCERNS_COMPLIANCE_CONTROL__compliance_core` are the reference examples: `targets: null` plus a
   sentence saying what may appear there and why it is not enumerable.
3. **Only then, a closed list of foreign types** — and if you write one, add the peer to `depends_on`
   in the same commit with a note saying it is a vocabulary dependency, and say in the edge description
   why the set is closed.

`validate_plugin` will not catch a missed declaration here today: its declared-dependencies check
scans Python imports only, so type names in `.edge.json` pass silently (`unified-systems-com/tap#466`).
Until that lands, this step is the control.

## Step 3: Register in the Plugin Manifest

Edit `<plugin>/tap-plugin.toml`. Under `[edges]`, add the edge:

```toml
[edges]
<EDGE_SLUG> = "edges/<EDGE_SLUG>.edge.json"
```

The manifest key on the left **must** equal the edge file's `slug`. Any mismatch surfaces as a manifest validation error.

## Step 4: Validate and Smoke-Test

Validate the manifest and edge files:

```bash
scripts/dc exec -T web uv run --no-sync python manage.py validate_plugin <plugin> --level structure
```

Then smoke-test creating an edge of the new type via the service layer (Django shell or a test):

```python
from tap_grid.services import create_edge
from tap_grid.caller_context import CallerContext

ctx = CallerContext()
edge = create_edge(
    from_target="<source_entity_id>",
    to_target="<target_entity_id>",
    edge_type="<EDGE_SLUG>",
    payload={"properties": {"<key>": "<value>"}},
    caller_context=ctx,
)
```

Confirm:

- Sources / targets that violate the type's declared `sources`/`targets` are rejected with a clear error.
- Properties outside the `property_schema` are rejected.
- `default_dimensions` are applied when the caller omits dimensions.

## Step 5: Update or Add the Spec

Edges, like models, must be spec-driven. Either:

- Add a new requirement to an existing plugin spec, OR
- Add an "Edge Types" subsection that documents the new edge alongside its peers.

The requirement should cover:

- Sources / targets the edge accepts.
- Property schema (especially any enums that drive validation logic).
- Default dimensions.
- Whether the edge is hotlink-bearing (and which model owns the hotlink).
- Status: `In Development` → `Implemented` after Step 7 passes.

If the edge replaces or supersedes an existing edge type, update the deprecated edge's requirement and add a migration note.

## Step 6: Author GRIFT Seed Data (if applicable)

If the plugin needs reference data using this edge type, add edges in a GRIFT bundle. Read [`tap_grid/specs/spec-grift-v0.md`](../../specs/spec-grift-v0.md) for format and idempotency rules.

GRIFT envelope shape for an edge:

```json
{
  "entity": {
    "entity_id": "<uuidv7>",
    "entity_type": "edge",
    "name": "<source label> <EDGE_SLUG> <target label>",
    "dimensions": {"<dim>": "<value>"}
  },
  "edge": {
    "from_entity_id": "<source-uuid>",
    "to_entity_id": "<target-uuid>",
    "edge_type": "<EDGE_SLUG>",
    "properties": {"<key>": "<value>"}
  }
}
```

UUIDv7 batch / entity / edge ids should come from `scripts/uuid7`. Iteration follows the canonical paths in [`tap_plugins/specs/spec-tap-plugin-architecture.md`](../../../tap_plugins/specs/spec-tap-plugin-architecture.md) (`req-tap-plugin-arch-iterative-dev`): version-bump for shipping, `--force-batches` for dev iteration only.

## Step 7: Tests

Add tests that exercise the edge through the service layer:

- **Type acceptance**: edges with allowed source/target types are created successfully.
- **Type rejection**: edges with disallowed source/target types are rejected with a clear error.
- **Property schema**: required properties are enforced; unknown properties are rejected.
- **Default dimensions**: applied when caller doesn't override.
- **Idempotency**: GRIFT re-import of an edge with the same `entity_id` is a no-op (per the importer contract).

Place tests in `<plugin>/tests/test_<edge_slug>.py` or a more general edge-suite test file when adding many at once.

## Step 8: Verify and Sync

```bash
# Run the edge tests.
scripts/dc exec -T web uv run --no-sync pytest <plugin>/tests/test_<edge_slug>.py -v

# Run the plugin manifest test.
scripts/dc exec -T web uv run --no-sync pytest <plugin>/tests/test_<plugin>_manifest.py -v

# Re-import GRIFT if you added seed data.
scripts/dc exec -T web uv run --no-sync python manage.py import_plugin_grift <plugin>
```

Once green:

- Flip the spec requirement Status from `In Development` → `Implemented`.
- Update the spec's requirement-status table.
- If docs reference any RIDs you changed, follow the doc-spec sync rules in [`specs/spec-docs.md`](../../../specs/spec-docs.md).

## Common Mistakes (do not commit any of these)

- **Slug case mismatch.** The edge slug, filename, and manifest key must match exactly. `Has_Evidence` ≠ `HAS_EVIDENCE`.
- **`additionalProperties: true` (or omitted) on `property_schema`.** Default to `false`. Silent property growth makes the edge type's contract unstable.
- **A flow minted as a plain edge.** A sender, a thing in the middle and a receiver is a compound edge: a middle-node type plus `<KIND>_SOURCE` / `<KIND>_DESTINATION` role edges declared by `COMPOUND_EDGE`, not one `SENDS_TRAFFIC` edge that has nowhere to keep the port, the protocol or the finding id.
- **Bare generic or philosophical edge slugs.** Bare verbs (`USES`, `RUNS`, `HAS`, `ROUTES`, `STORES`, `PULLS`) need the object noun (`ROUTES_TRAFFIC`, `WRITES_LOGS`, `PULLS_IMAGE`). Philosophical names (`PROTECTS`, `BACKED_BY`, `DEPENDS_ON`) describe a role, not a mechanism — name the action. Never use `_TO` (forward is unmarked); use `_FROM` only for a genuine data-backwards edge, never as a plain direction marker.
- **One edge conflating many relationships.** A single edge type whose `sources`/`targets` span multiple unrelated concrete type pairs (a `CONTAINS` doing region→AZ + VPC→subnet + cluster→service; a `RESIDES_IN` at 15→4) is standing in for several relationships at once — split it into specific per-relationship edges. Generalized containment/inside-ness is a reified-path concern, not one mega-edge (`docs/misc/grid-native-paths-notes.md`). Never introduce a generic `CONTAINS`.
- **Wildcard sources/targets without justification.** Typed plugins should constrain edge endpoints *among their own types*. Wildcards are appropriate for cross-plugin edges (e.g. `HAS_FINDING` from any asset to a finding), but they should be a deliberate choice, not the default — and the description must say what may appear at the open end and why it is not enumerable.
- **A closed endpoint list naming another plugin's types.** The mirror of the mistake above, and the more damaging one. `targets: ["aws_core__aws_route53_zone", "aws_core__aws_region", "aws_core__aws_cloudfront_distribution"]` inside github_core (real on `origin/main` 2026-09-14, fixed by `unified-systems-com/github-core-tap#148`) is an undeclared cross-plugin dependency that no guard catches, makes a fourth AWS type an edit to github_core, and silently breaks if the peer plugin is not installed. Prefer a substrate type both sides can target; omit the side only when the endpoint is genuinely open-ended; when the set really is finite, keep the closed list and declare the peer in `depends_on`. See "Cross-plugin endpoints" in Step 2.
- **Forgetting `default_dimensions`.** Edges should carry the same dimension convention as their endpoints; missing dimensions cause silent scoping bugs later.
- **Authoring GRIFT edges without a UUIDv7.** Use `scripts/uuid7`; never hand-shape edge entity_ids.
- **Skipping the hotlink declaration** when the edge is the materialization of a JSON reference. Without it, the JSON and the edge set will drift.
