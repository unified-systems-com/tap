#!/usr/bin/env bash
# scripts/spawn-session.sh — interactive multi-session dev environment provisioning.
#
# This script is the canonical implementation of the onboarding procedure.
# Each numbered step block below carries a spec anchor pointing at the
# requirement that defines its behavior. To understand WHY a step does what
# it does, read the linked requirement — not a parallel description elsewhere
# (those would just drift).
#
# THE single entry point: first boot on a fresh machine and the Nth concurrent
# session are the same command (scripts/stand-up.sh retired 2026-08-09 — its host
# checks are Step 0.1 below; its conversational driver is the get-started skill).
#
# Top-level requirements implemented here:
#   req-dev-multisession-spawn-script      — overall flow, registry validation, failure trap
#   req-dev-multisession-host-readiness    — Step 0.1 toolchain checks + layout seatbelt
#   req-dev-multisession-admin-bootstrap   — Django admin user creation + .dev-credentials
#
# Top-level requirements depended on:
#   req-dev-multisession-compose-parameterized  — docker-compose.yml env-var contract
#   req-dev-multisession-env-cascade            — scripts/dc cascades .env + .env.local
#   req-dev-multisession-port-registry          — registry table in the spec is authoritative
#   req-dev-multisession-browser-disambiguation — TAP_SESSION_LABEL + *.localhost URL
#
# All four are documented in: specs/spec-dev-multisession.md
# Public-facing entry point: docs/misc/doc-dev-multisession-onboarding.md

set -euo pipefail

# Resolve the repo root from this script's own location, not $PWD, so the
# script can be invoked from anywhere (e.g. via a PATH symlink or alias).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/container-engine.sh
source "$SCRIPT_DIR/lib/container-engine.sh"
REPO="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"

bold()  { printf "\n\033[1m==> %s\033[0m\n" "$1"; }
info()  { printf "    %s\n" "$1"; }
warn()  { printf "\033[33m    %s\033[0m\n" "$1"; }
fail()  { printf "\033[31m    ERROR: %s\033[0m\n" "$1" >&2; exit 1; }
prompt(){ printf "    \033[36m%s\033[0m " "$1"; }

# Run a command with a wall-clock timeout. Pure bash so we don't depend on
# coreutils' `timeout`(1) (not present on stock macOS). Forwards the command's
# stdout to ours; stderr inherits from the caller (so `with_timeout N cmd 2>/dev/null`
# still suppresses the inner command's stderr). Returns the command's exit code,
# or 124 if it was killed for running past the deadline (matching GNU timeout).
with_timeout() {
  local timeout_secs="$1"; shift
  local tmpfile; tmpfile="$(mktemp)"
  "$@" >"$tmpfile" &
  local pid=$!
  local elapsed=0
  while (( elapsed < timeout_secs )); do
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid"; local rc=$?
      cat "$tmpfile"; rm -f "$tmpfile"
      return $rc
    fi
    sleep 1
    elapsed=$(( elapsed + 1 ))
  done
  kill -TERM "$pid" 2>/dev/null
  sleep 1
  kill -KILL "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
  cat "$tmpfile"; rm -f "$tmpfile"
  return 124
}

# --- Quiet-capture presentation (req-boot-obs-spawn-presentation) -----------
# The noisy steps (docker build/up, manage.py boot, health --json) append their
# full output to $SPAWN_LOG and the terminal shows one status line per step;
# TAP_SPAWN_VERBOSE=1 restores full streaming. $SPAWN_LOG is initialized once
# the worktree exists (Step 2) — the steps before it are one-line-per-action
# already. Spec: specs/spec-tap-boot-observability.md.
SPAWN_LOG=""

# --lite / --promote: stop before Docker (host checks, worktree, env, secrets,
# skills only), then later boot the same worktree without redoing any of that —
# for a memory-constrained host that wants to poke at code in a real worktree
# before paying for a running stack. Declared here, empty/0, for the same
# set -u reason SPAWN_LOG is.
LITE=0
PROMOTE_NAME=""

# run_quiet <label> <cmd...> — run a long, noisy command with its output
# captured to $SPAWN_LOG, showing `<label> ... <elapsed>s` while it runs and
# `ok (Ns)` / `FAILED (Ns)` + the captured tail when it finishes. Falls back to
# plain streaming under TAP_SPAWN_VERBOSE=1 or before $SPAWN_LOG exists.
run_quiet() {
  local label="$1"; shift
  if [[ -n "${TAP_SPAWN_VERBOSE:-}" || -z "$SPAWN_LOG" ]]; then
    info "$label ..."
    "$@"
    return
  fi
  printf '\n===> %s\n' "$label" >>"$SPAWN_LOG"
  local t0=$SECONDS rc=0 pid
  "$@" >>"$SPAWN_LOG" 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    printf '\r    %s ... %ds ' "$label" "$(( SECONDS - t0 ))"
    sleep 2
  done
  wait "$pid" || rc=$?
  if (( rc == 0 )); then
    printf '\r    %s ... \033[32mok\033[0m (%ds)    \n' "$label" "$(( SECONDS - t0 ))"
  else
    printf '\r    %s ... \033[31mFAILED\033[0m (%ds)\n' "$label" "$(( SECONDS - t0 ))"
    printf '    last lines of the captured output (%s):\n' "$SPAWN_LOG"
    tail -n 20 "$SPAWN_LOG" | sed 's/^/      | /'
  fi
  return $rc
}

# boot_status_filter — pass through only the bootloader's own section/step
# status lines (phases, [seed-plugin]/[fire-collector] steps, OK/FAILED,
# TAP-ABORT) so the operator watches population progress without the
# migration/warning firehose. Pure bash so every line renders as it arrives.
boot_status_filter() {
  local line
  while IFS= read -r line; do
    case "$line" in
      "Boot starting"*|"Boot complete"*|"boot complete"*|"Auth phase"*|"Grid-infra phase"*|"Population plan"*|"Population phase"*|"Population preflight"*|"  ["*|"    OK "*|"    FAILED "*|"      check "*|*TAP-ABORT*)
        printf '    %s\n' "$line" ;;
    esac
  done
  return 0
}

# port_in_use / allocate_port_band — Step 1 (normal path) and --promote (its
# own branch, later in the script) both need these, so they're defined here,
# unconditionally, rather than inline inside either branch: a function
# defined inside an if-branch that isn't taken is never defined at all, only
# its call site is skipped.
#
# A band is "free" when neither the registry NOR actual listening sockets
# claim it. The actual-port check catches the drift case where a session was
# spawned by an earlier script version that never appended its registry row,
# or where the host has something else listening on the band's ports.
#
# The probe needs lsof, and a missing lsof must fail LOUDLY: with it absent the
# pipeline below quietly returns "not in use" for every port, the guard reads
# nothing and passes, and spawn allocates a band something else is listening on.
# Enforced up front in the Step 0.1 host-readiness battery.
port_in_use() {
  lsof -iTCP:"$1" -sTCP:LISTEN -P -n 2>/dev/null | grep -q LISTEN
}

# Allocate the smallest free band starting at 1 (web=8010, db=5442). Band 0
# (8000/5432) is reserved for the primary stack. Cap at 50 so we fail loudly
# instead of allocating into someone else's well-known port range. Sets
# WEB_PORT / POSTGRES_PORT (globals — no `local`, callers read them after).
# The band a session name PREFERS, before any occupancy check: sha256(name)
# folded into 1..50. Deterministic across machines and across time, so the
# same name lands on the same ports every spawn.
#
# hashlib, never Python's builtin hash() — that is salted per process
# (PYTHONHASHSEED), so it would hand the same name a different band on every
# invocation, which is the opposite of the point. python3 is already a Step
# 0.1 hard requirement, so this adds no dependency.
preferred_band() {
  "$SCRIPT_DIR/py" - "$1" <<'PY'
import hashlib, sys
print(int(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:8], 16) % 50 + 1)
PY
}

# Why a hash rather than "lowest free band" (req-dev-multisession-port-registry-2):
# the registry row is not appended until AFTER build, boot and the health gate,
# so between picking a band and recording it there is a multi-minute window in
# which nothing on the machine says the band is taken. With every session
# scanning from 1, two spawns overlapping in that window are GUARANTEED to pick
# the same band. Starting each name somewhere different makes that contention
# exceptional instead of structural — two different names no longer race by
# construction (tap#762).
#
# It narrows the race, it does not close it: two names can hash to the same
# band, and the check->use gap still exists, so the occupancy probe and the
# forward walk below both stay. A collision costs that session its stable port,
# not its spawn.
allocate_port_band() {
  WEB_PORT=""
  POSTGRES_PORT=""
  local start offset band
  start="$(preferred_band "$SESSION_NAME")"
  # Walk the whole space from the preferred band, wrapping, so a taken band
  # degrades to "the next free one" rather than to a failure.
  for ((offset=0; offset<50; offset++)); do
    band=$(( (start - 1 + offset) % 50 + 1 ))
    candidate_web=$((8000 + 10 * band))
    candidate_db=$((5432 + 10 * band))
    if grep -qE "^[^ #]+ ${candidate_web} ${candidate_db} " "$REGISTRY"; then
      continue   # band claimed in registry
    fi
    if port_in_use "$candidate_web" || port_in_use "$candidate_db"; then
      continue   # band claimed by something actually listening
    fi
    WEB_PORT=$candidate_web
    POSTGRES_PORT=$candidate_db
    break
  done
  [[ -n "$WEB_PORT" ]] || fail "All session bands (1..50) are in use. Despawn unused sessions or raise the cap."
  if [[ "$band" -eq "$start" ]]; then
    info "Allocated: tap_$SESSION_NAME / web=$WEB_PORT / db=$POSTGRES_PORT (band $band, this name's own)"
  else
    info "Allocated: tap_$SESSION_NAME / web=$WEB_PORT / db=$POSTGRES_PORT (band $band; band $start, this name's own, was taken)"
  fi
}

# Trap to give the user a one-line recovery command if anything goes sideways.
SESSION_NAME=""
# logs/ is the worktree's runtime-log home; boot writes its record to logs/boot/ from inside the
# container. On Linux the container runs as the image's `nonroot` uid (65532), which cannot write
# a directory the host user created, so a fresh spawn wrote no boot record. logs/boot/ is made
# writable by any uid: the worktree sits under the developer's home, which only they can reach.
# Aligning the container uid instead (TAP_USER=<uid>:0, docker-compose.yml) is not yet safe: the
# image creates /var/lib/tap/installation `nonroot`-only (0700). macOS needs neither: Docker
# Desktop maps ownership on the bind mount.
make_logs_dir() {
  mkdir -p "$1/logs/boot"
  [[ "$(uname)" == "Darwin" ]] && return 0
  # Writable by any uid only when some directory above it admits no one but its owner, so no other
  # local account can reach it (PR# 1401 - tap review). Otherwise boot writes no record; say so.
  local dir mode
  dir="$(cd "$1" && pwd -P)"
  while [[ "$dir" != "/" ]]; do
    mode="$(stat -c '%a' "$dir")"
    if [[ "${mode: -2}" == "00" ]]; then
      chmod 0777 "$1/logs/boot"
      return 0
    fi
    dir="$(dirname "$dir")"
  done
  warn "logs/boot left unwritable by the container: no directory above $1 is closed to other users, so"
  warn "making it world-writable would expose it. Boot will write no boot record for this stack."
}

on_failure() {
  local rc=$?
  if [[ $rc -ne 0 ]] && [[ -n "$SESSION_NAME" ]]; then
    echo
    warn "spawn failed (exit $rc). To nuke the partial state and start clean:"
    warn "  scripts/despawn-session.sh $SESSION_NAME --yes"
    warn ""
    warn "Add --purge-image if you suspect a poisoned Docker image — that removes"
    warn "the tap-web/tap-db images this session resolved to, so the next spawn"
    warn "re-pulls (or rebuilds) from scratch. Runtime Python state is owned by"
    warn "per-project compose volumes and despawn removes it."
    if [[ -n "$SPAWN_LOG" && -s "$SPAWN_LOG" ]]; then
      warn ""
      warn "Full standup transcript: $SPAWN_LOG"
    fi
  fi
}
trap on_failure EXIT

