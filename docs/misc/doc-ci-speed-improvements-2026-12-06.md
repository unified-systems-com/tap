---
title: CI speed improvements: where a PR update's hours go
date: 2026-12-06
status: proposal
reviewed_commit: bb43abb2
audience:
  - developer
  - llm
related:
  - .github/workflows/product-lines.yml
  - .github/workflows/core-ci.yml
  - .github/workflows/ai-review.yml
---

> A read-only analysis by make-it-fast-support of one week of tap CI (2026-11-29 to 2026-12-06), asked
> for by George. Nothing was changed. Estimates are marked as estimates; everything else comes from
> the GitHub Actions API. Line numbers are as of `bb43abb2`.

# CI speed improvements

## The goal

One PR update — push, CI, AI review, fixes — should take about 15 minutes. Today it routinely takes
hours.

## What the week shows

145 merged tap PRs (release PRs excluded) and 433 `product-lines` runs.

| Measure | Value |
| --- | --- |
| `product-lines` run, wall clock | median 14.8 min, p90 21.0 min (includes red and partial runs) |
| `line / core_ci line` job (what `gate` waits on) | median 19.4 min, p90 23.3 min (40 green PR runs) |
| `Test lane — core_ci` step inside that job | median 16.8 min |
| pytest itself in that step (run 47674172287) | 777 s (12:57) for 11,931 tests, `-n auto` = 4 workers |
| every other job (cold-boot, upgrade, from-zero, api-fuzz, lean-boot, checks) | 5.2 min or less, all in parallel with `line` |
| AI review (runs alongside CI, not after it) | median 4.2 min, p90 8.5 min |
| CI runs per PR | median 2, p75 4, p90 6, max 12 |
| PRs needing 4 or more CI runs | 56 of 145 |
| runs cancelled by a newer push (`cancel-in-progress`) | 78 of 433 (18%) |
| PR open to merge | median 1.4 h, p75 2.6 h, p90 10 h (excludes local work before opening) |

A round costs about 20 minutes of CI, plus the agent reading the review and fixing, plus a local run
(a recent local subset run took 8:10), so roughly 30 to 45 minutes. Four rounds is two to three
hours. **The critical path is one pytest step; the multiplier is the number of review rounds.**

## Recommendations, biggest lever first

### 1. Make AI re-review incremental (cuts rounds)

Each push triggers a full, cold review: the seat does not see its previous findings or the
answers given to them. A long-lived PR therefore draws a fresh, narrower set of findings every
round (tap#1752: wrong schema, then missing steps, then ownership, then a rollback edge, all on one
test file). The make-it-fast prompt evaluation recorded this as "re-review is cold"; it was Q197c,
parked with the rest of the prompt work.

Proposed:

- Pass the prior round's findings and the written answers into the re-review.
- Review the delta since the last reviewed commit first, but keep new defects in unchanged code
  allowed: the month's data found 87 real later-round catches there (5 high), so a changed-lines
  rule is unsafe. See `doc-ai-review-month-2026-12-06.md` § 5.1 and § 5.8.
- In `tap/skills/close-out-pr`: after round one, a low gets an issue instead of a push; a re-raise
  of an answered finding against unchanged code gets a pointer to the answer, not a push.

A second case, from atc on 2026-12-06 (tap#1757, receivers PR 4; tap#1761): after the cap, each
round attacked the previous round's fix with a narrower edge case (the served-code digest bound
the module in `a8e4eaeb`, then the class in `ae4ba493`), and both findings needed an attacker able to
change deployed code, which is inside the TAP perimeter under Q150. A finding already refuted in
writing (the caught denial in `ReceptionContext.authorize`) came back in several rounds, and on
#1761 Codex raised the same secret-echo point twice until the session changed the code to stop
arguing. George stopped it (Q17): further binding findings go to the follow-up, tap#1762, unless
they work without a deployed-code change. That case adds four prompt-side items:

- **State the threat model.** Name the TAP perimeter (Q150) in the pack, so a finding that needs a
  code deploy or a malicious plugin is graded out of scope or low.
- **Judge a finding against last round's fix.** Give the re-review what was fixed last round and
  why, and ask whether a new finding is a regression or only a refinement of that fix's edges.
- **Carry refuted findings forward.** A finding refuted in writing on the PR, with evidence, is not
  raised again unless the reviewer cites new evidence.
