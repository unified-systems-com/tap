---
name: build-action
description: Build a new TAP action — an ActionBase subclass that runs against the grid as a recorded, configurable, schedulable run, reads what the grid holds and writes its result back through the action context. Use when adding a processing step that is neither gathering data from an outside system nor sending data out of TAP — reconciling two sources, recording a decision, building a report from the grid. NOT for bringing data in (that is build-collector) and NOT for a node type an action writes (that is add-model, run first).
allowed-tools: Read Write Edit Glob Grep Bash(scripts/dc exec -T web uv run --no-sync *)
argument-hint: <plugin_slug> <action_key>
metadata:
  tap-audience: development
---

# Build a New TAP Action

> **Skill source-of-truth.** Canonical location: `tap_cares/skills/build-action/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_cares/specs/spec-tap-cares-action.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

This skill pre-approves `Read`, `Write`, `Edit`, `Glob`, `Grep` and in-container runs against this session's own stack in the one pinned form `scripts/dc exec -T web uv run --no-sync …`. It pre-approves nothing else: the two other commands below, minting an id and restarting the web container, are marked `# prompts` and go through the host's normal approval. `allowed-tools` only pre-approves; it never restricts, and it does not change what a session is granted elsewhere.

You are adding a unit of work that runs against the grid. An action is an `ActionBase` subclass with one method, `act(self, ctx)`. Core runs it as a recorded run (an `ActionJob`), gives it its settings from a run configuration and a context to write through, and seals a report of how the run went (`req-tap-cares-action-shape`).

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Edit a live grid through the service layer, in named batches** (10): an action writes GRIFT batches through its context.
- **Read the graph through Gryphon** (11): an action reads with Gryphon and the Search service; the context adds no read API.
- **Treat specs as canon** (13): every rule below cites its requirement; read the requirement before relying on the summary.

## Authoritative sources

- [`tap_cares/specs/spec-tap-cares-action.md`](../../specs/spec-tap-cares-action.md): the action spec. Canon for everything here.
- [`tap_cares/specs/spec-tap-cares-run.md`](../../specs/spec-tap-cares-run.md): the run convention an `ActionJob` follows (states, the sealed report, scopes, the mop-up, the abort clean-up).
- [`tap_cares/specs/spec-tap-cares-run-configuration.md`](../../specs/spec-tap-cares-run-configuration.md): `CONFIG_SCHEMA`, `NOT_CONFIGURABLE`, secrets, overlap, the seed guard.
- [`tap_cares/specs/spec-tap-cares-scheduler.md`](../../specs/spec-tap-cares-scheduler.md): schedules.

## Reference implementation

The sample action in core's in-tree test plugin is the one to copy (`req-tap-cares-action-sample`):

- `tap_plugins/tests/fixtures/validation_sample/tap_plugin/validation_sample/actions/hello.py`: the class;
- `…/validation_sample/models/sample_greeting.py` and `sample_standing_greeting.py`: a run-minted type and a persistent type;
- `…/validation_sample/apps.py`: the registration;
- `tap_plugins/tests/test_sample_action.py`: its tests, where "safe to run again" is shown.

## Step 0: Is it an action?

An action is inward-facing by convention: a processing step whose inputs are on the grid and whose outputs go to the grid or to TAP's own file store (`req-tap-cares-action-shape`, "The convention"). When the work is to gather data the grid does not hold, the first choice is a collector; when a result has to leave TAP, the first choice is an emitter.

| The work is… | Build |
| --- | --- |
| gathering data the grid does not hold from an outside system | a collector (`build-collector`) |
| sending a result out of TAP | an emitter |
| reading the grid, applying logic, writing the result back | an action |

This is a convention for authors and a question for reviewers. Core does not check it and does not refuse an action that does otherwise (`req-tap-cares-action-shape-2`). If your action must make an outbound call, say so in your plugin's own spec, with why the work is not a collector's or an emitter's (`req-tap-cares-action-secrets`, "Named accepted risk").