# ---------------------------------------------------------------------------
# Parse args
#
# Positional <name> skips the interactive name prompt in step 1.
# Optional <launch> is `cli`, `codex`, or `vscode` — when set, after a
# successful spawn the script auto-launches the matching editor against the
# new worktree.
# ---------------------------------------------------------------------------
LAUNCH_TARGET=""
BOOT_PROFILE=""
BOOT_FILE=""
DEV_PLUGINS=""
FROM_POINTER=""
FROM_CREDENTIAL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      cat <<EOF
Usage: $0 [<name>] [cli|codex|vscode] [<boot-profile>]

Spawn a new isolated TAP dev session. The positional args, in order, are:
  <name>          session label (lowercase, e.g. cli, fix-arrangements).
                  If omitted, the script prompts for it interactively.
  <boot-profile>  which boot/<profile>.boot.json \`manage.py boot\` applies to
                  this session (e.g. \`core_ci\`). Optional — omit it and the
                  session boots the \`core_dev\` profile (core + the core-suite
                  test fixtures, the inner-loop baseline). What a profile declares and
                  how boot applies it lives in spec-tap-boot-v0.md, not here.
The launch target (cli|codex|vscode) is recognized by value, so it may sit
anywhere among the positionals; the two free-form words are <name> then
<boot-profile>.

The launch target auto-attaches an editor after spawn completes:
  cli     — cd into the worktree and exec \`claude\` (this script's process
            becomes the claude REPL)
  codex   — open the worktree in the Codex desktop app via
            \`codex app <worktree>\` (non-blocking — Codex launches separately)
  vscode  — open the worktree in VS Code via the \`code\` CLI (any platform),
            falling back to \`open -a "Visual Studio Code"\` on macOS
            (non-blocking — VS Code launches as a separate app)

\`--boot <profile>\` is an explicit alternative to the positional boot-profile
(handy in scripts / to avoid positional ambiguity). See
specs/spec-tap-boot-v0.md.

\`--boot-file <path>\` boots an arbitrary \`*.boot.json\` file that need NOT live in
the repo's boot/ dir — it is staged into the new worktree's boot/ under its
basename id and booted. Use it to stand up a profile that lives anywhere: a
plugin's own standalone-test profile (\`plugins/<slug>/<name>.boot.json\`), a
fork's edited in-package record, or a scratch/experimental profile, without
committing it to boot/. The trusted-local-file tier: no pointer fetch, no
digest ceremony. Composes with --dev-plugins (the staged record becomes the
workspace base). Mutually exclusive with --boot / the positional boot-profile
/ --from.

\`--from <pointer> [--credential <ref>]\` boots from a BOOTSTRAP POINTER
(spec-tap-boot-bootstrap.md): \`<source-ref>#<record>\` names a versioned plugin
artifact + a boot record shipped inside it, e.g.
\`git+https://github.com/unified-systems-com/gryphon-playground-tap@v0.1.0#soak\`.
Stage-0 fetches ONLY that record out of the git artifact (a blobless clone, no
install), verifies it against the artifact's declared sha256, writes it into
this worktree's boot/, and boots it — the record's own \`install\` section then
git-installs its plugins (the full from-git standup). \`--credential\` names the
source secret for a private repo: a bare name (resolved under
TAP_SECRETS_ROOT / ~/tap-secrets) or a full path to a *.secret.json. Mutually
exclusive with --boot / --boot-file / the positional boot-profile.

\`--dev-plugins <slug[,slug...]>\` stands up a PLUGIN WORKSPACE
(spec-dev-plugin-workspace.md) over a base profile: each slug is resolved
against that profile's git install entry (its url/rev/credential), cloned editable
into \`_dev-plugins/<slug>/\` in the worktree, and its source flipped git->editable;
every other plugin stays git-pinned. Requires a base, in any of three forms: a
repo-local profile (positional/--boot), a \`--from\` pointer (stage-0-staged +
digest-verified — the durable/versioned tier), or a \`--boot-file\` path (staged
as-is — the everyday fork/dev tier); the slug must already be a plugin in that
base. Use it to develop one or more plugins live against the rest of a real
profile. For a COUPLED change, name both:
\`--dev-plugins compliance_core,fedramp_20x_ksi\`.

Examples:
  $0                              # interactive, plain boot, no auto-launch
  $0 fix-arrangements             # named, plain boot
  $0 fix-arrangements cli         # named + attach Claude, plain boot
  $0 samsite-demo cli --from \\
     git+https://github.com/unified-systems-com/samsite-tap@v0.2.0#samsite
                                  # the samsite demo: its record ships IN the plugin
                                  # (req-boot-bootstrap-samsite-rehome) and boots by pointer
  $0 gryphon-soak cli --from \\
     git+https://github.com/unified-systems-com/gryphon-playground-tap@v0.1.0#soak
                                  # single-command boot from a git bootstrap pointer
  $0 wsdev cli soak --dev-plugins compliance_core
                                  # workspace: compliance_core editable over a repo-local profile
  $0 sam-dev cli --from \\
     git+https://github.com/unified-systems-com/samsite-tap@v0.2.0#samsite \\
     --dev-plugins samsite
                                  # workspace over a POINTER: the samsite record is stage-0
                                  # fetched from the plugin repo, then the samsite plugin is
                                  # checked out editable over it — the external-adopter dev flow
                                  # (spec-dev-plugin-workspace.md)
  $0 sam-dev2 cli \\
     --boot-file ~/my-fork/tap_plugin/samsite/boot/samsite.boot.json \\
     --dev-plugins samsite
                                  # workspace over a LOCAL FILE — the fork-cutover dev flow:
                                  # edit your fork's in-package record (your repo URLs, rev may
                                  # be a BRANCH), stage it as-is, samsite editable over it.
                                  # No digest ceremony; --from is the versioned tier.

Spec: req-dev-multisession-spawn-script in specs/spec-dev-multisession.md
EOF
      exit 0
      ;;
    --boot)
      shift
      [[ $# -gt 0 ]] || fail "--boot requires a profile name (a boot/<profile>.boot.json id)."
      BOOT_PROFILE="$1"
      shift
      ;;
    --boot=*)
      BOOT_PROFILE="${1#--boot=}"
      shift
      ;;
    --boot-file)
      shift
      [[ $# -gt 0 ]] || fail "--boot-file requires a path to a *.boot.json file."
      BOOT_FILE="$1"
      shift
      ;;
    --boot-file=*)
      BOOT_FILE="${1#--boot-file=}"
      shift
      ;;
    --from)
      shift
      [[ $# -gt 0 ]] || fail "--from requires a bootstrap pointer (e.g. git+https://…@v0.1.0#soak)."
      FROM_POINTER="$1"
      shift
      ;;
    --from=*)
      FROM_POINTER="${1#--from=}"
      shift
      ;;
    --credential)
      shift
      [[ $# -gt 0 ]] || fail "--credential requires a source-secret name or a path to a *.secret.json."
      FROM_CREDENTIAL="$1"
      shift
      ;;
    --credential=*)
      FROM_CREDENTIAL="${1#--credential=}"
      shift
      ;;
    --dev-plugins)
      shift
      [[ $# -gt 0 ]] || fail "--dev-plugins requires a comma-separated list of plugin slugs."
      DEV_PLUGINS="$1"
      shift
      ;;
    --dev-plugins=*)
      DEV_PLUGINS="${1#--dev-plugins=}"
      shift
      ;;
    --lite)
      LITE=1
      shift
      ;;
    --promote)
      shift
      [[ $# -gt 0 ]] || fail "--promote requires the name of an existing lite session."
      PROMOTE_NAME="$1"
      shift
      ;;
    --promote=*)
      PROMOTE_NAME="${1#--promote=}"
      shift
      ;;
    -*) fail "Unknown flag: $1" ;;
    cli|codex|vscode)
      [[ -z "$LAUNCH_TARGET" ]] || fail "Multiple launch targets given: '$LAUNCH_TARGET' and '$1'."
      LAUNCH_TARGET="$1"
      shift
      ;;
    *)
      # Free-form positionals, in order: <name> then <boot-profile>.
      # (cli|codex|vscode are matched above, so they may appear anywhere.)
      if [[ -z "$SESSION_NAME" ]]; then
        SESSION_NAME="$1"
      elif [[ -z "$BOOT_PROFILE" ]]; then
        BOOT_PROFILE="$1"
      else
        fail "Unexpected extra argument: '$1' (usage: <name> [cli|codex|vscode] [boot-profile])."
      fi
      shift
      ;;
  esac
done

# --promote finishes an existing --lite session — it replaces name selection AND
# every boot-profile-shaping flag (all already resolved and staged into that
# worktree's boot/ when it was created lite), so it is exclusive with all of them.
if [[ -n "$PROMOTE_NAME" ]]; then
  [[ "$LITE" -eq 0 ]] || fail "--promote and --lite are mutually exclusive (--promote finishes a lite session; it doesn't start one)."
  [[ -z "$SESSION_NAME" ]] || fail "--promote already names the session ('$PROMOTE_NAME') — a positional name is not accepted too."
  [[ -z "$BOOT_PROFILE" && -z "$BOOT_FILE" && -z "$FROM_POINTER" && -z "$DEV_PLUGINS" ]] \
    || fail "--promote reuses the boot profile the lite session already staged — --boot/--boot-file/--from/--dev-plugins are not accepted with it."
fi

# --boot-file: validate + resolve the path NOW (before any `cd`), while relative
# paths still resolve against the invocation CWD. The file is staged into the new
# worktree's boot/ in Step 2 so both pre-boot and `manage.py boot` read it by id.
# Lets a profile that lives anywhere (a plugin's own standalone-test profile, a
# scratch file) boot without being committed to the repo's boot/ dir.
BOOT_FILE_ID=""
if [[ -n "$BOOT_FILE" ]]; then
  [[ -z "$BOOT_PROFILE" ]] || fail "--boot-file and --boot/<boot-profile> are mutually exclusive."
  [[ -f "$BOOT_FILE" ]] || fail "--boot-file: no such file: '$BOOT_FILE'"
  # The '<id>.boot.json' grammar below is the shell twin of tap/boot_naming.py
  # (the one Python home of this fact) — shell cannot import it; edit in lockstep.
  [[ "$BOOT_FILE" == *.boot.json ]] || fail "--boot-file: expected a '*.boot.json' file, got: '$BOOT_FILE'"
  BOOT_FILE="$(cd "$(dirname "$BOOT_FILE")" && pwd)/$(basename "$BOOT_FILE")"
  BOOT_FILE_ID="$(basename "$BOOT_FILE" .boot.json)"
  [[ "$BOOT_FILE_ID" =~ ^[a-zA-Z0-9._-]+$ ]] \
    || fail "--boot-file: profile id derived from the filename is invalid: '$BOOT_FILE_ID' (use [A-Za-z0-9._-])."
fi

# --from: a bootstrap pointer (spec-tap-boot-bootstrap). The stage-0 fetch is deferred to
# Step 2 (once the worktree exists) so the record lands directly in $WORKTREE/boot/ — no
# temp file, nothing left behind. Here we only enforce mutual exclusivity; a pointer replaces
# a local profile entirely (it names its own install set + record). --credential is meaningless
# without --from.
if [[ -n "$FROM_POINTER" ]]; then
  [[ -z "$BOOT_PROFILE" ]] || fail "--from and --boot/<boot-profile> are mutually exclusive."
  [[ -z "$BOOT_FILE" ]] || fail "--from and --boot-file are mutually exclusive."
fi
[[ -z "$FROM_CREDENTIAL" || -n "$FROM_POINTER" ]] || fail "--credential requires --from."

# --dev-plugins: the plugin workspace (spec-dev-plugin-workspace.md). It OVERRIDES a subset of a
# base profile's plugins to editable, so it needs SOME base — any of the three base forms:
#   a repo-local profile (positional/--boot),
#   a --from pointer (stage-0 fetched + digest-verified, the durable/versioned tier), or
#   a --boot-file path (staged as-is, the trusted-local-file tier — the fork-cutover dev flow:
#   point it at YOUR checkout's edited in-package record, rev-as-branch and all).
# Step 2 stages whichever base was given BEFORE the derivation runs, so the derivation code
# reads boot/<id>.boot.json by id and never knows which form supplied it.
if [[ -n "$DEV_PLUGINS" ]]; then
  [[ -n "$BOOT_PROFILE" || -n "$FROM_POINTER" || -n "$BOOT_FILE" ]] \
    || fail "--dev-plugins requires a base boot profile (positional, --boot, --from <pointer>, or --boot-file <path>) to override."
fi

cd "$REPO"

# Everything from here through Step 3.6 is one-time worktree provisioning —
# host checks, the worktree itself, .env.local, secrets, skills. A --promote
# resumes an already-provisioned --lite worktree, so it replaces this whole
# block with its own much smaller setup (below) and rejoins the normal flow
# at Step 4, never redoing any of it.
if [[ -z "$PROMOTE_NAME" ]]; then

# ============================================================================
# Step 0.1: Host readiness (req-dev-multisession-host-readiness)
#
# The first-run gate and the every-run seatbelt, absorbed from the retired
# scripts/stand-up.sh: spawn is the single entry point for a fresh clone AND
# the Nth session, so the host checks that used to live in a separate script
# run here — cheaply, idempotently, on every spawn. Each failure names its
# platform-specific fix; nothing in this step mutates the host.
# ============================================================================
bold "Step 0.1: Host readiness"

command -v git >/dev/null 2>&1 || fail "git not found on PATH."
"$SCRIPT_DIR/py" -c "" || fail "no usable Python for host tools (spawn uses it to mint ids and passwords); scripts/py printed what to install."
# Docker first; Podman's Docker-compatible socket only when Docker is not answering and the
# caller has not chosen an engine (req-dev-multisession-container-engine). With no Docker CLI
# at all, the helper puts a docker->podman forwarder on PATH, so Podman alone is enough.
command -v docker >/dev/null 2>&1 || command -v podman >/dev/null 2>&1 || fail "neither docker nor podman found on PATH.
    macOS: install Docker Desktop or Podman. Linux: install Docker Engine + the Compose v2 plugin, or Podman.
    A Podman-only host also needs a compose provider (docker-compose or podman-compose).
    See 'Host prerequisites' in docs/misc/doc-dev-multisession-onboarding.md."
tap_engine_select
docker compose version >/dev/null 2>&1 || fail "'docker compose' (the v2 plugin) is not available.
    The retired v1 'docker-compose' binary is not supported. Linux: apt install docker-compose-plugin.
    Podman-only host: install a compose provider (brew install docker-compose, or podman-compose)."
# The port-band probe (Step 1) reads nothing when lsof is absent and would
# silently allocate a busy band — so a missing lsof fails HERE, loudly.
command -v lsof >/dev/null 2>&1 || fail "lsof not found — the port-band probe depends on it. Install it (e.g. apt install lsof) and re-run."

if ! with_timeout 8 docker info >/dev/null 2>&1; then
  if [[ "${TAP_ENGINE:-}" == "sticky" || "${TAP_ENGINE:-}" == "podman" ]]; then
    fail "The Podman socket ($DOCKER_HOST) is not responding.
    macOS: podman machine start. Linux: systemctl --user start podman.socket."
  fi
  if with_timeout 8 sh -c 'docker info 2>&1' | grep -qi "permission denied"; then
    fail "Docker daemon refused the connection: permission denied.
    Linux: add yourself to the docker group (sudo usermod -aG docker \$USER), then log out and back in."
  fi
  fail "Neither Docker nor Podman is responding.
    Start Docker Desktop (macOS) or the engine (Linux: systemctl start docker) and re-run.
    For Podman, start the machine (macOS: podman machine start) and re-run — it is picked up automatically."
fi
info "Toolchain OK: docker + compose v2 + lsof + host Python via scripts/py (engine: ${TAP_ENGINE:-docker})."

# Layout seatbelt: the primary clone lives at ~/tap-sessions/main — the layout
# the registry, promote, and despawn lifecycles standardize on. Derived from git
# itself (the first `git worktree list` entry is the primary working copy, no
# matter which session worktree invoked us), compared physically so symlinked
# homes don't false-positive. Skipped when WORKTREE_BASE is overridden — a
# throwaway consumer (gate-lean) is not part of the durable layout.
CANONICAL_MAIN="$HOME/tap-sessions/main"
if [[ -z "${WORKTREE_BASE:-}" ]]; then
  # sed, not head: head exits after one line, and once the list passes one 4 KB write git's next
  # write hits the closed pipe, exits 141, and pipefail ends the spawn (req-dev-multisession-host-readiness-5).
  PRIMARY_CLONE="$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')"
  PRIMARY_PHYS="$(cd "$PRIMARY_CLONE" 2>/dev/null && pwd -P || echo "$PRIMARY_CLONE")"
  CANONICAL_PHYS="$(cd "$CANONICAL_MAIN" 2>/dev/null && pwd -P || echo "$CANONICAL_MAIN")"
  if [[ "$PRIMARY_PHYS" != "$CANONICAL_PHYS" ]]; then
    fail "The primary clone lives at $PRIMARY_CLONE — the multi-session layout standardizes on $CANONICAL_MAIN.
    Fresh clone (nothing to keep):  git clone \$(git -C '$PRIMARY_CLONE' remote get-url origin) $CANONICAL_MAIN
                                    (then delete $PRIMARY_CLONE)
    Existing work in this clone:    mkdir -p \$HOME/tap-sessions && mv '$PRIMARY_CLONE' $CANONICAL_MAIN
                                    (git does not care where the repo directory lives; mv preserves everything)
    Then: cd $CANONICAL_MAIN && scripts/spawn-session.sh"
  fi
  info "Layout OK: primary clone at $CANONICAL_MAIN."
fi

# First-spawn detection (no registry yet = fresh host): only changes messaging —
# the one-time published-image download is the long-ish step; only the offline/
# unpublished local-build fallback compiles FIPS OpenSSL from source.
FIRST_RUN=0
[[ -f "$HOME/tap-sessions/.registry" ]] || FIRST_RUN=1

# Soft checks: warn, never block. Identity resolves in the repo's context (repo-local
# config counts — session worktrees share it), not the invoking shell's cwd.
if ! git -C "$REPO" config user.email >/dev/null 2>&1 || ! git -C "$REPO" config user.name >/dev/null 2>&1; then
  warn "git identity is unset — commits from sessions will carry an auto-derived name/email."
  warn "  Fix: git config --global user.name 'Your Name' && git config --global user.email you@example.com"
fi

# ============================================================================
# Step 0: macOS Keychain admin password (one-time per Mac)
#
# Spec: req-dev-multisession-admin-bootstrap (Password resolution order, source #3).
#       Keychain is the recommended home for the shared default admin password
#       across sessions. Random-per-session is the fallback when this is unset.
#       Service name `tap-dev-default` and account `admin` are the contract.
# ============================================================================
bold "Step 0: macOS Keychain admin password"

if [[ "$(uname)" != "Darwin" ]]; then
  info "Not macOS — Keychain step skipped. Falling back to env var or random per session."
elif security find-generic-password -s tap-dev-default -a admin >/dev/null 2>&1; then
  info "Already set in Keychain (tap-dev-default / admin). Skipping."
elif [[ -n "${TAP_DEV_ADMIN_PASSWORD:-}" ]]; then
  info "TAP_DEV_ADMIN_PASSWORD set in env — env wins the resolution ladder; skipping the Keychain stash prompt."
elif [[ ! -t 0 ]]; then
  info "Non-interactive (no TTY on stdin) — skipping the Keychain stash prompt; a random per-session password is generated."
else
  info "No 'tap-dev-default' Keychain entry found."
  info "Stash a stable admin password? Skipping is fine — a random one will be generated"
  info "for this session and saved to the worktree's .dev-credentials file."
  prompt "Set Keychain password now? [Y/n]"
  read -r ans
  ans="${ans:-Y}"
  if [[ "$ans" =~ ^[Yy] ]]; then
    info "macOS will prompt for the password (not echoed, not in shell history)."
    security add-generic-password -s tap-dev-default -a admin -w
    info "Saved."
  else
    info "Skipping — random password will be generated per session."
  fi
fi

# ============================================================================
# Step 1: Pick a session name and allocate a port band
#
# Spec: req-dev-multisession-port-registry — sessions are allocated on demand.
#       The per-machine registry at ~/tap-sessions/.registry is canonical for
#       active sessions. Despawn removes the row; spawn appends one. Bands are
#       ephemeral by default (despawn frees them).
#       req-dev-multisession-spawn-script — name validation, primary-name
#       reservation, stale-docker pre-check.
# ============================================================================
bold "Step 1: Pick a session name and allocate a port band"

REGISTRY="$HOME/tap-sessions/.registry"
mkdir -p "$HOME/tap-sessions"

if [[ ! -f "$REGISTRY" ]]; then
  cat > "$REGISTRY" <<'EOF'
# TAP multi-session dev environment registry (per-machine, line-delimited).
# Each non-comment row records a live session: name web db branch spawned
# Spawn appends; despawn removes. See specs/spec-dev-multisession.md.
EOF
fi

# Display current allocations only when we'll actually prompt — if the name
# came in via CLI arg, the listing is noise.
if [[ -z "$SESSION_NAME" ]]; then
  ACTIVE_COUNT="$(grep -cvE '^(#|$)' "$REGISTRY" || true)"
  if [[ "$ACTIVE_COUNT" -gt 0 ]]; then
    info "Current sessions ($ACTIVE_COUNT):"
    printf '      %-20s %-5s %-5s %s\n' "name" "web" "db" "spawned"
    grep -vE '^(#|$)' "$REGISTRY" | while read -r r_name r_web r_db r_branch r_spawned; do
      printf '      %-20s %-5s %-5s %s\n' "$r_name" "$r_web" "$r_db" "$r_spawned"
    done
  else
    info "No sessions currently spawned."
  fi
  echo

  prompt "Session name:"
  read -r SESSION_NAME
else
  info "Session name (from CLI): $SESSION_NAME"
fi
[[ -n "$SESSION_NAME" ]] || fail "Session name is required."
[[ "$SESSION_NAME" =~ ^[a-z][a-z0-9_-]*$ ]] || fail "Session name must be lowercase, start with a letter, and contain only letters/digits/_/-."
[[ "$SESSION_NAME" != "default" ]] || fail "'default' is reserved for the primary stack. Pick another name."

# Reject collision with an existing registry entry.
if grep -qE "^${SESSION_NAME} " "$REGISTRY"; then
  fail "Session '$SESSION_NAME' already exists in $REGISTRY. Despawn it first, or pick a different name."
fi

# Allocate the smallest free band starting at 1 (web=8010, db=5442).
# Band 0 (8000/5432) is reserved for the primary stack.
# Cap at 50 so we fail loudly instead of allocating into someone else's well-
# known port range.
#
# A band is "free" when neither the registry NOR actual listening sockets
# claim it. The actual-port check catches the drift case where a session was
# spawned by an earlier script version that never appended its registry row,
# or where the host has something else listening on the band's ports.
#
# The probe needs lsof, and a missing lsof must fail LOUDLY: with it absent the
# pipeline below quietly returns "not in use" for every port, the guard reads
# nothing and passes, and spawn allocates a band something else is listening on.
# Enforced up front in the Step 0.1 host-readiness battery.
# (port_in_use / allocate_port_band are defined near the top of this file,
# with the other helpers — both --lite's normal path and --promote's own
# branch below need to call allocate_port_band, and a function defined inside
# a not-taken if-branch is never defined at all.)

# A --lite session doesn't need a band until it's actually promoted to a
# running stack (allocate_port_band runs again, for real, in the --promote
# branch below) — allocating one now that nothing will use yet is exactly the
# reservation-with-no-holder that risks two lite sessions picking the same
# band before either ever boots.
if [[ "$LITE" -eq 1 ]]; then
  WEB_PORT="LITE_UNALLOCATED"
  POSTGRES_PORT="LITE_UNALLOCATED"
  info "Lite session — port allocation deferred to 'scripts/promote-lite-session.sh'."
else
  allocate_port_band
fi

# WORKTREE_BASE overrides where the worktree is written (default: ~/tap-sessions).
# A throwaway consumer (e.g. the lean-boot independence gate) points this at the
# system tmp dir so a disposable session never clutters ~/tap-sessions. Registry
# keys by unique name, so tmp + home spawns coexist. despawn-session.sh honours
# the SAME override, so a tmp-dir session stays teardownable by name.
WORKTREE="${WORKTREE_BASE:-$HOME/tap-sessions}/$SESSION_NAME"
[[ ! -e "$WORKTREE" ]] || fail "Worktree already exists at $WORKTREE. Despawn first."

# Catch stale Docker state from a previous failed spawn whose `dc down -v`
# didn't actually target the right project (typically because .env.local was
# missing at cleanup time). Leftover volumes survive `git worktree remove`
# and would silently inherit database, container venv, or uv cache state into
# the new session.
# Time-box the Docker probes — a wedged Docker Desktop will otherwise hang
# this script silently for as long as the operator is willing to wait.
# 8s is generous: a healthy daemon answers these queries in <100ms.
DOCKER_PROBE_TIMEOUT=8
STALE_VOLUMES_RC=0
STALE_VOLUMES="$(with_timeout "$DOCKER_PROBE_TIMEOUT" docker volume ls --filter "name=tap_${SESSION_NAME}_" --format '{{.Name}}' 2>/dev/null)" || STALE_VOLUMES_RC=$?
if [[ $STALE_VOLUMES_RC -eq 124 ]]; then
  fail "'docker volume ls' timed out after ${DOCKER_PROBE_TIMEOUT}s — the Docker daemon is unresponsive.
    Restart Docker Desktop (or your Docker engine) and re-run this script."
fi
if [[ -n "$STALE_VOLUMES" ]]; then
  fail "Stale Docker volumes exist for project 'tap_${SESSION_NAME}':
    $STALE_VOLUMES
    Remove them first: scripts/despawn-session.sh $SESSION_NAME --yes"
fi
STALE_CONTAINERS_RC=0
STALE_CONTAINERS="$(with_timeout "$DOCKER_PROBE_TIMEOUT" docker ps -a --filter "label=com.docker.compose.project=tap_${SESSION_NAME}" --format '{{.Names}}' 2>/dev/null)" || STALE_CONTAINERS_RC=$?
if [[ $STALE_CONTAINERS_RC -eq 124 ]]; then
  fail "'docker ps -a' timed out after ${DOCKER_PROBE_TIMEOUT}s — the Docker daemon is unresponsive.
    Restart Docker Desktop (or your Docker engine) and re-run this script."
fi
if [[ -n "$STALE_CONTAINERS" ]]; then
  fail "Stale Docker containers exist for project 'tap_${SESSION_NAME}': $STALE_CONTAINERS
    Remove them first: docker compose -p tap_${SESSION_NAME} down -v --remove-orphans"
fi

# ============================================================================
# Step 1.5: Refresh local main from origin
#
# Spec: req-dev-multisession-push-workflow (step 4 + spawn-side guard).
#       `git worktree add -b session/<name>` below branches from local `main`'s
#       HEAD. If sibling sessions have pushed work to origin/main since this
#       worktree's main ref last advanced, branching now would silently start
#       the new session from stale code. Refresh first so the new session is
#       always current.
#
#       The pull must run INSIDE the main worktree (not via `$REPO`, which is
#       wherever the script was invoked from — possibly a session worktree).
#       `git -C <main-worktree> pull` runs as if invoked there, so it advances
#       `main` rather than whatever branch the invoking worktree has checked out.
#
#       --ff-only refuses non-fast-forward updates — if it fails, local main
#       has either uncommitted changes (a discipline violation; never edit on
#       main) or has diverged from origin (also a discipline violation). Surface
#       the error rather than papering over it.
# ============================================================================
MAIN_WORKTREE="$HOME/tap-sessions/main"
bold "Step 1.5: Refreshing local main from origin"
if [[ ! -d "$MAIN_WORKTREE/.git" && ! -f "$MAIN_WORKTREE/.git" ]]; then
  warn "Main worktree not found at $MAIN_WORKTREE — skipping refresh."
  warn "If this is a non-standard checkout layout, advance local main manually before spawning."
else
  # The pull below advances whatever the main worktree has checked out. On a
  # detached HEAD (e.g. after `git checkout origin/main`) it moves only HEAD, and
  # refs/heads/main — the ref Step 2 branches from — silently stays behind. That
  # happened for 16 days and surfaced as a uv required-version crash loop
  # (2026-12-22). So refuse anything but branch `main`, and afterwards prove the
  # ref itself matches origin/main rather than trusting the pull's exit code.
  # Full ref, not --short: --short can print `heads/main` when a tag named main
  # also exists, and that would refuse a worktree that is correctly on main.
  _main_ref="$(git -C "$MAIN_WORKTREE" symbolic-ref -q HEAD || true)"
  if [[ "$_main_ref" != "refs/heads/main" ]]; then
    _main_state="on a detached HEAD"
    [[ -n "$_main_ref" ]] && _main_state="on branch '${_main_ref#refs/heads/}'"
    fail "The main worktree at $MAIN_WORKTREE is $_main_state, not on branch main.
    A pull there would not advance the local main ref, and this session would branch from stale code.
    Fix: git -C $MAIN_WORKTREE checkout main && git -C $MAIN_WORKTREE pull --ff-only origin main"
  fi
  if ! git -C "$MAIN_WORKTREE" pull --ff-only origin main; then
    fail "Local main is not fast-forwardable from origin/main.
    Resolve manually in $MAIN_WORKTREE before spawning a new session.
    Common causes: uncommitted changes in main (never edit there), or a divergent local main."
  fi
  if [[ "$(git -C "$MAIN_WORKTREE" rev-parse refs/heads/main)" != "$(git -C "$MAIN_WORKTREE" rev-parse refs/remotes/origin/main)" ]]; then
    fail "Local main does not match origin/main after the pull. Resolve manually in $MAIN_WORKTREE before spawning."
  fi
  info "Local main is current with origin/main."
fi

# ============================================================================
# Step 2: Create the worktree
#
# Spec: req-dev-multisession-spawn-script — worktrees live OUTSIDE the repo at
#       ~/tap-sessions/<name> on a new branch session/<name>. Working tree
#       isolation is goal #2 of spec-dev-multisession.md.
#
#       The explicit `main` start-point is load-bearing: without it,
#       `git worktree add -b <new>` uses the INVOKING worktree's HEAD, not
#       `main`. If spawn-session.sh is invoked from a session worktree (e.g.
#       an agent inside vscode-prime spawning a sub-session), the new session
#       would silently inherit that session's branch-local commits. Naming
#       `main` makes the start point unambiguous and ties the new session to
#       the local `main` ref that Step 1.5 just refreshed from origin.
# ============================================================================
bold "Step 2: Creating worktree at $WORKTREE"
# Base ref the new session branches from. Default `main` (a normal spawn starts a
# fresh session from the canonical baseline). TAP_SPAWN_BASE_REF overrides it — the
# lean-boot gate (scripts/gate-lean) sets it to the invoking worktree's HEAD so the
# throwaway validates the exact (possibly just-merged, not-yet-pushed) tree, not
# whatever `main` happens to point at.
BASE_REF="${TAP_SPAWN_BASE_REF:-main}"
git worktree add "$WORKTREE" -b "session/$SESSION_NAME" "$BASE_REF"
cd "$WORKTREE"
info "Created. Now on branch session/$SESSION_NAME (branched from $BASE_REF)."

# Per-spawn captured transcript (req-boot-obs-spawn-presentation): from here on
# the noisy steps append their full output to this file; the terminal shows
# per-step status lines. logs/ is the visible runtime-log home (gitignored);
# the file is overwritten by each spawn of this worktree.
make_logs_dir "$WORKTREE"
SPAWN_LOG="$WORKTREE/logs/spawn.log"
: > "$SPAWN_LOG"
info "Capturing verbose standup output to $SPAWN_LOG"

# ============================================================================
# Step 2.1: Offer to install the repo's git hooks (a human decision)
#
# Spec: req-dev-localexec-consent in specs/spec-dev-local-execution.md.
#       .githooks/ is code THIS REPOSITORY RUNS ON THE DEVELOPER'S MACHINE, so
#       arming it is a choice the human makes, not a side effect of spawning a
#       session. Until 2026-08-28 this step was a bare `git config
#       core.hooksPath .githooks` with no disclosure — useful, but it meant a
#       contributor's first commit was silently rewritten by a hook they were
#       never shown. CONTRIBUTING.md already says the DCO trailer must be "the
#       named human signer['s]" deliberate act; a silently-armed auto-stamper
#       contradicted that.
#
#       Declining is SAFE, not a gap: both hooks that change an outcome are
#       re-checked server-side (scripts/check-dco pre-push + the `dco` CI job;
#       the `gitleaks` job + SecretPatternGuard/SecretLeakGuard in the lanes).
#       The cost is later feedback, not lost coverage.
#
#       PER-CLONE, not per-worktree: core.hooksPath lives in the shared config
#       and worktrees share one git dir, so one yes arms every worktree of this
#       clone. scripts/hooks-install owns the prompt, the disclosure and that
#       caveat, so a plain-clone contributor who never runs spawn has the same
#       door — one path for everyone, no maintainer-only affordance.
#
#       TAP_SPAWN_HOOKS=1 installs without asking, 0 skips silently; unset asks
#       on a TTY and skips otherwise (same shape as TAP_SPAWN_BASE_REF).
# ============================================================================
case "${TAP_SPAWN_HOOKS:-}" in
  1) "$WORKTREE/scripts/hooks-install" --yes ;;
  0) info "TAP_SPAWN_HOOKS=0 — skipping git-hook install." ;;
  *) "$WORKTREE/scripts/hooks-install" || true ;;
