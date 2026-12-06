#!/usr/bin/env bash
# scripts/release-plugin.sh — release ONE evicted plugin in one command.
#
# Implements req-dev-workspace-release (specs/spec-dev-plugin-workspace.md): the
# plugin-repo analogue of promote-to-main.sh (which is monorepo-only). Closes the
# hand-typed-release drift gap (plugin-release-gap-no-promote-equivalent) where an
# evicted plugin's release was a hand-typed push + tag + boot-rev bump that silently
# drifted if the tag step was skipped.
#
# Given a plugin checked out editable in a workspace (spawn --dev-plugins), it:
#   1. Pre-release guard — refuse to release red (req-dev-workspace-release-2):
#      a. conformance: `validate_plugin --strict` (the same gate the reusable CI runs);
#      b. the plugin's own tests: `pytest --pyargs tap_plugin.<slug>` (needs the harness up).
#   2. PR-based landing + immutable tag (req-dev-workspace-release-4/-5): push the plugin
#      repo's commits to a release/<tag> branch, open a PR to the default branch, merge it
#      with a MERGE COMMIT (so the released commit is an ancestor of the default branch),
#      then create the immutable `v<version>` tag. Never direct-pushes the DEFAULT branch
#      (the release-branch push is the PR's source, not a landing); the tag push targets
#      refs/tags only, which branch rulesets do not gate. Refuses if the tag already exists.
#
# WHAT THIS DELIBERATELY DOES NOT DO (tap#421): it does not advance any boot profile's
# pin. A release makes version numbers line up — that is the whole job. What a stack
# BOOTS is a separate decision, and it belongs to whoever owns that stack.
#
# It used to sweep `boot/` and rewrite every pin for the released slug. Three things were
# wrong with that. It reached ACROSS repositories (this script runs in the harness, tags a
# plugin in another repo, then edited the harness's profiles). It left those edits
# UNCOMMITTED, so releasing a plugin dirtied a working tree shared with other sessions.
# And `--boot-dir` was a free-form path, so it could be aimed at another plugin's
# in-package record — a crossing already ruled against in the samsite migration
# (spec-tap-boot-bootstrap.md: "a substrate release does not auto-bump the in-package
# record; the bump lands at the samsite plugin's own next release").
#
# No ecosystem does it this way. npm/semantic-release, cargo-release and Go all stop at
# their own package; consumer updates are PROPOSED by Renovate/Dependabot as a pull
# request in the consumer's repo, reviewed by its owners. The one exception is monorepo
# tooling (changesets, Lerna, Nx), which bumps internal dependents because it is one repo,
# one atomic PR, one review — not our case.
#
# Adopting a release is still one command, it is just yours to run on purpose:
#   python3 -m tap.plugin_release --slug <slug> --version v<version> --boot-dir boot
#
# <version> is MAJOR.MINOR.PATCH, with or without a leading `v` (`0.2.0` and `v0.2.0` are the same
# release). Only the git TAG carries the `v` (`v0.2.0`); the manifest's plugin_version is always written as
# the bare number (`0.2.0`), whichever form you typed.
#
# Usage:
#   scripts/release-plugin.sh <slug> <version>
#   scripts/release-plugin.sh <slug> <version> --dry-run       # report; no push/tag/write
#   scripts/release-plugin.sh <slug> <version> --repo-dir DIR  # plugin checkout (default: _dev-plugins/<slug>)
#   scripts/release-plugin.sh <slug> <version> --skip-tests    # conformance only (e.g. tests already green in CI)
#
set -euo pipefail

bold() { printf "\n\033[1m==> %s\033[0m\n" "$1"; }
info() { printf "    %s\n" "$1"; }
warn() { printf "\033[33m    %s\033[0m\n" "$1"; }
fail() { printf "\033[31m    ERROR: %s\033[0m\n" "$1" >&2; exit 1; }

