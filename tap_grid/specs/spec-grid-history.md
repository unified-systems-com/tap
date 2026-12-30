# Grid History Specification

## Philosophy

Grid history records how TAP's stored graph state changed over time. It exists to support auditability, debugging, bounded historical queries, and eventual time-travel traversal of the grid. History is a distinct capability from FLIP and perspective: history answers how TAP changed, not who currently owns a field and not how different observers see the world.

## Goals

|    |              |                                                                                   |
| :---: | ---       | ---                                                                               |
| 1. | Durable      | Changes to history-enabled nodes and edges are stored in a durable timeline        |
| 2. | Composable   | History queries can be scoped by time window and "latest before" semantics         |
| 3. | Independent  | History operates independently of FLIP and perspective configuration               |
| 4. | Time-Aware   | History distinguishes TAP record time from source observation time                 |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-history-backend | [History Backend and Independence](#history-backend-and-independence) | Proposed | Initial backend may use `django-simple-history`, but the capability is specified independently of the backend |
| req-grid-history-query | [Composable History Queries](#composable-history-queries) | Implemented | Time bounds and filters as keyword arguments of `timeline()` and `timelines()`: `as_of` and `recorded_after` on transaction time, `event_window` on event time, `actors` and `batch_ids`; a subject not yet created or retired at `as_of` answered with `present` false; no second read path |
| req-grid-history-timeline | [One Subject's Timeline](#one-subjects-timeline) | Implemented | `timeline()`: one node's or edge's versions in write order, each with its time, actor, batch, event time, values and changed fields; explicit failure states; the call module Searches make and a later Gryphon construct would wrap |
| req-grid-history-timelines | [Many Subjects' Timelines](#many-subjects-timelines) | Implemented | `timelines()`: the timelines of many nodes and edges in one statement per history table, each the same as `timeline()` returns; authorization checked once; a missing or untracked subject is reported, not raised; no split and no cap |
| req-grid-history-as-of | [What Existed At An Instant](#what-existed-at-an-instant) | Implemented | `edges_as_of()` and `nodes_as_of()`: the edges of given types attached to given nodes, and the nodes of a given type, that existed at an instant, each with its values then; a row retired since is listed and one created since is not; each listed row is the answer `timelines(as_of=)` gives for it; the cut is made by the database on history's own time |
| req-grid-history-time | [History Time Semantics](#history-time-semantics) | Proposed | `recorded_at` is system-owned; `observed_at` is source/world time where available |
| req-grid-history-event-time | [History Rows Carry The Event Time](#history-rows-carry-the-event-time) | In Development | Every history row records the event time its version had (`event_start`, `event_end`, `event_precision`), set when the row is written; history-only, indexed for window search |
| req-grid-history-version | [Revision Metadata](#revision-metadata) | Implemented | Canonical entities carry a simple revision counter for lifecycle/debug metadata |
| req-grid-history-scope | [History Scope Configuration](#history-scope-configuration) | Proposed | History enablement and retention depth remain configurable per model/edge type |
| req-grid-history-reobservation | [Re-Observation Is Not A Change](#re-observation-is-not-a-change) | In Development | A write that changes nothing and asserts nothing new creates no history row and no new version |
| req-grid-history-optout | [Per-Model History Opt-Out](#per-model-history-opt-out) | Implemented | A node type declares `TRACK_HISTORY = False` to get no history table; default on; every consumer degrades explicitly; recorded on `EntityType.track_history`, checked for agreement, listed by the validator |
| req-grid-history-fields | [Every Field Reaches History](#every-field-reaches-history) | Implemented | A model field whose name the history model defines itself is silently never recorded; a boot check and the plugin validator refuse it, from the built classes |

## Explanation

History is TAP's transaction-time memory. A history record exists because TAP stored a change, not because an external source observed something. That distinction matters because TAP will often ingest observations that happened earlier than they were recorded. In v1, the history capability should optimize for clear system behavior and queryability rather than full temporal-world reconstruction.

The target experience is a user-visible "dial" that can scope the grid to a time-bounded historical slice. The first implementation does not need to deliver full time-travel traversal, but it must not block it. The practical implication is that history must be query-oriented from the start, especially around `as_of`, `between`, and `latest_before` retrieval patterns.

### History Backend and Independence
----
RID: `req-grid-history-backend`

Status: `Proposed`

History is a standalone capability that may initially be backed by `django-simple-history`, but TAP must specify the behavior in grid terms rather than plugin terms. Models and edges may opt into history independently of FLIP and perspective.

#### Status Details
The current codebase already sketches this direction in `tap_flip` using `django-simple-history`. This requirement formalizes the expectation that the backend remains replaceable and that higher-level code should interact through TAP history services/adapters rather than direct plugin coupling.

#### Implementation
The initial implementation should:

1. Allow history to be enabled per model and per edge-capable type.
2. Record create, update, and delete snapshots for history-enabled objects.
3. Capture system transaction time for every history entry.
4. Capture actor information where available.
5. Expose history through a TAP service layer that can later swap storage backends.

History must not depend on FLIP data structures and must not require perspective records to exist. Perspective and FLIP may reference history behavior, but history remains independently configurable and queryable.

#### Development
The temptation to fold FLIP into history should be resisted. FLIP's job is to explain current field provenance cheaply. History's job is to provide a durable change timeline. Joining them too early would force identical retention and enablement behavior across capabilities that want different policies.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-backend-1 | Model-Level Enablement | Proposed | TAP supports enabling or disabling history per model or edge type without requiring FLIP or perspective on the same object type. | |
| req-grid-history-backend-2 | Service-Layer Access | Proposed | Application code retrieves history through TAP adapters/services rather than assuming a specific backend API. | |
| req-grid-history-backend-3 | Durable Change Events | Proposed | History-enabled objects record durable create, update, and delete timeline entries. | |

#### Future
Future work may replace the initial backend with a graph-native or append-only temporal model if query shape, performance, or retention policy needs outgrow the current approach.

### Composable History Queries
----
RID: `req-grid-history-query`

Status: `Implemented`

A history read bounded in time: the versions of a node or edge as the grid had recorded them at an instant, or in a window, optionally narrowed to the versions whose event time falls in a window of its own, or that a given actor or batch wrote. It is how a dated report states the grid at its generation time, so that nothing written after that instant changes it. That covers every subject whose history the grid keeps: a purge, a development-only verb, removes a subject and its answer with it (`req-grid-history-timeline` rule 4, `req-grid-history-timelines` rule 9). The bounds are options of the two reads that already exist, `timeline()` (`req-grid-history-timeline`) and `timelines()` (`req-grid-history-timelines`). They are not a second read path.

#### Status Details

Approved by the maintainer on 2026-12-17 (Q223b, Issue# 2036 - tap): "i also approve writing the give me the record as of time T pass now ... this is a great use case, let's put the grid to work." The shape was ruled the same day: "and include a plural version of it so both timeline and timelines continue working - i presume this will be an argument to those functions vs a net-new set of functions." So the bounds are keyword arguments of `timeline()` and `timelines()`, and the three stubs `HistoryService.between`, `latest_before` and `as_of`, which raised `NotImplementedError` and had no caller, are retired (rule 11). The scope was widened the same day to the rest of this requirement's list: "i'm inclined to include the other time functions in the build - i think they were range functions with an earliest event, latest event, and maybe an all events version. if that's the case it may be worthwhile knocking them all out now while it's in a dedicated context window." The earliest and latest versions in a range are the first and last entries of the bounded timeline (`Timeline.first`, `Timeline.last`), and all of them are its entries. Which clock is the cut was framed the same day: "if we considered 'report as of now' to be grid-time, then we wouldn't care about back-dated issues, because they could be backdated to an event time, but not to the grid-time."

Motivated by a plugin's dated report, which states the grid at its generation time. Without a core read it cut by hand, leaving out each entity whose `created_at` or `updated_at` is after that time, and read history one subject at a time. A hand cut on the current row can only treat a row rewritten after the instant as absent, not as the version it was, so a later rewrite still changed an earlier report.

Built in `tap_grid/history.py` (the bounds on `timeline()` and `timelines()`, applied in the shared builder `_build_timeline`; `Timeline.present`, `Timelines.absent`), with its tests in `tap_grid/tests/test_history_as_of.py`. Measured on one session stack when built (Issue# 2036 - tap): 20,000 nodes with three versions each, filtered on one field, read by `timelines()` in 2 statements, in 5.5 to 6.9 seconds unbounded and 5.5 to 5.8 seconds with `as_of` across two runs of each, so the bound costs nothing measurable; read one by one with `as_of`, 1,000 of them took 3.3 to 3.8 seconds and 2,000 statements.

#### Implementation

**The call.** Five keyword arguments, each `None` by default, on `timeline(subject, *, fields=None, as_of=None, recorded_after=None, event_window=None, actors=None, batch_ids=None)`, on `timelines(subjects, *, ...)` with the same names, and on `HistoryService(instance).timeline(...)`, which delegates.

| Argument | Clock | Keeps an entry when |
| --- | --- | --- |
| `as_of` | Grid time (transaction time) | its `recorded_at` (the history row's `history_date`) is at or before `as_of`. |
| `recorded_after` | Grid time (transaction time) | its `recorded_at` is after `recorded_after`. With `as_of`, the window is `(recorded_after, as_of]`. |
| `event_window` | Event time | its event time may fall in the half-open window `[start, end)`, given as the pair `(start, end)`, by the overlap test the grid publishes (`tap_grid.event_time.overlaps`, `req-grid-entity-event-time` rules 6 and 19). |
| `actors` | (none) | its `actor` is one of the given user primary keys. `None` in the collection keeps an entry recorded with no user. |
| `batch_ids` | (none) | its `batch_id` is one of the given batch ids. `None` in the collection keeps an entry recorded with no batch. |

Grid time, which this spec also calls transaction time, is when the grid recorded a version: TAP sets it as it writes the history row and takes it from no caller (`req-grid-history-time` rule 1). It is the primary bound and the cut, and it is what makes a bounded read reproducible: once the writes in flight at `T` have committed, a read as of `T` repeated later gives the same versions, because no write after `T` can record a version at or before `T` (`req-grid-history-version` rule 6; Development says why the commit matters). A record's event time can be backdated, since it is what the source says; its grid time cannot. Event time is a secondary filter for questions about the world, such as what was in force or what happened in a window, and never the cut.

`as_of` alone is the latest version recorded at or before an instant, what this requirement first named `latest_before` and `as_of`. `recorded_after` with `as_of` is the window this requirement first named `between`. The other filters this requirement first listed are already the call's: the subject names the entity, its type names the model type, and `actors` and `batch_ids` name the actor and the batch.

| Added field | Meaning |
| --- | --- |
| `Timeline.present` | Whether the subject existed at `as_of`, or at the read when `as_of` is not given: a history row recorded at or before it exists, and the last such row in `history_id` order is not a retirement. |
| `Timelines.absent` | Derived: the entity ids in `timelines` whose `Timeline.present` is false, in the order given. |
| `Timeline.first`, `Timeline.last` | Derived: the first and the last of `entries`, or `None` when there are none. They read `entries` and nothing else. |

**Rules.**

1. Selection is by grid time and order is by append order. An entry is kept when its `recorded_at` passes the grid-time bounds; the kept entries stay in `history_id` order (`req-grid-history-time` rule 3, `req-grid-history-version` rule 5). `recorded_at` never orders entries and never breaks a tie.
2. A bounded timeline's entries are exactly the entries of the unbounded timeline for the same subject, fields and database state that pass every bound given. The bounds drop entries and change nothing in the entries they keep: `version`, `values`, `changed` and `change` are what the unbounded timeline holds, so `changed` is still against the previous version in `history_id` order, kept or not.
3. The bounds compose. `fields` (`req-grid-history-timeline` rule 2), each bound and each filter are applied to the same unbounded entries and an entry is kept only when it passes all of them. The event-time bound narrows what the grid-time bounds keep and never replaces them: a version recorded after `as_of` is left out whatever its event time. A record backdated in event time, with an event time before `as_of` and recorded after it, is therefore absent as of `as_of`: it can be backdated in event time, not in grid time.
4. The version in force at `as_of` is `Timeline.last` of `timeline(subject, as_of=T)` when no other bound and no `fields` is given. With `fields`, the last entry holds the named fields as they were at `as_of`, because every version that changed one of them is kept (`req-grid-history-timeline` rule 2). That holds while a subject's `recorded_at` does not go down in `history_id` order, which `req-grid-history-version` rule 6 requires (no backdating, the row lock taken before the history insert; its guards `-8` and `-9` are not yet complete). Where it did go down, `changed` is still taken against the previous version in `history_id` order (rule 2), and a caller needing the version in force reads without `fields`. With `recorded_after`, `event_window`, `actors` or `batch_ids`, the last entry is not necessarily the version in force, and the caller reads `present` and an `as_of`-only read for it.
5. A subject not yet created at `as_of` has an entity row today, so it is answered: it is in `Timelines.timelines` with no entries and `present` false, and `timeline()` returns that timeline and does not raise. A subject retired at or before `as_of` has its entries up to and including its retirement and `present` false. A subject retired after `as_of` has `present` true, and its retirement entry is left out. Nodes and edges are answered alike: an edge's existence at `as_of` is its own history's, read from the `Edge` history table. Whether its endpoints existed at `as_of` is a question about the endpoints, which a caller asks of them in the same call.
6. `present` is decided by `as_of` alone, in grid time. `recorded_after`, `event_window`, `actors`, `batch_ids` and `fields` do not change it.
7. The counts are not bounded. `recorded_versions`, `expected_versions` and `complete` describe the subject's whole history, read in the same statement (`req-grid-history-timeline` rule 11), so `complete` keeps saying whether the history is intact. A bounded read issues the same statements as the unbounded one: one per history table, plus the spine statement for subjects passed as ids (`req-grid-history-timelines` rule 7). The rows recorded after `as_of` are read and left out in the shared builder, never by a second statement.
8. A bad bound is a problem with the call and raises `ValueError` before any read: a value that is not a `datetime`, a `datetime` with no time zone, a `recorded_after` that is not before `as_of`, an `event_window` that is not a pair of zoned `datetime` values whose end is after its start, and an `actors` or `batch_ids` that is a single value (text or a number) rather than a collection, or a value that is not a collection at all. An empty collection is not an error: it keeps no entry. A zoned bound is converted to UTC before it is compared or applied, so two bounds compare as instants even across a daylight-saving rollback, where two values sharing a time zone compare by wall time.
9. Authorization is unchanged: the bounded read is a history read, gated by `grid.read_history` on top of `grid.read` and checked before any statement and before the bounds are checked (`req-grid-history-timeline` rule 7, `req-grid-history-timelines` rule 3).
10. A call that gives no bound returns what it returned before this requirement, with `present` added.
11. `HistoryService.between`, `HistoryService.latest_before` and `HistoryService.as_of` do not exist. A second set of names for the same read would be a second read path (`req-grid-history-timelines` rule 11), and the stubs had no caller.
12. There is no cap, split or timeout. A subject's history is bounded by its version count and the call by the subjects passed (`req-grid-service-read-many` rule 9).

#### Development

The two clocks follow the prior art this spec already names. SQL:2011 system-versioned tables answer `FOR SYSTEM_TIME AS OF t` with the row version whose system-time period contains `t`, which is the latest version recorded at or before `t`, the `as_of` here and its inclusive bound. SQL:2011's `FROM t1 TO t2` is half open at the end and `BETWEEN t1 AND t2` closed; the window here is `(recorded_after, as_of]`, open at the start, so consecutive windows `(t1, t2]` and `(t2, t3]` share no version and miss none, and `as_of` keeps one meaning whether alone or in a window. XTDB keeps valid time and transaction time apart and lets a query bound both, transaction time deciding what the database knew and valid time what held: the event-time bound here is the valid-time side, and rule 3 is why it composes with the transaction-time cut rather than standing in for it.

Applying the bounds in the builder rather than in the statement keeps rules 2 and 7: the version numbers and `changed` need the earlier rows, and the counts need all of them. It reads the rows recorded after `as_of`, which for a report generated moments before its read are few. The measurement is on Issue# 2036 - tap.

`recorded_at` is the time the write recorded its history row, which is before its transaction commits. A write that recorded a row before `as_of` and committed after the reader took `as_of` is in a later read as of `as_of`. That is the property of transaction time taken at the write, which SQL:2011 system time shares; a reader that must exclude it takes `as_of` from a time at which every write it cares about has committed.

A Gryphon construct over history (Issue# 1384 - tap) and the time-travel projection (`spec-grid-history-timetravel-BACKLOG.md`) build on these bounds rather than reading history tables on their own.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-query-1 | Bounded Window Query | Implemented | For a node changed four times, `recorded_after=t1, as_of=t3`, taken from its entries' `recorded_at`, keeps exactly the entries recorded after `t1` and at or before `t3`, with their versions. | |
| req-grid-history-query-2 | Latest Before Query | Implemented | `as_of=T` keeps the entries recorded at or before `T`, an entry recorded exactly at `T` included; the last kept entry's `values` are the version in force at `T`, and a later version is left out. | Rule 4. |
| req-grid-history-query-3 | Composable Filters | Implemented | With `fields`, `as_of`, `recorded_after`, `event_window`, `actors` and `batch_ids` in combinations, the entries equal the unbounded timeline's entries filtered by each bound, versions and `changed` unchanged. | Rules 2 and 3. |
| req-grid-history-query-4 | Absent At T | Implemented | A node created after `T` is answered with no entries and `present` false, by `timeline()` and in `Timelines.absent`; a node retired before `T` ends with its retirement and `present` false; one retired after `T` has `present` true and no retirement entry; an edge is answered the same way. | Rules 5 and 6. |
| req-grid-history-query-5 | Backdated Record Is Absent | Implemented | A node whose event time is before `T` and which is recorded after `T` has no entries and `present` false as of `T`, with or without an `event_window` that covers its event time. | Rule 3. |
| req-grid-history-query-6 | Many Subjects Bounded | Implemented | Each `Timeline` in `timelines(subjects, as_of=T, ...)` equals `timeline(subject, as_of=T, ...)` for nodes of two types and an edge, and the bounded call issues the same number of statements on `search_readonly` as the unbounded one. | Rules 7 and `req-grid-service-read-many` rule 2. |
| req-grid-history-query-7 | Counts Are Whole | Implemented | A bounded timeline's `recorded_versions`, `expected_versions` and `complete` equal the unbounded timeline's. | Rule 7. |
| req-grid-history-query-8 | Bad Bounds Raise | Implemented | A naive `as_of`, a non-`datetime` bound, `recorded_after` not before `as_of`, a reversed or malformed `event_window`, and a single value or non-collection as `actors` or `batch_ids` each raise `ValueError` before any statement on `search_readonly`; two bounds in the repeated hour of a daylight-saving rollback are ordered as instants, not by wall time. | Rule 8. |
| req-grid-history-query-9 | Same Gate | Implemented | A caller holding `grid.read` but not `grid.read_history` is refused with `PermissionDenied` by a bounded `timeline()` and `timelines()` before any statement. | Rule 9. |
| req-grid-history-query-10 | No Second Path | Implemented | `HistoryService` has no `between`, `latest_before` or `as_of`; `HistoryService(instance).timeline(as_of=T)` equals `timeline(instance, as_of=T)`. | Rule 11. |
| req-grid-history-query-11 | Earliest And Latest | Implemented | `Timeline.first` and `Timeline.last` are the first and last of `entries`, and `None` for a timeline with no entries. | |
| req-grid-history-query-12 | Actor And Batch | Implemented | `actors` keeps exactly the entries recorded by the named users, `None` keeping those with no user; `batch_ids` keeps exactly the entries of the named batches, `None` keeping those with no batch; a single value raises `ValueError`. | |

#### Future

Time-scoped graph traversal (`spec-grid-history-timetravel-BACKLOG.md`) builds on these bounds rather than inventing a separate history access path. An index fitted to this query shape, such as `history_date` with the subject, waits for a measurement that calls for it (`req-grid-history-event-time` rule 7).

### One Subject's Timeline
----
RID: `req-grid-history-timeline`

Status: `Implemented`

One node's or edge's change history, read back in the order TAP wrote it. Every history-tracked row already has a history row per version (`req-grid-history-optout`, `req-grid-history-version`), but nothing reads them except the backend's own queryset, which `HistoryService.raw_records()` returns and reserves for internals. This requirement is the first read built on the history rows: the first item of `req-grid-history-query`, specified and built on its own, so that a module Search can ask what a row looked like at each of its versions and which fields changed between them. It is a history read, gated by its own capability (rule 7).

#### Status Details

Motivated by the FedRAMP VDR export in `fedramp_20x_vdr`. Its Vulnerability Detail Report lists each time a vulnerability's PAIN rating went down (`painReductionEvents`, VER-RPT-VDT), and a method stores its rating on a `vdr_evaluation` that it overwrites in place. The past ratings exist only in that row's history. Approved 2026-12-03 (regscale session, Q127a–c).

Built in `tap_grid/history.py` (`timeline()`, `Timeline`, `HistoryEntry`; `HistoryService.timeline()` delegates), with its tests in `tap_grid/tests/test_history_timeline.py`, together with `req-grid-history-read-capability.sec`. Before it, `HistoryService.timeline()` raised `NotImplementedError`. Gryphon has no construct that reads history. The time bounds and filters (`as_of`, `recorded_after`, `event_window`, `actors`, `batch_ids`) are options of this call, specified by `req-grid-history-query`.

#### Implementation

**The call.** `tap_grid.history.timeline(subject, *, fields=None, as_of=None, recorded_after=None, event_window=None, actors=None, batch_ids=None) -> Timeline`, and `HistoryService(instance).timeline(...)` with the same options delegating to it. The options after `fields` are the time bounds and filters of `req-grid-history-query`; with none given, the rules below describe the whole timeline. `subject` is a typed node instance, an `Edge`, or an entity id (a UUID or its string), which is resolved through the spine to its type. A module Search runner calls this function. It is the single history-read path, and a Gryphon construct over history, when one is specified, calls it too rather than reading history tables on its own (`req-grid-history-query`, Future).

**What it returns.**

| `Timeline` field | Meaning |
| --- | --- |
| `subject_id` | The entity id. |
| `entity_type` | The subject's entity type slug. |
| `recorded_versions` | How many history rows the subject has. |
| `expected_versions` | `Entity.version`. |
| `complete` | `recorded_versions == expected_versions` (`req-grid-history-version` rule 5). |
| `entries` | The `HistoryEntry` values, oldest first. |
| `present` | Whether the subject existed at the read, or at `as_of` when it is given (`req-grid-history-query` rule 6). |

| `HistoryEntry` field | Meaning |
| --- | --- |
| `version` | The entry's 1-based position among all of the subject's history rows in `history_id` order. A filter never renumbers it. |
| `recorded_at` | The history row's transaction time (`history_date`). |
| `change` | `created`, `changed` or `retired`. `retired` is the retirement's final history row (`req-grid-entity-spine-copies` rule 13, `req-grid-history-event-time-5`). |
| `actor` | The primary key of the user recorded on the history row, or `None`. Never a user object. |
| `batch_id` | The batch recorded on the history row (`HistoricalBatchRecord.batch_id`), or `None`. |
| `event_start`, `event_end`, `event_precision` | The event time recorded on the history row (`req-grid-history-event-time`); `None` where not recorded. |
| `values` | The type's own fields at that version, keyed by field name, as JSON-ready values. |
| `changed` | The names of the fields in `values` that differ from the previous version, in field order. The first version lists every field. |

`Timeline.rows()` gives the entries as flat rows with those column names, the shape a module Search returns and a Gryphon construct would yield.

**Rules.**

1. Order is `history_id` ascending, the subject's append order (`req-grid-history-version` rules 5 and 6). `history_date` never orders entries and never breaks a tie.
2. `fields` names fields of the subject's type. When given, `entries` keeps the first version, every version whose `changed` contains one of the names, and the `retired` version if there is one. A name the type does not have raises `ValueError` naming it. The kept entries keep their `version`.
3. An untracked type raises `HistoryNotTracked` (`req-grid-history-optout-4`). It never returns an empty timeline, which would read as "never changed".
4. An id with no entity row raises `LookupError` naming the id. A purged subject has no entity row, so it raises too.
5. A subject whose history row count is not `Entity.version` is returned with `complete` false and both counts. Its entries are not renumbered, padded or dropped to look whole.
6. A retired subject's timeline is returned, ending with its `retired` version when that history row exists, with or without a field filter (rule 2 keeps that version). An incomplete history follows rule 5: if the retirement row is missing, the timeline ends at the last recorded version that rule 2 keeps and `complete` is false. History is the record of what the row was, so liveness does not hide it.
7. It is a history read, gated by `grid.read_history` on top of `grid.read` (`req-grid-history-read-capability.sec`). It checks `grid.read_history` on the bound caller first and raises `PermissionDenied` naming it. It reads on the `search_readonly` connection, whose role is granted the history tables and whose read backstop refuses a history read without the capability, so the check holds whichever connection its caller holds.
8. It returns TAP's own dataclasses. No backend object (simple-history's records, querysets or managers) is part of the return value (`req-grid-history-backend-2`).
9. It has no cap on entries. A subject's history is bounded by its version count, and a limit is a maintainer decision, never a default.
10. Nodes and edges are both subjects. An edge's history is in the shared `Edge` history table (`req-grid-history-optout-7`).
11. The history rows, `recorded_versions` and `expected_versions` come from one database snapshot: they are read by a single SQL statement (the history rows joined to the subject's entity row), which sees one snapshot under any isolation level and inside a caller's transaction, so a write that commits during the read is either wholly in the timeline or wholly absent, and `complete` is never false because of it.

#### Development

The return shape follows two established designs. django-simple-history's `diff_against` computes per-version field changes, which TAP keeps as `changed`. XTDB's `entity-history` returns each version with both its transaction time and its valid time, which TAP keeps as `recorded_at` beside the event time. Simple-history's rows are not exposed, so the backend stays replaceable. Paging, which XTDB offers, is not, because one subject's history is bounded. SQL:2011's `FOR SYSTEM_TIME AS OF` and `BETWEEN` are what the `as_of` bound and the `recorded_after`/`as_of` window of `req-grid-history-query` answer, as options of this call rather than methods of their own.

A core `module` Search wrapping the call was considered and not specified. A module Search is a plugin's Python, and that Python calls this function directly. A Search named for core history becomes worth having when a page needs a node's history without a plugin runner.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-timeline-1 | Write Order | Implemented | A node created, changed twice and retired through the service layer has four entries, `created`, `changed`, `changed`, `retired`, with versions 1 to 4 in `history_id` order, and `complete` true. | |
| req-grid-history-timeline-2 | Values And Changes | Implemented | Each entry's `values` hold the row's fields at that version; `changed` names exactly the fields that differ from the previous version; the first entry lists every field. | |
| req-grid-history-timeline-3 | Time, Actor, Batch, Event Time | Implemented | Each entry carries the history row's `history_date`, the user's primary key, the batch id and the event-time columns; a row written with no batch has `batch_id` `None`, and one with no user has `actor` `None`. | |
| req-grid-history-timeline-4 | Field Filter | Implemented | With `fields=["pain"]` on a row whose `pain` changed at version 3 but not at version 2, then retired at version 4 without changing `pain`, the entries are versions 1, 3 and 4, numbered 1, 3 and 4; an unknown field name raises `ValueError` naming it. | |
| req-grid-history-timeline-5 | Untracked Raises | Implemented | A type declaring `TRACK_HISTORY = False` raises `HistoryNotTracked`. | |
| req-grid-history-timeline-6 | Unknown Raises | Implemented | An id with no entity row, and a purged subject's id, raise `LookupError` naming the id. | |
| req-grid-history-timeline-7 | Incomplete Is Stated | Implemented | A subject whose history row count differs from `Entity.version` is returned with `complete` false and both counts, with its entries unchanged. | |
| req-grid-history-timeline-8 | GRIFT Writes Count | Implemented | A GRIFT import that changes a field adds one entry; a re-import that changes nothing adds none (`req-grid-history-reobservation`). | |
| req-grid-history-timeline-9 | Edges | Implemented | An edge's timeline is read from the `Edge` history table with the same entry shape. | |
| req-grid-history-timeline-10 | No Backend Objects | Implemented | Every value in a `Timeline`, its entries and `rows()` is a TAP dataclass, a dict, a list or a JSON scalar or datetime; none is a simple-history record, queryset or model. | |
| req-grid-history-timeline-11 | History Read | Implemented | A caller holding `grid.read` but not `grid.read_history` is refused with `PermissionDenied` naming the capability before any statement; a caller holding both gets the timeline; the read runs on `search_readonly` through the history manager of a model in `grid_tables.history_tables()`. | |
| req-grid-history-timeline-12 | One Snapshot | Implemented | A timeline read issues exactly one SQL statement for the history rows and both counts (asserted with Django's query capture), and a write committed before or after that statement is wholly included or wholly absent. | |

#### Future

A Gryphon construct that reads a subject's history (for example a procedure call yielding `Timeline.rows()`) is a language capability for the maintainer to rule on (Issue# 1384 - tap), specified in `spec-grid-traversal-language.md`, and calls this function. This requirement settles two of the points that issue lists: an untracked type raises (rule 3) and a retired subject's history stays visible (rule 6). The time bounds of `req-grid-history-query` are options of this call and build on the same entries.

### Many Subjects' Timelines
----
RID: `req-grid-history-timelines`

Status: `Implemented`

The many-subject form of `timeline()` (`req-grid-history-timeline`). A caller that needs the history of thousands of subjects gets every timeline from one call, read in one statement per history table. Each timeline is the one `timeline()` would return for that subject. It follows the many-subject read convention (`req-grid-service-read-many`, `spec-grid-service-read.md`).

#### Status Details

Motivated by `fedramp_20x_vdr`'s report action, which reads `timeline(evaluation, fields=["pain"])` once per evaluation. Measured there (Issue# 1712 - tap, 2026-12-10): history reads are about 80% of the report's build time at 1,000, 5,000 and 20,000 exposures, 211 of 263 seconds at 20,000. Measured in core on the same issue (2026-12-05): `timeline()` costs four statements per subject, two of them permission checks, and 1,000 subjects took 4.5 seconds in a loop against 27 milliseconds for the same rows read as a set.

Approved by the maintainer on 2026-12-11 (Issue# 1712 - tap; the shape and the convention on 2026-12-05). Built in `tap_grid/history.py` (`timelines()`, `Timelines`), with its tests in `tap_grid/tests/test_history_timelines.py`. `timeline()` and `timelines()` share the reader `_read_history` and the builder `_build_timeline`. Measured on one session stack when built: 1,000 nodes with three versions each, filtered on one field, took 3.5 seconds and 4,000 statements read one by one and 0.26 seconds and 4 statements read together, with equal answers.

#### Implementation

**The call.** `tap_grid.history.timelines(subjects, *, fields=None, as_of=None, recorded_after=None, event_window=None, actors=None, batch_ids=None) -> Timelines`, the options being `timeline()`'s (`req-grid-history-query`). `subjects` is a collection whose members are each what `timeline()` accepts: a typed node instance, an `Edge`, or an entity id (a UUID or its string). The members may be of different types and may mix instances and ids. A subject named twice is answered once, whether it was named as an instance, as an id or as both. When one of its namings is an instance, that instance's type is the subject's type, whichever naming came first.

**What it returns.**

| `Timelines` field | Meaning |
| --- | --- |
| `timelines` | Each subject that was read, as its entity id mapped to its `Timeline`. A subject in `missing` or `untracked` has no entry here, and never an empty `Timeline`. |
| `missing` | The entity ids with no entity row: what rule 4 of `req-grid-history-timeline` raises `LookupError` for. A purged subject of a tracked type is here, and so is a purged subject named only by its id (rule 9). |
| `untracked` | The entity ids whose type declares `TRACK_HISTORY = False`: what rule 3 of `req-grid-history-timeline` raises `HistoryNotTracked` for. |
| `absent` | Derived, not a fourth outcome: the entity ids in `timelines` whose `Timeline.present` is false (`req-grid-history-query` rule 5). |
| `incomplete` | Derived, not a fourth outcome: the entity ids in `timelines` whose `Timeline.complete` is false, so a caller that must refuse a partial history can name every one. |

`Timelines.timeline(subject)` gives one subject's answer the way `timeline()` would: its `Timeline`, or `LookupError` for a missing one, or `HistoryNotTracked` for an untracked one. A subject that was not asked for raises `KeyError`.

**Rules.**

1. Every subject asked for is in exactly one of `timelines`, `missing` and `untracked`. None is left out and none is in two. Each of the three keeps the order in which its subjects were given. The order across the three is not kept: a caller that needs it walks its own subject list and asks `Timelines.timeline(subject)` for each.
2. A `Timeline` in the answer equals the one `timeline()` returns for that subject, called with the same `fields` and the same time bounds and filters (`req-grid-history-query`), from the same database state: the same entries, versions, counts and `complete`. Rules 1, 2, 5, 6, 8 and 10 of `req-grid-history-timeline` hold for each subject.
3. Authorization is checked once for the call, before any read: `grid.read_history`, then `grid.read`, on the bound caller, with `PermissionDenied` naming the one that is missing (rule 7 of `req-grid-history-timeline`). The reads run on the `search_readonly` connection, as `timeline()`'s do.
4. A problem with the call raises and nothing is returned. A `subjects` that is a single subject and not a collection, and a member that is not an instance or an entity id, raise `ValueError` before any read. A name in `fields` that is not a field of the type of one of the tracked subjects raises `ValueError` naming the type and the field, before any history row is read. An untracked subject takes no part in that check, because no history is read for it: it is reported as `untracked` (rule 9) whatever `fields` names. The check runs on every tracked type the call names before the first history statement, so it comes before any subject is found `missing`: a kept instance of a purged subject whose type lacks the field raises, and is not reported.
5. A problem with one subject is data. A missing subject and an untracked one are reported in `missing` and `untracked` (rule 1) and never fail the call, so one subject purged while the caller was listing them does not lose the other timelines.
6. An empty `subjects` is authorized like any other call, reads nothing and returns an empty `Timelines`.
7. The statements. One statement on the entity spine gives the type of every subject passed as an id; a call given only instances does not issue it. Then one statement per history table reads every subject of that table: each node type has its own history table, and every edge is in the shared `Edge` history table. The number of statements depends on how many history tables the subjects span, never on how many subjects there are.
8. One snapshot per subject. A subject's history rows, `recorded_versions` and `expected_versions` come from one SQL statement (rule 11 of `req-grid-history-timeline`), the one for its history table. Subjects in different history tables are read by different statements, and the spine statement is one more, so the call does not give one instant across history tables. A transaction on the caller's own connection does not change that, because the reads run on `search_readonly` (rule 3). One snapshot across tables is not offered by this call. A read bounded by `as_of` (`req-grid-history-query`) answers every table as of one grid-time instant, with the commit caveat that requirement's Development section states.
9. Which of the three a subject is in. Its type decides `untracked` first: a subject whose type is untracked is `untracked` whether or not its entity row still exists, because `timeline()` raises `HistoryNotTracked` for it from the type alone, and no statement is issued for an untracked type. An instance carries its type, and an id's type comes from the spine statement, so an id with no entity row has no type and is `missing`. A subject of a tracked type is `missing` when its history table's statement finds no entity row for it. That covers an instance the caller kept after its subject was purged, and a subject on the spine when its type was read and gone when its history table is read.
10. The subjects are not split. Each statement, the spine statement included, takes the whole list of its subjects as one array parameter, and the answer is built in memory. The array is one bound parameter however many subjects it holds, so the driver's limit on the number of parameters does not apply and nothing needs chunking. There is no batch size, chunk size or cap on subjects or entries. The caller bounds the read by the subjects it passes. A limit or a split is a maintainer decision made from a measurement, never a default.
11. `timeline()` and `timelines()` read history through one reader and build entries through one builder, so the two cannot drift. The reader stays the single history-read path (`req-grid-history-timeline`, The call).
12. It returns TAP's own dataclasses (rule 8 of `req-grid-history-timeline`, `req-grid-history-backend-2`).

#### Development

One statement per history table with the subjects as an array (`= ANY`) is the plain set-based read, and is what the core measurement on Issue# 1712 - tap ran: 8 milliseconds in the database for 1,000 subjects, serially, with no parallel plan. A single statement across every type was not chosen, because each node type's history table has its own columns.

Raising on the first missing subject, as `timeline()` does, was considered and rejected for the many-subject form. The caller cannot prevent a subject being purged between listing its subjects and reading their history, and one such subject would cost it every other timeline. Reporting it keeps the failure explicit: a missing subject is named in `missing`, it is never an empty timeline and never an omission.

A connection argument (`using`) was asked for by the first consumer and left out. `timeline()` reads on `search_readonly` because that connection's read backstop is the second check on `grid.read_history` (`req-grid-history-read-capability.sec`), and a caller-chosen connection would let a history read skip it. It is the same database under another role. A caller does not see its own uncommitted writes through it. Changing that is a security decision for the maintainer, not an option of this call.

Splitting a long subject list into several statements was left out on purpose. Nothing measured calls for it, and a split would need a size, which is the maintainer's to rule on.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-timelines-1 | Same As One By One | Implemented | For nodes of two types and an edge, some changed, one retired, with and without `fields`, each `Timeline` in `timelines()`'s answer equals the one `timeline()` returns for that subject. | |
| req-grid-history-timelines-2 | Every Subject Answered | Implemented | Given tracked subjects, an id with no entity row, a purged subject and a subject of an untracked type, the tracked ones are in `timelines`, the unknown and purged ids are in `missing` and the untracked one is in `untracked`; each is in exactly one, each of the three is in the order its subjects were given, and a subject named twice is answered once. A kept instance of a tracked type whose subject was purged is in `missing`; a kept instance of an untracked type whose subject was purged is in `untracked`, and no statement is issued for it. That subject named as both its kept instance and its id is answered once, as `untracked`, in either order. | |
| req-grid-history-timelines-3 | One Subject's Answer | Implemented | `Timelines.timeline(subject)` returns the `Timeline`, raises `LookupError` for a missing subject, `HistoryNotTracked` for an untracked one and `KeyError` for one not asked for. | |
| req-grid-history-timelines-4 | Authorized Once, First | Implemented | A caller holding `grid.read` but not `grid.read_history` is refused with `PermissionDenied` naming the capability before any statement on `search_readonly`, the connection the spine and history reads use; a caller holding both is authorized once however many subjects it names. | |
| req-grid-history-timelines-5 | Call Problems Raise | Implemented | A single id passed as `subjects`, a member that is not an instance or an entity id, and a `fields` name one subject's type does not have each raise `ValueError`, the last naming the type and the field; no history row is read. A `fields` name that a tracked subject's type has and an untracked subject's type lacks does not raise: the tracked subject is read and the other is in `untracked`. A kept instance of a purged subject whose tracked type lacks the name raises like any other. | |
| req-grid-history-timelines-6 | Statements Follow Tables, Not Subjects | Implemented | Reading 50 nodes of one type by id issues one spine statement and one history statement; adding 50 nodes of a second type and 10 edges adds two history statements; the same subjects passed as instances issue no spine statement (asserted with Django's query capture on `search_readonly`). Each history statement is issued once with all of its table's subjects in one array parameter (asserted on the reader's arguments), and the spine statement binds its ids as one array, never one parameter each (asserted on the statement's text). | |
| req-grid-history-timelines-7 | Empty Reads Nothing | Implemented | An empty `subjects` returns an empty `Timelines` and issues no statement on `search_readonly`; a caller without `grid.read_history` is still refused. | |
| req-grid-history-timelines-8 | Incomplete Is Stated Per Subject | Implemented | Among several subjects, one whose history row count differs from `Entity.version` has `complete` false and both counts, the others are complete, and `incomplete` names exactly that subject. | |
| req-grid-history-timelines-9 | One Reader, One Builder | Implemented | `timeline()` and `timelines()` issue their history statement through the same reader function and build each `Timeline` through the same builder function (asserted by replacing each and seeing both calls reach the replacement). | |
| req-grid-history-timelines-10 | No Backend Objects | Implemented | Every value in a `Timelines` is a TAP dataclass, a dict, a list or a JSON scalar or datetime. | |

#### Future

The time bounds and filters (`req-grid-history-query`) are options of this call, so the many-subject form has them as the one-subject form does. A Gryphon construct over history (Issue# 1384 - tap) calls this reader.

### What Existed At An Instant
----
RID: `req-grid-history-as-of`

Status: `Implemented`

Two listing reads: the edges of given types attached to given nodes, and the nodes of a given type, as the grid had recorded them at an instant. `timelines(subjects, as_of=T)` (`req-grid-history-query`) says whether each subject a caller holds existed at `T` and what it held. These reads answer the question before that one: which subjects existed at `T` at all, including the ones retired since.

#### Status Details

Implemented (Issue# 2158 - tap). Ruled by the owner on 2026-12-28: a dated report reads edges and records as they stood at its instant, and core provides the listing so that no plugin reaches around the read scope for retired rows.

As built: `edges_as_of()` and `nodes_as_of()` in `tap_grid/history.py`, sharing one reader (`_read_as_of`) and the presence rule `timelines()` uses (`_row_present`); the scope's admission comes from `as_of_admission()` in `tap_grid/gryphon/read_scope.py`. Four points the proposal left open were settled with the build and are stated in the rules below: `incomplete` names subjects that are not listed (rule 12), one snapshot per call (rule 13), an edge with a scope-hidden endpoint is not listed (rule 6), and the statement is one sorted pass and not a per-subject lookup (rule 4 and Development). No caller is switched to these reads by this change. Every history table carries one index on the subject and the history key together (criterion 15, Issue# 2195 - tap), declared once where history models are built.

The gap it closes. A caller finds its nodes and edges through `tap_grid.gryphon.read_scope`, whose one built scope, `LiveNow`, admits only rows that are live now. A node or edge retired after `T` is never listed, so it is never passed to `timelines()`, and a report generated after the retirement leaves out something that existed at its instant. `fedramp_20x_vdr`'s report action is the first caller: today it treats a row created or written after its instant as absent, a stated worst case, and cannot see a later retirement.

This is the first, narrow piece of point-in-time reading. The wider design is `spec-grid-history-timetravel-BACKLOG.md` and the unbuilt `AsOf` read scope (`req-grid-traversal-exec-temporal-scope`). Listing only: no traversal, no Gryphon construct, no service-layer mode.

The owner accepted the cost on 2026-12-28 (Q389b: "i'm fine with b yes") and asked whether indexing would speed it up; the answer, measured, is under Development, with the build's own measurements beside it. The database-side cut built here, in place of the spine fast path the backlog describes (the reason is under Development), was put to the owner on 2026-12-29 and confirmed that day (Q433: "yes send q433 yes to atc2"): the cut stays and the spine fast path is not wanted.

#### Implementation

**The calls.** Both are in `tap_grid.history`, beside `timelines()`.

- `edges_as_of(edge_types, *, as_of, sources=None, targets=None) -> EdgesAsOf`. `edge_types` is a collection of edge type slugs. `sources` and `targets` are collections of node entity ids; at least one of the two is given. With both, an edge must match both. A collection that is not given is no filter; one that is given and empty matches nothing.
- `nodes_as_of(entity_type, *, as_of, ids=None, fields=None) -> NodesAsOf`. `entity_type` is one node type slug; edges are listed by the other call, and the edge type's own slug is refused here. `ids` limits the answer to those entity ids; not given, it is no filter, and given empty it matches nothing. `fields` names the fields to return; absent, every field of the type.

`as_of` is required and is a zoned instant on grid time (`req-grid-history-query`).

**What they return.** TAP dataclasses, never backend objects.

| `EdgeAsOf` field | Meaning |
| --- | --- |
| `entity_id`, `edge_type` | The edge. |
| `from_entity_id`, `to_entity_id` | Its endpoints. |
| `properties` | Its properties as of `as_of`. |
| `source_present`, `target_present` | Whether each endpoint existed at `as_of`, by the same rule: true, false, or null when it cannot be determined. It is null for an endpoint whose type keeps no history (`TRACK_HISTORY = False`), for one with no entity row, and for one whose history row count differs from its version, whatever rows of it survive, because the row that is missing may be the one that decides: with its creation row missing the flag would read false for a node that existed, and with a retirement row missing it would read true for a node already retired. The edge's own `complete` says nothing of its endpoints, so the flag carries the doubt itself. Reported, never used to leave the edge out, and never false for an endpoint that could not be judged. Two cases never reach a flag. An endpoint the read scope hides takes its edge out of the listing (rule 6), so no flag is given for a hidden node. And the purge verb removes a node's edges with it, so an endpoint with no entity row is met only where a row was removed around the service layer. |
| `retired_since` | True when the edge existed at `as_of` and is retired now. |
| `recorded_at` | When the version in force at `as_of` was recorded. |
| `complete` | False when the edge's history row count differs from its version (`req-grid-history-timeline` rule 5), so a caller that must refuse a partial history can. |

A `NodeAsOf` has `entity_id`, `entity_type`, `values` (the named fields as of `as_of`), `retired_since`, `recorded_at` and `complete`. `EdgesAsOf` and `NodesAsOf` hold the rows in entity id order, as `rows`, and an `incomplete` list of entity ids (rule 12).

**Rules.**

1. A row that matches the call's filters, that the read scope admits (rule 6) and that still has its entity row (rule 7) is listed exactly when it existed at `as_of`: among its history rows recorded at or before `as_of`, the last one in append order (the greatest `history_id`, never the greatest `recorded_at`; `req-grid-history-query` rule 1) exists, is not a deletion and does not carry a retirement. This is the rule `Timeline.present` follows (`req-grid-history-query` rules 5 and 6). Transaction time alone decides which rows qualify, and append order alone decides which of them is last. The call's filters are its types, its `sources` and `targets`, and its `ids`. An edge is matched by the type and endpoints its history rows name: an edge's endpoints are fixed at creation (`req-grid-edge-one-live-per-source`, "Endpoints do not change") and the write pipeline refuses a changed `edge_type`, so every history row of an edge names the same three, and the edge's current row is not read to find it.
2. A row retired after `as_of` is listed, with `retired_since` true. A row created after `as_of` is not listed. A row changed after `as_of` is listed with the values it held at `as_of`.
3. Agreement. For every row listed, `timelines([id], as_of=as_of)` says `present` and its last entry holds the same values and the same `recorded_at`. For every row that matches the call's filters, that the read scope admits (rule 6) and that is not listed, `timelines()` says not present, missing or untracked. A row the scope hides is left out for that reason alone, which says nothing about whether it existed; `timelines()` is not scoped that way and may read it present. A row that does not match the filters is outside the answer whatever `timelines()` says of it: a node not named in `ids`, or an edge attached to none of the named nodes, is left out although it existed. The two reads share the rule for presence and cannot differ on a row both are asked about, when both read the same committed state. A write or a purge committed between the two reads can make them differ, as it can between any two reads (rule 11); that also bounds rule 7.
4. The cut is made by the database. One statement per history table selects, for each subject, its last row recorded at or before `as_of`, with both version counts. The subject's current typed row is not read, for values, for presence or to find it. The statement is driven from the entity rows of the subjects that match the call, as `timelines()`'s reader is, for the version count, for `retired_since`, and so that a subject with no entity row is never listed, whether or not a history row of it remains (rule 7). The last row is chosen in one sorted pass over the matching subjects' history rows (`DISTINCT ON` the subject, in `history_id` order), not by a lookup per subject; Development says why. Every edge is in the shared `Edge` history table, so `edges_as_of` issues one statement on it however many types and endpoints it names. For `source_present` and `target_present` it then issues one statement on the spine, which gives each listed edge's endpoints their types and says which the scope admits, and one on the history table of each tracked node type among them. `nodes_as_of` issues one statement, on its type's history table. So the reads of a call are one per history table touched, plus the one spine statement of an edge listing. They grow with the number of endpoint node types and never with the rows. Rule 13 adds one statement that reads nothing.
5. Authorization is checked once, before any read: `grid.read_history`, then `grid.read`, on the bound caller, with `PermissionDenied` naming the one that is missing. The reads run on the `search_readonly` connection. These are the rules of `timelines()` (rule 3 there).
6. Scope. The listing admits what a live read admits, with "is live" replaced by "existed at `as_of`". It is not a way to read rows a live read would hide for another reason. The mechanism: both calls build their admission from the read scope's one definition of what a scope admits (`tap_grid.gryphon.read_scope`, `req-grid-traversal-exec-read-scope`), substituting only the liveness predicate, and never from a predicate of their own. Today liveness is the only thing that definition filters on, so today the substitution is the whole of it. A scope that later filters on anything else is applied here by the same definition, with no change to these calls. A scope that admits nobody gives an empty listing, as it gives an empty live read. For an edge, admission covers what it covers in a live read: the edge and both of its endpoints (`edge_relation`). An edge is left out when the scope hides the edge or either endpoint for a reason other than liveness, so the listing never names a node the scope hides, by id or by flag. Liveness is the one part swapped: an endpoint that did not exist at `as_of` is reported by its flag and does not take the edge out. A subject the scope hides is not named in `incomplete` either.
7. A purged row is not listed. A purge removes the entity row and its history rows (`req-grid-service-purge`), and rule 4's join on the entity row leaves such a subject out even if a history row were left behind, so the listing never names a subject `timelines()` reports as `missing`. A type that declares `TRACK_HISTORY = False` cannot be listed: `nodes_as_of` raises `HistoryNotTracked` for it, before any read.
8. A problem with the call raises `ValueError` before any read and names the argument: an `as_of` that is naive or later than the read (the application's clock when the call is made, the clock that stamps history rows), an `edge_types`, `sources`, `targets` or `ids` that is a single value and not a collection, neither `sources` nor `targets` given, a member of `edge_types` that is not a slug, a member of `sources`, `targets` or `ids` that is not an entity id, an unknown edge type or entity type, the edge type's slug given to `nodes_as_of`, and a name in `fields` that is not a field of the type. A future `as_of` is refused, never answered as now.
9. Empty inputs read nothing. Rule 8 comes first: a call with a problem raises even when one of its inputs is empty. In a call with no problem, an empty `edge_types`, an empty `sources`, an empty `targets` or an empty `ids` matches nothing, whatever else the call names: an empty `sources` reads nothing whether or not `targets` is given, and the reverse. Such a call is authorized like any other, issues no statement and returns an empty answer.
10. No split and no cap. Each statement takes its ids as one array parameter (`req-grid-history-timelines` rule 10). There is no batch size, default limit or ceiling. The caller bounds the read by what it names.
11. The commit caveat of `req-grid-history-query` holds: a write that recorded its history row before `as_of` and committed after the reader took `as_of` is in a later read as of `as_of`.
12. Incomplete histories are named, listed or not. `incomplete` holds the entity id of every subject that matches the call, that the scope admits, and whose history row count differs from its version. A listed one also has `complete` false. One that is not listed is still named: a subject whose history has lost every row recorded at or before `as_of` (its creation row, for one) reads as absent, and naming it is what tells a caller that must refuse a partial history that the listing may be short. For `edges_as_of` the subjects are the matching edges, and an edge left out for a hidden endpoint is not named. One limit: an edge is found through its history rows (rule 1), so an edge that has lost every history row matches no call and is neither listed nor named. A node asked for by `ids`, or of the listed type, is found by its entity row and is named.
13. One committed state per call. Outside a transaction, a call opens one read-only `REPEATABLE READ` transaction on `search_readonly` for its statements, so an edge row and its endpoint flags describe the same committed state; that costs one `SET TRANSACTION` statement. If that statement fails, the transaction is closed as it would be after a failed read, and the connection is left outside any transaction. Inside a caller's open transaction, whether an `atomic` block or autocommit switched off by hand, the isolation level cannot be changed after its first statement, so the call runs under that transaction as it stands and its statements see what that transaction's level lets them see.

#### Development

**First measurement, which showed the shape** (Issue# 2158 - tap, 2026-12-28, one session stack on a shared machine). Reading edges as of an instant through `timelines(as_of=)` gave the right answer in all three cases (retired since, created since, changed since), issued 3 statements at 2,000 edges and at 10,000, grew linearly, and held about 2.4 KB of peak memory per edge. Its times were taken with Python memory tracing switched on, which slows Python several times over, so they are not a baseline: 7.52 seconds for 10,000 edges under tracing, against 2.54 seconds for the same read without it in the table below. The table is the time baseline, and criterion 12 compares against it.

**Where the time goes, and what the database-side cut costs** (measured 2026-12-28, same stack, 10,000 edges with 10,500 history rows, 30,063 entity rows, best of three, statements run alone on one connection).

| Read of 10,000 edges as of an instant | Time |
| --- | --- |
| `timelines(as_of=)`, whole call | 2,538 ms |
| of which the reader (statement, fetch, row decode) | 201 ms |
| of which building every timeline in Python | 2,337 ms |
| The reader's statement alone, with fetch | 116 ms (34 ms in the database) |
| Rule 4's statement by edge id, with fetch | 88 ms (10 ms in the database) |
| Rule 4's statement by type and source, the listing itself, with fetch | 83 ms (9 ms in the database) |
| The same listing for 10 sources | 0.5 ms |

So about nine tenths of today's cost is Python building whole timelines, and the statement rule 4 describes returns the answer in under a tenth of a second for 10,000 edges, before the cost of building the dataclasses, which the build measures (criterion 12).

**Indexing** (the owner's question, 2026-12-28: "is there any speed-ups that we can get from indexing here?"). Measured on the same data: no.

- Today's reader joins the entity table to the history table by sequential scans. At this size that is the planner's right choice: the read asks for 10,000 of 10,500 history rows.
- Rule 4's statements already use existing single-column indexes: `entity_id` on the history table when most edges are asked for, `from_entity_id` for a few sources.
- Two candidate indexes were built and measured. On the history table, `(edge_type, from_entity_id, history_date)`: the listing for all sources went from 83 ms to 87 ms, and for 10 sources from 0.5 ms to 0.4 ms. On the history table, `(entity_id, history_id DESC)`: the read by edge id went from 88 ms to 85 ms. Neither is outside run-to-run noise, so neither is proposed.
- The spine has no index on `updated_at`. The spine fast path would not need one for this read, since it selects by primary key first.

Not measured then: a history table with many versions per row. Every edge there has one or two. The build measured that case, below, and it changed the statement.

**The build's measurements** (2026-12-29, one session stack on a shared machine that other sessions were using, so compare within a row and not across rows or with the 2026-12-28 table; no memory tracing; whole-call times are the best of three; as many edges again created after `as_of`, and 5% of the edges retired after it).

| Shape | `edges_as_of`, every source | `edges_as_of`, 10 sources | `timelines(as_of=)` on the same edges | `nodes_as_of` by `ids` | `nodes_as_of`, the whole type |
| --- | --- | --- | --- | --- | --- |
| 2,000 edges, one version each | 262 ms | 13 ms | 1,349 ms | 118 ms | 68 ms |
| 10,000 edges, one version each | 2,634 ms | 11 ms | 8,138 ms | 760 ms | 560 ms |
| 1,000 edges, 300 versions each | 964 ms | 312 ms | 14,159 ms | not run | not run |

Statements: an edge listing issued four reads in every row (the edge history table, the spine, and the two endpoint node types' history tables) and `nodes_as_of` one, at 2,000 and at 10,000 alike, each with the one `SET TRANSACTION` of rule 13. Peak memory, from a separate run with tracing on: 35 MB for `edges_as_of` at 10,000 edges and 7 MB at 2,000 (46 MB and 9 MB for `timelines(as_of=)`), 25 MB for `nodes_as_of` by `ids` at 10,000.

**Two things the measurement changed.**

- The statement's shape. The first build picked each subject's last row with a per-subject lookup (`ORDER BY history_id DESC LIMIT 1`). On one-version data it was the faster form: about 1.0 second for 10,000 edges in a quieter run, against 5.2 seconds for `timelines(as_of=)` in that run. With 300 versions per edge it did not finish inside the 30-second statement limit of `search_readonly`: with no index on the subject and `history_id` together, the planner walks the history table's key index backwards, and for a subject with no row recorded by `as_of` it reads all of it. The built form sorts the matching subjects' rows once and cannot fall off that cliff. The index that lookup wants, on `(entity_id, history_id)`, was added afterwards (Issue# 2195 - tap); what it changed is measured below, and the built form stays.
- Asking whether a type keeps history. That check costs about a third of a millisecond, and the first build made it once per endpoint: 10,000 edges took 3.7 seconds, and 1.0 second once it was asked once per endpoint type. `timelines()` makes the same check twice per subject, which is a large share of the Python time in the 2026-12-28 table (Issue# 2176 - tap).

**The index on the subject and the history key** (Issue# 2195 - tap, measured 2026-12-30). The owner approved it for 0.10 on 2026-12-29: "why wouldn't we want to put the index on entity_id and history_id right now? we're about to do a fleet-wide plugin bump and this feels like something we'd only ever want to have in the future with minimal additional cost beyond the index update on writes." Every history model `BASE_HISTORY` builds declares it (`TapHistoricalRecords.get_meta_options`), and the subject column's own single-column index is left off, because the new index leads with that column. With it in place, the two forms of the edge statement, statement and fetch, best of three, one run per shape:

| Shape | Sorted pass (`DISTINCT ON`, built) | Per-subject lookup (`LIMIT 1`) |
| --- | --- | --- |
| 2,000 edges, one version each | 27 ms | 23 ms |
| 10,000 edges, one version each | 226 ms | 303 ms |
| 2,000 edges, 300 versions each | 3,776 ms | 3,219 ms |
| 10,000 edges, 300 versions each | 20,343 ms | 1,114 ms |
| 2,000 edges, 300 versions, 299 recorded after `as_of` | 5,380 ms | 3,259 ms |
| 10,000 edges, 300 versions, 299 recorded after `as_of` | 28,812 ms | 20,562 ms |

For ten sources both forms took under 2 ms at one version; at 300 versions the per-subject form was faster when the rows were recorded by `as_of` (9 ms against 16 ms at 10,000 edges) and slower when 299 of 300 were recorded after it (50 ms against 10 ms). The plans show both forms using the new index. These figures are noisy and no single cell should be quoted as a fact: the machine was shared and busy, the sorted pass always ran first and so met a colder cache, and `EXPLAIN ANALYZE` of the same statements in the same runs disagreed with the timed figures in places (at 10,000 edges with 299 late rows, 1.8 seconds for the sorted pass and 27.7 seconds for the per-subject form). Memory was not measured: both forms return the same rows to the caller. The per-subject form is not faster in every shape, so the statement was not changed. The shape to revisit is 10,000 edges at 300 versions, where the sorted pass came within reach of the 30-second statement limit of `search_readonly`; that is Issue# 2218 - tap, to be measured on a quiet machine with the run order alternated.

A plugin gets the index when it regenerates its migrations against a core that carries it: a new numbered migration, one `AddIndex` and one `AlterField` per history model. Boot does not refuse a history table without it; a plugin's own continuous integration does, through its check that the models need no new migration.

**What naming every incomplete subject costs** (rule 12; statement and fetch, same data). Counting versions for every matching subject, against counting only for the rows returned: 87 ms against 53 ms at 2,000 edges, 486 ms against 338 ms at 10,000, 720 ms against 445 ms at 300 versions per edge. About 150 ms in a 2,600 ms call at 10,000 edges, with no extra statement. For `nodes_as_of` and for endpoints there is no extra cost: those reads start from the entity rows, so a subject with lost history is already in hand. The owner's first caller refuses a partial history, so the listing names them.

**A fast path on the spine was considered and not chosen.** The backlog design (`req-grid-history-tt-filter`) answers a row from its current values when `Entity.updated_at` is at or before `as_of`, and reads history only for the rest. Read in core on 2026-12-28, it is not safe as a rule of this read:

- `updated_at` and a history row's `recorded_at` are two separate clock reads in the same write. An ordinary save writes the history row first and the spine second. A retirement sets `deleted_at` and `updated_at` on the spine first and writes its history row after. An `as_of` between the two reads would make the fast path and `timelines()` disagree about that row, which rule 3 forbids.
- A write that does not move `updated_at` also writes no history row (a re-observation, `req-grid-history-reobservation`), so that case is safe. It is the ordering above that is not.

The database-side cut needs neither `updated_at` nor the current row, so it has no such window. If a fast path is wanted later, it must be defined on history's own time, never on the spine's.

**Why two calls.** An edge listing reaches the nodes an edge points at. It does not reach a caller's root list, such as every exposure open at the instant, which no edge leads to. Without `nodes_as_of`, a root retired after `as_of` is still missed.

**Why endpoints are reported and not enforced.** An edge's own history decides whether it existed. Core refuses a live edge onto a retired node at write time, but a listing that dropped an edge because of what it found on an endpoint would hide data the caller asked for. The caller sees both flags and decides.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-as-of-1 | Retired Since Is Listed | Implemented | An edge and a node retired after `as_of` are listed with `retired_since` true and the values they held at `as_of`. A purged edge and a purged node are not listed, and neither is a subject whose entity row is gone while a history row of it remains. | Rules 2 and 7. |
| req-grid-history-as-of-2 | Created Since Is Not | Implemented | An edge and a node created after `as_of` are not listed; one created at or before it is. | |
| req-grid-history-as-of-3 | Values As Of The Instant | Implemented | An edge whose properties, and a node whose field, changed after `as_of` are listed with the earlier values and the earlier `recorded_at`; `fields` limits a node's values to the names given. | |
| req-grid-history-as-of-4 | Same As Timelines | Implemented | Over nodes of one type and edges of two types, some changed, some retired and some created after `as_of`, every listed row equals what `timelines(as_of=)` returns for it, and every row that matches the call's filters, is admitted by the read scope and is not listed reads there as not present (the fixture holds only tracked subjects that have an entity row; rule 3's other two outcomes, missing and untracked, are criteria 1 and 7). A node left out of `ids`, and an edge attached to none of the named nodes, are not listed although `timelines()` reads them present. A row with two qualifying versions whose later `history_id` has the earlier `recorded_at` is answered with the later `history_id`'s values. | Rules 1 and 3. |
| req-grid-history-as-of-5 | Endpoints Named And Filtered | Implemented | `sources` alone, `targets` alone and both together return exactly the edges of the named types attached to those nodes; `source_present` and `target_present` are false for an endpoint that did not exist at `as_of`, null for an endpoint of a type that keeps no history, for one with no entity row, and for one whose history row count differs from its version (both with no surviving row at or before `as_of` and with a surviving row that reads present), and the edge is still listed in each case. | |
| req-grid-history-as-of-6 | Authorized Once, First | Implemented | For each of the two calls: a caller holding `grid.read` and not `grid.read_history`, and a caller holding `grid.read_history` and not `grid.read`, are each refused with `PermissionDenied` naming the missing capability before any statement on `search_readonly`; a caller holding both is authorized once per call. | |
| req-grid-history-as-of-7 | Call Problems Raise | Implemented | A naive `as_of`, a future `as_of`, a single value passed as a collection, a member that is not a slug or not an entity id, neither `sources` nor `targets`, an unknown type, the edge type's slug given to `nodes_as_of` and an unknown field each raise `ValueError` naming the argument, and an untracked type raises `HistoryNotTracked`; no statement is issued. | |
| req-grid-history-as-of-8 | Statements Do Not Grow With Rows | Implemented | Listing 10 edges and listing 60 between nodes of the same types issue the same three reads (the edge history table, the spine, the one endpoint type's history table); edges whose endpoints add one node type add one read; `nodes_as_of` issues one read with `ids` and one without; and each statement binds its ids as one array (asserted with Django's query capture on `search_readonly`). | |
| req-grid-history-as-of-9 | Empty Reads Nothing | Implemented | An empty `edge_types`, an empty `sources` with `targets` given, not given or empty, an empty `targets` with `sources` given or not given, and an empty `ids` each return an empty answer and issue no statement; a caller without `grid.read_history` is still refused, and a call that also has a problem (an unknown edge type, an unknown field) still raises. | |
| req-grid-history-as-of-10 | Incomplete Is Named, Listed Or Not | Implemented | A listed node and a listed edge whose history row count differs from its version have `complete` false and are named in `incomplete`; the other rows are complete and not named; a node whose every history row is lost is not listed and is named. | Rule 12. |
| req-grid-history-as-of-11 | Between The Two Clock Reads | Implemented | A row whose spine time and history time are set a known interval apart, read with `as_of` between them, for an ordinary save and for a retirement, is answered as its history says. | The case the spine fast path gets wrong. |
| req-grid-history-as-of-12 | Measured | Implemented | The build records, in this section, the time and statement count of both calls at 2,000 and 10,000 rows on one stated machine, beside the 2026-12-28 table, and peak memory from a separate run, since memory tracing changes the times. It also measures one case with hundreds of versions per row. | Not a test. Recorded under Development. |
| req-grid-history-as-of-13 | Scope Comes From One Definition | Implemented | With the read scope's admission definition replaced by one that also hides a marked row, a live read and both listings hide that row, and a row retired after `as_of` that the definition admits is still listed (asserted by replacing the one definition and seeing all three reads follow it). An edge whose source or whose target is the hidden marked node is not listed, as the live edge read does not return it, and is not named in `incomplete` when its history is incomplete, listed or not. With the definition replaced by one that admits nobody, the live reads and both listings are empty and nothing is named in `incomplete`. | Rules 6 and 12. |
| req-grid-history-as-of-14 | One Committed State Per Call | Implemented | Outside a transaction each of the two calls sets `REPEATABLE READ` read-only before its first read and issues no other statement that is not a read; inside a caller's open transaction, opened by an `atomic` block or by switching autocommit off, it sets nothing and still answers; when setting the level fails, the call raises, the connection is in no transaction afterwards and the next call answers. | Rule 13. |
| req-grid-history-as-of-15 | History Tables Are Indexed By Subject And Key | Implemented | Every history model `BASE_HISTORY` builds, in core and in every installed plugin, declares one index on `entity` then `history_id`, and its `entity` field declares no index of its own. | Development. `tap_grid/tests/test_history_index.py` |

#### Future

The unbuilt `AsOf` read scope (`req-grid-traversal-exec-temporal-scope`) and a Gryphon construct over history (Issue# 1384 - tap) would list through this reader. A read between two instants is not offered here.

The intended next piece is a `grid_as_of` entry that returns nodes and edges together at an instant, built on these two reads. With it the grid can be read at any past instant, which is the point-in-time read `spec-grid-history-timetravel-BACKLOG.md` describes. It is named here and not specified.

### History Time Semantics
----
RID: `req-grid-history-time`

Status: `Proposed`

History must clearly distinguish TAP transaction time from source observation time. TAP owns transaction time. Sources provide observation time where relevant.

#### Status Details
This requirement is design-level guidance for the first implementation. It prevents ambiguity later when perspective records and historical replay need to coexist.

The source time this requirement calls `observed_at` is recorded on history rows as the event time (`event_start`, `event_end`, `event_precision`), by `req-grid-history-event-time`.

#### Implementation
The required semantics are:

1. `recorded_at` / transaction time is generated by TAP and is never trusted from the client.
2. `observed_at` is source/world time supplied by the write path when available.
3. History entries are ordered by append order, `history_id`. This applies to every history read, not only `timeline()`; it restates the owner ruling of 2026-11-25 already in `req-grid-history-version` rule 5 ("ordered by `history_id` alone, never by `history_date`"), which this item had not been updated to match. Transaction time is recorded on every entry, but it never orders entries or breaks a tie. A time cutoff (`as_of`, `recorded_after`, `req-grid-history-query`) selects rows by transaction time, then orders the selected rows by `history_id`.
4. Historical reconstruction in v1 is defined in terms of TAP stored state, not full real-world temporal truth.
5. Perspective-enabled writes may also include `observed_at`, but that does not replace TAP's own recorded time.

In practice, transaction time may live on history rows and batch metadata, while observation time may live on perspective records or write payloads. The capability contract matters more than where the columns initially reside.

#### Development
This split preserves clarity:
- history explains when TAP changed
- perspective explains what a source said and when it observed it

Trying to collapse these into one timestamp would make both capabilities weaker.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-time-1 | Transaction Time Is System-Owned | Proposed | History entries use TAP-generated record time rather than client-supplied transaction timestamps. | |
| req-grid-history-time-2 | Observation Time Can Coexist | Proposed | History-capable write paths can carry source observation time without redefining history ordering semantics. | |
| req-grid-history-time-3 | V1 Is Transaction-Time History | Proposed | The first implementation defines historical reconstruction in terms of TAP stored state at a point in transaction time. | |

#### Future
Later work may add richer temporal semantics such as validity ranges or separate support for asserted-at versus observed-at when TAP begins handling analyst judgments in addition to direct observations.

### History Rows Carry The Event Time
----
RID: `req-grid-history-event-time`

Status: `In Development`

Every history row records the event time its version had, so that a search by event time can ask which versions of a node or edge had an event time in a window. Event time lives on the spine (`Entity.event_start`, `event_end`, `event_precision`, `req-grid-entity-event-time`), and the spine keeps no history, so without this a history row cannot say what the event time was at its version.

#### Status Details
Built in core (Issue# 1374 - tap, under Issue# 1284 - tap); In Development until the plugins regenerate their history migrations, the same convention as `req-grid-entity-spine-copies`. The three columns are declared on the history base every history model is built on (`HistoricalBatchRecord`, `tap_grid/history.py`) and set by the receiver that already sets the spine copies and the batch on each history row (`fill_history_row`, `tap_grid/spine_copies.py`). Core's history tables gain them in `tap_grid` `0024_history_event_time` and one migration in each of `tap_cares`, `tap_files`, `tap_viz` and `tap_web`; the `validation_sample` fixture plugin has its own. No typed table changes.

Every plugin's history tables change too, because every history model is built on the same base. The plugins regenerate their migrations once, in the base-model release (Issue# 1288 - tap), with the spine copies (`req-grid-entity-spine-copies` rule 19). A plugin whose migration is generated against an earlier core has history tables without the columns, and its first history write would fail on them, so boot refuses to start on it (rule 9; ruled Q73b, 2026-11-25). Until the fixture plugins release, core_ci pins their unreleased branches that carry the migration, as it did for the spine copies (Q73a).

Rows written before the migration hold no event time. With no field deployments (2026-11-13), a grid that needs them is reloaded, not backfilled.

What exists today (read on core main, 2026-11-25): `req-grid-history-time` (Proposed) names a source time `observed_at` on history rows. This requirement is that time, under the name `req-grid-entity-event-time` uses, as that requirement's Status Details said it would be when either was built.

#### Implementation

| Field on every history row | Type | Meaning |
| --- | --- | --- |
| `event_start` | timestamp with time zone, nullable, indexed | `Entity.event_start` as it was once the write that added the row was done. |
| `event_end` | timestamp with time zone, nullable | `Entity.event_end`, likewise. |
| `event_precision` | short text, nullable | `Entity.event_precision`, likewise. |

1. Every history row of a typed row, node or edge, carries `event_start`, `event_end` and `event_precision`: the event time the entity row holds once the write that adds the history row is done. The kind is not a fourth column: it is the `tap.time` entry of the history row's `spine_dimensions` (`req-grid-entity-spine-copies` rule 12).
2. The values are set when the history row is written, from the event time the write settled on, and not read from the typed row object or taken from any caller. For a save that is the event time `BaseModel.save` derived from the declared fields; for a partial save that stores none of them, the event time already stored; for a create under a given id, the event time the write pipeline derived and wrote on the entity row it created. The save holds them with the spine copies and the batch (`stash_history_copies`) for the receiver that fills the history row.
3. A history row written with no such values held (a path other than a save) takes them from the entity row as it stands in the same transaction, as the spine copies are taken.
4. A history model without the columns is left alone: the receiver sets them only where the history model has them, and fails nothing.
5. A retirement's final history row (`req-grid-entity-spine-copies` rule 13) carries the retiring row's event time as its entity row holds it, for the node and for every edge the retirement ends. A model-version migration's history row (`req-grid-entity-model-version`) carries the event time the entity row holds after the migration's write, where the migration state has the columns.
6. They are history-only. They are declared on the history base, not on the base model, so no typed table gains a column and no Python path writes them onto a typed row. They are not part of a type's fingerprint (`req-grid-entity-model-version`) or of the spine's (`req-grid-entity-spine-version`), which cover typed and entity columns only, so no version moves with them. They are not editable and are on no service, GRIFT or CRUD surface.
7. `event_start` is indexed on every history table, as it is on `Entity`. A window search over history uses the overlap test the grid publishes (`tap_grid.event_time.overlapping`, `req-grid-entity-event-time` rule 6) on the history model's own columns, unchanged. A composite index of `event_start` with `history_date` was considered and not chosen: the search this serves bounds event time and not transaction time; `history_date` already has its own index (django-simple-history's default), so a query that bounds both can combine the two; and the shape of the composable history queries is not settled (`req-grid-history-query`). Each index is paid on every history write, and every history table belongs to the app that owns its type, so an index added later is a migration in every plugin; one that fits a settled query shape is added then, not guessed now.
8. A history row written before the columns existed holds none, which reads as not recorded. Nothing backfills them.
9. Boot refuses to start while the history table of a registered type exists without any of the three columns, by the column gate that refuses a typed table without the spine copies (`req-grid-entity-spine-copies` rule 20), in the same `spine_columns` phase and before the first database write. Every history write of the type names the columns, so the instance would otherwise fail at the first write of that type. The refusal names each table, its app and the columns it lacks, and the remedy: regenerate the app's migrations against this core (the new migration depends on `tap_grid` `0024_history_event_time`; since the 0.6.0 reset, on `tap_grid` `0001_baseline`), raise the plugin's `requires_tap` and migrate. `manage.py spine_copies` lists the same tables and exits non-zero. A history table that does not exist is not this rule's, as for rule 20.

#### Development
Two alternatives were weighed on Issue# 1374 - tap. Copies on the base model, as with the spine copies, would add a column to every typed table as well as every history table, and triggers to keep them; that is only worth it if a database policy needs event time on the typed row. Deriving the event time at query time from the history row's own fields through the type's declaration needs no schema change, but cannot be indexed, breaks for a declaration that reads something other than the row's own fields, and has no answer for a version written under an older declaration.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-event-time-1 | Recorded At Create | Implemented | A node created through the service layer with a declared event time has one history row holding the entity row's `event_start`, `event_end` and `event_precision`. | `tap_grid/tests/test_history_event_time.py`: `TestStamping` |
| req-grid-history-event-time-2 | A Changed Event Time Is A New Row's | Implemented | An update that changes the field the event time is derived from adds a history row holding the new event time, and the row before it keeps the old one. | `TestStamping` |
| req-grid-history-event-time-3 | An Update Leaving It Carries It | Implemented | An update that changes another field adds a history row holding the event time already stored; an identical re-write adds no row. | `TestStamping` |
| req-grid-history-event-time-4 | No Event Time Is Empty | Implemented | A type declaring `NO_EVENT_TIME` writes history rows with all three columns empty. | `TestStamping` |
| req-grid-history-event-time-5 | Retirement Carries It | Implemented | Retiring a node with an event time writes a final history row holding the event time the entity row held at retirement. | `TestStamping` |
| req-grid-history-event-time-6 | Without A Stash, From The Entity Row | Implemented | A history row written with no values held by a save takes the event time from the entity row; a history model without the columns is filled without error. | `TestFallback` |
| req-grid-history-event-time-7 | History-Only | Implemented | Every history model has the three columns, declared as on `Entity`; no typed model has any of them. | `TestColumns` |
| req-grid-history-event-time-8 | Window Search | Implemented | `overlapping` filters a history model by event time and returns exactly the versions whose event time may fall in the window; `event_start` is indexed on every history table and a window query can use the index. | `TestWindowSearch` |
| req-grid-history-event-time-9 | Model-Version Migration Carries It | Implemented | The history row a model-version migration writes holds the event time the entity row holds after the migration. | `TestVersionMigration` |
| req-grid-history-event-time-10 | A History Table Without The Columns Refuses The Boot | Implemented | With a registered type whose history table lacks an event-time column, boot aborts at the `spine_columns` phase before `auth` with a message naming the history table, its app, the missing column and the remedy (`tap_grid` `0001_baseline` since the 0.6.0 reset, `requires_tap`), and `manage.py spine_copies` lists the table and exits non-zero; with every history table complete, the gate passes. | `TestBootGate` |

#### Future
A composite or range index for a settled query shape (`req-grid-history-query`).

### Revision Metadata
----
RID: `req-grid-history-version`

Status: `Implemented`

Canonical entities should carry a lightweight revision counter that increments on each canonical mutation. This is revision metadata for the object's lifecycle, not the source of truth for historical reconstruction.

#### Status Details
Proposed for early inclusion because it is cheap to add now and will be useful later for debugging, UI, and cache coordination.

#### Implementation
The revision metadata contract is:

1. `Entity.version` starts at `1` on creation.
2. The version increments on every canonical persisted mutation, including tombstone/delete transitions.
3. The version counter is updated through the service layer as part of normal writes.
4. The version counter does not replace history rows; point-in-time reconstruction reads the history rows.
5. **Invariant (Proposed, owner ruling 2026-11-25):** for every history-tracked entity, the count of its history rows equals `Entity.version`, and a time-travel ordinal, version N, is the Nth of that entity's history rows ordered by `history_id` alone, never by `history_date`. A writer that would break this is fixed to keep it; no version column is added. A pin names the history row itself by its `history_id`, as run configurations do for runs and arming (`req-tap-cares-runconfig-model` in `tap_cares/specs/spec-tap-cares-run-configuration.md`).
6. **History is append-only (Proposed, owner ruling 2026-11-25).** Nothing deletes or prunes history rows, nothing backdates one, and every write path takes the entity's row lock before its history insert, so `history_id` order is that entity's append order. The case to verify first is a spine-only change: a re-import that changes only `name` or `dimensions` (`req-grid-entity-batch-pointers-9`, Issue# 1382 - tap).

#### Development
This gives TAP a cheap monotonic "what revision is this object at?" capability without forcing history to depend on it. It should be treated as helpful metadata, not temporal truth.

Delete lifecycle semantics, including tombstoning and `deleted_at`, are owned by `spec-grid-service-delete.md`. History builds on that delete contract and records the final tombstone transition as part of the object's timeline.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-version-1 | Version Starts At One | Implemented | Canonical entities begin at version `1` when first created. | `Entity.version` default=1 |
| req-grid-history-version-2 | Version Increments On Mutation | Implemented | Every canonical mutation, including delete/tombstone, increments the entity's version. | `F("version") + 1` in BaseModel.save() and tombstone path |
| req-grid-history-version-3 | Version Is Metadata Not Truth | Implemented | Historical reconstruction does not rely on the version counter as the authoritative source of prior state. | |
| req-grid-history-version-4 | History Count Equals Version | In Development | For every history-tracked entity, its history-row count equals `Entity.version`, and the row at 1-based position *n* in `history_id` order is version *n*. | Rule 5. |
| req-grid-history-version-5 | Guard Across All Tracked Types | In Development | A guard test writes each history-tracked type through every write path (create, patch, replace, tombstone, GRIFT re-import) and fails on any entity whose history-row count differs from `Entity.version`. | `tap_grid.history_invariant.history_drift` is the check; so far it runs over `run_configuration` (every path) and `panel`. The sweep over every tracked type is still to come. |
| req-grid-history-version-6 | Spine-Only Change Keeps It | In Development | A re-import that changes only the spine `name` or `dimensions` leaves history-row count equal to `Entity.version`. | `req-grid-entity-batch-pointers-9`, Issue# 1382 - tap. The dimensions-only re-import is tested on `run_configuration`; name-only waits on #1382. |
| req-grid-history-version-7 | No Pruning | In Development | No code path deletes or prunes history rows: simple_history's `clean_duplicate_history` and `clean_old_history` commands are refused, and deleting a history row that a pin references is refused. | Rule 6. The two commands are refused (`tap_grid/management/commands/`); the pin rule lands with the run pins (cares-config P2). |
| req-grid-history-version-8 | No Backdating | In Development | No `_history_date` or custom history date is set anywhere in core or plugins, and a guard fails any history row dated earlier than the previous row of the same entity. | Rule 6. |
| req-grid-history-version-9 | Lock Before History Insert | Proposed | Every write path, bulk and population paths included, takes the entity row lock before its history insert; two concurrent writes to one entity leave history rows whose `history_id` order matches their commit order. | Rule 6. |

#### Future
- **Backlog (owner ruling 2026-11-25):** assert that each history id sequence has `CACHE 1` and that no write supplies an explicit `history_id`; tie-safe wrappers around simple_history's date-based `as_of`, `prev_record` and `next_record`; carrying `history_id` pins verbatim on export and import. A stamped version column with a unique (entity, version) constraint comes back only if a version must survive moving between databases, run as its own fleet wave.

If version metadata proves useful in APIs and the viewer shell, TAP may later expose it through response metadata or badges without changing history semantics.

### History Scope Configuration
----
RID: `req-grid-history-scope`

Status: `Proposed`

History should remain configurable per model and edge type so TAP can selectively apply it where it adds value and control retention depth independently from FLIP and perspective policy.

#### Status Details
History policy remains its own concern even though the implementation may currently rely on model-level configuration surfaces. This requirement defines the policy concept without tying it to FLIP configuration.

#### Implementation
History scope configuration should support:

1. Whether history is enabled for a model/edge type.
2. Revision-count retention policy.
3. Time-based retention policy.
4. Future expansion to finer-grained inclusion rules if needed.

The implementation does not need to deliver all retention automation in the first pass, but the policy surface should be explicit and owned by TAP rather than hidden in backend defaults.

#### Development
Selective enablement matters because not every graph object needs equal temporal depth. A policy surface keeps history practical without forcing the entire grid into one retention posture.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-scope-1 | Explicit Enablement | Proposed | History policy includes an explicit enabled/disabled switch per model or edge type. | The per-model switch is built as `req-grid-history-optout`; per-edge-type, per-app and grid-wide switches are not. |
| req-grid-history-scope-2 | Retention Policy Surface | Proposed | History policy exposes revision-count and/or time-based retention settings even if cleanup automation is deferred. | |
| req-grid-history-scope-3 | Independent Policy | Proposed | History retention and enablement can differ from FLIP and perspective policy for the same model type. | |

#### Future
If the time-dial UI becomes central to the product, TAP may eventually need a more explicit "historical visibility" policy layer in addition to raw retention policy.

### Per-Model History Opt-Out
----
RID: `req-grid-history-optout`

Status: `Implemented`

A concrete node type may declare that TAP keeps no change history for it. History stays on by default; opting out is a per-type declaration in the type's own class body, and it removes the type's history table entirely rather than leaving an empty one.

#### Status Details
Built as the per-model slice of `req-grid-history-scope` (its `-1` switch, for node types only). Retention policy, per-edge-type enablement, and per-app or grid-wide settings stay with `req-grid-history-scope` and remain Proposed.

The cost it answers (measured, against a plugin declaring several hundred generated node types): `inherit=True` on the abstract base gives every concrete type a second table, so a plugin with N types migrates 2N tables, and every install pays it at boot.

#### Implementation
**Declaration.** `BaseModel.TRACK_HISTORY: ClassVar[bool] = True`. A subclass sets it to `False` in its class body, the same idiom as `INTERNAL_ONLY`. It is inherited like the other ClassVars, so an abstract intermediate can set it for a subtree. A value that is not a `bool` is refused at class creation (`ImproperlyConfigured`), because it decides whether a table exists.

**Record** (ruled aws-build Q82c, approved Q83, 2026-11-17). `EntityType.track_history` (`BooleanField`, default `True`, indexed) records the declaration in the type catalog, so an operator, the admin and any catalog reader can see which types keep no history without importing classes. It is a record, never a second source: registration stamps it from the class in the same `update_or_create` that stamps `name`, `icon`, `description` and `kind` — `TapPluginConfig._register_types_from_manifest` writes `getattr(cls, "TRACK_HISTORY", True)` for each manifest model, core's own `search` registration in `tap_grid/apps.py` writes `Search.TRACK_HISTORY`, and every edge type is written `True` because all edge types share the one `Edge` history table. Because the stamp runs on every load, flipping the flag moves the row at the next boot. The declaration stays on the class because simple-history decides at class definition and the migration generator reads the class; a database row can do neither.

**Agreement** (Q82c, Q83). `tap_grid.history.history_agreement_problems()` compares, for every node type in the entity-model registry, the class's `TRACK_HISTORY`, its `EntityType.track_history` (when a row exists: the registry and the catalog are different populations, so a missing row is not a disagreement), and whether a `Historical<Type>` model exists (`is_history_enabled`). It returns each type where any pair disagrees, naming the pairs (`class vs model`, `row vs class`, `row vs model`). It runs in a core test over every loaded type, and as the `grid.history_agreement` readiness probe. The probe is **not critical**: every consumer that acts on history asks the class-built answer and degrades explicitly with `HistoryNotTracked`, so a disagreement misdescribes a type in the catalog without leading a consumer to a wrong answer, and an absent history table is already `grid.tables`' critical failure. A disagreement turns the verdict `degraded` and names the types. If a consumer ever decides behaviour from the row, this ruling must be revisited.

**Visibility** (Q82c, Q83). `validate_plugin` at the loads level lists, under the check `history-opt-outs`, each of the plugin's node types whose class declares `TRACK_HISTORY = False`, as an **info** message and never a warning: opting out is the owner's decision, and plugin conformance runs `--strict`, which promotes warnings to failures.

**Mechanism** (read: django-simple-history 3.13 `HistoricalRecords.finalize`). The base declares `history = TapHistoricalRecords(get_user=..., inherit=True)`. simple-history builds each `Historical<Type>` model in `finalize`, on the concrete subclass's `class_prepared` signal, and offers no per-subclass exclusion for an inherited manager. `TapHistoricalRecords.finalize` returns before the stock body for a subclass whose `TRACK_HISTORY` is false, so that type gets no history model, no migration-state model, no `history` descriptor, no `simple_history_manager_attribute`, and no save/delete signal handlers. Every other sender runs the stock `finalize` untouched, which is why a type that does not opt out keeps exactly its prior history model and `makemigrations` reports no change.

**What an untracked type loses.** Prior field values: TAP can no longer say what the row looked like before its last change, who made an individual field change outside a batch, or when a value changed between two batches. `history_user` and `history_change_reason` have no row to sit on.

**What it keeps** (read: `Entity`, `BaseModel`, `BatchEvent`). The spine and the batch record are not history and are untouched: `Entity.version`, `created_at`, `updated_at`, `deleted_at`; the row's `batch_id` and `flip_map` (which batch last set each provenance-tracked field); and one `BatchEvent` per operation with its type, timestamp, actor and batch. An untracked type still answers who, when, through which batch and by which operation; it does not answer from what to what. A tombstone already writes no typed history row (Issue# 570 - tap), so retirement loses nothing further.

**When opting out fits.** A type whose rows are re-observed from a source on a schedule, so that its current state is always re-collectable and its prior states are mostly re-observation churn (Issue# 322 - tap). It does not fit where the grid itself is the only record of a past value — analyst-asserted data, configuration whose change over time is the question being asked (who opened this rule, when did this policy widen), or anything a time-dial or "what changed" view must answer. The owning plugin decides per type; the platform default stays on.

**Consumers and how each degrades** (grepped across core and installed plugins for `.history`, `history_user`, `Historical*`, `is_history_enabled`, `get_historical_records`, `simple_history`):

| Consumer | Behaviour for an untracked type |
| --- | --- |
| `HistoryService.raw_records()` / `get_historical_records()` | Raises `HistoryNotTracked` ("no history for this type"); `is_enabled()` is `False`. Never returns an empty timeline, which would read as "never changed". |
| `grid_tables.history_tables()` (ORM read backstop) | Names no history table for the type; the type's own table stays read-guarded. |
| `purge_node` and the GRIFT sweep-purge | Skip the history sweep: both already guard on the type having a `history` manager, which an untracked type lacks; the purge of the row, spine, touching edges and `BatchEvent`s is unchanged. |
| Admin | Only `Batch` uses `SimpleHistoryAdmin`, and core types keep history (`-7`). |
| GRIFT export / import | Neither carries history today (export declares the history lane not included; import discards it). |
| Batch actor (`get_history_user`) | Independent of history tables; batches and `BatchEvent`s still record the actor. |
| History panel, composable queries, time-travel reconstruction | Not built. When built, each must check `is_history_enabled` and present "no history for this type"; time-travel must report an untracked row updated after the cutoff as not reconstructable, never return its current state as the past. |

**Migration consequence.** Flipping the flag changes the owning app's next migration. `True → False` generates a `DeleteModel` for `Historical<Type>`: the recorded history of that type is dropped, irreversibly. `False → True` generates a `CreateModel`: the table starts empty and nothing is backfilled. The migration belongs to the plugin that owns the type, and a plugin generating it against a newer core than its floor must check its core dependency.

**Scope.** Node types only. Edges share one `Edge` table across every edge type, so a per-edge-type opt-out cannot be a table decision and is not offered; an untracked node's edges keep their history.

#### Development
The alternative, removing `history` from the base and registering per concrete class, would have touched every app's migration state to gain nothing the `finalize` override does not give. A Meta option was rejected because `BaseModel.Meta` is inherited by explicit `class Meta(BaseModel.Meta)` and Django refuses unknown Meta keys; a ClassVar matches `INTERNAL_ONLY` and `DEFAULT_DIMENSIONS`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-optout-1 | Default On | Implemented | `BaseModel.TRACK_HISTORY` is `True`; a type that does not declare it has a history manager and a `Historical<Type>` model, and introducing the mechanism produces no migration change for core or the default plugin set. | `makemigrations --check` clean |
| req-grid-history-optout-2 | No History Model | Implemented | A type declaring `TRACK_HISTORY = False` has no `Historical<Type>` model in the app registry or the migration state, no `history` attribute, and no history save/delete signal handlers. | |
| req-grid-history-optout-3 | Declaration Shape | Implemented | The declaration is a `bool` ClassVar, inherited through abstract intermediates; a non-`bool` value is refused at class creation. | |
| req-grid-history-optout-4 | Explicit Degradation | Implemented | Every built history consumer handles an untracked type explicitly: the history service raises `HistoryNotTracked` instead of returning empty, the read backstop names no history table, and purge and sweep-purge skip the history sweep without error. | Unbuilt consumers carry the same obligation (table above). |
| req-grid-history-optout-5 | Migration Consequence | Implemented | Opting out removes the history model from the migration state, so the owning app's next migration drops the history table (data loss); opting back in creates an empty one. | |
| req-grid-history-optout-6 | Spine Still Answers | Implemented | Writes to an untracked type through the service layer and GRIFT succeed, and the spine and batch record still carry version, timestamps, tombstone, `batch_id`, `flip_map` and per-operation `BatchEvent`s with actor. | |
| req-grid-history-optout-7 | Core Types Keep History | Implemented | `Edge`, `Batch`, `Dimension`, `Search` and `Keystone` keep history. | Edge history is shared across all edge types |
| req-grid-history-optout-8 | Recorded On EntityType | Implemented | `EntityType.track_history` (default `True`) is stamped from the class by every registration writer in the same `update_or_create` as `name` and `kind`: `getattr(cls, "TRACK_HISTORY", True)` for manifest models and core's `search`, `True` for every edge type. The class remains the authority. | Ruled aws-build Q82c, approved Q83 (2026-11-17) |
| req-grid-history-optout-9 | Agreement Check | Implemented | `history_agreement_problems()` reports every registered node type whose `TRACK_HISTORY`, `EntityType.track_history` (if a row exists) and `Historical<Type>` presence disagree, naming the disagreeing pairs. A core test asserts it is empty for the loaded types, and the `grid.history_agreement` readiness probe reports it, non-critical (verdict `degraded`). | Q82c, Q83; non-critical because no consumer decides from the row |
| req-grid-history-optout-10 | Validator Lists Opt-Outs | Implemented | `validate_plugin` (loads level) lists the plugin's node types declaring `TRACK_HISTORY = False` under `history-opt-outs` as info, never warning, so `--strict` conformance does not fail on an owner's decision. | Q82c, Q83 |

#### Future
Retention policy and per-app or grid-wide defaults remain under `req-grid-history-scope`. If re-observation stops creating history versions (Issue# 322 - tap), the cost case for opting out a re-collected type weakens on storage but not on migrate time, which scales with the number of tables, not rows.

### Every Field Reaches History
----
RID: `req-grid-history-fields`

Status: `Implemented`

Every field of a model that keeps history is recorded in its history model; a field whose name the history model defines itself is refused at boot and by the plugin validator.

#### Rationale
django-simple-history builds each `Historical<Type>` by copying the model's fields, then overwriting them with its own attributes (`HistoricalRecords.get_extra_fields`: `instance`, `instance_type`, `next_record`, `prev_record`, `revert_url`, `history_object`, the `history_*` columns). The history base `HistoricalBatchRecord` adds `batch_id`, `event_start`, `event_end` and `event_precision`. A model field with one of these names gets no column of its own on the history model, or its column holds the builder's value. Nothing errors, and makemigrations stays clean. The library documents the names, and its only remedy is renaming the field. An Anchore field named `instance` was lost from history this way and caught by hand before it shipped (Issue# 1743 - tap).

A table prefix would not help: the collision is between attribute names on the generated class, not between tables. A hand-kept list of names would drift with the library. So the check reads the built classes.

#### Explanation
`tap_grid.history.history_field_problems()` takes every installed model with a history model. It compares the model's concrete fields with the history model's concrete fields, and with `history_reserved_names(model)`, the names the live builder defines for that model plus the history base's columns. A field is a problem when the history model has no column of its name, or when the history model defines that name itself. Fields are compared by column name (`attname`), so a foreign key's `_id` column is compared as the column it is: a foreign key named `batch` collides with the history base's `batch_id`. A field the history manager excludes on purpose (`excluded_fields`) is not a problem. `BASE_HISTORY` (`tap_grid.models`), the one builder in TAP, records each history model it builds in a registry outside the class (`history_builder()`), so the record can never shadow a field. The reserved names are checked only for a model it built. A field named as the history manager itself (`history`) hides the manager and is reported. A history model another builder made is checked for missing columns, which does not depend on the builder, and is not refused for using that builder. The manager is found by the attribute simple-history records on the model, not by the name `history`. The boot check `tap_grid.E007` and `validate_plugin`'s `history-fields` check both report from it. Boot runs `migrate` or `migrate_from_models` without `--skip-checks` (`docker/entrypoint.sh`), and both run the system checks before migrating, so an E007 aborts the boot.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-fields-1 | Comparison Of Built Classes | Implemented | `history_field_problems()` reports, for a model with a history model, each concrete field whose column the history model lacks (`missing`). For a history model `BASE_HISTORY` built, it also reports each field whose name or column name `history_reserved_names(model)` contains (`reserved`). Each report names the model and the history model. A model with no history model, and a field in the history manager's `excluded_fields`, are not reported. The reserved names are read from the builder, not listed, from copies of its fields. A history model another builder made is checked for missing columns only. | `tap_grid/tests/test_history_fields.py` |
| req-grid-history-fields-2 | Boot Refuses | Implemented | The system check `tap_grid.E007` is an Error for each problem, so `manage.py check`, and the `migrate` or `migrate_from_models` that boot runs, fail. With the models core and the default plugin set install, it reports none. | |
| req-grid-history-fields-3 | Validator Refuses | Implemented | `validate_plugin` (loads level) fails `history-fields` for a plugin whose node type has a problem, naming it, and passes with an info line otherwise. | |
| req-grid-history-fields-4 | Names Documented | Implemented | The add-model skill's field gotchas name the reserved names and point at the checks. | |

### Re-Observation Is Not A Change
----
RID: `req-grid-history-reobservation`

Status: `In Development`

An object has three states with respect to any write pass: **changed**, **re-observed unchanged**, and **not observed**. History records the first. The second leaves no history row and no new version; it is recorded on the spine (`req-grid-entity-batch-pointers`) and in the batch's own record of what it observed.

#### Status Details
In Development. The classification and everything that reads it on the typed row and the batch are built (Issue# 322 - tap): `tap_grid/write_classification.py` and `_execute_write_pipeline` in `tap_grid/services/_impl.py`, with the GRIFT importer passing the envelope's spine values into the operation and the pipeline comparing them with the stored spine under the target's row lock (`spine_delta` in `tap_grid/write_classification.py`). The spine record of a re-observation is built with `req-grid-entity-batch-pointers` (Issue# 323 - tap): an unchanged operation moves `last_observed_batch_id` and `last_observed_at` on the entity row and nothing else, beside the batch's `observe` event.

Before this (run on core main, 2026-11-21, against a neutral fixture type), every write produced one typed history row and one `Entity.version` increment, whether or not anything changed. An identical GRIFT re-import wrote a row whose only differences from the previous row were `batch_id` and `flip_map`. On an instance collecting a real source on a ten-minute schedule this was measured at one history row per configuration object per pass (Issue# 322 - tap).

As built, "the object's spine `name` differs" in rule 2 means the name or natural key the model derives differs after the write, or a spine value the caller writes itself in the same batch differs (the GRIFT envelope's `name` and `dimensions`). A stored spine name that already disagrees with what the model derives, with nothing else different, is not a change: an unchanged re-observation no longer repairs it.

#### Implementation
1. The write pipeline classifies each update-shaped operation (patch, replace, keep-absent replace, and the GRIFT import of an existing object) as **changed** or **re-observed unchanged**, from the comparison `req-grid-flip-change` defines.
2. An operation is **changed** when any service-writeable value differs after the write, when any field is asserted for the first time (`req-grid-flip-change` rule 4), or when the object's spine `name` or `dimensions` differ. Everything else is **re-observed unchanged**.
3. A re-observed-unchanged operation does not save the typed row. It therefore writes no history row, does not increment `Entity.version`, does not move `Entity.updated_at`, and moves no FLIP entry.
4. A changed operation behaves as today: one history row, one version increment (`req-grid-history-version`, `req-grid-service-batch-occ` single-bump). This holds for a spine-only change as well: the typed row is saved and gains one history row even though no typed value differs, so every version keeps exactly one history row to carry its provenance.
5. The classification is made once per operation. FLIP, history, the version counter, the spine pointers and the batch's record of the operation all read that one result; none re-derives it.
6. A write that carries `entity_expected_version` is still checked against the stored version before classification, so a stale writer is refused whether or not its payload would have changed anything.
7. The operation still succeeds and still reports the object in its result. Callers cannot tell from success alone which state applied; the result says which (`WriteResult.state`: `changed` or `unchanged`).
8. `req-grid-history-version` rule 2 ("increments on every canonical persisted mutation") stays true: a re-observation persists no mutation.
9. The batch records a re-observed-unchanged operation as an `observe` event (`req-grid-service-batch-event`), where a changed one records `update`. Everything that reads a batch's events as proof of what it saw reads `observe` beside `create`, `update` and `link`.
10. Everything a save would do to the values happens before the classification, for every update-shaped operation: the model's write hook (`BaseModel.prepare_for_write`, where a model normalises or derives a stored value), field and record validation, and an edge's property schema. An operation found unchanged has therefore skipped no check and lost no derived value. The comparison covers every column the typed row stores, system-managed fields excluded, so a value the hook derives off the service-writeable surface still makes the operation a change.
11. The classification is made on the complete operation under the target's row lock. A caller that also writes spine values for the target in the same batch (the GRIFT envelope's name and dimensions) hands those values to the operation; the pipeline, not the caller, compares them with the stored spine, and the caller's write of them happens in the same transaction, under the same lock.

#### Development
"What changed since last week" reads history. While re-observation is recorded as change, the answer is "everything, on every pass". The fix is in the write path and not in compaction, because a version run that is later compacted has already moved every FLIP entry and every `updated_at`.

A source field that really does differ on every pass (a scan timestamp written into the payload) is a change and is recorded as one. Suppressing it is the source's decision, not the grid's.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-history-reobservation-1 | Identical Re-Import Leaves No Row | Implemented | Importing the same object twice in two batches leaves one history row, `Entity.version` at 1 and `Entity.updated_at` unmoved. | `tap_grid/tests/test_write_classification.py`: `test_identical_reimport_leaves_no_row` |
| req-grid-history-reobservation-2 | One Change, One Row | Implemented | A later import that changes one field adds exactly one history row and one version, and the row differs from its predecessor in that field and in provenance only. | `tap_grid/tests/test_write_classification.py`: `test_one_change_one_row` |
| req-grid-history-reobservation-3 | Same-Value Patch Leaves No Row | Implemented | `patch_node` and `replace_node` sending only stored values add no history row and no version. | `tap_grid/tests/test_write_classification.py`: `test_same_value_write_leaves_no_row` |
| req-grid-history-reobservation-4 | Spine-Only Change Is A Change | Implemented | A re-import that changes only the envelope `dimensions` is classified changed: the version increments once, exactly one typed history row is added, and the spine pointers move. | The version, the one history row and the `update` event are built (`tap_grid/tests/test_write_classification.py`: `test_spine_only_change_is_a_change`). The spine pointers move with it (`tap_grid/tests/test_entity_batch_pointers.py`: `TestSpineSyncCounted`). |
| req-grid-history-reobservation-5 | First Assertion Is A Change | Implemented | The first explicit `null` on a field with no FLIP entry adds one history row and one version; repeating it adds none. | `tap_grid/tests/test_write_classification.py`: `test_first_assertion_is_a_change_and_its_repeat_is_not` |
| req-grid-history-reobservation-6 | Stale Writer Still Refused | Implemented | An unchanged payload carrying a stale `entity_expected_version` is refused with `entity_version_conflict`. | `tap_grid/tests/test_write_classification.py`: `test_stale_writer_is_still_refused` |
| req-grid-history-reobservation-7 | Result Names The State | Implemented | The operation's result distinguishes changed from re-observed unchanged. | `tap_grid/tests/test_write_classification.py`: `test_result_names_the_state` |
| req-grid-history-reobservation-8 | Edges Included | Implemented | The same rules hold for edge replace and for an edge re-imported unchanged. | `tap_grid/tests/test_write_classification.py`: `test_edge_replace_follows_the_same_rules`, `test_edge_reimported_unchanged_leaves_no_row` |