esac

# --boot-file: stage the provided profile into this worktree's boot/ under its
# basename id, then boot it like any named profile. The staged copy is a local,
# uncommitted file in the throwaway worktree (fine — it goes away on despawn).
if [[ -n "$BOOT_FILE" ]]; then
  if [[ -f "$WORKTREE/boot/$BOOT_FILE_ID.boot.json" ]]; then
    warn "--boot-file id '$BOOT_FILE_ID' shadows an existing boot/ profile in this worktree; using the provided file."
  fi
  cp "$BOOT_FILE" "$WORKTREE/boot/$BOOT_FILE_ID.boot.json"
  BOOT_PROFILE="$BOOT_FILE_ID"
  info "Staged --boot-file -> boot/$BOOT_FILE_ID.boot.json; booting profile '$BOOT_FILE_ID'."
fi

# --from: resolve the bootstrap pointer NOW (worktree exists) — stage-0 fetches ONLY the boot
# record out of the versioned git artifact (blobless clone, verified against the artifact's
# [[boot.records]] sha256) and writes it straight into this worktree's boot/. It is then booted
# like any named profile; the record's own `install` section git-installs its plugins in pre-boot
# (the full download-from-git experience). tap.boot_pointer is pure-stdlib so the host python3
# runs it venv-free; run it from $REPO so the module resolves. See spec-tap-boot-bootstrap.md.
if [[ -n "$FROM_POINTER" ]]; then
  cred_args=()
  [[ -n "$FROM_CREDENTIAL" ]] && cred_args=(--credential "$FROM_CREDENTIAL")
  info "Resolving --from pointer (stage-0 fetch): $FROM_POINTER"
  # ${cred_args[@]+…}: bash 3.2 (stock macOS) treats an EMPTY array expansion as unbound
  # under `set -u` and aborts — the +-guard expands to nothing instead of erroring.
  if ! STAGED_RECORD="$(cd "$REPO" && "$SCRIPT_DIR/py" -m tap.boot_pointer "$FROM_POINTER" ${cred_args[@]+"${cred_args[@]}"} --out "$WORKTREE/boot")"; then
    fail "--from: stage-0 fetch failed for pointer '$FROM_POINTER' (see boot-pointer error above)."
  fi
  BOOT_PROFILE="$(basename "$STAGED_RECORD" .boot.json)"
  info "Staged --from -> boot/$BOOT_PROFILE.boot.json; booting profile '$BOOT_PROFILE'."
