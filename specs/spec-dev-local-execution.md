# Local Execution — Code This Repository Runs On Your Machine

## Philosophy

Most of what a repository ships is inert until someone chooses to run it. A subset is not: git hooks, editor and agent configuration, task definitions, install scripts. That subset **executes on a contributor's own machine**, often automatically, often before anyone has read it.

The governing rule is:

> Anything this repository ships that runs on a developer's machine is code-owned, is configuration pointing at a reviewable script rather than logic hidden in a config file, and is armed by an explicit human decision. Cloning must never execute.

Three observations drive it:

- **The blast radius is other people's computers.** Whoever can land a change to a hook runs commands on every contributor who has armed it. That is a wider grant than merge access to application code, and it deserves at least the same review — which means being *listed*, so a reviewer is summoned rather than relied upon to notice.
- **Surprise is the vulnerability, not execution.** Hooks are genuinely useful: TAP's pre-commit scan is the only layer that acts before a credential enters a commit object. The defect is not that code runs; it is that it runs without the person having been shown what it does. A disclosed, opted-into hook and a silently-armed one have identical capability and completely different consent.
- **A rule nothing checks will drift.** This spec exists because a `PostToolUse` hook was proposed under a governance-titled PR in 2026-08, into a directory covered by no CODEOWNERS rule, no spec, and no guard — and which `tap/source_scan.py`'s `DEFAULT_EXCLUDE_DIRS` causes every in-repo tree-walking guard to skip. Nothing was malicious and nothing noticed. Prose alone would not have.

This spec deliberately **does not** claim the surface is dangerous today. TAP's own hooks are small, network-free, and bypassable. It claims that the surface should be *governed like* the surfaces that defeat every other control, because that is the class it belongs to and the cost of saying so is near zero.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | Cloning Is Inert | Obtaining the source never runs the source. |
| 2. | Arming Is A Choice | A human decides, having been shown what will run. |
| 3. | Executable Surfaces Are Owned | Every path that can execute locally has a code owner. |
| 4. | Logic Is Reviewable | Behavior lives in scripts that can be read, linted and tested — never inlined in config. |

## Prior Art

This is a well-settled problem and TAP is adopting the consensus rather than inventing one.

**Git itself** is the strongest precedent: `.git/hooks/` is deliberately unversioned and no clone or pull ever installs a hook. `core.hooksPath` must be set locally, on purpose. The friction is the security property.

**`pre-commit`** (pre-commit.com) is the reference implementation of the config/logic split: `.pre-commit-config.yaml` is checked in and contains no code; hooks come from external repositories pinned by `rev` and install into an isolated cache; and `pre-commit install` is an explicit act, so cloning alone does nothing. Its `repo: local` escape hatch is exactly the risky mode.

**`direnv`** contributes the sharpest property: `.envrc` is checked in, but requires `direnv allow` per directory, and it hashes the file so that *any* edit revokes consent until re-approved. That defeats the "it was fine when I trusted it" case.

**VS Code Workspace Trust** reaches the same answer from the editor side — opening an untrusted folder disables tasks, debug and extension execution until a human trusts it, once, per folder.

**npm `postinstall`** is the cautionary tale. Automatic execution on fetch is how `event-stream` and `ua-parser-js` propagated, and the ecosystem has been retracting it ever since: `--ignore-scripts` in CI, pnpm's `onlyBuiltDependencies`, Bun's `trustedDependencies`. The direction of travel across every ecosystem is auto-run being replaced by explicit allowlists.

