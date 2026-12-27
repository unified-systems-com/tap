#!/usr/bin/env bash
# scripts/promote-to-main.sh — promote the current session worktree's commits
# to origin/main.
#
# Implements req-dev-multisession-promote-script (specs/spec-dev-multisession.md)
# which codifies steps 1–4 of req-dev-multisession-push-workflow as one
# invocation:
#   1. Fetch origin/main.
#   2. Pre-push merge of origin/main into the session branch (surfaces real
#      conflicts in the session worktree, the right place to resolve them).
#   3. PR promote (req-cicd-branch-protection PR flow): push the session branch,
#      open/update the promote PR, run the local fast lane in the shadow of the
#      server-side checks, ARM auto-merge after the cheap checks (the local lane
#      is advisory and DISARMS on red; TAP_PROMOTE_ARM_AFTER_LOCAL=1 arms after it) — the
#      server (required `gate` check incl. the CI cold-boot/lean-boot jobs)
#      decides the landing. Direct atomic push survives ONLY as the
#      bootstrap/skip-hatch path (cloud gate inactive), where it rides the
#      admin bypass loudly.
#   4. Sync the primary worktree (git -C ~/tap-sessions/main pull --ff-only)
#      so the local main ref the next spawn branches from is current.
#
# Usage:
#   scripts/promote-to-main.sh           # promote this session
#   scripts/promote-to-main.sh --dry-run # report what would happen; no writes
#   scripts/promote-to-main.sh --skip-local  # contributor road only: skip the advisory local lane
#
# The road follows the caller's GitHub permission (scripts/promote-road): a push-capable account takes the
# maintainer road below; a read or triage account takes the contributor road (push to the caller's fork, the PR
# from that fork, no auto-merge; tap#2118).
#

set -euo pipefail

bold() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }
info() { printf "    %s\n" "$1"; }
warn() { printf "\033[33m    %s\033[0m\n" "$1"; }
fail() { printf "\033[31m    ERROR: %s\033[0m\n" "$1" >&2; exit 1; }

DRY_RUN=0
SKIP_LOCAL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -n|--dry-run) DRY_RUN=1; shift ;;
    --skip-local) SKIP_LOCAL=1; shift ;;
    -h|--help)
      sed -n '/^# Usage:/,/^# *$/p' "$0" | sed 's/^# //; s/^#//'
      exit 0
      ;;
    -*) fail "Unknown flag: $1" ;;
    *)  fail "Unexpected arg: $1" ;;
  esac
done

# Mirror real git ops vs a "would: ..." log line, depending on --dry-run.
dry() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    info "[dry-run] would: $*"
  else
    "$@"
  fi
}

# Operate on the worktree we were invoked from, not the script's location —
# the orchestrator cd's into each session before calling us.
REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || fail "Not inside a git worktree."
cd "$REPO"

# Sanity: must be on a session/<name> branch
# (req-dev-multisession-push-workflow-1 — never edit on main).
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
OTHER_BRANCH=0
case "$BRANCH" in
  session/*) SESSION="${BRANCH#session/}" ;;
  main)      fail "On 'main' — promote from a session worktree, not the main worktree." ;;
  HEAD)      fail "Detached HEAD. Checkout the session branch first." ;;
  *)         SESSION="${BRANCH//\//-}"; OTHER_BRANCH=1 ;;   # refused below unless the contributor road allows it
esac

# The repository this clone pushes to, owner/repo, read from origin (tap#2120 round 1: every GitHub call names it).
origin_slug() {
  local url slug
  url="$(git remote get-url origin 2>/dev/null)" || return 1
  slug="$(printf '%s' "$url" | sed -E 's#^.*github\.com[:/]##; s#\.git$##')"
  [[ "$slug" == */* && "$slug" != *" "* ]] || return 1
  printf '%s\n' "$slug"
}

# The road (tap#2118): the caller's GitHub permission decides. Read-only, and it fails closed (no guessing).
ROAD="$(scripts/promote-road)" || fail "Could not choose the promote road (see the line above). Nothing was pushed."
if [[ "$OTHER_BRANCH" -eq 1 ]]; then
  if [[ "$ROAD" == "maintainer" ]]; then
    fail "Unexpected branch '$BRANCH'. The maintainer road expects 'session/<name>'."
  fi
fi

# Sanity: clean working tree. Merge would refuse anyway, but a clear message
# is friendlier than git's default. Untracked files are fine (e.g. .env.local,
# .dev-credentials) — only staged/unstaged changes block us.
if ! git diff --quiet || ! git diff --cached --quiet; then
  fail "Working tree is not clean. Commit or stash before promoting."
fi

bold "Promoting $BRANCH → origin/main"

# ---------------------------------------------------------------------------
# Step 1: fetch.
# ---------------------------------------------------------------------------
info "Fetching origin/main..."
dry git fetch origin main

# Snapshot how this branch sits against origin/main.
AHEAD="$(git rev-list --count origin/main..HEAD 2>/dev/null || echo "0")"
BEHIND="$(git rev-list --count HEAD..origin/main 2>/dev/null || echo "0")"
info "  ahead of origin/main:  $AHEAD"
info "  behind origin/main:    $BEHIND"

if [[ "$AHEAD" -eq 0 ]]; then
  info "Nothing to push. Done."
  exit 0
fi