SLUG=""
VERSION=""
REPO_DIR=""
DRY_RUN=0
SKIP_TESTS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -n|--dry-run) DRY_RUN=1; shift ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    --repo-dir)   REPO_DIR="${2:?--repo-dir needs a path}"; shift 2 ;;
    --repo-dir=*) REPO_DIR="${1#*=}"; shift ;;
    -h|--help)
      sed -n '/^# Usage:/,/^# *$/p' "$0" | sed 's/^# //; s/^#//'
      exit 0
      ;;
    -*) fail "Unknown flag: $1" ;;
    *)
      if [[ -z "$SLUG" ]]; then SLUG="$1"
      elif [[ -z "$VERSION" ]]; then VERSION="$1"
      else fail "Unexpected arg: $1"; fi
      shift
      ;;
  esac
done

[[ -n "$SLUG" ]]    || fail "Missing <slug>. Usage: release-plugin.sh <slug> <version>"
[[ -n "$VERSION" ]] || fail "Missing <version>. Usage: release-plugin.sh <slug> <version>"

# Mirror real side-effecting ops vs a "would: ..." line under --dry-run.
dry() {
  if [[ "$DRY_RUN" -eq 1 ]]; then info "[dry-run] would: $*"; else "$@"; fi
}

REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || fail "Not inside a git worktree."
cd "$REPO"

# Normalize + validate the version to its canonical vX.Y.Z tag before doing anything.
TAG="$("$REPO/scripts/py" - "$VERSION" <<'PY'
import sys
from tap.plugin_release import normalize_tag, PluginReleaseError
try:
    print(normalize_tag(sys.argv[1]))
except PluginReleaseError as exc:
    print(f"error: {exc}", file=sys.stderr); sys.exit(1)
PY
)" || fail "Invalid version '$VERSION' (expected MAJOR.MINOR.PATCH, with or without a leading v)."
# Only the TAG carries the `v`; every version FIELD (the manifest's plugin_version) is the bare
# number. Derived from the normalized tag, never from the argument as typed: `v0.1.0` and `0.1.0`
# must write the same manifest line (the first release of rampart_20x_playground wrote the typed
# `v0.1.0` into plugin_version).
BARE="${TAG#v}"

[[ -n "$REPO_DIR" ]] || REPO_DIR="_dev-plugins/$SLUG"
# -e, not -d: a git WORKTREE has a .git FILE, and worktree checkouts are legitimate
# release sources (aws_core v0.4.0 / samsite v0.2.0 were released by hand because -d
# refused them).
[[ -e "$REPO_DIR/.git" ]] || fail "Plugin checkout not found at '$REPO_DIR' (a git repo). \
Check it out editable first: spawn --dev-plugins $SLUG, or pass --repo-dir."