## Step 1: Confirm the shape with the user

1. **Plugin and key.** The action lives in an existing plugin and is registered as `<scope>:<key>`. One key names one component: a key a collector or an emitter already holds is refused (`req-tap-cares-action-node-4`).
2. **What it reads.** Which node and edge types, through which Gryphon queries or stored Searches.
3. **What it writes.** Which node and edge types, and for each node type whether it is a run's own result or a node that outlives the run (Step 4). Declare new types with `add-model` and `add-edge` first.
4. **Settings.** Does it have any? That decides the configuration choice (Step 2).
5. **Secrets.** Does it need a credential? If so, stop and run [`manage-secret`](../manage-secret/SKILL.md) first.
6. **Deadline.** How long may one run take? There is no core default (`req-tap-cares-action-deadline`).
7. **Overlap.** May two runs of one configuration run together? May two configurations?
8. **Schedule.** Run by hand, or on a schedule, and who creates the schedule (Step 8).

## Step 2: The class — declare every choice

Create `<plugin>/actions/<key>.py`. Registration refuses a class that is missing a declaration, or that makes both halves of a choice, and names each problem. Nothing is inferred from silence (`req-tap-cares-action-class-1`, `-2`).

```python
from datetime import timedelta
from typing import Any, ClassVar

from tap_cares.actions import NO_SECRETS, NO_SELF_TEST, ActionBase


class MyAction(ActionBase):
    ACTION_VERSION: ClassVar[int] = 1                  # 1 or more; raise it when the logic changes
    DEADLINE: ClassVar[timedelta] = timedelta(minutes=5)   # yours to choose; core sets no default

    # Run configuration: exactly one of the two.
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {...}    # a JSON Schema for the settings
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    # RUN_CONFIGURATION = NOT_CONFIGURABLE             # from tap_cares; an action with no setting

    # Secrets: exactly one of the two; see "The secrets choice" below for the two declarations.

    # Self-test: exactly one of the two.
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    # @classmethod
    # def self_test(cls, config): ...                  # an envelope-only liveness check

    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def act(self, ctx: Any) -> None: ...
```

- **The configuration choice** (`req-tap-cares-runconfig-schema`). With `CONFIG_SCHEMA`, an operator or a boot profile entry creates the action's configurations and no plugin bundle may seed one. With `NOT_CONFIGURABLE`, the plugin's bundle seeds exactly one `not_configurable` configuration, whose `CONFIGURES` edge names the action by natural key, `{"entity_type": "action", "key": {"action_registry": "<scope:key>"}}`, never by entity id (`req-tap-cares-runconfig-seed-guard-2`, `req-tap-cares-action-node-3`).
- **The secrets choice** (`req-tap-cares-action-class`). Either the class attribute `SECRETS`, set to the constant `NO_SECRETS`, or the mapping `SECRET_KINDS`, from each envelope kind to its data schema as `"<package>:schemas/<kind>.schema.json"`. Declaring both is refused (`req-tap-cares-action-class-2`). The sample's class body shows the first form; Step 5 covers the second.
- **The self-test choice** (`req-tap-cares-action-class`). A self-test is the envelope-only liveness check; one that reports the action not runnable closes the run `failed` / `not_ready` and `act` is not called (`req-tap-cares-action-execution-3`). An action with nothing to check says `NO_SELF_TEST`. A `--self-test-only` run is refused for it (`req-tap-cares-action-entry`).
- **`self.config`** is a frozen `ActionConfig`: the action, job and configuration ids, the revision read, `settings`, `secret_ref` and `secret_data` (`req-tap-cares-action-class-4`). `run_action` takes no settings argument: a run's settings are its configuration's.
- **Overlap** (`req-tap-cares-runconfig-concurrency`). A start at a declared limit leaves one closed job marked `overlap_refused` and no task (`req-tap-cares-action-entry-4`); a schedule's fire there is recorded `skipped` and not caught up (`req-tap-cares-action-schedule-2`). Overlap serializes an action only against itself: it does not protect a decision from another component's write (Step 4).
- **Deadline** (`req-tap-cares-action-deadline`). `deadline_at` is the task's start plus `DEADLINE`; time waiting in the queue does not count (`-deadline-5`). The mop-up closes a run past it `abandoned` / `deadline_exceeded`. Core cannot stop the thread of an abandoned run: see Step 6.

