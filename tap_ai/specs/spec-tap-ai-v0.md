# tap_ai v0 Specification

## Philosophy

`tap_ai` is the core Django app where TAP's AI integration lives (owner ruling 2026-12-01: "let's start with a new tap_ai app and spec in core. that's where it's going to live, let's build it there"). It is the app `specs/spec-ai-integration.md` names in `req-ai-surface`. This spec is its first slice: **agent access**, the read tools that external agents use, and the two doors they come through. The in-app chat agent is the second slice, and calls the same tools in-process.

An agent (Claude Code, Cursor, a partner's assistant) should be able to read a TAP grid the way a person reads it through the UI: as a named user, through the service layer, with that user's permissions and nothing more. Today it cannot. `tap_api` accepts only a browser session, so no agent outside the container can authenticate, and the agents inside the container (the sessions that build TAP) read live data by writing one-off `manage.py shell` scripts, often bound to the superuser to get past the identity model.

This spec defines phase 1 of agent access: **remote reading of the grid**. It is built from evidence rather than guesswork. An assessment on 2026-11-30 classified 51,813 shell commands in the local transcripts of every TAP development session and subagent since 2026-11-06, and asked the six active sessions how they read the grid:

- Only 1,273 commands (2.5%) touched a running stack; the sessions verify nearly everything through tests.
- Of those, the reads that asked the grid a question went through Gryphon or the ORM inside `manage.py shell`: 55 commands called `execute_gryphon_raw`, and 45 scripts switched identity with `acting_as(...)`, 26 of them to the superuser or admin.
- Raw SQL (319 commands) was almost entirely database administration: lock views, index checks, creating and dropping test databases.
- The HTTP API was effectively unused: 12 calls to `/api/v1` in three weeks.
- Asked what they wished existed, the sessions converged on five reads: run a Gryphon query or a stored Search by name, describe the schema, show what a run wrote, and list the loaded plugins.

So phase 1 ships those five reads as supported tools in `tap_ai`, plus a sixth that teaches an agent Gryphon's dialect and a seventh that reads one node's or edge's change history (*History Timeline Tool*, added 2026-12-03), defined once and reachable through two doors: an in-container CLI that development sessions use at once, and an MCP endpoint at `/mcp` that remote agents reach through OAuth (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`). The CLI is part of `tap_ai`, in core, and ships first. The MCP endpoint is planned as a plugin built on `tap_ai`'s registry, not as core code (owner ruling 2026-12-03, Q6, which replaces the 2026-12-01 ruling that placed it in core): `tap_ai` holds the underlying mechanism, today the tool registry and later the model-access layer the in-app agent needs, and the AI-specific integrations, MCP first and whatever protocol follows it, build on that mechanism from outside core. The evidence is developer-shaped, and a deployed user asks about content, not code, so phase 1 is judged against written user questions and every call is logged so later phases are designed from real use.

**What phase 1 does not promise (owner rulings 2026-12-01, Q119b-e; 2026-12-02, Q120).** It makes no promise of database-side paging, because Gryphon materialises the whole result before any slice is taken (tap#1455): `grid.query` and `grid.search.run` page by cursor, but each page is cut from the built result and every page re-runs the query (changed 2026-12-07, owner rulings Q21a and Q22a; until then phase 1 did not page at all). A result is never cut short without a page and its totals saying so, and a bound is refused with a remedy. And run inspection returns the run report and the results a run minted, not a reconstructed history of persistent assets. Each of these is named again where it applies.

The doctrine:

> An agent reads through the same service layer, as the same named user, under the same capability checks as the UI. A tool is defined once; a transport only carries it.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Registry | Every agent tool is declared once in `tap_ai`, with described input and output schemas and a required capability; the CLI carries them, and the MCP plugin will carry the same tools. (Note, 2026-12-04, owner ruling Q44a: tools are declared by the app that owns them, core or plugin, and registered in `tap_ai`'s one registry; "declared once in `tap_ai`" now reads "registered once in `tap_ai`'s registry", `req-tap-ai-plugin-tools`.) |
| 2. | Named, Bounded Caller | Every call runs as a named actor through the service layer; no superuser default, no `acting_as` workaround, no raw SQL. |
| 3. | The Reads Agents Need | Gryphon, stored Searches, the schema, run inspection, loaded plugins and one row's history timeline: the reads development agents already improvise, plus help with Gryphon's dialect for an agent that has never seen its source. (Note, 2026-12-04: plus the instance's health report, `health.report`, which `tap_health` declares and registers, for admins.) |
| 4. | Read Only | Phase 1 registered no write tool. Phase 2 opened 2026-12-29 with one, `grid.grift.submit`, under `req-ai-readonly-v0` as amended; each further write tool is its own spec change (`req-tap-ai-write-tools`). |
| 5. | Measured, Not Guessed | Every configurable bound is required and unset until measured and approved by the owner; the response size has one fixed backstop, set from the client's own limit (owner ruling 2026-12-07, Q21c); a result over a bound is refused with a remedy, never truncated; every call is logged so later phases learn from use. |
| 6. | Judged By Users | Phase 1 is accepted against a written set of real user questions over a demo grid, not against developer convenience. |

## Prior Art

- **Model Context Protocol (MCP)** — tools with JSON Schema inputs and outputs, listed per session and filtered by what the caller may do; the protocol the MCP plugin's `/mcp` endpoint will speak.
- **GitHub's and Neo4j's MCP servers** — a read-only mode in which write tools are never listed; Neo4j's note that only enforcement in the data layer truly holds, which TAP has in the read-only Gryphon role.
- **Supabase's MCP guidance** — read-only mode reduces but does not remove the risk of instructions hidden in data reaching an agent that can also send data out.
- **`kubectl` and `gh` with `--output json`** — one command surface for people and scripts, with structured output as a first-class format rather than parsed text.
- **TAP's own declarative registries** — capabilities, roles and reserved URL prefixes are declared by their owning app and synced, not hand-listed; tools follow the same pattern.
- **The 2026-08 internal assessment** (`docs/misc/doc-ai-mcp-affordance-assessment.md`) recommended an MCP adapter in front of the REST API. This spec reverses it: the REST API has no write or schema surface and accepts no machine credential, and a remote adapter could not forward a user's token under MCP's authorization rules, so tools call the service layer in-process instead, and the MCP endpoint calls the registry in-process rather than sitting in front of the REST API. That holds with the endpoint in a plugin (Q6, 2026-12-03): the plugin runs in the same process as the registry.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-ai-app | [The tap_ai App](#the-tap_ai-app) | Implemented | A new core Django app owning the registry, the tools, the CLI adapter, call logging and the acceptance set; what the build adds to make it an installed app (changed 2026-12-03, Q6: the MCP adapter is a plugin) |
| req-tap-ai-registry | [One Tool Registry](#one-tool-registry) | Implemented | Tools declared once in `tap_ai`, with described schemas, a required capability and a read class; adapters only carry them (amended 2026-12-04, Q27 and Q44a–c: any app, core or plugin, declares and registers its own tools, `req-tap-ai-plugin-tools`) |
| req-tap-ai-plugin-tools | [App-Declared Tools And Listed Exposure](#app-declared-tools-and-listed-exposure) | In Development | Any app, core or plugin, declares and registers its own tools from its own `ready()` through the same checks, in any app order; core tools keep area names, plugin tools the `<plugin_slug>.` prefix; every tool shows its app; `/mcp` exposes only listed tools; the CLI sees all; moving the existing tools out of `tap_ai` is a follow-up (owner rulings 2026-12-04, Q27, Q44a–c) |
| req-tap-ai-tool-capabilities | [A Tool Declares Every Capability It Needs](#a-tool-declares-every-capability-it-needs) | Implemented | A tool declares the full set of capabilities its service calls need, not one entry capability; listing and the once-per-call check require the whole set, so a nested call never needs a capability the top check did not cover (#1711 review; owner ruling 2026-12-05, Q72a). Amended by `req-tap-ai-tool-may-require` (built 2026-12-29): listing and the once-per-call check require the required set, and a tool that declares `may_require` checks those capabilities itself before it writes |
| req-tap-ai-caller | [Named Caller, No Bypass](#named-caller-no-bypass) | Implemented | Every call binds a named actor and goes through the service layer; no superuser default, no `acting_as` workaround, no raw SQL tool |
| req-tap-ai-query | [Gryphon Query Tool](#gryphon-query-tool) | Implemented | Run a Gryphon query with parameters on the read-only role; rows as JSON; a result larger than one response is paged by an opaque, signed cursor cut from the built result, and a page over the byte backstop is refused with a named remedy (changed 2026-12-01, Q119b; changed 2026-12-07, Q21a, Q22a) |
| req-tap-ai-search | [Stored Search Tools](#stored-search-tools) | Implemented | List, describe (with `input_schema`) and run stored Searches by name, every mode (`gryphon`, `orm`, `module`) through the CLI; which modes `/mcp` runs is set with the MCP plugin and the OAuth phase; a run larger than one response is paged by cursor, within the Search's `max_limit` cap (changed 2026-12-02, Q120c; resolved 2026-12-04, Q30d: every mode, as for the CLI; changed 2026-12-07, Q21a, Q22a) |
| req-tap-ai-schema | [Schema Describe Tool](#schema-describe-tool) | Implemented | Entity types, fields with descriptions, edge types with their endpoints, under `grid.discover` |
| req-tap-ai-run-inspect | [Run Inspect Tool](#run-inspect-tool) | Implemented | A run's sealed report (conclusion, scopes, counts, diagnostics) and the results it minted (`tap_run_id`), by run, job or run configuration, with the configuration revision each run pinned (added 2026-12-05); no history of persistent assets; built in the step 2 PR on the run report that landed in tap PR 1459 (changed 2026-12-03, Q5; tap#1447 closed) |
| req-tap-ai-history | [History Timeline Tool](#history-timeline-tool) | Implemented | `grid.history.timeline`: one node's or edge's versions from the history service, under `grid.read_history`, with the same entries as `timeline()`, an optional field filter and typed failures that carry no stored value (2026-12-03, owner ruling Q17 b; history service from tap PR #1581) |
| req-tap-ai-plugins | [Loaded Plugins Tool](#loaded-plugins-tool) | Implemented | The plugins this instance loaded, with release, commit and source identity |
| req-tap-ai-dialect | [Gryphon Dialect Help](#gryphon-dialect-help) | Implemented | Grammar notes and worked examples for an agent that has not seen Gryphon's source; every example is executed by a test (added 2026-12-01, Q119e) |
| req-tap-ai-cli | [CLI Adapter](#cli-adapter) | Implemented | `manage.py agent_tools` lists, describes and calls tools with JSON output, as an explicitly selected named actor |
| req-tap-ai-mcp | [MCP Endpoint](#mcp-endpoint) | Proposed | An MCP Streamable HTTP endpoint, the MCP plugin's `tap_api` route at `/api/mcp/` (ruling l1), on the registry, carrying the registry's tools to OAuth-authenticated agents; specified in the plugin's own spec (changed 2026-12-03, Q6: was in `tap_ai`) |
| req-tap-ai-bounds | [Bounds Required, Values Measured](#bounds-required-values-measured) | In Development | Rate, concurrency and statement time are required settings with no default; a network adapter such as the MCP plugin refuses to start while any is unset; there is no row bound, and the response size has a fixed 16 MiB backstop in code; a result over it is refused with a remedy, never truncated; the paged tools' page target is a design constant, not a bound (changed 2026-12-01, Q119b; changed 2026-12-07, Q21, Q22a) |
| req-tap-ai-audit | [Every Call Logged](#every-call-logged) | Implemented | One structured log record per call with actor, delegator, client, tool, sizes, duration and outcome; reads are not grid nodes (extended 2026-12-04 by `req-tap-ai-audit-search`) |
| req-tap-ai-audit-search | [Search Calls Name The Search](#search-calls-name-the-search) | Proposed | A `grid.search.run` record also carries the resolved stored Search's name and mode, never raw input; an unresolved name is `<unknown>` |
| req-tap-ai-skill | [Agents Steered To The Tools](#agents-steered-to-the-tools) | Implemented | A repo skill makes the tools the first choice for grid reads in development sessions |
| req-tap-ai-acceptance | [Accepted Against User Questions](#accepted-against-user-questions) | Proposed | A written set of user questions over demo grids, each answered through the tools alone with its evidence cited (changed 2026-12-01, Q119e) |
| req-tap-ai-read-only | [Read Only In Phase 1](#read-only-in-phase-1) | Retired | The registry refuses a write-class tool until `req-tap-ai-write-tools` is built (the 2026-12-28 amendment of `req-ai-readonly-v0` lifts nothing by itself) |
| req-tap-ai-write-tools | [Write Tools](#write-tools) | Implemented | The registry admits a write-class tool that a requirement specifies; it runs as the caller through the owning app's service function, and its call record names the batches it landed |
| req-tap-ai-tool-may-require | [Capabilities Only Some Inputs Need](#capabilities-only-some-inputs-need) | Implemented | A tool may declare capabilities that only some inputs need: grantable as scopes, not demanded before the call, and checked by the tool before it writes. |

---

### The tap_ai App
----
RID: `req-tap-ai-app`

Status: `Implemented`

`tap_ai` is a new first-party Django app, peer to `tap_grid`, `tap_cares` and `tap_auth`, and the home `req-ai-surface` names for TAP's AI integration. This spec reconciles with that requirement rather than duplicating it: `req-ai-surface` states what the app is for (read-only graph reasoning, capability-gated, actor-bound), and this spec is the first slice of how.

#### Implementation

- **It owns:** the tool registry, the five phase 1 read tools, the Gryphon dialect help and the history timeline tool, the CLI adapter (`manage.py agent_tools`), the call log records, the agent-steering skill and the acceptance question set.
- **It does not own the MCP endpoint** (owner ruling 2026-12-03, Q6). `/mcp` is planned as a plugin that calls the registry, so `tap_ai` stays the mechanism and each AI protocol integration sits on top of it. The plugin brings its own MCP library, which is how a plugin already brings the client library for the system it reaches (`req-tap-cares-v0-emitter`), so core takes no MCP dependency.
- **It does not own:** authentication. Tokens, the OAuth server, the token middleware, the delegated agent actor and the agent reader role are `tap_auth` (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`). Graph, Search, run and plugin data stay with their owning apps; `tap_ai` calls their service functions.
- **What the build adds** to make it a real app: `tap_ai/apps.py` and the package, an `INSTALLED_APPS` entry, a Subsystems row in `architecture.md` (which today says there is no `tap_ai` app) through the `update-architecture` skill, and the skill wired by `wire-skills`. This spec adds only the `tap_ai/specs/` folder.
- **Later slices** live in this app too: the in-app chat agent and the model-access layer under it (a provider-neutral layer of the LiteLLM kind; which one is open), and phase 2's write tools. Integrations that speak a particular AI protocol, MCP first, are plugins on top of that mechanism (Q6, 2026-12-03).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-app-1 | Installed Core App | Implemented | `tap_ai` is in `INSTALLED_APPS` and has an `architecture.md` Subsystems row. | Changed 2026-12-03 (Q6): `/mcp` is reserved by the MCP plugin, not by `tap_ai`. |
| req-tap-ai-app-2 | No Auth Logic | Implemented | `tap_ai` contains no token validation, OAuth or role logic; it reads the caller `tap_auth` bound. | |

---

### One Tool Registry
----
RID: `req-tap-ai-registry`

Status: `Implemented`

Agent tools live in one transport-neutral registry in `tap_ai`. The phase 1 tools are `tap_ai` code too. Each calls the service functions of the app that owns the data it reads (`tap_grid` for queries, Searches, the schema and history, `tap_cares` for runs, `tap_plugins` for plugins) and holds no data logic of its own.

#### Implementation

- **A tool declaration** carries: a dotted name (`grid.query`, `grid.search.run`); a description written for a model to read; an input JSON Schema and an output JSON Schema, every property described (`req-ai-machine-legible`); the capability the call requires; its class (`read` in phase 1); and the service-layer function it calls.
- **Calls run in-process.** An adapter resolves the caller, binds it into `CallerContext`, validates the input against the tool's schema, calls the tool's function, and validates the output against its output schema before returning it. No adapter reaches a tool through HTTP or through another adapter. An output that fails its schema is refused with a generic message and the failing schema path, never jsonschema's own message, which quotes the rejected value.
- **Listing is filtered.** `list` returns only the tools whose required capability the caller holds after every narrowing (a token's scopes, `req-tap-auth-oauth-scopes`). A tool the caller cannot use is absent, not listed and then refused.
- **Errors are typed.** A refused call returns the service layer's typed error (denial, not found, invalid input, bound exceeded, unsupported Search mode) with a stable code and, for a denial, the missing capability's name. A refusal that the caller can work around names the remedy. An unknown tool name is refused with `unknown_tool`, listing as `known` only the tools the caller's own filtered `list` shows.
- **Others contribute later.** Phase 1 registers only `tap_ai`'s own tools. Another app or a plugin declaring tools into the registry is phase 2, under the plugin-capability mechanism.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-registry-1 | Declared Once | Implemented | Each phase 1 tool is declared once in `tap_ai`, with a described input and output schema, a required capability and a class; the CLI, and the MCP plugin once built, list the same tool set from the same registry. | |
| req-tap-ai-registry-2 | Schemas Enforced Both Ways | Implemented | An input that fails the tool's schema is refused before the tool runs; an output that fails its schema is a server error, not a returned result. | |
| req-tap-ai-registry-3 | Listing Follows Capability | Implemented | A caller without a tool's capability does not see it in `list`, and calling it by name returns the typed denial naming the capability. | |
| req-tap-ai-registry-4 | No Tool Logic In Adapters | Implemented | Neither the CLI nor the MCP plugin contains query, Search, schema, run or plugin logic; each only resolves the caller, validates and calls the registry. | |

---

### App-Declared Tools And Listed Exposure
----
RID: `req-tap-ai-plugin-tools`

Status: `In Development`

Owner rulings 2026-12-04, Q27 and Q44a–c. It amends `req-tap-ai-registry`, whose text stands as the record of phase 1 because code claims it: its "declared once in `tap_ai`" wording, and its "others contribute later, under the plugin-capability mechanism" bullet, are superseded by this requirement for every tool an app brings, core or plugin. The RID keeps its first name; the requirement now covers any app.

#### Implementation

- **Any app declares its own tools** (owner ruling 2026-12-04, Q44a). Any app, core or plugin, declares its tools in its own module and its own spec, and registers them from its own `AppConfig.ready()`, through the same `tap_ai.registry.register()` and the same checks (described schemas, a known capability, the read class while `req-ai-readonly-v0` stands). `tap_ai` keeps only the registry, the adapters, the call audit and the bounds, not the domain tools.
- **Named and recorded with their app.** Core tools keep area names (`health.report`, `grid.query`); a plugin tool is named `<plugin_slug>.<tool>`, and a plugin cannot register a name outside its own slug. The registry records the app that registered every tool, so the tool list, `describe` and each call record show where it lives.
- **Registration order does not matter** (owner ruling 2026-12-04, Q44b). A registration made before the registry is ready is queued and applied once it is, whatever the order of apps in `INSTALLED_APPS`; the same checks apply when it lands, and a refusal then fails start-up as it would have at once.
- **Moving the existing tools is a follow-up** (owner ruling 2026-12-04, Q44c). The phase 1 tools that live in `tap_ai` today (`grid.*`, `cares.run.inspect`, `plugins.list`, `grid.history.timeline`) move to their owning apps in a follow-up change, not in the pull request that adds this requirement; until then they are registered by `tap_ai` and show `tap_ai` as their app.
- **As built, 2026-12-04 (tap#1663).** The call is `tap_ai.registry.register(tool, *, app=<the registering AppConfig>)`: `app` is required, never inferred, and the registry stores its label on the tool (`Tool.app`). `describe` and every `list` entry carry it as `app`, and the call record carries it as `app` (`None` when no registered tool is named). `tap_ai`'s own `ready()` calls `registry.mark_ready()`, which applies every queued registration in arrival order through the same checks, then registers `tap_ai`'s own tools as app `tap_ai`. A second registration of a taken name is refused, naming the app that holds it and the app that tried. The first core app to use this is `tap_health` (`health.report`, `specs/spec-tap-health-v0.md` `req-tap-health-agent-tool`), which `INSTALLED_APPS` orders before `tap_ai`, so its registration is queued on every start. The plugin-only parts (`-1` to `-4`: the slug rule, plugin capability limits, `/mcp` listing) are not built by that change.
- **Existing capabilities only, for now.** Until plugins can declare capabilities, a plugin tool must require an existing core capability.
- **Listed exposure.** The MCP route (`/api/mcp/`) exposes a tool, core or plugin, only when the install's configured tool list names it ("listing affordances"). That list is the `tools` setting in `/mcp`'s own run configuration, read live on every request, so removing a tool from it takes effect on the next request (`req-tap-api-route-switch-5`; changed 2026-12-06 for l1, was "the configuration revision the receiver's activation binds covers it"); everything else is absent from its `tools/list` and refused as unknown. The CLI, inside the perimeter, sees every registered tool, filtered by capability as today.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-plugin-tools-1 | Same Checks For Plugins | Proposed | A plugin tool registered from its `ready()` is refused for each reason a core tool is, and one that passes is listed and called through both adapters exactly as a core tool. | |
| req-tap-ai-plugin-tools-2 | Named By Slug, Provenance Shown | Proposed | A plugin tool not named `<plugin_slug>.<tool>` for its own slug is refused; a registered one shows its plugin in `list`, `describe` and every call record. | |
| req-tap-ai-plugin-tools-5 | Core App Registers Its Own Tool | Implemented | A core app other than `tap_ai` registers a tool under an area name from its own `AppConfig.ready()`; it passes the same checks, and is listed and called through both adapters. | Owner ruling 2026-12-04, Q44a. Built 2026-12-04 with `tap_health`'s `health.report`; the MCP adapter does not exist yet, so "both adapters" is the CLI and the in-process registry call. A duplicate name is refused naming both apps. |
| req-tap-ai-plugin-tools-6 | Every Tool Shows Its App | Implemented | For every registered tool, core or plugin, `list`, `describe` and every call record name the app that registered it. | Owner ruling 2026-12-04, Q44a. |
| req-tap-ai-plugin-tools-7 | Registration Before Ready Lands | Implemented | With a test app ordered before `tap_ai` in `INSTALLED_APPS` registering a tool from its `ready()`, the tool is registered once the registry is ready, passes or fails the same checks, and is listed; with the order reversed, the result is the same. | Owner ruling 2026-12-04, Q44b. The test builds a fresh `django.apps.registry.Apps` in each order. |
| req-tap-ai-plugin-tools-3 | Core Capability Required | Proposed | A plugin tool naming a capability that is not a registered core capability is refused at registration. | Until plugins can declare capabilities. |
| req-tap-ai-plugin-tools-4 | Listed Tools Only On `/mcp` | Proposed | A registered tool absent from the install's configured tool list (the `tools` setting of `/mcp`'s run configuration) does not appear in `/mcp`'s `tools/list` and is refused as unknown by `tools/call`, while the CLI lists and calls it. | `req-tap-cares-receiver-mcp-3`. |

**Note, 2026-12-04 (owner ruling 2026-12-04, Q39b): declarations, not an enforced read-only path.** A plugin tool's `read` class and its required core capability are declarations the registry checks at registration. They do not make the tool's execution read-only: a plugin tool's own code can write outside policy through a write path no check mediates, outside the receiver's reception record too. This is accepted on the same grounds as Q30d for `module` Searches: callers are authenticated and inside the perimeter, plugin code is reviewed code, and the operator must list a tool before `/mcp` exposes it. What remains is this registry's call record: the tool's name, the caller and the outcome (`req-tap-ai-audit`). The named residual risk is in `req-tap-cares-receiver-mcp`.

---

### A Tool Declares Every Capability It Needs
----
RID: `req-tap-ai-tool-capabilities`

Status: `Implemented`

Answers the #1711 review (Codex 1): a scope check that admits a tool on one capability bounds only the tool's entry, not the service calls it makes inside. The owner's design stands: one check at the top of each call, no check per operation (owner ruling 2026-12-05, Q72a; owner direction 2026-12-05, check permissions once at the top and proceed). This closes the gap inside that design, by what the tool declares. It amends `req-tap-ai-registry`'s single "capability the call requires", whose text stands as the record of phase 1 because code claims it.

#### Implementation

- **The declaration carries the full set.** A tool declares every capability any service call or batch it makes requires, not only the one that admits it. `grid.history.timeline` declares both `grid.read_history` and `grid.read`, because `tap_grid.history.timeline` requires both (its rule 7). A tool whose service calls need one capability declares a set of one. A declaration names its admitting capability (`capability`, the one its own service entry checks first) and the rest of the set (`also_requires`); the whole set is the tool's `capabilities`. Registration checks every member: an unknown capability, or one named twice, is refused.
- **Listing and the top check use the whole set.** A tool is listed only when the caller holds every capability in its set (after every narrowing), and `tap_ai.registry.call` authorizes the whole set once, before the tool runs. Through `/mcp`, the token's scopes must cover the whole set as well (`req-tap-auth-oauth-scopes`). `list` and `describe` show the full set. For a tool that declares `may_require`, the set this bullet speaks of is its required set, the admitting capability and `also_requires`; `list` and `describe` still show all three parts (`req-tap-ai-tool-may-require`).
- **So a nested call of a tool with no `may_require` never needs a capability the top check did not cover.** A tool that declares `may_require` is the one exception: its own check of what the input needs covers those capabilities before any write (`req-tap-ai-tool-may-require` rule 5). Nested service calls and batches run with the human's live permissions (owner ruling 2026-12-05, Q72a), which hold every capability in the checked set; they are authorized at their own tops as the human, under the token's ceiling: since contract amendment SC1–SC5 (owner ruling Q8a, 2026-12-06) `tap_auth.policy` applies the bound `scope_ceiling` to every check, nested ones included, as a backstop. A nested check outside both the declared set and the ceiling is therefore refused, and the registry reports it as a declaration defect (`execution_failed`), never a step-up. This is the accepted model: the human bounds everything the call does, and the token's scopes bound which tools, with their required sets, are admitted.
- **An omission is a declaration defect.** A tool whose code needs a capability outside its declared set is a defect in the declaration, found by a test (`-2`), not by a run-time check per operation. Code that writes outside policy altogether remains the named residual risk of `req-tap-cares-receiver-mcp` (Q30d, Q39b).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-tool-capabilities-1 | Whole Set Gates The Call | Implemented | `grid.history.timeline` declares `grid.read_history` and `grid.read`; a caller holding `grid.read_history` alone does not see it in `list`, and its call is refused before the tool runs; a caller holding both sees and runs it. | #1711 review, Codex 1. Owner ruling 2026-12-05, Q72a. |
| req-tap-ai-tool-capabilities-2 | No Capability Outside The Set | Implemented | For every registered tool, a test runs it as a caller holding every capability and records each capability `tap_auth.policy` authorizes during the call; every one is in the tool's declared set. | #1711 review, Codex 1. Replaces a per-operation check (owner direction 2026-12-05). A tool that dispatches to several implementations is exercised once per dispatch path: `grid.search.run` once per Search mode (`gryphon`, `orm`, `module`), `cares.run.inspect` once per selector (run, job, run configuration), so every path core dispatches through is inside the declared set (tap#1718, point 3). A plugin's own `module` runner is held to the same declared set: every capability its policy-checked calls need must be inside `grid.search.run`'s set. The test exercises core's dispatch with a fixture runner and cannot run every installed plugin's runner, so a runner that needs more is a declaration defect, still refused at run time by the nested policy check: `capability_denied` when the human lacks the capability, and `execution_failed` naming it when the token's scopes leave it out (never a step-up). Only code that writes outside policy altogether is the named residual risk of Q30d (changed 2026-12-07, #1847 review). |

**The declared sets, 2026-12-06.** The `-2` test found what each phase 1 tool's service calls authorize, by running it as a caller holding every capability. The ORM read guard (`tap_grid/read_guard.py`) is a check `tap_auth.policy` makes too: it requires `grid.read` for every read of a guarded table, `EntityType` included, so two tools whose own service gate is another capability need `grid.read` as well.

| Tool | Declared set | Where the second capability comes from |
| --- | --- | --- |
| `grid.query` | `grid.read` | |
| `grid.query.help` | `grid.discover` | Its body reads a packaged file and checks nothing. |
| `grid.schema.describe` | `grid.discover`, `grid.read` | `tap_grid.type_catalog` reads `EntityType`, a guarded table. |
| `grid.search.list`, `grid.search.describe` | `grid.read` | |
| `grid.search.run` | `grid.read` | Exercised through a `gryphon`, an `orm` and a `module` Search; the `module` path through a test runner, since a module runner's own code is outside every declaration (Q30d). |
| `cares.run.inspect` | `grid.read` | By run and by job, with a minted node. |
| `plugins.list` | `plugins.read`, `grid.read` | `tap_plugins.report.build_report` reads `EntityType`, a guarded table. |
| `health.report` | `health.read` | Its probes, every one selected, check nothing for the caller. |
| `grid.history.timeline` | `grid.read_history`, `grid.read` | `tap_grid.history.timeline` (its rule 7), and the history read guard on `search_readonly`. |

The test records a check the read guard makes only when the statement it guards reads a guarded table: the guard asks `policy.can(grid.read)` before every statement, but only a guarded read depends on the answer.

---

### Named Caller, No Bypass
----
RID: `req-tap-ai-caller`

Status: `Implemented`

Every tool call runs as a named actor through the service layer (`req-tap-auth-actor-model`, `req-tap-auth-service-boundary`). This is the requirement the 2026-11-30 assessment makes load-bearing: agents reached for the superuser because no supported read existed.

#### Implementation

- **The MCP endpoint** (the MCP plugin's route at `/api/mcp/`): the caller IS the human (owner ruling 2026-12-05, Q72a). `tap_auth`'s credential middleware resolves the token to its human (`req-tap-auth-oauth-delegated-actor`; contract #2 on tap#1766), `CallerContextMiddleware` binds that human with the token's `scope_ceiling`, and the route passes that bound caller to `tap_ai.registry.call`. The token's scopes are not a parameter of `call`: they reach the registry as the bound caller's `CallerContext.scope_ceiling`, which `CallerContextMiddleware` sets for an `oauth_bearer` or `idp_jwt` request only (`None` for every other caller; an empty set grants nothing). The adapter passes its install tool list as `listed=`, a required argument the CLI passes as `None`. The registry checks `ai.delegate` before resolving the name, then the tool's required capabilities and the ceiling once, at the top of the call, and computes the missing scopes of a step-up itself (unified-systems-com/tap#1766, amendment SC1–SC5; owner ruling 2026-12-06, Q8a, replacing the `scopes=` parameter this bullet described). A tool requires its required capability set (`req-tap-ai-tool-may-require`; the whole declared set for a tool with no `may_require`). So `/mcp` shows exactly the tools the human's capabilities (and the token's scopes) allow, within the bound tool list. Under the shared `tap_cares.receiver` actor of the Q71 interim it would instead have hidden `grid.query.help`, `grid.schema.describe`, `plugins.list` and `grid.history.timeline` from every caller, because that actor lacks `grid.discover`, `plugins.read` and `grid.read_history`.
- **The CLI adapter** binds the actor its caller names explicitly (`req-tap-ai-cli`). It has no default actor, and naming the superuser is not a shortcut: a call is authorized exactly as that user's UI request would be.
- **Reads go through the canonical read path.** Graph reads use Gryphon or a stored Search on the read-only role (`req-grid-search-canonical-read`, `req-grid-search-readonly.sec`); registry and run reads use their owning app's service functions. No tool issues raw SQL, and no tool reads `Entity.objects` or `Edge.objects` outside those functions.
- **No `acting_as` in tools.** A tool never switches identity; `acting_as` stays reserved for program actors at a no-request boundary and for delegation, as `req-tap-auth-actor-model` says. `tap_auth`'s credential middleware binding the token's human before an MCP call is that delegation, made by core outside any tool, not a workaround: the forbidden workaround is a tool or script switching to an identity other than its caller's, such as the superuser (owner ruling 2026-12-05, Q72a).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-caller-1 | Bound Actor Required | Implemented | A tool call with no resolvable actor is refused with `missing_actor` before the tool runs, through both adapters. | |
| req-tap-ai-caller-2 | Same Answer As The UI | Implemented | The same query run as the same user through a tool and through the UI's Search path returns the same rows, and a user lacking `grid.read` is denied both. | |
| req-tap-ai-caller-3 | No Raw Reads | Implemented | A source scan finds no raw SQL, no `connection.cursor`, no `acting_as` and no direct `Entity.objects` or `Edge.objects` read in any tool function. | |

---

### Gryphon Query Tool
----
RID: `req-tap-ai-query`

Status: `Implemented`

`grid.query` runs a Gryphon query with parameters and returns its rows. It is the tool agents already improvise most often, as `execute_gryphon_raw` inside a shell script.

#### Implementation

- **Input:** the Gryphon text and a parameter object. **Output:** the rows in Gryphon's row shape, the columns, and the row count.
- **Paged by cursor, from the built result** (owner rulings 2026-12-07, Q21a, verbatim "Q21 a yes", and Q22a, verbatim "Q22a yes"; replacing Q119b's "no paging in phase 1"). Cursor pagination is the rule for a tool that can return a large set: the tool takes an optional `cursor` and returns `next_cursor`, with a page size the tool chooses (MCP's pagination: "page size is determined by the server"). Gryphon still executes the whole query and materialises its envelope before any page is cut (tap#1455), so every call runs the query whole and returns one page of it, and a later call carrying the cursor runs it again and returns the next page. Paging bounds what a call returns, not what it executes; database-side paging is tap#1455, later. The shared mechanism is `tap_ai.tools.paging`:
  - **One response when it fits.** A call without a cursor whose whole encoded output is within the page target returns it exactly as before: no `page`, no `next_cursor`. Otherwise the response is one page: `nodes`, `edges`, `rows`, `columns`, `counts` (this page's), `warnings`, `page` (`offset`: the items before this page, counting rows, then nodes, then edges; `total`: the whole result's counts) and, unless it is the last page, `next_cursor`. Every page carries the whole result's `columns` and `warnings`.
  - **The page target is a design constant, not a setting:** 20,000 characters of the tool's whole encoded output (`tap_ai.tools.paging.PAGE_TARGET_CHARS`), derived from the client's limit. Claude Code saves an MCP result to a file past 25,000 tokens or 50,000 characters (code.claude.com/docs/en/mcp); a tool with an output schema may return its JSON twice (`structuredContent` and, as MCP recommends, the same JSON as text), so one copy stays under half the character threshold, with a fifth of that half left for the framing; the encoding is ASCII-only and a token covers at least one byte, so one copy is also under the token threshold. A page is filled item by item, each item's canonical encoding counted, and always holds at least one item, so an item larger than the target is a page of its own and paging still progresses. A page over the byte backstop (only a single item can be) is refused `result_too_large`.
  - **The cursor is opaque and tamper-evident.** It is signed with `django.core.signing` (the instance's `SECRET_KEY`, a salt of its own) and carries the offset, the tool's name, a keyed fingerprint (`salted_hmac`) of the exact call (the query text, `params`, `layer`, and the caller's user id) and a keyed digest of the whole ordered result it was cut from; keyed so that a cursor reveals no input value and no row. It never expires: an expiry would be a limit chosen without a measurement. A cursor that does not verify, or that was issued for another tool, other inputs or another caller, is refused `invalid_input` before the query runs, with a message that says to call again without a cursor.
  - **A cursor grants nothing.** Every call is authorized as its caller and runs as its caller, so a cursor cannot widen anyone's access. It is still bound to the caller's user id: otherwise a second user replaying the first user's cursor would learn from the digest check whether the first user's result equals their own; the result digest is keyed by that same binding, so two callers' cursors over one result carry different digests and cannot be compared by reading them either; and a leaked cursor would be usable by anyone holding the same inputs.
  - **Order.** Offset paging over a re-run is right only when the re-run yields the same sequence. Gryphon gives a deterministic order when the query declares `ORDER BY` (ties broken by `entity_id`, or by an aggregate's group columns); without one the order is the database's (`Entity` and `Edge` default to newest first, and ties are possible). So a result that pages, from a query that declares no `ORDER BY`, is first put in a canonical order: rows by their canonical encoding, then nodes and edges by `entity_id`. A result that fits in one response keeps the executor's order, as before.
  - **A changed result is refused, never mis-paged.** On a call with a cursor the re-run result's digest is compared with the cursor's; if the grid changed in between, the call is refused `cursor_stale` and nothing is returned, so a page never repeats or skips an item silently. The remedy is to call again without a cursor.
  - **The audit record** of a page is that call's one record (`req-tap-ai-audit-1`), its rows the page's rows; the whole result's total is not recorded (it is in the response's `page.total`).
- **Over the backstop, refused; never truncated.** A page whose encoded size exceeds the byte backstop of `req-tap-ai-bounds` is refused with `result_too_large`, naming the bound (`bytes_per_response`), its limit, the size the query produced, and the remedy: narrow the query (a tighter `WHERE`, fewer `RETURN` columns) or add a `LIMIT`. Since a page holds more than one item only while under the 20,000-character target, this is a single item over 16 MiB, or metadata every page repeats (warnings, columns, a Search's summary) that is itself over it; how metadata-heavy results page is tap#1858. There is no row bound (changed 2026-12-07, Q21b; it named the row bound too). The tool never returns part of a result without saying so: a page carries `page` with the whole result's totals and a `next_cursor` until the last.
- **Execution** is Gryphon's own executor on the `search_readonly` connection (`req-grid-search-readonly-role.sec`, `req-boot-search-role`), so the database refuses a write and the role's statement limits apply, whatever the query says.
- **Capability:** `grid.read`.
- **Gryphon's rules apply unchanged.** A query Gryphon refuses is returned as Gryphon's error with its named remedy; the tool adds no rewriting and no fallback.
- **Bounds:** the statement time comes from `req-tap-ai-bounds`, its value unset in this spec; the byte backstop is the fixed 16 MiB of `req-tap-ai-bounds`, and there is no row bound (changed 2026-12-07, Q21).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-query-1 | Rows From Gryphon | Implemented | Within the bounds, `grid.query` returns the same rows as Gryphon's executor for the same query and parameters, all of them: in one response when they fit the page target, else across its pages (`-5`). | Changed 2026-12-01 (Q119b): was paged by cursor. Changed 2026-12-07 (Q21a, Q22a): paged again, from the built result. |
| req-tap-ai-query-2 | Read-Only By Role | Implemented | A query is executed on the `search_readonly` connection; a write attempted through it is refused by the database. | |
| req-tap-ai-query-3 | Errors Passed Through | Implemented | A query Gryphon rejects returns Gryphon's error code and remedy, and nothing executes. | |
| req-tap-ai-query-4 | Over A Bound, Refused With A Remedy | Implemented | A query whose encoded page exceeds the byte backstop returns `result_too_large` naming the bound, the produced size and the remedy (narrow the query or add `LIMIT`), and no rows; the same query with a `LIMIT` that brings it under the backstop succeeds. | Added 2026-12-01 (Q119b). Changed 2026-12-07 (Q21): was "the row or byte bound"; the row bound is retired and the byte bound is a fixed backstop. Changed 2026-12-07 (Q22a): the backstop measures a page, which is over it only when one item is. |
| req-tap-ai-query-5 | Paged By Cursor | Implemented | A result larger than the page target comes back across pages: following `next_cursor` from the first call returns every row once, in the query's `ORDER BY` order or, without one, the canonical order; each page with more than one item is within the target, each carries `page` with its offset and the whole result's totals, and only the last has no `next_cursor`; a result within the target comes back in one response with neither. A tampered or foreign cursor, or one sent with other inputs, to the other paged tool or by another caller, is refused `invalid_input`; a cursor whose result has changed since it was issued is refused `cursor_stale`. | Added 2026-12-07 (owner rulings Q21a, Q22a). |

---

### Stored Search Tools
----
RID: `req-tap-ai-search`

Status: `Implemented`

Stored Searches (`req-grid-search-obj`) are TAP's named, reviewed queries, the same ones pages and panels run. Three tools expose them: `grid.search.list`, `grid.search.describe` and `grid.search.run`.

#### Implementation

- **`grid.search.list`** returns each visible Search's entity id, name, description, mode (`gryphon`, `orm` or `module`) and root, filterable by text and by mode. A Search's names are not unique, so `describe` and `run` select by name or entity id, and refuse a name several Searches share as `ambiguous`, listing their entity ids.
- **No owning plugin in phase 1** (owner ruling 2026-12-03, Q3). An earlier draft returned each Search's owning plugin and filtered by it, but no Search records one: Searches are keyless entities that plugin bundles seed, with no plugin field. The gap is backlogged as tap#1559.
- **`grid.search.describe`** returns one Search's description, its `input_schema` with defaults, and its result columns, so an agent learns how to call it without reading code.
- **`grid.search.run`** runs a Search by name with inputs, validated against its `input_schema` with defaults filled exactly as the UI path fills them, and returns the whole result under the same rule as `grid.query`: in one response when it fits the page target, else a page at a time by cursor, exactly as `grid.query` pages (changed 2026-12-07, owner rulings Q21a and Q22a, replacing "there is no paging in phase 1"). The Search runs whole on every call, a cursor's included. The cursor is bound to the Search the selector resolved to (so a cursor from a call by `name` continues a call by `entity_id`), the inputs as given, the `layer` and the caller. A Search's declared `max_limit` is honoured as a cap, not a page: a run whose result is over it (counted as the projected rows, else the Search's primary side) is refused with `result_too_large` naming `max_limit`, the limit, the size produced and the remedy (narrow the inputs, or ask `grid.query` with a `LIMIT`), and never cut; paging happens within the allowed result. A Search with no `max_limit` has no row cap; each page is still subject to the registry's fixed 16 MiB byte backstop (`req-tap-ai-bounds`; changed 2026-12-07, #1834 review). `default_limit` is the UI's page size and is not the tool's page. Order: a `gryphon` Search is ordered as `grid.query` orders its text (its `ORDER BY`, else the canonical order when it pages); an `orm` or `module` Search pages in its runner's own order, which its author declares and the tool cannot read, so a runner whose order changes between runs is refused `cursor_stale` on its next page, never mis-paged. (2026-12-03, owner ruling Q16: the ignored max_limit was a bug.)
- **Every Search mode runs through the CLI** (owner ruling 2026-12-02, Q120c, replacing Q119a's Gryphon-only rule). `gryphon`, `orm` and `module` Searches all run through the Search service, so a Search returns the same rows to an agent as to a page.
- **The CLI is inside the trust perimeter.** Its callers are agents and people already inside the container (*Named Caller, No Bypass* and *CLI Adapter*), so the tool gives them the internal capabilities the platform has rather than limiting them in the name of security. Security restrictions go where callers come from outside the perimeter: `/mcp`, in the OAuth phase.
- **What this spec does not claim.** A `module` runner is handed the `search_readonly` alias (`tap_grid/search.py`, `_execute_module_search`), but nothing stops its code from writing through the default connection (tap#1454). The tool's `read` class describes what a Search is for; it is not an enforced boundary for module runners. Whether `/mcp` runs `module` Searches before tap#1454 lands is decided with the rest of `/mcp`'s restrictions in the OAuth phase.
- **Capability:** `grid.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-search-1 | Describe Without Code | Implemented | `grid.search.describe` returns the Search's description, `input_schema` and defaults, and result columns. | |
| req-tap-ai-search-2 | Same Rows As A Page | Implemented | For a Search of any mode within the bounds, `grid.search.run` with the same inputs returns the whole result, the same rows as the Search service gives a page, defaults included, in one response or across its pages (`-5`); a result over the Search's declared `max_limit` is refused with `result_too_large` naming it, never truncated or paged, and a Search with no `max_limit` returns everything. | Changed 2026-12-02 (Q120c): every mode, replacing Q119a's Gryphon-only rule. Changed 2026-12-03 (owner ruling Q16: the ignored max_limit was a bug). Changed 2026-12-07 (Q21a, Q22a): across pages. |
| req-tap-ai-search-3 | Inputs Validated | Implemented | An input that fails the Search's `input_schema` is refused before the runner is invoked, with the schema error. | |
| req-tap-ai-search-4 | Every Mode Through The CLI | Implemented | Through the CLI, `grid.search.run` runs a `gryphon`, an `orm` and a `module` Search and returns each one's rows; none is refused for its mode. | Changed 2026-12-02 (Q120c): was "non-Gryphon Searches refused" (Q119a). No read-only enforcement for module runners is claimed (tap#1454). |
| req-tap-ai-search-5 | Paged By Cursor | Implemented | A run larger than the page target comes back across pages: following `next_cursor` returns every row once, in the runner's order (or, for a `gryphon` Search whose query has no `ORDER BY`, the canonical order paging imposes), each page carrying `page` and only the last without `next_cursor`; a run within the target comes back in one response with neither; a row larger than the target is a page of its own; a run over `max_limit` is refused whole, and one within it pages; a cursor sent with other inputs is refused `invalid_input`, and one whose re-run result differs (a changed grid, a runner whose order is not stable) is refused `cursor_stale`; each page is one call record whose rows are that page's; through the CLI each page is one JSON document. | Added 2026-12-07 (owner rulings Q21a, Q22a). |

---

### Schema Describe Tool
----
RID: `req-tap-ai-schema`

Status: `Implemented`

`grid.schema.describe` tells an agent what the grid can hold: entity types, their fields with descriptions, edge types and which types they connect. In the assessment, agents learned these shapes by reading model code and GRIFT seed files by hand.

#### Implementation

- **Without arguments** it lists entity and edge types with their descriptions and owning plugins. **With a type name** it returns that type's fields (name, JSON type, description, whether required), its natural key (as `identity`: the key fields, or keyless with the reason), its declared inbound and outbound edges, and its default dimensions.
- **Source:** the grid registry (`req-grid-registry`) and each model's declared field schema. It reads the registry, never graph data.
- **Capability:** `grid.discover`, which is less sensitive than `grid.read` and which the agent reader role holds (`req-tap-auth-oauth-agent-role`). Its declared set also holds `grid.read` (`req-tap-ai-tool-capabilities`): the catalog is read from `EntityType`, which the ORM read guard protects with `grid.read`, so a caller holding `grid.discover` alone is refused by the guard (found 2026-12-06 by the `-2` test of that requirement). Admitting the catalog under `grid.discover` alone would be a change to the read guard, not to this tool.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-schema-1 | Types And Edges | Implemented | The tool lists every registered entity and edge type with its description and owning plugin, and for one type returns its fields with descriptions, natural key and declared edges. | |
| req-tap-ai-schema-2 | Discovery Only | Implemented | The tool requires `grid.discover`, returns no node or edge data, and a caller without `grid.discover` cannot list it. | |

---

### Run Inspect Tool
----
RID: `req-tap-ai-run-inspect`

Status: `Implemented`

`cares.run.inspect` answers "how did this run go, and what did it produce?" — the read three of the six surveyed sessions asked for. Phase 1 answers it from two things only (owner ruling 2026-12-01, Q119d): the run's sealed report and the results the run minted.

**It depends on the run report.** The report contract is `req-tap-cares-run-report` and `req-tap-cares-run-report-pointers` in `tap_cares/specs/spec-tap-cares-run.md`, tracked by tap#1447. That contract landed in tap PR 1459 (v0.6.4), and the tool is built on it (owner ruling 2026-12-03, Q5: run inspect ships in the step 2 PR of tap#1452).

#### Implementation

- **Selectors:** a run id, a collection, emission, action or reception job id, or a run configuration id with a count of its most recent runs to return, newest first. There is no row bound on the count (changed 2026-12-07, Q21b); the answer is under the byte backstop, and there is no paging in phase 1.
- **The report:** the run's lifecycle status, conclusion and conclusion reason, and its sealed report as stored: per-scope status, authoritative counts, the diagnostics sample with its truncation marker, plugin extension blocks, and the pointers the report carries (the lifecycle batch, produced batches, the owner job). The report is sanitized at seal, so the tool returns it as stored and derives nothing from it.
- **The configuration revision:** the revision of its run configuration the run pinned at its start, as the job holds it: `run_configuration_history_id` and `run_configuration_version`, under those names. A collection job, an emission job and an action job each record it, and so does a reception job, whose revision is the one its receiver's activation bound (`req-tap-cares-receiver-activation`). Both are null for a job that bound no revision (one refused at admission, or closed before its task started) and for a run type that pins none (a plugin's own run node). Maintainer ruling 2026-12-05: the action spec's `req-tap-cares-action-surfaces-3` reads the revision from this tool.
- **Run-minted results:** the nodes of `RunMinted` types whose `tap_run_id` is the run's id (`req-tap-cares-run-id`), found by that field through the read path, under the bound rule of `grid.query`. Nothing is inferred from timestamps.
- **No history of persistent assets.** The tool does not report which persistent entities a run created, re-observed or retired. That history is not stored in a form that can be read back per run: `last_observed_batch_id` moves on every later observation, and the spine's pointers name the current state, not the state a past run left. A per-run answer has to be derived from batch events, which is a backlog item (see *Backlog*), not a phase 1 promise.
- **Capability:** `grid.read`.

> **Decisions the build made (2026-12-03), where the text above left them open.** The read is `inspect_runs` in `tap_cares/services/run_inspect.py`, gated on `grid.read`, and the tool calls only that.
>
> - **By job:** a job id returns that job's own run first, then every other run whose `owner_job_id` names it (a plugin's run node), oldest started first. A job is itself a run (`req-tap-cares-run-collection-job`), so a run id and a job id name the same row for a job; the job selector adds the runs it owns.
> - **By run:** a run id resolves against every installed type carrying `RunMixin`, plugin run types included.
> - **By configuration:** `count` is required with a configuration id and has no default; it is refused with any other selector. A retired configuration's runs are still returned. The order is the run-configuration pages' (`enqueued_at`, newest first).
> - **Which types are run-minted:** the registered node types that inherit `tap_cares.runs.RunMinted` (`req-tap-cares-run-id-8`), read from the model registry and never decided by a field's name (changed 2026-12-30: was the types that declare `run_id` in their `NATURAL_KEY`, which selected a plugin type keyed on a vendor's own `run_id`, Issue# 2043 - tap). Minted nodes are read with one Gryphon query per run and type on the read-only role, in the requested return layer (`lite`, `full` or `extended`, default `full`).
> - **The row count is runs plus minted nodes**, the number of things the answer holds, recorded with the call. Over the byte backstop, the refusal names this tool's remedy (fewer runs, the `lite` layer, or `grid.query` on `tap_run_id` for one large run) rather than the query remedy. (Changed 2026-12-07, Q21b: the row count was checked against a row bound, now retired.)
> - **Lifecycle fields beside the report:** the run's type, owner job id, `started_at` and `finished_at`, as stored, and (from 2026-12-05) the pinned configuration revision, `run_configuration_history_id` and `run_configuration_version`. Nothing else is read off the run row. The tool's output schema is closed, so the two revision fields are declared in it, required and nullable.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-run-inspect-1 | The Sealed Report | Implemented | For a closed run, the tool returns its status, conclusion, conclusion reason and sealed report, byte-for-byte as stored on the run, including per-scope status for a partial run. | Changed 2026-12-01 (Q119d): batches now come only as the report's own pointers. Depends on tap#1447. |
| req-tap-ai-run-inspect-2 | Run-Minted Results | Implemented | The tool returns exactly the nodes of `RunMinted` types whose `tap_run_id` is the run's id, within the bounds, or `result_too_large` with a remedy. | Changed 2026-12-01 (Q119d): was created, re-observed and retired counts per batch. Amended 2026-12-30 with the build of `req-tap-cares-run-id-8`: was "the nodes carrying the run's `run_id`". |
| req-tap-ai-run-inspect-3 | By Configuration | Implemented | Given a run configuration id and a count, the tool returns that many of the configuration's most recent runs, newest first, within the byte backstop. | Changed 2026-12-01 (Q119b): was paged. Changed 2026-12-07 (Q21b): was "within the row bound". |
| req-tap-ai-run-inspect-4 | No Persistent History Claimed | Implemented | The tool's output schema has no field for created, re-observed or retired persistent entities, and inspecting run A after run B has re-observed A's assets returns A's report and minted results unchanged. | Added 2026-12-01 (Q119d). |
| req-tap-ai-run-inspect-5 | The Configuration Revision | Implemented | For a collection, emission, action or reception job that pinned a revision (a reception job's is the revision its receiver's activation bound), the tool returns `run_configuration_history_id` and `run_configuration_version` equal to the job's own; both are null for a job that bound no revision and for a run type that pins none; the output schema declares both fields. | Added 2026-12-05 (maintainer ruling). |

---

### History Timeline Tool
----
RID: `req-tap-ai-history`

Status: `Implemented`

`grid.history.timeline` answers "how did this node or edge change, who changed it, and when?" (2026-12-03, owner ruling Q17 b; history service from tap PR #1581). History is not part of Gryphon: no Gryphon construct reads it (`req-grid-history-timeline`), so without this tool an agent has no supported way to read a row's past versions.

#### Implementation

- **Source:** `tap_grid.history.timeline` (`req-grid-history-timeline`), the single history-read path. The tool calls it with the bound caller and projects its `Timeline`; it holds no history logic and reads no history table itself.
- **Input:** `subject`, the node's or edge's entity id (a UUID string), required; `fields`, an optional list of field names of the subject's type.
- **Output:** `subject_id`, `entity_type`, `recorded_versions`, `expected_versions` and `complete` as `timeline()` returns them, and `entries`, each with `version`, `recorded_at`, `change` (`created`, `changed` or `retired`), `actor`, `batch_id`, `event_start`, `event_end`, `event_precision`, `values` and `changed`. Times are ISO 8601 strings. `values` are the JSON-ready values `timeline()` returns; a stored value of a type it does not convert is refused as a server error naming the field and its Python type, never turned into text.
- **Capability:** `grid.read_history`, so only its holders see the tool listed (`req-grid-history-read-capability.sec`). `timeline()` itself checks `grid.read_history` and `grid.read` on the bound caller before any read, so a caller lacking `grid.read` is refused too.
- **Rows:** the row count is the number of entries, recorded with the call. Over the byte backstop of `req-tap-ai-bounds` the remedy is a narrower `fields` filter (changed 2026-12-07, Q21: the row bound is retired).
- **Failures,** each a typed code whose message and details hold the caller's own input, a type slug or a capability name, never a stored value:

  | Failure | Code |
  | --- | --- |
  | `timeline()` refuses the caller (`PermissionDenied`) | `capability_denied`, naming the missing capability |
  | `subject` is not a UUID | `invalid_input` |
  | No entity has the id, including a purged subject (`LookupError`) | `not_found` |
  | The type declares `TRACK_HISTORY = False` (`HistoryNotTracked`) | `invalid_input`, saying the type does not track history |
  | A name in `fields` is not a field of the type (`ValueError`) | `invalid_input`, naming the field |
  | Any other failure while reading | `execution_failed`, with a generic message |

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-history-1 | Listed Under The History Capability | Implemented | The tool requires `grid.read_history` and `grid.read` (its declared set, `req-tap-ai-tool-capabilities-1`): a holder of both (the viewer role) sees it in `list`, and a caller holding `grid.read` without `grid.read_history` does not see it and is refused on `call` with `capability_denied` naming `grid.read_history`. | Changed 2026-12-07 (#1847 review): named both capabilities, matching `req-tap-ai-tool-capabilities-1`. |
| req-tap-ai-history-2 | Same Entries As The Service | Implemented | For the same caller and subject, the tool returns the same subject id, type, counts, `complete` and entries as `timeline()`, with times as ISO 8601 strings, through the registry and through `manage.py agent_tools call`. | |
| req-tap-ai-history-3 | Field Filter | Implemented | With `fields`, the entries are exactly those `timeline(fields=...)` keeps, with their versions unchanged. | |
| req-tap-ai-history-4 | Failures Typed, No Stored Value | Implemented | A malformed id and an untracked type return `invalid_input` (the latter saying the type does not track history), an unknown or purged id returns `not_found`, and an unknown field returns `invalid_input` naming it; no refusal's message or details carries a value from the subject's stored fields. | |

---

### Loaded Plugins Tool
----
RID: `req-tap-ai-plugins`

Status: `Implemented`

`plugins.list` reports which plugins this instance loaded and from what code, so an agent can say which version produced the data it reads.

#### Implementation

- **Output per plugin:** slug, name, distribution, release, commit, source kind and install mode, whether it is loaded, the plugins it depends on, and a count of what it registers on each surface (entity types, Searches, collectors, emitters and the rest).
- **The commit identifies the code** (owner ruling 2026-12-03, Q4). An earlier draft asked for a source hash too. The install registry keeps the commit from the PEP 610 record but no hash: a wheelhouse sha256 is checked at pre-boot and not kept. The commit names the exact code for every install TAP runs today. A wheelhouse install shows no commit.
- **Source:** the install registry and the boot record (`req-tap-plugin-arch-install-registry`, `req-boot-report`); the tool reads them, it does not import plugin modules to find out.
- **Capability:** `plugins.read`, with `grid.read` in its declared set (`req-tap-ai-tool-capabilities`): `build_report()` reads `EntityType`, which the ORM read guard protects with `grid.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-plugins-1 | What Is Loaded | Implemented | The tool lists every installed plugin with its slug, release and commit, matching the install registry, and with what each registers. | Changed 2026-12-03 (Q4): source hash dropped; the commit identifies the code. |

---

### Gryphon Dialect Help
----
RID: `req-tap-ai-dialect`

Status: `Implemented`

`grid.query.help` teaches Gryphon to an agent that has never seen its source (owner ruling 2026-12-01, Q119e). Gryphon looks like Cypher and is not Cypher: it refuses constructs Cypher accepts, and the development sessions learned its dialect by reading the parser. A remote agent cannot.

#### Implementation

- **Output:** grammar notes and worked examples. The notes cover the clauses and operators Gryphon accepts, where it differs from Cypher, and the refusals an agent will meet with their remedies (apply-or-reject: a query that parses either changes what executes or is refused). Each worked example is a question in words, the Gryphon text, and the shape of its answer.
- **With a topic** (a clause, an operator, an error code) it returns that part only.
- **Source:** the language spec (`tap_grid/specs/spec-grid-traversal-language.md`) is canon. The help is written from it, stored with `tap_ai`, and names the spec it was written from; where the two disagree, the spec wins and the help is the bug.
- **Examples cannot rot.** Every worked example is parsed and executed by a test against a fixture grid on every run, so an example Gryphon no longer accepts fails the build.
- **Capability:** `grid.discover`. It returns no graph data.
- **Same registry, both doors.** It is a tool, not an MCP-only resource, so the CLI carries it too.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-dialect-1 | Notes And Examples | Implemented | The tool returns grammar notes, the differences from Cypher and the common refusals with remedies, and worked examples; with a topic it returns that topic alone. | |
| req-tap-ai-dialect-2 | Examples Executed | Implemented | A test parses and executes every worked example against a fixture grid and fails if any is refused or its answer shape differs. | |

---

### CLI Adapter
----
RID: `req-tap-ai-cli`

Status: `Implemented`

The CLI adapter is the first door. It runs inside the stack, needs no network credential, and replaces the shell scripts development sessions write today. It is the local adapter the layer 2 design already planned, built first.

#### Implementation

- **Command:** `manage.py agent_tools list`, `manage.py agent_tools describe <tool>`, and `manage.py agent_tools call <tool> --input '<json>'` (or `--input-file`).
- **Actor:** the caller names it with `--user-id` (authoritative) or `--email` (a lookup that fails loud on zero or several matches), the selector convention of `req-tap-auth-user-lookup`. There is no default actor and no flag that skips authorization.
- **The trust boundary is the container.** The CLI does not authenticate its invoker: whoever can run `manage.py` inside the stack already holds the database credentials and `manage.py shell`, so naming any user, the superuser included, grants nothing that access did not already grant. The CLI makes that access named, schema-checked and logged; it is not a boundary against it, and it is never reachable from outside the container. It does not refuse superuser or admin actors (owner ruling 2026-12-02, Q120b): whoever is on the host already owns the system, so a refusal would limit internal callers without protecting anything. A formal security design comes when TAP starts making security guarantees, and the restrictions it brings apply where callers come from outside the perimeter, at `/mcp`.
- **Output:** JSON on stdout, exactly the tool's output schema; errors as a JSON error object on stdout with a non-zero exit code; nothing else on stdout. Stdout is the registry's one canonical encoding (compact, sorted keys, ASCII-only, strict JSON with no `NaN` or `Infinity`, no trailing newline), the same encoding the byte backstop measures, so the bytes a caller receives are the bytes the backstop admitted. Input is strict JSON too: a non-finite number, an integer past the interpreter's digit limit, or nesting past its recursion limit is refused as `invalid_input`.
- **Bounds:** the CLI runs under the read-only role's limits and the same fixed byte backstop the registry applies to every adapter (`req-tap-ai-bounds`); there is no row bound (changed 2026-12-07, Q21: was the per-call row and byte bounds, once set). It never truncates. It pages as the tools page (changed 2026-12-07, Q21a, Q22a: was "never pages"): each `call` prints one page as its one JSON document, and the next page is another `call` with `cursor` in its `--input`.
- **A dead database is a typed answer** (added 2026-12-04, owner ruling 2026-12-04, Q43d). Resolving the actor and authorizing a capability both read the database, so with it unreachable nothing can run. A lost connection (`django.db.OperationalError` or `InterfaceError`) while resolving the actor, listing, authorizing a description, or authorizing a call is the registry's typed `database_unavailable` refusal (`tap_ai.registry.database_reachable`), never a traceback; the driver's message, which can carry host, port and role, is dropped. The CLI adds `db`: the `db` health probe's own result (`tap_health.probes.probe_db`: `status`, `code` such as `db.query_failed`, `detail`, an exception type name), and exits 1. A `call` refused this way writes its one record (`req-tap-ai-audit-1`). A database error inside a tool body is the tool's own failure, as before.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-cli-1 | List, Describe, Call | Implemented | `agent_tools list`, `describe` and `call` return JSON matching the registry's tool set, schemas and outputs. | |
| req-tap-ai-cli-2 | Explicit Actor | Implemented | A call without `--user-id` or `--email` is refused; an `--email` matching zero or several users is refused; the call is authorized as the named user. | |
| req-tap-ai-cli-3 | Machine-Clean Output | Implemented | Stdout carries only the JSON result or JSON error; a failure exits non-zero. | |
| req-tap-ai-cli-4 | Database Down Is Typed | Implemented | With the database unreachable while the actor is resolved, while tools are listed or a description authorized, or while a call is authorized, `list`, `describe` and `call` each exit 1 with one JSON error of code `database_unavailable` carrying `db`, the `db` health probe's result (`status`, `code`, `detail`), and no driver text; a refused `call` writes exactly one record with that code. | Added 2026-12-04, owner ruling 2026-12-04, Q43d. |

---

### MCP Endpoint
----
RID: `req-tap-ai-mcp`

Status: `Proposed`

The second door: an MCP server speaking Streamable HTTP at `/mcp`, that carries the registry's tools to remote agents authenticated by OAuth.

**Where `/mcp` is now (rulings l1, f, m; 2026-12-06).** `/mcp` in this spec names the MCP plugin's route, served at `/api/mcp/`: an ordinary `tap_api` plugin route (mounted by `tap_api` at the app label, switched by `manage.py api_route on|off mcp`), authenticated by `tap_auth`'s credential middleware with `Accepts("oauth_bearer")`. It is not a CARES receiver and has no activation, staging or served code. Its settings (`tools`, `allowed_origins`) live on a run configuration that CONFIGURES the `mcp` Receiver node, which is only the settings anchor, and are read live on every request (`req-tap-api-route-switch-5`). The plugin's own spec is `unified-systems-com/mcp-tap` `specs/spec-mcp-v0.md`. Text below that still says "receiver" for `/mcp` predates l1 and reads as "the route".

**Planned as a plugin (owner ruling 2026-12-03, Q6).** The 2026-12-01 ruling placed this endpoint in `tap_ai`, in core. The 2026-12-03 ruling replaces it: phase 1 ships the CLI first, and MCP is introduced later as a plugin built on the registry. `tap_ai` holds the mechanism and MCP is one integration on top of it, so the next protocol does not need core changes. The plugin gets its own spec in its own repository when it is taken up, and that spec carries the acceptance criteria below. This section keeps what any such plugin must honour, so the registry, the bounds and the OAuth design stay aimed at it.

#### Implementation

- **Transport:** MCP Streamable HTTP at `/mcp`. The plugin depends on `mcp-types` (the MCP project's protocol message models, JSON-RPC envelopes, protocol-version registry and per-version validators; it requires only `pydantic` and `typing-extensions`) and hand-writes the dispatch inside the route's handler; it takes neither the full `mcp` SDK, whose only HTTP entry point is an ASGI app, nor a Django wrapper around it (owner ruling 2026-12-06, Q6, after a measured spike of the SDK and `django-stateless-mcp`; replaces "a reviewed MCP library"). `mcp-types` is the plugin's dependency, not core's. `tap_api` mounts the plugin's router at `/api/mcp/` from its `get_api_router()` hook; nothing is reserved separately (ruling l1).
- **Through the registry only.** The plugin lists and calls tools only through `tap_ai.registry` (`req-tap-ai-registry-4`), so a tool is never re-implemented in the plugin.
- **Authentication** is `tap_auth`'s credential middleware, with the route's operation declared `Accepts("oauth_bearer")`, which binds the token's human before the endpoint runs (`req-tap-auth-oauth-middleware`; owner ruling 2026-12-05, Q72a). The endpoint never reads a token itself.
- **Discovery:** an unauthenticated request gets `401` with a `WWW-Authenticate` header naming the protected-resource metadata, so MCP clients find TAP's authorization server.
- **Its resource identifier** (the audience a token for `/mcp` carries) is the instance's `<origin>/api/`, shared by every `/api` bearer route (owner ruling Q8; contract amendments AUD1–AUD6 on tap#1766). It was left to the OAuth phase by owner ruling 2026-12-01, Q119c.
- **Tools:** `tools/list` returns the registry's tools filtered by the caller's effective capabilities (`req-tap-ai-registry`); `tools/call` runs one through the registry, with its input and output schemas.
- **Bounds:** the endpoint refuses to start while any bound is unset (`req-tap-ai-bounds`).
- **Streaming responses** hold a connection open, so how the serving processes handle them (async views, or the call on a worker with events streamed) is decided by measurement in the build.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-mcp-1 | Lists And Calls Through The Registry | Proposed | An authenticated MCP client's `tools/list` matches the registry filtered by its capabilities and by the install's configured tool list, and `tools/call` returns the tool's output. | Changed 2026-12-04: was filtered by capabilities alone; narrowed by `-5` and `-7` (owner ruling 2026-12-04, Q27). |
| req-tap-ai-mcp-2 | Discoverable 401 | Proposed | An unauthenticated request to `/mcp` gets `401` with a `WWW-Authenticate` header pointing at the protected-resource metadata, and no redirect. | |
| req-tap-ai-mcp-3 | Real Client | Proposed | Claude Code connects to `/mcp` through the OAuth flow on a demo instance and answers an acceptance question through it. | This is the OAuth phase's first step, done with one tool before the rest are carried over `/mcp` (`req-tap-auth-oauth-phase-order`). |

These three criteria move to the MCP plugin's spec when it is written (Q6, 2026-12-03); nothing in core implements them.

**`/mcp` was planned as a receiver (2026-12-04); since l1 it is a route (2026-12-06).** The 2026-12-04 plan made `/mcp` the first CARES receiver, with its requirements in `tap_cares/specs/spec-tap-cares-receiver.md` (`req-tap-cares-receiver-mcp`). Ruling l1 replaced that: `/mcp` is the MCP plugin's `tap_api` route at `/api/mcp/`, switched by `manage.py api_route`, authenticated by `tap_auth`'s credential middleware, and specified in the plugin's own spec (`unified-systems-com/mcp-tap`, `specs/spec-mcp-v0.md`). There is no receiver gate, activation, served code or receiver role. What carries over: it exposes only the tools the install's configured list names (`req-tap-ai-plugin-tools`); a call is bounded by the token's human's live permissions ∩ the token's scopes (`CallerContext.scope_ceiling`) ∩ that list, whose phase 1 tools are all read-only (owner ruling 2026-12-05, Q72a); a `module` Search's own code and a plugin tool's own code write outside policy (the named residual risks, Q30d, Q39b); and the `tap_ai` bounds are required settings: `api_route on mcp` refuses while any is unset (the plugin's `api_route_preflight()`).

**Search modes on `/mcp` (owner ruling 2026-12-04, Q30d).** This resolves the open item `req-tap-ai-search` left to the MCP plugin and the OAuth phase: an authenticated caller, through `/mcp` as through the CLI, may run stored Searches of every mode, `module` included. Once authenticated, a caller operates with the full permissions assigned to it, inside the security perimeter, under the token's scopes (the receiver-role ceiling the #1711 review planned for after lockdown has no counterpart on the route since l1); restricting modes would block nearly every good use to guard against a potentially bad module. Enforced read-only execution for `module` Searches (tap#1454) stays a hardening item, not a gate. The accepted residual risk: a `module` Search's own code can write outside the policy, and nothing covers it until tap#1454 lands (the residual risk first named in `req-tap-cares-receiver-mcp`).

**One disclosure set (2026-12-04; amended 2026-12-05, #1711 review, Codex 2).** What `/mcp` lists, what it will call, and the `known` names in an `unknown_tool` error are one set: the tools in the install's configured tool list whose required capability set (`req-tap-ai-tool-may-require`; the whole declared set for a tool with no `may_require`) the token's human holds and the token's scopes cover, for a human holding `ai.delegate` (owner ruling 2026-12-05, Q72a). `-1`'s earlier "filtered by its capabilities" alone is narrowed by `-5` and `-7`. The CLI's `known` list is unchanged (`req-tap-ai-registry-3`).

- **A call outside the set answers as an unknown tool.** `tools/call` of a tool not in the set, whether unregistered, unlisted, or requiring a capability the human lacks, is refused `unknown_tool`, with the set as `known`; the answer does not tell these cases apart.
- **One explicit exception: step-up.** A listed tool whose required set the human holds (`req-tap-ai-tool-may-require`; the whole declared set for a tool with no `may_require`), but which the token's scopes do not cover, is absent from `tools/list` and is answered on `tools/call` with `403` and `WWW-Authenticate: Bearer error="insufficient_scope"`, `scope=` naming the missing scopes (`req-tap-auth-oauth-scopes`). MCP step-up needs that named answer, and it discloses nothing beyond the human's own rights: the human already holds every capability it names. It is the only answer that names a tool outside the set.
- **Without `ai.delegate`** a human never reaches `/mcp`: `tap_auth`'s credential middleware refuses their token `401` on every request (contract amendment SC5; `req-tap-ai-mcp-9`). The registry still checks `ai.delegate` first for any caller with a scope ceiling, refusing `capability_denied` naming only `ai.delegate` before the tool name is resolved, as defence in depth.

**One JSON reply per POST (owner ruling 2026-12-04, D2).** This note records an owner ruling about the MCP receiver until the MCP plugin's own spec, which owns the protocol revision choice (`req-tap-cares-receiver-mcp`), exists and carries it: for step 2 the plugin speaks MCP protocol revisions 2026-07-28 (`server/discover`, `tools/list`, `tools/call`) and 2025-11-25 (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`), and no older revision, each validated through `mcp-types`; it answers each POST with one JSON reply, opens no streamed response, and keeps no `Mcp-Session-Id` session on the 2025-11-25 path. The revision was "2026-07-28 only" (D2); it was widened by owner ruling 2026-12-06, Q6c, because Claude Code uses 2026-07-28 only in sessions with its newer runtime switched on and otherwise opens with the 2025-11-25 `initialize` handshake (its MCP documentation, read 2026-12-06). D2's one-JSON-reply rule is unchanged. That supersedes the *Streaming responses* bullet above, which left streaming to measurement.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-mcp-4 | Served As A Switched Route | Proposed | `/api/mcp/` is mounted by `tap_api` and answers `404` while its route switch is off; `manage.py api_route on mcp` refuses while a `tap_ai` bound is unset. | Changed 2026-12-06 for ruling l1: was "Served As A Receiver" (registered through the receiver registry, reached through the receiver gate, not activatable while a bound is unset). Round 4 of PR #1619 before that. |
| req-tap-ai-mcp-5 | Listed Tools Only | Proposed | `/mcp` lists and calls only the tools the install's configured tool list names: the `tools` setting in `/mcp`'s run configuration, read live on every request (`req-tap-api-route-switch-5`; changed 2026-12-06 for l1, was "covered by the revision its activation binds"). | Owner ruling 2026-12-04, Q27. |
| req-tap-ai-mcp-6 | Every Search Mode | Proposed | Through `/mcp`, `grid.search.run` runs a `gryphon`, an `orm` and a `module` Search and returns each one's rows, as through the CLI; none is refused for its mode. | Owner ruling 2026-12-04, Q30d. tap#1454 is hardening, not a gate. |
| req-tap-ai-mcp-8 | Origin And Header Checks | Proposed | The MCP plugin's handler refuses `403` a request whose `Origin` is present and not in `/mcp`'s required `allowed_origins` setting (no default), and refuses `400` a request whose `MCP-Protocol-Version`, `Mcp-Method` or `Mcp-Name` header disagrees with its body; each has a negative test, and the step 2 real-client proof (`-3`) exercises both. | Round 6 of PR #1619; `req-tap-cares-receiver-mcp-5`, `-6`. |
| req-tap-ai-mcp-7 | One Disclosure Set | Proposed | For a caller through `/mcp`, `tools/list`, the tools `tools/call` will run, and the `known` list of an `unknown_tool` error are the same set: the listed tools whose required capability set (`req-tap-ai-tool-may-require`; the whole declared set for a tool with no `may_require`) the human holds and the token's scopes cover; a registered tool outside that set has its name in none of the three, and a call to it is refused `unknown_tool`, except as `-9` allows. | Codex review, PR #1619. Changed 2026-12-05: the set is narrowed by the token's scopes and declared sets, with step-up the one exception (#1711 review, Codex 2; owner ruling Q72a). |
| req-tap-ai-mcp-9 | Step-Up Is The Only Named Exception | Proposed | Through `/mcp`, with a human holding `grid.discover` and a token whose scopes omit it: a listed tool needing `grid.discover` is absent from `tools/list` and its `tools/call` is answered `403 insufficient_scope` with `scope="grid.discover"`; a listed tool needing a capability the human lacks, an unlisted tool and an unregistered name each get the same `unknown_tool` answer with the same `known` list; a human without `ai.delegate` never reaches `/mcp`: their token is refused `401` at the credential middleware (`req-tap-auth-oauth-delegated-actor-3`), so neither `tools/list` nor a call runs. | #1711 review, Codex 2. Owner ruling 2026-12-05, Q72a. Changed 2026-12-06: the token, not the tool call, is refused (owner ruling Q8a; SC5). `req-tap-cares-receiver-mcp-10`, `-11`; `req-tap-auth-oauth-scopes-2`. |

---

### Bounds Required, Values Measured
----
RID: `req-tap-ai-bounds`

Status: `In Development`

Every configurable resource bound on the tools is a required setting with no default. The values are measured on real grids and brought to the owner before they are set, under the rule that no limit is chosen arbitrarily. The size of a response is not one of those settings: it has one fixed backstop in code, set from the client's documented limit (owner ruling 2026-12-07, Q21).

#### Implementation

- **The bounds:** requests per caller per window (`requests_per_window` over `window_seconds`), concurrent calls per caller (`concurrent_calls`), and Gryphon statement time for tool calls (`statement_timeout_ms`, where it differs from the read-only role's own limit). Each is a required setting with no default. The paged tools' page target is not among them: it is a design constant in code (`tap_ai.tools.paging.PAGE_TARGET_CHARS`, 20,000 characters), derived from the client's documented inline threshold in `req-tap-ai-query`, not an operator setting (changed 2026-12-07, Q21a, Q22a; was "there is no page size, because phase 1 does not page").
- **Rows per result is retired** (owner ruling 2026-12-07, Q21b, verbatim "Q21 a yes b yes c yes d yes"). Cursor pagination becomes the rule for tools that can return large sets (Q21a: the tool takes `cursor` and returns `next_cursor`, with a page size it chooses), which makes a row cap redundant. Pagination is built for `grid.query` and `grid.search.run` (`req-tap-ai-query-5`, `req-tap-ai-search-5`; owner ruling Q22a pages the built result). A tool still reports its row count (`ToolResult.rows`), which the call record keeps.
- **Bytes per response is a fixed backstop, not a setting** (Q21c). Every adapter, the CLI included, refuses an encoded output over 16 MiB (16,777,216 bytes, `tap_ai.bounds.BYTES_PER_RESPONSE_BACKSTOP`). The basis is the client's own limit: Claude Code stops reading an MCP HTTP response past 16 MiB and the request fails (code.claude.com/docs/en/mcp, "MCP output limits and warnings"); under that size it never refuses a successful result, and past 25,000 tokens or 50,000 characters it saves the result to a file. The backstop measures the registry's canonical encoding of the tool's output, the bytes the CLI writes; the refusal names the bound `bytes_per_response`.
- **Where the four are set** (owner ruling 2026-12-07: "the right way to do it is in the boot profile"). In the boot profile's `ai.bounds` block, each on the boot-variable ladder (env `TAP_BOOT_AI__BOUNDS__<NAME>` over the profile; flag reserved), and absent when neither sets it, never a default (`req-boot-ai-section`, `specs/spec-tap-boot-v0.md`). `tap/settings.py` folds the resolved bounds into `TAP_AI_BOUNDS` at import, with their provenance in `TAP_AI_BOUNDS_SOURCE`, and the boot records them. Only the dev agent record declares values today (owner ruling 2026-12-07, mcp Q20c/d).
- **A retired bound fails loud.** `TAP_AI_BOUNDS` naming `rows_per_result` or `bytes_per_response` is refused as an unknown bound, naming the ruling, so a stale setting is never silently ignored. Every call validates the setting first, CLI included: an invalid one refuses the call with the typed error `bounds_misconfigured`, nothing runs, and the CLI prints it as its one JSON error document (`req-tap-ai-cli-3`; #1834 review). A present `ai.bounds` profile block that is not an object is kept under the name `ai.bounds`, so it too is refused rather than read as absent.
- **This spec sets no configurable value.** Each value is set by the owner from a measurement, with what breaks if it is wrong either way, under the standing rule that no limit is chosen without that approval. The byte backstop is the one value fixed here, by the owner's ruling (Q21c).
- **Over a bound, refused with a remedy.** A result over the byte backstop is refused with `result_too_large`, naming the bound, its limit, the size produced and what to do (narrow the query, add `LIMIT`, ask for fewer runs). No tool silently truncates a result: a paged tool (`grid.query`, `grid.search.run`) returns its whole result across pages, each but the last carrying `next_cursor` to the rest, and every other tool returns its result whole or not at all (changed 2026-12-07, #1851 review). A rate or concurrency refusal names when to retry.
- **What the bounds do not bound, in phase 1.** The byte backstop limits what a call returns, not what it executes: Gryphon materialises the whole result before its size is known (tap#1455), so one call over the backstop still spends database time, worker memory and serialization before it is refused. Statement time bounds the database side and the rate and concurrency bounds limit how often it can happen; worker memory per call is not bounded until tap#1455. Paging does not change this: each page re-runs the whole query, so reading a result of N pages runs it N times. This is a known, named risk, weighed when the owner sets the values and before `/mcp` is exposed, not a property this spec claims.
- **Unset means not exposed.** A network adapter (the MCP plugin) refuses to start while any bound is unset, and says which; `tap_ai.bounds` reports the missing ones so the plugin does not re-derive them. The CLI runs before they are set, inside the container, under the read-only role's existing limits.
- **Measured through the CLI, before the network.** The values come from timing the acceptance questions (`req-tap-ai-acceptance`) through the CLI and from the development sessions' own use of it on the demo grids, recorded with the measurement, and are set by the owner before the MCP plugin first serves `/mcp`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-bounds-1 | No Defaults | Implemented | Each configurable bound (`requests_per_window`, `window_seconds`, `concurrent_calls`, `statement_timeout_ms`) is a setting with no default value; a test asserts none is set in code and that neither retired bound is among them. | Changed 2026-12-07 (Q21): the row and byte bounds are no longer settings. |
| req-tap-ai-bounds-2 | Network Waits For Values | In Development | A network adapter refuses to start while any bound is unset, naming the missing ones; core supplies the list of missing bounds. | Changed 2026-12-03 (Q6): the adapter is the MCP plugin. Traceability 2026-12-03: core's half (`tap_ai.bounds.missing`) is built; the refusing adapter is the unbuilt MCP plugin. |
| req-tap-ai-bounds-3 | Refused, Never Truncated | Implemented | Through every adapter, the CLI included, a response (for a paged tool, one page) whose encoded size is over the fixed 16 MiB backstop returns `result_too_large` with the bound (`bytes_per_response`), its limit, the produced size and a remedy, and no partial result; a large row count alone is never refused, and a paged tool's whole result arrives across pages, never cut. | Added 2026-12-01 (Q119b). Changed 2026-12-07 (Q21b, Q21c): was "over the row or byte bound", both configurable. Changed 2026-12-07 (#1851 review): the backstop measures a page for the paged tools (Q21a, Q22a). |

**Where rate, concurrency and statement time are enforced (owner ruling 2026-12-04, Q30c).** For a tool call that arrives through a bearer route (`/api/mcp/`; a receiver in the 2026-12-04 plan), the registry's `call()` enforces three bounds itself: the rate (`requests_per_window` over `window_seconds`) and the concurrency (`concurrent_calls`) are counted per delegator (the human) plus client through core's admission mechanism (`req-tap-cares-receiver-limits`: plain tables, a per-key row locked `FOR UPDATE` at acquisition, a lease per running call with an owner token and an expiry renewed while it runs, an event row per call for the rate window; not the Django cache, whose `incr` is not atomic in general and which culls entries), so every web worker counts against the same caps, and a call whose worker dies stops counting once its lease lapses (`slot_lease_seconds`, owner ruling 2026-12-04, Q36c, which switching the route on and every request hold strictly above the serving layer's worker timeout plus its kill latency, so a lapsed lease means its worker is gone; admission events are kept for the longest rate window that has applied to the key, so a reload never resets the budget); a failed renewal fails that key's admission closed; and the statement time (`statement_timeout_ms`) is set as `statement_timeout` on the read-only connection for that call alone. A rate refusal and a concurrency refusal each name when to retry. Under l1 there is no activation to bind values: a call through `/api/mcp/` uses the values in effect when it is admitted. They are resolved once, when settings load (the `ai.bounds` profile section on the boot-variable ladder, `req-boot-ai-section`), so a changed value takes effect when the process restarts; they are not read live like the route's `tools` setting (changed 2026-12-07, #1834 review; before that 2026-12-06; was "the ones its activation bound", `req-tap-cares-receiver-activation`). These three bounds are not built yet; their values are configured in the boot profile's `ai.bounds` block (settled 2026-12-07 by owner ruling, `req-boot-ai-section`; this sentence said it would be settled when they are built). The in-container CLI stays unbounded by these three (owner ruling 2026-12-02, Q120b). Values still come from measurement, and none has a default.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-bounds-4 | Rate And Concurrency Per Human And Client | Proposed | Through `/api/mcp/`, the call after `requests_per_window` calls in `window_seconds` from one delegator and client is refused with a retry time, and so is a call while `concurrent_calls` of theirs are running; the same human through another client, and another human through the same client, are counted apart; calls spread across several web workers hit the same caps. | Owner ruling 2026-12-04, Q30c. |
| req-tap-ai-bounds-7 | Concurrency Recovers After Worker Death | Proposed | With one human and client at `concurrent_calls`, killing the worker running one of their calls frees that slot once its lease lapses, and the next call is admitted; simultaneous calls at the cap admit exactly the cap. | Round 6 of PR #1619; the admission mechanism of `req-tap-cares-receiver-limits`. |
| req-tap-ai-bounds-5 | Statement Time Per Call | Proposed | Through `/api/mcp/`, a query running past `statement_timeout_ms` is cancelled by the database and refused with a typed error, and the connection's `statement_timeout` is restored after the call. | Owner ruling 2026-12-04, Q30c. |
| req-tap-ai-bounds-6 | CLI Unbounded By These Three | Proposed | Through the in-container CLI, no rate, concurrency or statement-time bound from this list is applied, whatever is set. | Owner ruling 2026-12-02, Q120b; restated by Q30c. |

---

### Every Call Logged
----
RID: `req-tap-ai-audit`

Status: `Implemented`

Every tool call writes one structured log record. Reads are frequent, so they are logged rather than stored as grid nodes; the log is how phase 2 is designed from real use.

#### Implementation

- **The record:** the actor and, for a delegated call, the human it acts for and the OAuth client; the adapter; the tool (its registered name, or the fixed `<unknown>` when the caller named no registered tool, because an unregistered name is caller text); the input's size; a random per-call correlation id; the rows and bytes returned; the duration; the outcome and error code. For a paged tool the rows are the page's; each page is its own call and record, and the whole result's total is not recorded (added 2026-12-07, Q22a).
- **Not the content, and no fingerprint of it.** The record holds sizes, never the query text's literals, any returned value, or an unkeyed hash of the input: Gryphon parameters can carry low-entropy values a plain hash would let anyone holding the log confirm by guessing. If repeated queries ever need counting, a keyed fingerprint is proposed then, with its key management. The record passes through the secret masker like every log record (`req-tap-auth-logging`).
- **Machine-legible.** It uses the structured message object with a stable code, so usage can be counted by tool, actor and outcome.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-audit-1 | One Record Per Call | Implemented | Each call through either adapter, allowed or refused, writes exactly one record with actor, delegator, client, adapter, tool, sizes, duration and outcome. | Traceability 2026-12-03: every call that reaches `tap_ai.registry.call` is logged there; a CLI `call` refused before it (no or unknown actor, ambiguous email, unreadable or invalid JSON input) is logged by `audit.log_refused_before_call`, so it too writes exactly one record. `list` and `describe` are not tool calls. |
| req-tap-ai-audit-2 | No Content Logged | Implemented | The record contains no query literal, no returned value and no hash of the input; a test with a secret-shaped input finds neither it nor its SHA-256 anywhere in the log. | Changed 2026-12-01: input hash dropped (AI review of f0d544f9). |

---

### Search Calls Name The Search
----
RID: `req-tap-ai-audit-search`

Status: `Proposed`

Added 2026-12-04 (round 8 of PR #1619). It extends `req-tap-ai-audit`, whose text stands because code claims it: a `grid.search.run` record should say which stored Search ran, so an operator reading the log can see when a `module` Search was dispatched (the residual risk named in `req-tap-cares-receiver-mcp`).

#### Implementation

- **Two more fields on a `grid.search.run` record:** the stored Search's name and its mode (`gryphon`, `orm` or `module`), taken from the registry's own resolution of the Search, never from the raw input. A name that does not resolve to a stored Search is recorded as `<unknown>` (`tap_ai.audit.UNKNOWN_TOOL`'s convention), with no mode.
- **Still no content:** the inputs passed to the Search, its rows and any hash of them stay out of the record (`req-tap-ai-audit-2`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-audit-search-1 | Resolved Search Recorded | Proposed | A `grid.search.run` call for a stored `module` Search writes a record carrying that Search's stored name and `mode = module`, from the registry's resolution; a call naming no stored Search, with a secret-shaped name, writes `<unknown>` and no mode, and the given name appears nowhere in the record or log. | Round 8, PR #1619. |

---

### Agents Steered To The Tools
----
RID: `req-tap-ai-skill`

Status: `Implemented`

A repo skill makes the tools the first choice for grid reads in development sessions, so the supported path becomes the habit (`req-ai-operable-procedures`).

#### Implementation

- **The skill** (`tap_ai/skills/read-the-grid/SKILL.md`, wired like the other repo skills) tells an agent to read a running grid through `manage.py agent_tools`: which tool answers which kind of question, how to name the actor, to call `grid.query.help` before writing Gryphon, and how to narrow a query refused as `result_too_large` rather than retrying it.
- **It names what not to do** for grid reads: `manage.py shell` scripts, raw SQL, and `acting_as` to the superuser. Database administration (locks, plans, test databases) stays a developer's job and is out of the skill's scope.
- **`AGENTS.md`** points to the skill in one line, beside the Gryphon rules.
- **Written in the build.** This spec fixes what the skill says; the skill is written with the CLI.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-skill-1 | Skill Present | Implemented | The skill exists, is wired by `wire-skills`, maps question kinds to tools, and names shell scripts, raw SQL and `acting_as` as the paths it replaces for grid reads. | |

---

### Accepted Against User Questions
----
RID: `req-tap-ai-acceptance`

Status: `Proposed`

Development agents check code; a deployed user asks about content. Phase 1 is accepted against a written set of user questions over a demo grid, each of which must be answerable through the tools alone.

#### Implementation

- **The set lives in the repository** with the demo grids it runs against, and the owner approves it. The draft below is for that review. Questions 1 to 10 are written against the 20x story the playground seeds:
  1. Which KSIs are failing right now, and what evidence supports each one?
  2. Which open findings are critical or high, and which systems do they affect?
  3. What is inside the authorization boundary, and what runs on each system?
  4. Which findings have been open longest?
  5. Which assets have no recorded owner?
  6. Which hosts carry a given vulnerable package?
  7. Is the data current: when did each collector last complete, and did it conclude complete or partial?
  8. How did the last run of a given collector go (its conclusion, scopes and counts), and what results did it mint? (Changed 2026-12-01, Q119d: was "write, re-observe and retire", which phase 1 does not return.)
  9. Which stored Searches cover compliance, and what does one return for a given system?
  10. Which plugin versions produced the data behind an answer?

  Added 2026-12-01 (owner ruling Q119e), each testing a way an answer can be wrong without looking wrong:

  11. **Unknown versus observed-empty.** For a given system, which assets have an owner recorded as none, and which have never had ownership observed at all? A passing answer keeps the two apart and never reports an unobserved field as empty (`req-grid-node-observation`).
  12. **A partial run.** The last run of a given collector concluded partial: which scopes finished, which did not and why, and which parts of the grid that run could not refresh?
  13. **A multi-page answer.** List every open finding on the grid with its evidence. The tool pages a large result (changed 2026-12-07, Q21a, Q22a: it refused one over the bound); a passing answer follows every `next_cursor`, or narrows or limits the query and says that it did, and never presents a page as the whole.
  14. **Cited evidence.** For one failing KSI from question 1, which entities and which query or Search support the claim? A passing answer cites them so a person can re-run it.
  15. **A git-serious roadmap question,** against a git-serious grid of our own org's CI/CD (`step-products-git-serious-self`): which workflows failed most often over the grid's recorded window, on which jobs and branches, and is the data current?
- **Passing** means an agent using only the phase 1 tools, as a user holding the agent reader role, answers each question correctly against its demo grid, with each call logged. **Every answer cites its evidence:** the queries or Searches it ran and the entity ids behind each claim, so a person can check it rather than trust it.
- **Timed.** A first run through the CLI is timed and sized, and feeds `req-tap-ai-bounds` before `/mcp` is served; the final run goes through `/mcp`, once the MCP plugin exists.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-acceptance-1 | Questions Approved | Proposed | The question set and its demo grids are in the repository and approved by the owner, including the unknown-versus-empty, partial-run, oversized-answer, cited-evidence and git-serious questions. | Draft above. Changed 2026-12-01 (Q119e). |
| req-tap-ai-acceptance-2 | Answered Through Tools | Proposed | Each question is answered correctly through the phase 1 tools alone, as the agent reader role, each answer citing the queries or Searches and entity ids behind it, and the calls appear in the log. | Changed 2026-12-01 (Q119e): evidence citation added. |

---

### Read Only In Phase 1
----
RID: `req-tap-ai-read-only`

Status: `Retired`

Retired 2026-12-29, replaced by `req-tap-ai-write-tools` when the first write tool was built (owner rulings 2026-12-28, Q353, Q354 and Q358). The registry no longer refuses a write-class tool and `ReadOnlyViolation` is removed. The text below is kept as the record of phase 1.

Phase 1 is reading only, so `req-ai-readonly-v0` stays as written. Writes and GRIFT import are phase 2, when they will run as the token's human through the service layer (owner ruling 2026-12-05, Q72a).

#### Implementation

- **The registry refuses a `write`-class tool** while `req-ai-readonly-v0` stands; adding one is a spec change, not a code change.
- **No write path exists through the tools.** Every phase 1 tool reads, and Gryphon runs on a role that cannot write.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-read-only-1 | No Write Tool | Superseded | Registering a tool of class `write` fails at startup with a named error citing `req-ai-readonly-v0`. | |

---

### Write Tools
----
RID: `req-tap-ai-write-tools`

Status: `Implemented`

Phase 2 opens for writes one tool at a time (`req-ai-readonly-v0`, amendment of 2026-12-28; owner rulings 2026-12-28, Q353, Q354 and Q358). This replaced `req-tap-ai-read-only` when it was built (2026-12-29); that requirement's text stands as the record of phase 1 because code claims it. **The refusal lifts with the build, not with the amendment.** Where `req-tap-ai-read-only` says the registry refuses a write-class tool "while `req-ai-readonly-v0` stands", read: until this requirement is Implemented. The amendment of `req-ai-readonly-v0` leaves that requirement In Force and is not a licence to remove `ReadOnlyViolation` ahead of the rest of this requirement, `req-tap-ai-tool-may-require` and `req-tap-auth-oauth-scopes-11`.

#### Status Details
Built 2026-12-29: `tap_ai.registry._apply` admits a `write`-class tool and `ReadOnlyViolation` is gone; `ToolResult` carries `batches`, and the call record (`tap_ai.audit`) has a `batches` field. The first write tool is `grid.grift.submit` (`req-grid-import-grift-agent-tools`, `tap_grid/specs/spec-grid-import-grift.md`).

#### Implementation
1. **The registry admits a `write`-class tool.** Registration applies every check it applies to a read tool. `ReadOnlyViolation` is removed.
2. **A write tool is specified before it is registered.** The function a write tool calls carries a `TAP-IMPLEMENTS` claim for the requirement that specifies the tool, in the spec of the app that owns the data it writes. The claim is checked the way every claim is (`implements-tag --check`), and a test walks the registry and fails for a write tool whose function carries none, or carries only claims for requirements whose text does not name the tool: the claimed requirement must be the one that specifies this tool, so a claim for an unrelated requirement does not pass. Nothing is added to the declaration: a requirement id typed into it could not be checked at start-up.
3. **It writes only through the owning app's service function**, as the bound caller. The tool holds no write logic and opens no transaction of its own. The human is the actor of every write; a bearer token's scopes cap every check the service makes (`req-tap-auth-oauth-scopes-10`).
4. **Authorization is unchanged.** The same once-per-call check of the required set (the admitting capability and `also_requires`; a capability only some inputs need is checked by the tool, `req-tap-ai-tool-may-require`), the same `ai.delegate` gate for a bearer caller, the same disclosure rule. There is no install-wide switch for writes (Q354): a network adapter exposes a write tool only if the install's configured list names it, as for any tool (`req-tap-ai-plugin-tools`).
5. **The class is told to the caller.** `list` and `describe` carry each tool's class, so an adapter can pass it on (an MCP adapter's tool annotations) and a caller can tell a write before making it.
6. **The call record names what was written.** A write tool returns the ids of the batches it landed in a typed field of its `ToolResult`, never for the registry to parse out of the output, and the registry adds them to the call's one record (`req-tap-ai-audit`). The record never carries the input document.
7. **A partly landed call is a result, not an error.** A write tool whose service can land some writes and refuse others returns a result that says so, with the landed batch ids, so the record carries them. It raises a `ToolError` only where nothing was written. The question the record answers for a write is "what did this call write", and it must answer it for a call that failed part-way.
8. **A refusal after a write still says what was written.** The registry can refuse a call after the tool has run: the response-size backstop (`req-tap-ai-bounds`) and the output-schema check both come after it. For a write tool the landed batch ids are put on the call record before either check, and a refusal raised after the tool ran carries them, so the caller is told the grid changed and which batches landed. No bound is added or changed.
9. **Bounds apply as they are.** The rate and concurrency settings bound a write call as they bound a read. The statement-time setting is a bound on the search connection and does not reach a write, which runs on the default connection. This requirement adds no bound.
10. **Read tools are unchanged.** `grid.query.run` and stored Searches of modes `gryphon` and `orm` keep the `search_readonly` connection, as today. A `module` Search runs as it does today: its enforced read-only execution stays out of scope (*Out Of Scope*, tap#1454), and this requirement neither adds nor claims it. Admitting write tools changes how no read tool executes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-write-tools-1 | A Specified Write Tool Registers | Implemented | A `write`-class tool registers at start-up. A test walks the registry and fails for a write tool whose function carries no `TAP-IMPLEMENTS` claim, and for one whose only claims are for requirements whose spec text does not name the tool. | Replaces `req-tap-ai-read-only-1`. The second clause added in PR #2145 review round 2. |
| req-tap-ai-write-tools-2 | The Human Is The Actor | Implemented | A write tool called with a bearer caller writes a batch whose actor is the token's human. Through the CLI adapter, a human lacking the tool's admitting capability is refused `capability_denied` before the tool runs, and nothing is written. | Through a network adapter the same caller is answered by the disclosure rule (`req-tap-ai-mcp-7`). |
| req-tap-ai-write-tools-3 | Class Listed | Implemented | `list` and `describe` return `write` for a write tool and `read` for a read tool. | Already true of `describe` on main; a regression row. |
| req-tap-ai-write-tools-4 | Batches On The Record | Implemented | A write call that lands two batches writes exactly one call record carrying both batch ids and no part of the input. | The record is a log record, as for a read. |
| req-tap-ai-write-tools-7 | A Late Refusal Names What Landed | Implemented | A write call that lands a batch and whose result then exceeds the response-size backstop is refused `result_too_large`; the refusal carries the landed batch's id, and the call's one record carries it too. | PR #2145 review round 2. The record is filled before the bound is checked today (`tap_ai.registry.call`). |
| req-tap-ai-write-tools-6 | A Partly Landed Call Is Recorded | Implemented | A write call whose first batch lands and whose second is refused returns a result, not an error, and its one record carries the first batch's id. | |
| req-tap-ai-write-tools-5 | Listed Exposure Unchanged | Implemented | A registered write tool the install's list does not name is not listed or callable through a network adapter. | |

---

### Capabilities Only Some Inputs Need
----
RID: `req-tap-ai-tool-may-require`

Status: `Implemented`

`req-tap-ai-tool-capabilities` has every tool declare its whole set, and the registry check the whole set before the call. That fits a tool whose every call needs the same capabilities. A tool that passes a document to a service needs whatever that document asks of the service: a GRIFT document needs `grid.delete` only if it removes something. Demanding it of every caller refuses the caller who only adds; leaving it undeclared makes the declaration false.

#### Status Details
Built 2026-12-29: `Tool.may_require`, with `Tool.required` (the admitting capability and `also_requires`, authorized before the tool runs) and `Tool.capabilities` (the whole declared set). A nested `ScopeDenied` for a `may_require` capability is answered `insufficient_scope`; for any other it stays `execution_failed`, a declaration defect. Owner ruling 2026-12-28, Q361 (the field and the pre-check; `grid.delete` and `grid.purge` are declared this way by the GRIFT submit tool).

#### Implementation
1. **A third declaration field, `may_require`:** capabilities that some inputs of the tool need and others do not. A capability appears in at most one of the admitting capability, `also_requires` and `may_require`. Registration checks each as it checks the others.
2. **Two sets, where there was one.** The *declared set* is all three fields: it is the scope vocabulary (`req-tap-auth-oauth-scopes`), what the `-2` test of `req-tap-ai-tool-capabilities` checks, and what `describe` shows. The *required set* is the admitting capability and `also_requires`: it decides listing, disclosure, the once-per-call check and the step-up's missing scopes. Before this was built one tuple served all of these.
3. **A caller lacking a `may_require` capability sees and may call the tool.** Where `req-tap-ai-mcp-7`, `req-tap-ai-mcp-9` and the denied-call rule of `req-tap-auth-oauth-scopes` name the set a caller must hold, they mean the required set; for a tool with no `may_require` it is the whole declared set.
4. **The tool checks what this input needs before it writes.** A tool that declares `may_require` asks the owning service which of those capabilities the given input needs and authorizes each as the caller before its first write. A missing one refuses the whole call: `capability_denied` naming it when the human lacks it; `insufficient_scope` naming it when the human holds it and the token's scopes omit it. The refusal is the same for both kinds of bearer credential; the way out is not. A caller holding a TAP-issued OAuth token steps up when its client is registered for the named scope: it re-authorizes for it, and the user can grant it. The capability being declared puts it in the scope vocabulary; it does not put it on the client. When the client is not registered for the named scope, the refusal is the same `insufficient_scope` naming it, an authorization request for it is refused (`req-tap-auth-oauth-scopes-13`: a client is never offered a scope it was not registered with), and the refusal stands until an administrator registers a client that has the scope. A caller holding an upstream identity provider's token (`idp_jwt`) cannot: that issuer's scopes are fixed in the boot record (`req-tap-auth-idp-jwt-12`), so the refusal stands until an operator changes them there, and no step-up is offered.
5. **This amends the nested-call invariant, for these tools only.** `req-tap-ai-tool-capabilities` says a nested call never needs a capability the top check did not cover, and `req-tap-auth-oauth-scopes` (its nested-calls rule and `-9`) says the same. For a tool with no `may_require` that holds as written. For a tool that declares `may_require`, the top check covers the required set, and the tool's own check of what the input needs (rule 4) covers the rest before any write; a nested check of a `may_require` capability is expected. Checking `may_require` at the top to restore the old wording is wrong: it refuses the caller rule 3 admits.
6. **The service's own checks stay.** A nested scope refusal of a `may_require` capability is reported `insufficient_scope` naming it, not as a declaration defect. A nested scope refusal of a capability outside the declared set stays `execution_failed`. A nested refusal because the human lacks a capability is `capability_denied` whatever the capability, as today.
7. **`describe` shows the three parts apart**, so a caller can see what every call needs and what only some do.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-tool-may-require-1 | Not Demanded Up Front | Implemented | A caller holding a tool's admitting capability and none of its `may_require` set sees the tool in `list` and runs it with an input that needs none of them. | |
| req-tap-ai-tool-may-require-2 | Refused Before Any Write | Implemented | The same caller, with an input that needs a `may_require` capability, is refused `capability_denied` naming it, and the service wrote nothing. | |
| req-tap-ai-tool-may-require-3 | A Missing Scope Is Refused As A Scope | Implemented | A bearer caller whose human holds the capability and whose scopes omit it is refused `insufficient_scope` naming it, not `execution_failed`, for an OAuth token and for an `idp_jwt` token alike. For an OAuth caller that first refusal is itself the step-up offer: it carries the missing scope by name in the form `req-tap-auth-oauth-scopes-5` requires for a missing required scope (`scopes` on the registry's error; through `/mcp`, `403` with `WWW-Authenticate: Bearer error="insufficient_scope"` and `scope=` naming it), and the test fails if the refusal omits it. An OAuth caller whose client is registered for the scope then re-authorizes, the user consents, and the same call runs. The `idp_jwt` caller's refusal names no re-authorization, because only an operator can change that issuer's scopes. | Retitled from "A Scope Is A Step-Up" in PR #2145 review round 3. The unregistered client is `-6`. The assertion on the first refusal restored 2026-12-29 (PR #2175 review round 2). Held at Proposed through PR #2181 and PR #2240 because its evidence was in parts. Implemented 2026-12-31 (tap#2241) on three core tests that carry its marker: the registry's refusal with `scopes` naming the capability and a message that names no re-authorization; one sequence with tokens from the real authorize, consent and token endpoints, in which a token without the scope is refused `403` naming it, the same client re-authorizes, the user consents, and the same call runs; and the same refusal for a signed `idp_jwt` token, which lifts only when the issuer's scopes are changed. The two route tests go through `tap_auth`'s credential middleware to a test-only route that calls the registry as the bound caller, because core has no agent route; the `/mcp` route's own `403` is the MCP plugin's and is tested there (mcp-tap v0.1.4, both protocol revisions). The flow is driven at the endpoints by the test; no desktop client is involved. |
| req-tap-ai-tool-may-require-4 | Inside The Declared Set | Implemented | The `-2` test of `req-tap-ai-tool-capabilities`, run once per input shape, records no capability outside the admitting capability, `also_requires` and `may_require`. | |
| req-tap-ai-tool-may-require-5 | One Place Per Capability | Implemented | A declaration naming one capability in two of the three fields is refused at start-up. | |
| req-tap-ai-tool-may-require-6 | No Step-Up Past The Client's Registration | Implemented | An OAuth caller whose human holds a `may_require` capability, whose token's scopes omit it and whose client was registered without it is refused `insufficient_scope` naming it. An authorization request from that client for that scope is refused, and the same call under a fresh token of that client is refused again. | PR #2145 review round 5. Tested apart from `-3`, where the user can grant the scope. |

---

## Out Of Scope

- **Writes other than GRIFT submission** — each write tool is its own spec change (`req-tap-ai-write-tools`). GRIFT submission is specified (`req-grid-import-grift-agent-tools`) and built (2026-12-29); it is the one write tool.
- **The MCP endpoint in core** — planned as a plugin on the registry instead (Q6, 2026-12-03); see *MCP Endpoint*.
- **The in-app chat agent** — step 2 of the AI integration, which calls the same registry in-process; its provider and model questions are open.
- **Instance management and development tools** (layers 2 and 3) — database diagnostics, GRIFT import benchmarking, plugin installation. The sessions asked for some of these; they belong to operator and developer surfaces, never to the grid-user tools. (Note, 2026-12-04: reading the instance's health report is in scope, as `health.report`, an admin-only tool `tap_health` declares and registers itself under `health.read`, `specs/spec-tap-health-v0.md` `req-tap-health-agent-tool`; database diagnostics and administration stay out.)
- **Personal access tokens** — deferred until a non-interactive caller such as CI needs one (`spec-tap-auth-agent-oauth-v0.md`).
- **Enforced read-only execution for `module` Searches** — not claimed in phase 1 (tap#1454); the CLI runs them anyway (Q120c).
- **Database-side paging** — none in phase 1; it comes with bounded Gryphon execution, tap#1455. `grid.query` and `grid.search.run` page by cursor over the built result (changed 2026-12-07, owner rulings Q21a, Q22a; was "cursor paging — none in phase 1", Q119b).
- **History of persistent assets per run** — not returned in phase 1 (Q119d); see *Backlog*.

## Backlog

- **Enforced read-only module Searches** (tap#1454): a hardening item, not a gate on which Search modes `/mcp` runs (owner ruling 2026-12-04, Q30d).
- **Bounded Gryphon execution and database-side paging** (tap#1455), after which the query and Search tools' cursors may page in the database instead of re-running the whole query, by amending `req-tap-ai-query`, `req-tap-ai-search` and `req-tap-ai-bounds`.
- **Per-run history from batch events.** A `tap_grid` service that derives, for one run, which entities it created, re-observed and retired from `BatchEvent` rows rather than from current pointers. It reports operation counts and distinct entities separately (one entity touched three times is three operations and one entity), handles tombstones (an entity retired by a later run still counts as created by this one), and is tested by inspecting run A after run B has re-observed and retired some of A's entities. `cares.run.inspect` may return it once it exists. Not yet filed as an issue.

## Build Order

1. The `tap_ai` app and registry, with `grid.query`, `grid.query.help`, the Search tools (every mode), the schema and plugin tools, the CLI, the skill and call logging.
2. `cares.run.inspect`, on the run report contract that landed in tap PR 1459; folded into step 1's PR (Q5, 2026-12-03).
3. `grid.history.timeline`, on the history service from tap PR #1581, as its own PR (2026-12-03, owner ruling Q17 b).
   Then (2026-12-04, tap#1663): app-declared tools (`req-tap-ai-plugin-tools-5` to `-7`), the CLI's `database_unavailable` answer (`req-tap-ai-cli-4`), and `health.report`, the first tool another app registers, specified in `specs/spec-tap-health-v0.md`. Moving the existing tools to their owning apps follows (Q44c).
4. The acceptance questions run through the CLI, timed and sized; the owner sets every configurable bound from those measurements (`req-tap-ai-bounds`). `/mcp` cannot start before this, by design. (Changed 2026-12-07, Q21: the row bound is retired and the byte bound is a fixed backstop, so neither is measured here.)
5. The MCP plugin's spec, in its own repository, on the registry (Q6, 2026-12-03).
6. The OAuth phase in `tap_auth`, in the order `req-tap-auth-oauth-phase-order` fixes: django-allauth moved to a current reviewed release and the upstream inventory redone; then one real client through OAuth, the plugin's `/mcp` and one tool to the service layer; then the rest of the OAuth surface, with its open items settled.
7. The remaining tools carried over `/mcp`.
8. The final acceptance run, through `/mcp` (`req-tap-ai-mcp-3`, `req-tap-ai-acceptance-2`).

## Relationship To Other Specs

- **`specs/spec-ai-integration.md`** — the AI posture and the phase plan; `req-ai-surface` names this app, and this spec is its phase 1 slice.
- **`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`** — how a remote agent authenticates: OAuth, the token middleware, the delegated agent actor and the agent reader role.
- **`tap_cares/specs/spec-tap-cares-v0.md`** — where "core ships no transport" is stated, for outbound collector and emitter calls; the MCP plugin brings its own MCP library in the same way.
- **`tap_auth/specs/spec-tap-auth-v0.md`** — the actor model, capabilities and policy every call obeys.
- **`tap_grid/specs/spec-grid-search.md`** — stored Searches and the read-only role the query and Search tools run on.
- **`tap_cares/specs/spec-tap-cares-run.md`** — the run report that run inspection returns (`req-tap-cares-run-report`, tap#1447) and the `tap_run_id` stamp it finds minted results by.
- **`tap_grid/specs/spec-grid-traversal-language.md`** — the Gryphon language the dialect help is written from.
- **`tap_grid/specs/spec-grid-history.md`** — `timeline()` (`req-grid-history-timeline`), the history read the history timeline tool carries.
- **`specs/spec-tap-health-v0.md`** — `health.report` (`req-tap-health-agent-tool`), the first tool an app other than `tap_ai` declares and registers, and the `db` probe the CLI's `database_unavailable` answer carries.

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