# The plugin checkout must live under the harness worktree, so the running `web` container sees
# it at /app/<rel> (the worktree is bind-mounted to /app — that is exactly where a --dev-plugins
# editable install already resolves from). Conformance + tests run IN the container, against the
# plugin's real install environment, not a venv-free host guess.
REPO_DIR_ABS="$(cd "$REPO_DIR" && pwd)"
case "$REPO_DIR_ABS/" in
  "$REPO"/*) REL_REPO_DIR="${REPO_DIR_ABS#"$REPO"/}" ;;
  *) fail "Plugin checkout '$REPO_DIR' is outside the harness worktree ($REPO). \
The workspace expects it under _dev-plugins/<slug> so the container can see it." ;;
esac
CONTAINER_DIR="/app/$REL_REPO_DIR"

bold "Releasing $SLUG $TAG  (repo: $REL_REPO_DIR)"
[[ "$DRY_RUN" -eq 1 ]] && warn "DRY RUN — no manifest write, commit, push, or tag will happen."

# ---------------------------------------------------------------------------
# Freshness against origin — ONE derivation, called TWICE (tap#394, Grok seat on
# PR# 395 - tap).
#
# Both facts rot: another release can publish $TAG, and another merge can move
# the default branch, while this run sits in a ten-minute test suite. So Step 0a
# asks them to fail a doomed release in a second, and Step 2 asks them AGAIN
# immediately before land+tag, when the answer is the one that gets acted on.
# Cheap-first and re-verify-last are not interchangeable — the gate window IS the
# race. Skipping the second call is what re-opens the AHEAD==0 hole PR #108
# closed: a branch that fell behind during the gates has AHEAD==0 too, and the
# script would skip the PR and tag a commit that is no longer the tip.
# ---------------------------------------------------------------------------
assert_fresh_against_origin() {
  local when="$1"
  git -C "$REPO_DIR" fetch origin --quiet \
    || fail "Could not fetch origin ($when) — refusing to release against an unverifiable remote."
  if git -C "$REPO_DIR" ls-remote --exit-code --tags origin "$TAG" >/dev/null 2>&1; then
    fail "Tag $TAG already exists on origin ($when). A release is immutable — bump the version."
  fi
  local behind
  behind="$(git -C "$REPO_DIR" rev-list --count "HEAD..origin/$CURRENT_BRANCH")"
  [[ "$behind" -eq 0 ]] \
    || fail "Local $CURRENT_BRANCH is $behind commit(s) behind origin/$CURRENT_BRANCH ($when) — sync first (git pull --ff-only). Refusing to release stale state."
}

# ---------------------------------------------------------------------------
# Step 0a: release preconditions (req-dev-workspace-release-5).
#
# Every cheap, non-mutating refusal runs FIRST — before the gates, before any
# commit. Two reasons. It fails a doomed release in a second instead of after a
# ten-minute test suite; and, since Step 0b COMMITS, the checks that decide
# whether this checkout may release at all have to be settled before anything
# is written. A bump committed onto a detached HEAD, a stale branch, or a
# version whose tag already exists is a mess someone has to unpick by hand.
# ---------------------------------------------------------------------------
bold "Release preconditions"
if git -C "$REPO_DIR" rev-parse -q --verify "refs/tags/$TAG" >/dev/null 2>&1; then
  fail "Tag $TAG already exists locally in $REPO_DIR. A release is immutable — bump the version."
fi
if ! git -C "$REPO_DIR" diff --quiet || ! git -C "$REPO_DIR" diff --cached --quiet; then
  fail "Plugin checkout $REPO_DIR has uncommitted changes. Commit them before releasing."
fi
CURRENT_BRANCH="$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD)"
[[ "$CURRENT_BRANCH" != "HEAD" ]] || fail "Plugin checkout is on a detached HEAD — check out a branch before releasing."
# gh runs inside the plugin checkout so it resolves the plugin repo, not the harness.
ghp() { (cd "$REPO_DIR" && gh "$@"); }
# Checked here, before anything is committed, pushed or tagged: every road through this script ends
# in `gh release create`, so a missing gh found after the tag push would leave a published tag with no
# Release, which a re-run cannot repair (it refuses an existing tag).
command -v gh >/dev/null 2>&1 \
  || fail "gh CLI is required (the release PR and the GitHub Release are both gh calls). Install it before releasing; nothing was changed."

assert_fresh_against_origin "preconditions"

# Releases target the DEFAULT branch, enforced — otherwise a release run from any
# remotely-existing branch would merge into that branch and publish the
# authoritative tag without the commit ever reaching the default branch
# (PR #108 Codex-seat finding).
DEFAULT_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||')"
if [[ -z "$DEFAULT_BRANCH" ]]; then
  git -C "$REPO_DIR" remote set-head origin --auto >/dev/null 2>&1 || true
  DEFAULT_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||')"
fi
[[ -n "$DEFAULT_BRANCH" ]] || fail "Could not resolve origin's default branch (git remote set-head origin --auto failed)."
[[ "$CURRENT_BRANCH" == "$DEFAULT_BRANCH" ]] \
  || fail "Releases run from the default branch ('$DEFAULT_BRANCH'); checkout is on '$CURRENT_BRANCH'. Merge your work there first."
# ---------------------------------------------------------------------------
# Step 0b: the manifest carries the version (req-dev-workspace-release-6).
#
# `plugin_version` in tap-plugin.toml is the version a consumer can read WITHOUT
# cloning tags — which is the whole point: a plugin may be pulled from a private
# repo on any host, at a pinned rev, in a shallow clone whose tags were never
# fetched. A value only a git tag knows is unreadable there. So the release road
# writes it, in the same operation that creates the tag, and the two cannot
# disagree afterwards.
#
# Before this existed the field was hand-typed and drifted silently: on
# 2026-09-11 github_core declared `plugin_version = "0.1.0"` while shipping
# v0.7.0 — six minor releases stale, and nothing caught it, because validation
# asked only whether the key was PRESENT (tap#394; presence is not correctness).
#
# The WRITE and the COMMIT are deliberately split around the gates:
#
#   Step 0b (here)  rewrite the file, uncommitted
#   Step 1a / 1b    the gates run — against the bumped manifest, because both
#                   read the working tree of the editable checkout
#   Step 1c         commit it, only once both are green
#
# Writing before the gates is what keeps `req-dev-workspace-release-5` ("the tag
# targets the gated commit") true without an exemption — the certified tree and
# the tagged tree are byte-identical. Committing after them is what keeps a red
# gate from leaving a stray release commit on the operator's branch. The EXIT
# trap restores the file if anything in between fails; it restores from a copy
# taken moments earlier, so it can only ever put back what this script itself
# overwrote (never `git checkout --`, which would also discard a bystander's
# work). Step 0a has already proved the tree was clean.
# ---------------------------------------------------------------------------
MANIFEST="$REPO_DIR/tap_plugin/$SLUG/tap-plugin.toml"
[[ -f "$MANIFEST" ]] || fail "No plugin manifest at $MANIFEST — every plugin ships one (req-tap-plugin-manifest-v0)."
grep -qE '^[[:space:]]*plugin_version[[:space:]]*=' "$MANIFEST" \
  || fail "No plugin_version key in $MANIFEST — it is a REQUIRED manifest key, not an optional one."
DECLARED="$(sed -nE 's/^[[:space:]]*plugin_version[[:space:]]*=[[:space:]]*"([^"]+)".*/\1/p' "$MANIFEST" | head -1)"