## Step 3: Register it

In the plugin's `ready()`, after `super().ready()`:

```python
from tap_cares.registry import register_action

register_action("<key>", MyAction, scope="<plugin_slug>", name="<Display name>", description="<what it does>")
```

`register_action` writes no grid node (`req-tap-cares-action-node-1`). Boot materializes the `Action` node with `reconcile_action_nodes()`; an `Action` cannot be created or edited through the CRUD API (`req-tap-cares-action-node-3`).

## Step 4: `act` — declare scopes, read, write through the context

```python
def act(self, ctx):
    scope = Scope("<kind>", "<key>")            # from tap_cares.run_report
    ctx.report.declare_scopes([scope])          # or ctx.report.declare_no_scopes()
    previous = ctx.previous_run()               # the series' last complete run, or None
    ...                                         # read the grid; work out what should exist
    ctx.submit_grift(document)                  # write the difference
    ctx.report.scope_done(scope, "complete")
```

**Scopes are declared.** A run that returns without `declare_scopes(...)` or `declare_no_scopes()` concludes `failed` / `scopes_undeclared` (`req-tap-cares-action-execution-5`).

**Reads.** Gryphon and the Search service, as the action actor. The context has no read API (`req-tap-cares-action-context`).

**The context's members** (`req-tap-cares-action-context`):

| Member | Use |
| --- | --- |
| `ctx.report` | scopes, diagnostics, counts, summary |
| `ctx.submit_grift(document)` | import one GRIFT batch; stamps `tap_run_id` on nodes of `RunMinted` types; aborts on a rejected batch by default (`-context-2`) |
| `ctx.files.create` / `.update` / `.hold` | the file store's gateway bound to this run; only `hold` writes a grid batch (`-context-6`) |
| `ctx.record_effect(kind, reference="")` | announce a mutation made by any other means, before making it |
| `ctx.previous_run()` | the previous complete `ActionJob` of this configuration and credential, or `None` (`req-tap-cares-action-series`) |
| `ctx.job_entity_id`, `ctx.batch_id` | the job and its lifecycle batch, for calls into other core services |

**Announce first** (`req-tap-cares-action-context-4`, `-5`, `-8`). `ctx.submit_grift`, each `ctx.files` call and `ctx.record_effect` announce the effect on the job before the mutation is made: `effects_recorded` rises by one and one entry `{"operation", "reference", "recorded_at", "via"}` is appended to the job's `effects`, committed first. So:

- go through the context for every mutation, and call `ctx.record_effect` before any mutation the context has no method for (a service-layer verb, an outbound request);
- do not make these calls inside a database transaction your action opened, whether by `transaction.atomic()` or by turning autocommit off: they raise `EffectInsideTransaction` before anything is counted or written (`-context-7`). Make the call outside the transaction;
- on a run closed from outside they raise `RunNotRunning` and change nothing (`-context-5`). Do not make the mutation then;
- a write that bypasses the context is not counted, not listed and not refused after an abandon (`req-tap-cares-action-context`, "A write that bypasses the context").

**What an action writes** (`req-tap-cares-action-writes`):