fi

# --dev-plugins: derive a mixed editable+git workspace profile from the base profile.
# tap.dev_workspace (pure stdlib, host-runnable venv-free like tap.boot_pointer) resolves each
# named slug against the base profile's git install entry (the url/rev/credential authority),
# clones it editable into $WORKTREE/_dev-plugins/<slug>, flips that entry git->editable, and writes
# boot/<base>__dev.boot.json. We then boot that derived profile. See spec-dev-plugin-workspace.md.
#
# ORDERING (the --from / --boot-file compositions): this block runs AFTER both staging blocks
# above, so when a composition is given, $BOOT_PROFILE is already the staged record's id and the
# derivation reads $WORKTREE/boot/<id>.boot.json exactly as it reads a repo-local profile. Trust
# boundary: --from's digest verification happened at fetch time against the record as shipped;
# --boot-file is the trusted-local-file tier by its existing contract (no ceremony to bypass).
# Either way the derived __dev profile is a post-verification LOCAL mutation — identical in kind
# to the repo-local flow. Nothing new is trusted (req-dev-workspace-spawn-6/-7).
if [[ -n "$DEV_PLUGINS" ]]; then
  info "Deriving dev workspace: editable [$DEV_PLUGINS] over base profile '$BOOT_PROFILE'"
  if ! STAGED_DEV="$(cd "$REPO" && "$SCRIPT_DIR/py" -m tap.dev_workspace \
      --base-profile "$BOOT_PROFILE" --dev-plugins "$DEV_PLUGINS" --worktree "$WORKTREE")"; then
    fail "--dev-plugins: workspace derivation failed (see error above)."
  fi
  BOOT_PROFILE="$(basename "$STAGED_DEV" .boot.json)"
  info "Staged dev workspace -> boot/$BOOT_PROFILE.boot.json; booting profile '$BOOT_PROFILE'."
