# TAP Architecture

The Analagy Platform (TAP) is a general-purpose systems-mastery platform that blends humans, AI, and
software, developed for immediate applications in security, compliance, and operations.

This document describes TAP **as it is built**. It is the orientation surface: the thing a cold reader —
human or AI — reads first to learn the shape of the system and where the real canon lives. It was
originally written (2026-05) as a scaffolding brief for a system that did not exist yet. That brief's
architectural content lives on in the sections below; the appendix records what it was and where the
unedited original can be read in git history.

**Where canon lives.** Specifications (`specs/`, `<app>/specs/`) are authoritative for behavior; this
document is a map, and where it is less precise or has drifted, the specs win. Three other surfaces
matter before you act:

- **The keystone** — `MATCH (k:keystone) RETURN k ORDER BY k.created_at ASC`, oldest first. It is a node
  on the grid that says what *this instance* is, what it models, and where its data came from
  (`tap_grid/specs/spec-grid-keystone.md`). An instance describes itself; this document describes the platform.
- **The roadmap** — `plan/road-products.md` (the Active step's objective, done-test, non-goals, and the
  standing Doctrine) and `plan/product-map.md` (the product taxonomy). Neither carries dates.
- **CLAUDE.md** — the operational summary and the standing filters that govern how work is done here.

---

## Core concepts
- **Grid** — the totality of the data modelled on the SQL-based graph implementation plus the additional concepts of history and field-level provenance. Building and operating a local grid data representation is the reason TAP exists.
- **Entity** — the graph spine and canonical reference for TAP-managed nodes and edges. It holds
  cross-cutting metadata: identity, dimensions, timestamps, provenance, and related higher-order
  capabilities. Every TAP-managed node has a backing Entity.
- **Edge** — a directed, typed relationship between two entities. A first-class TAP object with its own
  table and its own backing Entity on the spine.
- **Identity — an assigned id and a declared search.** Entity ids are **always assigned** — a UUIDv7 minted
  at first sight, never derived from content, because a content-derived id conflates identity with lifetime
  and dead-ends against tombstones. Separately, every model **declares how one of its rows is found again**:
  `NATURAL_KEY` names the source's stable identifiers, or `KEYLESS` with a reason for types that observe no
  source object (a batch, a job, a schedule fire); undeclared is a guard failure, never a silent skip. From
  that declaration TAP generates a dimension-invariant search and its index, so the same real-world object
  observed twice resolves to one row. The `Entity.natural_key` column is reserved and inert today
  (`tap_grid/specs/spec-grid-entity.md`, `tap_grid/specs/spec-grid-reconcile.md`).
- **Dimensions** — the scoping, namespacing, and partitioning model carried on the Entity spine, letting one node/edge
  model hold multiple graph contexts without fragmenting. Currently a flat JSON object; a 2026-09-20
  ruling moves dimensions to being nodes in their own right (see *Rulings since the original brief*).
- **FLIP** — field-level information provenance: per-data-item sourcing that traces each item back to the batch which set it.
- **History** - implemented using django-simple-history which tracks row-level changes and records prior entries.
- **Service layer** — the canonical contract between applications and TAP-managed graph data. Node and
  edge reads and writes, batch-backed writes, discovery, and constraints go through it. Any code that
  mutates TAP-managed node or edge data goes through it rather than writing with the ORM. The
  exceptions are migrations and deliberate model-level tests; anything else is a **per-site reviewed
  exemption** (`# TAP-WRITE-COV`) that the direct-write guard ratchets toward zero — not a standing
  category. Enforced by `tap/guards/direct_write.py` plus the runtime write guard.
- **Gryphon** — TAP's graph query and traversal language for read-only graph-shaped search and
  neighborhood retrieval, derived from cypher, actively in development and not feature complete.
- **GRIFT** — the Grid Interchange Format: TAP's canonical JSON contract for graph interchange, defining
  batch-oriented file interchange and the portable subgraph shapes used for node/edge responses.
- **Plugin** — an installable package that introduces new entity types, edge types, constraints,
  collectors, pages and behaviors, and which may depend on other plugins.
- **Product** — a plugin whose **boot record is what it is**: a named composition of plugins,
  pins and seeded data that stands up one usable thing (`plan/product-map.md`).

---

## Subsystems

The Django apps, by what each one owns rather than by build order.