# ---------------------------------------------------------------------------
# Step 2: pre-push merge (req-dev-multisession-push-workflow-2).
# Skip when not behind to avoid a redundant empty merge commit.
# ---------------------------------------------------------------------------
if [[ "$BEHIND" -gt 0 ]]; then
  info "Pre-push merge: merging origin/main into $BRANCH ($BEHIND commits behind)..."
  if [[ "$DRY_RUN" -eq 1 ]]; then
    info "[dry-run] would: git merge --no-edit origin/main"
  else
    if ! git merge --no-edit origin/main; then
      # The generated traceability report is a KNOWN conflict magnet (every
      # session regenerates it; aggregates + sorted tables collide even for
      # disjoint work — bit three promotes in one day, 2026-08-24). Its
      # generated blocks carry zero authored content and their INPUTS (spec
      # ACIDs + markers) merged cleanly, so regenerate-on-the-merged-tree IS
      # the correct merge — computed by the generator, not by git. The commit
      # below CONCLUDES the in-progress merge (MERGE_HEAD present), so it is
      # always creatable, even byte-identical to main's copy (zero-drift case).
      #
      # Trust note (AI-review disposition, PR #120): the syncs execute the
      # merged branch's code in the web container — no NEW privilege: the local
      # gates below already execute that same branch's code (pytest IS
      # arbitrary execution) for a maintainer promoting their own session.
      # scripts/dc bind-mounts this worktree at /app, so regen sees the merged
      # tree, never image contents.
      GEN_REPORT="specs/spec-tap-requirement-traceability.md"
      CONFLICTS="$(git diff --name-only --diff-filter=U)"
      # Exact single-path test: multiple unmerged paths yield a multiline
      # string that cannot equal the one filename. The marker gate self-disarms
      # this path once fragmentation moves the generated blocks out of the
      # spec: a conflict there WITHOUT markers is an authored-prose conflict,
      # where --theirs would destroy session edits — that goes to a human.
      if [[ "$CONFLICTS" == "$GEN_REPORT" ]] \
         && git show ":3:$GEN_REPORT" 2>/dev/null | grep -q "BEGIN GENERATED"; then
        info "Sole conflict is the generated traceability report — auto-resolving by regeneration..."
        git checkout --theirs "$GEN_REPORT"
        git add "$GEN_REPORT"
        if scripts/dc exec -T web uv run python manage.py guards --sync-evidence >/dev/null 2>&1 \
           && scripts/dc exec -T web uv run python manage.py guards --sync-accounting >/dev/null 2>&1; then
          # Stage the DOCUMENTED generated write-set (report + the per-spec
          # fragment dir sam-dev's fragmentation introduces), then fail closed
          # on any write outside it and on any surviving unmerged path — regen
          # side effects must never ride a merge commit unexamined.
          git add "$GEN_REPORT" 2>/dev/null || true
          [[ -d specs/traceability ]] && git add specs/traceability 2>/dev/null
          STRAY="$(git status --porcelain | grep -v -E "^[AMRD ]{2} (specs/spec-tap-requirement-traceability\.md|specs/traceability/)" | grep -v "^??" || true)"
          if [[ -n "$STRAY" ]] || git diff --name-only --diff-filter=U | grep -q .; then
            git merge --abort 2>/dev/null || true
            fail "Regeneration touched paths outside the documented generated set (or left unmerged paths): $STRAY — resolve manually on $BRANCH, then re-run."
          fi
          git commit --no-edit >/dev/null || {
            git merge --abort 2>/dev/null || true
            fail "Auto-resolve commit failed. Resolve manually on $BRANCH, then re-run."
          }
          info "Regenerated on the merged tree; merge committed."
        else
          git merge --abort 2>/dev/null || true
          fail "Regeneration failed (web container up?). Resolve manually on $BRANCH, then re-run."
        fi
      else
        git merge --abort 2>/dev/null || true
        fail "Merge conflicted beyond the generated-report auto-resolve case. Aborted. Resolve manually on $BRANCH, commit, then re-run."
      fi
    fi
  fi
fi

# ---------------------------------------------------------------------------
# Step 2.5 + 2.6: parallelized validation gate (req-dev-multisession-promote-gate,
# req-dev-multisession-ci-gate, req-dev-validation-product-line-lanes-6).
#
# Two validation surfaces gate the push, and they OVERLAP in wall-clock:
#
#   * CLOUD (Step 2.6) — the product-lines `core_ci` lane (free GitHub
#     runners): the full-set authority (every pinned plugin, real image). Same
#     suite the local lane would run, but definitive. Dispatched FIRST so it runs
#     while the local gates run underneath it.
#
#   * LOCAL (Step 2.5) — cold-boot gate + lean-boot gate (structural checks the
#     cloud lane does NOT do) plus a pytest lane. When the cloud gate is ACTIVE it
#     owns the full corpus, so the local pytest is only the FAST fail-fast subset
#     (`scripts/test --fast-relevant`: gryphon corpus deferred to the cloud UNLESS
#     the diff touches the executor footprint, in which case it runs locally too —
#     an executor-touching promote should not learn its corpus verdict ten minutes
#     in, from the server, as a failed round-trip; #254). When the
#     cloud gate is INACTIVE (bootstrap / skip-hatch), the local lane is the SOLE
#     authority and runs the FULL corpus (`scripts/test --gryphon`).
#
# Wall-clock is max(local, cloud), not sum: the cloud run is kicked off, the local
# gates run in its shadow, then we JOIN on the cloud run's conclusion. A local red
# CANCELS the in-flight cloud run (saves compute). Both green ⇒ push. Either red, a
# lost-contact timeout, or an un-runnable cloud gate ⇒ abort with origin/main NOT
# advanced (fail-closed).
#
# The cloud lane runs against a THROWAWAY ref (_ci-gate/<session>), so neither
# origin/main nor origin/session/<name> moves before validation — only Step 3's
# atomic push advances them.
#
# Bootstrap: workflow_dispatch only works once the gate workflow is on origin/main;
# until then the cloud gate is SKIPPED (detected via git) and the local FULL lane is
# the sole authority for that one promote. Escape hatch: TAP_PROMOTE_SKIP_CI_GATE=1
# (skip cloud; local FULL lane is authority). The monorepo-era all-plugins.yml
# fallback was retired 2026-09-09 (tap#364). When the cloud gate SHOULD run, gh with the
# 'workflow' scope is REQUIRED — a missing gh fails closed rather than silently
# downgrading to a possibly-focused local stack.
# ---------------------------------------------------------------------------
# The workflow whose presence on origin/main decides the bootstrap self-skip below
# (Step 2.6). The gate itself runs on the PR the promote opens; `core_ci` is that
# workflow's default `line`, so no dispatch inputs are authored here.
CI_WORKFLOW="product-lines.yml"