fi

# ============================================================================
# Step 2.9: Boot-profile preflight (fail fast, host-side)
#
# All three staging paths (--boot-file / --from / --dev-plugins) have run, so the
# effective profile's record must exist in this worktree's boot/ RIGHT NOW — for
# staged profiles the check passes trivially. Without this, pre-boot only
# discovers the absence inside the container, after the image pull, as a
# crash-looping TAP-ABORT (and the id is baked into .env.local, so every later
# `dc up` repeats it). A profile deliberately absent from core may be rehomed to
# its plugin repo (req-boot-bootstrap-samsite-rehome) — teach the pointer road
# instead of failing deep. This message is the shell twin of
# tap/boot_naming.py::profile_not_found_message (the one Python home of it,
# raised by both container-side readers) — shell cannot import it; edit in lockstep.
# ============================================================================
_boot_profile_effective="${BOOT_PROFILE:-core_dev}"
if [[ ! -f "$WORKTREE/boot/$_boot_profile_effective.boot.json" ]]; then
  # `|| true`: with set -euo pipefail, an empty boot/ would otherwise abort the
  # script on ls's status instead of reaching the fail message below. LC_ALL=C
  # keeps the ordering byte-wise, matching the Python twin's sorted().
  _available="$(cd "$WORKTREE/boot" 2>/dev/null && ls -1 ./*.boot.json 2>/dev/null | sed 's|^\./||; s|\.boot\.json$||' | LC_ALL=C sort | tr '\n' ',' | sed 's/,$//; s/,/, /g' || true)"
  fail "boot profile '$_boot_profile_effective' has no record at boot/$_boot_profile_effective.boot.json in this worktree.
Available in boot/: ${_available:-(none)}
If this profile was rehomed to its plugin repo (e.g. samsite, req-boot-bootstrap-samsite-rehome), boot it by pointer:
  $0 $SESSION_NAME cli --from 'git+https://github.com/<org>/tap-plugin-<slug>@<tag>#$_boot_profile_effective'
or stage a local record with --boot-file <path>. No containers were started."
fi

# ----------------------------------------------------------------------------
# Step 2.9b: Install-credential preflight (req-tap-plugin-arch-source-secret-7)
#
# The effective record's git sources may each DECLARE a source credential, and the
# declaration IS the requirement. Check the whole declared set against this host's
# secrets store now — offline, host-side, before the image pull — so an unprovisioned
# (or over-declared) credential is one verdict naming every credential, its consuming
# plugins, and both roads out, instead of the Nth pre-boot install dying in-container
# minutes later with a bare "not found". `tap.install_credentials` runs under bare
# python3 like the staging tools above, so there is no shell twin to drift: this is a
# CALL to the one derivation, not a copy of it.
#
# --dev-plugins already ran this check on the base record during derivation (a clone
# needs the credential host-side too), so for that path this is a cheap re-assert.
# ----------------------------------------------------------------------------
# Addressed by --profile/--boot-dir, not a path: the '<id>.boot.json' spelling stays
# inside tap/boot_naming.py rather than becoming a second shell twin of it.
if ! (cd "$REPO" && "$SCRIPT_DIR/py" -m tap.install_credentials \
    --profile "$_boot_profile_effective" --boot-dir "$WORKTREE/boot"); then
  fail "boot profile '$_boot_profile_effective' declares install credentials this host cannot satisfy (see above). No containers were started."
fi

# ============================================================================
# Step 3: Write .env.local
#
# Spec: req-dev-multisession-compose-parameterized — docker-compose.yml reads
#       COMPOSE_PROJECT_NAME, WEB_PORT, POSTGRES_PORT, TAP_GRID_ID from env.
#       req-dev-multisession-env-cascade — scripts/dc layers .env.local on top
#       of the checked-in .env so this per-worktree override file is the
#       standard way to differentiate sessions.
#       req-dev-multisession-browser-disambiguation — TAP_SESSION_LABEL drives
#       the page-title prefix and nav badge so browser tabs are distinguishable.
#       TAP_GRID_ID is freshly generated per session because each isolated
#       stack is logically a separate TAP installation.
# ============================================================================
bold "Step 3: Writing .env.local"
# uuid.uuid7 entered the stdlib in Python 3.14. The host's `python3` may be older
# (the Docker container is fine — that's 3.14+ — but we need the GRID_ID set
# before the container starts). Fall back to an inline RFC 9562 implementation
# so the script works on any Python 3.x host.
TAP_GRID_ID="$("$SCRIPT_DIR/py" - <<'PY'
import os, time, uuid
try:
    print(uuid.uuid7())
except AttributeError:
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0xFFF
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    val = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    print(uuid.UUID(int=val))
PY
)"
# TAP_BOOT_PROFILE names which boot/<id>.boot.json `manage.py boot` applies in Step 6.
# It is chosen explicitly per spawn via `--boot <profile>`; a plain spawn (no profile
# given) resolves to the `core_dev` profile (core + the core-suite fixtures) — the lean
# inner-loop baseline that reaches out to nothing.
# We write that RESOLVED id, never an empty value, so every session's config states
# what it actually runs and the container-side fallback never fires in normal
# operation. The peer default lives in docker/entrypoint.sh (BOOT_PROFILE_ID) as the
# safety net for non-spawn deployments — edit one, check the other.
# `core` is the zero-plugin product baseline; `core_ci` is core + the test fixtures. See
# specs/spec-tap-boot-v0.md (req-boot-minimal-baseline).
# TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE=false disables the pre-boot pre-migrate
# snapshot in dev worktrees (req-boot-snapshot-2): dev DBs reset freely, so the
# restore point is pure overhead. The env override wins over the profile's
# snapshot_before_migrate field; a skipped snapshot logs loud at container start.
# Prod/customer standups OMIT this line so the snapshot defaults on.
# TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS=true builds the session's new, empty database
# from the models and records every migration as applied (req-boot-schema-from-models,
# tap#1258): seconds instead of replaying every migration. A database that already holds
# a schema is migrated normally. Prod/customer standups OMIT it, so the default (false)
# keeps the real migrations there.
cat > .env.local <<EOF
COMPOSE_PROJECT_NAME=tap_$SESSION_NAME
WEB_PORT=$WEB_PORT
POSTGRES_PORT=$POSTGRES_PORT
TAP_GRID_ID=$TAP_GRID_ID
TAP_SESSION_LABEL=$SESSION_NAME
TAP_BOOT_PROFILE=${BOOT_PROFILE:-core_dev}
TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE=false
TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS=true
# No proxy stands in front of a session stack (req-tap-serving-proxy-6): stated, not inherited.
TAP_TRUSTED_PROXY_COUNT=0
# Dev sessions track main's tip; a plain (non-session) docker compose up gets the
# release pinned in .env. Both refs are written in full BECAUSE overriding TAP_VERSION
# here would silently do nothing — .env interpolates its image refs before this file
# is read (see the warning in .env).
TAP_WEB_IMAGE=ghcr.io/unified-systems-com/tap-web:latest
TAP_DB_IMAGE=ghcr.io/unified-systems-com/tap-db:latest
EOF
tap_engine_persist "$WORKTREE/.env.local"
info "Wrote $WORKTREE/.env.local (gitignored)."

# ============================================================================
# Step 3.5: Provision the tap_secrets/ bind-mount target
#
# Spec: req-tap-cares-secrets-files in tap_cares/specs/spec-tap-cares-secrets.md.
#       docker-compose.yml bind-mounts ./tap_secrets:/run/tap-secrets:ro into
#       the web container. Without this step, Docker auto-creates that host
#       directory at `dc up` time as root, blocking the operator from dropping
#       *.secret.json files in without sudo.
#
#       If $HOME/tap-secrets/ exists on the host, symlink the worktree's
#       tap_secrets to it so one shared secrets directory feeds every session.
#       Otherwise create an empty per-session directory; the tap-cares loader
#       no-ops cleanly when the root is empty.
# ============================================================================
bold "Step 3.5: Provisioning tap_secrets/ bind-mount target"
SHARED_SECRETS="$HOME/tap-secrets"
if [[ -d "$SHARED_SECRETS" ]]; then
  ln -s "$SHARED_SECRETS" "$WORKTREE/tap_secrets"
  info "Linked $WORKTREE/tap_secrets -> $SHARED_SECRETS (shared across sessions)."
else
  mkdir -p "$WORKTREE/tap_secrets"
  info "Created empty $WORKTREE/tap_secrets/ (per-session)."
  info "Tip: 'mkdir $SHARED_SECRETS' to share one secrets directory across all sessions."
fi

# ============================================================================
# Step 3.6: Wire project-internal skills into .claude/skills/
#
# Each <app>/skills/<skill-name>/SKILL.md becomes a harness-invocable slash
# command by being symlinked into <worktree>/.claude/skills/. Without this
# step the in-tree skills (build-gryphon-capability, add-page, etc.) are
# just markdown discipline docs the agent has to read and follow manually.
#
# The symlink farm is per-worktree and gitignored; never pollutes the user's
# global ~/.claude/skills/ namespace. Regenerator is idempotent and can be
# re-run anywhere by hand (`scripts/wire-skills.sh`) — useful after adding a
# new skill mid-session.
# ============================================================================
bold "Step 3.6: Wiring project-internal skills into .claude/skills/"
"$WORKTREE/scripts/wire-skills.sh"

# --lite stops HERE — everything above is real (a real worktree, a real
# .env.local, real secrets wiring); everything from Step 4 on (a running
# stack) is deferred to 'scripts/promote-lite-session.sh', which is the ELSE
# branch below reached on a later, separate invocation.
if [[ "$LITE" -eq 1 ]]; then
  BOOT_PROFILE_EFFECTIVE="${BOOT_PROFILE:-core_dev}"
  cat > "$WORKTREE/.lite-session" <<EOF