- **Tie severity to preconditions.** Each finding states what it requires ("requires a code
  deploy", "requires a plugin"), so a session or atc can apply a stop rule mechanically.

Expected effect (unmeasured): most 4+-round PRs fall to two rounds. Owner: the review harness
(unified-ai-review) and the skill; needs a ruling because it changes the review contract.

### 2. Shard the core_ci test lane across runners (cuts each round)

The lane already uses every core of one runner (`core-ci.yml:176`, `-n auto --dist worksteal`; the
comment above it records 4 workers as fastest on the 4-vCPU runner). The next step is horizontal: a
matrix of N `line` jobs, each running a duration-balanced share of the tests, using a standard tool
(pytest-split or equivalent) fed by recorded durations (tap#1677 already proposes recording them).
`gate` waits on all shards.

- tap is public and the org is on the Team plan, so standard runners add no cost.
- Each shard pays the fixed setup again (boot ~0.8 min, web image ~0.7 min, ~4 min of non-pytest
  time inside the test step today), so that fixed cost should be measured and trimmed alongside.
- Estimate for 4 shards (unmeasured): the `line` job ~20 min to ~9–10 min, and `gate` with it (working below).
- The shard count is a sizing decision: pick it from a measured trial run, not from this estimate.

This is distinct from tap#1680 (a larger or fixed runner), which buys less for a cost.

**It has been tried before, and the blocker it hit is fixed.** On 2026-07-08 the old all-plugins
lane was sharded three ways with pytest-split (`aa902128`, the all-plugins lane's sharding sub-requirement, since retired).
It hit intermittent `relation "tap_capability" does not exist` errors: each xdist worker migrated
its own test database from zero, and under concurrent creation a worker's database occasionally
came up missing a late table. Sharding exposed it, but the commit that fixed it says the race
threatened any high-parallelism run. The fix landed the same day (`7de252b8`): every worker database
is now an atomic `CREATE DATABASE ... WITH TEMPLATE` clone of a pre-migrated template
(`TAP_TEST_DB_TEMPLATE`, `scripts/build-test-template`), and the current `core_ci` lane already
runs that way. Sharding was then parked (`5b9c619b`) for two reasons, neither of them the database:
the direction pivoted to per-product-line lanes, and an even split with no recorded durations
balanced badly ("proved even-split non-viable"). So:

- The test-database race is solved by construction; each shard would build its own template, as
  each lane does today.
- Balance needs recorded durations (tap#1677) before the split is worth measuring.
- Each shard pays the measured fixed cost of a free-runner job: image ~77 s, boot ~142 s, template
  ~58 s, so about 4.5 minutes (`doc-dev-validation-ci-runner-strategy.md`, outcome addendum). With
  4 shards that gives roughly 4.5 + 13 / 4 ≈ 8 minutes for the test lane's job, before trimming the
  fixed cost.
- `spec-dev-validation.md` currently says the parallelization axis is the product line, not the
  test suite (`req-dev-validation-product-line-lanes`). Sharding `core_ci` needs that spec amended,
  which is a ruling.

The pytest time itself has grown about 3.3× since the August measurement (233 s at `-n 4` in that
addendum, 777 s today). That growth is the underlying problem; sharding buys time against it,
and recommendation 3 is the part that slows it.

### 3. Trim the slowest tests (cuts each shard's long pole)

Slowest calls in run 47674172287:

| Time | Test |
| --- | --- |
| 66.1 s | `tap_grid/tests/test_delete_cascade.py::TestContainedCascade::test_a_chain_longer_than_the_python_stack_still_walks` |
| 34.7 s, 33.6 s, 21.2 s (setup) | `tap/tests/test_schema_parity_upgraded.py` (three tests) |
| 31.5 s, 31.2 s, 18.6 s, 13.4 s, 13.3 s, 12.9 s, ~7 s ×8 | `tap/tests/test_guards.py::test_guard_holds[...]` |
| 24.5 s, 14.1 s, 12.0 s | `tap_boot/tests/test_guards_command.py` |
| 12.4 s, 12.1 s | crypto BOM and FIPS opt-out inventory |

`test_guards.py` is the largest single file by test count and time; each guard re-reads the spec
corpus (tap#1679 proposes parsing it once per worker). tap#1678 proposes moving fixed-cost heavy
tests off the PR line job. With sharding, the 66 s test sets a floor for its shard and is worth
shortening or moving first.

### 4. Don't push over a running CI run (recovers wasted runs)

18% of runs were cancelled by a newer push before they finished. Batching a round's fixes into one
push, and pushing only after the current run reports, recovers those minutes and makes each round's
result readable.

## Against the 15-minute target

With sharding, a push gets `gate` in about 10 minutes, and the review (4–8 minutes, in parallel) is
already back. So 15 minutes per run is realistic for a change that takes one or two rounds. That is
why recommendation 1 matters more than recommendation 2.

## Existing issues this touches

All under the general-improvements epic tap#1681: tap#1677 (record test durations), tap#1678 (move
heavy tests off the line job), tap#1679 (parse specs once per worker), tap#1680 (runner size).
Recommendation 1 and the sharding half of recommendation 2 have no issue yet.

## Evidence

- Runs: `gh run list -w product-lines --created '>=2026-11-29'` (483 runs) and the same for
  `AI review` (477 runs); jobs and steps from `actions/runs/{id}/jobs` for the 40 most recent green
  PR runs.
- Slowest-test list and pytest totals: job log of run 47674172287, `line / core_ci line`.
- PRs: `gh pr list --state merged --search 'merged:>=2026-11-29'` (145 non-release PRs).
- Local run time: make-it-fast's `r3-full-run.log` (1869 passed, 21 xfailed in 490.72 s).