# The host-side, cheap checks that run before anything needs the stack: DCO sign-off trailers
# (req-cicd-dco-signoff, enforcing since 2026-08-12; merge commits exempt; strictly stricter than the
# server `dco` job, never quieter) and issue-link trailers (req-cicd-issue-link, tap#327).
run_cheap_gates() {
  info "DCO sign-off trailer check (scripts/check-dco; enforcing — CONTRIBUTING.md is policy) ..."
  scripts/check-dco || return 1
  # Issue-link trailers (req-cicd-issue-link): the range names the issue it serves
  # (`Closes:` / `Part-of:` / `No-issue:`), so the PR body auto-links and the issue
  # auto-closes on merge instead of being swept by hand later (tap#327). Same
  # shape as DCO: host-side, cheap, the enforcing default lives in the script.
  info "Issue-link trailer check (scripts/check-issue-link; enforcing — an unlinked change leaves its issue open) ..."
  scripts/check-issue-link || return 1
  return 0
}

# Run the local validation surfaces in order. $1 = "fast" | "full". Called in a
# condition (`if ! run_local_gates ...`), so `set -e` is relaxed inside the body —
# every step handles its own failure with an explicit `|| return 1`.
run_local_gates() {
  local mode="$1"
  # $2 = "skip-cheap" when the caller already ran run_cheap_gates (the promote arms between the two).
  if [[ "${2:-}" != "skip-cheap" ]]; then
    run_cheap_gates || return 1
  fi
  # Change-tier shortcut (req-dev-validation-product-line-lanes-7): a docs-tier
  # diff (scripts/change-tier — inert documentation only) cannot red pytest or
  # boot, and the server gate applies the same tier logic to its own jobs. The
  # shortcut applies ONLY in `fast` mode — when the cloud gate is inactive
  # (`full`), local is the sole authority and runs everything regardless of tier.
  if [[ "$mode" == "fast" && "$(scripts/change-tier origin/main)" == "docs" ]]; then
    info "Docs-tier diff — local pytest + boot gates skipped (the server gate mirrors the tier; check-dco ran above, secret-scan + dco run on the PR)."
    return 0
  fi
  # boot tier (tap#379): an input of the bill of materials changed (declared once in
  # tap/bom_inputs.py — records, uv.lock, pyproject, the image, compose, .env, the install
  # code, a record's editable path). The server runs the full battery for it; the
  # boot gates run here too, regardless of mode.
  tier="$(scripts/change-tier origin/main)"
  # Specs tier (tap#1373): in `fast` mode run only the spec-conformance subset, the core files that
  # read the specs (tap/spec_reader_tests.txt) — the same set CI's core_ci runs for a specs-tier diff
  # (core-ci.yml `specs_only`), so what would red the server lane reds here first, without the full
  # core walk. `full` mode (cloud gate inactive, local is the sole authority) still runs everything.
  if [[ "$mode" == "fast" && "$tier" == "specs" ]]; then
    if ! scripts/dc ps --status running --services 2>/dev/null | grep -qx web; then
      warn "Validation gate requires this session's stack to be up (scripts/dc up -d)."
      return 1
    fi
    info "Specs-tier diff — local pytest narrowed to the spec readers (scripts/test --spec-readers, as CI's specs tier); boot gates are CI-owned ..."
    TAP_TEST_JOBS="${TAP_TEST_JOBS:-3}" scripts/test --spec-readers || return 1
    info "Spec-reader subset GREEN."
    return 0
  fi
  if [[ "$tier" == "boot" ]]; then
    info "Boot-tier diff (tap/bom_inputs.py) — running the local boot gates too (TAP_PROMOTE_LOCAL_BOOT_GATES=1)."
    export TAP_PROMOTE_LOCAL_BOOT_GATES=1
  fi
  if ! scripts/dc ps --status running --services 2>/dev/null | grep -qx web; then
    warn "Validation gate requires this session's stack to be up (scripts/dc up -d)."
    return 1
  fi
  # Clear mypy's incremental cache — it goes stale across the pre-push merge when a
  # merge moves/deletes a module (content-hash invalidation misses the tree-structure
  # change → false import-untyped in the mypy guard). The .githooks/post-merge hook
  # also clears it; this is the hook-independent fail-safe on the branch that advances
  # origin/main. (Standardizes the fix for the github_core false red on tip a94bc98c.)
  info "Clearing mypy incremental cache (post-merge staleness guard) ..."
  scripts/dc exec -T web sh -c 'rm -rf /app/.mypy_cache' 2>/dev/null || true
  if [[ "$mode" == "full" ]]; then
    # Sole authority: run the FULL corpus. --gryphon forces the gryphon corpus ON
    # regardless of the diff (req-dev-validation-suite-tiers-4).
    info "Local pytest — FULL lane (scripts/test --gryphon; cloud gate inactive → sole authority) ..."
    scripts/test --gryphon || return 1
  else
    # Cloud owns the full corpus incl. gryphon; local runs the fast fail-fast subset.
    info "Local pytest — FAST-RELEVANT lane (scripts/test --fast-relevant; corpus runs locally when the diff touches the executor footprint — #254; the cloud gate re-runs the full corpus regardless) ..."
    # Capped (tap#1092): `-n auto` sizes workers by CPU count and ignores that several stacks share
    # this machine. 3 workers keep the lane useful without starving the other sessions; export
    # TAP_TEST_JOBS to override (scripts/test reads it host-side).
    TAP_TEST_JOBS="${TAP_TEST_JOBS:-3}" scripts/test --fast-relevant || return 1
  fi
  # Boot gates: since 2026-08-10 the cold-boot + lean-boot gates run as REQUIRED
  # CI jobs (product-lines.yml, aggregated into `gate`) — the server owns boot
  # truth, so the local copies are OPTIONAL fast feedback, not authorities. In
  # `full` mode (cloud inactive → local is the sole authority) they still run;
  # in `fast` mode they are skipped unless TAP_PROMOTE_LOCAL_BOOT_GATES=1.
  if [[ "$mode" == "full" || "${TAP_PROMOTE_LOCAL_BOOT_GATES:-0}" == "1" ]]; then
    info "Local pytest GREEN. Cold-boot gate (scripts/gate; skips on a focused stack) ..."
    scripts/gate --skip-if-not-installable || return 1
    info "Cold-boot gate GREEN. Lean-boot independence gate (scripts/gate-lean) ..."
    scripts/gate-lean || return 1
    info "Local gates GREEN (pytest + cold-boot + lean-boot)."
  else
    info "Local pytest GREEN. Boot gates are CI-owned (cold-boot + lean-boot jobs, REQUIRED via gate); TAP_PROMOTE_LOCAL_BOOT_GATES=1 also runs them here."
  fi
  return 0
}