- **An entity's name is a bounded column; a setting usually is not.** Never copy a setting or any other unbounded value into a node's name as it is: a value longer than `Entity.name` holds is refused by the database and the whole batch with it, so a configuration that validated would fail on every run. Keep the whole value in a field of its own and derive the name from it, cut to the column with `clamp_to_fields`, in `get_name()`; send that same derived name in the GRIFT envelope, which the import checks against it. The sample does this (`display_name`).
- **A run's own result** (a report, a decision, an evaluation) is a node of a type that inherits `tap_cares.runs.RunMinted` and lists `tap_run_id` in its `NATURAL_KEY` (`req-tap-cares-run-id`). The mixin supplies the field and its schema entry, so the type declares no run field of its own. Leave `tap_run_id` out of the node; `ctx.submit_grift` stamps the job's id. A node naming anything else is refused with its whole document (`-writes-1`). Results are found by `tap_run_id`; there are no edges from the job to them.
- **A persistent node or edge** outlives the run and never carries `tap_run_id`. Its natural key makes a repeated write an update (`-writes-2`). Mark what your action maintains with its configuration's entity id, a plain indexed field on your own types, and remove only rows carrying your own: two configurations are two series (`req-tap-cares-action-sample-5`).
- **Removals** are named: a GRIFT `deletes` section or a delete verb. Core retires nothing because a run did not mention it (`-writes-3`).
- **A decision made from what was read carries the version read.** An update or removal that depends on what you read carries `entity_expected_version` for that row; a conflict rejects the batch whole (`-writes-5`). Then read again and decide again, or let the run fail: the next run repairs it.
- **A first write cannot be made conditional on the row being absent.** `entity_expected_version` names the version of a row that exists; GRIFT has no "must not exist". A node named by a natural-key `ref` is found or created: if another writer created it since you read, your import updates that row. Overlap rules keep two runs of your own configuration apart, not another writer. Where overwriting would be wrong, read the row back after the write and decide again. The sample has this limitation and says so (`req-tap-cares-action-sample`, "As built").
- **Each batch commits when submitted** (`-writes-4`). Results that must appear together go in one batch.
- **Safe to run again.** Read the current state, work out what should exist, write the difference. Running twice over an unchanged grid leaves it as one run would, apart from run records and run-minted results.
- **A value another component also writes**: the later writer wins. Record your decision as data of your own and leave each source's observation in place.

**The series** (`req-tap-cares-action-series`). `ctx.previous_run()` is the same configuration's last run with `status = complete` and `conclusion = complete` since the configuration's `secret_ref` last changed. Core carries nothing else between runs: read a cursor or a period boundary from what that run wrote (its report, or its minted nodes, whose `tap_run_id` is its run id).

**Failure.** An exception in `act` closes the job `failed` with redacted text; core does not retry (`req-tap-cares-action-execution-4`, `-6`). A retry is a new run.

## Step 5: Secrets and masking

Only if Step 1 said the action needs a credential, and only after `manage-secret`.

- Declare `SECRET_KINDS`; a configuration naming an envelope of an undeclared kind is refused at save (`req-tap-cares-action-secrets-1`). With `NO_SECRETS`, a configuration naming a `secret_ref` is refused and runs receive `secret_ref = ""` and `secret_data = {}` (`req-tap-cares-action-class-3`).
- The envelope holds the credential and only what decides where it is sent; every other setting is in the configuration (`req-tap-cares-action-secrets`).
- Core masks every leaf of the run's envelope, hosts included, in the stored self-test result, the declared scopes, the effect log line, the stored `effects` and the sealed report (`req-tap-cares-action-secrets-2`).
- Core does **not** inspect what you put in a GRIFT document, a service-layer write, a file or an outbound request. Keeping secrets out of those is your obligation (`req-tap-cares-action-secrets-2`).
- In tests a planted value is `_LEAK_CANARY = "canary-<hex>-must-not-escape"`.

## Step 6: `on_abort` — optional clean-up

Override `on_abort(self, run)` only if a run can leave something behind that only your code understands (`req-tap-cares-action-deadline`, `req-tap-cares-run-abort-cleanup`).

