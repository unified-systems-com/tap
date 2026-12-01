# Agent Access Specification

## Philosophy

An agent (Claude Code, Cursor, a partner's assistant) should be able to read a TAP grid the way a person reads it through the UI: as a named user, through the service layer, with that user's permissions and nothing more. Today it cannot. `tap_api` accepts only a browser session, so no agent outside the container can authenticate, and the agents inside the container (the sessions that build TAP) read live data by writing one-off `manage.py shell` scripts, often bound to the superuser to get past the identity model.

This spec defines phase 1 of agent access: **remote reading of the grid**. It is built from evidence rather than guesswork. An assessment on 2026-11-30 classified 51,813 shell commands in the local transcripts of every TAP development session and subagent since 2026-11-06, and asked the six active sessions how they read the grid:

- Only 1,273 commands (2.5%) touched a running stack; the sessions verify nearly everything through tests.
- Of those, the reads that asked the grid a question went through Gryphon or the ORM inside `manage.py shell`: 55 commands called `execute_gryphon_raw`, and 45 scripts switched identity with `acting_as(...)`, 26 of them to the superuser or admin.
- Raw SQL (319 commands) was almost entirely database administration: lock views, index checks, creating and dropping test databases.
- The HTTP API was effectively unused: 12 calls to `/api/v1` in three weeks.
- Asked what they wished existed, the sessions converged on five reads: run a Gryphon query or a stored Search by name, describe the schema, show what a run wrote, and list the loaded plugins.

So phase 1 ships those five reads as supported tools, defined once and reachable through two doors: an in-container CLI that development sessions use at once, and an MCP endpoint that remote agents reach through OAuth (`spec-tap-auth-agent-oauth-v0.md`). The evidence is developer-shaped, and a deployed user asks about content, not code, so phase 1 is judged against written user questions and every call is logged so later phases are designed from real use.

The doctrine:

> An agent reads through the same service layer, as the same named user, under the same capability checks as the UI. A tool is defined once; a transport only carries it.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Registry | Every agent tool is declared once, with described input and output schemas and a required capability; the CLI and MCP adapters carry the same tools. |
| 2. | Named, Bounded Caller | Every call runs as a named actor through the service layer; no superuser default, no `acting_as` workaround, no raw SQL. |
| 3. | The Reads Agents Need | Gryphon, stored Searches, the schema, run inspection and loaded plugins: the reads development agents already improvise. |
| 4. | Read Only | Phase 1 registers no write tool; writes and GRIFT are phase 2 under `req-ai-readonly-v0`. |
| 5. | Measured, Not Guessed | Every bound is required and unset until measured and approved by the owner; every call is logged so later phases learn from use. |
| 6. | Judged By Users | Phase 1 is accepted against a written set of real user questions over a demo grid, not against developer convenience. |

## Prior Art

- **Model Context Protocol (MCP)** — tools with JSON Schema inputs and outputs, listed per session and filtered by what the caller may do; the protocol phase 1's network adapter speaks.
- **GitHub's and Neo4j's MCP servers** — a read-only mode in which write tools are never listed; Neo4j's note that only enforcement in the data layer truly holds, which TAP has in the read-only Gryphon role.
- **Supabase's MCP guidance** — read-only mode reduces but does not remove the risk of instructions hidden in data reaching an agent that can also send data out.
- **`kubectl` and `gh` with `--output json`** — one command surface for people and scripts, with structured output as a first-class format rather than parsed text.
- **TAP's own declarative registries** — capabilities, roles and reserved URL prefixes are declared by their owning app and synced, not hand-listed; tools follow the same pattern.
- **The 2026-08 internal assessment** (`docs/misc/doc-ai-mcp-affordance-assessment.md`) recommended an MCP adapter in front of the REST API. This spec reverses it: the REST API has no write or schema surface and accepts no machine credential, and a remote adapter could not forward a user's token under MCP's authorization rules, so tools call the service layer in-process instead.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-agent-access-registry | [One Tool Registry](#one-tool-registry) | Proposed | Tools declared once by their owning app, with described schemas, a required capability and a read class; adapters only carry them |
| req-agent-access-caller | [Named Caller, No Bypass](#named-caller-no-bypass) | Proposed | Every call binds a named actor and goes through the service layer; no superuser default, no `acting_as` workaround, no raw SQL tool |
| req-agent-access-query | [Gryphon Query Tool](#gryphon-query-tool) | Proposed | Run a Gryphon query with parameters on the read-only role; rows as JSON; paged and bounded |
| req-agent-access-search | [Stored Search Tools](#stored-search-tools) | Proposed | List, describe (with `input_schema`) and run stored Searches by name |
| req-agent-access-schema | [Schema Describe Tool](#schema-describe-tool) | Proposed | Entity types, fields with descriptions, edge types with their endpoints, under `grid.discover` |
| req-agent-access-run-inspect | [Run Inspect Tool](#run-inspect-tool) | Proposed | A run's report, conclusion, batches, and the nodes and edges it wrote, re-observed or retired, by run, job or run configuration |
| req-agent-access-plugins | [Loaded Plugins Tool](#loaded-plugins-tool) | Proposed | The plugins this instance loaded, with release, commit and source identity |
| req-agent-access-cli | [CLI Adapter](#cli-adapter) | Proposed | `manage.py agent_tools` lists, describes and calls tools with JSON output, as an explicitly selected named actor |
| req-agent-access-bounds | [Bounds Required, Values Measured](#bounds-required-values-measured) | Proposed | Rows, bytes, paging, rate and statement time are required settings with no default; a network adapter refuses to start while any is unset |
| req-agent-access-audit | [Every Call Logged](#every-call-logged) | Proposed | One structured log record per call with actor, delegator, client, tool, sizes, duration and outcome; reads are not grid nodes |
| req-agent-access-skill | [Agents Steered To The Tools](#agents-steered-to-the-tools) | Proposed | A repo skill makes the tools the first choice for grid reads in development sessions |
| req-agent-access-acceptance | [Accepted Against User Questions](#accepted-against-user-questions) | Proposed | A written set of user questions over a demo grid, each answerable through the tools alone |
| req-agent-access-read-only | [Read Only In Phase 1](#read-only-in-phase-1) | Proposed | The registry refuses a write-class tool until `req-ai-readonly-v0` is amended |

---

### One Tool Registry
----
RID: `req-agent-access-registry`

Status: `Proposed`

Agent tools live in one transport-neutral registry. A tool is declared by the app that owns the data it reads, the way capabilities and reserved URL prefixes are declared: `tap_grid` declares the query, Search and schema tools, `tap_cares` declares run inspection, and `tap_plugins` declares the loaded-plugins tool. The registry itself lives in `tap_api`, the machine-caller edge, and holds no tool logic of its own.

#### Implementation

- **A tool declaration** carries: a dotted name (`grid.query`, `grid.search.run`); a description written for a model to read; an input JSON Schema and an output JSON Schema, every property described (`req-ai-machine-legible`); the capability the call requires; its class (`read` in phase 1); and the service-layer function it calls.
- **Calls run in-process.** An adapter resolves the caller, binds it into `CallerContext`, validates the input against the tool's schema, calls the tool's function, and validates the output against its output schema before returning it. No adapter reaches a tool through HTTP or through another adapter.
- **Listing is filtered.** `list` returns only the tools whose required capability the caller holds after every narrowing (a token's scopes, `req-tap-auth-oauth-scopes`). A tool the caller cannot use is absent, not listed and then refused.
- **Errors are typed.** A refused call returns the service layer's typed error (denial, not found, invalid input, bound exceeded) with a stable code and, for a denial, the missing capability's name.
- **Plugins contribute later.** Phase 1 registers only core tools. A plugin declaring its own tools is phase 2, under the plugin-capability mechanism.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-registry-1 | Declared Once | Proposed | Each phase 1 tool is declared once, by its owning app, with a described input and output schema, a required capability and a class; the CLI and the network adapter list the same tool set from the same registry. | |
| req-agent-access-registry-2 | Schemas Enforced Both Ways | Proposed | An input that fails the tool's schema is refused before the tool runs; an output that fails its schema is a server error, not a returned result. | |
| req-agent-access-registry-3 | Listing Follows Capability | Proposed | A caller without a tool's capability does not see it in `list`, and calling it by name returns the typed denial naming the capability. | |
| req-agent-access-registry-4 | No Tool Logic In Adapters | Proposed | Neither adapter contains query, Search, schema, run or plugin logic; each only resolves the caller, validates and calls the registry. | |

---

### Named Caller, No Bypass
----
RID: `req-agent-access-caller`

Status: `Proposed`

Every tool call runs as a named actor through the service layer (`req-tap-auth-actor-model`, `req-tap-auth-service-boundary`). This is the requirement the 2026-11-30 assessment makes load-bearing: agents reached for the superuser because no supported read existed.

#### Implementation

- **The network adapter** binds the delegated agent actor that `spec-tap-auth-agent-oauth-v0.md` resolves from the token (`req-tap-auth-oauth-delegated-actor`).
- **The CLI adapter** binds the actor its caller names explicitly (`req-agent-access-cli`). It has no default actor, and naming the superuser is not a shortcut: a call is authorized exactly as that user's UI request would be.
- **Reads go through the canonical read path.** Graph reads use Gryphon or a stored Search on the read-only role (`req-grid-search-canonical-read`, `req-grid-search-readonly.sec`); registry and run reads use their owning app's service functions. No tool issues raw SQL, and no tool reads `Entity.objects` or `Edge.objects` outside those functions.
- **No `acting_as` in tools.** A tool never switches identity; `acting_as` stays reserved for program actors at a no-request boundary and for delegation, as `req-tap-auth-actor-model` says.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-caller-1 | Bound Actor Required | Proposed | A tool call with no resolvable actor is refused with `missing_actor` before the tool runs, through both adapters. | |
| req-agent-access-caller-2 | Same Answer As The UI | Proposed | The same query run as the same user through a tool and through the UI's Search path returns the same rows, and a user lacking `grid.read` is denied both. | |
| req-agent-access-caller-3 | No Raw Reads | Proposed | A source scan finds no raw SQL, no `connection.cursor`, no `acting_as` and no direct `Entity.objects` or `Edge.objects` read in any tool function. | |

---

### Gryphon Query Tool
----
RID: `req-agent-access-query`

Status: `Proposed`

`grid.query` runs a Gryphon query with parameters and returns its rows. It is the tool agents already improvise most often, as `execute_gryphon_raw` inside a shell script.

#### Implementation

- **Input:** the Gryphon text, a parameter object, and a page cursor. **Output:** the rows in Gryphon's row shape, the columns, whether more rows remain, and the next cursor.
- **Execution** is Gryphon's own executor on the `search_readonly` connection (`req-grid-search-readonly-role.sec`, `req-boot-search-role`), so the database refuses a write and the role's statement limits apply, whatever the query says.
- **Capability:** `grid.read`.
- **Gryphon's rules apply unchanged.** A query Gryphon refuses is returned as Gryphon's error with its named remedy; the tool adds no rewriting and no fallback.
- **Bounds:** the row count per page, the bytes per response and the statement time come from `req-agent-access-bounds`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-query-1 | Rows From Gryphon | Proposed | `grid.query` returns the same rows as Gryphon's executor for the same query and parameters, paged by cursor until no rows remain. | |
| req-agent-access-query-2 | Read-Only By Role | Proposed | A query is executed on the `search_readonly` connection; a write attempted through it is refused by the database. | |
| req-agent-access-query-3 | Errors Passed Through | Proposed | A query Gryphon rejects returns Gryphon's error code and remedy, and nothing executes. | |

---

### Stored Search Tools
----
RID: `req-agent-access-search`

Status: `Proposed`

Stored Searches (`req-grid-search-obj`) are TAP's named, reviewed queries, the same ones pages and panels run. Three tools expose them: `grid.search.list`, `grid.search.describe` and `grid.search.run`.

#### Implementation

- **`grid.search.list`** returns each visible Search's name, description and owning plugin, filterable by plugin and by text.
- **`grid.search.describe`** returns one Search's description, its `input_schema` with defaults, and its result columns, so an agent learns how to call it without reading code.
- **`grid.search.run`** runs a Search by name with inputs, validated against its `input_schema` with defaults filled exactly as the UI path fills them, and returns its rows, paged.
- **Execution** is the Search's own runner (Gryphon, `orm` or `module`) through the Search service, so a Search returns the same rows to an agent as to a page.
- **Capability:** `grid.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-search-1 | Describe Without Code | Proposed | `grid.search.describe` returns the Search's description, `input_schema` and defaults, and result columns. | |
| req-agent-access-search-2 | Same Rows As A Page | Proposed | `grid.search.run` with the same inputs returns the same rows as the Search service called by a page, defaults included. | |
| req-agent-access-search-3 | Inputs Validated | Proposed | An input that fails the Search's `input_schema` is refused before the runner is invoked, with the schema error. | |

---

### Schema Describe Tool
----
RID: `req-agent-access-schema`

Status: `Proposed`

`grid.schema.describe` tells an agent what the grid can hold: entity types, their fields with descriptions, edge types and which types they connect. In the assessment, agents learned these shapes by reading model code and GRIFT seed files by hand.

#### Implementation

- **Without arguments** it lists entity and edge types with their descriptions and owning plugins. **With a type name** it returns that type's fields (name, JSON type, description, whether required), its natural key, its declared inbound and outbound edges, and its default dimensions.
- **Source:** the grid registry (`req-grid-registry`) and each model's declared field schema. It reads the registry, never graph data.
- **Capability:** `grid.discover`, which is less sensitive than `grid.read` and which the agent reader role holds (`req-tap-auth-oauth-agent-role`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-schema-1 | Types And Edges | Proposed | The tool lists every registered entity and edge type with its description and owning plugin, and for one type returns its fields with descriptions, natural key and declared edges. | |
| req-agent-access-schema-2 | Discovery Only | Proposed | The tool requires `grid.discover`, returns no node or edge data, and a caller without `grid.discover` cannot list it. | |

---

### Run Inspect Tool
----
RID: `req-agent-access-run-inspect`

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
| req-agent-access-run-inspect-1 | Report And Batches | Proposed | For a completed run, the tool returns its status, conclusion, report and batches, matching the stored run and batch rows. | |
| req-agent-access-run-inspect-2 | What It Wrote | Proposed | The created, re-observed and retired counts per batch match the batch's own records, and the paged entity ids resolve to those rows. | |
| req-agent-access-run-inspect-3 | By Configuration | Proposed | Given a run configuration id, the tool returns that configuration's runs newest first, paged. | |

---

### Loaded Plugins Tool
----
RID: `req-agent-access-plugins`

Status: `Proposed`

`plugins.list` reports which plugins this instance loaded and from what code, so an agent can say which version produced the data it reads.

#### Implementation

- **Output per plugin:** slug, release, commit, source hash, the entity types, Searches, collectors and emitters it registers, and whether it is enabled.
- **Source:** the install registry and the boot record (`req-tap-plugin-arch-install-registry`, `req-boot-report`); the tool reads them, it does not import plugin modules to find out.
- **Capability:** `plugins.read`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-plugins-1 | What Is Loaded | Proposed | The tool lists every installed plugin with its slug, release, commit and source hash, matching the install registry, and with what each registers. | |

---

### CLI Adapter
----
RID: `req-agent-access-cli`

Status: `Proposed`

The CLI adapter is the first door. It runs inside the stack, needs no network credential, and replaces the shell scripts development sessions write today. It is the local adapter the layer 2 design already planned, built first.

#### Implementation

- **Command:** `manage.py agent_tools list`, `manage.py agent_tools describe <tool>`, and `manage.py agent_tools call <tool> --input '<json>'` (or `--input-file`).
- **Actor:** the caller names it with `--user-id` (authoritative) or `--email` (a lookup that fails loud on zero or several matches), the selector convention of `req-tap-auth-user-lookup`. There is no default actor and no flag that skips authorization.
- **Output:** JSON on stdout, exactly the tool's output schema; errors as a JSON error object on stdout with a non-zero exit code; nothing else on stdout.
- **Bounds:** the CLI runs under the read-only role's limits and the same per-call row and byte bounds as the network adapter, once those are set (`req-agent-access-bounds`); until they are, it uses the role's existing statement limits and pages at the tool's own cursor.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-cli-1 | List, Describe, Call | Proposed | `agent_tools list`, `describe` and `call` return JSON matching the registry's tool set, schemas and outputs. | |
| req-agent-access-cli-2 | Explicit Actor | Proposed | A call without `--user-id` or `--email` is refused; an `--email` matching zero or several users is refused; the call is authorized as the named user. | |
| req-agent-access-cli-3 | Machine-Clean Output | Proposed | Stdout carries only the JSON result or JSON error; a failure exits non-zero. | |

---

### Bounds Required, Values Measured
----
RID: `req-agent-access-bounds`

Status: `Proposed`

Every resource bound on the tools is a required setting with no default. The values are measured on real grids and brought to the owner before they are set, under the rule that no limit is chosen arbitrarily.

#### Implementation

- **The bounds:** rows per page, bytes per response, requests per caller per window, concurrent calls per caller, and Gryphon statement time for tool calls (where it differs from the read-only role's own limit).
- **Unset means not exposed.** The network adapter refuses to start while any bound is unset, and says which. The CLI runs before they are set, inside the container, under the read-only role's existing limits.
- **Measured.** The values come from timing the acceptance questions (`req-agent-access-acceptance`) and the development sessions' own use of the CLI on the demo grids, recorded with the measurement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-bounds-1 | No Defaults | Proposed | Each bound is a setting with no default value; a test asserts none is set in code. | |
| req-agent-access-bounds-2 | Network Waits For Values | Proposed | The network adapter refuses to start while any bound is unset, naming the missing ones. | |

---

### Every Call Logged
----
RID: `req-agent-access-audit`

Status: `Proposed`

Every tool call writes one structured log record. Reads are frequent, so they are logged rather than stored as grid nodes; the log is how phase 2 is designed from real use.

#### Implementation

- **The record:** the actor and, for a delegated call, the human it acts for and the OAuth client; the adapter; the tool; the input's size and a hash of it; the rows and bytes returned; the duration; the outcome and error code.
- **Not the content.** The record holds sizes and a hash, never the query text's literals or any returned value, and passes through the secret masker like every log record (`req-tap-auth-logging`).
- **Machine-legible.** It uses the structured message object with a stable code, so usage can be counted by tool, actor and outcome.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-audit-1 | One Record Per Call | Proposed | Each call through either adapter, allowed or refused, writes exactly one record with actor, delegator, client, adapter, tool, sizes, duration and outcome. | |
| req-agent-access-audit-2 | No Content Logged | Proposed | The record contains no query literal and no returned value; a test with a secret-shaped input finds it nowhere in the log. | |

---

### Agents Steered To The Tools
----
RID: `req-agent-access-skill`

Status: `Proposed`

A repo skill makes the tools the first choice for grid reads in development sessions, so the supported path becomes the habit (`req-ai-operable-procedures`).

#### Implementation

- **The skill** (`tap_grid/skills/read-the-grid/SKILL.md`, wired like the other repo skills) tells an agent to read a running grid through `manage.py agent_tools`: which tool answers which kind of question, how to name the actor, and how to page.
- **It names what not to do** for grid reads: `manage.py shell` scripts, raw SQL, and `acting_as` to the superuser. Database administration (locks, plans, test databases) stays a developer's job and is out of the skill's scope.
- **`AGENTS.md`** points to the skill in one line, beside the Gryphon rules.
- **Written in the build.** This spec fixes what the skill says; the skill is written with the CLI.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-skill-1 | Skill Present | Proposed | The skill exists, is wired by `wire-skills`, maps question kinds to tools, and names shell scripts, raw SQL and `acting_as` as the paths it replaces for grid reads. | |

---

### Accepted Against User Questions
----
RID: `req-agent-access-acceptance`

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
- **Timed.** The runs are timed and sized; those measurements feed `req-agent-access-bounds`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-acceptance-1 | Questions Approved | Proposed | The question set and its demo grid are in the repository and approved by the owner. | Draft above. |
| req-agent-access-acceptance-2 | Answered Through Tools | Proposed | Each question is answered correctly through the phase 1 tools alone, as the agent reader role, and the calls appear in the log. | |

---

### Read Only In Phase 1
----
RID: `req-agent-access-read-only`

Status: `Proposed`

Phase 1 is reading only, so `req-ai-readonly-v0` stays as written. Writes and GRIFT import are phase 2, when they will run under the delegated agent actor through the service layer.

#### Implementation

- **The registry refuses a `write`-class tool** while `req-ai-readonly-v0` stands; adding one is a spec change, not a code change.
- **No write path exists through the tools.** Every phase 1 tool reads, and Gryphon runs on a role that cannot write.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-agent-access-read-only-1 | No Write Tool | Proposed | Registering a tool of class `write` fails at startup with a named error citing `req-ai-readonly-v0`. | |

---

## Out Of Scope

- **Writes and GRIFT import** — phase 2, after `req-ai-readonly-v0` is amended.
- **The in-app chat agent** — step 2 of the AI integration, which calls the same registry in-process; its provider and model questions are open.
- **Instance management and development tools** (layers 2 and 3) — database diagnostics, GRIFT import benchmarking, plugin installation. The sessions asked for some of these; they belong to operator and developer surfaces, never to the grid-user tools.
- **Personal access tokens** — deferred until a non-interactive caller such as CI needs one (`spec-tap-auth-agent-oauth-v0.md`).

## Next Steps

- **The MCP adapter plugin.** The network door is a plugin mounting `/mcp` (Streamable HTTP) that carries this registry's tools, for starters; it moves into `tap_ai` later. Its own spec lives in its own repository, which needs the owner's approval to create.
- **Build order:** the registry and the five tools with the CLI, skill and logging first; then the OAuth server, token middleware, delegated actor and agent reader role; then the MCP plugin; then the acceptance run, which sets the bounds.

## Relationship To Other Specs

- **`specs/spec-ai-integration.md`** — the AI posture and the phase plan; this spec is phase 1's external-agent surface.
- **`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`** — how a remote agent authenticates: OAuth, the token middleware, the delegated agent actor and the agent reader role.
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