# ---------------------------------------------------------------------------
# The contributor road (tap#2118): for an account WITHOUT push access to this repository. It pushes the session
# branch to the caller's own fork and opens the PR from that fork. It never pushes to this repository, never arms
# auto-merge, never polls to merge, and never takes the bootstrap direct push (the admin-bypass path). Its local
# lane is advisory: a red there is recorded in the PR body and does not stop the PR. --skip-local skips it.
# ---------------------------------------------------------------------------
contributor_road() {
  bold "Contributor road: $BRANCH → your fork → PR against main (no push access to this repository)"
  command -v gh >/dev/null 2>&1 || fail "The contributor road requires gh."
  # Never a direct push. Without the gate workflow on main there is no PR road to take, and the bootstrap
  # path rides the admin bypass, which a contributor does not have.
  git cat-file -e "origin/main:.github/workflows/$CI_WORKFLOW" 2>/dev/null \
    || fail "Gate workflow ($CI_WORKFLOW) is not on origin/main yet. The contributor road never pushes directly; re-run once it lands."
  # The host-side checks run before anything is pushed.
  # The same two checks as the maintainer road (Q318a): the issue-link trailer is required on this road too.
  run_cheap_gates || fail "Cheap gates RED (DCO sign-off / issue-link trailer). The refusal above names the line to add. Fix the commits and re-run; nothing was pushed."

  UPSTREAM="$(origin_slug)" || fail "Could not read the repository from origin (a GitHub remote is required)."
  LOGIN="$(gh api user -q .login 2>/dev/null)" || fail "gh could not resolve your login (auth?)."
  FORK="$LOGIN/${UPSTREAM#*/}"
  if ! gh repo view "$FORK" >/dev/null 2>&1; then
    info "Creating your fork $FORK ..."
    # `gh repo fork` refuses `--remote` when a repository argument is provided (`--remote` is only
    # honored in the no-argument form). `--clone=false` is the right flag to skip the local-clone
    # prompt here; keep that one. Stderr is NOT silenced: a real-gh refusal (auth scope, org policy,
    # name collision) is the only signal the caller has when the fork does not materialise (tap#2124).
    FORK_CREATE_ERR="$(gh repo fork "$UPSTREAM" --clone=false 2>&1 >/dev/null)" \
      || fail "Could not create your fork $FORK: ${FORK_CREATE_ERR:-gh exited non-zero with no stderr}."
  fi
  # The fork must be a fork of THIS repository before anything is pushed to it: a same-named repository of the
  # caller's that is not a fork of it is refused, not used (tap#2120 round 1).
  # `gh repo view --json parent` returns `{"id":..., "name":..., "owner":{"login":...}}` — there is
  # no `nameWithOwner` field at `.parent`, so `.parent.nameWithOwner // ""` always yielded the empty
  # string and this check always failed on a real fork. Compose the slug from the fields that DO
  # exist (tap#2124). The `if .parent then ... else ""` guard handles a non-fork (no parent).
  FORK_INFO="$(gh repo view "$FORK" --json isFork,parent \
    -q '(.isFork | tostring) + " " + (if .parent then (.parent.owner.login + "/" + .parent.name) else "" end)' \
    2>/dev/null)" \
    || fail "gh could not read $FORK. Nothing was pushed."
  [[ "$FORK_INFO" == "true $UPSTREAM" ]] \
    || fail "$FORK exists but is not a fork of $UPSTREAM ($FORK_INFO). Nothing was pushed. Rename or remove that repository, then re-run."
  FORK_URL="https://github.com/$FORK.git"

  # A plain push, never a force, straight to the verified URL (no named remote, so no pushurl can redirect it): a rerun
  # that is not a fast-forward is refused, and nothing on the fork is overwritten. The recovery line quotes the new name
  # (git allows $ and ; in branch names), so a pasted line cannot run anything it did not name.
  info "Pushing $BRANCH to your fork ($FORK) ..."
  PUSH_OUT="$(git push --no-follow-tags "$FORK_URL" "$BRANCH:$BRANCH" 2>&1)" || {
    printf '%s\n' "$PUSH_OUT" >&2
    RECOVER_NAME="$BRANCH-$(git rev-parse --short HEAD)"
    printf -v RECOVER_QUOTED '%q' "$RECOVER_NAME"
    fail "The push of $BRANCH to $FORK was refused (not a fast-forward, or the branch already differs there). Nothing was overwritten. To recover in one step, push this commit under a new branch name and run the promote from it: git branch -m $RECOVER_QUOTED && scripts/promote-to-main.sh"
  }

  # The derived body, with the fork marker, published now and again once the advisory lane has reported.
  publish_fork_body() {
    local tmp
    tmp="$(mktemp "${TMPDIR:-/tmp}/promote-fork-body.XXXXXX")" || fail "mktemp failed."
    PROMOTE_ROAD=contributor PROMOTE_LOCAL_LANE="$1" scripts/py scripts/promote-pr-body origin/main > "$tmp" \
      || { rm -f "$tmp"; fail "PR body derivation failed — fix scripts/promote-pr-body."; }
    gh pr edit "$PR_NUM" --repo "$UPSTREAM" --body-file "$tmp" >/dev/null \
      || { rm -f "$tmp"; fail "PR body publication failed. Re-run to retry."; }
    rm -f "$tmp"
  }

  # Our own fork's PR for this branch, never another fork's branch of the same name (the tap#934 rule, per owner).
  # The pulls API filters on the exact head (<owner>:<branch>), so the answer is never cut off by gh pr list's
  # default 30 results, which public forks sharing a branch name can push our own PR beyond (tap#2121). --paginate
  # follows every page, so there is no cap to choose.
  fork_pr_number() {
    # The head is a query field, so gh encodes it: a branch with a character that is legal in git (+, #, %) is
    # matched exactly, not decoded into another branch's name. The query already selects the caller's own fork.
    # The whole output is captured before the first line is taken: a pipe into head would close early under
    # pipefail, and gh would fail on SIGPIPE only when there are many pages.
    local nums
    nums="$(gh api --paginate -X GET "repos/$UPSTREAM/pulls" -f state=open -f base=main -f head="$LOGIN:$BRANCH" \
      -q '.[].number' 2>/dev/null)" || nums=""
    printf '%s\n' "${nums%%$'\n'*}"
  }
  PR_NUM="$(fork_pr_number)"
  if [[ -z "$PR_NUM" || "$PR_NUM" == "null" ]]; then
    # The title rule matches the maintainer road: the oldest subject, the commit count, and the attribution.
    _n="$(git log --no-merges --oneline "origin/main..$BRANCH" | wc -l | tr -d ' ')"
    # Q317b: the contributor's branch can have any name and the title is the contributor's, with no [via] suffix.
    _via=""
    if [[ -n "${PROMOTE_TITLE:-}" ]]; then
      PR_TITLE="$PROMOTE_TITLE"
      [[ -z "$_via" || "$PR_TITLE" == *"[via "* ]] || PR_TITLE="$PR_TITLE $_via"
    elif [[ "$_n" -eq 1 ]]; then
      PR_TITLE="$(git log --no-merges --format=%s -1 "origin/main..$BRANCH")${_via:+ $_via}"
    else
      _head_subject="$(git log --no-merges --format=%s "origin/main..$BRANCH" | tail -1)"
      PR_TITLE="$_head_subject (+$((_n - 1)) more)${_via:+ $_via}"
    fi
    TIP="$(git rev-parse --short HEAD)"
    gh pr create --repo "$UPSTREAM" --head "$LOGIN:$BRANCH" --base main \
      --title "$PR_TITLE" \
      --body "<!-- tap:opened-by=promote-to-main/fork -->
Contributor promote via scripts/promote-to-main.sh (fork road). Tip: $TIP. The body is derived on each run." >/dev/null 2>&1 || true
    PR_NUM="$(fork_pr_number)"
    [[ -n "$PR_NUM" && "$PR_NUM" != "null" ]] || fail "Could not create the PR from $FORK. Check gh and the fork, then re-run."
    info "Opened PR #$PR_NUM from $FORK."
  fi

  publish_fork_body "pending (the advisory local lane runs next)"

  # The local lane, advisory: recorded in the body, never gating. A stack is usually absent on this road.
  if [[ "$SKIP_LOCAL" -eq 1 ]]; then
    LANE="skipped (--skip-local)"
  elif run_local_gates fast skip-cheap; then
    LANE="green"
  else
    LANE="red or not runnable here (advisory; the run output above says which)"
    warn "Local lane is advisory on this road: not gating the PR. Recorded in the PR body."
  fi

  publish_fork_body "$LANE"

  # Nothing is armed. Checks on a fork PR wait for a maintainer's approve-and-run, then a maintainer merges.
  bold "AI-review triage for PR #$PR_NUM"
  if scripts/pr-review-triage "$PR_NUM" --wait; then
    info "AI review arrived: read the findings printed above, and the review summaries."
  else
    warn "No AI review arrived within the wait window. Triage later: scripts/pr-review-triage $PR_NUM"
  fi
  info "PR #$PR_NUM is open from $FORK: $(gh pr view "$PR_NUM" --repo "$UPSTREAM" --json url -q .url 2>/dev/null || echo "see gh pr view $PR_NUM")"
  info "Auto-merge is not armed on this road. Checks wait for a maintainer's approve-and-run; a maintainer approves and merges."
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  info "[dry-run] road: $ROAD (from your GitHub permission; no write)"
  if [[ "$ROAD" == "contributor" ]]; then
    info "[dry-run] would: push $BRANCH to your fork, open the PR from it, publish the derived body, run the advisory local lane and the review triage; nothing is pushed to this repository and no auto-merge is armed"
  else
    info "[dry-run] would: push $BRANCH, open/update the promote PR, run the local fast lane in the shadow of the server checks (product-lines: core_ci lane + cold-boot + lean-boot + api-fuzz), then arm auto-merge and wait for the server to land it. Bootstrap/skip-hatch would run the FULL local lane and direct-push (admin bypass, loud)."
  fi
else
  if [[ "$SKIP_LOCAL" -eq 1 && "$ROAD" != "contributor" ]]; then
    fail "--skip-local is for the contributor road only. This account has push access, so the local lane gates the maintainer road as before."
  fi
  if [[ "$ROAD" == "contributor" ]]; then
    contributor_road
    exit 0
  fi

  # --- Decide the disposition: PR flow (default) vs direct (bootstrap/skip). ---
  CLOUD_ACTIVE=0
  if ! git cat-file -e "origin/main:.github/workflows/$CI_WORKFLOW" 2>/dev/null; then
    warn "Gate workflow ($CI_WORKFLOW) not yet on origin/main — bootstrap promote: local FULL lane + direct push."
  elif [[ "${TAP_PROMOTE_SKIP_CI_GATE:-0}" == "1" ]]; then
    warn "TAP_PROMOTE_SKIP_CI_GATE=1 — local FULL lane + direct push (admin bypass, loud). Only when the full set is known green another way."
  else
    command -v gh >/dev/null 2>&1 || fail "PR promote requires gh. Install+auth gh, or set TAP_PROMOTE_SKIP_CI_GATE=1 if the full set is validated another way."
    gh repo view --json nameWithOwner -q .nameWithOwner >/dev/null 2>&1 || fail "gh could not resolve the repo (auth?)."
    CLOUD_ACTIVE=1
  fi

  if [[ "$CLOUD_ACTIVE" -eq 0 ]]; then
    # --- Direct path (bootstrap / skip-hatch): local FULL lane is sole authority. ---
    bold "Development-validation gate on the merged tree (local FULL lane — server gate inactive/skipped)"
    run_local_gates full || fail "Local validation RED — aborting promote. origin/main is NOT advanced (req-dev-validation-promote-hook-2). Fix and re-run."
    bold "Direct atomic push: origin/main and origin/$BRANCH (bypass path)"
    PUSH_OUT="$(git push --atomic origin "$BRANCH:main" "$BRANCH:$BRANCH" 2>&1)" \
      || { printf '%s\n' "$PUSH_OUT"; fail "Atomic push failed."; }
    printf '%s\n' "$PUSH_OUT"
    if grep -q "Bypassed rule violations" <<<"$PUSH_OUT"; then
      warn "ADMIN BYPASS carried this direct push (expected on the bootstrap/skip path — req-cicd-branch-protection)."
    fi
  else
    # --- PR flow: the server's required checks (incl. CI boot gates) decide. ---
    bold "PR promote: $BRANCH → PR → server gate → auto-merge"

    # Our promote PR, never a fork's (tap#934). `gh pr list --head <branch>` matches a PR
    # from ANY fork whose branch has the same name, and this repository is public, so a
    # stranger can open one. Taking `.[0]` of that list could hand our derived body and
    # an armed auto-merge to their PR. Same-repository heads only.
    promote_pr_number() {
      gh pr list --head "$BRANCH" --base main --state open --json number,isCrossRepository \
        -q '[.[] | select(.isCrossRepository == false)][0].number' 2>/dev/null || true
    }

    # Re-promote safety FIRST: auto-merge arming persists across new pushes, so a
    # stale arm from an earlier attempt would let the server merge fresh commits
    # on cloud-green BEFORE our local gates run. Disarm before pushing anything.
    PR_NUM="$(promote_pr_number)"
    if [[ -n "$PR_NUM" && "$PR_NUM" != "null" ]]; then
      gh pr merge --disable-auto "$PR_NUM" >/dev/null 2>&1 || true
      info "Existing promote PR #$PR_NUM — auto-merge disarmed until this run's local gates pass."
    fi

    info "Pushing $BRANCH (server checks start now; local gates run in their shadow) ..."
    # Capture the push's output (the pre-push hooks run here) and show it on failure. It used
    # to go to /dev/null, so a refused push left no clue why (ci-speed, 2026-12-06, tap#1713).
    # Same idiom as the direct path's atomic push above. Success stays quiet, as before.
    PUSH_OUT="$(git push --force-with-lease origin "$BRANCH:$BRANCH" 2>&1)" \
      || { printf '%s\n' "$PUSH_OUT" >&2; fail "Could not push $BRANCH (push and pre-push hook output above)."; }
    # The exact commit this run gates (tap#934). `--match-head-commit` makes GitHub refuse
    # to ARM auto-merge, or to merge in the poll fallback, if the head is no longer this
    # commit. It is checked at arm time only: once armed, auto-merge can still land a later
    # push by someone with write access. That is a write-access question, and it is why a
    # re-promote disarms first (above).
    PUSHED_SHA="$(git rev-parse HEAD)"

    if [[ -z "$PR_NUM" || "$PR_NUM" == "null" ]]; then
      TIP="$(git rev-parse --short HEAD)"

      # TITLE, the half scripts/promote-pr-body does not cover: the body is derived
      # from the diff, but the title is what a reviewer sees in a list of six PRs and
      # what survives in `git log --oneline` forever. "promote: <session> → main"
      # names the mechanism, not the change (CONTRIBUTING.md § Pull Requests). Derive
      # it where the branch says one thing; say so loudly where it does not.
      # bash 3.2 on macOS — no mapfile/readarray.
      # Session attribution is MANDATORY in every PR title (spec-dev-multisession.md
      # § Session attribution, req-dev-multisession-push-workflow): multi-session
      # traffic on origin/main must stay attributable at a glance. The native promote
      # form carries it; a derived subject does not, so the derived cases append the
      # `[via <session>]` suffix — from scripts/pr-via, DERIVED never hand-typed.
      _n="$(git log --no-merges --oneline "origin/main..$BRANCH" | wc -l | tr -d ' ')"
      _via="$(scripts/pr-via 2>/dev/null || printf '[via %s]' "$SESSION")"
      if [[ -n "${PROMOTE_TITLE:-}" ]]; then
        PR_TITLE="$PROMOTE_TITLE"
        [[ "$PR_TITLE" == *"[via "* ]] || PR_TITLE="$PR_TITLE $_via"
      elif [[ "$_n" -eq 1 ]]; then
        PR_TITLE="$(git log --no-merges --format=%s -1 "origin/main..$BRANCH") $_via"
      else
        # Multi-commit: derive from the OLDEST non-merge subject — a session's first
        # commit is almost always its headline work; the newest is usually cleanup.
        # Deterministic by construction: a placeholder-plus-warning was a remember-to-
        # act step, and it shipped a "RETITLE ME" to reviewers the one time the warn
        # scrolled past (PR #253). PROMOTE_TITLE remains the explicit override.
        _head_subject="$(git log --no-merges --format=%s "origin/main..$BRANCH" | tail -1)"
        PR_TITLE="$_head_subject (+$((_n - 1)) more) $_via"
        info "Promote PR title derived from the first commit; override with PROMOTE_TITLE=... if it misleads."
      fi

      gh pr create --head "$BRANCH" --base main \
        --title "$PR_TITLE" \
        --body "<!-- tap:opened-by=promote-to-main -->
Session promote via scripts/promote-to-main.sh (PR flow). Tip: $TIP. Local fast lane runs promote-side; the required 'gate' check (core_ci lane + cold-boot + lean-boot CI jobs) decides the landing. Merge is armed after the cheap checks; the local lane is advisory and disarms it on red." \
        >/dev/null 2>&1 || true
      PR_NUM="$(promote_pr_number)"
      [[ -n "$PR_NUM" && "$PR_NUM" != "null" ]] || fail "Could not create/locate the promote PR for $BRANCH."
      info "Opened promote PR #$PR_NUM."
    fi

    # Derived PR body, regenerated EVERY run — a promote whose body says nothing
    # about its contents defeats every reviewer reading it (the cover-story
    # finding human + AI seats made independently across #103/#108/#111/#115).
    # scripts/promote-pr-body supersedes the inline commit-subjects block that
    # landed via #117 (subjects + sensitivity buckets + RIDs + full narrative;
    # --body-file retires the backtick-substitution hazard). FAIL-CLOSED (the
    # AI-review call on #120): the approver reads the body, so a stale body is
    # a misinformed approval — and a gh outage here dooms the arm/poll below
    # anyway; re-running is cheap. mktemp + trap: no predictable /tmp path.
    PROMOTE_BODY_TMP="$(mktemp "${TMPDIR:-/tmp}/promote-body.XXXXXX")" || fail "mktemp failed."
    trap 'rm -f "$PROMOTE_BODY_TMP"' EXIT
    scripts/py scripts/promote-pr-body origin/main > "$PROMOTE_BODY_TMP" \
      || fail "PR body derivation failed — fix scripts/promote-pr-body (an undeclared promote is the failure class this exists to kill)."
    gh pr edit "$PR_NUM" --body-file "$PROMOTE_BODY_TMP" >/dev/null \
      || fail "PR body publication failed — not proceeding against a stale declaration. Re-run to retry."

    # Arming order (tap#1092). The local lane (about 14 minutes at 3 workers) outlasts the server `gate`,
    # so arming only after it turned a green PR into a late one for no gain: the server's `gate` runs
    # the same core walk and is the authority (req-dev-validation-suite-tiers-4), and a human approval
    # still stands between a green PR and main. So the default arms right after the cheap host-side
    # checks and runs the lane as an ADVISORY check that DISARMS on red. TAP_PROMOTE_ARM_AFTER_LOCAL=1
    # restores the old order (arm only after local green).
    arm_auto_merge() {
      if ! gh pr merge "$PR_NUM" --auto --merge --match-head-commit "$PUSHED_SHA" >/dev/null 2>&1; then
        warn "Could not arm auto-merge (setting/API hiccup) — falling back to poll-and-merge."
      fi
    }
    if [[ "${TAP_PROMOTE_ARM_AFTER_LOCAL:-0}" == "1" ]]; then
      if ! run_local_gates fast; then
        warn "Local gates RED — auto-merge stays DISARMED; PR #$PR_NUM remains open (server checks continue, nothing can land)."
        fail "Local gates RED — aborting promote. origin/main is NOT advanced. Fix and re-run (same PR updates)."
      fi
      # FINALIZE: local green → arm. Both authorities must now be green to land.
      info "Local gates GREEN — arming auto-merge (merge commit) on PR #$PR_NUM ..."
      arm_auto_merge
    else
      run_cheap_gates || fail "Cheap gates RED (DCO / issue link) — auto-merge stays DISARMED; PR #$PR_NUM remains open. Fix and re-run (same PR updates)."
      info "Cheap gates GREEN — arming auto-merge (merge commit) on PR #$PR_NUM now; the local lane below is advisory and DISARMS on red."
      # Installed BEFORE the arm so no interval leaves it armed unprotected. An interrupted promote must not leave the merge armed behind an unfinished lane (kill -9 cannot be trapped).
      trap 'gh pr merge --disable-auto "$PR_NUM" >/dev/null 2>&1 || true; warn "Promote interrupted — auto-merge DISARMED on PR #$PR_NUM."; exit 130' INT TERM HUP
      arm_auto_merge
      if ! run_local_gates fast skip-cheap; then
        trap - INT TERM HUP
        gh pr merge --disable-auto "$PR_NUM" >/dev/null 2>&1 || true
        warn "Local gates RED — auto-merge DISARMED (it may already have landed if the server gate finished first: check gh pr view $PR_NUM)."
        fail "Local gates RED — aborting promote. Fix and re-run (same PR updates)."
      fi
      trap - INT TERM HUP
      info "Local gates GREEN (advisory lane agrees with the armed merge)."
    fi

    # ---- AI-review triage, wired into the workflow that creates its window ----
    # The org ruleset reviews every PR ~1-3 min after open; this promote then waits
    # ~10 min for the gate. scripts/pr-review-triage was built for exactly that window
    # (see its header) but was invoked only by convention — prose in CLAUDE.md — so it
    # ran when the operator remembered and silently did not when they didn't. PR #181
    # is the worked example: a CODEOWNERS entry naming an account without write access
    # shipped as inert, and the reviewer had said so. A step that only happens when
    # remembered is not a step. Running it HERE makes seeing the feedback a property of
    # promoting rather than of memory.
    #
    # Never fatal: the gates decide whether the change LANDS; this decides whether
    # anyone has READ the commentary. A reviewer outage must not red a green promote.
    # Findings are re-stated at the end of the run (see TRIAGE_STATUS below) because
    # the wait loop's output buries anything printed here — the tail is what gets read.
    # mktemp + trap matching the PROMOTE_BODY_TMP idiom 30 lines above — same file,
    # same convention. The trap names BOTH temp files rather than adding a second EXIT
    # trap, because a second `trap ... EXIT` REPLACES the first and would silently leak
    # the PR body file; `${x:-}` keeps it safe wherever only one is set.
    bold "AI-review triage for PR #$PR_NUM"
    TRIAGE_OUT="$(mktemp "${TMPDIR:-/tmp}/promote-triage.XXXXXX")" || fail "mktemp failed."
    trap 'rm -f "${PROMOTE_BODY_TMP:-}" "${TRIAGE_OUT:-}"' EXIT
    # `tee`, not a plain redirect: the --wait poll can sit silent for up to 3 minutes,
    # and a promote that looks hung is a promote someone ^Cs. pipefail (set at the top)
    # keeps the pipeline's status the triage script's, not tee's.
    if scripts/pr-review-triage "$PR_NUM" --wait 2>&1 | tee "$TRIAGE_OUT"; then
      # Count inline findings only. Deliberately NOT a clean/dirty verdict: Copilot
      # hides suppressed findings inside the review SUMMARY, so a zero here is not
      # "nothing to read" — claiming otherwise would rebuild the false confidence
      # this block exists to prevent.
      TRIAGE_INLINE="$(grep -cE '^── ' "$TRIAGE_OUT" || true)"
      TRIAGE_STATUS="reviewed"
    else
      warn "No AI review arrived within the wait window (reviewer slow or offline)."
      TRIAGE_INLINE="0"
      TRIAGE_STATUS="absent"
    fi
    rm -f "$TRIAGE_OUT"

    info "Waiting for the server to land PR #$PR_NUM (required checks: gate = core_ci lane + cold-boot + lean-boot + api-fuzz) ..."
    MERGED=0
    _pr_errs=0
    for _i in $(seq 1 240); do          # 240 * 15s = 60 min ceiling
      _line="$(gh pr view "$PR_NUM" --json state,mergeStateStatus -q '.state + "|" + .mergeStateStatus' 2>/dev/null || true)"
      if [[ -z "$_line" ]]; then
        _pr_errs=$((_pr_errs + 1))
        [[ "$_pr_errs" -ge 20 ]] && fail "Lost contact with GitHub polling PR #$PR_NUM. Auto-merge stays armed — it lands server-side when checks pass. Inspect: gh pr view $PR_NUM"
        sleep 15; continue
      fi
      _pr_errs=0
      case "${_line%%|*}" in
        MERGED) MERGED=1; break ;;
        CLOSED) fail "PR #$PR_NUM was closed without merging — aborting. Inspect: gh pr view $PR_NUM" ;;
      esac
      # Try the fallback merge whenever the server reports CLEAN (auto-merge normally beats us to it).
      if [[ "${_line##*|}" == "CLEAN" ]]; then
        gh pr merge "$PR_NUM" --merge --match-head-commit "$PUSHED_SHA" >/dev/null 2>&1 || true
      fi
      [[ $((_i % 8)) -eq 0 ]] && info "  still waiting (state=${_line%%|*}, checks=${_line##*|}) ..."
      sleep 15
    done
    if [[ "$MERGED" -ne 1 ]]; then
      fail "PR #$PR_NUM did not merge within 60 min. Auto-merge is ARMED — it lands server-side when checks pass; origin/main advances then. Inspect: gh pr checks $PR_NUM"
    fi
    info "PR #$PR_NUM MERGED — origin/main advanced by the server on green checks."
    git fetch origin main >/dev/null 2>&1 || true
  fi