- It runs only for a run closed from outside that announced at least one effect (`effects_recorded > 0`), at most once, never retried once started (`req-tap-cares-action-deadline-4`).
- `run` is the persisted `ActionJob`. Read what the run announced from `run.effects`. A job upgraded from model version 1 may have a positive `effects_recorded` and an empty list: tolerate that.
- It is called on a new instance: `self.config` holds the settings of the revision the run pinned and the credential currently stored at the `secret_ref` the run recorded. It is refused, never called, if the configuration's current revision or `secret_ref` differs from the run's, or if the class's code changed (`req-tap-cares-action-deadline-6`).
- It must be idempotent, and safe when the run's thread is still alive: a deadline abandon closes a run core cannot stop.
- What the abandon does not stop: a file operation or a `ctx.record_effect` mutation whose announcement committed before the abandon (`req-tap-cares-action-deadline`, "What the abandon does not stop"). A GRIFT batch is stopped.

## Step 7: Configuration and the first run

A configurable action needs a configuration before it can run. An operator creates one in the generic configuration editor (`req-tap-cares-action-surfaces-2`), or a boot profile brings one up through its `configurations` section, each entry with an `entity_id` minted once:

```bash
scripts/uuid7   # prompts
```

Restart the stack's web container so the worker loads the new code, then run the action as a named operator who holds `cares.run_actions` (`req-tap-cares-action-surfaces-1`):

```bash
scripts/dc restart web   # prompts
scripts/dc exec -T web uv run --no-sync python manage.py run_action <scope:key> --configuration <entity id> --as <username>
```

The command prints the job's id, status and conclusion. `--configuration` may be left out when the action has exactly one. `--self-test-only` runs only the self-test. Read the run back through the agent tools (`read-the-grid`), which return its status, conclusion, pinned configuration revision, sealed report and minted nodes:

```bash
scripts/dc exec -T web uv run --no-sync python manage.py agent_tools --user-id <id> call cares.run.inspect --input '{"job_id": "<job id>"}'
```

Run it a second time. The second pass is part of the done-test: persistent nodes unchanged, one more run-minted result, and `ctx.previous_run()` naming the first run.

## Step 8: Scheduling

A `Schedule` targets the action's run configuration, exactly as it targets a collector's (`req-tap-cares-action-schedule`).

- An operator holding `cares.manage_schedules` creates it; `cares.toggle_schedules` enables or disables it (`req-tap-cares-action-capabilities-2`). The scheduler starts the run and is its requester.
- The operator's surface is three management commands, each run as a named operator (`req-tap-cares-scheduler-command`):

```bash
scripts/dc exec -T web uv run --no-sync python manage.py create_schedule <run configuration entity id> --name <name> --cron "<expression>" --as <username>
scripts/dc exec -T web uv run --no-sync python manage.py disable_schedule <schedule entity id> --as <username>
scripts/dc exec -T web uv run --no-sync python manage.py enable_schedule <schedule entity id> --as <username>
```

- A configurable action's schedule is an operator's: no bundle may seed or schedule a configurable component's configuration (`req-tap-cares-runconfig-seed-guard-2`). The sample's schedule is created by an operator (`req-tap-cares-action-sample`).
- A bundle may seed a schedule for a seeded (`not_configurable`) action configuration (`req-tap-cares-action-schedule-3`). Installing and booting the plugin then starts the action with no further operator step: say so in the plugin's spec.

## Step 9: Prove it in the test suite

Tests carry `@pytest.mark.spec("<criterion id>")`. Cover, with the sample's tests as the model:

```bash
scripts/dc exec -T web uv run --no-sync pytest -q -n0 -p no:cacheprovider <plugin>/tests/test_<key>_action.py
```

- a run completes, mints its result stamped with the job's id, and a second run names the first as its previous run;
- a run made to fail after its first batch leaves that batch visible, and the next run converges;
- a version-conditional write against a row another writer changed is rejected whole;
- two configurations do not touch each other's persistent nodes;
- if it names a secret: no envelope value in the job, the report, the effects or the log.

## What an action must not assume