BUMP_PENDING=0
MANIFEST_BACKUP=""
restore_manifest() {
  [[ -n "$MANIFEST_BACKUP" && -f "$MANIFEST_BACKUP" ]] || return 0
  if [[ "$BUMP_PENDING" -eq 1 ]]; then
    cp "$MANIFEST_BACKUP" "$MANIFEST"
    warn "Release aborted after the manifest was rewritten — restored $MANIFEST to its committed state."
  fi
  rm -f "$MANIFEST_BACKUP"
}
trap restore_manifest EXIT

if [[ "$DECLARED" == "$BARE" ]]; then
  info "Manifest already declares plugin_version = $BARE."
elif [[ "$DRY_RUN" -eq 1 ]]; then
  bold "Manifest: plugin_version $DECLARED -> $BARE"
  info "[dry-run] would: rewrite plugin_version in $MANIFEST, gate it, then commit it"
else
  bold "Manifest: plugin_version $DECLARED -> $BARE"
  MANIFEST_BACKUP="$(mktemp)"
  cp "$MANIFEST" "$MANIFEST_BACKUP"
  # A literal replacement of the whole assignment: no version substring can
  # match part of another key's value.
  "$REPO/scripts/py" - "$MANIFEST" "$BARE" <<'PYBUMP'
import pathlib, re, sys
path, version = pathlib.Path(sys.argv[1]), sys.argv[2]
text = path.read_text()
new, n = re.subn(
    r'(?m)^([ \t]*plugin_version[ \t]*=[ \t]*")[^"]+(")',
    lambda m: f"{m.group(1)}{version}{m.group(2)}",
    text,
    count=1,
)
if n != 1:
    raise SystemExit(f"expected exactly one plugin_version assignment in {path}, rewrote {n}")