TAP's contribution is not novelty. It is applying the rule to *agent* configuration (`.claude/`), which is new enough that the convention had not yet reached it, and making the ownership mechanical rather than remembered.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-dev-localexec-clone-inert | [Cloning Never Executes](#cloning-never-executes) | In Force | Obtaining the source must not run any of it |
| req-dev-localexec-consent | [Arming Is A Human Decision](#arming-is-a-human-decision) | Implemented | Disclosed, explicit, per-clone; never a side effect of another command |
| req-dev-localexec-owned | [Executable Surfaces Are Code-Owned](#executable-surfaces-are-code-owned) | In Force | Every locally-executing path carries a CODEOWNERS rule |
| req-dev-localexec-config-not-logic | [Config Points, Scripts Decide](#config-points-scripts-decide) | In Force | Behavior in a reviewable file; config holds a pointer |
| req-dev-localexec-reconsent | [Consent Expires When The Code Changes](#consent-expires-when-the-code-changes) | Implemented | An edit revokes agreement until the human re-approves |
| req-dev-localexec-elevated-review | [Elevated Review For This Tier](#elevated-review-for-this-tier) | Partial | More than one identity should sign off; today only distributed re-consent exists |
| req-dev-localexec-host-syntax-floor | [Host Code Parses On A Host Interpreter](#host-code-parses-on-a-host-interpreter) | Implemented | The container is 3.14; the machine running the code is not |
| req-dev-localexec-runner-interpreter | [CI Runs Repo Python On The Repo's Interpreter](#ci-runs-repo-python-on-the-repos-interpreter) | Implemented | A workflow job installs the interpreter `requires-python` names before it runs repo code; the floor is never CI's safety net |
| req-dev-localexec-prepush | [The Push Is Gated Locally](#the-push-is-gated-locally) | Implemented | A pre-push hook refuses a push whose bookkeeping CI would reject; skipped-with-a-warning when no stack is up |
| req-dev-localexec-skill-grants | [Skill Grants Follow Their Audience](#skill-grants-follow-their-audience) | Implemented | Every repo skill declares its audience; its `allowed-tools` pre-approves only what that audience may: nothing outward, and no arbitrary execution beyond the owner-accepted pinned exec in the web container |

---

### Cloning Never Executes
----
RID: `req-dev-localexec-clone-inert`

Status: `In Force`

Obtaining the repository — clone, fetch, pull, checkout, or a worktree add — must never cause repository-supplied code to run.

#### Implementation

- This is git's own default and TAP does not weaken it: `.githooks/` is inert until `core.hooksPath` is set, and setting it is `req-dev-localexec-consent`.
- The rule binds new surfaces too. A future task runner, editor config, devcontainer `postCreateCommand`, or agent hook is in scope the moment it can execute without a human having asked for it.
- The test is a thought experiment with one right answer: *if a stranger clones this repository and runs nothing, has any of our code executed?* If yes, that is a defect regardless of what the code does.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-clone-inert-1 | Clone Runs Nothing | In Force | A fresh clone with no further commands executes no repository-supplied code. | Git's default; the requirement is that TAP never adds a mechanism that breaks it. |

---

### Arming Is A Human Decision
----
RID: `req-dev-localexec-consent`

Status: `Implemented`

Installing repository-supplied hooks is a deliberate act by the person whose machine will run them, taken after being shown what will run. It is never a side effect of a command issued for another purpose.

#### Implementation

- `scripts/hooks-install` owns the decision: it describes each hook in `.githooks/` in plain language, states that none reach the network, states what declining costs, and then asks. `--yes` installs for automation, `--status` reports, `--uninstall` reverses.
- `scripts/spawn-session.sh` **offers** rather than performs. Until 2026-08-28 it ran `git config core.hooksPath .githooks` silently; a contributor's first commit was then rewritten by a hook they had never seen.
- The same script is the plain-clone path, so a contributor who never runs `spawn-session.sh` has the identical door. One path for everyone; a maintainer-only affordance would be a defect.
- **Consent is per-clone, not per-worktree.** `core.hooksPath` is written to the shared config and every worktree of a clone shares one git dir, so a single yes arms every worktree. The prompt says so, because a prompt that implies a narrower scope than it grants is worse than no prompt.
- Declining is safe by construction, and this is what makes the choice real rather than theatre. Both hooks that change an outcome are independently re-checked server-side: DCO by `scripts/check-dco` (pre-push and the `dco` CI job) and secrets by the `gitleaks` job plus the `secret-pattern` / `secret-leak` guards. Declining costs *earlier feedback*, never coverage.
- The one honest cost is stated rather than smoothed over: without the pre-commit hook a credential can enter local history and be caught later instead of never, and history rewriting is the only remedy once one lands.

#### Why the default flipped

`CONTRIBUTING.md` requires that the named human signer "personally review the contribution and deliberately authorize the `Signed-off-by` certification," and that "an automated system must not certify the DCO." A silently-armed hook that stamps that trailer from `git config` contradicted the repository's own published policy. The policy was right; the default was wrong.

**2026-12-05 — the install prompt's answer defaults to yes** (owner ruling, George, in the mop-up of the #1674/#1675/#1687 review findings). `scripts/hooks-install` now asks `Install these hooks for this clone? [Y/n]`, and a blank answer installs. That does not bring back the silent arming this section retired: the hooks are still described before the question (`-2`, `-3`), the question is still asked and a `n` still declines (`-1`), a run with no TTY still installs nothing and says how to install deliberately, spawn's `TAP_SPAWN_HOOKS=0` still skips, `--uninstall` still withdraws (`-6`), and the plain-clone and spawn paths still share one command (`-5`). What changed is only which answer Enter gives, at a terminal where the person has just read what the hooks do. The re-approval prompt after the hooks change (`req-dev-localexec-reconsent`) stays `[y/N]`: changed code is never re-approved by pressing Enter. So `req-dev-localexec-consent-1` through `-6` hold as written.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-consent-1 | Spawn Does Not Arm Silently | Implemented | `spawn-session.sh` offers the install and honors a decline; it never sets `core.hooksPath` without disclosure. | `TAP_SPAWN_HOOKS=1/0` for automation; unset asks on a TTY, skips without one. |
| req-dev-localexec-consent-2 | Disclosure Before The Ask | Implemented | The prompt names each hook, what it does, that none reach the network, and what declining costs. | A yes to an undescribed question is not consent. |
| req-dev-localexec-consent-3 | Scope Is Stated | Implemented | The prompt states that the decision is per-clone and covers every worktree. | `core.hooksPath` is shared config. |
| req-dev-localexec-consent-4 | Declining Loses No Coverage | Implemented | Every hook that changes an outcome is re-checked server-side, so a decline costs feedback latency only. | DCO: `check-dco` + `dco` job. Secrets: `gitleaks` + the pytest guards. |
| req-dev-localexec-consent-5 | One Path For Everyone | Implemented | The plain-clone contributor and the spawn user install by the same command. | No maintainer-only affordance. |
| req-dev-localexec-consent-6 | Reversible | Implemented | `--uninstall` removes the setting; `--status` reports it without changing anything. | Consent that cannot be withdrawn is not consent. |

---

### Executable Surfaces Are Code-Owned
----
RID: `req-dev-localexec-owned`

Status: `In Force`

Every repository path that can execute on a contributor's machine carries a `.github/CODEOWNERS` rule, so that changing one summons a reviewer rather than depending on one noticing.

#### Implementation

- The set today is `/.githooks/`, `/.claude/`, and `/scripts/hooks/`, listed in the build/exec plumbing block of `.github/CODEOWNERS` alongside the Dockerfiles and compose files. That block already describes its members as "the surfaces where a single change defeats every other control"; these belong to it by the same logic, differing only in running locally rather than in CI.
- Adding a new locally-executing surface **without** adding its CODEOWNERS rule in the same change is a defect. The rule composes with `req-cicd-ai-review-least-privilege-5`, which states the CI half of the same idea.
- Ownership is the control that does not depend on a scanner. `.claude` is inside `DEFAULT_EXCLUDE_DIRS` (`tap/source_scan.py`), so every in-repo guard that walks the tree — including `SecretPatternGuard`, which otherwise reads every file looking for credential shapes — silently skips it. CI `gitleaks` does scan it, so the gap is one layer rather than total; but a reviewer summoned by CODEOWNERS is unaffected by walker configuration.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-owned-1 | Current Set Is Owned | In Force | `/.githooks/`, `/.claude/` and `/scripts/hooks/` each carry a CODEOWNERS rule. | Landed 2026-08-28. |
| req-dev-localexec-owned-2 | New Surfaces Arrive Owned | In Force | A change introducing a locally-executing path adds its CODEOWNERS rule in the same change. | Currently reviewed; a coverage guard is the intended mechanization. |

---

### Config Points, Scripts Decide
----
RID: `req-dev-localexec-config-not-logic`

Status: `In Force`

Configuration that arms local execution names a script. It does not contain the behavior.

#### Implementation

- `.claude/settings.json` holds a matcher and a path, and nothing else. The hook body lives at `scripts/hooks/pr-open-redirect`, where it can be read in a diff, linted, and tested (`tap/tests/test_pr_open_redirect.py`) — none of which is true of an escaped one-liner inside JSON.
- The consequence is intended: a file that contains no logic has nothing to change, so it moves almost never, and any movement is conspicuous.
- A locally-executing script states its own limits in its header, and the statement is a reviewable claim rather than decoration. `pr-open-redirect` asserts six: it only reads (its payload, plus `.git` entries, the project's `.env.local` and this repository's git config to resolve a target); it refuses exactly one invocation, `gh pr create` aimed at this repository; it never refuses a plugin repository's PR; it fails open on anything it cannot resolve; its whole effect is one PreToolUse deny decision with a reason the agent reads (or, for another repository, the triage reminder); and it acts only inside a spawned TAP session, so an ordinary outside clone (no `tap_` project in `.env.local`, not on a `session/` branch) does not meet it. Its predecessor, `pr-triage-nudge`, could not affect the tool call at all; this one can refuse one command, which is why the claim names that command.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-config-not-logic-1 | No Inlined Behavior | In Force | Config that arms local execution references a script path; it does not embed the logic. | Reviewability is the reason, not aesthetics. |
| req-dev-localexec-config-not-logic-2 | Scripts State Their Limits | In Force | A locally-executing script's header states what it may and may not do. | Turns "trust me" into a checkable claim. |

---

### Consent Expires When The Code Changes
----
RID: `req-dev-localexec-reconsent`

Status: `Implemented`

Trace: `non-python` — .githooks/_consent_check.sh

Agreement is to a specific version of the code, not to the idea of it. When the local-execution surface changes, consent lapses until the human approves again.

#### Implementation

- `scripts/hooks-install` records a hash of `.githooks/` + `.claude/settings.json` + `scripts/hooks/` + `scripts/hooks-install` + `scripts/py` at install time. `scripts/py` is in the set because it chooses the interpreter every hook runs on (tap#1277). **Every** hook in `.githooks/` — including `post-checkout`, `post-merge` and `post-rewrite` — sources `.githooks/_consent_check.sh` and calls `tap_consent_gate` before doing anything.
- **A clone with hooks armed but no consent record fails closed.** Returning success on a missing record would grandfather exactly the population this protects: every clone armed by the pre-2026-08-28 silent `git config core.hooksPath`, permanently unalarmed. Those clones get a migration notice instead, and the certify/protect asymmetry applies to them as it does to a mismatch.
- **The consent record lives in local git config (`tap.hooksConsentHash`), never in the repository.** This asymmetry is the whole design. A malicious commit can change the hooks, but it cannot change what you agreed to, because there is nothing in-repo to forge — so a repo-side change can only ever produce a *mismatch*, never a forged match.
- The hash is computed with `git hash-object` over working-tree content, so it reflects what will actually execute rather than what is staged, and needs no interpreter beyond git (a session worktree has no `.venv`). It digests the **file mode alongside the content**, because `git hash-object` covers the blob only — without the mode a commit could clear the executable bit on `pre-commit`, silently disabling the secret scan without moving the hash. Symlinks are covered for the same reason. The set includes `scripts/hooks-install` itself, since the installer is what records consent.
- `scripts/hooks-install` carries its **own copy** of the digest function rather than sourcing the hook helper (`TAP-KNOWN-DUPE(localexec-consent-hash)`, parity guard-enforced). It must: `spawn-session.sh` runs the installer automatically, so sourcing the surface the user is about to approve would execute that surface *before* consent — top-level commands in the helper would run during an ordinary spawn even when the user declines. An installer that runs the code it is asking about cannot honestly claim nothing runs until you agree.
- The alarm is deliberately loud, and it can afford to be: `req-dev-localexec-config-not-logic` guarantees these files sit still, so a warning that fires twice a year is read rather than banner-blinded. It states what changed, what the files are *capable* of — running as you, on ordinary git commands, with your full access — and the three ways out.

#### The asymmetry between certifying and protecting

On a mismatch the hooks do not behave uniformly, and the difference is the point:

- **Certifying hooks stop.** `prepare-commit-msg` does not apply the DCO trailer. Certification must not be automated under code nobody has read, and `CONTRIBUTING.md` already requires the named signer to deliberately authorize it. Sign manually with `git commit -s`.
- **Protective hooks keep running.** `pre-commit` warns and then still scans. Disabling a secret scanner is precisely the outcome a hostile change would want; refusing to run would hand it that outcome for free.

Neither blocks the git command itself. A developer must never be trapped mid-rebase by a consent prompt.

#### What this does not do

A local self-check is defeatable by editing the checker, because the edited copy is what runs next. That regress does not terminate locally and no hash chain fixes it. It terminates **out of band**: every path in the hashed set is code-owned in `.github/CODEOWNERS` (`req-dev-localexec-owned`), and the guard asserting that coverage runs in CI, off the developer's machine. In-repo loud, out-of-band block — the same argument `docs/doc-dev-validation-meta-integrity.md` makes for the guard system itself.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-reconsent-1 | Change Revokes Consent | Implemented | A modification anywhere in the hashed set produces a mismatch on the next hook invocation. | Content, file mode and symlinks all move the hash; `scripts/hooks-install` and `scripts/py` are in the set. |
| req-dev-localexec-reconsent-7 | Armed Without A Record Fails Closed | Implemented | Hooks running with no recorded consent alarm rather than passing silently. | Otherwise every silently-armed clone is grandfathered — the exact population at risk. |
| req-dev-localexec-reconsent-8 | Installer Does Not Execute The Surface | Implemented | `scripts/hooks-install` never sources `.githooks/`; it carries its own digest copy, parity guard-enforced. | Sourcing it would run un-approved code during an automatic spawn even on a decline. |
| req-dev-localexec-reconsent-2 | Record Is Not In The Repo | Implemented | The approved hash is stored in local git config, so a commit cannot forge agreement. | The asymmetry that makes the check meaningful. |
| req-dev-localexec-reconsent-3 | Certifying Hooks Stop | Implemented | On mismatch the DCO trailer is not applied. | An automated system must not certify under unreviewed code. |
| req-dev-localexec-reconsent-4 | Protective Hooks Continue | Implemented | On mismatch the secret scan still runs. | Switching it off is what an attacker would want. |
| req-dev-localexec-reconsent-5 | Never Traps The Developer | Implemented | A mismatch does not fail the git command itself. | No consent prompt mid-rebase. |
| req-dev-localexec-reconsent-6 | Alarm States Capability | Implemented | The message says what these files can do, not merely that something changed. | "Something changed" does not support a decision. |

---

### Elevated Review For This Tier
----
RID: `req-dev-localexec-elevated-review`

Status: `Partial`

Trace: `non-python` — .github/workflows/product-lines.yml

Changes to the local-execution surface warrant a higher bar than ordinary code, because the thing being granted is execution on other people's computers.

#### The gap, stated rather than implied

TAP's owned paths currently carry `@notgeorge` + `@criticalsec`. Both are the same human. That arrangement defends a real threat — a compromised session cannot self-approve, because the second account never authenticates on the development laptop — but it is **second-device attestation, not second-person review**. It answers "is this really you?" It does not answer "is this a good idea?"

For most of the repository that is an acceptable posture for a solo-maintainer project. For a surface that runs code on contributors' machines it is the weakest link, and naming it is required by `req-sec-honest-risk` rather than optional.

#### Implementation

- **Built, then deliberately withdrawn 2026-08-31 — a cooling-off period.** A 24h minimum-age gate on the watched paths was built and *observed working* (it refused PR #244, correctly, on its first real firing). It was then removed by an explicit operator decision, recorded here rather than quietly dropped.

  **The decision, in the operator's terms:** the cooling-off period is a stand-in for a second reviewer. With exactly one contributor, the only machine a hook change reaches is the author's own; and a credential compromise capable of landing such a change has already lost the game by other routes, where the second-account control (`@criticalsec`, which never authenticates on the dev laptop) is the real defence. Set against that, the gate's cost was concrete: `.github/workflows/product-lines.yml` is in the watched set and changed **19 times in three weeks**, and each change restarts the clock — so the gate serialized ordinary CI work behind a control that only its own author could ever trip.

  **What this concedes, stated rather than smoothed over (`req-sec-honest-risk`).** The threat the cooling-off actually defends is *not* compromise. It is in-the-moment persuasion — a change that reads well at the end of a long session, quite possibly written by an agent in that same session. That threat does not scale with contributor count; it is fully present at one. A reviewer sitting in the same conversation is subject to the same pressure, and elapsed time was the only control in the set that is not downstream of the author's judgement at the moment of being persuaded. Removing it removes that.

  **What still covers part of it:** `req-dev-localexec-reconsent`. A change to the hashed set re-prompts every contributor — including the author — with the diff, at install time rather than at merge time. That is a second look in a different context, later. Weaker than an enforced delay, not nothing, and on a solo project the spec already calls it the substantive control.

  **The trigger to revisit:** the calculus is contributor-count-dependent and inverts the moment a second person arms these hooks — which is precisely what the `friends` milestone means. The replacement is a genuine outside reviewer on this tier, not a restored timer.
- **Implemented today — distributed consent.** `req-dev-localexec-reconsent` means a change here is re-approved by *every contributor who runs it*, each with the diff in front of them. This is the one control that scales without recruiting anyone, and on a solo project it is the substantive one.
- **Not implemented — an independent reviewer.** A genuinely separate person approving this tier requires a second human with write access, which is an access-and-trust decision rather than a design one. Tracked separately; deliberately not faked with a one-member team, which would read as coverage while providing none.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-elevated-review-1 | Cooling-Off Enforced | ~~Implemented~~ **Withdrawn** | A PR fails its check until the local-execution change has been *unmodified* for the minimum interval. | Built, proven, and **removed by operator decision 2026-08-31** — see the Implementation note above for the reasoning and what it concedes. The design is recorded here because it was correct and may be restored: clocked from the last commit touching the watched paths, never `created_at` (the latter is bypassed by ageing a benign PR then pushing the change); fails closed on a diff error; watches the arming scripts (`hooks-install`, `spawn-session.sh`) and the gate's own workflow, not just the hooks. **The 24h figure was never justified** — it was a round number, not a derived one; a restoration should decide the interval on purpose. |
| req-dev-localexec-elevated-review-2 | Distributed Re-Consent | Implemented | Every contributor re-approves a change to this surface for their own machine. | `req-dev-localexec-reconsent`. |
| req-dev-localexec-elevated-review-3 | Independent Reviewer | Proposed | An approver who is a different person from the author signs off on this tier. | Blocked on a second human with write access; NOT satisfied by a second account of the same person. |

---

### The Push Is Gated Locally
----
RID: `req-dev-localexec-prepush`

Status: `Implemented`

`.githooks/pre-push` refuses a push that CI will reject for bookkeeping, naming the local command
that fixes each finding.

#### Implementation

`scripts/promote-to-main.sh` runs the local gates before it pushes, but it is worth being precise
about what that does and does not cover: it promotes THE session branch of the worktree it runs in,
and it refuses any branch not named `session/<name>`. Every other road to `origin` — a `feat/`
branch pushed by hand, a bundle onto a pending bot PR, a bootstrap push — had **no client-side gate
at all**. This closes that road rather than narrowing the first one.

**Two observations, not a principle.** `PR# 343 - tap` (2026-09-08) went red on three pure-bookkeeping
failures — a stale implements claim, an unsynced traceability fragment, an unsynced Validation Map
row — each of which the promote runs locally and none of which ran, because the PR was opened with
`git push` plus `gh pr create`. `PR# 818 - tap` (2026-09-25) went red on the mypy ratchet, and that
one is the sharper case: mypy HAD been run locally on the module in question, early, and then the
module was rewritten four times. The failure was not forgetting to run a tool; it was running it
against a tree that no longer existed. Remembering harder does not fix that and a hook fixes it
completely.

**What it runs.** Host-side, needing no container, no Django and no `.venv`: the host syntax floor,
`scripts/implements-tag --check`, `scripts/check-dco`, `scripts/check-issue-link`. Then, when a
stack is running, the three guards that have actually reddened a pull request here — the mypy
ratchet, the committed-fragment sync, and the Validation Map sync — invoked by their pytest node
ids, in one process, rather than as the whole corpus. Each failed node id still maps to its own fix.

**What it does NOT run: the test lanes.** They stay the promote's job and CI's. A hook long enough
to make people reach for `--no-verify` protects nothing, which is a real cost and not a
hypothetical one — the whole mechanism depends on never being the obstacle it is cheaper to disable
than to satisfy.

**When no stack is up the container checks are SKIPPED WITH A WARNING, not blocked.** A bare clone
must still be able to push; refusing there would teach `--no-verify` as the ordinary road and cost
more than it saves. Every session worktree has a stack, which is where both observed failures
happened, so the skip is a concession at the edge rather than a hole in the middle.

**On a consent mismatch it turns ITSELF off — the opposite call from `pre-commit`, and the
reasoning does not transfer between them.** `pre-commit`'s action is a stdlib-only SCAN of staged
content, so declining to scan is exactly what a hostile change would want and it keeps running. This
hook's action is to EXECUTE four repository scripts and a container command. Running that under a
stale consent hash does not protect the developer; it enlarges the very surface
`req-dev-localexec-reconsent` exists to freeze. So on a mismatch it prints that the gate is off,
names `scripts/hooks-install`, and lets the push proceed: never unconsented code, never blocked
work. The residual regress — this hook and `_consent_check.sh` both come from the checkout — is the
one `_consent_check.sh` documents and terminates out of band, through CODEOWNERS plus a CI guard
that runs off this machine.

**It refuses to attest to a tree it did not check.** Every check reads the WORKING TREE, which is
evidence about the push only when the pushed commit IS the working tree. So each non-deletion ref
must equal `HEAD` and the tree must be clean; otherwise the hook prints that it cannot attest and
gets out of the way. A green verdict about a different revision than the one leaving the machine is
worse than no verdict, and "covers any branch" would otherwise have been a claim about coverage it
did not have.

**A missing checker is reported, not skipped.** In an armed clone these files are present by
construction, so an absent script, a missing interpreter or an absent `scripts/dc` is printed under
"these checks did NOT run" rather than routed around. Otherwise clearing an executable bit buys a
green push.

**Bypass is git's own** — `git push --no-verify`. Deliberate, visible in a transcript, and not an
environment variable nobody can see afterwards.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-prepush-1 | Refuses With The Fix | Implemented | A push whose claims, fragments, Map or mypy ratchet are out of order is refused, and the message names the command that fixes each one. | A gate that reports a failure without its remedy just moves the search. |
| req-dev-localexec-prepush-2 | Covers The Second Road | Implemented | The hook runs on a push of ANY branch, not only `session/<name>`, so a hand-pushed branch is gated too. | The promote refuses anything else; that was the gap. |
| req-dev-localexec-prepush-3 | Degrades Visibly | Implemented | With no running stack the container-dependent checks are skipped and the skip is printed; the push proceeds. | A silent skip would read as a pass. |
| req-dev-localexec-prepush-4 | Not The Lanes | Implemented | The hook runs deterministic bookkeeping checks only; test lanes remain the promote's and CI's. One bounded exception, disclosed: the spec-read audit (`-9`) executes the branch's touched, unlisted core test files inside the stack's container, only to observe which spec files they read; their pass or fail is not the hook's verdict. That widens what the hook executes (branch test code, in the container, never on the host) and is part of what a maintainer re-consents to. | Keeps it short enough not to be bypassed habitually. |
| req-dev-localexec-prepush-5 | Off On Mismatch | Implemented | A consent mismatch disables the gate — it runs no repository script and lets the push through, naming `scripts/hooks-install`. | Opposite call from `pre-commit`: that hook SCANS, this one EXECUTES repo code, so running it under stale consent enlarges the frozen surface. |
| req-dev-localexec-prepush-6 | Only The Pushed Revision | Implemented | Checks run only when every non-deletion ref equals `HEAD` and the tree is clean; otherwise the hook says it cannot attest and exits 0. | A verdict about a different revision is worse than none. |
| req-dev-localexec-prepush-7 | Absence Is Reported | Implemented | A missing checker, interpreter or `scripts/dc` is printed as not-run rather than skipped silently. | Otherwise clearing an executable bit buys a green push. |
| req-dev-localexec-prepush-8 | One Process, Each Finding Named | Implemented | The three container checks run as one pytest process, and each failed check is still reported with its own fix; a red that names none of them is still a refusal. | One Django start-up and one memoised parse instead of three: measured 40 s as three processes, 31–32 s as one (2026-12-06). |
| req-dev-localexec-prepush-9 | Spec Readers Listed | Implemented | With a running stack, the core test files the branch adds or changes since its merge-base with `origin/main` that are not in `tap/spec_reader_tests.txt` run with `-p tap.spec_read_audit`, and `--check` decides: an unlisted reader is refused, named, with the line to add. The tests' own pass or fail is not the hook's verdict (`-4`); a recording that never happened is still a refusal. No merge-base is printed as not run. | CI's core_ci line failed 16 PRs in 4 weeks on this, each after a 12-22 minute lane with every test green, and every one was a new or changed test file (tap#1805). A listed file cannot fail the check, so only unlisted ones run: about 4-5 s each, measured. |

### Host Code Parses On A Host Interpreter

RID: `req-dev-localexec-host-syntax-floor`

Status: `Implemented`

#### Implementation

Everything this repo runs on a developer's machine — and on a CI runner, which is also
somebody's machine — starts under `python3` from the PATH, before any container exists.
That interpreter is not the image's 3.14. A module using newer grammar dies at **parse**
time, before its first statement, so no `try`/`except` inside it can soften the landing
and no caller can distinguish it from "the tool is missing".

`tap/host_syntax_floor.py` holds those modules to `HOST_SYNTAX_FLOOR`, checked with
`ast.parse(..., feature_version=)` — CPython's own parser, so the verdict and the error
text are the ones a real old interpreter would produce, without needing one installed.
It is stdlib-only and parses at its own floor, because the pre-commit hook runs it under
the same bare `python3` it polices.

The target list is **derived** from actual `python3 …` invocations under `scripts/`,
`.githooks/`, `.github/workflows/` and `docker/`. The hand-written names remain only as
a floor for modules reached some other way. This is the half that failed: the predecessor
guard checked that host modules import only stdlib, from a hand-maintained list of seven.
`tap/bom_inputs.py` became host-run the day `scripts/change-tier` began invoking it,
nobody edited the list, and the module carried PEP 758 syntax. On the runner it failed to
parse, `change-tier` discarded its stderr, the tier fell closed to `boot`, and every pull
request ran the full lane set instead of the one-minute docs lane — for weeks, invisibly
(`tap#400`). Failing closed was correct; failing closed while swallowing the reason is
what made it invisible, so the classifier's stderr is now reported.

A derived list is only as good as its derivation, so the guard carries controls: the scan
must find a known call site by name, must return a non-empty set, and the floor check must
reject the exact construct that broke us. A guard that silently covers nothing reports
green over precisely the surface it claims.

**The closure, not the call site (tap#1277).** On 2026-11-21 the pre-commit secret scan died on
Debian 13's own `python3` (3.13) with `SyntaxError: multiple exception types must be
parenthesized`, while the floor check passed. `.githooks/precommit_secret_scan.py` was held to the
floor; `tap/credential_patterns.py`, which it imports, was not. A module is host-run when anything
host-run imports it, so the checked set is now the transitive closure of first-party imports from
every derived and declared module: absolute and relative imports, plus each enclosing package's
`__init__.py`. A file under the host directories whose shebang names `python3` is a host module too,
whatever its suffix, because hooks and CI run `scripts/check-issue-link` and its siblings directly.

**One resolver.** Host tools no longer call the machine's `python3`. They call `scripts/py`, which
runs the first of these that exists:

1. `python3`, if it meets `HOST_SYNTAX_FLOOR`.
2. `python3.14`.
3. `uv run --no-project --python <requires-python>`. uv fetches its own managed interpreter and never
   touches the system Python.

With none of them it exits 127 and prints what to install. That is the macOS case: the system
`python3` there is 3.9. The resolver **states** the floor and the version uv fetches rather than
reading them from `tap/host_syntax_floor.py` and `pyproject.toml`. It is in the consent hash and
those files are not, so reading them would let an unreviewed edit change the interpreter every hook
runs on without moving the hash. A test holds both numbers equal to their sources. A shell source
under `scripts/` or `.githooks/` that names a bare `python3` fails the guard. The resolver itself is
the one exception, and comments and Python sources aren't shell. The derivation reads calls through
the resolver exactly as it read `python3` calls.

#### Acceptance Criteria

| ACID | Title | Status | Description |
| --- | --- | :---: | --- |
| req-dev-localexec-host-syntax-floor-1 | Parses At The Floor | Implemented | Every host-runnable module parses at `HOST_SYNTAX_FLOOR`; the check rejects grammar newer than it, accepts it at 3.14, and the floor is strictly older than `requires-python`. |
| req-dev-localexec-host-syntax-floor-2 | The List Is Derived | Implemented | Targets come from real `python3` invocations in host-side sources; the scan must find a named known call site and a non-empty set, so a broken derivation fails loudly instead of covering nothing. |
| req-dev-localexec-host-syntax-floor-3 | The Reason Survives | Implemented | A host tool whose python helper cannot run reports that helper's own stderr; failing closed never discards the cause. |
| req-dev-localexec-host-syntax-floor-4 | The Closure Is Held | Implemented | Every first-party module a host module imports, transitively (absolute, relative and enclosing packages), and every Python-shebang file under the host directories, is held to the floor. The real tree's `tap/credential_patterns.py` is in the set. |
| req-dev-localexec-host-syntax-floor-5 | One Resolver | Implemented | No shell source under `scripts/` or `.githooks/` other than `scripts/py` calls a bare `python3`; a planted call is found, and comments and Python sources are not counted. |
| req-dev-localexec-host-syntax-floor-6 | The Resolver Fails Loud | Implemented | `scripts/py` uses a host `python3` that meets the floor; otherwise uv at `requires-python` with no project; otherwise it exits 127 naming what to install. |

### CI Runs Repo Python On The Repo's Interpreter

RID: `req-dev-localexec-runner-interpreter`

Status: `Implemented`

#### Implementation

A CI runner is a host, but unlike a developer's machine it can be given the right
interpreter in one step. The floor above holds host-run modules to 3.12 so they survive a
bare `python3`; it derives its targets from the `python3 …` text it can see. It could not see
the module that broke publishing: `publish-images` ran `python3 scripts/sbom/generate.py` (which
parses at the floor) on the runner's system interpreter, and `generate.py` loads
`tap/fips_pins.py` **by path at runtime** — PEP 758 syntax, 3.14-only. Every publish from
2026-09-02 to 2026-09-17 shipped images with provenance but **no SBOM attestations**
(`tap#518`); the transitive gap in the floor is `tap#523`.

So CI does not lean on the floor. Every workflow job that runs repo Python first installs the
interpreter `pyproject.toml`'s `requires-python` names — `actions/setup-python` with
`python-version-file: pyproject.toml`, the pattern `product-lines.yml`, `grype-nightly.yml`
and `plugin-ci.yml` already used — or runs it through `uv run`, which resolves
`requires-python` itself. The version is derived, never authored twice: a `python-version:`
literal is a violation. The floor keeps its job on developer machines and hooks, and as
defence in depth.

`tap/guards/workflow_runner_python.py` enforces it over `.github/workflows/*.yml`. "Runs repo
Python" means an interpreter given a path (a variable path fails closed), `-m` a repo module or
an interpreter-bound tool (`pip`, `build`), or inline code (`-c`, stdin, heredoc,
`shell: python`) that imports repo modules. Container-side commands (`docker run|exec`,
`docker compose`, `scripts/dc`, jobs with `container:`) and version probes do not count, and
an exemption covers only the one command holding the interpreter. A setup step protects only
later steps under the same `if:`, never with `continue-on-error`. The
escape hatch is a job-level `# guard-allow: req-dev-localexec-runner-interpreter — <reason>`.
A local composite action a job calls (`.github/actions/<name>`) is read through: its steps
count as the job's own, in place, under the calling step's `if:`, and an action the scan
cannot read fails closed (tap#1421). Scope limit, named: workflow and action YAML only — a
script a step calls (`scripts/change-tier`) runs its own `python3` and stays the floor's to
police.

Deriving the interpreter is only half of it: the source has to name ONE version. An open
`requires-python = ">=3.14"` lets every resolver take the newest Python it can get, and on
2026-10-09 uv 0.13.0 made 3.15 its default download. Plugin CI's tooling sync, on a
`setup-uv` with no version, took both the new uv and CPython 3.15.0. The locked closure had no
cp315 wheels, so every plugin nightly failed at install (`tap#1008`). So `requires-python`
admits exactly one minor line, the one the image's Wolfi `python-3.N` packages carry. The uv
release line is pinned once too, as `[tool.uv] required-version` in the same file:
`setup-uv` reads it, a job whose workspace root is not this repository points `version-file`
at the core's `pyproject.toml`, and the Dockerfile's `ghcr.io/astral-sh/uv:<tag>` must satisfy
it. Moving to a new Python or uv minor is one deliberate commit that edits the bound and the
image together. `tap/tests/test_python_uv_pins.py` holds them in step.

#### Acceptance Criteria

| ACID | Title | Status | Description |
| --- | --- | :---: | --- |
| req-dev-localexec-runner-interpreter-1 | Derived Interpreter Precedes Repo Python | Implemented | A job step that runs repo Python (path, repo `-m` module, `pip`/`build`, or inline code importing repo modules) is a violation unless an earlier step in the same job is `actions/setup-python` with `python-version-file` naming a `pyproject.toml`; a later setup step does not count, nor does one under a different `if:` or with `continue-on-error`. Absolute interpreter paths (`/usr/bin/python3`) count. |
| req-dev-localexec-runner-interpreter-2 | The Version Is Never A Literal | Implemented | A `setup-python` step with a `python-version:` literal, or without a `python-version-file` naming a `pyproject.toml`, is a violation and does not satisfy -1. |
| req-dev-localexec-runner-interpreter-3 | Only The Host Interpreter Counts | Implemented | `uv run`/`uvx`, container-side commands (`docker run|exec`, `docker compose`, `scripts/dc`, job `container:`), version probes, and stdlib-only inline code are not violations; an exemption covers only the simple command holding the interpreter (split at unquoted `;` `&&` `||` `|`), never the rest of the line; a job-level `guard-allow` annotation exempts the job. |
| req-dev-localexec-runner-interpreter-4 | Catches The Break It Exists For | Implemented | The scan flags the pre-`tap#518` `publish-images.yml` manifest job and passes the fixed one. |
| req-dev-localexec-runner-interpreter-5 | One Minor Line, Bounded | Implemented | `requires-python` admits exactly one Python minor version, and it is the minor of the Wolfi `python-3.N` packages the Dockerfile installs; an open upper bound fails. |
| req-dev-localexec-runner-interpreter-6 | The uv Version Is Derived Too | Implemented | `[tool.uv] required-version` names a range within one uv minor that the Dockerfile's `ghcr.io/astral-sh/uv:<tag>` satisfies. Every `setup-uv` step carries no `version:` literal, and either runs where this repository is checked out at the workspace root or sets `version-file` to a `pyproject.toml`; a job whose root is another repository and that sets neither fails. |

---

### Skill Grants Follow Their Audience
----
RID: `req-dev-localexec-skill-grants`

Status: `Implemented`

Every repo skill (`<app>/skills/<name>/SKILL.md`) declares who runs it, and its `allowed-tools` grant
pre-approves only what that audience may run without a prompt. Nothing outward or consent-gated is
ever pre-approved, and the one arbitrary execution a grant may carry is the pinned exec, which runs any program inside the session's web container and which the owner accepted
for development skills (Q57c, below).

#### Implementation

A skill is local execution twice over: its body is text an agent obeys, and its frontmatter grant is
something Claude Code acts on before anyone reads the body. The Claude Code skills and permissions
references settle what that grant is, which older skills hedged on: `allowed-tools` **pre-approves and
never restricts**, for the turn that invokes the skill; a project skill's grant applies even in a `-p`
run in a folder nobody trusted, so the one committed skill (`get-started`) is a grant to anyone who
clones; and a Bash rule is a prefix text match that does not strip runners, so `Bash(scripts/dc *)`
pre-approves anything `docker compose` can do. Read-only built-ins (`ls`, `cat`, `grep`, `find`,
read-only `git`) never prompt, so granting them is noise.

The rules below are the owner rulings of 2026-12-04 (George, Q57a–e and Q58a–g) and 2026-12-05 (Q63a), recorded here so
they can be checked:

- **The audience marker** (Q57a). `metadata.tap-audience` is `development`, `operator` or `both`,
  required with no default; `both` is held to the operator rule. `metadata` is the Agent Skills spec's
  free string map, which Claude Code ignores, so the marker changes nothing at run time and everything
  at review time. There is no `maintainer` audience (Q58e): outward acts prompt for everyone.
- **The never list** (Q57b): bare `Bash`, `Bash(scripts/*)`, `scripts/py`, `python3 *`, `docker *`,
  an unpinned `scripts/dc *`, `scripts/dc run`, `scripts/dc down`, `git *`, `git push`, `git config`,
  `gh *`, `curl *`, `gpg *`, and `scripts/hooks-install`, `promote-to-main.sh`, `release-plugin.sh`,
  `spawn-session.sh`, `despawn-session.sh`. It is matched on the **program**, whatever arguments follow
  and however the wildcard is spelt (`cmd *`, the legacy `cmd:*`, `cmd -c *`, an absolute path), and it
  covers every interpreter (`python*`, `pip*`, `uv`), shell and command runner (`bash`, `env`, `sudo`,
  `xargs`, `timeout`, …) and network client (`ssh`, `wget`, …), since each of those runs or reaches
  whatever its arguments say. A program path must be canonical: `scripts/./py`, `scripts/uuid7/../dc`,
  `scripts//dc` or a trailing `/` is refused outright, because the shell resolves it to a program the
  name checks never saw; a never-listed script is matched by its basename too, and a repo script must
  resolve, through no symlink, to a file inside `scripts/`.
- **Development** (Q57c, Q58d) may pre-approve only: the one pinned in-container form,
  `Bash(scripts/dc exec -T web uv run --no-sync *)`, with every in-container command in the body
  written that way; `scripts/dc ps|logs|up -d|restart|stop`; a **reviewed** repo script in a
  **registered argument shape** (the guard's `DEV_SCRIPT_RULES`: each entry point was read before it
  was listed, with the shapes a skill may grant, such as `scripts/uuid7 *` or exactly
  `scripts/drive-browser probe`, so a script nobody reviewed, or a subcommand nobody listed, prompts
  even when it is a canonical file under `scripts/`); local `git add|commit|switch -c`; the tools `Read`, `Grep`, `Glob`, `Write`,
  `Edit`, `WebSearch` (Q58f) and `Task`, `Skill`, `AskUserQuestion`, which run nothing themselves; and a
  named per-skill addition an owner ruling made, today only `get-started`'s `uname` and `mkdir` (Q58a).
  **A committed skill may not pre-approve any repo script** (Q63a, narrowing Q58a, widened from
  `scripts/dc up` to every `scripts/` path in the 2026-12-05 mop-up of the #1675 review): its grant
  reaches anyone who clones, even in an untrusted `-p` run, and a `scripts/` path runs that checkout's
  own copy of the script, which the clone controls. `scripts/dc logs` is as much the checkout's code as
  `scripts/dc up`. `get-started`, the one committed skill (its link is the `.gitignore` re-include),
  therefore pre-approves only `Read`, `Grep`, `Glob`, `uname` and `mkdir`; starting containers and
  reading their logs prompt.
  Everything else prompts, WebFetch included. In particular every `gh` call and every remote `git` read
  (`gh issue list`, `gh repo list`, `git ls-remote`) prompts: they reach GitHub with the developer's
  credentials, and Q58e keeps outward acts prompting for everyone. The pinned exec fixes the container
  and the runner, not the program, so it is arbitrary execution inside this stack's web container; the
  owner accepted that reach for development skills knowingly, since editing code and running its tests
  already has it. **For `run-tests` this is a widening, not a narrowing:** it pre-approved only reading
  before this requirement and now pre-approves the pinned exec, `scripts/test` and `scripts/pytest-serial`,
  so a routine test run does not stop for a prompt (Q57c).
- **The exceptions to "nothing outward", stated precisely.** `WebSearch` is pre-approvable because it is
  a read-only search the client runs, not an act on the developer's behalf with their credentials; it
  fetches no page (WebFetch prompts). A registered script may reach outward only when the script itself
  is the gate on that act, and only to read: today `scripts/bug-fix-intake` (one GitHub issue,
  author-gated, read as data) and `scripts/verify-openssl-release` (public OpenSSL release metadata
  and signatures; it edits nothing) for development, and the operator wrapper below. None pushes,
  opens a PR, releases, spawns or records a consent. `scripts/drive-browser drive` runs page JavaScript
  in a headless Chromium against this session's own stack; what holds that browser to the one
  `http://localhost:<WEB_PORT>` origin is in-browser, not an OS-level egress boundary: Playwright routes
  and a dead proxy refuse HTTP(S) and WebSocket requests to any other origin, and Chromium's WebRTC
  policy `disable_non_proxied_udp` leaves WebRTC only that dead proxy. Other non-HTTP traffic is not
  confined. `drive` also refuses a Playwright venv that is not the stamped, hash-checked install of
  `tap_web/skills/drive-browser/requirements.txt` (`venv_check.py`), so a leftover or hand-made venv
  never supplies the code it runs. The stamp also binds the interpreter: `bin/python`'s real path
  (through every symlink), that file's sha256 and `pyvenv.cfg`'s sha256, checked immediately before
  the session is minted, which `drive` then hands to `bin/python`, so an interpreter swapped or
  re-pointed before that check is refused and never receives the session. The check is point-in-time:
  a swap in the window between the check and the exec (the mint runs inside it) is outside what it can
  see, a residual TOCTOU that only keeping others from writing the venv closes. Only `install` stamps, after its
  hash-checked pip install into a fresh venv; an upgraded base interpreter therefore needs a fresh
  install. What the stamp cannot stop is a deliberate forgery by whoever can write the venv.
- **Operator and both** (Q57d) may pre-approve only `Read`, `Grep`, `Glob`, `scripts/dc ps|logs`, their
  own vetted wrapper granted **by subcommand**, and file writes into **one registered directory**
  (`Write(<dir>/*)`). They may not pre-approve exec, a restart, a grid write or anything touching a
  secret. Both registries live in the guard (`OPERATOR_WRAPPERS`, `OPERATOR_WRITE_DIRS`), so adding one
  is a reviewed change; a directory that executes or configures the repository (`.githooks`, `.claude`,
  `.github`, `scripts`, `docker`, `.git`), an absolute path, `~` or `..` is refused whatever the registry
  says. Today: `submit-a-bug` writes `.bug-reports/` and is granted `scripts/bug-report`'s local verbs plus
  `search` and `issue`, which read GitHub only through the wrapper's gates (our repositories, fixed
  fields, every byte read as data). `send`, the one outward act, is not granted and prompts; it also
  refuses unless the reporter typed a yes for exactly those bytes at their own terminal (`consent`, which
  refuses input that is not a terminal and is not granted either).
- **Nothing outside `allowed-tools` executes.** Frontmatter that runs something on its own (`hooks`,
  `shell`, `agent`) and `!`-command preprocessing in a body are refused; one arrives through a reviewed
  change to the guard, not through a skill edit.

`tap/guards/skills.py` (slug `skill-conformance`) holds every skill to this per commit, and
`tap/tests/test_skill_conformance.py` runs it once per skill so a failure names the skill. The procedure
is the `create-skill` skill and the read-only review is `verify-skill`, both under `tap/skills/`. The
guard's two body cross-checks (every granted prefix is used; every fenced command is granted, a
read-only built-in, or marked `# prompts`) were ruled warn-first until the backlog drained (Q57e); the
backlog was drained in the change that added them, so they fail hard.

The fence scan judges what each command runs: it splits at `&&`, `||`, `;`, `|` and `&`, scans the
commands inside `$(…)`, backticks, `if`/`while`/`until` conditions and `export`, matches a rule without
`*` exactly, and does not count a read-only tool as read-only when it writes (an output redirection to a
file, `sed -i`, `find -exec`/`-delete`, `sort -o`, `git … --output`). `sed` is read-only only when its
program is provably so: a `w`/`W` command or an `s///w` flag writes a file without `-i`, GNU's `e`
command and `s///e` flag execute, and a `-f` script, an option or a command the scan does not know
counts as a write.

**What it does not do.** It reads ` ```bash ` fences, not prose or indented code, so a command written
inline is reviewed by `verify-skill` rather than the guard. It is a scanner, not a shell parser: a
construct it does not model (a function body, `eval`'d text, a here-string) is a reviewer's to read. It cannot say a grant is the *narrowest*
that keeps the common path prompt-free; that stays a reviewer's judgement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-dev-localexec-skill-grants-1 | Audience Declared | Implemented | A skill whose frontmatter does not parse, whose `name` is not its directory, or whose `metadata.tap-audience` is absent or not `development`/`operator`/`both` fails. | No default: an unmarked skill is a defect, not a development skill. |
| req-dev-localexec-skill-grants-2 | Never List Refused | Implemented | A grant of bare `Bash`, `scripts/*`, an interpreter, a shell or command runner, `docker`, an unpinned or unlisted `scripts/dc` form, `git` beyond add, commit and switch -c, any `gh`, `curl`, `gpg`, or a consent or release script fails in every audience, whatever its arguments or wildcard spelling (`cmd *`, `cmd:*`, `cmd -c *`, an absolute path); a program path that is not canonical (`.`, `..`, `//`, a trailing `/`) fails outright. | The pinned exec form is the only `scripts/dc exec` that passes. |
| req-dev-localexec-skill-grants-3 | Audience Allow-Lists | Implemented | A grant not on its audience's list fails. `development`: the pinned exec, `scripts/dc` ps/logs/up -d/restart/stop, a script entry point and argument shape registered in `DEV_SCRIPT_RULES` that resolves, through no symlink, inside `scripts/` (an unregistered script, or a registered one in an unregistered shape, fails), local `git add`/`commit`/`switch -c`, `Read`/`Grep`/`Glob`/`Write`/`Edit`/`WebSearch`/`Task`/`Skill`/`AskUserQuestion`, and a registered per-skill addition. `operator` or `both`: `Read`/`Grep`/`Glob`, its registered wrapper subcommands, `scripts/dc ps` or `logs`, and `Write(<dir>/*)` for its registered directory only, never one that executes or configures the repository. | Development scripts, operator wrappers, write directories and per-skill additions are registered by name in the guard, so adding one is a reviewed edit. |
| req-dev-localexec-skill-grants-4 | No Read-Only Grants | Implemented | A grant of a command that already runs without a prompt (`ls`, `cat`, `grep`, `find`, read-only `git`) fails. | Noise hides the grants that matter. |
| req-dev-localexec-skill-grants-5 | Source Of Truth Resolves | Implemented | A skill without a `Skill source-of-truth` note naming its own path, saying the spec wins, and citing a spec path that exists fails. | |
| req-dev-localexec-skill-grants-6 | Listed Where Agents Look | Implemented | `CLAUDE.md` § Skills names every skill in its table, and its "TAP ships N repo skills" equals the number of skills. | |
| req-dev-localexec-skill-grants-7 | House Rules In Skill Text | Implemented | A skill assigning a `SECRET*`/`TOKEN*`/`PASSWORD*`/`API_KEY*`-named constant, or hedging on whether `allowed-tools` restricts, fails. | Codacy matches secret-shaped names; the docs settle the hedge. |
| req-dev-localexec-skill-grants-8 | Grant Matches The Body | Implemented | Every granted Bash rule appears in the body, and every command in a ` ```bash ` fence (including substitutions, conditions and `export`) is granted (a rule without `*` exactly), a read-only built-in that writes nothing, or marked `# prompts`; a `sed` with a `w`/`W` or `e` command, an `s///w` or `s///e` flag, `-i`, a `-f` script or an option it does not know is a write. | Ruled warn-first (Q57e); hard since the backlog drained in the same change. |
| req-dev-localexec-skill-grants-9 | Nothing Runs Outside The Grant | Implemented | A skill whose frontmatter carries `hooks`, `shell` or `agent`, or whose body uses `!`-command preprocessing, fails. | Each runs something before or beside `allowed-tools`. |
| req-dev-localexec-skill-grants-10 | A Committed Skill Runs No Repo Script | Implemented | A skill whose `.claude/skills/` link is committed (a `.gitignore` re-include) and that pre-approves any `scripts/` path (`scripts/dc` in any form, a registered script, `./scripts/…` or an absolute path into a `scripts/` directory) fails. | Owner rulings 2026-12-05: Q63a for `scripts/dc up`, widened to every repo script in the mop-up of the #1675 review: the grant reaches an untrusted `-p` clone, and every `scripts/` path runs that clone's own code. |
| req-dev-localexec-skill-grants-11 | The Session Goes To The Stamped Interpreter | Implemented | `scripts/drive-browser drive` refuses, before it mints a session, a venv whose `bin/python` real path or sha256, or whose `pyvenv.cfg` sha256, differs from what `install` stamped after its hash-checked pip install; nothing but `install` writes the stamp. | Review of #1724: the stamp covered the packages, not the program that receives the minted session. |

---

## Relationship To Other Specs

- **`specs/spec-security-posture.md`** — this spec is an instance of `req-sec-cheap-edges`: the ownership and consent edges cost almost nothing to lay while the surface is already open, and would be a retrofit later. `req-sec-honest-risk` is why the residual cost of declining hooks is stated rather than smoothed over.
- **`specs/spec-cicd-ai-review.md`** — `req-cicd-ai-review-least-privilege-5` is the CI-side half: CODEOWNERS covers build/exec plumbing. This spec is the developer-machine half of the same principle.
- **`tap_cares/specs/spec-tap-cares-secrets.md`** — `req-tap-cares-secrets-precommit` owns the pre-commit secret scan's behavior. This spec owns whether and how it is armed.
- **`specs/spec-cicd-hardening.md`** — `req-cicd-dco-signoff` owns the trailer and its enforcement. This spec owns the fact that the applying hook is opted into.
- **`specs/spec-dev-multisession.md`** — `spawn-session.sh` is the invoker that offers the install; the decision itself belongs here.

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed | Requirement has been designed but not yet accepted for implementation. |
| Approved for Development | Requirement is accepted and ready to be implemented. |
| In Development | Actively being worked on. |
| Implemented | Has been written. |
| Verified | Has met the acceptance criteria. |
| In Force | Standing doctrine: in effect now, and never "completed". Expects conformance from other work rather than an implementation of its own. |
| Refactoring | In the process of being re-worked. |
| Deprecating | In the process of being deprecated. |
| Deprecated | No longer part of the current architecture. |
