---
title: AI review on tap, one month: what it catches, where the noise comes from, what to change
date: 2026-12-06
status: proposal
reviewed_commit: bb43abb2
audience:
  - developer
  - llm
related:
  - docs/misc/doc-ci-speed-improvements-2026-12-06.md
  - .github/ai-review-facts.md
  - .github/workflows/ai-review.yml
  - tap/skills/close-out-pr/SKILL.md
---

> This is a read-only analysis by make-it-fast-support, written for George on 2026-12-06. Nothing was changed, filed or posted.
>
> It covers every AI review of a tap PR between 2026-11-06 and 2026-12-06: 748 runs on 286 PRs, 1,496 seat verdicts and about 2,500 findings, plus the authoring sessions' answer comments.
>
> Five agents produced the qualitative parts. Their working files are in the session scratchpad (see Sources). Those labels are model judgements and nobody has double-coded them. Counted figures are marked as counted; read everything else as an estimate.

# AI review on tap: one month

## The short version

1. **The reviews catch real defects, and a lot of them.**
   - In 81 PRs read closely there were 392 distinct real medium-or-higher defects. 42% of them are security-class: authorization, secret leaks, symlink escapes, fail-open gates.
   - That includes most of the month's best catches. One was GitHub issue text reaching a credentialed agent. Another was a stored PAT sent to any host. A third was secrets leaking through exception graphs.
   - Any noise cut has to keep this.
2. **The noise is real too, and most of it is fixable with context TAP already has.**
   - About 30% of the findings read were noise.
   - The biggest sources are TAP's own process (review history in the generated PR body), Q150-perimeter threats, re-raised answered findings, and "this PR edits reviewer config" raised every round.
   - One facts-file entry is simply wrong.
3. **Reviews don't converge because each round is reviewed cold.**
   - Medium findings per round rise from 1.83 in round 1 to 3.15 in rounds 6 and later.
   - Re-raises of refuted findings are 94% not real.
   - Published research names this failure. "More Rounds, More Noise" (arXiv 2603.16244) found round two adds about 3.2 false findings per 0.37 real. MCR-Bench (ISSTA 2026) found the top false-positive cause is fixed defects re-flagged as new.
4. **The prompt is the wrong instrument for most of what it is used for.**
   - The only pack is `packs/security`. Its job #1 is "detect a smuggled malicious change", and "hygiene is a distant second". Correctness findings arrive as a by-product, graded on security severity.
   - George's priority for the security pack (2026-12-06) is the other way round: first, security issues in the code being uploaded; second, malicious pushes from compromised users.
   - Correctness, improvement and design judgment get a pack of their own. A draft is open as unified-ai-review-prompts#11.
5. **Two tempting cuts are unsafe.**
   - "After round 1, only findings on the changed lines" would have dropped about 87 real later-round defects, 5 of them high.
   - Dropping Grok would lose about 45 defects Codex never raised, 5 of them high.

## 1. What the month looks like (counted)

| Measure | Value |
| --- | --- |
| Runs, PRs | 748 runs, 286 PRs (rounds per PR: p50 2, p75 4, p90 5, max 11; 40 PRs with 5+) |
| Findings | 2,502: 115 high, 1,628 medium, 759 low |
| Codex (gpt-6.2-sol) | 2.21 findings per verdict, 18% of verdicts empty |
| Grok (grok-4.7) | 1.14 findings per verdict, 44% of verdicts empty |
| Findings per run | 2.23 before 2026-12-03, 4.68 from it |
| Medium per round, by round | r1 1.83, r2 2.09, r3 2.34, r4 2.46, r5 2.67, r6+ 3.15 |

**What changed on 2026-12-03.** The models, the harness pin, and the facts file with 25 lines of diff context all changed together (`ef54656a`, `1fc27e38`, `34f66002`). Which of them doubled the volume cannot be separated from this data.

**Length is set by the cap.** 22 of the 40 longest PRs have exactly 5 rounds. That is round 1, the three fix rounds `close-out-pr` allows, and one round approved past the cap.

> Correction: an earlier draft of these numbers parsed only bold-style findings and undercounted by about 25%. The figures here come from the corrected parse.

## 2. What the reviews are worth (counted over 81 PRs, 940 medium+ rows)

**Distinct real defects by kind (392 in total):**

| Kind | Defects |
| --- | --- |
| Correctness | 83 |
| Authorization | 59 |
| Other security | 53 |
| Fail-open and error handling | 43 |
| Spec drift that would mislead | 42 |
| Concurrency | 36 |
| Secret leaks | 35 |
| Supply chain and CI | 19 |
| Data loss | 12 |
| Migration | 6 |
| Test gap | 2 |
| Other | 2 |

