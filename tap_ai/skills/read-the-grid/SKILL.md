---
name: read-the-grid
description: Read a running TAP grid through the supported agent tools — `manage.py agent_tools` inside the stack — instead of `manage.py shell` scripts, raw SQL or `acting_as` to the superuser. Use whenever you need to know what a live grid holds — a query, a stored Search, the schema, how a collector or emitter run went, the loaded plugins, the instance's health — while building or debugging in a session. NOT for database administration (locks, plans, test databases), which stays a developer's job, and NOT for writes (phase 1 is read only).
allowed-tools: Read
metadata:
  tap-audience: both
---

# Read the grid through the agent tools

> **Skill source-of-truth.** Canonical location: `tap_ai/skills/read-the-grid/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_ai/specs/spec-tap-ai-v0.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

The agent tools are the supported way to read a live grid. They run as a named user, through the
same service layer and capability checks as the UI, and every call is logged. They replace the
one-off `manage.py shell` scripts sessions used to write.

**What "read" does and does not promise.** `grid.query` runs on the read-only database role, so the
database refuses a write. `grid.search.run` runs every Search mode, and a `module` Search runs plugin
code that can still write through the default connection (tap#1454): the tool's `read` class says
what it is for, not what the database enforces. No row, rate or time bound applies to the CLI.
`grid.query` and `grid.search.run` return a small answer whole and a large one a page at a time: the
response carries `page` (its `offset` and the whole result's `total`) and `next_cursor`. Call again
with the same inputs plus `"cursor": <next_cursor>` until a page has no `next_cursor`, and never
present one page as the whole answer. Every page re-runs the query. A Search's `max_limit` is a cap,
not a page: a run over it is refused with `result_too_large` (never cut), and the remedy is narrower
inputs or `grid.query` with a `LIMIT`. Narrow what you ask for rather than paging through a huge result.

This skill grants no shell command in `allowed-tools`, so every `scripts/dc exec` below goes
through the host's normal approval. A wildcard over `manage.py agent_tools` would also match
Django's own `--settings` and `--pythonpath` options, which load other code, and a wildcard cannot
exclude them. Do not pass them.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Read the graph through Gryphon** (11): the query and Search tools are Gryphon and the Search service, not a way around them.
- **Name the evidence behind every claim** (12): cite the tool call and the entity ids behind each answer.

## Step 1 — name the actor

Every call names who it runs as. There is no default.

```bash prompts
scripts/dc exec -T web uv run --no-sync python manage.py agent_tools --user-id <id> list
```

- `--user-id` is authoritative. `--email` works only when exactly one user has that address.
- Run as the user whose view you need. A viewer sees what a viewer sees; that is the point.
- The CLI does not refuse the superuser or an admin: whoever can run `manage.py` already owns the
  stack (owner ruling Q120b). Naming one is allowed, but it is a choice — say which user you ran as.
- `list` shows only the tools that user may call.

## Step 2 — pick the tool for the question

| You want to know… | Tool |
| --- | --- |
| What types exist, what fields a type has, which edges connect what | `grid.schema.describe` (no input lists types; `{"type": "<slug>"}` describes one) |
| How to write a Gryphon query (it is not Cypher) | `grid.query.help` — call it before your first query |
| An ad-hoc question about the graph | `grid.query` with `{"query": "...", "params": {...}}` |
| Whether a named, reviewed query already answers it | `grid.search.list` (filter with `text` or `mode`), then `grid.search.describe` |
| The answer a page shows | `grid.search.run` by `name` or `entity_id`, with `inputs` |
| How a collector, emitter, action or receiver run went, and what it minted | `cares.run.inspect` with `{"run_id": ...}`, `{"job_id": ...}`, or `{"run_configuration_id": ..., "count": N}` |
| How a node or edge changed, who changed it, or when | `grid.history.timeline` with `{"subject": "<entity_id>"}`, plus `"fields": [...]` to keep only the versions that changed those fields (needs `grid.read_history`; Gryphon cannot read history) |
| Which plugin versions produced the data | `plugins.list` |
| Whether the instance is healthy, and what is wrong if not (database, cache, migrations, serving, secrets, plugins, grid tables, files) | `health.report` with `{"selection": "readiness"}` (or `all`; `liveness` answers `unknown` by design). Needs `health.read`, which only admins hold. An unhealthy instance is a normal answer: read `status`, `ok` and each probe's `code`. It writes a cache key and a probe file and makes loopback HTTP calls, so do not poll it in a loop |

```bash prompts
scripts/dc exec -T web uv run --no-sync python manage.py agent_tools --user-id <id> \
  call grid.query --input '{"query": "MATCH (b:batch) RETURN b.name AS name ORDER BY name LIMIT 5"}'
