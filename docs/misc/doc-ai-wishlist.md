---
spec: ../../tap_ai/specs/spec-tap-ai-v0.md
audience: [llm, developer]
covers:
  - ../../tap_ai/specs/spec-tap-ai-v0.md
  - ../../specs/spec-ai-integration.md
  - req-ai-readonly-v0
update-triggers:
  - A wish here becomes a tool (move it to Built, with its tool name and PR)
  - The write phase opens (re-check every "needs the write phase" entry)
  - A core service named here changes its entry point, its capability or its status
  - The owner adds, strikes or reorders a wish
assumes:
  - Reader knows the tap_ai registry and its read tools (tap_ai/specs/spec-tap-ai-v0.md)
  - Reader will build any wish through the create-ai-affordance skill, which starts from user questions
provides: |
  The owner's list of features to build into TAP's AI affordance (the tap_ai
  registry, reached through manage.py agent_tools and the MCP route), one entry
  per wish, each naming what the agent would do, the core service it would wrap,
  whether it reads or writes, and the authorization it would run under.
---

# AI Affordance Wishlist

Tools the owner wants agents to have, beyond the phase 1 read tools. This is a wishlist, not a spec: no entry
here is a requirement, and none is scheduled. A wish is built through the
[`create-ai-affordance`](../../tap_ai/skills/create-ai-affordance/SKILL.md) skill, which starts from the user
questions, decides whether a new tool is needed at all, and writes the spec requirement then.

Related:

