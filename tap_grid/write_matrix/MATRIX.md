# The write matrix

A matrix of test cases for the write path's buffering, threading and parallel-processing work
(Issue# 1600 - tap), ordered from the situations most likely in real use to the rare ones. One row is
one scenario, and every scenario is data: a `<family>.matrix.toml` file validated against
`tap_grid/write_matrix/matrix.schema.json`. The tables below list those scenarios, and a test fails
when a table and the files differ on which scenarios exist or on their status. The corpus is
specified by `req-grid-service-batch-matrix` in `tap_grid/specs/spec-grid-service-batch.md`.

Three areas:

- **A. The buffered per-operation write engine** (built). `req-grid-service-batch-setbased` rules 15,
  16 and 18 in `tap_grid/specs/spec-grid-service-batch.md`. 54 scenarios, all run.
- **B. Parallel import inside a run**, `ctx.submit_grift_batches` (not built).
  `req-tap-cares-collector-parallel` in `tap_cares/specs/spec-tap-cares-collector.md`.
  15 scenarios, all pending.
- **C. Cancel and deadline during a run** (spec merged, build in progress).
  `req-tap-cares-cancel-parallel-import` and `req-tap-cares-cancel-threads` in
  `tap_cares/specs/spec-tap-cares-run-cancel.md`. 9 scenarios, all pending.

## The shape, and where it comes from

TAP has built this twice before, and the matrix takes one half from each.

- **The corpus shape** is the batch playground's and the cascade corpus's
  (`tap_grid/batch_corpus/`, `tap_grid/cascade_corpus/`): scenarios are data files with a schema; a
  loader refuses a file that does not fit; a hand-authored expectation must agree with an independent
  reference model at load, before any database work; one pytest case runs per scenario through the
  public surface only; and a scenario that waits on something carries `pending` naming what it waits on.
- **The matrix shape** is the scheduler fault matrix's
  (`tap_cares/tests/test_scheduler_fault_matrix.py` on `tap_cares/tests/scenario_kit.py`): name the
  dimensions a write varies along, state what must hold under each, and choose coverage from the likely
  cases outward instead of accumulating tests.

## Area A: what every scenario asserts

The core assertion is differential. Each scenario is run twice from the same starting grid, once with
`TAP_GRID_WRITE_ENGINE=per_row` (the unbuffered pipeline, the reference) and once with `auto`, and:

1. **Results.** Every call reports the same thing: success, each operation's result and state, its
   error codes and its warnings.
2. **Readings.** Every hook or receiver a scenario gives a type records what it could read of the grid
   when it ran (the run's events in order, each object's history row count, each object's stored
   collection window). Both engines must record the same readings.
3. **Rows.** The same rows are left in every table the scenario can touch: batch events in order per
   batch, the spine (version, liveness, batch pointers, collection window, dimensions), the typed rows,
   each object's history rows in order, the edges, and the batch rows. Generated ids and write-time
   timestamps are left out. The count of entities and events added to the whole grid must also match.

Two engines can be wrong the same way, so the reference run is also held to a **hand-authored
expectation** (one token per operation: `create`, `update`, `observe`, `link`, `delete`, `unlink`,
`noop`, `fail:<code>`), and that expectation is held to the **reference model**
(`tap_grid/write_matrix/model.py`) when the file is loaded. The model also says which objects must be
live, retired or absent afterwards and at what version, and the reference run is checked against that.

What each engine says about itself differs by design, so it is left out of the comparison and checked
apart. A `per_row` run reports `engine_reason` `forced` and records
`metadata["write_engine"] = {"engine": "per_operation", "reason": "forced"}` on its batch row. An
`auto` run that nothing kept unbuffered reports no reason and records none. A receiver on the
batch-event model makes the `auto` run report and record `receiver:<name>`. A hook or a receiver on
one type (its typed row, the spine row or its history row) keeps that type's operations unbuffered
and does not change the batch's reason.

Everything goes through `tap_grid.services.write_batch`, `tap_grid.grift.grift_import` and the
`TAP_GRID_WRITE_ENGINE` setting. Nothing reads the write buffer, whose internals are still moving.

## Area A: the dimensions crossed

| Dimension | Value | Scenarios |
| --- | --- | --- |
| Verb | create_node / create_edge | A-01, A-05, A-06, A-07, A-10, A-18, A-21, A-22, A-25, A-28, A-29, A-34, A-41, A-43, A-44, A-45, A-46, A-48, A-50, A-54 |
| Verb | patch_node, changed and unchanged (observe) | A-02, A-03, A-05, A-06, A-07, A-08, A-09, A-10, A-11, A-13, A-14, A-15, A-16, A-17, A-18, A-19, A-20, A-21, A-22, A-23, A-25, A-26, A-27, A-29, A-33, A-35, A-37, A-40, A-41, A-48, A-49, A-51, A-52, A-53, A-54 |
| Verb | replace_node (reset and keep) | A-04, A-11 |
| Verb | delete_node / delete_edge | A-05, A-06, A-07, A-12, A-22, A-35, A-41, A-44, A-53 |
| Verb | delete_node with cascade=contained | A-07 |
| Target | one object named by two or more operations of a batch | A-08, A-09, A-10, A-11, A-12, A-16, A-19, A-20, A-21, A-22, A-23, A-25, A-27, A-33, A-37, A-41, A-54 |
| Type | a save receiver on a type in the batch | A-18, A-20, A-22 |
| Type | a hook override on a type in the batch | A-19 |
| Type | a receiver on the batch-event model, the spine model or a history model | A-21, A-23, A-54 |
| Window | collection windows stated (one, several, none, late, malformed) | A-13, A-14, A-15, A-16, A-17, A-18, A-19, A-35, A-40, A-51 |
| Failure | validation, missing target or version conflict at an operation | A-24, A-25, A-26, A-27, A-31, A-36, A-52 |
| Failure | event insert (a row, or the bulk statement alone) | A-29, A-30, A-31, A-32, A-38, A-42, A-46, A-47 |
| Failure | history insert | A-32, A-33 |
| Failure | pre-commit consistency phase | A-28, A-37 |
| Dry run | dry_run=True | A-34, A-35, A-36, A-37, A-38 |
| Size | batch across the bind-parameter chunk boundary | A-39, A-40, A-41, A-42, A-45 |
| Caller | grift_import | A-43, A-44, A-45, A-46, A-47 |
| Writers | two transactions, different objects or a shared endpoint (no wait) | A-48, A-50 |
| Writers | two transactions, the same object (one waits on the other's row lock) | A-49, A-51, A-52, A-53 |

## Area A: the buffered write engine

| Id | Area | Situation | How likely, and why | What must hold | Status | Serves |
| --- | --- | --- | --- | --- | --- | --- |
| A-01 | A | a first load: nodes of two types and the edges between them, every target distinct | Common. Every collector's first run against a source is this batch, and it is the shape the buffer was measured on (Issue# 1443 - tap). | The events are held to the end and written once; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-02 | A | a re-load that finds everything unchanged | Common. A scheduled collector re-reads the same source every run; most runs change nothing, and each object is an observe event and a stamp. | Every operation reports unchanged; no version moves and no history row is added; the observed pointers and events equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-03 | A | a re-load with a few changes among unchanged objects, and one new object | Common. The usual non-empty run: a handful of hosts changed, one appeared, the rest are as they were. | Changed, unchanged and created operations interleave in one buffer and land in operation order; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-04 | A | a re-load by replace: the same payload, a changed payload, a payload that omits a stored field, and one that keeps it | Common. GRIFT upserts and most collectors write whole objects, so replace is the verb a re-load usually carries. | An identical replace is an observation; an omitted field resets to its default and is a change, unless the replace keeps absent fields; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-05 | A | an object dropped between creates | Common. A source stops reporting a host; the collector's batch carries the removal beside the new and re-seen objects. | The buffer is written before the delete, so the delete's event lands after the events of the operations before it; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-06 | A | a node retired with live edges, and an edge retired on its own | Common. A dropped host takes its relationships with it, and a relationship can end while both ends stay. | The node's edges end with it, each with its own unlink event after the buffered events; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-08 | A | an object created and then patched in the same batch | Common. Collectors that build an object in two passes (inventory, then detail) write it twice in one batch. | The patch flushes the buffered create first; each history row holds its own operation's values; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-09 | A | an unchanged observation followed by a changed patch of the same object | Common. Two source records for one object in one batch, the second carrying the newer value; the differential corpus names this shape. | The observe stamp is written before the changed save that writes the same spine columns; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-10 | A | an edge onto nodes with buffered writes, then a patch of each endpoint | Common. Nodes and the edges between them usually travel in one batch, and a later record often refines an endpoint. | The edge reads the endpoints the batch created; the endpoint patches flush first; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-13 | A | a first load and an unchanged re-load, every object read in one window per batch | Common. A collector that states collection time states one window per fetch, shared by everything the fetch returned. | The window is on each event and each spine row; the re-load's stamps carry the newer window; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-14 | A | an unchanged re-load whose objects were read in three different windows, and one with none | Common. A paged or per-region fetch gives each page its own window, and some objects come from a call that states none. | Each stamp carries the window of its own operation, or empties the stored one when none is stated; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-18 | A | a type with a post_save receiver, written among plain types | Common. Core's run types carry save receivers, and a plugin may connect one to any of its types; mixed batches are normal. | At each of its saves the receiver reads every earlier operation's event, history row and window, and its own operation's history row; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-19 | A | a type that overrides a hook, whose hook reads what earlier operations wrote | Common. Types with a whole-record check (a duplicate-name rule, a configuration that finds its own edge) override validate or clean and read the grid from it. | The hook reads every earlier operation's event, history row and stored window; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-20 | A | a type with a pre_save receiver, as core's run types have | Common. The two run checks tap_cares connects are pre_save receivers on every run type, so every run row written through a batch takes this path. | The receiver runs before its row is written and reads what the unbuffered pipeline had written by then; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18`, `req-grid-service-batch-setbased-21` |
| A-24 | A | a validation failure in the middle of a batch, then the corrected batch | Common. One malformed record in a collector's batch is the most frequent failure there is, and the collector's next run sends the fix. | The results end at the failing operation, nothing of the batch stays, and the corrected batch commits; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-25 | A | a validation failure at the first operation, and one at the last | Common. The same malformed record, at the two ends of the buffer: nothing pending, and everything pending. | At the first operation nothing was buffered; at the last, the whole buffer is written before the failure is reported and then rolled back; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-26 | A | a patch of an object that does not exist, after buffered writes | Common. A collector patches by an id it remembered from an earlier run, and the object has since been purged or never landed. | The failure is not_found on that operation and nothing of the batch stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-34 | A | a dry run of a clean batch, then the same batch for real | Common. Validate-then-commit is how the editor surfaces and careful callers use the service layer. | The dry run reports every operation and leaves no row, event or batch; the real run then commits; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-35 | A | a dry run over a loaded grid: observations, a change and a delete, all rolled back | Common. A dry run of a re-load is how a caller asks what a batch would change. | The stamps, events, history row and tombstone the dry run wrote are all rolled back; the grid is as the first batch left it; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-36 | A | a dry run that meets a validation failure | Common. Finding the malformed record is what a dry run is for. | The failure is reported on its operation exactly as a real run reports it, and nothing is left; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-39 | A | batches of one fewer than a chunk, exactly a chunk, and one more than a chunk | Common. Real collector batches run to thousands of operations, so every large batch crosses the boundary somewhere. | Every event is written once and in operation order at each size; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-40 | A | an unchanged re-load one row longer than a chunk, read in one window | Common. The steady-state run of a large collector: thousands of observe events and one stamp over ids that share a window. | Every object is stamped and has its observe event, across the chunk boundary; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-43 | A | a first import, the same content under a new batch, and the first document sent again | Common. This is a collector's life: first run, every later run re-sending what it sees, and a retried submission of a batch that already landed. | The first import creates, the second observes everything unchanged, the third is skipped and writes nothing; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-44 | A | a later import with one object changed, one new, and one removed with its edge | Common. The usual non-empty collector run, with the removal authored in the document's deletes section. | Upserts and removals of one document commit together in the importer's order; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-45 | A | an import one row longer than two chunks | Common. Collector documents are the largest batches the pipeline sees. | The import's counts, batch row and rows are the same across the chunk boundary; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-18` |
| A-48 | A | two writers on different objects | Common. Two collectors, or two batches of one run, writing disjoint parts of the grid at the same time is the normal concurrent case. | Neither waits for the other; both commit; results and rows equal per_row. | built | `req-grid-service-batch-setbased-18` |
| A-49 | A | two writers re-observe the same object, and the first changed it to what the second carries | Common. Two collectors that both see a shared object (a package, an account) write it in overlapping batches, usually with the same values. | The second writer waits, then finds the object already as it would write it and records an observation; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-50 | A | two writers each link their own node to a shared hub | Common. Independent batches share edge endpoints all the time: every host of two scans links to the same network or account. | Both edges exist afterwards, whichever writer went first; results and rows equal per_row. | built | `req-grid-service-batch-setbased-18` |
| A-07 | A | a contained cascade in the middle of a batch | Occasional. Retiring a container with everything in it is a reconcile or an operator action, less frequent than a plain drop. | The cascade writes its own events and history at once, after everything buffered before it; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-11 | A | one object written four times in a batch: changed, unchanged, changed back, replaced | Occasional. A collector that does not deduplicate before writing sends every sighting; several per object is unusual but real. | Every repeat flushes first; the object's history rows and events are in operation order and each holds its own values; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-15 | A | an older read arriving late, on an unchanged object and on a changed one | Occasional. Two runs of one collector finish out of order, or a slow page is written after a fast one. | The late arrival is reported on the operation's result the same way under both engines; results, warnings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-16 | A | one object observed twice in a batch with two windows, the older second | Occasional. A batch assembled from two pages that both saw the object, in the order the pages returned. | The second operation reads the window the first one stored, so the first stamp is written before it; results, warnings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-21 | A | a receiver connected to the batch-event model | Occasional. No core code connects one today; an audit or export plugin could, and a bulk insert would never reach it. | The batch runs unbuffered and says so with the receiver's name; the receiver runs once per event, at its operation; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-21`, `req-grid-service-batch-setbased-18` |
| A-22 | A | a receiver-bearing type, a repeated target and a delete in one batch | Occasional. Each flush rule is common alone; a batch that trips three of them is what a real mixed collector run looks like on a bad day. | Every flush lands in operation order and the receiver's readings match; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-27 | A | an optimistic-concurrency conflict after buffered writes, then the retry with the right version | Occasional. Writers that engage entity_expected_version meet a conflict whenever another writer got there first; re-read and resubmit is the contract. | The conflict is reported on its operation with nothing written; the retry commits; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-28 | A | a pre-commit consistency check refuses the batch after every operation has landed | Occasional. Hotlinks and registered cross-row checks run once per batch, after the last operation; a batch that breaks one is refused whole. | The buffer is written before the phase, the failure is attributed to the operation that touched the entity, every operation is reported, and nothing stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-37 | A | a dry run that a pre-commit consistency check refuses | Occasional. A dry run is the cheap way to find out a batch would break a hotlink or a cross-row rule. | The consistency phase runs on a dry run after the buffer is written and attributes its failure the same way; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-41 | A | two chunks and one row, with nodes, the edges between them, a repeated target and a delete | Occasional. A large mixed batch flushes part-way for a repeated target or a delete, so a flush can end inside a chunk. | Flushes that end inside a chunk lose and reorder nothing; results and rows equal per_row. | built | `req-grid-service-batch-setbased-16`, `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-51 | A | the second writer carries the value the first writer just replaced | Occasional. Two collectors disagree about a shared object, or one read the source before the other's change; the later commit wins. | The second writer's value is a change against what the first committed, not an observation of what it read before waiting; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-52 | A | the second writer holds a stale version of the object the first writer changed | Occasional. Optimistic concurrency exists for exactly this: two writers that both read version 1 and both write. | The second writer gets the version conflict after waiting, and nothing of its batch stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-12 | A | an object created and retired in the same batch, and a second delete of it | Rare. Only a collector that reports an object and its removal together does this; the repeat delete is a retry. | The delete flushes the buffered create; the repeat delete writes nothing and says so; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-17 | A | a window with no zone, and a window whose end precedes its start | Rare. A collector bug; the grid refuses to record the window and says so, and the write itself goes through. | The window is not recorded and the result says so, identically under both engines; results, warnings and rows equal per_row. | built | `req-grid-service-batch-setbased-18` |
| A-23 | A | a receiver connected to the history model of a type in the batch | Rare. A receiver on a history model is unusual; it matters because a bulk insert of history rows sends no signal. | The type's operations are written at once, never buffered, so the receiver runs once per history row at the row's own operation; the batch's engine_reason is unchanged; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-21`, `req-grid-service-batch-setbased-18` |
| A-29 | A | a batch whose bulk insert of events is refused while every single insert succeeds | Rare. A statement-level failure that no row causes (a size limit, a driver fault) is unusual, and per_row never meets it. | The rows are written one at a time in operation order, the bulk failure is logged, and the batch succeeds as per_row does; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-30 | A | the event of an early operation cannot be written, and a later operation fails validation | Rare. Two independent failures in one batch; the differential corpus names this shape because the buffer could report the wrong one. | The batch reports the earlier failure, on its own operation, as per_row does; nothing stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-31 | A | the bulk insert is refused, every single insert succeeds, and a later operation fails validation | Rare. The recovered flush happens while an operation's failure is waiting to be reported; a recovery must not rescue it. | The batch fails on the validation failure and nothing stays, as per_row; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-32 | A | a history row of an early operation cannot be written, and the event of a later one cannot either | Rare. Two record stores failing in one batch; the differential corpus names this shape because the buffers are written one after another. | The batch reports the earliest failing operation, whichever buffer its write was in; nothing stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-33 | A | the history row of a changed patch cannot be written, after unchanged observations | Rare. A history store that refuses one row; the unchanged objects before it write no history and are only stamped. | The failure is on the changed operation; the stamps and events before it are rolled back with it; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-38 | A | a dry run whose last event cannot be written | Rare. An event-store failure during a dry run is rare; a buffer that skipped its flush on a dry run would hide it. | The dry run is flushed before it rolls back and reports the failure on the operation whose event failed; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-42 | A | the event of a row in the second chunk cannot be written | Rare. A failing row is rare, and rarer still to fall past the first chunk; the row-by-row pass must still name it. | The failure is reported on the operation whose event failed, not on the chunk; nothing stays; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-46 | A | an import whose bulk insert of events is refused while every single insert succeeds | Rare. The statement-level failure of the buffered engine, met through the caller collectors use. | The import commits as it does under per_row; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-47 | A | an import in which one object's event cannot be written | Rare. An event-store failure inside an import is rare; GRIFT rejects the batch atomically and the collector's run reports it. | The import fails with the same issues under both engines, and no row and no batch row is left; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-53 | A | the first writer retires the object the second writer is waiting to patch | Rare. A reconcile or an operator retires an object while a collector batch that still names it is in flight. | The second writer's batch fails whole, its buffered creates included, and the retired object is not rewritten; results and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-18` |
| A-54 | A | a receiver connected to the spine model | Rare. Core connects one of its own to the spine, which the engine accounts for by name; another, from a plugin, would run inside every operation of every type. | Every operation saves a spine row, so no type's operations are buffered; the receiver reads what the unbuffered pipeline had written at each spine save; results, readings and rows equal per_row. | built | `req-grid-service-batch-setbased-17`, `req-grid-service-batch-setbased-21`, `req-grid-service-batch-setbased-18` |

## Area B: parallel import (`ctx.submit_grift_batches`)

Built in stages. Each row is the spec's statement of one situation, written as data (`call` and
`outcome` in `tap_cares/write_matrix/parallel_import.matrix.toml`). A row marked `built` is run for
real by `tap_cares/tests/test_write_matrix_parallel_import.py`. A row marked `pending` is an expected
failure while any definition it waits on is absent from `tap_cares`: the ones its requirement adds
first, and the later ones its `needs` names. It fails as a stale tag the day all of them exist.

| Id | Area | Situation | How likely, and why | What must hold | Status | Serves |
| --- | --- | --- | --- | --- | --- | --- |
| B-01 | B | a phase of independent documents that all commit, at one, two and four workers | Common. This is the call's whole purpose: every healthy run of a parallel collector is this. | One committed outcome per document in input order; the run report, produced batches, diagnostics and scope statuses are identical at every worker count. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-1`, `req-tap-cares-collector-parallel-2` |
| B-02 | B | one worker: the call runs inline, in the run's own process and thread | Common. Every plugin test suite uses inline mode, and small deployments declare one worker. | No pool is started, and the report, batches and stamps equal calling submit_grift on each document in turn. | built | `req-tap-cares-collector-parallel-3` |
| B-03 | B | a re-run after a partial run: some documents' batches are already in the grid | Common. A re-run of the run is the only retry there is, so a run that stopped early is followed by one that meets its own batches. | A document whose batch id is present before dispatch is skipped and writes nothing; the rest commit; a later phase may be gated on the result. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-1` |
| B-04 | B | one document is rejected and the caller asked for the outcomes back | Common. One bad slice among many is the usual failure, and a collector that reports partial scopes passes on_rejection=return. | Every document has its real outcome, in input order, and the caller reads the rejected one's errors from it; under return core records no GRIFT_BATCH_REJECTED diagnostic, as submit_grift records none. The report is the same at one, two and four workers. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-1`, `req-tap-cares-collector-parallel-2` |
| B-05 | B | a rejection under abort with one worker and a generator | Common. abort is what a collector with no partial-scope reporting passes, and inline mode with a generator is how plugin suites exercise it. | The call raises GriftRejectedError carrying the outcomes of the documents it took, and the generator is not advanced again. | built | `req-tap-cares-collector-parallel-4` |
| B-06 | B | a worker's batch is indistinguishable from one the run's own process imports | Common. Every document a worker imports crosses the process boundary; the actor, scopes, stamp and redaction values must cross with it. | The batch is written as the run's collector actor, inside its write and derivation scopes, with the run's batch stamp and redaction values. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-5` |
| B-07 | B | a rejection under abort with documents in flight on other workers | Occasional. With more than one worker a rejection always lands while other documents are importing. | Dispatch stops and no worker is killed; in-flight documents finish with their real outcome; a document taken and not dispatched is not_attempted; then GriftRejectedError carries every outcome. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-4` |
| B-08 | B | a configuration that does not declare its workers | Occasional. A component turns PARALLEL_IMPORT on and an existing configuration has not been edited yet. | The call refuses to run; nothing is imported and no default is assumed. | built | `req-tap-cares-collector-parallel-7` |
| B-09 | B | a run whose declared workers would overdraw the instance's total of import workers | Occasional. Each worker costs a database connection and about 300 MB, so the instance states one total for all live runs; a small box with several parallel configurations reaches it. | The run is refused at admission and recorded, never queued. | built | `req-tap-cares-collector-parallel-8` |
| B-10 | B | two documents of one call write the same object, against the component's declaration | Occasional. Deduplication before slicing is the component's job and is easy to get wrong: two slices that both carry a shared package. | Core raises no error; the two documents are serialised by the object's locks and never interleave; each is one whole transaction. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel` |
| B-11 | B | a component's own thread calls the run context | Occasional. A fetch thread that reports its own shortfall through ctx is the natural mistake for a plugin author to make. | The collector test harness fails the test: a component's threads and processes never call the ORM, ctx or grid services. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-9` |
| B-12 | B | a worker dies before its batch commits | Rare. A worker killed by the kernel for memory, or crashing in native code, is uncommon but is what a 300 MB process on a small box eventually does. | Core ends the dead worker's database session, then finds its batch absent: crashed. The pool is broken, so every other in-flight document is resolved the same way, the call returns saying it stopped on a worker death, and nothing is retried. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-1`, `req-tap-cares-collector-parallel-6` |
| B-13 | B | a worker dies after its batch committed and before it reported | Rare. The window between a commit and its report is short, so this is the rarest death, and the one that loses data if it is misread. | The batch was absent at dispatch and is present once the worker's session has ended, with this run's job in its stamp: committed_unreported, and core claims the batch as imported. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-6` |
| B-14 | B | a worker dies and its batch is then in the grid under another job's stamp | Rare. It needs a worker death and another writer committing the same batch id in the same window. | The document is skipped, the outcome names the job the stamp carries (or that it carries none), and core claims nothing for it. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-6` |
| B-15 | B | a worker dies while a rejection under abort is draining | Rare. Two independent failures in one call. | The documents that lost their worker are resolved as a worker death resolves them, and the call still raises GriftRejectedError carrying every outcome, not a worker-death result. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel-4` |
| B-16 | B | two documents of one call both create the same new object | Rare. It needs the component to break its declaration as in B-10, and the shared object to be new in that very call: after its first run the object exists, and B-10 is what happens. | Both documents commit, serialised on the object as they are when it exists; neither is rejected on the other's insert. | pending: req-tap-cares-collector-parallel | `req-tap-cares-collector-parallel` |

## Area C: cancel and deadline during a run

Build in progress in another session. Same treatment as area B
(`tap_cares/write_matrix/cancel.matrix.toml`). A row waiting on `req-tap-cares-cancel-threads` turns
when `check_cancel` and `cancel_event` are defined in `tap_cares`; a row waiting on
`req-tap-cares-cancel-parallel-import` also needs `submit_grift_batches`.

| Id | Area | Situation | How likely, and why | What must hold | Status | Serves |
| --- | --- | --- | --- | --- | --- | --- |
| C-01 | C | a fetch thread reads ctx.cancel_event while the run thread waits on it in a check_cancel loop | Common. Every collector that fetches on its own threads needs this to stop fetching for a cancelled run. | The event is unset with no request on the run, and set once a checkpoint has observed one, before that checkpoint raises. | pending: req-tap-cares-cancel-threads | `req-tap-cares-cancel-threads-1` |
| C-02 | C | a component thread touches the run context: the event, and then anything else | Common. The one sanctioned read sits beside every call the harness refuses, so an author will try both. | Reading ctx.cancel_event from a component thread does not trip the harness check; every other context member stays refused there. | pending: req-tap-cares-cancel-threads | `req-tap-cares-cancel-threads-2` |
| C-03 | C | a cancel between documents with one worker | Common. Inline mode is what plugin suites and small deployments run, and core looks each time it would take the next document. | The document being imported finishes; core takes no further document; RunCancelled carries the outcomes of the documents it took. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-1`, `req-tap-cares-cancel-parallel-import-2` |
| C-04 | C | a cancel while documents are in flight on several workers | Common. An operator cancels a long import; with workers busy there is always something in flight. | The request is observed when the next document completes; core takes no more, ends the in-flight workers and their sessions, folds every outcome in input order and raises RunCancelled carrying them. No batch is left in part. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-1`, `req-tap-cares-cancel-parallel-import-2` |
| C-05 | C | a result that reached the parent before the cancel was observed | Common. Most documents of a cancelled call had already finished. | A document whose result had been received keeps it: a cancel never turns committed into committed_unreported. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-2` |
| C-06 | C | the run's deadline passes during the call | Occasional. A deadline sized for a normal run is passed by an unusually large import. | The wait on the workers ends at the deadline; in-flight workers are ended and resolved; RunClosed carries the outcomes of the documents core took. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-4` |
| C-07 | C | the queue worker begins to stop while fetch threads are running | Occasional. Every deploy stops the workers; a run in flight sees it as a cancel. | ctx.cancel_event is set when the worker begins to stop, so a fetch thread stops early, and the run's next checkpoint raises RunCancelled. | pending: req-tap-cares-cancel-threads | `req-tap-cares-cancel-threads-1` |
| C-08 | C | a cancel while a rejection under abort is draining | Rare. An operator cancels a run that has just started to fail. | The caller receives RunCancelled, not GriftRejectedError; the rejected document keeps its rejected outcome and its GRIFT_BATCH_REJECTED diagnostic is still recorded. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-3`, `req-tap-cares-collector-parallel-4` |
| C-09 | C | the deadline passes while a rejection under abort is draining | Rare. A failing run that is also out of time. | The caller receives RunClosed, not GriftRejectedError; the rejected document's outcome and diagnostic are still recorded. | pending: req-tap-cares-cancel-parallel-import | `req-tap-cares-cancel-parallel-import-3`, `req-tap-cares-cancel-parallel-import-4` |

## Deliberately not in the matrix

- **Statement counts** (acceptance criterion 16: the number of inserts does not grow with the batch).
  `tap_grid/tests/test_write_buffer.py` holds them, and the buffer's statement shape changes as each
  kind of row joins it. The matrix asserts outcomes, never how many statements produced them.
- **Spine key maintenance** (rule 18, criterion 20). It is a property of the model's bulk calls, tested
  at that level in `tap_grid/tests/test_spine_natural_key.py`; no public write surface reaches it apart
  from the rows the scenarios already compare.
- **The measurement** (rule 17, criterion 19). It is a posted benchmark, not a test.
- **A deadlock between two writers.** Which writer the database chooses as the victim is not something
  a lock can fix in advance, so there is no deterministic schedule to write down. `write_batch` reports
  it as `write_conflict`; the delete pipeline's own concurrency tests recognise it by shape.
- **An edge created while its endpoint is being retired, in both orders.** The batch playground's
  timing family already holds those schedules (`tap_grid/tests/test_batch_corpus_concurrency.py`).
- **`TAP_GRID_WRITE_ENGINE=set`.** The set engine is not built and declines every batch;
  `test_write_buffer.py` holds that.
- **Purges.** They are DEBUG-only and go through their own verbs, not through the buffer.

## Running it

Area A needs the database and the `grid_fixtures` plugin, as every `tap_grid` corpus test does:

```
scripts/dc exec web uv run pytest tap_grid/tests/test_write_matrix.py tap_grid/tests/test_write_matrix_concurrency.py
scripts/dc exec web uv run pytest tap_grid/tests/test_write_matrix.py -k "A-09"
```

Areas B and C need no database:

```
scripts/dc exec web uv run pytest tap_cares/tests/test_write_matrix_pending.py
```

## Adding a scenario

Add it to the family's file, in likelihood order, with the next free id; write the expectation by
hand; add its row to the table here. The loader refuses an expectation the
reference model disagrees with, and names both sides. A scenario that exposes a real defect is kept
and tagged `pending = "owner/repo#n"` on the issue filed for it: it then runs as an expected failure
and fails as a stale tag when the defect is fixed.