# Written by spawn-session.sh --lite; read by --promote
# (scripts/promote-lite-session.sh). Removed only once a promote SUCCEEDS
# (health gate passed), so a failed promote can just be retried. Deleting
# this file by hand does not finish the spawn — it just makes a future
# --promote refuse this worktree; use promote-lite-session.sh to actually
# finish it. Only two keys are ever read from this file (BOOT_PROFILE_EFFECTIVE,
# LAUNCH_TARGET) — anything else added here is refused, not executed; this
# file is parsed as data, never sourced as shell.
BOOT_PROFILE_EFFECTIVE=$BOOT_PROFILE_EFFECTIVE
LAUNCH_TARGET=$LAUNCH_TARGET
EOF
  trap - EXIT  # Disarm failure trap on success — this IS success, for a lite spawn.
  echo
  bold "Done — lite session '$SESSION_NAME' is ready. No containers running."
  echo
  info "Worktree:      $WORKTREE"
  info "Boot profile:  $BOOT_PROFILE_EFFECTIVE (staged; boots when you promote)"
  echo
  info "Boot a real stack on this worktree whenever you want one:"
  info "  scripts/promote-lite-session.sh $SESSION_NAME"
  echo
  # Same three cases as the full spawn's own launch step below, deliberately
  # not shared: there are no URLs/credentials to show yet, so the messaging
  # differs even though the case values don't.
  case "$LAUNCH_TARGET" in
    cli)
      bold "Launching Claude Code in $WORKTREE..."
      cd "$WORKTREE"
      exec claude -n "$SESSION_NAME"
      ;;
    codex)
      bold "Opening $WORKTREE in Codex..."
      codex app "$WORKTREE"
      ;;
    vscode)
      bold "Opening $WORKTREE in VS Code..."
      if command -v code >/dev/null 2>&1; then
        code "$WORKTREE"
      elif [[ "$(uname)" == "Darwin" ]]; then
        open -a "Visual Studio Code" "$WORKTREE"
      else
        warn "No 'code' CLI on PATH — open $WORKTREE in your editor manually."
      fi
      ;;
  esac
  exit 0
fi

else
  # ==========================================================================
  # --promote: finish an existing --lite worktree. Everything Steps 0.1-3.6
  # did for a normal spawn is already done; this does only what's left —
  # allocate the band --lite deferred, patch it into .env.local, then fall
  # into Step 4 exactly like a normal (non-lite) spawn would.
  # ==========================================================================
  # Same name grammar Step 1 (line ~596) enforces for a normal spawn — that
  # check lives inside the block this branch skips, so it has to be asserted
  # here too. Without it the name is pasted straight into a filesystem path,
  # where `../` selects a different directory entirely, and into the
  # line-delimited registry row, where whitespace or a newline corrupts the
  # file.
  [[ "$PROMOTE_NAME" =~ ^[a-z][a-z0-9_-]*$ ]] || fail "--promote: session name must be lowercase, start with a letter, and contain only letters/digits/_/- (got: '$PROMOTE_NAME')."
  [[ "$PROMOTE_NAME" != "default" ]] || fail "--promote: 'default' is reserved for the primary stack."

  WORKTREE="${WORKTREE_BASE:-$HOME/tap-sessions}/$PROMOTE_NAME"
  [[ -d "$WORKTREE" ]] || fail "--promote: no worktree at $WORKTREE. Check the name, or run 'scripts/lite-spawn.sh $PROMOTE_NAME' first."
  [[ -f "$WORKTREE/.lite-session" ]] \
    || fail "--promote: $WORKTREE exists but has no .lite-session marker — it is either already a fully spawned session, or was never created with --lite. Nothing to promote."

  SESSION_NAME="$PROMOTE_NAME"   # arms the on_failure recovery hint from here on
  cd "$WORKTREE"

  # Step 0.1 is skipped here, so the engine is chosen here — and a lite session created on
  # Podman keeps its recorded socket (.env.local) even if Docker has since come up.
  tap_engine_select "$WORKTREE"

  # Step 0.1 (host readiness) is skipped in this branch, but allocate_port_band
  # below has the exact same lsof dependency Step 0.1 enforces for a normal
  # spawn (a missing lsof makes port_in_use silently return "not in use" for
  # everything, and the allocator hands out a band something else is already
  # listening on) — re-assert it here rather than trust that nothing changed
  # on the host since the lite spawn.
  command -v lsof >/dev/null 2>&1 || fail "lsof not found — the port-band probe depends on it (same check Step 0.1 runs for a normal spawn). Install it and re-run --promote."

  # Step 4's messaging reads FIRST_RUN (Step 0.1, skipped here); a lite session
  # promoting means a spawn already succeeded on this host, so there is no
  # "first download ever" framing left to give — always false is the correct
  # answer here, not just a stand-in for a check we're skipping.
  FIRST_RUN=0

  # The marker is script-written, but the worktree sits around between --lite
  # and --promote specifically so it can be edited (that's the whole point) —
  # so it is NOT trusted the way the script's own writes normally are. Parsed
  # as plain data, one known key at a time, never sourced: sourcing would
  # execute anything later written into this file as shell code, with this
  # promoting user's Docker and secrets access. An unrecognized line is
  # refused, never executed.
  BOOT_PROFILE_EFFECTIVE=""
  LAUNCH_TARGET=""
  while IFS='=' read -r _lite_key _lite_val; do
    case "$_lite_key" in
      ""|\#*) continue ;;
      BOOT_PROFILE_EFFECTIVE) BOOT_PROFILE_EFFECTIVE="$_lite_val" ;;
      LAUNCH_TARGET) LAUNCH_TARGET="$_lite_val" ;;
      *) fail "--promote: $WORKTREE/.lite-session has an unrecognized line ('$_lite_key=$_lite_val') — refusing to promote a marker that doesn't match what --lite writes. If you edited this file by hand, restore it or despawn and lite-spawn again." ;;
    esac
  done < "$WORKTREE/.lite-session"
  [[ -n "$BOOT_PROFILE_EFFECTIVE" ]] || fail "--promote: $WORKTREE/.lite-session is malformed (no BOOT_PROFILE_EFFECTIVE). Despawn and lite-spawn again."
  BOOT_PROFILE="$BOOT_PROFILE_EFFECTIVE"

  # Deliberately $HOME, not WORKTREE_BASE — the identical assignment Step 1
  # makes (line ~564) for a normal spawn. The registry tracks PORT OCCUPANCY
  # on this host, which is the right collision domain no matter where the
  # worktree directory itself lives: a WORKTREE_BASE-relocated session still
  # binds real host ports. despawn-session.sh resolves it the same way, so
  # append and remove stay symmetric.
  REGISTRY="$HOME/tap-sessions/.registry"
  mkdir -p "$HOME/tap-sessions"
  if [[ ! -f "$REGISTRY" ]]; then
    cat > "$REGISTRY" <<'REGEOF'
# TAP multi-session dev environment registry (per-machine, line-delimited).
# Each non-comment row records a live session: name web db branch spawned
# Spawn appends; despawn removes. See specs/spec-dev-multisession.md.
REGEOF
  fi

  # The real allocation, for real this time — the whole reason --lite deferred it.
  allocate_port_band

  # Patch the two placeholder lines .env.local was written with (the LITE
  # branch above, at Step 3) rather than regenerate the file — everything
  # else in it (TAP_GRID_ID, the boot profile, the snapshot override) was
  # already correct and must not change identity mid-lifecycle. -i.bak is the
  # portable form of in-place sed across BSD (macOS) and GNU (Linux) seds.
  sed -i.bak \
    -e "s/^WEB_PORT=.*/WEB_PORT=$WEB_PORT/" \
    -e "s/^POSTGRES_PORT=.*/POSTGRES_PORT=$POSTGRES_PORT/" \
    "$WORKTREE/.env.local"
  rm -f "$WORKTREE/.env.local.bak"

  # sed exits 0 whether or not it matched anything, and this worktree is
  # editable by design between --lite and --promote — so a deleted or renamed
  # port line would sail through and leave the stack running on ports the
  # registry does not describe. Assert the file now says exactly what was
  # allocated. (Same editable-worktree reasoning as the marker parse above.)
  for _pair in "WEB_PORT=$WEB_PORT" "POSTGRES_PORT=$POSTGRES_PORT"; do
    [[ "$(grep -c "^${_pair}$" "$WORKTREE/.env.local")" == "1" ]] \
      || fail "--promote: $WORKTREE/.env.local does not carry exactly one '${_pair}' line after patching — it was edited into a shape this can't safely finish. Inspect it, or despawn and lite-spawn again."
  done
  info "Patched $WORKTREE/.env.local with the allocated band."

  # The marker stays until Step 4 actually succeeds (removed at the Final/
  # registry-append step below, not here). Removing it this early means a
  # Step 4 failure (a bad image pull, a failed boot, a failed health gate)
  # leaves the worktree neither lite (no marker) nor fully spawned (no
  # registry row), and a retry of --promote would refuse it for lacking the
  # marker it needs. Leaving it in place makes a retry just work.

  make_logs_dir "$WORKTREE"
  SPAWN_LOG="$WORKTREE/logs/spawn.log"
  : > "$SPAWN_LOG"
  info "Capturing verbose standup output to $SPAWN_LOG"

  info "Promoting lite session '$SESSION_NAME' — booting profile '$BOOT_PROFILE_EFFECTIVE'."
fi

# ============================================================================
# Step 4: Build & start the Docker stack
#
# Spec: req-dev-multisession-env-cascade — must invoke compose via scripts/dc
#       (not bare docker compose) so .env.local is layered correctly and the
#       per-session port band actually takes effect.
# ============================================================================
bold "Step 4: Pulling images and starting Docker stack"
info "Pull-first: the published tap-web/tap-db images (GHCR, anonymous) carry the toolchain"
info "and a pre-compiled wheel cache, so no local compile. Falls back to a local build when the"
info "pull fails (offline, or the image is not yet published)."
if [[ "$FIRST_RUN" -eq 1 ]]; then
  info "First spawn on this host: the image download is the long-ish step (one-time; later"
  info "spawns reuse it). The offline/unpublished fallback builds locally instead — that"
  info "slow path compiles FIPS OpenSSL + the Python closure and can take 10-20 minutes."
fi
PULL_OK=1
run_quiet "Pulling published images (GHCR)" scripts/dc pull web db || PULL_OK=0
if [[ "$PULL_OK" -eq 0 ]]; then
  # The base compose file is pull-only (docker-compose.build.yml); `up` no
  # longer falls back to building on its own, so the offline/unpublished
  # path builds EXPLICITLY here — still loud, still the slow path.
  warn "Pull failed — building images locally (the slow path)."
  run_quiet "Building images locally (pull-fallback)" scripts/dc build web db
else
  # A pull that re-points `:latest` is the exact moment the previous digest
  # becomes an untagged leftover; nothing else in the lifecycle reclaimed it
  # (tap#271 — Docker.raw ratcheted to ~88GiB). Best-effort: a hygiene failure
  # never blocks a spawn — so it runs directly (not via run_quiet, whose red
  # FAILED status would misreport a non-blocking hygiene miss); its output is
  # a handful of lines.
  info "Reclaiming superseded images (scripts/prune-images) ..."
  scripts/prune-images || warn "prune-images returned non-zero (best-effort; run scripts/prune-images by hand)"
fi
run_quiet "Starting containers" scripts/dc up -d

# ============================================================================
# Step 5: Wait for the entrypoint to finish initial setup
#
# `dc up -d` returns the moment PID 1 (entrypoint.sh) starts, but the entrypoint
# is still running `uv sync` (slow on first run — populates the named-volume
# uv cache and container venv) and then `migrate`. Running another
# `dc exec uv run ...` here would race those processes and one of them gets
# SIGKILL'd by the lock contention (this caused exit 137 errors all day).
#
# Instead, poll for runserver readiness — once Django responds on port 8000
# inside the container, we know uv sync + migrate are both done. Migrate is
# already applied by the entrypoint, so we don't re-run it here.
# ============================================================================
# --- standup death detection (req-boot-abort-signal) -------------------------
# The standup pipeline emits `TAP-ABORT: <domain>: <reason>` into the web container
# log the instant it gives up (tap.logging.abort() for the Python steps, the
# entrypoint's emit_abort for its bash steps). These two checks let ANY spawn phase
# fail fast on "something died" — with the reason and a diagnosis pointer — instead
# of hanging on a poll or dying under `set -e` with only the generic recovery trap.
# Reused by Step 5 (readiness wait) and Step 6 (bootloader).

# Fail with the ABORT reason if the standup emitted the signal. Returns 0 (no-op)
# when there is none, so it is safe to call speculatively after any phase.
abort_check() {
  local line
  line="$(scripts/dc logs web 2>&1 | grep -a 'TAP-ABORT:' | tail -n1 || true)"
  [[ -z "$line" ]] && return 0
  fail "Standup ABORTED (fast-fail).
    Reason: ${line#*TAP-ABORT: }
    Diagnose: the /diagnose-failed-session-spawn skill, or: scripts/dc logs web  (in $WORKTREE)"
}

# Fail if the web container has died / is crash-looping — a dead entrypoint never
# becomes 'ready', and `exec` into a stopped container just reads as 'not ready
# yet', so without this an exited container polls to the timeout. Prefers the
# specific ABORT reason when one was emitted.
web_container_dead_check() {
  local state
  state="$(scripts/dc ps --all --format '{{.State}}' web 2>/dev/null | head -n1 || true)"
  case "$state" in
    exited|dead|restarting)
      abort_check
      fail "The web container is not running (state=${state}) — standup crashed before serving.
    Diagnose: the /diagnose-failed-session-spawn skill, or: scripts/dc logs web  (in $WORKTREE)" ;;
  esac
}