```

`describe <tool>` prints a tool's input and output schemas. Use `--input-file` for long input.

**Reading a run.** `cares.run.inspect` returns each run's `status`, `conclusion` and reason, the
configuration revision it pinned (`run_configuration_history_id`, `run_configuration_version`; null
when it pinned none), its sealed `report` exactly as stored (scopes, counts, diagnostics, pointers),
and the nodes the run minted (by their `tap_run_id`). `status = complete` only means the code finished: read `conclusion`.
It does not say which persistent entities a run created, re-observed or retired — that history is
not stored per run, so do not claim it from this tool.

## Step 3 — read the answer, and the refusals

Stdout is exactly one JSON document; logs go to stderr. A refusal is `{"error": {"code": ...}}` with
a non-zero exit. The codes you will meet:

- `query_rejected` — Gryphon refused the query. Its message names the fix (for example, a per-type
  field is `<var>.data.<field>`, and projection-mode `ORDER BY` names a RETURN alias). Fix the query;
  `grid.query.help` has the dialect.
- `cursor_stale` — the grid changed between pages, so the next page could repeat or skip rows. Start
  again without a cursor.
- `result_too_large` — one page is over the 16 MiB byte backstop (a single huge row, or huge warnings every page repeats), or a
  Search's result is over its `max_limit`.
  Nothing is returned, never a partial list. Narrow the query (a tighter `WHERE`, fewer `RETURN`
  columns) or add a `LIMIT`, and say in your answer that you did. Do not retry the same query. For `cares.run.inspect`, ask for fewer runs or
  the `lite` layer; the message names the remedy.
- `ambiguous` — several Searches share the name; call again with one of the `entity_ids` given.
- `not_found` — the Search, type, run, job or run configuration the input names does not exist.
- `capability_denied` — the user you named lacks the capability the error names.
- `invalid_input` — the input fails the tool's schema or the Search's `input_schema`, or a `cursor` was
  altered or sent with inputs other than the call it came from (send them unchanged, or drop the cursor).
- `database_unavailable` — the database could not be reached to resolve the user or authorize the call, so nothing
  ran. The error's `db` field is the `db` health probe's own result (`status`, `code` such as `db.query_failed`).
  Retrying the call will not help until the database is back; say so rather than guessing at an answer.

Every tool listing and description names the `app` that registered the tool (`tap_ai` for most; `tap_health` for
`health.report`; `tap_grid` for the two GRIFT tools below).

## The one write: submitting a GRIFT document

This skill is for reading. The same registry also holds one write tool, named here so nobody reaches for a
`manage.py shell` import instead (`tap_grid/specs/spec-grid-import-grift.md`, `req-grid-import-grift-agent-tools`):

- `grid.grift.validate` with `{"document": {...}, "dangling_edge_mode": "strict"}` runs the import's preflight and
  writes nothing. Its answer says `in_transaction_checks_run: false`: a clean preflight does not prove every batch
  will land. Needs `grid.import_grift` and `grid.read`.
- `grid.grift.submit` with the same input imports the document as the named user, one transaction per batch, and
  says which batches landed. Every call needs `grid.import_grift`, `grid.read` and `grid.write`; a document that
  deletes or retires anything also needs `grid.delete`, one that purges also needs `grid.purge`, and one the caller may not import is refused whole
  before anything is written. Its listing says `"class": "write"`. Validate first, and submit only when the user
  asked for the change.

A Gryphon wrong answer or crash is a defect: run `gryphon-defect-response`.

## What this replaces, for grid reads

- `manage.py shell` scripts calling `execute_gryphon_raw` or the ORM.
- `acting_as(...)` to the superuser or admin to get past the identity model.
- Raw SQL against grid tables.

Database administration — lock views, query plans, index checks, test databases — is out of scope
and stays a developer's job.