- [tap#1870](https://github.com/unified-systems-com/tap/issues/1870), the epic of AI affordance candidates
  spotted while building, one roster row each;
- [doc-ai-mcp-affordance-assessment.md](doc-ai-mcp-affordance-assessment.md), the assessment behind the MCP
  route;
- [agent-affordance-laws.md](agent-affordance-laws.md), the laws every programmatic surface should meet.

**Where new wishes go:** add an entry under Wishes below, in the owner's words, with the same four fields. A
candidate someone spots while building goes on tap#1870 first, and moves here when the owner wants it.

## Ground rules every entry carries

- **Phase 1 is read only** (`req-ai-readonly-v0`, `specs/spec-ai-integration.md`). An entry marked *write*
  needs the write phase, which is not open. Agent writes and GRIFT import are phase 2 there. When it opens, a
  write runs through the existing service layer under a named delegated actor, never a parallel mutation API.
- **Every call runs as a named human** through `tap_ai.registry.call`, which checks the tool's declared
  capabilities against the human and, for a bearer route, against the token's scopes. Each call writes one
  `tap_ai.tool_call` audit record.
- **The tool wraps the owning service.** The app that owns the service declares and registers the tool
  (create-ai-affordance). No entry here gets its own query path.

## Wishes

Recorded 2026-12-11, owner's words, in his order.

### W1. "reading status of runs from the CARES emission system"

- **What the agent would do:** answer "how are the emitters doing": list the emission runs that are running or
  recently finished, with each one's status, conclusion and progress, and read one run's report.
- **Core service:** the run report (`req-tap-cares-run-report`) and progress in flight
  (`req-tap-cares-run-progress`), both in `tap_cares/specs/spec-tap-cares-run.md`, over the `EmissionJob`
  nodes. `cares.run.inspect` already reads one run, an emission job included, by its id. What is missing is
  finding the runs without an id first: a list by emitter, status or time.
- **Read or write:** read. Fits phase 1.
- **Authorization:** a read capability over runs (today's `cares.run.inspect` declares `grid.read`). Progress
  is advisory and never the run's record, so the tool says which of the two it is showing.

### W2. "killing a running CARES job"

- **What the agent would do:** ask a running collection, emission or action job to stop, with a reason, and
  report whether the run confirmed it.
- **Core service:** the run cancel and terminate design, `tap_cares/specs/spec-tap-cares-run-cancel.md`.
  `cancel_run` is the cooperative request, acknowledged at checkpoints (`req-tap-cares-cancel-request`,
  Proposed). Terminate is the forced end, only where the worker process holds exactly that run
  (`req-tap-cares-cancel-terminate`, Proposed). `manage.py stop_run` is the blunt tier, built today for
  operators (`req-tap-cares-cancel-stop`).
- **Read or write:** write. **Needs the write phase**, and the cancel design built first.
- **Authorization:** `cares.cancel_runs` for cancel, `cares.terminate_runs` for terminate
  (`req-tap-cares-cancel-capabilities`, Proposed). The request records who asked and why, and that is the
  delegated human's identity, so the run's own record names them beside the `tap_ai.tool_call` record. The
  agent should default to cancel; terminate is for a human to choose.

### W3. "writing batches to the grid"

- **What the agent would do:** submit a GRIFT document, nodes and edges, as one batch, and report the batch's
  outcome and what it wrote.
- **Core service:** the GRIFT importer, `tap_grid/grift/importer.py` (`tap_grid/specs/spec-grid-import-grift.md`,
  and the format in `tap_grid/specs/spec-grift-v0.md`: `req-grift-batch`, `req-grift-validation`). Every write
  lands in a recorded batch, so the grid's history shows the agent's batch like any other.
- **Read or write:** write. **Built 2026-12-29** (core; the MCP plugin lists it in a later release). Specified 2026-12-28 as `grid.grift.submit` and
  `grid.grift.validate` (`req-grid-import-grift-agent-tools`, `tap_grid/specs/spec-grid-import-grift.md`);
  the three scopes a token needs are `grid.import_grift`, `grid.read` and `grid.write`.
- **Authorization:** `grid.import_grift` (`tap_auth/capabilities.py`), held by the delegated human and
  covered by the token's scopes. The batch's actor is the human, with the agent client on the
  `tap_ai.tool_call` record. Deletes and retirements stay out unless granted separately: the importer's cover
  deliberately does not satisfy the delete capability. A person who is not an administrator holds the three
  through the `tap_grid_writer` role, and holds `tap_agent_reader` as well to write through an agent
  (`req-tap-auth-oauth-writer-role`).

### W4. "checking which CARES components are firing, scheduled"

- **What the agent would do:** answer "what runs on its own, and when": list the schedules with their target
  component and configuration, cron, enabled state and `max_active_runs`, each one's last fire, missed slots
  and next fire, and which components are running now.
- **Core service:** the scheduler (`tap_cares/specs/spec-tap-cares-scheduler.md`, `req-tap-cares-v0-scheduler`
  in `spec-tap-cares-v0.md`): its schedule nodes, `ScheduleFire` with `missed_count`, and the schedule table
  and detail the operator pages read (`req-tap-cares-administrivia-schedule-table`,
  `req-tap-cares-administrivia-schedule-detail`). Also the component registries
  (`req-tap-cares-collector-registry` and the emitter and action registries), for what is installed and
  configurable.
- **Read or write:** read. Fits phase 1.
- **Authorization:** `grid.read` over the schedule and component nodes. Pausing or editing a schedule is a
  different wish (a write, `cares.toggle_schedules`, `cares.manage_schedules`) and is not this one.

### W5. "starting CARES component runs with a given configuration"

- **What the agent would do:** start a collector, emitter or action run with a named run configuration, and
  hand back the job id so W1 can follow it.
- **Core service:** `run_collection` (`tap_cares/services/__init__.py`), `run_emission`
  (`tap_cares/services/emission.py`) and `run_action` (`tap_cares/services/action.py`), the same entry points
  the scheduler calls. The configuration is a `RunConfiguration`
  (`tap_cares/specs/spec-tap-cares-run-configuration.md`: `req-tap-cares-runconfig-selection`,
  `req-tap-cares-runconfig-delivery`).
- **Read or write:** write: it creates a job and runs a component that may write to the grid or send data
  out. **Needs the write phase.**
- **Authorization:** `cares.run_collectors`, `cares.run_emitters` or `cares.run_actions` for the component's
  kind (`req-tap-cares-runconfig-capabilities`: the gate on running with a chosen configuration). A
  configuration names its credential, so running one acts with that credential. That spec places the
  credential authority on `cares.configure`, not on the run capability: in v0, an actor holding
  `cares.configure` can bind a component to any loaded credential and, with the matching run capability,
  run against it. A tool that only starts runs should take existing configurations and never declare
  `cares.configure`. The run starts as the delegated human, and the `tap_ai.tool_call` record names the client
  beside them.

## Built

None yet.