bold "Step 5: Waiting for entrypoint (uv sync + migrate + gunicorn)"
info "First-time uv sync downloads ~50MB of wheels — typically 1-3 minutes."
# Readiness backstops. The PRIMARY hang trigger is STALL DETECTION: a healthy
# entrypoint streams log output continuously (cache seed, uv sync, plugin
# installs, migrations), so "no new web-log output for STALL_TIMEOUT" is the
# real signal — wall-clock alone cannot distinguish slow from stuck (observed
# 2026-08-09: a loaded host ran a HEALTHY migrate straight past the old 600s
# wall-clock while streaming the whole time). The wall-clock ceiling remains
# only as the outer safety bound, sized by which Step 4 path ran: the warm
# pull-first path still legitimately runs minutes (a samsite-class pre-boot
# git-installs 11 plugins; a loaded host stretches everything), and the
# local-build fallback adds the FIPS delta source compile (~4m30s for a
# cryptography bump alone).
STALL_TIMEOUT=120
if [[ "${PULL_OK:-1}" -eq 1 ]]; then
  WAIT_TIMEOUT=600   # warm path: published images + seeded wheel cache
else
  WAIT_TIMEOUT=900   # fallback local build: stale/absent seed re-pays the compile
fi
WAIT_START=$(date +%s)
LAST_LOG_SIZE=0
LAST_PROGRESS=$WAIT_START
while true; do
  # Fatal-standup fast-paths (before the readiness probe, which would otherwise
  # poll a dead/aborted container to the timeout — the 300s black-box this replaces,
  # e.g. a core->plugin-dep import leak crashing `migrate`):
  abort_check                 # (a) an emitted TAP-ABORT signal → fail with the reason
  web_container_dead_check    # (b) the container exited / is crash-looping → fail

  # (c) Readiness. Use Python's urllib (always present — the base image is
  #     python:3.14-slim, which doesn't ship curl). The check passes if anything
  #     HTTP responds at all — the goal is "is the web server listening?", not "does
  #     the page load cleanly?". 500s are fine here; we just need to know uv sync +
  #     migrate finished and the server bound the port. Deliberately says nothing
  #     about WHICH server: the probe survived the runserver -> gunicorn swap
  #     unedited, and req-tap-serving-readiness-1 is why it must keep doing so.
  if scripts/dc exec -T web python -c "
import urllib.request, sys
try:
    # timeout=10, NOT 2: a timeout counts as 'not listening', and under heavy
    # host load (multiple stacks + CI lanes on one machine) a HEALTHY dev
    # server can exceed 2s per request — observed 2026-08-09: two lean-boot
    # gate reds with a fully-booted container failing this probe for 600s.
    # Responsiveness is governed by the 3s poll cadence, not this ceiling.
    urllib.request.urlopen('http://localhost:8000/admin/', timeout=10)
    sys.exit(0)
except urllib.error.HTTPError:
    sys.exit(0)  # 4xx/5xx from a real server is still 'listening'
except Exception:
    sys.exit(1)  # connection refused / not listening yet
" 2>/dev/null; then
    info "Web is responding."
    break
  fi
  # Stall detection: track web-log growth; a healthy entrypoint streams, a hang
  # goes silent. Byte count via wc -c — cheap, and monotonic while logs append.
  NOW=$(date +%s)
  LOG_SIZE=$(scripts/dc logs web 2>&1 | wc -c | tr -d ' ')
  if [[ "$LOG_SIZE" -gt "$LAST_LOG_SIZE" ]]; then
    LAST_LOG_SIZE=$LOG_SIZE
    LAST_PROGRESS=$NOW
  fi
  STALLED_FOR=$(( NOW - LAST_PROGRESS ))
  if [[ $STALLED_FOR -gt $STALL_TIMEOUT ]]; then
    fail "Entrypoint STALLED: no new web-log output for ${STALL_TIMEOUT}s (waited $((NOW - WAIT_START))s total, no ABORT signal).
    The container is up but silent — a genuine hang, not a slow healthy boot.
    Inspect: scripts/dc logs web  (in $WORKTREE). Diagnose: the /diagnose-failed-session-spawn skill."
  fi
  elapsed=$(( NOW - WAIT_START ))
  if [[ $elapsed -gt $WAIT_TIMEOUT ]]; then
    fail "Web did not become ready in the ${WAIT_TIMEOUT}s ceiling (log was still progressing ${STALLED_FOR}s ago; no ABORT signal).
    A loaded host can stretch a healthy boot past the ceiling — check 'scripts/dc logs web' in $WORKTREE:
    if the entrypoint is still advancing, let it finish and run the tail steps manually (see the diagnose skill's backstop-timeout signature)."
  fi
  printf "    waiting... %ds (log progress %ds ago)   \r" "$elapsed" "$STALLED_FOR"
  sleep 3
done
echo

# ============================================================================
# Step 6: Stand the instance up via the bootloader
#
# spawn's job ends at "hand a fresh DB + running container to the bootloader."
# `manage.py boot --profile <id>` owns the standup contract — phases, ordering,
# auth, plugin seeding, collectors — and is the SAME path in dev and customer
# environments (req-boot-spawn-bridge). Do NOT re-describe boot's phases here;
# they live in spec-tap-boot-v0.md. (Migrations + the cache table already ran in
# the entrypoint — schema preconditions, not boot phases.)
#
# What spawn legitimately owns at this step is dev-env-specific: resolving the
# admin password and exposing it through the .dev-credentials interface. boot's
# auth phase creates the admin from the DJANGO_SUPERUSER_* env this step supplies
# (req-tap-auth-local-5); spawn just sources the password and passes it.
#
# Admin password resolution (req-dev-multisession-admin-bootstrap):
# TAP_DEV_ADMIN_PASSWORD → macOS Keychain (tap-dev-default/admin) → random. The
# resolved password is written to .dev-credentials (gitignored) — the runtime
# interface the attached Claude / developer reads on demand.
#
# Profile default: the explicit `--boot` profile if given, else `core_dev`
# (core + grid_fixtures) — a plain spawn stands up the lean inner-loop baseline
# and reaches out to nothing.
# ============================================================================
bold "Step 6: Standing the instance up (manage.py boot)"

BOOT_PROFILE_EFFECTIVE="${BOOT_PROFILE:-core_dev}"

# Resolution order matches req-dev-multisession-admin-bootstrap.
# (--admin-password CLI flag isn't supported in v1; add later if needed.)
ADMIN_PASSWORD=""
if [[ -n "${TAP_DEV_ADMIN_PASSWORD:-}" ]]; then
  ADMIN_PASSWORD="$TAP_DEV_ADMIN_PASSWORD"
  info "Admin password source: \$TAP_DEV_ADMIN_PASSWORD"
elif [[ "$(uname)" == "Darwin" ]] && ADMIN_PASSWORD="$(security find-generic-password -s tap-dev-default -a admin -w 2>/dev/null)" && [[ -n "$ADMIN_PASSWORD" ]]; then
  info "Admin password source: macOS Keychain (tap-dev-default)"
else
  ADMIN_PASSWORD="$("$SCRIPT_DIR/py" -c 'import secrets; print(secrets.token_urlsafe(18))')"
  info "Admin password source: random (fresh per session)"
fi

ADMIN_EMAIL="admin@$SESSION_NAME.tap.localhost"

# .dev-credentials holds the admin password in plaintext, so it is owner-only (0600)
# from its first byte (req-dev-multisession-admin-bootstrap-7): written to a mktemp
# file (created 0600; the chmod states it rather than trusting mktemp), then moved
# over any older copy, which also replaces an earlier, wider-mode file.
# BEGIN dev-credentials write
# `mv -f tmp .dev-credentials` onto an existing directory moves the file INTO it and reports success, and
# onto a symlink it replaces the link, not what the caller expects. Refuse before anything is written.
if [[ -L .dev-credentials || ( -e .dev-credentials && ! -f .dev-credentials ) ]]; then
  echo "spawn-session: .dev-credentials exists and is not a regular file (a directory or a symlink); remove it and spawn again" >&2
  exit 1
fi
CREDS_TMP="$(mktemp .dev-credentials.XXXXXX)"
chmod 600 "$CREDS_TMP"
cat > "$CREDS_TMP" <<EOF
DJANGO_SUPERUSER_USERNAME=admin
DJANGO_SUPERUSER_PASSWORD=$ADMIN_PASSWORD
DJANGO_SUPERUSER_EMAIL=$ADMIN_EMAIL
SESSION_NAME=$SESSION_NAME
GENERATED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF
mv -f "$CREDS_TMP" .dev-credentials
# END dev-credentials write

info "Booting with profile '$BOOT_PROFILE_EFFECTIVE'."
# The bootloader emits `TAP-ABORT: boot: <reason>` on a fatal population/auth
# failure (req-boot-abort-signal). Guard the exec so that surfaces as a clean
# fast-fail with the reason + diagnosis pointer, rather than a bare `set -e` death
# into the generic recovery trap.
#
# Presentation (req-boot-obs-spawn-presentation): the full boot output is
# captured to $SPAWN_LOG; the terminal streams only boot's own section/step
# status lines (phases, [seed-plugin]/[fire-collector] OK/FAILED) so failures —
# including the load-bearing `FAILED —` line and TAP-ABORT — stay visible live.
BOOT_CMD=(scripts/dc exec -T
  -e DJANGO_SUPERUSER_USERNAME=admin
  -e DJANGO_SUPERUSER_PASSWORD="$ADMIN_PASSWORD"
  -e DJANGO_SUPERUSER_EMAIL="$ADMIN_EMAIL"
  web uv run python manage.py boot --profile "$BOOT_PROFILE_EFFECTIVE")
BOOT_RC=0
if [[ -n "${TAP_SPAWN_VERBOSE:-}" ]]; then
  "${BOOT_CMD[@]}" || BOOT_RC=$?
else
  printf '\n===> manage.py boot --profile %s\n' "$BOOT_PROFILE_EFFECTIVE" >>"$SPAWN_LOG"
  # pipefail: the pipeline's status is boot's own exit code (tee and the filter
  # both succeed), captured without tripping set -e.
  "${BOOT_CMD[@]}" 2>&1 | tee -a "$SPAWN_LOG" | boot_status_filter || BOOT_RC=$?
fi
if (( BOOT_RC != 0 )); then
  abort_check   # surface the specific TAP-ABORT: boot reason if one was emitted
  fail "manage.py boot failed (profile '$BOOT_PROFILE_EFFECTIVE').
    Boot record:  $WORKTREE/logs/boot/latest.boot-record.json (structured outcome + failing checks)
    Transcript:   $SPAWN_LOG (also: scripts/dc logs web, in $WORKTREE)
    Diagnose: the /diagnose-failed-session-spawn skill."
fi

info "Instance booted via manage.py boot. Credentials saved to $WORKTREE/.dev-credentials (gitignored)."

# ============================================================================
# Step 6.4: Dev passkey — register once, replay forever (req-tap-auth-passkey-dev-bootstrap)
#
# All the logic lives in `manage.py bootstrap_dev_passkey` (req-…-dev-bootstrap-9); this
# step is a CALLER, not a second implementation. It asks the command for the state, then
# does the two things only the host can do:
#
#   * decide whether a human is present. `docker compose exec -T` strips the TTY, so an
#     isatty() check inside the container would answer for the wrong process. We test
#     `[[ -t 0 ]]` here and only then pass --wait (req-…-dev-bootstrap-13) — CI, gate-lean,
#     and throwaway stacks never block on a browser that isn't there.
#   * place the record. /run/tap-secrets is mounted read-only into the container on purpose
#     (that mount is an integrity control for a file whose integrity is load-bearing), so
#     the command EMITS and we write. Atomically: temp file + mv + chmod 600, never a bare
#     `>` redirect, which truncates its target before the command runs and leaves a
#     zero-byte record behind (req-…-dev-bootstrap-12).
#
# Fail-open by design: any refusal or failure here falls back to the Step 6 password bridge
# rather than aborting the spawn. Runs AFTER boot so sync_auth has provisioned tap_admin.
# ============================================================================
DEV_PASSKEY_RECORD_HOST="$WORKTREE/tap_secrets/dev-passkey/admin.dev-passkey.json"
bold "Step 6.4: Dev passkey"

# --json is side-effect-free and always exits 0; stdout carries only the state object.
PASSKEY_STATE_JSON="$(scripts/dc exec -T web uv run python manage.py bootstrap_dev_passkey \
  --json --profile "$BOOT_PROFILE_EFFECTIVE" 2>/dev/null || echo '{}')"
PASSKEY_STATE="$(printf '%s' "$PASSKEY_STATE_JSON" | "$SCRIPT_DIR/py" -c \
  'import json,sys; print(json.load(sys.stdin).get("state","unknown"))' 2>/dev/null || echo unknown)"

case "$PASSKEY_STATE" in
  ready)
    if scripts/dc exec -T web uv run python manage.py bootstrap_dev_passkey \
        --import --profile "$BOOT_PROFILE_EFFECTIVE"; then
      info "Dev passkey bound to admin. Log in at http://localhost:$WEB_PORT/ with your passkey."
    else
      info "Dev passkey import failed — continuing with the password bridge. See the output above."
    fi
    ;;
  needs_registration)
    if [[ -t 0 ]]; then
      info "No dev passkey yet. Registering one now — this is a ONE-TIME step; every future"
      info "spawn will bind it automatically with no re-registration."
      mkdir -p "$(dirname "$DEV_PASSKEY_RECORD_HOST")"
      RECORD_TMP="$(mktemp "${DEV_PASSKEY_RECORD_HOST}.XXXXXX")"
      # stdout -> the temp record; the secret-bearing enrollment link stays on stderr.
      if scripts/dc exec -T web uv run python manage.py bootstrap_dev_passkey \
          --register --wait --emit-record --profile "$BOOT_PROFILE_EFFECTIVE" \
          --base-url "http://localhost:$WEB_PORT" > "$RECORD_TMP"; then
        chmod 600 "$RECORD_TMP"
        mv -f "$RECORD_TMP" "$DEV_PASSKEY_RECORD_HOST"   # atomic: never a partial record
        info "Dev passkey saved to $DEV_PASSKEY_RECORD_HOST (0600). Future spawns are zero-touch."
      else
        rm -f "$RECORD_TMP"
        info "Passkey registration did not complete — continuing with the password bridge."
        info "  Re-run any time: scripts/dc exec web uv run python manage.py bootstrap_dev_passkey --register --wait"
      fi
    else
      info "No dev passkey record at $DEV_PASSKEY_RECORD_HOST — skipping (password bridge only)."
      info "  To enable one-gesture passkey login on every future spawn, run this from a terminal:"
      info "  scripts/spawn-session.sh … (interactive), or register manually:"
      info "  scripts/dc exec web uv run python manage.py bootstrap_dev_passkey --register --wait"
    fi
    ;;
  not_dev)
    info "Profile '$BOOT_PROFILE_EFFECTIVE' is not 'dev_local' — dev passkey onboarding refused (fail closed)."
    ;;
  *)
    info "Could not resolve dev passkey state — continuing with the password bridge."
    ;;