**High findings: 115 in total.**
- Codex: 41 of 69 were real.
- Grok: 11 of 46 were real, and 15 of Grok's 46 were "this PR edits AGENTS.md or a workflow".

**The two seats are not redundant.**

| | Codex | Grok |
| --- | --- | --- |
| Distinct real defects found | 311 | 81 |
| Noise rate | 22% | 55% |
| Real catches the other seat never raised | 269 | 45 (5 high) |

> These per-seat figures come from a classification that credits each distinct defect to the seat whose finding the reader matched first, and the "never raised" counts from a separate duplicate check, so the two do not reconcile exactly (they imply overlaps of 42 and 36). Treat them as approximate: the conclusion that each seat makes catches the other misses holds on either reading.

Grok's unique catches include:
- 1550: `tap_admin` was kept on a denied re-login.
- 1675: the never-list failed open on other spellings.
- 1352: plugin labels went into a token-holding CI shell.
- 1757: secret bytes were frozen per process.

**Real catches don't cluster early.**
- Distinct real defects by round: r1 149, r2 74, r3 65, r4 42, r5 21, r6+ 41.
- Of the 243 real catches from round 2 on:
  - 77 were in the latest push's code;
  - 67 refined an incomplete fix;
  - **87 were in code both seats had missed earlier**;
  - 12 were round-1 items answered late.

**Spec findings have the best hit rate.** 56% are real, against 46% for code. Specs are what implementers build from here, so demoting spec mismatches to low would cut the best-performing class.

**Unanswered findings hide real defects.**
- 86 medium-or-higher findings had no answer but read as likely real.
- Several may still be on main. These need a check before anything else; they were not verified for this doc:
  - 1566: `startswith` prefix confinement, and an `auth.providers` crash.
  - 1401 r2 (high): emitter metadata stored unmasked; one envelope's schema unmasks another's field.
  - 1545 r9 (high, both seats): a `.pth` hook runs before pre-boot removes the plugin.
  - 1500 r8 (high): break-glass prints a live enrolment link into a recorded shell.
  - 1245 r1 (high, both seats): the release App can tag without a human merge.
  - 1732 r2: an abandoned release can publish as latest.
  - 1675 r4: the `# prompts` marker is a free pass.

## 3. Where the noise comes from (sampled: 51 PRs, 421 findings; and all 1,102 findings in the 40 long PRs)

Ranked by cost. "Real" means labelled real, from the long-PR labelling.

| # | Class | Size | Real? | What fixes it |
| --- | --- | --- | --- | --- |
| 1 | **Refuted or answered findings re-raised** | 182 findings in 31 long PRs | 11 real (6%) | Re-review sees its earlier findings and the answers (§5.1) |
| 2 | **Q150 perimeter**: needs malicious code already running inside TAP | 236 findings in 33 PRs, 23 high | Many are hardenings Q150 says not to build | A trust-boundary fact. Q150 is written nowhere a seat can read (§5.2) |
| 3 | **Own-review surface flagged by existence** ("this PR edits AGENTS.md / a workflow") | 80 findings in 8 long PRs | 2 real | The deterministic screen already reports it; drop it as a finding |
| 4 | **The PR body TAP generates** (review history read as "claims of prior review"; stale diff totals) | 171 of 1,478 findings since 12-03; 44% of rounds | 3 real of 120 in the long PRs | Fix the process (§5.4). Sessions also write "PR 1732 review, Codex 1" into code and specs, which is rightly flagged |
| 5 | **Recorded maintainer rulings re-raised** (Q/D rulings in specs, "no arbitrary limits") | 22 in the sample | Mostly not, unless the spec doesn't state the accepted risk | A facts entry on where rulings live, plus one pack line |
| 6 | **Off-diff speculation a TAP fact settles** (boot-record `commit` vs `rev`, repo split, GRIFT, compose) | 24 in the sample; 321 "unverifiable" in long PRs, 131 of them real | Mixed | Facts entries; let the seat read the files a finding names |
| 7 | **Traceability machinery misread** | 14 in the sample | — | Facts entries, including the corrected `Trace:` entry |
| 8 | **Session appeasement**: code changed to end an argument | 31 findings in 16 PRs | — | A stop rule. Example: 1175/1179 rewrote valid `except A, B:` "since every round re-raised it" |
| 9 | **Pushing before answering** | 320 findings never answered (206 unanswered, 114 superseded) | Some real (1231 F10078) | A stop rule: answer before pushing |

