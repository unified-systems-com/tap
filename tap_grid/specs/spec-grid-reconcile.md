# Grid Reconciliation Specification

## Philosophy

A collector is additive-only until something tells it otherwise. Every run upserts what it found and nothing compares "what I found" against "what is on the grid", so a deleted repository, a removed workflow or a decommissioned runner stays on the spine indefinitely, looking exactly as live as a real one. Left alone, every collection makes the grid a *less* trustworthy answer to "what does this account have" — which is fatal for a product whose value is that its picture is true.

The naive fix is worse than the disease. "Not found" also means a failed call, a narrowed credential, a truncated page, a rate limit, a plan boundary or a source that changed while we were reading it. Absence of evidence must never render as evidence of absence, so this specification is almost entirely about the discipline that lets a run *earn* the right to retire something — and about recording, in a form another process can read, exactly how far that right extends.

Three things are deliberately kept apart throughout: **the source object** (the thing in the observed system), **our record of it** (a row on the spine), and **our observation of it** (what one run, holding one credential, was able to see). They have different lifetimes. Losing permission ends an observation without ending the source object. An immutable event can become unobservable and later observable again without becoming a different event.

Design record: [`docs/misc/doc-grid-reconcile-design.md`](../../docs/misc/doc-grid-reconcile-design.md). The independent review that shaped it is tracked as `tap#458` (re-anchored 2026-09-15, since the design document moved 21 commits under the review's line citations); the review transcript itself is deliberately not carried in `docs/` — a review is not canon, and a spec should cite the ruling rather than the argument. Core epic: `tap#140`. First plugin consumer: `github-core#14`.

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Truthful | The grid stops asserting the existence of things it can no longer observe. |
| 2. | Evidenced | Nothing is retired without evidence that also names its own limits. |
| 3. | Attributable | Every retirement records who decided, when, under what scope, and why. |
| 4. | Durable | History survives retirement; a thing that returns is a new observation lifetime rather than a contradiction. |
| 5. | Reusable | The contract is collector-agnostic — `github_core` is the first customer, `aws_core` the second. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-reconcile-terminology | [Reconciliation Vocabulary](#reconciliation-vocabulary) | In Force | Source object vs observation lifetime vs entity id vs natural key vs scope; a permission gap is not a rebirth |
| req-grid-reconcile-observation-lifetime | [Retirement Ends An Observation, Not A Thing](#retirement-ends-an-observation-not-a-thing) | Proposed | `DROPPED_FROM_OBSERVATION` under a named scope; terminal; never rendered as "deleted" |
| req-grid-reconcile-evidence | [Evidence Is Six Attributes, Not One Word](#evidence-is-six-attributes-not-one-word) | Implemented | Scope, enumeration, source consistency, interval, admission, application — recorded per surface as a completeness statement |
| req-grid-reconcile-candidates | [Candidate Derivation And Prerequisites](#candidate-derivation-and-prerequisites) | Implemented | Fan-out from the parent; prerequisite read per parent; withdrawal is not absence — derived and recorded on the run's Batch, authority off |
| req-grid-reconcile-previous-run | [The Previous Run Is The Same Configuration's](#the-previous-run-is-the-same-configurations) | Proposed | The previous run that withdrawal compares against is the latest successful run of the same run configuration with the same `secret_ref` |
| req-grid-reconcile-falsifier | [Per-Type Falsifiers And Their Verdicts](#per-type-falsifiers-and-their-verdicts) | Implemented | Manifest-registered probe; five verdicts; probe compares identity and owner, not HTTP status; no falsifier means not reconcilable. Slice 3 landed the contract, registry, classification and the recorded verdicts (authority off); the writes are the verb's (slice 4) |
| req-grid-reconcile-ended-by | [Two Retirement Paths](#two-retirement-paths) | Implemented | Reconcile retires what a listing stopped returning; a producer retires what its own evidence ended, and cascade carries that down containment. A type declares `ENDED_BY` to say it takes the second path only: it is never a candidate and needs no falsifier. |
| req-grid-reconcile-verb | [Service-Owned Reconciliation](#service-owned-reconciliation) | Implemented | One `reconcile` verb, run-config authority default off, budget, fence against stale verdicts. Slice 4 (Issue# 652 - tap): `grid.reconcile` capability, per-collector authority and budget, verdicts applied behind the fence, collectors never retire |
| req-grid-reconcile-hysteresis | [No Time-Based Hysteresis](#no-time-based-hysteresis) | Proposed | The completeness gate is the hysteresis; corroboration is a second *independent* observation, not a clock |
| req-grid-reconcile-breaker | [Bulk-Absence Circuit Breaker](#bulk-absence-circuit-breaker) | Backlog | A run that would retire an implausible share of what it observed stops before writing, defers rather than discards, and quarantines for an operator |
| req-grid-reconcile-absence-states | [Absence Has Three States On Every Surface](#absence-has-three-states-on-every-surface) | Backlog | Retired, not-seen-this-run and not-observable are distinct wherever absence is rendered; a credential that could not look never reads as gone |
| req-grid-reconcile-edge-authority | [Edge Authority](#edge-authority) | In Development | A batch may state that, for an edge type at an anchor in one direction, it is the total allowed set; the first form is a dry-run that proposes removals under a distinct event type and removes nothing |

---

### Reconciliation Vocabulary
----
RID: `req-grid-reconcile-terminology`

Status: `In Force`

Reconciliation work must distinguish seven terms that the first design draft sometimes collapsed into the word "life". They have different lifetimes, and conflating any two of them produces either a lost record or a false claim.

| Term | Means | Its lifetime ends when |
| --- | --- | --- |
| source object | the thing in the observed system | the source deletes it — which this instance may never observe |
| source incarnation | a particular existence of it under a reused name | the source issues a new identifier for a new thing under an old name |
| observation lifetime | *our* record of observing it, first sight to retirement | we drop it from observation |
| entity id | the row and the observation lifetime — an assigned UUIDv7 | never; ids are not reused and a tombstone is terminal |
| natural key | derived correlation handle for the source object, invariant across dimensions | only when its key *document* is redefined (a recorded migration) |
| perspective | which observer, from where — carried in dimensions | future work |
| scope | what one run's credential was permitted to weigh in on | per run |

#### Status Details
Standing doctrine, in force from the moment reconciliation work begins. It is conformed to by specs, requirements, code comments and findings copy rather than implemented.

#### Implementation
The load-bearing consequence, stated once: **a returning row is a new observation lifetime, not a new source incarnation**, unless source evidence actually establishes the latter. A permission gap is not a rebirth of the repository. Copy that a reader sees — a page, a finding, an API response, a run record — says *unobserved*, never *deleted*, unless the source itself furnished evidence of deletion.

#### Development
The review's sharpest single finding was that "the thing", "our record of the thing" and "our current observation of the thing" were used interchangeably in the design's first draft, which is what produced the terminal-tombstone dead end that `req-grid-entity-natural-key` now resolves.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-terminology-1 | Unobserved, not deleted | Proposed | No user-facing surface renders a retired observation as "deleted" unless the retirement's evidence strength is a positive deletion record. | Copy review, not a unit test. |
| req-grid-reconcile-terminology-2 | Returning rows are new lifetimes | Proposed | A source object that becomes observable again after retirement produces a new entity id with the same natural key; no code path patches or re-mints a tombstoned id. | Exercised by the returning-repository acceptance case. |

#### Future
When perspectives are built, this table gains the distinction between an observer and a vantage, and the dimension vocabulary is expected to need a cleanup pass first (see `req-grid-reconcile-candidates`' Future).

---

### Retirement Ends An Observation, Not A Thing
----
RID: `req-grid-reconcile-observation-lifetime`

Status: `Proposed`

Retiring a node records **`DROPPED_FROM_OBSERVATION`, under a named scope**. Deleted at the source, made private and lost to a narrowed credential are, from this instance's vantage, the same fact: we can no longer observe it. The grid says exactly that and no more.

**A transfer is not in that list — RULED 2026-09-15.** An earlier draft grouped "transferred to another owner" with the three above, which contradicted both the `RELOCATED` verdict and the natural-key requirement's stable-id rule, and would have licensed tombstoning and cascading a subtree that had just been observed under its new owner. The design's own mechanics settle it: `RELOCATED` fires **only when the probe succeeded and returned a different owner**, which means the object is still observable — so it ends *this* owner's relationship and retires nothing (`req-grid-reconcile-falsifier-7`), while the row itself survives transfer as one row with a history of names (`req-grid-entity-natural-key`). A transfer that moves the object beyond this credential's reach does not reach `RELOCATED` at all: it presents as a probe that answers not-found, forbidden or errored, and is handled like any other loss of observation, under the evidence rules that govern those.

#### Status Details
Proposed. The spine primitive already exists — `Entity.deleted_at` with `.live()` / `.tombstoned()` managers per `req-grid-entity-tombstone-managers`, and service-layer tombstoning per `req-grid-service-delete-tombstone`. What is new is the reason, the scope reference and the prohibition on the word "deleted".

#### Implementation
A retirement is a tombstone through the service layer, carrying:

- **the reason**, from a closed vocabulary: `dropped_from_observation` · `scope_withdrawn` · `cascaded` · `resolved`;
- **the evidence strength** that licensed it: `positive_record` (the source recorded the deletion — a commit that removed a file, a deletion event) · `direct_probe` (an independent read of that identity answered not-found) · `complete_listing` (absent from an enumeration whose evidence attributes permit the inference);
- **a reference to the scope statement** the decision was made under, so a later reversal is attributable to *the world changed* versus *our credential changed*;
- **the run** that decided it.

Those land per `req-grid-service-delete-reason`. A tombstone is **terminal**: there is no restore verb, and a source object that becomes observable again is a new observation lifetime under the same natural key (`req-grid-entity-natural-key`).

#### Development
Ruled 2026-09-15 after the alternative — a resurrection verb with per-type rules for when identity continues — was designed and rejected. Every shipped system that tried to make one name mean one thing across a deletion either built a recycle bin at great cost or grew zombie rows; the systems that made a returning name a new thing with a new id stopped having the problem. The corrected prior-art reading is in the design document's *Prior-art corrections* section: notably, FHIR does permit a deleted resource to return, so the claim that nobody ships resurrection is false — the argument for terminality here is cost and clarity, not universality.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-observation-lifetime-1 | Reason is mandatory | Proposed | A retirement written by the reconciliation pass and lacking a reason from the closed vocabulary is refused by the service layer. | |
| req-grid-reconcile-observation-lifetime-2 | Scope is referenced | Proposed | Every retirement's record names the scope statement it was decided under. | |
| req-grid-reconcile-observation-lifetime-3 | Terminal | Proposed | No service verb clears `deleted_at`; a write addressed to a tombstoned entity is refused, not absorbed. | Existing conflict behaviour, asserted here so it is not weakened. |

#### Future
Aliases — a `{former_key: reason}` record that keeps a former natural key findable after a key-document migration or an operator assertion — are designed and deferred. Sweeping shared nodes that lose their last inbound edge is reference counting and is deliberately *not* part of retirement (see `req-grid-reconcile-candidates`).

---

### Evidence Is Six Attributes, Not One Word
----
RID: `req-grid-reconcile-evidence`

Status: `Implemented`

"Complete" was carrying six distinct claims, and finishing pagination establishes only the first two. Each observed surface records them separately, and together they form a **completeness statement** about a particular relation, filter, subject and interval — not a statement that a run succeeded.

#### Status Details
Implemented 2026-09-18 (phase 4 slice 1, Issue# 574 - tap; authority off). The statement is a described JSON structure (`tap_grid/schemas/completeness.schema.json`, every field described) recorded on the **run's lifecycle `Batch`** under `metadata["completeness"]` — ruled the home because `applied` is the write batches' own outcome and `Batch.metadata` already existed, so no migration. `tap_grid.completeness.record_completeness` validates, binds every cited `applied_batches` entry to the batches the run itself produced (a foreign committed batch is refused, never applied — Codex on PR# 577 - tap), derives `applied` (from those batches' committed status) and `reconcilable`, refuses an authored derived field, and enforces -2/-3/-4 in the recorder rather than trusting the producer; `completeness_of` is the read, surfaced by `batch_summary()` (API, tooling) and the batch viewer panel. Producers: `CollectorBase.record_surface(...)` accumulates in memory beside `results` and `_produced_batches`, and `declare_no_surfaces()` records a zero-surface statement so "read nothing" and "said nothing" stay distinct; the run task records the statement on the lifecycle batch before the terminal patch on both terminal paths, best-effort (a refused statement never fails a run). It writes inside the service write scope, as the seal does (`authorized` with `grid.write`); until Issue# 906 - tap it wrote outside it, so the write guard refused every live run's statement. A refused statement is logged and recorded on the job as `COMPLETENESS_NOT_RECORDED` (the error's code, never its text), and the candidate record likewise as `CANDIDATES_NOT_RECORDED`. Previously anticipated in the plugin layer: `github_core`'s reliability work records a per-surface `complete` flag and an `INCOMPLETE_SURFACES` structure; this is the core-side contract, and it splits that single flag. github_core adopting `record_surface` is phase 3 work in its own repository. Nothing here derives a candidate or retires anything.

#### Implementation

| Attribute | The claim | Established by |
| --- | --- | --- |
| `scope_authorized` | this credential was permitted to ask | the run's scope statement × the source's declared permission for that surface |
| `enumeration_complete` | the walk reached the end of the chain and was not capped | the client's own verdict, plus a positive control on any filter (a deliberately bogus filter value must change the result, or the filter is being ignored and an empty answer is worthless) |
| `source_consistent` | the rows came from one coherent source snapshot | **only** where the source promises it; otherwise `unknown` |
| `observation_interval` | between which two instants the surface was read | first and last request timestamps |
| `admitted` | the gather passed its completeness gate and reached processing | the admission step |
| `applied` | the observations derived from it were shaped and **committed** | the write batch's result |

`admitted` stops short of persistence and therefore cannot license a retirement on its own: a shaping failure, a rejected batch or an unresolved endpoint leaves a surface that passed the gate and landed nothing. A surface whose observations did not commit is **not reconcilable**. Either observations and removals commit together, or a retirement requires `applied` together with the freshness fence of `req-grid-reconcile-verb`. An unchanged successful observation counts as applied — a no-op upsert is still an observation, and it may legitimately not bump `Entity.version`, which is why the fence rather than the version protects the decision.

`source_consistent` is `unknown` for most sources and must not be inferred from the other four. Finishing pagination proves the client followed the protocol; a count check against a parent's reported total checks cardinality. Neither proves that every row belongs to one snapshot — equal-sized sets can hold different members, and rows can move across a cursor boundary mid-walk. A count check is therefore retained as a **rejection** control (a mismatch refuses the verdict) and is never treated as proof of consistency.

Where `source_consistent` is `unknown`, the entity type's absence policy must name what substitutes. For a type with a stable addressable identity the substitute is the **direct probe**: an independent second observation of that identity, which is a different kind of evidence rather than a repetition of the same kind.

#### Development
The distinction was the review's second finding and is easy to under-rate. Kubernetes promises a consistent paginated snapshot anchored by a collection `resourceVersion`; GitHub documents cursors and traversal and makes no equivalent promise. Treating "the walk finished" as "the set is coherent" would have let a mid-walk change present as a deletion. The applicable research on making incomplete data answer negative queries soundly is the completeness-statement literature (Darari et al., 2014), which is why the recorded object names relation, filter, subject and interval rather than a boolean.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-evidence-1 | Six attributes recorded per surface | Implemented | Every listing surface a run touches records all six attributes, with a reason where an attribute is negative or unknown. | `tap_grid/tests/test_completeness.py::TestSixAttributesPerSurface`; `tap_cares/tests/test_completeness_flow.py` (end to end through `run_collection`). A not-true attribute without a reason is refused (`reason_required`). |
| req-grid-reconcile-evidence-2 | Consistency is never inferred | Implemented | No code path sets `source_consistent: true` from `enumeration_complete` or from a matching count. | `TestConsistencyIsNeverInferred`: `true` without `source_promise` is refused (`consistency_unpromised`); a complete walk with matching counts leaves `unknown` as `unknown`. |
| req-grid-reconcile-evidence-3 | Count mismatch refuses | Implemented | A complete enumeration whose count disagrees with the parent's reported total asserts nothing about absence; the verdict is refused and the disagreement recorded. | `TestCountMismatchRefuses`: the disagreement is recorded as `reasons.count` and the surface is not reconcilable; a missing reported total is not a mismatch. |
| req-grid-reconcile-evidence-4 | Filter positive control | Implemented | A surface depending on a source-side filter records the result of a bogus-value control; a control that fails marks the surface's enumeration not-complete. | `TestFilterPositiveControl`: a failed control, or a filtered surface with no control, forces `enumeration_complete: false` with the reason. |
| req-grid-reconcile-evidence-5 | Completeness statement shape | Implemented | The recorded statement names the relation, the filter, the subject and the interval, not merely a boolean. | `TestStatementShape`: relation, filter, subject and interval on every record; the schema refuses a missing subject and any undescribed field. |
| req-grid-reconcile-evidence-6 | Applied is distinct from admitted | Implemented | A surface whose observations were admitted but whose write batch failed is not reconcilable; no retirement is derived from it. | `TestAppliedIsDerived`: `applied` is derived from the referenced batches' status (failed, open or missing → not applied, not reconcilable); authoring `applied`/`reconcilable` is refused. The flow test proves it end to end from a produced GRIFT batch. |
| req-grid-reconcile-evidence-7 | Unchanged observations count | Implemented | A re-observation that changes no field still marks its surface `applied`, even where `Entity.version` does not move. | `TestUnchangedObservationsCount`: a no-op re-import under a fresh batch id is applied because its batch committed; `Entity.version` is never consulted. Interacts with re-observation-is-not-change (tap#322, open). |

#### Future
Bitemporality: these attributes carry the *source* side of time (when the world was that way), which `spec-grid-history.md` distinguishes from the record side (when TAP changed its record). Claiming that a historical query reconstructs source truth requires both clocks; only the record clock exists today.

---

### Candidate Derivation And Prerequisites
----
RID: `req-grid-reconcile-candidates`

Status: `Implemented`

A candidate for retirement is derived by **fan-out from the parent node**, minus what this run observed, minus anything the run's scope says it was never permitted to see. The topology is the record of what the grid last believed; no per-node observation stamp is required.

#### Status Details
Implemented 2026-09-18 (phase 4 slice 2, Issue# 596 - tap; authority off — derive and record, retire nothing). `tap_grid.candidates.derive_candidates` is the one derivation; `record_candidates` validates the result against `tap_grid/schemas/candidates.schema.json` (every field described) and stores it on the run's lifecycle `Batch` under `metadata["candidates"]`, beside the completeness statement it is derived from; `candidates_of` is the read, surfaced by `batch_summary()` and the batch viewer panel. The run task (`tap_cares/tasks.py`) records it right after the statement on both terminal paths, best-effort, inside the same service write scope, with a refusal logged and recorded on the job as `CANDIDATES_NOT_RECORDED` (Issue# 906 - tap), comparing scope against the collector's previous successful run. The three inputs are all already on the record — the declared containment (`CONTAINMENT_EDGES`, read through `tap.edge_declarations`), the run's own committed write batches (`observed(this run)` is every entity with a create/update `BatchEvent` on one of them; the service write pipeline records that event for every node it writes, unchanged re-observations included), and the completeness statement (per-parent prerequisite = the parent is live, was itself observed this run, and its surface is `reconcilable` by the statement's own derivation). The spec's "collector's descent table" has no code: the completeness surface carries the producer's mapping from its relation to the grid edge type in a new optional, described `edge_type` field, and a surface with no mapping, or one mapped to a type the parent's model does not declare as containment, yields nothing. Resolves two contradictions present in the design's first draft, both recorded in the design document. Open beside it: the cascade's containment reader is private to the delete pipeline, so the derivation reads the same declaration through a second public reader — one shared reader is Issue# 598 - tap; withdrawal compares scope per `(subject, relation)`, so a narrowed *filter* on a still-authorized surface is not (yet) a withdrawal — the ruling is Issue# 599 - tap.

#### Implementation
For a parent P and a containment relation R declared in the collector's descent table, the candidate set is:

```
children(P, R) in the grid   −   observed(this run, P, R)   −   outside_scope(this run)   −   ended_elsewhere
```

`ended_elsewhere` is the children whose type declares `ENDED_BY`: its producer or a cascade ends it, never reconcile (`req-grid-reconcile-ended-by`).

**The prerequisite is read per parent, not per tier.** A parent's completeness establishes two different facts, needed for two different decisions: that *the set of parents is complete* (required to judge whether a **parent** is gone) and that *this parent exists and is observable* (required to falsify **its children**). Only the first needs the sibling set. If P was observed successfully this run and P's R-surface enumeration completed, P's children may be falsified whatever happened to the enumeration that lists P's siblings — P's existence is established by direct observation, not by that listing. A tier-wide gate would let one flaky parent listing veto every sibling's children, which is both wrong and expensive.

The **ordering** rule survives for a different reason: children must never be falsified after their parent has been judged gone, because that is cascade's job on cascade's evidence. Traversal remains outer-in.

**Withdrawal is not absence.** Scope narrowing and absence-from-a-listing rest on different evidence and must not share a rule:

| Case | Evidence | Outcome |
| --- | --- | --- |
| Observed under this perspective, now outside the credential's scope | the **scope statement** — this run's compared with the previous | end the observation; reason `scope_withdrawn` |
| Never observed, outside scope | none needed | not a candidate; nothing to end |

Presenting a withdrawal as absence-from-a-complete-listing would claim evidence that was never obtained.

**Shared nodes are out of scope for retirement.** A node reached only by a *reference* relation is never a candidate. Whether a shared node that has lost its last inbound edge is ever swept is reference counting — a different problem, deliberately excluded (`tap#140`).

**Contradiction — ruled 2026-09-19 (Issue# 656 - tap).** A candidate exists because this run did not observe it; a contained cascade from it would retire everything under it. If the same run observed a node *under* the candidate — a create or update in one of its committed batches — both cannot be true of the source at once: the collector's enumeration missed the parent, the source deleted it mid-collection, or the child belongs to an owner the directed graph does not model (Issue# 649 - tap). All three want a human, not a cascade. So derivation checks each candidate's contained closure — read through the service layer's own cascade discovery, `tap_grid.services.contained_closure`, so "under it" is the cascade's definition — against the run's observed set and records the result on the candidate: `contradiction: {kind, observed_descendants, count}`, or null. A closure that exceeds the cascade cap is a contradiction of its own kind, `closure_unknown`: unknown is refused, never passed. A contradicted candidate is refused by every later stage — the dispatch records it `contradicted` without asking a falsifier or spending budget, whatever the authority, and the verb never applies it — and resolved by none of them. The verb adds a second fence at apply (`req-grid-reconcile-verb-9`): the closure and the observations can both move between derivation and apply. **Compound edges' middle nodes are left out of both checks** (ruled on Issue# 1261 - tap; `req-grid-edge-compound-7`): the closure is read with `compound_dependents=False`, because a middle node retires as a consequence of its end and is usually observed by another source on another clock (a scanner finding hours old beside a fresh listing), so it is not evidence against the end's retirement. The cascade that follows still retires it with reason `cascaded`.

**The record.** One entry per surface examined: this run's surfaces in statement order, then every surface of the previous statement this run's scope no longer holds. Each names the parent it fanned out from, an `outcome` (`derived` / `withdrawn` / `skipped`), a code-first `reason` when not derived (`parent_retired`, `parent_not_observed`, `surface_not_reconcilable`, `relation_not_containment`, `relation_unmapped`, `subject_unresolved`, `parent_unknown`, `fan_out_exceeds_cap`, `scope_withdrawn`), the fan-out and observed counts, how many children were left out because their type is ended elsewhere (`ended_elsewhere`, `req-grid-reconcile-ended-by`), and the candidates — each with its entity type and the closed-vocabulary reason it *would* carry (`dropped_from_observation` or `scope_withdrawn`). `previous` is `null` when no earlier run was offered: withdrawal not observable, which is a different fact from nothing withdrawn. `authority` is the constant `off`.

#### Development
The first contradiction had narrowing-out-of-scope both receiving "the same tombstone" and being subtracted from the candidate set — the same input, opposite outcomes. Each half was correct for the case that produced it: the first from the ruling that an unobservable thing is dead to us, the second from the rule that a credential must not retire what it was never allowed to see. The second contradiction had completeness described as "per surface, not per run" in one place and gated on the parent *tier* in another.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-candidates-1 | Fan-out derivation | Implemented | Candidates are derived from declared containment relations in the grid minus the run's observed set; no per-node stamp is read. | `tap_grid/tests/test_reconcile_candidates.py::TestFanOutDerivation` (c1, c2 observed, c3 the candidate; the derivation's captured SQL touches no typed row and no `flip_map`; an unchanged re-observation counts; a failed write batch is not an observation); end to end in `tap_cares/tests/test_candidates_flow.py::TestCandidatesReachTheRun` (the second run names the child the first saw and it did not). |
| req-grid-reconcile-candidates-2 | Prerequisite per parent | Implemented | A failed sibling-listing for parent Q does not prevent falsification of parent P's children when P was observed and P's child surface completed. | Directly from the review's acceptance cases. `TestPrerequisitePerParent`: Q's surface not reconcilable → Q skipped, P derived; a parent this run did not observe yields nothing however complete its surface reads; an absent sibling surface is not consulted. |
| req-grid-reconcile-candidates-3 | Ordering preserved | Implemented | Children are never falsified after their parent has been retired; a retired parent's children are handled by cascade. | `TestOrderingPreserved`: a tombstoned parent is skipped `parent_retired` before its children are read, for derivation and for withdrawal alike. |
| req-grid-reconcile-candidates-4 | Withdrawal distinguished | Implemented | A previously observed child excluded by a narrowed scope is retired with reason `scope_withdrawn`; a never-observed out-of-scope child is not a candidate. | `TestWithdrawalDistinguished`: q1, q2 (observed by the previous run) are `scope_withdrawn` candidates and an operator-added never-observed child is not; a surface refused this run is a withdrawal, not an absence; no previous run → `previous: null`; a previous run without a statement compares nothing. Filter-level narrowing: Issue# 599 - tap. |
| req-grid-reconcile-candidates-6 | Contradiction refuses | Implemented | A candidate whose contained closure holds a node this run observed live is recorded `contradiction: {observed_descendants, count}` on the candidate record; the dispatch records it `contradicted` — no falsifier asked, no budget spent, whatever the authority — and nothing retires it; a closure over the cascade cap is `closure_unknown` and refused the same way. | Issue# 656 - tap. `test_reconcile_candidates.py::TestContradiction` (observed grandchild → contradiction with the ids and count; none → null; cap → `closure_unknown`; the closure gateway); `test_reconcile_verb.py::TestContradiction` (never probed, no budget used; visible with authority off). Corpus family `reconcile` (`tap_grid/cascade_corpus/scenarios/reconcile.cascade.json`, Issue# 662 - tap): an observed grandchild → `contradicted` with the ids; a closure over the cap → `closure_unknown`; a dropped candidate with a clean closure → `applied` with its cascade; a present candidate → `not_applicable`; the model oracle (`model_oracle.reconcile`) and the runner both check each. |
| req-grid-reconcile-candidates-5 | References excluded | Implemented | A node reachable from the parent only by a reference relation never appears in a candidate set. | `TestReferencesExcluded`: `r` (ALT_LINK) is never in P's set; a surface mapped to a reference edge type, or to none, is skipped and yields nothing, for derivation and withdrawal alike. |

#### Future
Perspectives. When a grid holds observations from more than one observer, the candidate set must be scoped to the observing perspective so one observer's pass cannot retire another's rows. That work is blocked on a dimension-vocabulary cleanup: the dimension keys in use today mix perspective, facet and locator, and at least one is applied inconsistently by code path — evidence recorded in the design document.

---

### The Previous Run Is The Same Configuration's
----
RID: `req-grid-reconcile-previous-run`

Status: `Proposed`

Where this spec says "the previous run" or "the previous statement" (the scope comparison of `req-grid-reconcile-candidates`, and `scope_withdrawn` in `-candidates-4`), it means the previous run **of the same run configuration**: the most recently finished successful run whose recorded configuration is this run's, and whose recorded revision names this run's `secret_ref` (`req-tap-cares-runconfig-series` in `tap_cares/specs/spec-tap-cares-run-configuration.md`). As built, `_previous_run` (`tap_cares/tasks.py`) takes the collector's latest successful job; this requirement replaces that when run configurations are built. A run with no such previous run records `previous: null`, as today: withdrawal not observable. "Successful" means `status = complete` since tap#1447 step 2 (`req-tap-cares-run-collection-job`); it reads `conclusion = complete` once the run report lands (step 3, `req-tap-cares-run-conclusion`).

A withdrawal candidate is skipped when the entity's `last_observed_batch_id` is a batch of another configuration's successful job, so one configuration narrowing its scope never retires what another last observed; this mirrors the successful-jobs rule of the per-configuration watermark (`req-tap-cares-progressive-watermark-8`) (owner ruling 2026-11-27). The same protection holds through the cascade. Before a retirement is applied, its contained closure is checked under the locks (`contained_closure_locked`, the same discovery the contradiction fence uses). If any node in that closure has a `last_observed_batch_id` that is a batch of another configuration's successful job, the retirement is refused as `contradicted`, and the protected descendants are named. So retiring a parent never cascades into what another configuration last observed (owner ruling 2026-11-27). The full answer, scoping candidates to an observing perspective, stays deferred (`req-grid-reconcile-candidates` Future).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-previous-run-1 | Same Configuration Only | Proposed | With two configurations of one collector, a run's candidates compare its scope only with the latest successful run of its own configuration. | |
| req-grid-reconcile-previous-run-2 | New Credential Compares Nothing | Proposed | A run whose configuration's `secret_ref` differs from the one its previous run recorded has `previous: null` and no `scope_withdrawn` candidate. | |
| req-grid-reconcile-previous-run-3 | No Withdrawal Across Configurations | Proposed | An entity that falls out of configuration A's narrowed scope but whose `last_observed_batch_id` is a batch of configuration B's successful job is skipped, not a `scope_withdrawn` candidate of A's run. | Owner ruling 2026-11-27. |
| req-grid-reconcile-previous-run-4 | No Cascade Across Configurations | Proposed | Configuration A last observed parent P, and configuration B's successful job last observed child C, contained by P. When A's narrowed scope makes P a withdrawal candidate, applying it is refused as `contradicted` and names C; neither P nor C is retired. | Owner ruling 2026-11-27; closes the cascade path. |

---

### Per-Type Falsifiers And Their Verdicts
----
RID: `req-grid-reconcile-falsifier`

Status: `Implemented`

Falsifiability is declared and implemented **per entity type**, in the same shape collection already uses: a manifest-declared registration and a per-type implementation. A type with no falsifier is **not reconcilable** — its unobserved nodes are recorded as not-re-observed and never retired.

#### Status Details
Partial. Shape agreed 2026-09-14; mechanics agreed 2026-09-15. **Phase 4 slice 3 landed 2026-09-18 (Issue# 644 - tap), authority off:** the verdict vocabulary and the probe classification (`tap_grid/falsifiers.py::classify`), the `Falsifier` base class with the batch-over-singular default and the per-type registry, the manifest `[falsifiers]` table (`req-tap-plugin-manifest-v0-falsifiers`), the dispatch `falsify_candidates` that runs each type's falsifier ONCE over that type's candidates and records the verdicts on the run's `Batch` beside its candidate record (`tap_grid/schemas/verdicts.schema.json`, surfaced by `batch_summary` and the batch viewer), the coverage warning in `validate_plugin`, and the four-case proof harness (`tap_grid/falsifier_testing.py`). Every recorded entry names the write the verb WOULD make and its one home (-3) without making it. **Slice 4 landed the writes** (`req-grid-reconcile-verb`, Issue# 652 - tap): the tombstone on `DROPPED_FROM_OBSERVATION`, the name update on a rename, the ownership-edge retirement on a transfer, each behind the fence. Edge re-derivation (-5) remains Proposed.

#### Implementation
**Registration.** A plugin declares a `[falsifiers]` table beside `[models]` and `[edges]` in its plugin manifest, mapping entity type to a dotted path:

```toml
[falsifiers]
github_core__github_repository = "tap_plugin.github_core.reconcile.repository.RepositoryFalsifier"
```

The callable implements `batch_falsify(candidates, context) -> list[Verdict]`; a base class supplies a batch-over-singular default. Batch is the interface rather than an optimisation — one aliased query for fifty candidates instead of fifty round trips. Facts about which evidence strengths a type can reach belong on the **model's** declaration, not in the manifest, so the manifest remains a pure load table. Plugin validation lists every model lacking a falsifier row, the same ratchet shape as domain-article coverage.

**Verdicts.** Five values, and none of them is a field on the observed node:

| Verdict | Meaning | Written where |
| --- | --- | --- |
| `DROPPED_FROM_OBSERVATION` | listing and probe agree it is gone from view | the tombstone, its batch-event metadata, its history reason, and one run-record entry |
| `PRESENT_AT_PROBE` | absent from the listing; the probe found the **same source identity under the same owner** | one run-record entry only; the node is re-observed from the probe payload as ordinary collection |
| `RELOCATED` | the probe found the same source identity under a **different owner or name** | a rename updates the locator and retires nothing; a transfer out of the observed scope ends *this* owner's relationship |
| `UNDETERMINED(reason)` | the probe could not answer — `forbidden` · `errored` · `rate_limited` · `budget` · `scope_unknown` | one run-record entry only |
| `REIDENTIFIED` | it exists under a new identity | one run-record entry only; nothing is retired until aliases exist |

**A successful probe does not establish continued membership.** HTTP success is not the verdict: the falsifier compares the **stable source identity** and the **current owner or containing scope** returned by the probe against the candidate's. Four outcomes, not one:

| Probe found | Meaning | Outcome |
| --- | --- | --- |
| same source id, same owner, new name | renamed — a locator update | update the name; the natural key rests on the stable identifier and does not move, so this needs no alias machinery and must not be deferred with aliases |
| same source id, different owner | transferred out of the observed scope | end *this* owner's relationship; the object itself is not retired |
| different source id at the same address | a different object now occupies the address | end the old observation; the new object is a new row |
| same source id, same owner | genuinely present; listing and probe disagree | retire nothing; record the disagreement |

Only the last is `PRESENT_AT_PROBE`. It is the one verdict whose subject is *this system* rather than the observed one, and it must not claim a collector defect: the object may have been created between the listing and the probe, **or** access to it may have been restored in that window. The record therefore states a disjunction. A source creation time at or after the surface's `observation_interval` start rules timing *in*; a creation time before it rules nothing out, because restored access explains it equally well, so the cause is `indeterminate`. **Frequency does not classify cause** — a rising rate on a surface is grounds to investigate that surface, never evidence of which branch of the disjunction occurred.

Nothing on a live node records "a falsifier examined me and let me live". Such a field would be a third node state with no defined consequence and no expiry, which is how a third state becomes a dumping ground.

**Edges.** Two families, and only one is a probe. Edges derived from declared content are falsified by **re-deriving from the parent declaration** — an edge whose source content is gone is ended, not left standing. Edges that record an observed relationship are falsified by the listing that produced them.

**Proof.** Every falsifier ships four cases against a fake source: present, dropped, forbidden, reidentified.

**Known limitation — ownership is a directed graph (ruled 2026-09-19, "make it work").** Every consumer of ownership reads the one `CONTAINMENT_EDGES` declaration: the cascade walks it, candidate derivation fans out along it, and this requirement's owner comparison takes "the owner the grid saw it under" to be the parent on the listing, in source terms. Where the grid holds **no** owner for that parent — a keyless or synthesised parent, or a keyed row whose source identity was never stored — a probe-reported owner is **not** a transfer: there is no "this owner" whose edge could be ended, so the object is `PRESENT_AT_PROBE` and the owner is new information (**Option A**, Issue# 650 - tap; `owner_not_compared`). The entry carries the note, the dispatch logs a warning, and the record counts it (`ownership_not_compared`), so the corner case is visible wherever the record is read. The symmetric case — the grid holds an owner, the probe reports none — stays a refusal (`incomplete`). The cascade corpus's `ownership` family pins the same reading on the delete side. When a real relationship stops fitting a directed edge from one parent, the answer is deterministic per-type ownership logic with the declaration as the default — the Gryphon-with-fallback pattern — held as Issue# 649 - tap until a case exists.

#### Development
Verdicts began as a boolean and were widened deliberately. A two-valued falsifier re-imports the two-state lie at the most expensive point in the system, and `PRESENT_AT_PROBE` in particular was first specified with an unsupportable claim attached ("the collector missed something — a defect"), which the review corrected.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-falsifier-1 | No falsifier, no retirement | Implemented | A candidate of a type with no registered falsifier is recorded as not-re-observed and is never retired. | `test_reconcile_falsifier.py::TestDispatch::test_no_falsifier_means_not_reconcilable_and_nothing_probed`: the entry is `not_reconcilable`, no probe runs, the grid is unchanged. |
| req-grid-reconcile-falsifier-2 | Coverage is visible | Implemented | Plugin validation reports every model of a reconcilable kind that declares no falsifier. A model that declares `ENDED_BY` (`req-grid-reconcile-ended-by`) is reported as info in place of the warning. | Ratchet, not a gate: `validate_plugin` `falsifier-coverage` warns per containment-target model without a `[falsifiers]` row; `--strict` promotes. `tap_plugins/tests/test_manifest_falsifiers.py::TestValidateChecks`. |
| req-grid-reconcile-falsifier-3 | Verdicts have one home each | Implemented | `DROPPED_FROM_OBSERVATION` tombstones the **entity**. The scope-ending half of `RELOCATED` retires the **ownership edge** and leaves the entity live. `PRESENT_AT_PROBE`, `UNDETERMINED` and `REIDENTIFIED` write run records only. | Clarified 2026-09-15: "write to the entity" read as though a transfer could tombstone the row. Slice 3 records the home per entry (`would.write` / `would.home`, `test_would_names_one_home_per_verdict`); the write itself is slice 4. Write half landed with the verb (slice 4): `test_reconcile_verb.py::TestApplying` — the tombstone on the entity, the edge on a transfer, run record only for the rest. |
| req-grid-reconcile-falsifier-4 | Present-at-probe claims no defect | Implemented | A `PRESENT_AT_PROBE` record states the disjunction and names a cause of `created_after_listing_started` or `indeterminate`; it never asserts a collector defect, and frequency is not used to classify cause. | Review acceptance case: object appears between listing and probe. `TestPresentAtProbeClaimsNoDefect` (timing rules a cause in, never restored access out) and `TestDispatch::test_present_at_probe_is_recorded_with_the_disjunction_and_a_cause`. |
| req-grid-reconcile-falsifier-7 | Probe compares identity and owner | Implemented | A probe returning success for a candidate under a different owner ends that owner's relationship rather than recording presence; one returning a different source identity at the same address retires the old observation. | Otherwise a transferred object stays attached to its former owner. Classification landed (`TestClassification`: transfer → `RELOCATED(transferred)`, a different identity → `REIDENTIFIED`, never presence); the writes are slice 4. Write half landed with the verb: a transfer ends this parent's containment edge (`test_a_transfer_ends_this_parents_edge_only_and_cascades_nothing`). |
| req-grid-reconcile-falsifier-8 | Rename is a locator update | Implemented | A probe returning the same source identity under a new name updates the name and retires nothing; no alias machinery is required. | Classification landed (`RELOCATED(renamed)`, would-write `rename` on `entity_name`); the update is slice 4. Write half landed with the verb: `test_a_rename_updates_the_name_and_retires_nothing`. |
| req-grid-reconcile-falsifier-5 | Derived edges re-derive | Proposed | An edge derived from declared content is ended by re-derivation when its source content is gone, not by a probe. | Slice 4 or later; not part of slice 3. |
| req-grid-reconcile-falsifier-9 | Transfer retires nothing and cascades nothing | Implemented | A candidate whose probe returns the same source identity under a different owner retires the ownership edge only: the entity stays live, its contained children stay live, and no cascade runs — asserted on a parent with children rather than on a leaf. | Directly from the review's transfer finding; the failure it guards is a subtree tombstoned after being observed under its new owner. Slice 3 records `end_ownership_edge` on `ownership_edge` for a transfer and asserts the grid untouched (`test_a_transfer_would_end_the_ownership_edge_only`); the parent-with-children assertion belongs with the write, slice 4. Asserted on a parent with children in `test_a_transfer_ends_this_parents_edge_only_and_cascades_nothing`: the entity and its child stay live, no delete event, only the edge moved. |
| req-grid-reconcile-falsifier-6 | Four proof cases | Implemented | Each registered falsifier has tests for present, dropped, forbidden and reidentified against a fake source. | The harness is `tap_grid/falsifier_testing.py::run_four_cases` (one `batch_falsify` call, four asserted verdicts) with `FakeSource` / `FakeSourceFalsifier` as the reference pair; `TestFourProofCases` proves the harness and the reference. Each plugin runs the harness over its own falsifier and fake client — that per-plugin obligation is what `falsifier-coverage` makes visible. |

#### Future
`REIDENTIFIED` currently records and does nothing. When aliases exist it becomes a migration: the new identity is adopted and the former natural key stays findable.

---

### Two Retirement Paths
----
RID: `req-grid-reconcile-ended-by`

Status: `Implemented`

A node's observation ends by one of two paths, and a type may say it takes only the second.

1. **Reconcile.** A listing stopped returning the node. The run derives it as a candidate (`req-grid-reconcile-candidates`), the type's falsifier probes the source (`req-grid-reconcile-falsifier`), and the verb retires it (`req-grid-reconcile-verb`). The evidence is the absence, checked.
2. **The producer, then cascade.** The plugin that writes the node has already established, by its own process, that the node has ended, and retires it with its own write. Everything the node contains goes with it by the contained cascade (`req-grid-service-delete-cascade`). The evidence is the producer's, and the retirement of what hangs under the node follows from it. A scanner that has shown a vulnerability is fixed and retires its finding is the usual case: nothing needs to probe for the finding again.

For a type that only ever ends by the second path, a reconcile candidate is noise. No falsifier exists for it, so each candidate is recorded `not_reconcilable` on every run and never resolved (`req-grid-reconcile-falsifier-1`), and plugin validation warns that the type has no falsifier.

#### Implementation
**The declaration** is a class attribute on the type's model, beside `CONTAINMENT_EDGES`:

```python
ENDED_BY: ClassVar[str | None] = None
```

| Value | Meaning |
| --- | --- |
| `"producer"` | The plugin that writes the node retires it by its own write, on its own evidence. |
| `"cascade"` | The node ends only when the node that contains it ends. |
| `None` (the default) | Reconcile may propose the node, and a falsifier judges the proposal. |

Both values mean the same thing to reconcile: the type is never a retirement candidate. They differ in what they tell a reader and in one validation rule below. Any other value is refused when the class is created, whether the class states it or inherits it from a mixin. Derivation and validation read the attribute through one function, which counts only the two values: anything else reads as undeclared and takes no type out of reconcile.

**Derivation.** In both derivations, for an absent child and for a withdrawn one, a child whose type declares `ENDED_BY` is left out of the candidate set. The surface entry keeps the full fan-out in `children` and records how many children were left out for this reason in `ended_elsewhere`, so the record shows they were seen and why nothing was proposed. The field is optional in `tap_grid/schemas/candidates.schema.json`; a record written before it existed still validates. The declaration is read when candidates are derived, and nowhere later: a candidate record already written is judged as recorded.

**Cascade is unchanged.** The contained cascade follows the parent's `CONTAINMENT_EDGES` and does not read `ENDED_BY`. When a parent retires, whether by reconcile's tombstone or by a producer's delete with `cascade="contained"`, every contained child retires with it whatever the child declares. The contradiction check on a parent candidate (`req-grid-reconcile-candidates-6`) is unchanged too.

**Validation.** `validate_plugin`'s `falsifier-coverage` check reads the attribute from each model class it already imports:

- a containment target that declares `ENDED_BY` gets an info line naming the path, in place of the missing-falsifier warning, so `--strict` passes;
- a type that declares `ENDED_BY` and also has a `[falsifiers]` row fails: it is one or the other;
- a type that declares `"cascade"` gets a warning, which `--strict` promotes, when no edge the plugin declares can target it and every containment edge its models name is the plugin's own: nothing visible in that manifest could end it. It is a warning and not a failure because another plugin may own both the containing model and the edge that targets the type, and one manifest cannot show that none does. Where a containment edge comes from core or a dependency its targets are not readable, and the type is passed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-ended-by-1 | Never an absent candidate | Implemented | A child whose type declares `ENDED_BY`, with either value, is not in a derived surface's candidates when the run did not observe it; `ended_elsewhere` counts it and `children` still counts the full fan-out. | `tap_grid/tests/test_reconcile_candidates.py::TestEndedElsewhere`. |
| req-grid-reconcile-ended-by-2 | Never a withdrawn candidate | Implemented | A previously observed child of such a type under a withdrawn scope is not a `scope_withdrawn` candidate and is counted in `ended_elsewhere`. | `TestEndedElsewhere`. |
| req-grid-reconcile-ended-by-3 | Cascade still reaches it | Implemented | Deleting a parent with `cascade="contained"`, and reconcile's tombstone of a parent, retire a contained child whose type declares `ENDED_BY`. | `TestEndedElsewhere` (the delete) and `tap_grid/tests/test_reconcile_verb.py::TestApplying` (the tombstone). |
| req-grid-reconcile-ended-by-4 | Two values only | Implemented | A model class whose `ENDED_BY` is neither `None`, `"producer"` nor `"cascade"` is refused at class creation, including a value inherited from a plain mixin; a value outside the two that is set after class creation leaves the type a candidate. | `TestEndedElsewhere`. |
| req-grid-reconcile-ended-by-5 | Stands in for a falsifier, never beside one | Implemented | Plugin validation reports a containment target that declares `ENDED_BY` as info, not a warning, and `--strict` passes; a type with both the declaration and a `[falsifiers]` row fails. | `tap_plugins/tests/test_manifest_falsifiers.py::TestEndedBy`. |
| req-grid-reconcile-ended-by-6 | A cascade-ended type with no visible container is reported | Implemented | Plugin validation warns about a type declared `"cascade"` that no edge the plugin declares can target, when every containment edge the plugin's models name is its own; `--strict` promotes the warning; it is never a failure by default, because the container may be another plugin's. | `TestEndedBy`. |

---

### Service-Owned Reconciliation
----
RID: `req-grid-reconcile-verb`

Status: `Implemented`

Reconciliation is **one service-layer verb**. A collector supplies evidence; it never decides, and it never calls a delete verb. (The `tap_cares.collector` role also holds `grid.delete` for a GRIFT `deletes` section; that is data, not a verb call, and `req-grid-reconcile-verb-1` does not cover it. Interim and deliberately global: replace this grant with per-collector / plugin permission sets (req-tap-auth-program-users and the per-collector actor split) once a second or third case justifies them.)

#### Status Details
Implemented — phase 4 slice 4 (Issue# 652 - tap), on the write side of `req-grid-service-delete-reason` and `req-grid-service-delete-cascade`. **The verb** is `tap_grid.services.reconcile(run_batch)`, gated by `grid.reconcile` (`tap_auth/tap_auth.capabilities.json`; a write-scope capability distinct from `grid.delete`, held by the `tap_cares.collector` program actor) and bodied by `tap_grid/reconcile.py::reconcile_run`. **Authority and budget come from the run's `Collector` node and its run configuration, carried into the run's lifecycle batch when the run is opened** (`tap_grid.reconcile.run_config` passed to `create_batch` by `tap_cares.services.run_collection` before any collector code executes — no writer of the configuration exists afterwards, and `Batch` is `INTERNAL_ONLY`). The run has authority only when `Collector.reconcile_authority` (default false) and its configuration's `reconcile_authority` are both true; the stamp names the switch that was off (`authority_off`: `none`, `collector`, `configuration` or `both`), and the verb copies it into its record. The budget is the configuration's `reconcile_budget`, a required integer with no default behind it (`req-tap-cares-runconfig-reconcile`, `tap_cares/specs/spec-tap-cares-run-configuration.md`). A stamp that names no switch, or carries no integer budget, has no authority and probes nothing. The verb reads them from the stamp and **nowhere else**: it takes no authority or budget argument, so holding `grid.reconcile` licenses running the verb on a run, never arming one — collector code running as the same actor cannot arm its own run, and the collectors-never-retire walk forbids `reconcile`, `write_batch`, the internal bypasses and the test harness's `arm_run_for_tests` in collector modules too. The batches whose observations count as this run's own come from the candidate record's `observed_batches`, also derived, never supplied. `Collector` is `INTERNAL_ONLY` (`req-tap-cares-collector-model-9`, pinned), so the switch is set through the internal patch path by an operator (an operator-facing command is Issue# 655 - tap); a boot-profile switch can layer on later. **The hook** is `tap_cares/tasks.py::_reconcile`, the run's final phase on the SUCCESSFUL path only (a failed run's evidence licenses nothing). With authority off the verb probes nothing and records every candidate `not_judged` under `authority: "off"`. With authority on it judges under the budget (`tap_grid.falsifiers.falsify_candidates(budget=…)`: candidates beyond it are `UNDETERMINED(budget)`, one warning names the shortfall, the record carries `budget: {limit, used, left}`) and applies each verdict through the write pipeline — judging, every write and the record in **one transaction**, each target's spine row locked before the fence is read so the fence and the write see one committed state — `DROPPED_FROM_OBSERVATION` → `delete_node(reason=<candidate reason>, cascade="contained")`, `RELOCATED(renamed)` → the name patch, `RELOCATED(transferred)` → `delete_edge` on the parent's containment edge only — each behind **the fence**: no create/update `BatchEvent` on the target from a committed batch outside this run's produced set after the candidate record's `recorded_at`; `Entity.version` is never consulted. A transfer is fenced on the edge it ends as well as on the node: an edge re-created since the record was derived carries a `link` event on the edge and no update on the child, and it rejects the verdict too. **The delete licence is bound to the row:** `grid.reconcile` stands in for `grid.delete` only inside `tap_grid.write_guard.reconcile_write_scope`, which the verb opens around each write for the rows the verdict entry names — the candidate, and for a transfer the parent's containment edge — derived from the entry and never from the operation; the backstop compares the delete ops' targets to that set, so an operation formed for the wrong row is refused rather than licensed by its own target, and a defect in the verb cannot widen a verdict past the row it judged. The scope is a contextvar, not a capability: in-process code could open it, as it could `unguarded_write`, so the collectors-never-retire walk forbids naming either — a lint-guarded trust boundary, stated as such. A tombstone is also fenced against a **contradiction** (Issue# 656 - tap, `-9`): before the write, the target's contained closure — `tap_grid.services.contained_closure_locked`, the cascade's own discovery, locked and re-discovered under the locks until stable, gated by `grid.reconcile` because taking locks is not a read — is checked for a node observed since the record was derived by any batch that has not failed (an open batch may commit a moment later); one found, or a closure over the cap, refuses the tombstone as `contradicted` with the descendants named. Every entry records `applied: {write, outcome ∈ applied | rejected_stale | refused | not_applicable | contradicted, error}` and the record sums them. Resolution atomicity (-5) is the identity gate's (`resolve_identity`, `req-grid-import-grift-identity`); the verb never mints. **Not built here:** scoped authority (Future), edge re-derivation (`req-grid-reconcile-falsifier-5`), the bulk-absence breaker (`req-grid-reconcile-breaker`, Backlog).

#### Implementation
`reconcile(run, scope_statement)` is called once, as a run's final phase. It walks the declared descent outer-in; for each parent it checks the per-parent prerequisite, derives candidates, invokes the registered falsifier with the run's credential context, and applies each verdict through the delete verb with reason, metadata and cascade. There is deliberately **no per-tier public entry point**: an API a caller can invoke per tier is an API a caller can invoke out of order, and ordering is a rule.

**Withdrawal takes the same path.** A retirement licensed by a narrowed scope rather than by a listing routes through the same authority check, freshness fence, cascade and audit record; only its evidence differs. And an **unknown** scope must never read as a narrowed one: a run that cannot enumerate what its credential may reach has no comparable predecessor claim and withdraws nothing. Only a declared selection compared against a previous declared selection establishes that a member left.

**Authority** comes from the collector's run configuration — reconciliation is a capability distinct from read, enabled per install and **off by default**, so additive-only remains the behaviour until an operator turns it on.

**Budget.** A maximum number of candidates handed to falsifiers per run (`req-grid-reconcile-verb-3`; one batched call may carry several), declared beside the authority on the run's configuration, with no default: the sensible number depends on the source's economics rather than on TAP, so each configuration states it (`req-tap-cares-runconfig-reconcile-2`). Exhaustion yields `UNDETERMINED(budget)` for every remaining candidate plus one warning naming how many were left. A pass never half-finishes, and never fails a run.

**Atomicity and staleness.** Resolution and creation are one service-owned transaction: two writers can otherwise both find no live row and both mint, and with a deliberately non-unique natural key (`req-grid-entity-natural-key`) the database does not break the tie. A verdict is validated at application time against a **fence** — a reconciliation generation — because `Entity.version` cannot be relied upon for this: an unchanged re-observation deliberately may not bump it, so optimistic concurrency alone would let a stale absence verdict survive a newer successful observation. The run that produced an observed set owns it; topology records what the grid last believed, not what this run saw.

#### Development
Constraint from `tap#140`: reconcile authority is its own capability. The collector/decider split is the same one that keeps collectors network-blind and replayable in the plugin reliability work — a collector that could retire rows would have to be trusted as well as correct.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-verb-1 | Collectors never retire | Implemented | No collector code path calls a delete or purge verb; a test walks collector modules and fails if one does. | Mechanical, CI: `tap_cares/tests/test_collectors_never_retire.py` walks `tap_cares/collectors/**` and every installed plugin's `collectors/` package by AST — delete verbs, `write_batch`, `reconcile`, the lock-taking `contained_closure_locked`, the internal bypasses, the write-guard scopes (`reconcile_write_scope`, `unguarded_write`, `service_write_scope`) and the run-configuration key — with a positive control and a coverage check. |
| req-grid-reconcile-verb-2 | Off by default | Implemented | With no reconciliation authority configured, a run retires nothing and says so. | `test_reconcile_verb.py::TestAuthorityOff` (no probe runs, every entry `not_judged`, `authority: "off"`); `test_completeness_flow.py::test_the_run_ends_with_a_verdict_record_that_says_authority_is_off` end to end through `run_collection`. |
| req-grid-reconcile-verb-3 | Budget bounds the pass | Implemented | With the budget exhausted, remaining candidates are `UNDETERMINED(budget)`, the run succeeds, and the shortfall is recorded. | `TestBudget`: budget 5 over 15 candidates → 5 judged and applied, 10 `UNDETERMINED(budget)`, `budget: {5, 5, 10}`, warning `[edf1]`. The budget counts candidates handed to falsifiers, since batch is the interface. |
| req-grid-reconcile-verb-4 | Stale verdicts rejected | Implemented | A verdict from an older generation applied after a newer successful observation is rejected, including when `Entity.version` did not change. | Review acceptance case. `TestTheFence`: a re-observation after derivation → `rejected_stale`; the same with the version bump undone at the row; this run's own batches never fence its verdicts; a transfer whose ownership edge was re-created since derivation → `rejected_stale` on the edge's own `link` event, the fresh edge live. |
| req-grid-reconcile-verb-5 | Resolution is atomic | Implemented | Two concurrent resolutions of the same absent key yield one live identity in the intended scope, or a recorded conflict; no edge is left pointing at a losing identity. | Review acceptance case. Identity resolution is the gate's (`resolve_identity` under the identity lock, `req-grid-entity-identity-lock`; `test_grift_identity.py::TestTwoWriters`); the verb never mints. `TestAtomicity`: two concurrent reconciles of one candidate → one tombstone, one pipeline noop, no live edge onto it. |
| req-grid-reconcile-verb-6 | Ordering enforced | Implemented | There is no public per-tier entry point; the walk is outer-in within the verb. | `test_there_is_one_public_entry_point`: `reconcile` is the only reconciliation name `tap_grid.services` exports; the walk is the candidate record's surface order, derived outer-in. |
| req-grid-reconcile-verb-7 | Unknown scope withdraws nothing | Implemented | A run whose scope enumeration is unknown produces no `scope_withdrawn` retirement. | Review acceptance case: selection shrinks. `TestWithdrawal::test_an_unknown_previous_scope_withdraws_nothing` (no previous run offered → no withdrawn candidate → nothing retired, whatever the falsifier says). |
| req-grid-reconcile-verb-9 | Contradiction fenced at apply | Implemented | A tombstone whose contained closure, read under locks at apply, holds a node this run observed live (the derivation invariant re-asserted — a re-parent leaves only a `link` event) or a node observed since the candidate record was derived — by any batch that has not failed, an open one included — is `contradicted` at apply; the closure is read as the cascade reads it before writing (locked, re-discovered under the locks until stable; `tap_grid.services.contained_closure_locked`, gated by `grid.reconcile`), nothing is written and the record names the descendants. | Issue# 656 - tap. `TestContradiction`: a descendant observed after derivation; one attached between the first look and the locks; one observed in a still-open batch; the locked read denied to a `grid.read` actor. `applied.contradicted` sums them; log `[2611]`. |
| req-grid-reconcile-verb-8 | Withdrawal is not privileged | Implemented | A `scope_withdrawn` retirement passes the same authority, freshness, cascade and audit path as any other. | `TestWithdrawal::test_a_withdrawal_retires_through_the_same_path`: the withdrawn children are tombstoned with reason `scope_withdrawn` and the same `reconcile` audit metadata as a dropped candidate. |

#### Future
Scoped authority — restricting an actor's reconciliation to named entity types or dimensions rather than the present all-or-nothing — is backlogged.

---

### No Time-Based Hysteresis
----
RID: `req-grid-reconcile-hysteresis`

Status: `Proposed`

There is no retention window. A retirement is licensed by evidence, not by elapsed time, and the completeness gate *is* the hysteresis.

#### Status Details
Proposed. Ruled 2026-09-15, then narrowed the same day when `req-grid-reconcile-evidence` established that a completed enumeration is not a consistent snapshot.

#### Implementation
A retention window — delete what has not been seen for N days — is absence of evidence with a timer attached. It establishes nothing about the source; it establishes that the collector has not said otherwise for a while, and it fails in both directions at once: a genuinely removed object stays live for the window, and a real object is retired when the collector was merely broken for the window, with no record distinguishing the two. It is what a system settles for when it has no completeness signal.

Under evidence that permits the inference, one observation suffices: a candidate absent from an enumeration whose attributes license absence is dropped from observation *now*, and waiting adds only staleness. A count check that reconciles is part of that evidence but is not sufficient on its own — where the surface cannot establish source consistency, the corroborating probe must establish that the **identity** is gone rather than merely unlisted (`req-grid-reconcile-falsifier`). Where the enumeration cannot license absence on its own — `source_consistent: unknown`, which is the common case — the corroboration required is a **second independent observation** of a different kind (the direct probe), not a repetition of the same observation after a delay. Verdicts carry their evidence strength for the record, never as a threshold to be accumulated.

#### Development
The field's common practice is the opposite: inventory and directory systems use retention windows (measured in days) because their collectors cannot report completeness. The choice here is only available because the evidence contract exists; if a type's evidence can never license absence, the correct answer is that the type is not reconcilable, not that a clock decides.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-hysteresis-1 | No elapsed-time threshold | Proposed | No code path retires a node on the basis of time since last observation. | |
| req-grid-reconcile-hysteresis-2 | Probe corroboration where required | Proposed | For a type whose enumeration cannot establish source consistency, a retirement requires a direct probe in addition to the enumeration. | |
| req-grid-reconcile-hysteresis-3 | Strength recorded, not thresholded | Proposed | Evidence strength is recorded on the retirement and is not accumulated across runs to reach a threshold. | |

#### Future
If a source is ever found whose enumeration is snapshot-consistent, its types may retire on the enumeration alone, and this requirement's second criterion becomes conditional on the source rather than universal.

---

### Bulk-Absence Circuit Breaker
----
RID: `req-grid-reconcile-breaker`

Status: `Backlog`

**Per parent.** A parent whose verdicts would retire an implausible share of what the run observed for it **stops before applying any retirement or other graph mutation for that parent's subtree**, records why in the run record, and waits for an operator. Healthy parents in the same run apply normally — the quarantine is scoped to the parent that tripped, never to the whole run, because a run that walks two hundred repositories should not have one bad credential block the other hundred and ninety-nine. Nothing already applied is rolled back; the trip prevents the tripped parent's writes rather than reversing anyone else's.

#### Status Details
**Backlog (ruled 2026-09-17): deferred until the identity and retirement work it guards is running.** The design below is kept as the record — it is settled after three review rounds on #549, but it is not on the make-it-work path. It becomes live work in the phase that first switches retirement authority on.

Proposed, for the phase where retirement authority is first switched on. The budget in `req-grid-reconcile-verb` bounds how many falsifier calls a run may make; this bounds how much of the graph one run may retire. They are different limits: a run can stay well inside its probe budget and still convict everything it looked at, because the failure that produces mass absence — a credential that lost a scope, a source that returned an empty listing, a collector pointed at the wrong account — makes every probe answer cheaply and consistently wrong.

#### Implementation
**The shape, and the failure it is for.** Every system that ships an absence sweep eventually ships this, and the ones that did not are the cautionary tales. HashiCorp deprecated `terraform refresh` for exactly this scenario: *"If you have misconfigured credentials for one or more providers, Terraform may be misled into thinking that all of the managed objects have been deleted, causing it to remove all of the tracked objects without any confirmation prompt."* The same shape reached production in Backstage, where an ambiguous entity read by an orphan sweep as parentless deleted the live record.

**Evaluated per parent, not per run.** The denominator is the observed set of **one parent under the run's scope statement**, and every parent is evaluated independently. A run-wide denominator is not sufficient and is the evasion this requirement exists to close: a run that walks two hundred repositories and loses its credential for one of them would divide that one catastrophe by the whole run's observed set and stay comfortably under any threshold. `reconcile` already walks the declared descent outer-in, checking a prerequisite per parent, so the per-parent observed set is the quantity it already has in hand. One tripped parent quarantines its own subtree's retirements; healthy parents in the same run are unaffected and apply normally.

**Two dimensions, because either alone is wrong.** The breaker trips when the retiring **share** of what the run observed exceeds a threshold **and** the absolute number of retirements reaches a floor. Both are needed: a bare count cannot tell a small scope's ordinary churn from a large scope's catastrophe, and a bare share cannot tell them apart either — three objects observed with two retired and three thousand observed with two thousand retired are the *same* 67% share, and only the second is implausible. The share catches the credential failure; the floor keeps a three-object scope from tripping on ordinary churn. DataHub's default is a 75% relative change and it stacks two further breakers beneath it: one for a source that reported a failure, and one for a source that produced no metadata at all, *"a fail-safe mechanism to prevent the accidental deletion of all entities"*. Microsoft Entra ships the same control as an export-deletion threshold, defaulting to 500, which *"stops before deleting any object"* and quarantines the job for an administrator to allow or reject.

**Deferral, not discard — this is the part worth copying exactly.** When DataHub trips, it carries the previous run's state forward so the retirement is applied by the next *successful* run rather than being forgotten. A breaker that drops the verdicts converts one loud failure into a silent one: the next run sees a smaller delta and the absence is never noticed again. So a tripped run preserves its verdicts, marked unapplied, and the operator either releases them or a later complete run supersedes them.

**Quarantine is an operator decision, not a retry.** A tripped run does not retry itself on the next schedule, because the condition that tripped it is usually still true, and a loop of tripped runs reads as noise. It waits, visibly, with the scope and the share recorded.

**The default is on.** A breaker that must be enabled is absent on every instance nobody configured, which is every new instance. The threshold is operator-tunable; the breaker's existence is not.

#### Development
The defaults worth arguing about are the share and whether an empty observed set is special. It is: a scope that observed nothing at all cannot license retiring everything it previously believed, and that is a distinct case from a partial read — DataHub treats it separately for that reason.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-breaker-1 | Share and floor together | Backlog | The breaker trips only when the retiring share of the observed set exceeds the threshold **and** the retirement count reaches the floor. A fixture retiring two of three passes (same share, below the floor); two thousand of three thousand trips; and a fixture above the floor but below the share threshold passes, so neither dimension alone decides. | Corrected on review (Codex on #549): the original examples were both 67% and could not be distinguished by share alone. |
| req-grid-reconcile-breaker-6 | Evaluated per parent | Backlog | The share is computed against one parent's observed set under the run's scope statement, and each parent is judged independently: a fixture where one parent would retire its whole subtree while two hundred others are healthy trips for that parent and applies the rest. A run-wide denominator fails this test. | Codex on #549: a localized catastrophe divided by a run-wide observed set evades any global threshold. |
| req-grid-reconcile-breaker-7 | The run record is written, the graph is not | Backlog | A tripped parent writes its run-record entry naming the scope, the share and the count, and mutates no entity or edge. | Resolves the "stops before writing anything" ambiguity (Codex on #549). |
| req-grid-reconcile-breaker-2 | An empty observation never licenses retirement | Backlog | A scope whose run observed nothing retires nothing, regardless of the threshold, and records the reason. | The credential-lost-a-scope case. |
| req-grid-reconcile-breaker-3 | Deferral, not discard | Backlog | A tripped run preserves its verdicts as unapplied; a later complete run can supersede them, and nothing is silently dropped. | The failure mode a discarding breaker creates. |
| req-grid-reconcile-breaker-4 | Quarantine, not retry | Backlog | A tripped run does not re-attempt on its next schedule; it waits for an operator decision, with scope and share recorded. | |
| req-grid-reconcile-breaker-5 | On by default | Backlog | The breaker applies with no configuration; only its threshold is tunable, and a test asserts a fresh instance is protected. | |

---

### Absence Has Three States On Every Surface
----
RID: `req-grid-reconcile-absence-states`

Status: `Backlog`

**Retired**, **not seen by this run**, and **not observable by this credential** are three different facts, and no surface may collapse them into two.

#### Status Details
**Backlog (ruled 2026-09-17): deferred until the identity and retirement work it guards is running.** The design below is kept as the record — it is settled after three review rounds on #549, but it is not on the make-it-work path. It becomes live work in the phase that first switches retirement authority on.

Proposed. The verdict vocabulary in `req-grid-reconcile-falsifier` already distinguishes them at the moment of *decision* — that is what `UNDETERMINED(forbidden | errored | rate_limited | budget | scope_unknown)` is for. This requirement carries the distinction outward to every place absence is *rendered*: run records, reports, panels, the read path, and anything an AI helper reads. A verdict that is honest inside the engine and lossy on the way out has not helped.

#### Implementation
**The naming already exists in the field.** AWS Config enumerates configuration-item status as `OK`, `ResourceDiscovered`, `ResourceNotRecorded`, `ResourceDeleted` and `ResourceDeletedNotRecorded` — deletion and observability factored **orthogonally**, so "we did not record this" can never be read as "this is gone". That factoring is the requirement; the names here stay ours.

**Why it is a correctness rule rather than a presentation preference.** This is the standing `presence-is-not-correctness` rule applied to absence: a `bypass_actors` field missing from an API response once rendered as "nobody can bypass", produced by a credential that simply could not look. Absence of evidence must never render as evidence of absence. A tombstone means TAP observed the object leave; a blank means TAP did not look, or could not.

**What it forbids concretely.** A node that is live but unobserved by this run is not rendered as retired. A scope the run could not read contributes no absence at all, and says so. A report that lists "retired this run" alongside "unobserved this run" labels which is which. A count of absent objects is never a count of retirements.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-absence-states-1 | Three states, never two | Backlog | Retired, unobserved-this-run and not-observable are distinct in the run record and in every surface derived from it; a test asserts all three appear for a fixture that produces one of each. | |
| req-grid-reconcile-absence-states-2 | A credential that could not look reports nothing gone | Backlog | A scope whose read was forbidden or errored contributes no absence and renders as not-observable, never as retired or as zero. | Directly the `bypass_actors` failure. |
| req-grid-reconcile-absence-states-3 | Counts are labelled | Backlog | No surface reports a single "absent" total; retirements and unobserved rows are counted separately. | |

---

### Edge Authority
----
RID: `req-grid-reconcile-edge-authority`

Status: `Implemented`

An edge whose source relationship has gone is not found absent by anything today: node reconciliation (`req-grid-reconcile-verb`) retires nodes, and re-deriving a derived edge from its source content (`req-grid-reconcile-falsifier-5`, Proposed) covers only edges derived from declared content. A collector that reads *every* relationship of one kind at one node, and finds fewer than the grid holds, has no way to say "the rest are gone". This requirement lets it **state completeness for a scope**, and starts by only *proposing* what that statement would remove. The build is Issue# 919 - tap (the statement and the dry-run) and Issue# 920 - tap (the later flip to apply); the epic is Issue# 911 - tap.

#### Status Details
Implemented. The dry-run is Issue# 919 - tap (criteria 1 to 8 and 10); applying, the whole-scope hold, its release and the batch page are Issue# 920 - tap (9 and 11 to 15). Applying rides the run's reconcile phase, which runs only on a successful run that recorded a candidate record (`req-grid-reconcile-candidates`); a run without one keeps its proposals as a dry-run. Dimension-scoped statements wait on per-run collector configuration (Issue# 907 - tap); the field is reserved so the statement does not change shape when they arrive.

The statement is `edge_cases.authority` in `grift-document.schema.json`; preflight is `tap_grid/grift/importer.py::_validate_edge_cases`; the judging and recording is `::_apply_authority_claims`, which runs last in a batch's transaction, after every write and sweep, so the scope is read as the batch leaves it; the read boundary is `::_producing_run_opened`. Applying is `tap_grid/reconcile.py::_apply_edge_authority`, inside `reconcile_run`; the release is `tap_grid.services.release_edge_authority_hold` (`manage.py release_edge_authority_hold`); the page is `tap_web/panels/batch_viewer`. The run record is `tap_cares/collectors/base.py::submit_grift` (`EDGE_AUTHORITY_PROPOSED`, site `a19a`). Tests: `tap_grid/tests/test_grift_edge_authority.py`, `tap_grid/tests/test_reconcile_edge_authority.py`, end to end through a collection run `tap_cares/tests/test_edge_authority_run.py`, the release `tap_cares/tests/test_edge_authority_release.py`, and the page `tap_web/tests/test_batch_viewer_edge_authority.py`.

#### Implementation
**The statement.** A batch carries an optional `edge_cases` section whose one defined member here is `authority`, an array of claims. One claim is:

```json
{
  "edge_type": "DEPENDS_ON",
  "anchor": { "entity_type": "package", "key": { "ecosystem": "npm", "name": "left-pad" } },
  "direction": "outbound",
  "read": "complete"
}
```

`anchor` names a node in the id or key form of `req-grid-import-grift-edge-endpoints`. `direction` is `outbound` or `inbound`: the edges leaving or arriving at the anchor. `read` is the producer's own statement of how it read the scope: `complete`, `partial` or `failed`. A field `dimensions` is reserved and refused while it is present.

**The claim and its scope.** "For this edge type, at this anchor, in this direction, the batch's edges are the TOTAL allowed set." The scope is **dominant**: it is every live edge of that type at that anchor in that direction, whoever wrote it, not only the claimant's own. Collectors state their own authority; how two collectors' claims over one scope are settled is not defined here (Issue# 907 - tap), and until it is, a claim may remove an edge another collector wrote. That is accepted and stated.

**The asserted set is derived, never listed.** It is the batch's own edges of that type attached to the anchor in that direction: the ones the importer created, the ones it found, and the ones it **skipped because an endpoint did not resolve** (an unresolved target counts as asserted, so a relationship the batch said exists but could not be wired is never proposed for removal on that account). Every other live edge in scope is a proposed removal.

**One claim per scope; all rules together.** A batch carries at most one claim per (edge type, anchor, direction). Where several rules of the producer emit one edge type at one anchor, all of them contribute to the batch before the one claim is made; a claim made after only some rules ran would propose removing what the others assert.

**Read status per anchor.** Only `read: complete` licenses a proposal. `partial` and `failed` are recorded as `not_claimed` with their status and propose nothing. A claim with no `read` is invalid, never defaulted to complete. The obligation sits with the producer: a sub-call that failed for an anchor must never be reported as a complete read that found nothing, because "found nothing" and "could not look" are different facts and only the first licenses removal (`req-grid-reconcile-absence-states`).

**Dry-run.** For each `complete` claim the importer computes the proposed removals and records each as a `BatchEvent` of a **distinct type** (`authority_proposed`), never `unlink`: an `unlink` event means the removal happened. Each proposal carries the edge id, its identity, the claim's scope and the claim's read status. The job result counts the proposals. No edge is removed, ended or changed. A later change that applies a proposal records `unlink` with reason `authority` and the scope.

**The fence.** A proposal is judged against the edge's row, locked, as reconcile's verdicts are (`req-grid-reconcile-verb-4`): if any committed batch other than the claiming one created, updated or linked the edge after **the producing run opened**, the proposal is recorded `rejected_stale` and stands for nothing, because that batch saw the edge more recently than the claim's read began. **This run's other batches count.** Reconcile's fence exempts a run's own observations because they are its evidence; here they are the opposite: a run that wrote an edge in one batch and claims, in another, a complete scope that does not assert it has contradicted itself, and the contradiction is not a licence to remove the edge. The boundary is the run's opening, not the import batch's: a collector reads its source before it submits, so the batch that carries the claim opens after the read it describes, and fencing from there would let an edge observed in between be proposed for removal. A collection run opens its lifecycle batch before any collector code executes (`req-tap-cares-collector-run-collection-10`), so that opening precedes every read the claim rests on. The boundary is derived from the run that submitted the batch, never supplied by the document. A claim that arrives with no producing run has no read boundary; it is recorded `not_claimed` with reason `no_read_boundary` and proposes nothing. The same fence is applied again when a proposal is applied.

**A claim is not a licence.** Permissions come from the actor, not the action (ruled 2026-10-02). A batch states a claim; it does not arm itself. As reconciliation authority is the run's operator-armed configuration and no collector code can set it (`req-grid-reconcile-verb`), applying a proposal needs that same armed authority. The dry-run needs no reconciliation authority, because it changes nothing.

**A proposal is a read.** Computing proposals enumerates live edges in a scope, whoever wrote them, and records their ids and identities where the submitter can see them. Importing a batch (`grid.import_grift`) is a different capability from reading the grid (`grid.read`), so the importer authorises `grid.read` in the import's scope before it computes any proposal, as it authorises `grid.delete` before executing a `deletes` section. A submitter that may import but not read is refused the claim with nothing proposed, rather than learning the grid through the claim.

**As built (Issue# 919 - tap).** The places the text above leaves open are settled as follows, each on the side that proposes less:

- *The producing run* is the batch the caller is bound to when it imports, if that batch carries the run's reconcile configuration. A collection run opens its lifecycle batch with that stamp before any collector code executes and binds it for the whole run, so its `started_at` is the boundary. The document cannot supply it: a stamp on the claiming batch's own metadata names nothing.
- *The fence* counts a create, update or link event from any batch but the claiming one, whatever that batch's status: an event the importer can read was committed, and a long-lived open batch's committed write is an observation all the same. Every claimed anchor is locked, in id order, before any scope is read. An edge is created only under a lock on both its endpoints, so the record is the whole scope: an edge created at the anchor concurrently either committed before the read, or waits for the claiming batch to commit. The proposed edges are then locked in id order too, so two writers judging overlapping scopes never wait on each other (the lesson of Issue# 943 - tap), and an edge another writer ended before the lock is dropped from the proposals.
- *An anchor that names nothing* (an id that is not a live node, a key that finds none) proposes nothing: the claim is `not_claimed` with reason `anchor_unresolved`. An anchor key that names more than one node fails the batch as `identity_ambiguous`.
- *A skipped edge* names an endpoint nothing live answers to, so no live edge in scope can be it. The claim lists it among what it asserts, by its skip event, and it protects nothing it could not.
- *An internal-only edge type* (`req-grid-edge-internal`) cannot be claimed: its removal belongs to the subsystem that owns it, and the generic path that would apply a proposal refuses it. Preflight fails the document as `authority_internal_edge_type`. Edge types are otherwise open, as for the edges themselves: a type with no live edge in scope proposes nothing.
- *The records* are one event type, `authority_proposed`. Each proposal is an event on the edge (`metadata.record: "proposal"`, its outcome `proposed` or `rejected_stale`, the claim, the edge's identity, and for a stale one the batches that observed it). Each claim's outcome is an event on the batch (`metadata.record: "claim"`): `claimed`, or `not_claimed` with a reason (`partial`, `failed`, `no_read_boundary`, `anchor_unresolved`), with its counts. The import result carries the claims and `edges_proposed`; a collection run's record carries `EDGE_AUTHORITY_PROPOSED` with the counts and each claim's event id. A batch that fails rolls its records back with it.

**Applying (Issue# 920 - tap).** With the run's reconciliation authority armed (`-9`), the reconcile verb, as the run's final phase and inside its transaction, after the node verdicts, applies the run's `proposed` proposals: those recorded by any batch the run produced.

- Each edge is locked. One no longer live is `gone`. One of an internal-only type is `refused` (`req-grid-edge-internal`).
- The fence of `-8` is applied again to the locked row (`-11`), against the claim's own recorded read boundary and excluding the claiming batch. An edge created, updated or linked since is `rejected_stale`.
- The rest are removed through the ordinary edge delete, as an `unlink` with reason `authority` (`req-grid-service-delete-reason`). The claim, the proposal's event id and the run are in its metadata (`-12`). An edge proposed by two claims is removed once.
- With authority off, nothing is applied, and the record counts the proposals left unapplied.

The record is the `edge_authority` part of the run's reconcile record: counts by outcome, each held claim, and one entry per proposal.

**The whole-scope hold.** A claim that asserted none of its scope, while three or more live edges were in it, would remove all of them. That is the shape of a read that silently came back empty: a credential that lost a permission, or a source that returned an empty listing. It is the case `req-grid-reconcile-breaker` exists for, and this is that breaker's first, narrow form. Such a claim is **held** (`-13`):

- None of its proposals is applied. Each is recorded `held`, not dropped, so the removal is deferred rather than forgotten.
- The claim is listed with its scope and count in the record, the run's job result and a warning log line.
- The run's other claims apply normally.

A hold is not retried. It clears one of two ways:

- *Superseded.* A complete claim over the same scope whose read began later, by its recorded read boundary and not by when its claim was written, supersedes the hold. If the empty read was a fault, the edges are asserted again and nothing is proposed; if not, the later run holds again. Either way the old hold stays as the history of its run and can no longer be released: the newer read's outcome stands, never a release made on the older one.
- *Released* by an operator (`-14`).

**Release.** Releasing a hold is the same kind of decision as arming: a person letting removals through. So it needs `cares.arm_reconcile`, which only operators hold, and not `grid.reconcile`, which the collector's program actor holds. The check is at `tap_grid`'s own service boundary, so no path below it lets a run release its own hold. `manage.py release_edge_authority_hold <run batch id> [--claim <claim event id>] --as <operator>` applies the held proposals through the same path as applying, each re-locked and re-fenced. It records who released them, and when, in the run's record. A hold already released, or a run with none, releases nothing. A hold superseded by a complete claim over the same scope whose read began later is not released; the record names the claim that superseded it. Before asking, the release holds each held claim's anchor, the lock the importer takes before it reads a scope, so a newer claim still being written is waited for and seen, never missed.

**Shown.** The run's batch page shows the edge authority record (`-15`): the counts, each held claim with its scope, its count and the release command, and each removal with its outcome.

#### Development
This requirement is deliberately *dominant*: an edge between two nodes has no owner other than whoever last asserted it, so removal is decided by what the complete read of the scope found, not by who wrote the edge. The cost is that a false "complete" deletes real edges, which is why `read` is mandatory per anchor and why the first form removes nothing. The cautionary tales are the ones `req-grid-reconcile-breaker` already records (Terraform's refresh warning, DataHub's stale-entity breaker), and that Backlog requirement is the guard that would sit beside an apply mode.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-reconcile-edge-authority-1 | The Statement Shape | Implemented | A batch's `edge_cases.authority` claims carry `edge_type`, `anchor`, `direction` and `read`; a claim with no `read`, an unknown `direction`, or a `dimensions` field is refused with nothing written. | `dimensions` reserved for Issue# 907 - tap. Preflight also refuses an internal-only edge type and an anchor key that could never resolve. `tap_grid/tests/test_grift_edge_authority.py::TestTheStatementShape`. |
| req-grid-reconcile-edge-authority-2 | Dominant Scope | Implemented | The scope is every live edge of the type at the anchor in the direction, whoever wrote it; proposals are not limited to the claimant's edges. | `::TestTheDryRun::test_every_live_edge_in_scope_the_batch_does_not_assert_is_proposed`, `::test_the_scope_is_one_type_in_one_direction`. |
| req-grid-reconcile-edge-authority-3 | Asserted Is Derived | Implemented | The asserted set is the batch's own edges of the type at the anchor in the direction, including found edges and edges skipped for an unresolved endpoint; everything else live in scope is proposed. | An unresolved target counts as asserted, listed by its skip event. `::TestTheDryRun::test_a_new_edge_the_batch_writes_is_asserted`, `::test_a_skipped_edge_counts_as_asserted`. |
| req-grid-reconcile-edge-authority-4 | One Claim Per Scope | Implemented | Two claims for one (edge type, anchor, direction) in a batch fail the batch as `duplicate_authority_claim`. | All of a producer's rules contribute before the claim. An anchor named by id and by key is one scope. `::TestOneClaimPerScope`. |
| req-grid-reconcile-edge-authority-5 | Only A Complete Read Licenses | Implemented | A `partial` or `failed` claim proposes nothing and is recorded `not_claimed` with its status; only `complete` proposes. | A failed sub-call is never a complete read that found nothing. `::TestOnlyACompleteReadLicenses`. |
| req-grid-reconcile-edge-authority-6 | Dry-Run Removes Nothing | Implemented | A claim produces `authority_proposed` events, a distinct type, and changes no edge; no `unlink` event is written on an authority claim in this slice. | `unlink` means the removal happened. `BatchEventType.AUTHORITY_PROPOSED`; `::TestTheDryRun::test_nothing_is_removed_ended_or_changed`. |
| req-grid-reconcile-edge-authority-7 | Proposals Are Recorded Whole | Implemented | Each proposal records the edge id, its identity, the claim's scope and read status, and the job result counts them. | A reader can hand-check the set before any flip. `::TestTheDryRun::test_each_proposal_is_recorded_whole_and_counted`; `tap_cares/tests/test_edge_authority_run.py`. |
| req-grid-reconcile-edge-authority-8 | Stale Claims Fenced From The Run's Opening | Implemented | A proposal is evaluated against the locked edge row; an edge created, updated or linked by any committed batch other than the claiming one, this run's other batches included, after the producing run opened is `rejected_stale`. The boundary is derived from the submitting run, never from the document; a claim with no producing run is `not_claimed` (`no_read_boundary`) and proposes nothing. | Patterned on `req-grid-reconcile-verb-4`, without its own-run exemption. The import batch opens after the read, so it is not the boundary. The fence again at apply is `-11`. `::TestTheFence`, `::TestAConcurrentWriter`; `tap_cares/tests/test_edge_authority_run.py`. |
| req-grid-reconcile-edge-authority-9 | A Claim Is Not A Licence | Implemented | Applying a proposal needs the run's operator-armed reconciliation authority; a batch cannot arm itself, and the dry-run needs no authority because it changes nothing. | Keeps `req-grid-reconcile-verb-1`'s separation of deciding and collecting. Applying is Issue# 920 - tap; the dry-run reads no authority. `tap_cares/tests/test_edge_authority_run.py::TestArmedRuns`. |
| req-grid-reconcile-edge-authority-10 | A Proposal Is A Read | Implemented | Before computing any proposal the importer authorises `grid.read` in the import's scope; a submitter holding `grid.import_grift` without `grid.read` is refused the claim and nothing is proposed or recorded about the scope. | Every role holding import also holds read today; this makes that a check rather than a coincidence. The refusal fails the batch, as the other read gates do. `::TestAProposalIsARead`. |
| req-grid-reconcile-edge-authority-11 | The Fence Holds At Apply | Implemented | Applying a proposal re-applies `-8`'s fence to the locked edge row at apply time; a proposal the fence now rejects is not applied. | Issue# 920 - tap. Split from `-8`, which holds the dry-run's fence. `tap_grid/tests/test_reconcile_edge_authority.py::TestTheFenceAtApply`. |
| req-grid-reconcile-edge-authority-12 | Applied As An Authority Unlink | Implemented | An applied proposal removes the edge through the ordinary edge delete, recorded as `unlink` with reason `authority`, carrying the claim, the proposal's event id and the run; an edge proposed by two claims is removed once, and an edge no longer live is `gone`. | Issue# 920 - tap. `tap_grid/tests/test_reconcile_edge_authority.py::TestApplying`. |
| req-grid-reconcile-edge-authority-13 | A Whole Scope Is Held | Implemented | A claim that asserted none of a scope holding three or more live edges applies nothing: each proposal is recorded `held`, the claim is listed with its scope and count, and the run's other claims apply. A hold is not retried. | The first, narrow form of `req-grid-reconcile-breaker`. Issue# 920 - tap. `tap_grid/tests/test_reconcile_edge_authority.py::TestTheWholeScopeHold`. |
| req-grid-reconcile-edge-authority-14 | Release Is An Operator Decision | Implemented | Releasing a hold needs `cares.arm_reconcile`; the collector's program actor, which holds `grid.reconcile`, cannot release. A release applies the held proposals re-locked and re-fenced and records who released and when; a hold already released releases nothing, and one superseded by a complete claim over the same scope whose read began later (ordered by read boundary, not by when the claim was written) is not released and names that claim. | Issue# 920 - tap. `tap_cares/tests/test_edge_authority_release.py`. |
| req-grid-reconcile-edge-authority-15 | Shown On The Batch Page | Implemented | The run's batch page shows the edge authority record: the counts, each held claim with its scope, count and release command, and each removal with its outcome. | Issue# 920 - tap. `tap_web/tests/test_batch_viewer_edge_authority.py`. |


## Cross-References

- `tap_grid/specs/spec-grid-entity.md` — `req-grid-entity-natural-key` (assigned ids, derived keys, the key document), `req-grid-entity-tombstone-managers` (where tombstone state lives), `req-grid-entity-cascade` (edge-directed cascade).
- `tap_grid/specs/spec-grid-service-delete.md` — `req-grid-service-delete-tombstone` (the existing tombstone contract), `req-grid-service-delete-reason` (reason and metadata), `req-grid-service-delete-cascade` (contained-subtree cascade and its authority).
- `tap_grid/specs/spec-grid-history.md` — the record clock, which `req-grid-reconcile-evidence` distinguishes from the source clock.
- `tap_grid/specs/spec-grid-import-grift.md` — `req-grid-import-grift-removals`: the importer does not infer deletion from absence, and removals are imperative and reason-carrying. Reconciliation produces removal targets; it does not change that stance.