esac

# ============================================================================
# Step 6.5: Functional health gate (manage.py health)
#
# The Step 5 wait only proves runserver is LISTENING — it accepts any HTTP
# response, 5xx included, as "ready". That blindness is exactly what let the
# tap_cache latent-provisioning fault ship a "successful" spawn that 500s on
# first cache access. After boot, gate on the in-process health service via the
# CLI: `manage.py health` runs a live db + cache (set/get round-trip) + queue +
# secrets probe and exits non-zero when a critical backend is broken. This is
# the network-free exec gate (req-tap-health-exposure-2) that replaced the
# unauthenticated /healthz endpoint (req-tap-health-exposure-4). See
# specs/spec-tap-health-v0.md and docs/aar/2026-06-26-tap-cache-latent-provisioning.md.
# ============================================================================
bold "Step 6.5: Gating on instance health (manage.py health)"
# The probe JSON is captured to $SPAWN_LOG either way; it is printed to the
# terminal only on failure (where it is the evidence naming the broken probe)
# or under TAP_SPAWN_VERBOSE=1.
HEALTH_RC=0
HEALTH_JSON="$(scripts/dc exec -T web uv run python manage.py health --set readiness --json 2>>"$SPAWN_LOG")" || HEALTH_RC=$?
printf '\n===> manage.py health --set readiness --json\n%s\n' "$HEALTH_JSON" >>"$SPAWN_LOG"
if (( HEALTH_RC == 0 )); then
  if [[ -n "${TAP_SPAWN_VERBOSE:-}" ]]; then printf '%s\n' "$HEALTH_JSON"; fi
  info "Instance is healthy (db + cache + queue + secrets probes passed)."
else
  printf '%s\n' "$HEALTH_JSON"
  fail "Instance booted but health is UNHEALTHY — a critical backend (db/cache/secrets) is broken.
    The report JSON above names the failing probe (status + code). Inspect logs:
      scripts/dc logs web
    (in $WORKTREE). Do NOT treat this session as usable until 'manage.py health --set readiness' passes."
fi

# ============================================================================
# Final: record the session in the registry
#
# Spec: req-dev-multisession-port-registry — registry is the canonical record
#       of live sessions. Append-on-success means partial spawns leave no
#       row; the band stays "free" for the next attempt to retry the same
#       name. (Trade-off: two simultaneous spawns could race on band
#       allocation. Genuinely rare; not worth a lock for v1.)
# ============================================================================
SPAWNED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "$SESSION_NAME $WEB_PORT $POSTGRES_PORT session/$SESSION_NAME $SPAWNED_AT" >> "$REGISTRY"

# A promoted lite session is no longer lite exactly here — the same
# append-on-success point as the registry row above, not earlier: everything
# through the health gate has now actually succeeded. `-f` no-ops for a
# normal (never-lite) spawn, which never had a marker to remove.
rm -f "$WORKTREE/.lite-session"

# ============================================================================
# Done — print URLs, credentials, and attach instructions
#
# Spec: req-dev-multisession-browser-disambiguation — the labeled URL uses the
#       *.localhost subdomain pattern (RFC 6761 native browser resolution to
#       127.0.0.1) so the address bar tells the developer which session they're
#       in. The direct localhost:<port> URL leads: it is the ONLY origin passkey
#       sign-in works on — browsers refuse RP-ID "localhost" from a *.localhost
#       subdomain, and the ceremony origin is pinned exactly
#       (req-tap-auth-passkey-rollout-6). The labeled URL is an address-bar
#       label, and its cookie realm is separate from Direct's.
# ============================================================================
trap - EXIT  # Disarm failure trap on success.

echo
bold "Done — session '$SESSION_NAME' is ready."
echo
info "URLs"
info "  Direct:    http://localhost:$WEB_PORT/  <- sign in HERE (passkeys refuse other origins)"
info "  Labeled:   http://$SESSION_NAME.tap.localhost:$WEB_PORT/  (address-bar label only)"
info "  Admin URL: http://localhost:$WEB_PORT/admin/  (only if the boot profile sets web.django_admin_enabled, as core_dev does)"
echo
info "Admin credentials"
info "  Username:  admin"
info "  Password:  (saved to .dev-credentials — never printed to stdout)"
info "  File:      $WORKTREE/.dev-credentials"
info "  Read with: cat '$WORKTREE/.dev-credentials'"
echo
info "Standup transcript"
info "  Captured:  $WORKTREE/logs/spawn.log (full docker/boot/health output; TAP_SPAWN_VERBOSE=1 streams instead)"
echo
info "Secrets mount (tap-cares runtime secrets)"
if [[ -L "$WORKTREE/tap_secrets" ]]; then
  info "  Host path: $WORKTREE/tap_secrets -> $(readlink "$WORKTREE/tap_secrets")"
else
  info "  Host path: $WORKTREE/tap_secrets/"
fi
info "  Container: /run/tap-secrets (read-only)"
info "  Drop:      <key>.secret.json  (see tap_cares/specs/spec-tap-cares-secrets.md)"
echo
info "Attach Claude Code"
info "  CLI:       cd $WORKTREE && claude"
info "  Codex:     codex app '$WORKTREE'"
info "  VSCode:    open '$WORKTREE' in a new VSCode window"
echo
info "Next: from inside the attached Claude session, run the smoke tests in"
info "      specs/spec-dev-multisession-smoketest.md"
echo

# ============================================================================
# Auto-launch editor (optional second positional arg)
#
# `cli` — exec claude in the worktree. This script's process becomes the
#         claude REPL; when claude exits the user is back in their original
#         shell.
# `codex` — open the worktree in the Codex desktop app. Non-blocking, same
#           shape as `vscode`, but routed through Codex's workspace-aware CLI.
# `vscode` — open the worktree as a folder in VS Code. Non-blocking; the
#            script exits normally after the open call returns.
# ============================================================================
case "$LAUNCH_TARGET" in
  cli)
    # The exec below REPLACES this process with the claude REPL, which takes over
    # the terminal — the access summary above would scroll away unrecoverably. So:
    # persist the access block to a file in the worktree first, then (interactive
    # runs only) pause so the human can read/copy before attaching. The /launch-ui
    # skill reopens the web UI from inside the session any time after.
    SESSION_INFO_FILE="$WORKTREE/logs/session-info.txt"
    cat > "$SESSION_INFO_FILE" <<EOF
TAP session '$SESSION_NAME' — access info (written by spawn-session.sh, $(date -u +%Y-%m-%dT%H:%M:%SZ))

URLs
  Direct:    http://localhost:$WEB_PORT/  <- sign in HERE (passkeys refuse other origins)
  Labeled:   http://$SESSION_NAME.tap.localhost:$WEB_PORT/  (address-bar label only)
  Admin URL: http://localhost:$WEB_PORT/admin/  (only if the boot profile sets web.django_admin_enabled, as core_dev does)

Admin credentials
  Username:  admin
  Password:  saved to $WORKTREE/.dev-credentials (gitignored; read with cat)

Secrets mount:  $WORKTREE/tap_secrets -> container /run/tap-secrets (read-only)
Standup log:    $WORKTREE/logs/spawn.log
Boot profile:   $BOOT_PROFILE_EFFECTIVE

Reopen the web UI from inside the session any time: /launch-ui
Smoke tests:    specs/spec-dev-multisession-smoketest.md
EOF
    info "Session info saved to $SESSION_INFO_FILE"
    # Pause ONLY on a real terminal: scripted/CI/gate-lean invocations (no tty on
    # stdin) must never hang here. `read` from a non-tty would consume piped stdin
    # or return immediately — skipping it entirely keeps those paths exec-clean.
    if [[ -t 0 ]]; then
      echo
      read -r -p "    Press Enter to attach Claude Code (info saved to logs/session-info.txt; reopen the UI anytime with /launch-ui) ... "
    fi
    bold "Launching Claude Code in $WORKTREE..."
    cd "$WORKTREE"
    # Name the session after the worktree label so it's recognizable without a
    # manual /rename. (Color is left to the user — pick one per /color to match
    # the session's mood.)
    exec claude -n "$SESSION_NAME"
    ;;
  codex)
    bold "Opening $WORKTREE in Codex..."
    codex app "$WORKTREE"
    ;;
  vscode)
    bold "Opening $WORKTREE in VS Code..."
    # Prefer the `code` CLI: it exists on Linux and on any macOS install that ran
    # "Shell Command: Install 'code' command". `open -a` is the Darwin-only fallback
    # for a macOS VS Code whose shell command was never installed.
    if command -v code >/dev/null 2>&1; then
      code "$WORKTREE"
    elif [[ "$(uname)" == "Darwin" ]]; then
      open -a "Visual Studio Code" "$WORKTREE"
    else
      warn "No 'code' CLI on PATH — open $WORKTREE in your editor manually."
    fi
    ;;
esac