path.write_text(new)
PYBUMP
  BUMP_PENDING=1
  info "Rewrote the manifest; the gates below run against it, and it commits only if they pass."
fi

# ---------------------------------------------------------------------------
# Step 1a: conformance gate (req-dev-workspace-release-2). The exact
# `validate_plugin --strict` the reusable per-repo CI runs — here in-container.
# ---------------------------------------------------------------------------
bold "Conformance gate: validate_plugin --strict"
scripts/dc exec -T web uv run python -m tap_plugins.validate_plugin "$CONTAINER_DIR" --strict \
  || fail "Conformance gate failed for $SLUG — refusing to release. Fix the manifest/layout first."
info "conformance: pass"

# ---------------------------------------------------------------------------
# Step 1b: the plugin's own tests (req-dev-workspace-release-2). Runs against the
# live harness (needs the stack up). Skippable when a green CI already vouched.
# ---------------------------------------------------------------------------
if [[ "$SKIP_TESTS" -eq 1 ]]; then
  warn "Skipping the plugin test suite (--skip-tests). Ensure CI is green before you rely on this release."
else
  bold "Plugin tests: pytest --pyargs tap_plugin.$SLUG"
  # `--pyargs` collects the INSTALLED package, which is not necessarily the tree
  # being released: with --repo-dir pointing anywhere other than the editable
  # install, the suite gates a DIFFERENT checkout and reports green for code that
  # is not shipping. That is the same failure class as the exit-5 case below — the
  # gate runs and asserts nothing about the release — and it is the one that looks
  # like success. Prove the two are the same tree before trusting the result, so
  # the release commit can honestly say the suite ran against it (tap#394).
  INSTALLED_ORIGIN="$(scripts/dc exec -T web uv run python -c \
    "import importlib.util as u; s = u.find_spec('tap_plugin.$SLUG'); print(s.origin if s else '', end='')" \
    2>/dev/null | tr -d '\r\n' || true)"
  [[ -n "$INSTALLED_ORIGIN" ]] \
    || fail "tap_plugin.$SLUG is not importable in the harness container, so 'pytest --pyargs' would collect
    nothing from the release tree. Install it editable first (spawn --dev-plugins $SLUG)."
  case "$INSTALLED_ORIGIN" in
    "$CONTAINER_DIR"/*) info "test target: the installed tap_plugin.$SLUG resolves inside $CONTAINER_DIR" ;;
    *) fail "The installed tap_plugin.$SLUG resolves to $INSTALLED_ORIGIN, but this release builds $CONTAINER_DIR.
    'pytest --pyargs' collects the INSTALLED package, so the suite would gate a different checkout
    than the one being tagged — green, and meaningless. Release the editable checkout, or install
    this one (--repo-dir pointed somewhere the harness does not import from)." ;;
  esac
  # Distinguish "the tests failed" from "there were no tests". pytest exits 5 for
  # NO TESTS COLLECTED, which is a DIFFERENT and more dangerous outcome: it means the
  # release gate ran and asserted nothing. Both refuse, but conflating them reports a
  # plugin with a dead/absent suite as an ordinary test failure and sends the release
  # engineer hunting for a broken test that does not exist. This is exactly how two
  # evicted plugins shipped unrunnable suites for two weeks.
  set +e
  scripts/dc exec -T web uv run pytest --pyargs "tap_plugin.$SLUG"
  pytest_rc=$?
  set -e
  case "$pytest_rc" in
    0) info "tests: pass" ;;
    5) fail "Plugin tests for $SLUG collected ZERO tests — refusing to release.
    The suite is absent, unimportable, or not shipped inside the package. Tests must
    live at tap_plugin/$SLUG/tests/ so they ship in the wheel and '--pyargs' finds
    them; a repo-root tests/ directory is NOT collected by this gate. A green release
    on an empty suite is worse than a red one — it certifies nothing while looking
    like it certified something." ;;
    *) fail "Plugin tests failed for $SLUG (pytest exit $pytest_rc) — refusing to release. (Is the harness up? scripts/dc up -d)" ;;
  esac
fi

# ---------------------------------------------------------------------------
# Step 1c: commit the manifest bump (req-dev-workspace-release-6).
#
# Both gates are green and they ran against this exact file, so the commit
# records precisely the tree that was certified. It lands as its own commit and
# rides the same PR + merge-commit path as every other change
# (req-dev-workspace-release-5) — never a direct default-branch push.
# ---------------------------------------------------------------------------
if [[ "$BUMP_PENDING" -eq 1 ]]; then
  # Name only the gates that ACTUALLY ran. Under --skip-tests the suite did not,
  # and a commit message asserting it did is a false declaration that no later
  # check would catch — presence is not correctness, applied to our own trailer.
  if [[ "$SKIP_TESTS" -eq 1 ]]; then
    GATED_BY="The conformance gate ran against this exact tree; the plugin suite was skipped (--skip-tests)."
  else
    GATED_BY="The conformance gate and the plugin suite ran against this exact tree."
  fi
  git -C "$REPO_DIR" add "tap_plugin/$SLUG/tap-plugin.toml"
  git -C "$REPO_DIR" commit -q -s -m "chore(release): plugin_version = $BARE

The manifest carries the version a consumer can read without cloning tags
(req-dev-workspace-release-6). Written by scripts/release-plugin.sh in the
same operation that tags $TAG, so the two cannot disagree. $GATED_BY"
  BUMP_PENDING=0
  info "Committed the manifest bump; it lands with the release PR."
fi


# ---------------------------------------------------------------------------
# The commit the gates certified — captured after Step 1a/1b/1c and never moved.
#
# It is captured HERE, and not later, because the post-merge fast-forward moves
# HEAD to the merge commit and the tag must not follow it. It is captured after
# Step 1c, and not before, because the manifest bump is part of what ships: the
# conformance gate and the plugin suite both ran against THIS tree, bumped
# manifest included, and Step 1c committed exactly what they read. There is no
# version of the release road where the tag points at a commit no gate has seen
# (tap#394, Grok seat on PR# 395 - tap).
# ---------------------------------------------------------------------------
RELEASE_SHA="$(git -C "$REPO_DIR" rev-parse HEAD)"

# ---------------------------------------------------------------------------
# Step 2: PR-based landing + immutable tag (req-dev-workspace-release-4/-5).
# The release commits reach the default branch through a PR merged with a MERGE
# COMMIT — never a direct default-branch push (the release-branch push is the
# PR's source, not a landing). Direct default-branch pushes are dead everywhere
# (treat-the-maintainer-as-an-outsider; the org-wide require-PR ruleset rejects
# them), and the merge-commit method keeps the tagged commit an ancestor of the
# default branch. The tag push targets refs/tags only, which branch rulesets do
# not gate. A release is immutable; the refusal to move an existing tag is one
# of the Step 0a preconditions, settled before anything was committed.
# ---------------------------------------------------------------------------
bold "Land + tag $TAG (PR-based; no direct default-branch push)"
# Re-verify NOW, not on the answer Step 0a got before the gates ran: AHEAD is
# computed from origin/$CURRENT_BRANCH, and a stale ref makes AHEAD==0 mean
# 'nothing to land' when it actually means 'we fell behind'.
assert_fresh_against_origin "after the gates, before land+tag"
AHEAD="$(git -C "$REPO_DIR" rev-list --count "origin/$CURRENT_BRANCH..HEAD")"
if [[ "$AHEAD" -eq 0 ]]; then
  # Everything is already on origin (e.g. landed via an earlier PR) — nothing to
  # merge; the release is just the tag.
  info "No commits ahead of origin/$CURRENT_BRANCH — skipping the release PR, tagging directly."
else
  # NOTE: the branch is release/vX.Y.Z, never bare vX.Y.Z — a branch named exactly
  # like the tag makes every later ref ambiguous.
  RELEASE_BRANCH="release/$TAG"
  if git -C "$REPO_DIR" ls-remote --exit-code --heads origin "$RELEASE_BRANCH" >/dev/null 2>&1; then
    fail "Branch $RELEASE_BRANCH already exists on origin — a previous release attempt left it behind. Inspect and delete it first."
  fi
  # FORGE STEP 1 of 2 (tap#394): the release PR. The release road has TWO forge-specific
  # steps, both `ghp` calls: this landing, and publishing the Release object after the
  # tag push (step 2, below; req-dev-workspace-release-8). Everything else — the manifest
  # write, the commit, the immutable tag — is plain git and works against any remote:
  # GitLab, Gitea, a bare repo on a private host. A plugin that releases somewhere other
  # than github.com changes both: here, push `release/$TAG` and leave the merge to that
  # forge (a `--no-pr` flag) or dispatch to a per-forge helper; below, publish that
  # forge's release object for the tag, or the nightly that reads it stays on a stale
  # release. Not built now because every plugin today lives on github.com.

  bold "Release PR: $RELEASE_BRANCH → $CURRENT_BRANCH ($AHEAD commit(s))"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    info "[dry-run] would: push HEAD to origin/$RELEASE_BRANCH, open a PR onto $CURRENT_BRANCH, merge it with a merge commit (auto-merge fallback + poll), then tag."
  else
    git -C "$REPO_DIR" push origin "HEAD:refs/heads/$RELEASE_BRANCH"
    ghp pr create --head "$RELEASE_BRANCH" --base "$CURRENT_BRANCH" \
      --title "Release $SLUG $TAG" \
      --body "Automated release PR from scripts/release-plugin.sh (req-dev-workspace-release-5). Pre-release gates (validate_plugin --strict$([[ "$SKIP_TESTS" -eq 1 ]] && echo "; tests SKIPPED via --skip-tests" || echo " + plugin test suite")) passed locally." \
      >/dev/null
    PR_NUM="$(ghp pr list --head "$RELEASE_BRANCH" --base "$CURRENT_BRANCH" --state open --json number -q '.[0].number')"
    [[ -n "$PR_NUM" ]] || fail "Opened the release PR but could not resolve its number. Inspect: gh pr list --head $RELEASE_BRANCH"
    info "release PR #$PR_NUM open"

    # Plugin repos carry no CODEOWNERS or required checks (until they hold files that
    # warrant them), so the direct merge normally lands instantly. If rules DO block
    # it, arm auto-merge and poll — and if review is required, that block is the
    # control working, so surface it loudly instead of waiting forever.
    # --match-head-commit pins the merge to the gated commit: a push landing on the
    # release branch during the merge / auto-merge window can't ride this PR in
    # untested (PR #108 Codex-seat finding).
    if ! ghp pr merge "$PR_NUM" --merge --delete-branch --match-head-commit "$RELEASE_SHA" >/dev/null 2>&1; then
      warn "Direct merge blocked — arming auto-merge and polling (repo rules may require checks or review)."
      ghp pr merge "$PR_NUM" --auto --merge --delete-branch --match-head-commit "$RELEASE_SHA" >/dev/null 2>&1 \
        || fail "Could not merge or arm auto-merge on PR #$PR_NUM (a head-commit mismatch means someone pushed onto $RELEASE_BRANCH — inspect before releasing). Inspect: gh pr view $PR_NUM"
      for _i in $(seq 1 60); do
        _state="$(ghp pr view "$PR_NUM" --json state -q .state 2>/dev/null || true)"
        [[ "$_state" == "MERGED" ]] && break
        [[ "$_state" == "CLOSED" ]] && fail "Release PR #$PR_NUM was closed without merging — aborting before the tag."
        sleep 10
      done
      _state="$(ghp pr view "$PR_NUM" --json state -q .state 2>/dev/null || true)"
      [[ "$_state" == "MERGED" ]] || fail "Release PR #$PR_NUM did not merge within 10 min. Auto-merge stays armed; if the repo requires code-owner review, get the approval, let it land, then re-run this release (it will skip the PR and tag directly)."
    fi
    info "release PR #$PR_NUM merged"
    git -C "$REPO_DIR" fetch origin --quiet
    # Local branch is now behind the merge commit; fast-forward so the checkout
    # matches origin. Best-effort — a failure here does not endanger the release.
    git -C "$REPO_DIR" merge --ff-only "origin/$CURRENT_BRANCH" >/dev/null 2>&1 \
      || warn "Could not fast-forward local $CURRENT_BRANCH onto origin — sync it manually (git pull --ff-only)."
  fi
fi

# The tag points at the released commit itself (now an ancestor of the default
# branch via the merge commit) — consumers pin the tag, so its target is the
# exact commit the gates certified, not the merge commit. Assert that ancestry
# instead of assuming it.
if [[ "$DRY_RUN" -eq 0 ]]; then
  git -C "$REPO_DIR" merge-base --is-ancestor "$RELEASE_SHA" "origin/$DEFAULT_BRANCH" \
    || fail "Released commit ${RELEASE_SHA:0:8} is not an ancestor of origin/$DEFAULT_BRANCH — refusing to tag."
fi
dry git -C "$REPO_DIR" tag -a "$TAG" -m "Release $SLUG $TAG" "$RELEASE_SHA"
dry git -C "$REPO_DIR" push origin "$TAG"
info "tagged $TAG @ ${RELEASE_SHA:0:8}"

# Publish the GitHub Release object for the tag, marked latest. The plugin nightly
# (plugin-nightly.yml) resolves "the released plugin" from Release objects, not tags:
# a tag with no Release left rampart_20x_playground's nightly testing v0.4.1 while its
# tags had reached v0.9.1, and booting a record below core's compatibility floor
# (owner ruling 2026-12-05, Q77). --verify-tag refuses unless the tag just pushed is
# on the remote, so the Release can never name a commit the gates did not certify.
# FORGE STEP 2 of 2 (see step 1 at the release PR). gh was checked in Step 0a, before
# the tag existed. If publishing fails now (permissions, an API error), the tag is
# already public and a re-run refuses it, so the exact command that finishes THIS
# release is printed and the run fails: the tag is never left silently without its Release.
RELEASE_NOTES="Release $SLUG $TAG, cut by scripts/release-plugin.sh (req-dev-workspace-release)."
if ! dry ghp release create "$TAG" --verify-tag --latest --title "$TAG" --notes "$RELEASE_NOTES"; then
  printf "\033[31m    ERROR: tag %s is pushed, but publishing its GitHub Release failed. The tag is immutable,\n" "$TAG" >&2
  printf "    so do not re-run this release; finish it with exactly this, once the cause is fixed:\033[0m\n" >&2
  printf "      (cd %q && gh release create %q --verify-tag --latest --title %q --notes %q)\n" \
    "$REPO_DIR_ABS" "$TAG" "$TAG" "$RELEASE_NOTES" >&2
  exit 1
fi
info "published GitHub Release $TAG (latest)"

bold "Done: $SLUG $TAG"
info "The manifest and the tag agree. Nothing else was touched — this working tree is clean."
info "To ADOPT this release into a stack (a separate decision, tap#421):"
info "  scripts/py -m tap.plugin_release --slug $SLUG --version $TAG --boot-dir boot   # add --dry-run first"
info "  (asks the forge which commit $TAG names, then writes rev + commit as one pair — tap#513."
info "   Needs network, and refuses rather than writing a pin it could not verify.)"