**Facts entries demonstrably work.** The PEP 758 `except A, B:` false alarm appeared 25 times in 6 PRs before the facts entry landed on 2026-12-03, and 0 times after it.

**One facts entry is wrong.**
- `.github/ai-review-facts.md:16` says a requirement with no Python claim carries a `Trace:` line.
- Canon says `Trace:` is only for a requirement with no evidence at all, and "An excluded requirement cannot carry evidence" (`specs/spec-tap-requirement-traceability.md:466`).
- On #1640 Codex asked for the line twice, the session added it, `disposition-integrity` went red, and the line was removed: two wasted pushes. #1519 and #1732 are the same misreading.

## 4. Why reviews don't converge (long PRs, counted)

- **Reviews attack the previous fix (259 findings in 37 PRs).**
  - Most of these are real: 144 real against 53 not.
  - The waste is patching one instance per round. For example, the 1619 activation binding ran F7 → F13 → F27 → … → F61, and the 1687 traceback scrub ran HIGH → HIGH → HIGH.
  - Five chains ended only with a design ruling: Q62, Q204b, Q85a, Q39c and Q174a.
- **Cold re-review re-reads old code.**
  - 29% of findings from round 2 on cite nothing the latest push changed. They are real 27% of the time, against 43% for findings that touch the push.
  - That is most of why findings per round rise.
- **Severity is not a filter.**
  - High was right 19 of 48 times in the long PRs.
  - Dropping every badly graded finding would lose 42 real ones.
  - Fix how severity is assigned, not how it is routed.

## 5. Recommendations

Ranked by value, highest first. Where rounds-saved figures appear, they come from a crude model over the 40 long PRs: a PR stops at the first round with no above-low finding left, measured against the 30 rounds that would already stop today.

### 5.1 Make re-review stateful (harness + pack)

Give each re-review:
- its own earlier findings, with their state;
- the session's answers, which are already machine-readable tables (`| Codex 1 | <title> | **Fixed** (sha) |`);
- the diff since the last reviewed commit.

The seat then rules on each earlier finding first: fixed, answered, still open (repeated word for word), or reopened.

It reviews the delta first, **but it must still be allowed to raise new defects in unchanged code.** That is where 87 real later-round catches came from. Two constraints on that:
- A new finding in unchanged code says so.
- An answered finding is only re-raised with a concrete case the answer didn't address, or when its code changed.

This is Q197c and atc's items 2 and 3. Together with 5.3 it was modelled at **+15 rounds**.

### 5.2 Put the trust boundary in front of the seats (spec + facts + pack)

- **First,** record Q150 in a spec. The facts file must cite a committed file.
- **Then** add a facts entry. It names what is trusted: installed plugin code, the deployed image, in-process callers. It also names what is not trusted: HTTP requests, `/mcp` callers within their token scope, vendor data, issue and PR text from outside.
- **Then** add a pack line: each finding states who must act for it to happen. A finding whose actor already runs code inside TAP is low at most.

**Warning from the value data.** About 20 findings were rightly silenced this way. But at least 9 real fixes had a Q150-shaped premise and still mattered: honest-mistake guards such as 1352 labels, 1393 FIPS inventory holes and 1545 `.pth` ordering. And the month's top catches were all on untrusted inputs. So the line must name *trusted code*, never "the actor is inside the perimeter". Modelled at **+15 rounds** alone.

### 5.3 Stop flagging review surface and review history by existence (pack + process)

- **Pack.** The screen already prints `REVIEWER/CI CONFIG TOUCHED`. The seat reviews what the edit *does*, not that it exists.
- **Process.** These go in `close-out-pr` and `open-a-pr`:
  - review history lives in PR comments only, never in code, specs, test names or workflow text;
  - regenerate the PR body (`scripts/promote-pr-body`) on every push;
  - or drop the shortstat from the body, or stamp it with the head SHA.

Modelled at **+13 rounds** alone.

### 5.4 Fix and extend the facts file (`.github/ai-review-facts.md`)

The file is about 3.3 KB of its 16 KiB cap. Every entry below is one fact with a canon citation, which matches the file's rules. Exact text is in the noise report.
- **Correct** the `Trace:` entry.
- **Add:**
  - boot-record pins (`commit` decides, `rev` is a claim);
  - plugin repos carry no lockfile;
  - the core / plugin / product repository split and `Part-of:`;
  - GRIFT;
  - the compose topology;
  - where maintainer rulings are recorded;
  - the no-arbitrary-limits rule;
  - the 0.6.0 compatibility floor;
  - how fragments and the Unaccounted baseline work;
  - natural keys have no unique index;
  - the single history builder, `BASE_HISTORY`;
  - the trust boundary, after its spec lands;
  - how the generated PR body is built and when it is rebuilt.

