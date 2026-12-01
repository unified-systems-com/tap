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

So phase 1 ships those five reads as supported tools in `tap_ai`, defined once and reachable through two doors: an in-container CLI that development sessions use at once, and an MCP endpoint at `/mcp` that remote agents reach through OAuth (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`). Both doors are part of `tap_ai`, in core. The evidence is developer-shaped, and a deployed user asks about content, not code, so phase 1 is judged against written user questions and every call is logged so later phases are designed from real use.

The doctrine:

> An agent reads through the same service layer, as the same named user, under the same capability checks as the UI. A tool is defined once; a transport only carries it.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Registry | Every agent tool is declared once in `tap_ai`, with described input and output schemas and a required capability; the CLI and MCP adapters carry the same tools. |
| 2. | Named, Bounded Caller | Every call runs as a named actor through the service layer; no superuser default, no `acting_as` workaround, no raw SQL. |
| 3. | The Reads Agents Need | Gryphon, stored Searches, the schema, run inspection and loaded plugins: the reads development agents already improvise. |
| 4. | Read Only | Phase 1 registers no write tool; writes and GRIFT are phase 2 under `req-ai-readonly-v0`. |
| 5. | Measured, Not Guessed | Every bound is required and unset until measured and approved by the owner; every call is logged so later phases learn from use. |
| 6. | Judged By Users | Phase 1 is accepted against a written set of real user questions over a demo grid, not against developer convenience. |

## Prior Art

- **Model Context Protocol (MCP)** — tools with JSON Schema inputs and outputs, listed per session and filtered by what the caller may do; the protocol `tap_ai`'s `/mcp` endpoint speaks.
- **GitHub's and Neo4j's MCP servers** — a read-only mode in which write tools are never listed; Neo4j's note that only enforcement in the data layer truly holds, which TAP has in the read-only Gryphon role.
- **Supabase's MCP guidance** — read-only mode reduces but does not remove the risk of instructions hidden in data reaching an agent that can also send data out.
- **`kubectl` and `gh` with `--output json`** — one command surface for people and scripts, with structured output as a first-class format rather than parsed text.
- **TAP's own declarative registries** — capabilities, roles and reserved URL prefixes are declared by their owning app and synced, not hand-listed; tools follow the same pattern.
- **The 2026-08 internal assessment** (`docs/misc/doc-ai-mcp-affordance-assessment.md`) recommended an MCP adapter in front of the REST API. This spec reverses it: the REST API has no write or schema surface and accepts no machine credential, and a remote adapter could not forward a user's token under MCP's authorization rules, so tools call the service layer in-process instead, and the MCP endpoint is part of the app rather than an adapter in front of it.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-ai-app | [The tap_ai App](#the-tap_ai-app) | Proposed | A new core Django app owning the registry, the tools, both adapters, call logging and the acceptance set; what the build adds to make it an installed app |
| req-tap-ai-registry | [One Tool Registry](#one-tool-registry) | Proposed | Tools declared once in `tap_ai`, with described schemas, a required capability and a read class; adapters only carry them |
| req-tap-ai-caller | [Named Caller, No Bypass](#named-caller-no-bypass) | Proposed | Every call binds a named actor and goes through the service layer; no superuser default, no `acting_as` workaround, no raw SQL tool |
| req-tap-ai-query | [Gryphon Query Tool](#gryphon-query-tool) | Proposed | Run a Gryphon query with parameters on the read-only role; rows as JSON; paged and bounded |
| req-tap-ai-search | [Stored Search Tools](#stored-search-tools) | Proposed | List, describe (with `input_schema`) and run stored Searches by name |
| req-tap-ai-schema | [Schema Describe Tool](#schema-describe-tool) | Proposed | Entity types, fields with descriptions, edge types with their endpoints, under `grid.discover` |
| req-tap-ai-run-inspect | [Run Inspect Tool](#run-inspect-tool) | Proposed | A run's report, conclusion, batches, and the nodes and edges it wrote, re-observed or retired, by run, job or run configuration |
| req-tap-ai-plugins | [Loaded Plugins Tool](#loaded-plugins-tool) | Proposed | The plugins this instance loaded, with release, commit and source identity |
| req-tap-ai-cli | [CLI Adapter](#cli-adapter) | Proposed | `manage.py agent_tools` lists, describes and calls tools with JSON output, as an explicitly selected named actor |
| req-tap-ai-mcp | [MCP Endpoint](#mcp-endpoint) | Proposed | An MCP Streamable HTTP endpoint at `/mcp`, in `tap_ai`, carrying the registry's tools to OAuth-authenticated agents |
| req-tap-ai-bounds | [Bounds Required, Values Measured](#bounds-required-values-measured) | Proposed | Rows, bytes, paging, rate and statement time are required settings with no default; the MCP endpoint refuses to start while any is unset |
| req-tap-ai-audit | [Every Call Logged](#every-call-logged) | Proposed | One structured log record per call with actor, delegator, client, tool, sizes, duration and outcome; reads are not grid nodes |
| req-tap-ai-skill | [Agents Steered To The Tools](#agents-steered-to-the-tools) | Proposed | A repo skill makes the tools the first choice for grid reads in development sessions |
| req-tap-ai-acceptance | [Accepted Against User Questions](#accepted-against-user-questions) | Proposed | A written set of user questions over a demo grid, each answerable through the tools alone |
| req-tap-ai-read-only | [Read Only In Phase 1](#read-only-in-phase-1) | Proposed | The registry refuses a write-class tool until `req-ai-readonly-v0` is amended |

---

### The tap_ai App
----
RID: `req-tap-ai-app`

Status: `Proposed`

`tap_ai` is a new first-party Django app, peer to `tap_grid`, `tap_cares` and `tap_auth`, and the home `req-ai-surface` names for TAP's AI integration. This spec reconciles with that requirement rather than duplicating it: `req-ai-surface` states what the app is for (read-only graph reasoning, capability-gated, actor-bound), and this spec is the first slice of how.

#### Implementation

- **It owns:** the tool registry, the five phase 1 read tools, the CLI adapter (`manage.py agent_tools`), the MCP endpoint at `/mcp`, the call log records, the agent-steering skill and the acceptance question set.
- **It does not own:** authentication. Tokens, the OAuth server, the token middleware, the delegated agent actor and the agent reader role are `tap_auth` (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`). Graph, Search, run and plugin data stay with their owning apps; `tap_ai` calls their service functions.
- **An inbound endpoint is not an outbound transport.** The principle that core ships no transports (`req-tap-cares-v0-emitter`: collectors and emitters bring their own client libraries for the systems they reach) is about outbound calls to outside systems. `/mcp` is an inbound server endpoint, like the web UI and `tap_api`, and the owner placed it in core.
- **What the build adds** to make it a real app: `tap_ai/apps.py` and the package, an `INSTALLED_APPS` entry, `/mcp` reserved through the `reserved_url_prefixes` registry (`req-tap-auth-app` describes the mechanism), the MCP library as a reviewed core dependency, a Subsystems row in `architecture.md` (which today says there is no `tap_ai` app) through the `update-architecture` skill, and the skill wired by `wire-skills`. This spec adds only the `tap_ai/specs/` folder.
- **Later slices** live in this app too: the in-app chat agent and its model providers, and phase 2's write tools.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-app-1 | Installed Core App | Proposed | `tap_ai` is in `INSTALLED_APPS`, has an `architecture.md` Subsystems row, and reserves `/mcp`. | |
| req-tap-ai-app-2 | No Auth Logic | Proposed | `tap_ai` contains no token validation, OAuth or role logic; it reads the caller `tap_auth` bound. | |