- **That core confines it.** Core has no check that refuses an action for an outbound call, naming a secret, or writing a type its actor may write (`req-tap-cares-action-shape-2`). The convention is yours to keep and a reviewer's to ask about.
- **That it runs as whoever started it.** Every action runs as the shared `tap_cares.action` program actor, whose grant is global and interim (`req-tap-cares-action-execution-1`, `req-tap-cares-action-capabilities`). `requested_by` records the requester; no write is attributed to them.
- **That it can change control records.** The action actor cannot create or change a `Schedule`, a `RunConfiguration`, or an arming field; such a batch is refused whole (`req-tap-cares-action-capabilities-4`). It does not hold `grid.reconcile`.
- **That it will be retried, or that it runs once.** No automatic retry; a retry is a new run, and a run can die half-way. Write so the next run repairs it.
- **That state carries between runs.** Nothing does but `ctx.previous_run()` and what earlier runs wrote to the grid.
- **That an abandon stops its thread.** It does not (`req-tap-cares-action-deadline`).
- **That it can be cancelled.** `ctx.check_cancel()` and `ctx.cancel_event` do not exist until cancellation is built (`req-tap-cares-action-context`).
- **That `ctx.submit_grift_batches` works.** Until it is built the call refuses for an action (`req-tap-cares-action-context`).
- **That a run's effects are private.** `effects` and the report are stored on the job; put no secret in a `kind`, a `reference` or a summary beyond what core masks.

## AI affordances (before the PR)

Ask two questions about what you just built (owner ruling 2026-12-07; roster
[tap#1870](https://github.com/unified-systems-com/tap/issues/1870)):

- **Use and operate (priority a):** what would an agent need to read to help someone use this, or to run the
  product built on it?
- **Manage and diagnose (priority b):** what would an agent need to read to manage this on a running instance, or
  to tell why it failed?

Development on TAP from within TAP is a distant priority c: note it only when it is obvious. List each candidate
in the PR body: the question, the data it needs, the owning app or plugin, the capability, the priority. "None" is
a fine answer, and it goes in the PR body only. Then draft the same rows for the owner's roster and post them only
on the user's yes: tap#1870 for work on TAP and unified-systems-com plugins, or wherever another owner tracks such
things (ask; never post another organisation's design to ours). Do not build one unasked:
[`create-ai-affordance`](../../../tap_ai/skills/create-ai-affordance/SKILL.md) is the build path, and it starts
from written user questions.

## Checklist

- [ ] Step 0 answered: the work is an action's, or the plugin spec says why it makes an outbound call.
- [ ] `ACTION_VERSION`, `DEADLINE`, the configuration choice, the secrets choice, the self-test choice and both overlap booleans are declared in the class body.
- [ ] Registered with `register_action` in `ready()`, under a key no other component holds.
- [ ] `act` declares its scopes (or declares none) and completes them.
- [ ] Every mutation goes through `ctx.submit_grift`, `ctx.files` or follows a `ctx.record_effect`; none is inside a transaction the action opened.
- [ ] Run-minted types inherit `RunMinted` and key on `tap_run_id`; persistent types do not carry it and are marked with the configuration's id.
- [ ] A write decided from read state carries `entity_expected_version`.
- [ ] A second run over an unchanged grid changes no persistent node.
- [ ] If it names a secret: `manage-secret` was run; nothing of the envelope is written by the action's own documents, files or requests.
- [ ] If it overrides `on_abort`: idempotent, tolerates an empty `run.effects`, safe beside a live thread.
- [ ] A not-configurable action's bundle seeds exactly one `not_configurable` configuration by natural key; a configurable action's bundle seeds none.
- [ ] Tests marked with their criteria; the plugin's spec states the action, its types and any outbound call.
- [ ] AI affordance candidates listed in the PR body ("none" if there are none); candidate rows posted to the owner's roster only on the user's yes.

## What this skill does not do

It does not create node or edge types (`add-model`, `add-edge`), wire a secret (`manage-secret`), commit, push or open a PR (`open-a-pr`). It does not create a schedule on a real install: that is an operator's act.
