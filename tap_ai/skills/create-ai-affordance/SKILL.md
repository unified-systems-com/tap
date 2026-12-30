---
name: create-ai-affordance
description: Create an AI affordance — a capability an agent can use, today a read tool in tap_ai's registry reached through `manage.py agent_tools` and, once listed, the MCP plugin's route at `/api/mcp/`. Starts from written user questions, decides whether a new tool is needed at all, wraps the owning service behind a capability with described schemas, typed errors, a projection, bounds and one audit record per call, declares the tool in the app that owns the service and registers it from that app's own `ready()`, then specs, tests, documents and ships it. Use when someone asks for "an AI tool for X", "let agents see Y", "an MCP tool", or "an affordance over <subsystem>". NOT for reading a grid with the existing tools (read-the-grid), NOT for write tools (phase 1 is read only), and NOT for the MCP plugin itself.
allowed-tools: Read Write Edit Grep Glob
argument-hint: <subsystem or question the affordance answers>
metadata:
  tap-audience: development
---

# Create an AI affordance

> **Skill source-of-truth.** Canonical location: `tap_ai/skills/create-ai-affordance/SKILL.md`. `.claude/skills/…` is a
> wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_ai/specs/spec-tap-ai-v0.md` and the
> lens is `docs/misc/agent-affordance-laws.md`; where this skill and either disagree, they win and this skill is the bug.

This skill grants no shell command in `allowed-tools`, as `read-the-grid` does not: every `scripts/dc` and
`scripts/implements-tag` run below goes through the host's normal approval. A wildcard over `scripts/dc` would
pre-approve any command in the container, which is the trust boundary the CLI relies on.

An AI affordance is something an agent can do in TAP and know, without reading Python, what it means, what it is
allowed to do with it, and when it must stop. Today every affordance is a **tool** in `tap_ai`'s transport-neutral
registry: declared once, called in-process through `tap_ai.registry.call`, carried by the CLI now and by the MCP plugin's route
(`/api/mcp/`, a `tap_api` route with a bearer token, not a receiver; ruling l1) once an install lists it. A tool is a thin, typed door onto a service another app already owns, and it is
**declared and registered by that app** (owner ruling 2026-12-04, Q44): `tap_ai` keeps the registry, the adapters,
the call audit and the bounds, not the domain tools. If you find yourself writing logic in the tool, you are building
in the wrong place.

The work has three phases with a stop between the first two: **design** (steps 1–7) ends in a written proposal the
owner rules on; **build** (8–11) happens only after; **ship** (12) is the ordinary PR flow.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Treat specs as canon** (13): the requirement is written in the same change as the tool, before the tests claim it.
- **Name the evidence behind every claim** (12): the proposal cites the service, the capability and the projection by file:line.
- **Grow the owning plugin when a capability is missing** (2): a missing service function or projection goes into the app that owns the data, never into the tool — and so does the tool itself.
- **Read the graph through Gryphon** (11): if Gryphon or a stored Search already answers the question, the affordance is a Search, not a tool.

## Why this exists

Phase 1 of `tap_ai` was built from evidence: 51,813 shell commands classified, six sessions asked what they wished
existed, five reads shipped (`spec-tap-ai-v0.md` *Philosophy*). Each tool after that was improvised from the last one.
Two worked examples now exist, and both teach:

- **`grid.history.timeline`** (PR #1587, commits `e90ef673` and `fb389d71`; `tap_ai/tools/history.py`,
  `tap_ai/tests/test_history_tool.py`). What went right was a full surface in one change: the tool, a spec
  requirement with four ACIDs (`req-tap-ai-history`), tests through registry and CLI, a dialect-help line saying
  history is not Gryphon, a `read-the-grid` row, an `architecture.md` mention, and two re-stamped claims whose
  requirement text had moved. What the review caught was error mapping: `KeyError` and `IndexError` are
  `LookupError`s, so a fault inside the read was reported as `not_found` — the tool told an agent a subject did not
  exist when the read had broken (Law 1). And a `capability_denied` message named the wrong capability. Both are the
  kind of thing only a deliberate "map every failure" step finds. It predates Q44, so it still lives in `tap_ai`;
  moving it to `tap_grid` is the Q44c follow-up.
- **`health.report`** (tap#1663; `tap_health/agent_tools.py`, `tap_health/tests/test_health_tool.py`,
  `specs/spec-tap-health-v0.md` `req-tap-health-agent-tool`). The first tool an app other than `tap_ai` declares and
  registers from its own `ready()`. It shows the rest of the procedure: a new admin-only capability (`health.read`)
  proposed and ruled, a projection owned by the service's app (`HealthReport.agent_view()`) with a secret-value leak
  test, side effects stated in the description, and a refusal (`database_unavailable`) that tells an agent the database
  is down instead of printing a traceback, at exactly the moment health matters most.

## Authorities (read before designing; do not work from memory)

- `docs/misc/agent-affordance-laws.md` — the seven laws and the design smells. Every step below names the law it serves.
- `tap_ai/specs/spec-tap-ai-v0.md` — `req-tap-ai-registry` (declaration rules), `-plugin-tools` (app-declared tools,
  Q27/Q44), `-caller`, `-read-only`, `-bounds`, `-audit`, `-audit-search`, `-cli` (including `database_unavailable`),
  `-mcp` (one disclosure set), `-acceptance`, and *Out Of Scope*.
- `tap_ai/registry.py` (the call path in its module docstring; `register(tool, app=...)` and `mark_ready()`),
  `tap_ai/errors.py` (the codes), `tap_ai/audit.py`, `tap_ai/bounds.py`.
- The two worked examples above — copy the *structure*, not the content.
- The MCP plugin's spec (`unified-systems-com/mcp-tap`, `specs/spec-mcp-v0.md`): listed tools, the token caller, the
  disclosure set. `/api/mcp/` runs as the token's human; there is no receiver role and no served code.
- The owning app's spec and service module for whatever the affordance exposes.

## The laws, and where each is enforced

| Law | Enforced at |
| --- | --- |
| 0 TAP is the control surface | Step 3: the tool calls the owning service; the registry authorizes; no transport holds logic |
| 1 Preserve truth | Step 5: unknown stays unknown, partial stays partial, no failure mislabelled; Step 6: refuse over a bound, never cut |
| 2 Stay within authority | Step 4: one required capability, read class, side effects stated in the description |
| 3 Prefer proposals to actions | Step 4: build a read tool unless a requirement names the write; a write tool's function claims the requirement that names it (`req-tap-ai-write-tools`) |
| 4 Structure before prose | Step 5: described schemas, enumerated values, stable codes an agent branches on |
| 5 Respect projection boundaries | Step 5: decide what this caller tier may see, prove it with a projection test |
| 6 Leave a trail | Step 7: one audit record per call, sizes and identities only |
| 7 Know when to stop | Step 6: bounds measured, remedies named; Step 11: refusals teach the next call |

## Phase 1 — Design (ends at the owner)

### Step 1: Write the user questions first

Write 3–7 questions, in words, that a person or agent will ask and this affordance must answer — the acceptance-first
rule `req-tap-ai-acceptance` applies to every tool, not only phase 1. Include at least one question **the affordance
cannot answer**, and say where that answer lives: it fixes the boundary before a schema does. Include one question
that tests a way an answer can be wrong without looking wrong (unknown vs observed-empty, partial, over a bound — for
health, "would a restart fix it?", which `liveness` answers `unknown`, never `healthy`).

### Step 2: Decide the shape — prefer no new code

In order, stop at the first that answers every question:

1. **An existing tool already answers it.** `manage.py agent_tools … list` and `describe`. Then the deliverable is a
   `read-the-grid` row or a dialect-help example, not a tool.
2. **A stored Search answers it.** Grid data is reached through Gryphon or a Search (`req-grid-search-canonical-read`);
   the owning plugin ships the Search as data and `grid.search.run` already carries it. Prefer this for any grid question.
3. **A tool declared by the owning core app**, when the data is not grid data (instance health, history, run reports,
   the plugin registry) or the read needs a service no Search can call. It lives in that app — `<app>/agent_tools.py`
   — is named `<owning-area>.<noun>[.<verb>]` (`health.report`, `grid.*`, `cares.run.inspect`, `plugins.list`), is
   registered from that app's `ready()`, and is specified in **that app's** spec (`req-tap-ai-plugin-tools`, Q44a).
4. **A plugin tool** (`req-tap-ai-plugin-tools`, Q27), when the service is a plugin's: the same, from the plugin's own
   `ready()`, named `<plugin_slug>.<tool>`, requiring an **existing core capability** (plugins cannot declare
   capabilities yet). Its spec is in the plugin's repo. The slug rule is specified but not yet enforced; check
   `req-tap-ai-plugin-tools-2`'s status before relying on it.

Before choosing, run the prior-art search AGENTS.md requires for any new capability: name the project, the pattern,
and what fits (MCP tool annotations, Spring Actuator `show-details`, `kubectl … -o json`).

### Step 3: Find the owning service function

Name the one function whose answer the tool returns, with its file:line. It must already gate on the caller where the
data is caller-scoped (`timeline()` checks `grid.read_history` itself) or be a pure producer whose surface owns the
authorization (`run_health()`). The tool calls it as the bound caller — the registry has already set `CallerContext` —
and never uses `acting_as`, raw SQL, `connection.cursor` or direct `Entity.objects`/`Edge.objects` reads
(`req-tap-ai-caller-3`; the source scan in `tap_ai/tests/test_cli.py` covers the module of every registered tool,
wherever it lives). If the function does not exist, or returns the wrong projection, the work is a change to the
**owning app** first, with its own spec requirement. Say whether the service will ever see the agent's caller in a
place it should not (health: a future boundary-crossing probe must bind its own program actor).

### Step 4: Pick the capability and the class

- Prefer an existing capability whose description already covers the read (`tap_auth/tap_auth.capabilities.json`).
  Read the description, not the name: `grid.discover` "reads the registry, not graph data"; `plugins.read` is the
  plugin report.
- If none fits, **propose** a new one: its name, description, risk, which roles hold it
  (`tap_auth/tap_auth.roles.json`; `tap_admin` holds every capability through `*`), and whether the agent reader
  role (`tap_agent_reader`) should, so a person can let an agent use the tool over `/api/mcp/`. The GRIFT submission tools (`grid.grift.submit`, `grid.grift.validate`) need no new role: `tap_grid_writer` holds what an add-only submission asks for, and a person who submits through an agent holds `tap_agent_reader` as well, because the writer role does not carry `ai.delegate`. A new capability is an owner decision; never widen an existing one's meaning silently, and never borrow a
  broader one because it is convenient. Precedents: `grid.read_history` landed with the service that needed it
  (`f3dba453`); `health.read` (admin-only, risk `medium`) landed with `health.report`. A capability needs no migration:
  `sync_auth` (run by boot and by the test harness) hard-syncs the JSON into the tables; on a running session stack,
  run `manage.py sync_auth` once to see it live. Add a `*_CAPABILITY` constant in `tap_auth/capabilities.py` so the
  spelling is checked at import, and the capability to the list in `tap_auth/specs/spec-tap-auth-v0.md`.
- Class is `read`. The registry refuses `write`. If the service has side effects that are not grid state (a cache
  round-trip, a probe file, an outbound request), say so in the tool description **and** the capability description
  (Law 2) and in the proposal.

### Step 5: Schemas, codes, errors and projection

- **Input and output JSON Schemas** with a `description` on every property, recursively — registration refuses one
  missing. `additionalProperties: false`; enumerate every closed vocabulary. Derive enums from the owning module's
  constants rather than retyping them (`health.report`'s `selection` enum is `SELECTION_NAMES`). No silent defaults:
  a choice the service requires (a selection, a mode) is a required input.
- **The description is written for a model**: the question it answers, when to use it, what it does not do, what a
  `complete`/`unknown`-style field means, and its side effects.
- **Machine codes** in the output are the owning service's stable codes, passed through; prose sits beside them.
- **Map every failure** the service can raise to an `ErrorCode` in a table (copy the one in `req-tap-health-agent-tool`
  or `req-tap-ai-history`). For each: the code, the message, and proof the message and details carry only the caller's
  own input, a type slug or a capability name — **never a stored value** and never `str(exc)` of a lower layer. Check
  exception hierarchies: a broad `except LookupError` swallowed `KeyError` once. Anything unmapped is
  `execution_failed` with a generic message. A "bad" answer the service returns normally (an unhealthy instance) is a
  result, not an error.
- **Infrastructure failures before the body runs** (the database down while the CLI resolves the actor or the
  registry authorizes) are already the registry's `database_unavailable`; do not re-map them in the tool.
- **Projection (Law 5).** State what this caller tier is trusted to see and what is withheld. If the owner app
  already has a projection, use it; if a new one is needed, it is a method in the owning app with a projection test
  that fails if a withheld field appears (`HealthReport.agent_view()` runs every string through
  `tap.secret_masker.mask`, and its test plants a registered secret value in every field). Read every producer of the
  data (every registered probe, for health) and say what each can emit. A tool that filters fields itself has put a
  security boundary in the wrong module.

### Step 6: Bounds

Say what a row is for this tool (`ToolResult.rows`, recorded in the call log; there is no row bound, owner ruling
2026-12-07, Q21b) and write its `over_bound_remedy` — the narrower call an agent should make when the result is over
the fixed 16 MiB byte backstop (`tap_ai.bounds.BYTES_PER_RESPONSE_BACKSTOP`, Q21c), or where to go when there is none.
A tool that can return a large set pages by cursor (`cursor` in, `next_cursor` out, a page size the tool chooses;
Q21a): build it on `tap_ai.tools.paging` as `grid.query` and `grid.search.run` do (`position_for` before the service
runs, `page` after), whose page target is derived from the client's limit, not invented (`req-tap-ai-query`). **Invent no number**: no cap, timeout, retry or batch size in code or spec.
Anything numeric goes to the owner with a measurement and what breaks if it is wrong either way
(`req-tap-ai-bounds`). Name what the backstop does not bound (work done before the size is known; for health, the
probe run's time and side effects), as the spec does for Gryphon.

### Step 7: Audit, exposure, and the proposal

- **Audit.** The registry writes one record per call, naming the tool and the app that registered it; the tool adds
  nothing unless a field is needed to read the log, and then only a value from a closed vocabulary the registry
  resolved — the `req-tap-ai-audit-search` rule. Never an input, an output value or a hash of either.
- **Exposure.** The CLI lists every registered tool the caller's capabilities allow. `/api/mcp/` exposes a tool only
  when the install's `tools` setting (read live from the route's run configuration) names it, the token's human holds
  the tool's capability and `ai.delegate`, and the token's scopes cover the capability (`req-tap-ai-plugin-tools`,
  `req-tap-ai-mcp-7`). The capability is also what a client must be granted as a scope, so it must be one a person
  can grant. The tool must finish inside the request: a bearer request's scope ceiling does not follow queued work
  (tap#1804). Say whether the tool is safe to list, and what changes when the caller is remote (for health over
  `/api/mcp/`: the loopback probes compete with the request for the same web workers).
- **Write the proposal**: the questions, the shape and why, the service (file:line), the capability, the schemas, the
  error table, the projection, the bounds, the exposure, the spec home, and a numbered list of decisions only the owner
  can make, each with options and a recommendation. **Stop. Build nothing until the owner rules.**

## Phase 2 — Build

### Step 8: Spec first

- Add a requirement to the **owning app's** spec (`req-tap-health-agent-tool` is in `specs/spec-tap-health-v0.md`; a
  tool still in `tap_ai` has its requirement in `tap_ai/specs/spec-tap-ai-v0.md`): a row in the requirements table, a
  section with *Implementation* (tool, source, input, output, capability, projection, side effects, rows, the failure
  table, audit, exposure) and *Acceptance Criteria*. Cite the rulings that approved it (`owner ruling <date>, Q<n>`).
- Update the prose that enumerates the tools and the surfaces: in `tap_ai`'s spec *Goals* 3, *Build Order*, *Out Of
  Scope* and *Relationship To Other Specs*; in the owning spec, whatever named the affordance as future (health's
  exposure tier 2 and its non-goal). Editing a requirement's text moves its fingerprint, so before you rewrite one,
  `grep -rn "TAP-IMPLEMENTS: <rid>@"`: if code claims it, add a dated note instead of rewriting, and
  `scripts/implements-tag --check` names any claim to re-verify.

### Step 9: The tool

- `<owning_app>/agent_tools.py`: a module docstring naming the source, a `TAP-IMPLEMENTS: req-…@…/… (surface)` claim
  minted with `scripts/implements-tag <rid> surface` and stamped with `--resync` (never hand-typed), the `Tool(...)`
  declaration, and `TOOLS = (...)`.
- Register from the owning app's `AppConfig.ready()`:

  ```python
  from tap_ai import registry as agent_tool_registry
  from <owning_app>.agent_tools import TOOLS

  for tool in TOOLS:
      agent_tool_registry.register(tool, app=self)
  ```

  `app` is required; the registry records `self.label` on the tool. An app ordered before `tap_ai` in
  `INSTALLED_APPS` is queued and lands when `tap_ai`'s `ready()` calls `mark_ready()`, through the same checks, so
  order does not matter (Q44b). A duplicate name is refused naming both apps.
- The body: validate what the schema cannot (a UUID), call the service, map its failures, project its result into
  plain JSON through the owning app's projection (ISO 8601 times; a value of an unconverted type is a server error
  naming the field, never `str()`), and return `ToolResult(output=..., rows=...)`.

### Step 10: Tests

In `<owning_app>/tests/test_<area>_tool.py`, each with `@pytest.mark.spec("<acid>")`:

- **Registered by the owning app**: `registry.get_tool(name).app == "<app label>"`, read class, the capability.
- **Same answer as the service**, for the same caller, through `registry.call` *and* through
  `call_command("agent_tools", "--user-id", …, "call", …)`. When the service's answer is not deterministic (live
  probes), swap in fixed producers for the parity test (`isolated_probe_registry`) and run the real ones once for shape.
- **Hidden and denied without the capability**: absent from `list_tools`, and `capability_denied` naming it on call
  and on `describe`; and which roles hold the capability.
- **Every error path** in the failure table, asserting the code and that a planted stored marker appears in no message
  or detail.
- **Bounds**: with `tap_ai.bounds.BYTES_PER_RESPONSE_BACKSTOP` monkeypatched one byte below the result's encoded
  size, `result_too_large` with `produced`, `limit` and the remedy, and no partial output.
- **One audit record per call**, allowed and refused, with `caplog` on `tap_ai.audit` and the record's `tool`, `app`,
  `outcome` and `error_code`.
- A **projection test** in the owning app if Step 5 added a projection.
- Add the tool name to `test_phase_one_tools_declared_once_and_read_only` in `tap_ai/tests/test_registry.py`.
- A test that reads a spec file must be in `tap/spec_reader_tests.txt`; the full lane's audit fails the PR otherwise.

### Step 11: Agent-facing docs

- `tap_ai/skills/read-the-grid/SKILL.md`: a row in *Step 2 — pick the tool* (the question in words, the tool, its
  input shape, the capability it needs), and any new refusal under *Step 3*. `tap_ai/tests/test_app.py` fails if a
  registered tool is not named there.
- `tap_ai/dialect/tap_ai.dialect_help.json`: a note only where an agent would otherwise try Gryphon for it.
- `architecture.md`: extend the `tap_ai` Subsystems row's tool list, naming the app that registers a tool outside
  `tap_ai`; a new subsystem surface goes through `update-architecture`.
- `CLAUDE.md`'s skills table and AGENTS.md only if a new skill or a new standing rule appears.

## Phase 3 — Ship

### Step 12: PR

Run `open-a-pr`: name the issue, sync what is derived **after the last change**
(`manage.py guards --sync-accounting --sync-evidence`, `scripts/implements-tag --check`, in the container), the targeted
tests and the guard trio per `run-tests`, then `promote-to-main.sh`. The PR body states the questions, the ruling, the
capability and what was verified and how. Then `close-out-pr`: answer every review finding in writing; past three
fix rounds, report each new round and ask.

## Common mistakes

- Logic in the tool: a filter, a join, a second query. It belongs in the owning service.
- A new domain tool added to `tap_ai/tools/` instead of the owning app (Q44).
- Registering without `app=self`, or from somewhere other than the owning app's `ready()`.
- A field-dropping projection written in the tool instead of the owning app, with no test that it holds.
- `except LookupError` or `except Exception` mapped to `not_found`: a broken read reported as absence.
- A message built from `str(exc)` or a stored value.
- A default for a choice the service makes mandatory.
- A cap, timeout or page size chosen in code "for now".
- Borrowing `grid.read` for something that is not graph data.
- Side effects left out of the description because the class is `read`.
- Forgetting that listing on `/api/mcp/` is per install, that the token's scopes must cover the capability, and that
  the tool must not queue work (tap#1804).

## Checklist

- [ ] User questions written, including one it cannot answer and one that tests a wrong-but-plausible answer
- [ ] Shape decided in order: existing tool → stored Search → owning-app tool → plugin tool; prior art named
- [ ] Owning service function named by file:line; no logic in the tool; no `acting_as`, raw SQL or direct ORM reads
- [ ] Capability chosen or proposed for the owner; class `read`; side effects stated
- [ ] Schemas described everywhere, closed vocabularies enumerated, no silent defaults
- [ ] Every failure mapped to an `ErrorCode`; no stored value or `str(exc)` in any refusal
- [ ] Projection stated, owned by the owning app, proven by a test
- [ ] Rows and remedy defined; no number invented
- [ ] Audit adds nothing beyond a closed-vocabulary field
- [ ] Exposure stated: CLI, `/api/mcp/` listing, the capability as a grantable scope, no queued work
- [ ] Proposal with numbered owner decisions — **stop until ruled**
- [ ] Spec requirement + ACIDs in the owning app's spec; enumerating prose updated; claims re-verified
- [ ] Tool in `<owning_app>/agent_tools.py`, registered from that app's `ready()` with `app=self`
- [ ] Tests: registered app, service parity (registry + CLI), hidden/denied, each error, bounds, one record per call, projection
- [ ] `read-the-grid` row; dialect help if relevant; `architecture.md` tool list
- [ ] `open-a-pr` after the last change; `close-out-pr`