| App | Owns |
| --- | --- |
| `tap_grid` | The core data model: Entity, Edge, dimensions, history/FLIP, the service layer, Gryphon, GRIFT, keystone, reconciliation. Everything else depends on it. |
| `tap_files` | The file store: whole files kept for the grid in an OCFL 1.1 storage root on their own mounted volume, written once and verified before release (`specs/spec-tap-file-store.md`). Programs reach it only through the gated gateway `tap_files.services` (the `files.*` capabilities, one log record per operation). It also owns the grid file: the internal-only `tap_file` and `tap_directory` types, written only by its holding helper after the bytes are stored. Optional per instance and imports no plugin. |
| `tap_plugins` | Plugin identity, manifests, dependency declaration and resolution, validation (`validate_plugin`), load lifecycle, and the registry-backed discovery of TAP-managed types. |
| `tap_boot` | All boot. First in `INSTALLED_APPS`. Takes a fresh database to a usable, populated, self-describing instance declaratively and with zero human interaction; the boot profile and its record are the bill of materials for what an instance is. A baked installation starts instead from a product image and a seed built in CI: one serialized initializer loads and activates it, and serving processes only start Django (`specs/spec-tap-baked-instance.md`). |
| `tap_auth` | Authentication and authorization as a platform-wide plane: actors, capabilities, policy, and the login chokepoint. TAP is its own identity authority, passwordless-primary with passkeys (WebAuthn), with OIDC as a complementary path and a capability gate that bootstrap sits beneath. A pluggable credential middleware resolves each request's credential (session, OAuth bearer, signed request) per route, and TAP is also the OAuth authorization server for agents: delegated tokens with one instance audience and a scope ceiling no wider than the human's capabilities (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`, `req-tap-auth-oauth-server`). |
| `tap_cares` | Collect, Act, Receive, Emit, Schedule — the runtime plumbing that moves facts between the outside world and the local grid: collectors, emitters, actions, schedules, run records, GRIFT-batch-backed updates, and the runtime secrets those need. Inbound pushes (receivers) are `tap_api` routes; `tap_cares` keeps their run records and settings. |
| `tap_api` | The HTTP API on Django Ninja (`tap_api/specs/spec-tap-api-v0.md`): every app, core or plugin, serves its router at `/api/<app_label>/` by defining `get_api_router()`; changes are additive with deprecation; a route reachable without a session is off until an operator switches it on (`req-tap-api-route-switch`); `/api/v1/` is a one-release transition mount. Authentication is `tap_auth`'s. |
| `tap_web` | Pages, panels, templates and assets — the expressive dashboard and UI substrate that plugins extend, plus the auth templates. |
| `tap_viz` | Visualization: graph-native panels rendered with Cytoscape inside the page/panel system. |
| `tap_health` | A deliberately small, dependency-free pair that exercises the *real* assembled instance, closing the class of failure where an instance boots "successfully" and is still subtly broken. |
| `tap_ai` | TAP's AI integration mechanism (`tap_ai/specs/spec-tap-ai-v0.md`). Owns the agent tool registry, its read tools (Gryphon query and dialect help, stored Searches, schema, run inspection, history timeline, loaded plugins), the in-container `manage.py agent_tools` CLI and the per-call log. Any other app declares and registers its own tools from its `ready()`, and the registry records which app did: `tap_health` registers `health.report`, the instance's health report for admins. AI protocol integrations such as MCP are plugins on the registry: the `mcp-tap` plugin serves MCP at `/api/mcp/`, a switched `tap_api` route, to agents holding a `tap_auth` OAuth token. Each tool declares the capabilities it needs (`req-tap-ai-tool-capabilities`); a call is allowed only within the human's capabilities, `ai.delegate` and the token's scopes; each installation lists the tools it exposes; large results page by cursor; per-call limits come from the boot profile's `ai` section (`req-tap-ai-bounds`, `req-boot-ai-section`); every call writes one `tap_ai.tool_call` audit record. Calls each owning app's gated service layer; owns no authentication (`tap_auth`) and no data. |
| `tap` | The project core: settings, logging conventions, serving (the boundary between the deployed artifact and the network), runtime secrets resolution, and the cross-cutting guards. |

One thing that looks like an app and is not: `tap_secrets/` in a worktree is a **symlink to the host
secret store** (`~/tap-secrets`), shared across every session. `tap_ai` is a real app: its first slice, the read-only agent tools above, is shipped and proven end to end
over MCP (Claude Code signing in through the instance's own OAuth and Okta on the AWS box, 2026-12-07,
core v0.7.0/v0.7.1). The AI posture below still governs it.

---

## Fundamental design choices

These are the differentiators that distinguish TAP from existing CRM, compliance and systems-management
tools, and they are critical to the project's success.

1. **Graph capabilities in a standard SQL database.** An entity-table spine plus a dedicated edge table
   support directed graphs across the domain, giving the strong typing, security and ACID guarantees
   that most graph databases lack while keeping the useful parts of the graph model for traversal
   (recursive CTEs on Postgres). Field-level information provenance (FLIP) is essential and requires
   balancing graph and SQL concepts.
2. **Query and interchange are first-class graph concepts.** A native graph query surface (Gryphon) and a
   native graph interchange surface (GRIFT), rather than ad hoc payloads in either direction.
3. **Dimensions.** Multiple graph contexts, namespaces and perspectives on one spine, without
   fragmenting the node/edge model. Other scoping concepts — environments, pocket dimensions — may be
   explored later. Identity scoping already rides dimensions: one declared `usable_in_keys`
   (`req-grid-dimension-knobs-3`) can be named in a type's natural key (`req-grid-entity-natural-key-28`),
   which retired the realm field (ruled 2026-11-24, `tap#1355`).
4. **Visualization.** Humans view and interact with the data graphically: Google Maps meets Visio.
5. **Plugin system.** Rather than over-specifying the domains the platform can serve, the core implements
   first principles that apply to all systems — graph and traversal, history, schema management,
   security — and plugins define domain, interactions and customization, including components outside
   Django and Python such as containers and remote services. Plugins can be scaffolded and can depend on
   other plugins.
6. **AI integration built in, not shoe-horned.** RAG-able capabilities throughout the application, data
   model and plugin system, so an AI helper can traverse the graph, summarize state, suggest actions and
   point out gaps. Agentic alignment is a ground-up priority; v0 AI has no control ability.
7. **Federation, eventually.** Extended queries, import/export and synchronization with other TAP or
   similar systems. The details come later, but the core schema carries what that will need, such as
   where an entity originated.

---

## Rulings since the original brief

Each of these postdates the 2026-05 brief and changes something it asserts. The owning spec is canon;
these paragraphs exist so a reader is not surprised.

**Reconciliation, natural keys and tombstoning** (`tap_grid/specs/spec-grid-reconcile.md`,
`tap_grid/specs/spec-grid-entity.md`). A collector is additive-only until something tells it otherwise, and "not found"
is not the same fact as "deleted" — it is also a failed call, a narrowed credential, a truncated page or
a plan boundary. TAP therefore separates the thing, our record of it, and our current observation of it:
identity is an assigned UUIDv7 plus a derived natural key; retirement records
`DROPPED_FROM_OBSERVATION` under a named scope rather than deleting; and deletion cascades along
containment. Falsifiers, evidence completeness and shadow nodes for known unknowns belong to the same
model.

**Absence is declared, never invented as a value** (`tap_grid/specs/spec-grid-node.md`,
`req-grid-node-observation`, decided 2026-06-30). A field's absence meaning is declared per field
and recovered through FLIP rather than invented as an in-band sentinel. Rollout is incremental,
field by field, with no central enforcement yet — a new absence reason or merge/patch semantic
should extend this convention rather than invent a competing one.

**Dimensions become nodes** (ruled 2026-09-20, epic `tap#708`). Dimensions gain assigned identity as
nodes that nothing points at — no inbound edges — rather than remaining only a flat JSON object on the
spine. The concept keeps its role; its representation changes.

**Identity-bearing dimensions replace realms** (ruled 2026-11-24, `tap#1355`;
`tap_grid/specs/spec-grid-dimension.md`, `tap_grid/specs/spec-grid-entity.md`). A dimension declared
`usable_in_keys` may be named in a natural key as `dimension:<name>`; it is required on create and fixed
afterwards (`req-grid-entity-natural-key-28`, `req-grid-entity-natural-key-29`,
`req-grid-entity-natural-key-30`, `req-grid-entity-natural-key-31`). A key that needs scoping names a
specific dimension such as `tap.computing.host_type`, whose values are open conventions, never a bounded
list.

**Keystone** (`tap_grid/specs/spec-grid-keystone.md`). An instance is self-describing: a keystone node
carries human prose plus structured context and the schema documenting it, so anyone landing cold learns
what this instance is from the grid itself rather than from tribal knowledge.

**FIPS is default-ON** (`specs/spec-fips.md`, `ARG TAP_FIPS=1`). Every cryptographic *provider* that can
execute in the deployed artifact must be the validated module, a validated equivalent, proven unreached,
or explicitly out of boundary — a crypto bill of materials, not a grep for weak algorithms. Adding a
dependency, native binary or plugin means keeping it FIPS-clean or accounting for it.

**Security posture** (`specs/spec-security-posture.md`). Where a foundational defensive edge can be laid
at near-zero marginal cost while a surface is already open, lay it: over-restriction relaxes cheaply,
omission retrofits expensively. Risks deliberately left open get named rather than implied away.

**AI integration posture** (`specs/spec-ai-integration.md`). Build for the third player alongside code
and humans: prefer machine-legible, declarative, queryable metadata over human-only prose, name the AI
consumer of any for-AI surface, and author operational procedures as AI-operable skills. v0 AI is
read-only and must never write core graph state; any future write rides the service layer under a named
delegated actor. Owner direction (2026-12-07): the read-only limit (`req-ai-readonly-v0`) is to be lifted
very soon, allowing agents to perform write operations when the user holds the capability and the token
carries the matching scope, through the gated service layer under the delegated actor and audited per call.
The specs will change first; until they do, v0 stays read-only.

**Agents reach TAP over MCP** (`tap_ai/specs/spec-tap-ai-v0.md`, `req-tap-ai-mcp`;
`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`; 2026-12-06/07). An external agent such as Claude Code
reaches the agent tool registry through the `mcp-tap` plugin at `/api/mcp/`, signing in with an OAuth
token issued by the instance itself. Protocol and authentication live outside `tap_ai`: the route is
`tap_api`'s, the token and its scope ceiling are `tap_auth`'s, and the tools stay the owning apps'.

**Validation is architectural.** Parallel automated sessions branch off `main` and promote back to it, so
integrity is maintained by a pre-push validation gate rather than per-session memory.
`specs/spec-dev-validation.md` is the center of gravity, and its Validation Map is the authoritative
inventory of every validation surface with its honest guard status.

---

## TAP runtime loop (conceptual)

- Prerequisite: TAP installed, plugins added to define schemas and functionality, configured for the use case.
- Ingest or discover facts about a system.
- Normalize them into entities and edges.
- Route node and edge reads and writes through the service layer.
- Express graph-native reads through search and Gryphon; exchange graph data as GRIFT-shaped subgraphs
  where portable responses are intended.
- Record provenance at field level.
- Reconcile what was found against what is on the grid — including what is no longer observable.
- Evaluate relationships and constraints.
- Accept recommendations or actions.
- Update the graph and provenance.
- Present state to humans and AI via graph visualization, alerts, tables and dashboards.

---

## Critical, essential elements

1. Written in Python and Django with Postgres, Django Ninja for the customer-facing API and Django admin
   for standard admin operations. The deployed artifact is a web image and a database image, run together
   by compose (`tap-web`, `tap-db`).
2. Extends the base Django ORM: Entity as the graph spine, typed BaseModel tables for domain data, and a
   dedicated Edge table with backing Entity rows.
3. Uses Cytoscape as the user-facing graphical view system.
4. Graph objects are scoped and partitioned using dimensions on the Entity spine.
5. Plugins isolate capabilities and may depend on other plugins. They are installable Python packages —
   wheel-buildable distributions with a `tap.plugins` entry point, consumed via uv — composed by a boot
   profile, not a source tree the core imports.
6. Every place in the architecture where a touch point or surface can support AI integration is
   considered one.
7. TAP is its own identity authority: passwordless-primary passkey authentication, an explicit
   capability model, and bootstrap sitting beneath the capability gate as a root of trust.
8. Each installation is single-tenant, though dimensions and security policy may scope access to parts
   of the graph.
9. All entity ids are assigned UUIDv7. Every model declares how one of its rows is found again — naming the
   source's stable identifiers, or declaring itself keyless with a reason; the search is generated from that
   declaration.
10. Data objects carry their own icon for use in visualizations, graphs and tables.
11. No phone-home and no dependency on a vendor service: an instance's data and operations are local to
    the application. Collectors do reach the systems they collect data from — that is the point of a collector —
    but only the systems an operator points them at, with credentials the operator supplies, when running plugins the operator decides on.
12. Federation remains a distant target.
13. Node and edge operations go through the TAP service layer rather than direct ORM access — the same rule,
    with the same exceptions, as the service-layer entry under *Core concepts*: migrations, deliberate
    model-level tests, and per-site reviewed exemptions that ratchet toward zero.
14. TAP-managed types are discoverable through registry-backed service-layer discovery rather than only
    through Python imports.
15. One canonical graph interchange contract for portable node and edge responses: GRIFT and
    GRIFT-defined subgraphs.
16. Graph-native reads are expressed through TAP search capabilities, including Gryphon, rather than
    proliferating one-off graph query helpers.
17. TAP-managed graph state may reference runtime capabilities and sensitive runtime inputs by stable
    keys, but executable code and secret material resolve only through trusted runtime registries. The
    grid makes these references durable, inspectable, schedulable and related to other graph objects; it
    must not become an arbitrary code loader or a secret-value store.

---

## What TAP is definitely not

1. A product built for one system or use case. The core capabilities apply to all systems; plugins carry
   domain specificity.
2. Just another CRM, GRC or CMS built on standard CRUD and SQL concepts. Graph plus plugins enable
   exactly those use cases and many more.
3. A toy good for small projects. It is built to scale to the largest systems humanity has created, and
   bigger.
4. A shoe-horned AI money play. AI was an accelerator from day one, with full awareness of the
   technology's strengths and weaknesses.

### Explicit non-goals (v0)

- Agentic actions that modify the graph
- Multi-tenant SaaS
- Cross-organization federation

---

## Products

A product is an umbrella plugin whose boot record is what it is. The taxonomy lives in
`plan/product-map.md`; the ordered progression lives in `plan/road-products.md`.

**git-serious** — the product line currently being built, and the one TAP runs against itself. It
observes a GitHub account's CI/CD system — repositories, workflows, actions, runners, rulesets,
secrets, identities and their configuration — and makes it legible on the grid. Its plugin set spans the
neutral substrates (`git_core`, `identity_core`, `compliance_core`), the vendor vocabulary and collector
(`github_core`), auditing (`zizmor`), the admin pages (`administrivia`), and the product plugin itself
(`git-serious-tap`). Its boot profile lives in the product's own repo, not here. Plugins and products
carry a `-tap` suffix.

**Rampart** — a planned product line for continuous compliance of SaaS services, whose plugin set
defines infrastructure, control and signal entities; dashboards for visualization and compliance
monitoring; continuous ingestion to keep the graph current; and FedRAMP 20x for initial control
satisfaction, extensible to other regimes. Rampart is explicitly read-only in its initial pass: it
presents a compliance scorecard for humans to remediate outside Rampart, with enough context to suggest
what to do.

### Pithy blurbs

- Wordpress / Salesforce / ServiceNow for managing systems
- Google Maps meets Visio meets Wikipedia
- Semantic web for humans instead of homo economicus
- Palantir for the people
- From Knowledge Graph to Wisdom Map

---

## Still not formally defined

1. How future scoping concepts beyond dimensions — pocket dimensions, perspectives — should be modelled.
   Perspectives are partly shaped by the reconciliation work but are not settled.

---

## Appendix: provenance of the original brief

This document began (2026-05-17) as a scaffolding brief addressed to an architect building a system that
did not yet exist. **The full original text is not reproduced here** — it is in git history, unchanged:

```
git show ad17790c:architecture.md
```

Its architectural content lives on in the body above; what the body drops is the instruction framing,
which is summarized rather than quoted, because this file is read by AI assistants as orientation and
second-person imperatives in it would read as instructions to them:

- The brief was addressed to a senior architect working with a single developer of moderate experience
  and world-class architectural instincts, and asked for incremental code with brief explanations of
  design decisions.
- Its standing rules: invent no concepts absent from the document; treat the specifications as canonical
  where this document is less precise or has drifted; treat Entity as the canonical graph spine and
  higher-order metadata layer; introduce no multi-tenancy; introduce no autonomous agent actions; build
  the core data model before the plugin interfaces; prefer clarity and inspectability over cleverness.
  Each of these still holds, and each is stated in the body above in its own right.
- Its v0 ordering was tap_grid, tap_plugins, tap_api, tap_web, tap_viz, tap_cares, tap_ai, with the
  Rampart plugin set, ease-of-use refinements, a first Rampart customer, further Rampart deployments and
  then other domains to follow. The ordering is history: all seven of those apps now exist, tap_ai last, and
  four subsystems the ordering never anticipated (tap_boot, tap_auth, tap_health, the tap core) are
  described in Subsystems above.
