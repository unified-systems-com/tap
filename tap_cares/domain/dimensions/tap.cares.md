# `tap.cares`

## Blurb

Partitions the machinery that *does* the collecting away from the data it collects — the ingestion apparatus, marked so it never reads as part of the estate.

## Purpose

TAP models its own collection machinery on its own grid: a `Collector` is a node, so is each `CollectionJob` it runs, so is the `Schedule` that triggers it and each `ScheduleFire` that schedule produced. That is the right design — a collection run becomes queryable, historied, and connectable to the batch it landed — but it creates the same hazard as the web furniture. A count of nodes on an instance that has collected three repositories should not be dominated by the job records describing the act of collecting them.

`tap.cares` is that partition: the apparatus, distinguished from the observations it produced.

## Goals

- Separate ingestion machinery from ingested data, so neither distorts a count or a view of the other.
- Keep collection auditable as graph data — a job's history, its schedule, its batch — rather than as log lines.
- Make "show me the collection apparatus" a dimension filter rather than a list of four entity types that a fifth would silently fall out of.

## Identity

The key is `tap.cares`, under the `tap.` prefix core's other keys carry (`tap.meta`, `tap.graph`, `tap.time`). It was `tap_cares`, the owning app's label, until the owner ruled it renamed on 2026-12-04 (unified-systems-com/tap#1659), for every CARES model at once so that a query for everything in CARES never spans two keys. An entity's `dimensions` map is keyed by the Dimension node's id, not its name (`req-grid-dimension-reference-1`), so the rename kept the node id `01a1d14c-d80b-725d-8002-eb0d87d7f8e5` and changed only its name. The app label `tap_cares`, the program actor names (`tap_cares.collector` and its siblings) and the logger names did not change.

## Boundaries

- **Not the collected data.** Nodes a collector *lands* carry the source plugin's own dimensions (`github.platform`, and so on), never this one. The apparatus is marked; its output is not.
- **Not the batch.** A GRIFT batch is the grid's own record of a write and belongs to `tap_grid`, not to the collector that produced it.
- **Not scheduling policy.** Whether a schedule *should* fire, and the recurrence rules behind it, are fields and spec behaviour; the dimension only says the node is part of the apparatus.
- **Not a marker of internal-only.** `Collector` also declares `INTERNAL_ONLY`, which is a separate access-shaped decision. Two different questions; do not conflate the partition with the exposure rule.

## Neutrality

**TAP-specific.** Any ingestion system has collectors and jobs, but this dimension exists because TAP puts its own apparatus on its own spine, and its name is literally the owning app's. Not a neutral-substrate candidate.

## Observability

**Always fully observable — declared, never fetched.** Applied from `DEFAULT_DIMENSIONS` at entity creation (`req-grid-dimension-dc`), so it is present the moment a collector, job, schedule or fire exists. It can never be absent because a credential could not see it, which distinguishes it sharply from a collected dimension whose absence is ambiguous.

The gap worth naming is that the values enumerate node *types*, so the vocabulary grows whenever the apparatus does. A new `tap_cares` node type that forgot the stamp would silently join the estate partition — a declaration gap, not an observation one, and now caught: the coverage guard fails on a value no article explains.

## Authoritative Source

- **Source:** `tap_cares/specs/spec-tap-cares-collector.md` and the sibling collection-job, schedule and task-backend specs; the declarations in `tap_cares/models.py`
- **Version:** declarations as of commit `b7b35149`
- **Retrieved:** 2026-08-27

## Prior Art

- `tap_grid/specs/spec-grid-dimension.md` (2026-08-27) — default-dimension application, and the dot-notation nesting convention this key predated and now follows.
- `tap_cares/specs/spec-tap-cares-collector.md` (2026-08-27) — the collector contract and its registry-key discipline.
- `specs/spec-dev-validation.md` (2026-08-27) — the honest-accounting posture this article follows in recording the flat-key inconsistency rather than hiding it.

## Values

Each value names one node type in the apparatus, and together they are the ingestion lifecycle end to end:

- `collector` — a registered collector definition: what can be collected and by which registered class. The apparatus at rest.
- `collection_job` — one execution of a collector: its status, its run mode, what it landed. The apparatus in motion, and the node an operator actually reads when a collection went wrong.
- `schedule` — a recurrence definition pointing at a collector: the intent to collect repeatedly.
- `emitter` — a registered emitter definition: what can send data out of TAP, by which registered class, with which deadline and envelope kind. The collector's mirror; separate from it because its effect lands on someone else's system and cannot be taken back, so each of its configurations is armed by an operator before it may send ([`spec-tap-cares-v0.md`](../../specs/spec-tap-cares-v0.md), Emitters).
- `emission_job` — one run of an emitter: dry run or not and why, each send attempt recorded before it was made, and what the destination answered. Separate from `collection_job` because its outcome is about delivery (`delivered`, `refused`, `partial`, `unknown`), and `unknown` must stay visible: the data may be on the other side.
- `run_configuration` — one named set of settings a collector or an emitter runs with: which regions, which account, which limits. Separate from `collector` because one collector can be run several ways at once, and each way needs its own history, schedule and run record; folding the settings into the collector, or into its credential, is what made two Anchore accounts impossible ([`spec-tap-cares-run-configuration.md`](../../specs/spec-tap-cares-run-configuration.md)).
- `schedule_fire` — one firing of a schedule. Separate from `collection_job` on purpose: a schedule can fire and produce no job (suppressed, already running, failed to start), and collapsing the two would make that failure invisible — the firing would simply not exist rather than existing with nothing behind it.
- `action` — a registered action definition: a unit of work that runs against the grid, by which registered class, with which deadline and envelope kinds. The third schedulable component, separate from the collector and the emitter because it neither gathers from an outside system nor sends to one: it reads what the grid holds and writes the result back ([`spec-tap-cares-action.md`](../../specs/spec-tap-cares-action.md)).
- `action_job` — one run of an action: the code and configuration revision it ran with, on whose authority it was started, and how many changes it announced before making them. Separate from the other two jobs because its effect is neither a landed batch count nor a delivery outcome, and a run that died after an announced change must stay visible as having left something behind.
- `workflow` — a registered workflow definition: a component that starts other components in order and waits for each, by which registered class, with which deadline and envelope kinds. Separate from `action` because it does no work on the grid itself: what it declares is which components it may start, and its run is the parent of theirs ([`spec-tap-cares-workflow.md`](../../specs/spec-tap-cares-workflow.md)).
- `workflow_job` — one run of a workflow: the code and configuration revision it ran with, on whose authority it was started, and how it ended. Separate from the other jobs because its outcome is its steps' outcomes: each step is its own job that names this one as its parent, and this run never reads complete over a step that did not.
- `receiver` — a registered receiver definition: a listening endpoint, with its protocol, path, authenticator and role, which an operator switches on and off. Separate from the three schedulable components because it is started by whoever reaches it, not by a person or a schedule ([`spec-tap-cares-receiver.md`](../../specs/spec-tap-cares-receiver.md)).
- `instance_id_acknowledgement` — an operator's acknowledgement that a vendor instance's install id changed legitimately, such as after a reinstall that kept its name: the id runs of that instance compare against from then on, who acknowledged it and why. One per secret kind and instance name, and its history keeps every acknowledgement. Separate from run configurations because it belongs to the instance, which several configurations may share (owner rulings IR5 and ID6; [`spec-tap-cares-secrets.md`](../../specs/spec-tap-cares-secrets.md)).
- `reception_job` — one request to a receiver that wrote to the grid: the receiver code that handled it, who sent it, the batches it committed or had rejected, and how its handler ended. Separate from the other jobs because most requests write nothing and leave only a log record; a reception job exists only when something landed or was attempted.