fi

# ---------------------------------------------------------------------------
# Step 4: sync the primary worktree (req-dev-multisession-push-workflow-4).
# Load-bearing for spawn-session.sh: the next spawn branches from local main.
# ---------------------------------------------------------------------------
bold "Syncing primary worktree"
MAIN_WORKTREE="$HOME/tap-sessions/main"
if [[ -d "$MAIN_WORKTREE/.git" || -f "$MAIN_WORKTREE/.git" ]]; then
  # Same guard as spawn Step 1.5 (tap#2106): on a detached HEAD or another branch
  # the pull moves only HEAD and refs/heads/main stays behind while this step
  # reports success. Refuse, and afterwards prove the ref matches origin/main.
  # Full ref, not --short, which can print `heads/main` beside a tag named main.
  _main_ref="$(git -C "$MAIN_WORKTREE" symbolic-ref -q HEAD || true)"
  if [[ "$_main_ref" != "refs/heads/main" ]]; then
    _main_state="on a detached HEAD"
    [[ -n "$_main_ref" ]] && _main_state="on branch '${_main_ref#refs/heads/}'"
    fail "Origin/main has the promoted work, but the main worktree at $MAIN_WORKTREE is $_main_state, so the local main ref was NOT synced and the next spawn would branch from stale code.
    Fix: git -C $MAIN_WORKTREE checkout main && git -C $MAIN_WORKTREE pull --ff-only origin main"
  fi
  dry git -C "$MAIN_WORKTREE" pull --ff-only origin main
  if [[ "$DRY_RUN" -eq 0 && "$(git -C "$MAIN_WORKTREE" rev-parse refs/heads/main)" != "$(git -C "$MAIN_WORKTREE" rev-parse refs/remotes/origin/main)" ]]; then
    fail "Local main does not match origin/main after the sync pull. Resolve manually in $MAIN_WORKTREE before the next spawn."
  fi
else
  warn "Main worktree at $MAIN_WORKTREE not found; skipped."
  warn "If this is a non-standard checkout, advance local main manually before the next spawn."
fi

info "Promoted '$SESSION' to origin/main."

# The triage obligation, re-stated where it actually gets read: this line is the LAST
# thing a long promote prints, so a tail-reader cannot walk past it (the failure this
# whole block exists to fix). Never a verdict — always an obligation.
case "${TRIAGE_STATUS:-}" in
  reviewed)
    info "AI review: ${TRIAGE_INLINE:-0} inline finding(s) printed above, plus review SUMMARIES (Copilot hides suppressed findings there). Read both before calling this done; fix-worthy findings ride a follow-up PR onto this branch."
    ;;
  absent)
    warn "AI review: none had arrived when this run checked. Triage before calling this done: scripts/pr-review-triage ${PR_NUM:-<pr>}"
    ;;
esac