---

### One Tool Registry
----
RID: `req-tap-ai-registry`

Status: `Proposed`

Agent tools live in one transport-neutral registry in `tap_ai`. The five phase 1 tools are `tap_ai` code too. Each calls the service functions of the app that owns the data it reads (`tap_grid` for queries, Searches and the schema, `tap_cares` for runs, `tap_plugins` for plugins) and holds no data logic of its own.

#### Implementation

- **A tool declaration** carries: a dotted name (`grid.query`, `grid.search.run`); a description written for a model to read; an input JSON Schema and an output JSON Schema, every property described (`req-ai-machine-legible`); the capability the call requires; its class (`read` in phase 1); and the service-layer function it calls.
- **Calls run in-process.** An adapter resolves the caller, binds it into `CallerContext`, validates the input against the tool's schema, calls the tool's function, and validates the output against its output schema before returning it. No adapter reaches a tool through HTTP or through another adapter.
- **Listing is filtered.** `list` returns only the tools whose required capability the caller holds after every narrowing (a token's scopes, `req-tap-auth-oauth-scopes`). A tool the caller cannot use is absent, not listed and then refused.
- **Errors are typed.** A refused call returns the service layer's typed error (denial, not found, invalid input, bound exceeded) with a stable code and, for a denial, the missing capability's name.
- **Others contribute later.** Phase 1 registers only `tap_ai`'s own tools. Another app or a plugin declaring tools into the registry is phase 2, under the plugin-capability mechanism.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-registry-1 | Declared Once | Proposed | Each phase 1 tool is declared once in `tap_ai`, with a described input and output schema, a required capability and a class; the CLI and the MCP endpoint list the same tool set from the same registry. | |
| req-tap-ai-registry-2 | Schemas Enforced Both Ways | Proposed | An input that fails the tool's schema is refused before the tool runs; an output that fails its schema is a server error, not a returned result. | |
| req-tap-ai-registry-3 | Listing Follows Capability | Proposed | A caller without a tool's capability does not see it in `list`, and calling it by name returns the typed denial naming the capability. | |
| req-tap-ai-registry-4 | No Tool Logic In Adapters | Proposed | Neither the CLI nor the MCP endpoint contains query, Search, schema, run or plugin logic; each only resolves the caller, validates and calls the registry. | |

---

### Named Caller, No Bypass
----
RID: `req-tap-ai-caller`

Status: `Proposed`

Every tool call runs as a named actor through the service layer (`req-tap-auth-actor-model`, `req-tap-auth-service-boundary`). This is the requirement the 2026-11-30 assessment makes load-bearing: agents reached for the superuser because no supported read existed.

#### Implementation

- **The MCP endpoint** binds the delegated agent actor that `spec-tap-auth-agent-oauth-v0.md` resolves from the token (`req-tap-auth-oauth-delegated-actor`).
- **The CLI adapter** binds the actor its caller names explicitly (`req-tap-ai-cli`). It has no default actor, and naming the superuser is not a shortcut: a call is authorized exactly as that user's UI request would be.
- **Reads go through the canonical read path.** Graph reads use Gryphon or a stored Search on the read-only role (`req-grid-search-canonical-read`, `req-grid-search-readonly.sec`); registry and run reads use their owning app's service functions. No tool issues raw SQL, and no tool reads `Entity.objects` or `Edge.objects` outside those functions.
- **No `acting_as` in tools.** A tool never switches identity; `acting_as` stays reserved for program actors at a no-request boundary and for delegation, as `req-tap-auth-actor-model` says.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-caller-1 | Bound Actor Required | Proposed | A tool call with no resolvable actor is refused with `missing_actor` before the tool runs, through both adapters. | |
| req-tap-ai-caller-2 | Same Answer As The UI | Proposed | The same query run as the same user through a tool and through the UI's Search path returns the same rows, and a user lacking `grid.read` is denied both. | |
| req-tap-ai-caller-3 | No Raw Reads | Proposed | A source scan finds no raw SQL, no `connection.cursor`, no `acting_as` and no direct `Entity.objects` or `Edge.objects` read in any tool function. | |

---

### Gryphon Query Tool
----
RID: `req-tap-ai-query`

Status: `Proposed`

`grid.query` runs a Gryphon query with parameters and returns its rows. It is the tool agents already improvise most often, as `execute_gryphon_raw` inside a shell script.

#### Implementation

- **Input:** the Gryphon text, a parameter object, and a page cursor. **Output:** the rows in Gryphon's row shape, the columns, whether more rows remain, and the next cursor.
- **Execution** is Gryphon's own executor on the `search_readonly` connection (`req-grid-search-readonly-role.sec`, `req-boot-search-role`), so the database refuses a write and the role's statement limits apply, whatever the query says.
- **Capability:** `grid.read`.
- **Gryphon's rules apply unchanged.** A query Gryphon refuses is returned as Gryphon's error with its named remedy; the tool adds no rewriting and no fallback.
- **Bounds:** the row count per page, the bytes per response and the statement time come from `req-tap-ai-bounds`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-query-1 | Rows From Gryphon | Proposed | `grid.query` returns the same rows as Gryphon's executor for the same query and parameters, paged by cursor until no rows remain. | |
| req-tap-ai-query-2 | Read-Only By Role | Proposed | A query is executed on the `search_readonly` connection; a write attempted through it is refused by the database. | |
| req-tap-ai-query-3 | Errors Passed Through | Proposed | A query Gryphon rejects returns Gryphon's error code and remedy, and nothing executes. | |

---

### Stored Search Tools
----
RID: `req-tap-ai-search`

Status: `Proposed`

Stored Searches (`req-grid-search-obj`) are TAP's named, reviewed queries, the same ones pages and panels run. Three tools expose them: `grid.search.list`, `grid.search.describe` and `grid.search.run`.

#### Implementation

- **`grid.search.list`** returns each visible Search's name, description and owning plugin, filterable by plugin and by text.
- **`grid.search.describe`** returns one Search's description, its `input_schema` with defaults, and its result columns, so an agent learns how to call it without reading code.
- **`grid.search.run`** runs a Search by name with inputs, validated against its `input_schema` with defaults filled exactly as the UI path fills them, and returns its rows, paged.
- **Execution** is the Search's own runner (Gryphon, `orm` or `module`) through the Search service, so a Search returns the same rows to an agent as to a page. Every mode runs on the read-only connection (`req-grid-search-readonly.sec`), so the tool's `read` class is enforced by the database, not only declared.
- **Capability:** `grid.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-search-1 | Describe Without Code | Proposed | `grid.search.describe` returns the Search's description, `input_schema` and defaults, and result columns. | |
| req-tap-ai-search-2 | Same Rows As A Page | Proposed | `grid.search.run` with the same inputs returns the same rows as the Search service called by a page, defaults included. | |
| req-tap-ai-search-3 | Inputs Validated | Proposed | An input that fails the Search's `input_schema` is refused before the runner is invoked, with the schema error. | |
| req-tap-ai-search-4 | Every Runner Read-Only | Proposed | A test Search whose `module` runner attempts a write, run through `grid.search.run`, is refused by the database and the write does not land; likewise an `orm` runner. | The Search service already runs every mode on the read-only connection (`req-grid-search-readonly.sec`); this proves it through the tool. |

---

### Schema Describe Tool
----
RID: `req-tap-ai-schema`

Status: `Proposed`

`grid.schema.describe` tells an agent what the grid can hold: entity types, their fields with descriptions, edge types and which types they connect. In the assessment, agents learned these shapes by reading model code and GRIFT seed files by hand.

#### Implementation

- **Without arguments** it lists entity and edge types with their descriptions and owning plugins. **With a type name** it returns that type's fields (name, JSON type, description, whether required), its natural key, its declared inbound and outbound edges, and its default dimensions.
- **Source:** the grid registry (`req-grid-registry`) and each model's declared field schema. It reads the registry, never graph data.
- **Capability:** `grid.discover`, which is less sensitive than `grid.read` and which the agent reader role holds (`req-tap-auth-oauth-agent-role`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-schema-1 | Types And Edges | Proposed | The tool lists every registered entity and edge type with its description and owning plugin, and for one type returns its fields with descriptions, natural key and declared edges. | |
| req-tap-ai-schema-2 | Discovery Only | Proposed | The tool requires `grid.discover`, returns no node or edge data, and a caller without `grid.discover` cannot list it. | |

---

### Run Inspect Tool
----
RID: `req-tap-ai-run-inspect`

Status: `Proposed`

`cares.run.inspect` answers "what did this run do?" — the read three of the six surveyed sessions asked for. It is built on the run report (`req-tap-cares-run-report`) and the report's pointers (`req-tap-cares-run-report-pointers`).

#### Implementation

- **Selectors:** a run id, a collection or emission job id, or a run configuration id (its most recent runs, newest first, paged).
- **Output:** the run's lifecycle status, conclusion and reason, its sealed report (scopes, counts, diagnostics sample, extensions), its run configuration and revision, the code identity it ran, and its batches with their dispositions.
- **What it wrote:** for each batch, the counts of nodes and edges created, re-observed and retired, with the entity ids paged on request. Run-minted nodes are found by their `run_id` (`req-tap-cares-run-id`); nothing is inferred from timestamps.
- **Capability:** `grid.read`. The report is already sanitized at seal, so the tool returns it as stored.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-run-inspect-1 | Report And Batches | Proposed | For a completed run, the tool returns its status, conclusion, report and batches, matching the stored run and batch rows. | |
| req-tap-ai-run-inspect-2 | What It Wrote | Proposed | The created, re-observed and retired counts per batch match the batch's own records, and the paged entity ids resolve to those rows. | |
| req-tap-ai-run-inspect-3 | By Configuration | Proposed | Given a run configuration id, the tool returns that configuration's runs newest first, paged. | |

---

### Loaded Plugins Tool
----
RID: `req-tap-ai-plugins`

Status: `Proposed`

`plugins.list` reports which plugins this instance loaded and from what code, so an agent can say which version produced the data it reads.

#### Implementation

- **Output per plugin:** slug, release, commit, source hash, the entity types, Searches, collectors and emitters it registers, and whether it is enabled.
- **Source:** the install registry and the boot record (`req-tap-plugin-arch-install-registry`, `req-boot-report`); the tool reads them, it does not import plugin modules to find out.
- **Capability:** `plugins.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-plugins-1 | What Is Loaded | Proposed | The tool lists every installed plugin with its slug, release, commit and source hash, matching the install registry, and with what each registers. | |

---

### CLI Adapter
----
RID: `req-tap-ai-cli`

Status: `Proposed`

The CLI adapter is the first door. It runs inside the stack, needs no network credential, and replaces the shell scripts development sessions write today. It is the local adapter the layer 2 design already planned, built first.

#### Implementation

- **Command:** `manage.py agent_tools list`, `manage.py agent_tools describe <tool>`, and `manage.py agent_tools call <tool> --input '<json>'` (or `--input-file`).
- **Actor:** the caller names it with `--user-id` (authoritative) or `--email` (a lookup that fails loud on zero or several matches), the selector convention of `req-tap-auth-user-lookup`. There is no default actor and no flag that skips authorization.
- **Output:** JSON on stdout, exactly the tool's output schema; errors as a JSON error object on stdout with a non-zero exit code; nothing else on stdout.
- **Bounds:** the CLI runs under the read-only role's limits and the same per-call row and byte bounds as the MCP endpoint, once those are set (`req-tap-ai-bounds`); until they are, it uses the role's existing statement limits and pages at the tool's own cursor.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-cli-1 | List, Describe, Call | Proposed | `agent_tools list`, `describe` and `call` return JSON matching the registry's tool set, schemas and outputs. | |
| req-tap-ai-cli-2 | Explicit Actor | Proposed | A call without `--user-id` or `--email` is refused; an `--email` matching zero or several users is refused; the call is authorized as the named user. | |
| req-tap-ai-cli-3 | Machine-Clean Output | Proposed | Stdout carries only the JSON result or JSON error; a failure exits non-zero. | |

---

### MCP Endpoint
----
RID: `req-tap-ai-mcp`

Status: `Proposed`

The second door: an MCP server inside `tap_ai`, speaking Streamable HTTP at `/mcp`, that carries the registry's tools to remote agents authenticated by OAuth. It is in core from the start (owner ruling 2026-12-01), not a plugin.

#### Implementation

- **Transport:** MCP Streamable HTTP at `/mcp`, using a reviewed MCP library as a core dependency.
- **Authentication** is `tap_auth`'s token middleware, which binds the delegated agent actor before the endpoint runs (`req-tap-auth-oauth-middleware`). The endpoint never reads a token itself.
- **Discovery:** an unauthenticated request gets `401` with a `WWW-Authenticate` header naming the protected-resource metadata, so MCP clients find TAP's authorization server.
- **Tools:** `tools/list` returns the registry's tools filtered by the caller's effective capabilities (`req-tap-ai-registry`); `tools/call` runs one through the registry, with its input and output schemas.
- **Bounds:** the endpoint refuses to start while any bound is unset (`req-tap-ai-bounds`).
- **Streaming responses** hold a connection open, so how the serving processes handle them (async views, or the call on a worker with events streamed) is decided by measurement in the build.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-mcp-1 | Lists And Calls Through The Registry | Proposed | An authenticated MCP client's `tools/list` matches the registry filtered by its capabilities, and `tools/call` returns the tool's output. | |
| req-tap-ai-mcp-2 | Discoverable 401 | Proposed | An unauthenticated request to `/mcp` gets `401` with a `WWW-Authenticate` header pointing at the protected-resource metadata, and no redirect. | |
| req-tap-ai-mcp-3 | Real Client | Proposed | Claude Code connects to `/mcp` through the OAuth flow on a demo instance and answers an acceptance question through it. | |

---

### Bounds Required, Values Measured
----
RID: `req-tap-ai-bounds`

Status: `Proposed`

Every resource bound on the tools is a required setting with no default. The values are measured on real grids and brought to the owner before they are set, under the rule that no limit is chosen arbitrarily.

#### Implementation

- **The bounds:** rows per page, bytes per response, requests per caller per window, concurrent calls per caller, and Gryphon statement time for tool calls (where it differs from the read-only role's own limit).
- **Unset means not exposed.** The MCP endpoint refuses to start while any bound is unset, and says which. The CLI runs before they are set, inside the container, under the read-only role's existing limits.
- **Measured.** The values come from timing the acceptance questions (`req-tap-ai-acceptance`) and the development sessions' own use of the CLI on the demo grids, recorded with the measurement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-bounds-1 | No Defaults | Proposed | Each bound is a setting with no default value; a test asserts none is set in code. | |
| req-tap-ai-bounds-2 | Network Waits For Values | Proposed | The MCP endpoint refuses to start while any bound is unset, naming the missing ones. | |

---

### Every Call Logged
----
RID: `req-tap-ai-audit`

Status: `Proposed`

Every tool call writes one structured log record. Reads are frequent, so they are logged rather than stored as grid nodes; the log is how phase 2 is designed from real use.

#### Implementation

- **The record:** the actor and, for a delegated call, the human it acts for and the OAuth client; the adapter; the tool; the input's size and a hash of it; the rows and bytes returned; the duration; the outcome and error code.
- **Not the content.** The record holds sizes and a hash, never the query text's literals or any returned value, and passes through the secret masker like every log record (`req-tap-auth-logging`).
- **Machine-legible.** It uses the structured message object with a stable code, so usage can be counted by tool, actor and outcome.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-audit-1 | One Record Per Call | Proposed | Each call through either adapter, allowed or refused, writes exactly one record with actor, delegator, client, adapter, tool, sizes, duration and outcome. | |
| req-tap-ai-audit-2 | No Content Logged | Proposed | The record contains no query literal and no returned value; a test with a secret-shaped input finds it nowhere in the log. | |

---

### Agents Steered To The Tools
----
RID: `req-tap-ai-skill`

Status: `Proposed`

A repo skill makes the tools the first choice for grid reads in development sessions, so the supported path becomes the habit (`req-ai-operable-procedures`).

#### Implementation

- **The skill** (`tap_ai/skills/read-the-grid/SKILL.md`, wired like the other repo skills) tells an agent to read a running grid through `manage.py agent_tools`: which tool answers which kind of question, how to name the actor, and how to page.
- **It names what not to do** for grid reads: `manage.py shell` scripts, raw SQL, and `acting_as` to the superuser. Database administration (locks, plans, test databases) stays a developer's job and is out of the skill's scope.
- **`AGENTS.md`** points to the skill in one line, beside the Gryphon rules.
- **Written in the build.** This spec fixes what the skill says; the skill is written with the CLI.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-skill-1 | Skill Present | Proposed | The skill exists, is wired by `wire-skills`, maps question kinds to tools, and names shell scripts, raw SQL and `acting_as` as the paths it replaces for grid reads. | |

---

### Accepted Against User Questions
----
RID: `req-tap-ai-acceptance`

Status: `Proposed`

Development agents check code; a deployed user asks about content. Phase 1 is accepted against a written set of user questions over a demo grid, each of which must be answerable through the tools alone.

#### Implementation

- **The set lives in the repository** with the demo grid it runs against, and the owner approves it. The draft below is for that review, written against the 20x story the playground seeds:
  1. Which KSIs are failing right now, and what evidence supports each one?
  2. Which open findings are critical or high, and which systems do they affect?
  3. What is inside the authorization boundary, and what runs on each system?
  4. Which findings have been open longest?
  5. Which assets have no recorded owner?
  6. Which hosts carry a given vulnerable package?
  7. Is the data current: when did each collector last complete, and did it conclude complete or partial?
  8. What did the last run of a given collector write, re-observe and retire?
  9. Which stored Searches cover compliance, and what does one return for a given system?
  10. Which plugin versions produced the data behind an answer?
- **Passing** means an agent using only the phase 1 tools, as a user holding the agent reader role, answers each question correctly against the demo grid, with each call logged.
- **Timed.** The runs are timed and sized; those measurements feed `req-tap-ai-bounds`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-acceptance-1 | Questions Approved | Proposed | The question set and its demo grid are in the repository and approved by the owner. | Draft above. |
| req-tap-ai-acceptance-2 | Answered Through Tools | Proposed | Each question is answered correctly through the phase 1 tools alone, as the agent reader role, and the calls appear in the log. | |

---

### Read Only In Phase 1
----
RID: `req-tap-ai-read-only`

Status: `Proposed`

Phase 1 is reading only, so `req-ai-readonly-v0` stays as written. Writes and GRIFT import are phase 2, when they will run under the delegated agent actor through the service layer.

#### Implementation

- **The registry refuses a `write`-class tool** while `req-ai-readonly-v0` stands; adding one is a spec change, not a code change.
- **No write path exists through the tools.** Every phase 1 tool reads, and Gryphon runs on a role that cannot write.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ai-read-only-1 | No Write Tool | Proposed | Registering a tool of class `write` fails at startup with a named error citing `req-ai-readonly-v0`. | |

---

## Out Of Scope

- **Writes and GRIFT import** — phase 2, after `req-ai-readonly-v0` is amended.
- **The in-app chat agent** — step 2 of the AI integration, which calls the same registry in-process; its provider and model questions are open.
- **Instance management and development tools** (layers 2 and 3) — database diagnostics, GRIFT import benchmarking, plugin installation. The sessions asked for some of these; they belong to operator and developer surfaces, never to the grid-user tools.
- **Personal access tokens** — deferred until a non-interactive caller such as CI needs one (`spec-tap-auth-agent-oauth-v0.md`).

## Build Order

1. The `tap_ai` app, the registry and the five tools, with the CLI, the skill and call logging.
2. The OAuth server, token middleware, delegated agent actor and agent reader role, in `tap_auth`.
3. The MCP endpoint at `/mcp`.
4. The acceptance run, which also produces the measurements for the bounds.

## Relationship To Other Specs

- **`specs/spec-ai-integration.md`** — the AI posture and the phase plan; `req-ai-surface` names this app, and this spec is its phase 1 slice.
- **`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`** — how a remote agent authenticates: OAuth, the token middleware, the delegated agent actor and the agent reader role.
- **`tap_cares/specs/spec-tap-cares-v0.md`** — where "core ships no transport" is stated, for outbound collector and emitter calls; `/mcp` is inbound.
- **`tap_auth/specs/spec-tap-auth-v0.md`** — the actor model, capabilities and policy every call obeys.
- **`tap_grid/specs/spec-grid-search.md`** — stored Searches and the read-only role the query and Search tools run on.
- **`tap_cares/specs/spec-tap-cares-run.md`** — the run report that run inspection returns.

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