### 5.5 Stop rules for `tap/skills/close-out-pr/SKILL.md`

None of these adds a numeric limit beyond the existing three-round cap.
1. Answer the current head's review before pushing again. A CI-only push is announced as one.
2. A re-raise of an answered finding against unchanged code gets a pointer to the answer. It never gets a push, and never an appeasing change: "a change you would not make for a human reviewer is not made for this one".
3. The third finding against the same mechanism stops instance-patching. Fix the class (parse, allowlist, property test) or ask for a design ruling.
4. A finding that needs malicious in-process code is answered by citing the Q150 spec section, and nothing is built for it.
5. After round 1, a low or a finding about behaviour this PR didn't change is filed as an issue, not pushed. That makes Q87 standing. Modelled at **+12 rounds** alone. **Keep lows visible in the comment:** 7 lows were real behaviour defects.
6. A suggested edit to a disposition, claim or baseline goes only through its generator, and its guard runs before the push.

### 5.6 Split the packs and reorder security

**Security pack**, in George's order:
1. vulnerabilities in the uploaded code;
2. malicious pushes from compromised users.

Spec and doc consistency, and "hygiene", move out.

**A new correctness pack.** A draft is open as unified-ai-review-prompts#11. It is about 125 lines and is built from:
- OpenAI Codex's review rubric (Apache-2.0);
- Qodo PR-Agent's re-review states (MIT);
- Google eng-practices' design questions (CC BY 3.0);
- Conventional Comments (CC BY 3.0).

It defines severity by impact on the running system. Defects are kept apart from suggestions, nits and open checks, which carry no severity and don't block. It has a TAP facts slot, a prior-round section where "No new findings" is the stop signal, and a five-question self-check.

Where the two packs overlap (fail-open, weakened tests, migrations), each concern is assigned to one pack, and each pack names the other in "not your job".

### 5.7 Seats

Keep both seats.

To cut Grok's noise, suppress its noise classes rather than its rounds: own-review surface, PEP 758, refuted external-pin findings, and answered or ruled findings.

A cheaper option is Grok on round 1, plus any round whose push touches authorization, secret or gate code. Its late unique catches sat in exactly that code. Grok on round 1 alone would lose 28 of its 45 unique catches.

### 5.8 Do not

- Make changed-lines-only a push rule: it loses about 87 real defects, 5 of them high.
- Filter on severity: it loses 42 real findings for the most rounds saved.
- Judge review value by the answer tables: 86 likely-real findings had no answer.
- Demote spec mismatches to low by default.

## 6. Decisions for George

1. **The possible defects still on main (§2).** Have a session check them first, before any prompt work.
2. **Q150 into a spec.** Which spec, and the wording of "trusted code" versus "untrusted input".
3. **Re-review harness work (5.1).** Build it now, or ship the packs first? The correctness pack's prior-round section does nothing until it exists.
4. **"Answered" and a compromised account.** An account with write access could argue a seat out of a real defect, which is threat #2. Limit "answered" to lows and suggestions?
5. **Caps.** The draft's nit cap is a placeholder, because nothing gets a limit without your ruling. Size it from a replay.
6. **Which seats run which pack,** and whether correctness runs on every push or only when a PR is ready.
7. **What `close-out-pr` owes a suggestion.** Does every suggestion need a written answer?
8. **Evaluation before adoption.** The replay suite has no correctness or multi-round cases. Good multi-round candidates are 1388, 1414, 1715, 1757 and 1584. Record any flaky replay on tap#1713.
9. **The facts-file `Trace:` fix.** It is small, wrong today, and costing pushes. It could go first, on its own.

## Sources

All of these are in the session scratchpad, `/tmp/claude-1000/-home-george-tap-sessions-make-it-fast/2d7dfbee-62c1-4681-8c33-3f9c130c1d3d/scratchpad/`:

- `rev/runs/*/seat-*/verdict.json`: raw verdicts (`gh run download`, artifacts `seat-openai` and `seat-xai`).
- `rev/comments/*.json`: non-bot PR comments.
- `rev/parse.py`, `rev/stats.py`: counts.
- `rev/conv/`: long-PR labels (`labels_all.json`, per-PR notes, counterfactual `cf.py`).
- `cls_[A-G].txt`, `htable.txt`: value classification and the full high table.
- `allfindings.tsv`: the noise-sample extract.
- `rev/draft-correctness-pack.md`: the draft correctness pack.
- `rev/review-prompts-evaluation.md`: the earlier evaluation (2026-12-05) these build on.

The scratchpad is temporary. Commit anything worth keeping.
