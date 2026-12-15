#!/bin/bash
# TAP Development Entrypoint Script
#
# Runs on container startup before the Django server. Handles:
# 1. Python dependency sync (idempotent; first start downloads, later starts no-op)
# 2. Database migrations
# 3. The web server (gunicorn) + the Steady Queue supervisor
#
# The dependency sync lives here (rather than in the Dockerfile) because
# /app/.venv and $UV_CACHE_DIR are named volumes mounted at runtime —
# anything we install at build time is hidden at runtime. Doing it in the
# entrypoint means the install lands in the per-project container venv and
# uv cache volumes, which is what we actually want to use. The image ships a
# pre-compiled wheel cache at /opt/uv-cache-seed (Dockerfile deps-warm stage)
# that this script copies into an empty uv-cache volume first, so the sync
# installs from built wheels in seconds rather than compiling from source.
#
# Exit immediately if any command failsals
set -e

# Emit the reserved ABORT signal (req-tap-logging-abort-signal / req-boot-abort-signal)
# for the bash-driven standup steps, mirroring tap.logging.abort() for the Python
# ones. A supervising watcher (scripts/spawn-session.sh Step 5, scripts/gate-lean)
# tails the container log for this exact `TAP-ABORT:` prefix and fast-fails the
# instant it appears, instead of waiting out its readiness timeout.
emit_abort() { echo "TAP-ABORT: $1: $2" >&2; }

# Seed an EMPTY uv-cache volume from the image's pre-compiled wheel cache
# (/opt/uv-cache-seed, Dockerfile deps-warm stage) before syncing. The sync
# below then CREATES the venv itself (the long-proven runtime path) but installs
# the expensive FIPS-mandated source builds (cryptography --no-binary,
# psycopg[c]) from cached wheels in seconds instead of compiling for ~5 minutes.
# Only fires on an empty cache volume. Semantics split by presence
# (req-cicd-supply-chain-provenance-2): an ABSENT seed degrades cleanly — uv
# downloads/compiles with uv.lock hash verification; a PRESENT seed is verified
# against its build-time manifest first (full bidirectional reconciliation:
# mismatch, missing, extra), and present-but-INVALID is a fail-closed abort —
# inside an immutable image that means corruption or tamper, never staleness.
#
# UV_CACHE_DIR is set by the image (Dockerfile `app` stage) and is the mount target of
# the per-project `uv_cache` volume. The fallback is uv's own $HOME-relative default and
# exists only so this script stays runnable under an older image that predates the move
# off /root/.cache/uv — it is never the path a current stack uses.
export UV_CACHE_DIR="${UV_CACHE_DIR:-${HOME:-/root}/.cache/uv}"
# CREATE IT. This script is BIND-MOUNTED (`entrypoint: ["/app/docker/entrypoint.sh"]`), so a
# checkout ALWAYS runs its own entrypoint against whatever image is pulled — including an
# image published before this file changed. That is not a migration corner, it is the normal
# state of every dev stack, and an entrypoint that assumes the image already matches it will
# crash-loop on the one before.
#
# Proved on PR# 759 - tap: against the published image, UV_CACHE_DIR is unset, HOME is /root,
# the fallback resolves to /root/.cache/uv, compose now mounts the cache volume somewhere
# else, and the copy died with `cp: can't create directory '/root/.cache/uv/'` — restarting
# forever. The new image prepares this path already, so this is a no-op there.
mkdir -p "${UV_CACHE_DIR}" 2>/dev/null || true

# uv's parallelism, passed through from .env.local for a host whose resolver cannot keep up
# (Issue# 1543 - tap). Compose hands an unset one over as "", which is not "unset" to uv, so an
# empty value is dropped and uv's own default stands; TAP sets no value of its own.
for _tap_uv_knob in UV_CONCURRENT_DOWNLOADS UV_CONCURRENT_BUILDS; do
  [[ -n "${!_tap_uv_knob:-}" ]] || unset "${_tap_uv_knob}"
done

# Built-for-another-image check (tap#933). The uv cache and the /app/.venv volume both outlive
# the image: a compose project keeps them across `pull`, and they hold packages compiled
# AGAINST THAT IMAGE'S system OpenSSL (cryptography, psycopg[c]). `uv sync` sees cryptography
# 50.0.0 already installed and keeps it, even though it was compiled for the previous image.
# After Wolfi moved to OpenSSL 4.0 that put a 3.6-built cryptography beside a 4.0 CPython: two
# OpenSSL cores, one fips.so, and "unable to fetch drbg" at the FIPS self-check.
#
# So the seed step stamps the cache with the identity of the image that filled it, and every
# boot compares. The identity is the seed manifest's hash: the manifest lists every compiled
# wheel's bytes, so any rebuild of those wheels (a new OpenSSL, a new Python) changes it. On a
# mismatch, or a non-empty cache with no stamp at all (filled before this check existed), both
# the cache and the venv are emptied, and the seed step below refills them from this image.
# An image with no manifest (legacy) has no identity to compare, so nothing is wiped.
#
# tap_clear_if_other_image <seed manifest> <uv cache dir> <venv dir>
#   Prints this image's identity (empty for an image with no manifest), after emptying the
#   cache and venv when they carry a different image's stamp, or none at all.
tap_clear_if_other_image() {
  local manifest="$1" cache="$2" venv="$3" image_id="" stamp
  [[ -f "$manifest" ]] || return 0
  image_id="$(sha256sum "$manifest" | cut -d' ' -f1)"
  # The stamp lives in a volume, so it is untrusted input: accept only a regular file holding
  # exactly one sha256 hex digest. Anything else (a symlink, other text) counts as no stamp,
  # which clears both volumes, and is never echoed into the logs.
  stamp=""
  if [[ -f "$cache/.tap-image-id" && ! -L "$cache/.tap-image-id" ]]; then
    stamp="$(head -c 65 "$cache/.tap-image-id" 2>/dev/null | tr -d '\n')"
    [[ "$stamp" =~ ^[0-9a-f]{64}$ ]] || stamp=""
  fi
  # Any stamp other than this image's, an empty cache included, means the venv cannot be
  # vouched for: a venv volume can outlive a cache volume (`docker volume rm` of one, a
  # compose edit), and `uv sync` would keep its old cryptography against an empty cache too.
  if [[ "$stamp" != "$image_id" ]]; then
    if [[ -n "$(ls -A "$cache" 2>/dev/null)" || -n "$(ls -A "$venv" 2>/dev/null)" ]]; then
      local label="none"
      [[ -n "$stamp" ]] && label="${stamp:0:12}"
      echo "==> uv cache and venv are not stamped for this image (stamp ${label}, this image ${image_id:0:12}); clearing both..." >&2
    fi
    # Contents only: both are volume mount points and cannot be removed themselves.
    local cache_rc=0 venv_rc=0
    if [[ -d "$cache" ]]; then find "$cache" -mindepth 1 -delete || cache_rc=$?; fi
    if [[ -d "$venv" ]]; then find "$venv" -mindepth 1 -delete || venv_rc=$?; fi
    # A clear that left files behind must stop the boot (Issue# 1544 - tap). A non-empty cache
    # skips the image seed, so every later boot would quietly fetch from the network instead. Seen
    # with files carrying an older container's SELinux label that this one may not delete. Exit
    # codes decide, not output alone: a find that failed, or a directory ls cannot read (which
    # lists as empty), counts as left behind.
    local left="" listing
    local -a held=()
    # Kept inside this function (no helper) so it stays one extractable unit for its tests.
    if [[ "$cache_rc" -ne 0 ]] || { [[ -d "$cache" ]] && { ! listing="$(ls -A -- "$cache")" || [[ -n "$listing" ]]; }; }; then
      left="uv cache (${cache})"
      held+=("$cache")
    fi
    if [[ "$venv_rc" -ne 0 ]] || { [[ -d "$venv" ]] && { ! listing="$(ls -A -- "$venv")" || [[ -n "$listing" ]]; }; }; then
      left="${left:+${left} and }venv (${venv})"
      held+=("$venv")
    fi
    if [[ -n "$left" ]]; then
      # What was left, with its owner, mode and SELinux label, beside this process's own, so a
      # report carries the cause (Issue# 1626 - tap). Python, because the image's ls has no -Z: the
      # image's own interpreter by path and isolated (-I), never the venv's, whose startup hooks
      # are part of what could not be cleared. Names and labels come from the volume, so they are
      # printed escaped, one entry per line. Only a volume that was not emptied is listed.
      /usr/bin/python3 -I - "${held[@]}" >&2 <<'TAP_LEFT_BEHIND' || true
import os, sys

def label(path):
    try:
        return os.getxattr(path, "security.selinux", follow_symlinks=False).rstrip(b"\0").decode()
    except OSError:
        return "-"

try:
    with open("/proc/self/attr/current") as handle:
        own = handle.read().rstrip("\0\n") or "-"
except OSError:
    own = "-"
print(f"==> cache-clear: this process is uid={os.geteuid()} gid={os.getegid()} label={own}; left behind (mode uid gid label path):")
for top in sys.argv[1:]:
    for parent, dirs, files in os.walk(top):
        for name in sorted(dirs + files):
            path = os.path.join(parent, name)
            try:
                st = os.lstat(path)
                print(f"    {st.st_mode:o} {st.st_uid} {st.st_gid} {label(path)!a} {path!a}")
            except OSError as exc:
                print(f"    ? ? ? ? {path!a} ({exc.strerror})")
TAP_LEFT_BEHIND
      # What this container may not delete it can still move, because the refusal is on the file
      # and not on the directory above it (Issue# 1626 - tap: a wheel an earlier container copied
      # in keeps that container's label). So what is left in the cache is set aside, under one
      # directory uv never reads, and the start goes on to the seed. The venv gets no such
      # treatment: anything left in it is on the import path, so that still stops the start.
      local hold="$cache/.tap-left-behind" slot="" entry aside=1
      if [[ " ${held[*]} " == *" $venv "* || ! -d "$cache" ]]; then
        aside=0
      elif [[ -L "$hold" ]] || ! mkdir -p "$hold" || ! slot="$(mktemp -d "$hold/XXXXXX")"; then
        aside=0
      else
        for entry in "$cache"/* "$cache"/.[!.]* "$cache"/..?*; do
          [[ -e "$entry" || -L "$entry" ]] || continue
          [[ "$entry" == "$hold" ]] && continue
          # The first entry that cannot be moved ends the attempt. What was moved before it
          # stays set aside: the start stops either way, and moving it back could fail too.
          mv -- "$entry" "$slot/" || { aside=0; break; }
        done
        rmdir "$slot" 2>/dev/null || true
        listing="$(ls -A -- "$cache")" && [[ "$listing" == ".tap-left-behind" ]] || aside=0
      fi
      if [[ "$aside" -eq 1 ]]; then
        echo "==> WARN: cache-clear: this container may not delete the entries listed above, left by an earlier container. They are set aside in ${hold}, which nothing reads, and the start continues. Remove the volume from the host (docker/podman volume rm <project>_uv_cache) to reclaim the space." >&2
        printf '%s\n' "$image_id"
        return 0
      fi
      emit_abort cache-clear "could not empty the ${left} for this image, so the image's wheel seed would be skipped; remove the volume(s) from the host (docker/podman volume rm <project>_uv_cache <project>_venv) and start again"
      return 1
    fi
  fi
  printf '%s\n' "$image_id"
}

# tap_cache_is_empty <uv cache dir>
#   0 when the cache holds nothing, or only what a clear set aside (.tap-left-behind). That
#   directory is not cache content: uv reads its own named buckets and nothing else at the
#   cache's top level, so the seed may be copied in beside it. 1 when it holds anything else.
#   2 when it cannot be listed, which is not the same as empty. find does the listing because
#   its exit code says whether the read worked: a shell pattern gives no matches both for an
#   empty directory and for one it was refused, and mode bits do not show a refusal by label.
#   The trailing slash makes find list the directory a link points at; without it a cache path
#   that is itself a link would list nothing and read as empty.
tap_cache_is_empty() {
  local dir="$1" listing
  [[ -d "$dir" ]] || return 2
  listing="$(find "$dir/" -mindepth 1 -maxdepth 1 ! -name '.tap-left-behind' 2>/dev/null)" || return 2
  [[ -z "$listing" ]]
}

# Build temp directory inside the uv cache volume (Issue# 1626 - tap). A build backend may write
# its wheel in the temp directory and move it into the cache: hatchling does (mkstemp, then
# os.replace). From /tmp that move crosses filesystems, so it becomes shutil.copy2, which copies
# extended attributes, and the wheel lands in the volume carrying the SELinux label of this
# container's own root filesystem. A later container may not delete it, and the clear above
# aborts. With the temp directory on the cache's filesystem the move is a rename and the wheel
# takes the volume's label like every other file there.
#
# tap_build_tmp <uv cache dir>
#   Prints a directory made new for this start (mktemp -d: ours, private, never a link another
#   container left in the volume). Earlier starts' directories are removed first; one that
#   cannot be removed is reported and left, since nothing uses it again.
tap_build_tmp() {
  local cache="$1" dir
  [[ -n "$cache" && -d "$cache" ]] || return 1
  find "$cache" -mindepth 1 -maxdepth 1 -name '.tap-build-tmp.*' -exec rm -rf -- {} + \
    || echo "==> WARN: could not remove an earlier start's build temp directory under ${cache}; it is not used again." >&2
  dir="$(mktemp -d "${cache}/.tap-build-tmp.XXXXXX")" || return 1
  printf '%s\n' "$dir"
}
# ---------------------------------------------------------------------------
# Product image (req-tap-bake-immutable-env) — the environment is the image's.
# ---------------------------------------------------------------------------
# A product image (docker/product-image.Dockerfile) bakes the whole venv, core and plugins, and
# an install manifest beside it. Its start installs nothing: no cache seeding or clearing, no
# `uv sync`, no plugin install, and `uv run` never syncs. Pre-boot checks every file of every record
# plugin against the manifest instead; the rest of the venv is root-owned and may not be mounted over. The manifest's presence is the switch, and it is baked root-owned,
# so a development stack, which has no manifest, keeps every step below exactly as before
# (req-tap-bake-immutable-env-4).
TAP_PRODUCT_IMAGE=""
if [[ -f /app/tap-product/install-manifest.json ]]; then
    TAP_PRODUCT_IMAGE=1
    # A mount over /app, over the venv or anywhere inside it, or over the manifest would hide what
    # the image ships behind whatever the mount holds (Docker copies an image directory into a fresh
    # volume once, and then never again), so the manifest would describe one environment while
    # another ran.
    if grep -qE '^[^ ]+ [^ ]+ [^ ]+ [^ ]+ /app(/\.venv(/[^ ]*)?|/tap-product(/[^ ]*)?)? ' /proc/self/mountinfo; then
        emit_abort product-image "a volume or bind mount covers /app, /app/.venv or /app/tap-product; a product image runs the environment it ships, so remove that mount"
        exit 1
    fi
    if [[ -n "${TAP_SECRET_SOURCE_DISTS:-}" ]]; then
        emit_abort product-image "TAP_SECRET_SOURCE_DISTS is set; a product image installs nothing at start"
        exit 1
    fi
    export UV_NO_SYNC=1 UV_OFFLINE=1
    echo "==> Product image: running the baked environment (no sync, no installs at start)."
fi

# tap_source_env_file <file>
#   Export each KEY=value line of a file the Codespace derivation wrote; comments and blanks skipped.
tap_source_env_file() {
    local _k _v
    while IFS='=' read -r _k _v; do
        case "$_k" in ''|\#*) continue ;; esac
        export "$_k=$_v"
    done < "$1"
}

TAP_CODESPACE_DERIVED=""
# ---------------------------------------------------------------------------
# Codespaces derivation (gs#101) — before ANY settings are read.
# ---------------------------------------------------------------------------
# A Codespace forwards its port on a hostname generated per Codespace, and four
# settings depend on it: ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, the forwarded-proto
# header to trust, and TAP_BASE_URL — plus SECRET_KEY, which has no fallback, and
# TAP_AUTH_INSTANCE_OWNER, which names the account that opened the Codespace.
#
# It runs HERE, inside the container, rather than on the host before `compose up`,
# and that is forced rather than chosen: compose substitutes `${VAR}` from the
# shell and from `.env` (checked in) and never from `.env.local`, and
# devcontainer.json has no hook to pass `--env-file`. Codespaces injects its own
# variables into the dev container, so the inputs are present here. See
# scripts/codespace-env for the full reasoning.
#
# NO-OP unless CODESPACES=true, so an ordinary dev or production boot is
# untouched.
#
# In a Codespace the derivation is AUTHORITATIVE — it overwrites what compose
# supplied. The first draft did the opposite, preserving any value already in the
# environment on the reasoning that an operator outranks a derivation, and testing
# showed that rule can never fire: docker-compose.yml gives every one of these keys
# a default, so ALLOWED_HOSTS always arrives as `localhost,127.0.0.1,.localhost`
# and SECRET_KEY always arrives as the development value. "Already set" cannot
# distinguish an operator's choice from compose's default, so the protective rule
# would have skipped exactly the two keys that matter most — the instance would
# have served 400s on its own hostname and then refused to boot on a SECRET_KEY the
# deploy gate rejects by digest.
#
# The escape hatch is therefore the whole block, not a per-key comparison:
# TAP_CODESPACE_DERIVE=false turns the derivation off and leaves the environment
# exactly as compose built it.
#
# It runs BEFORE the initializer, because it is also the prebuild guard. A Codespace prebuild
# starts the containers with no Codespace name; the derivation waits for the name, runs out and
# aborts, so a prebuild never reaches the initializer and mints no identity that every Codespace
# made from it would then share (req-tap-bake-hosts-1). It reads no Django setting.
if [ "${CODESPACES:-}" = "true" ] && [ "${TAP_CODESPACE_DERIVE:-true}" != "false" ]; then
    echo "==> Codespace detected: deriving the forwarded origin and instance owner..."
    _cs_env=/run/tap-codespace.env
    # The derivation names the profile (its TAP_BOOT_PROFILE line), and only that profile's record
    # says whether the secret key comes from the environment. So this first pass derives no key and
    # creates no key file; the key is derived below, after the identity is read, only for a record
    # that declares `secret_key: environment` (req-tap-bake-identity-declared). A record that mints
    # its key or points at one never gets a second one in the workspace.
    TAP_CODESPACE_DERIVED=1
    if /app/scripts/codespace-env --output "$_cs_env" --force --no-secret-key; then
        tap_source_env_file "$_cs_env"
        echo "==> Codespace origin: ${TAP_BASE_URL:-<none>}"
    else
        # FATAL. The first version warned and continued, on the reasoning that "the boot
        # below will fail loudly and specifically on whichever value is actually missing".
        # That reasoning was WRONG, and a live Codespace proved it on 2026-09-21: the
        # instance came up serving, looked healthy, and had silently fallen back to
        # core_dev — which declares no auth provider, so the login page offered a password
        # fallback and no GitHub button. Nothing failed loudly. It failed politely, and
        # looked like a product bug.
        #
        # This step establishes SECRET_KEY, TAP_BOOT_PROFILE, the owner-only identity and
        # the trusted-proxy header. A boot that proceeds without them is not a degraded
        # instance, it is a DIFFERENT one wearing the same hostname — and the auth posture
        # is the half that goes quiet rather than loud. Raised as a finding by the Codex
        # seat on PR# 755 - tap, which asked for fail-closed behaviour to be proven or
        # restored; it could not be proven, so it is restored.
        emit_abort codespace-derive "Codespace derivation failed; refusing to serve with an unestablished posture (SECRET_KEY / TAP_BOOT_PROFILE / owner / proxy header)"
        exit 1
    fi
fi

# How many proxies stand in front of TAP (req-tap-serving-proxy-6, tap#706): required, no default,
# after the Codespace derivation (which declares it). The syntax is tap.serving's
# TRUSTED_PROXY_COUNT_PATTERN; settings import checks it again, with the proxy declaration beside it.
if [[ ! "${TAP_TRUSTED_PROXY_COUNT:-}" =~ ^(0|[1-9][0-9]*)$ ]]; then
    emit_abort proxy "TAP_TRUSTED_PROXY_COUNT must be the number of proxies in front of TAP that each add an X-Forwarded-For entry, 0 when none, digits with no padding (req-tap-serving-proxy-6); got '${TAP_TRUSTED_PROXY_COUNT:-}'"
    exit 1
fi

# Resolve the boot profile ONCE. Pre-boot (which installs the plugins), the FIPS gate (which reads
# that profile's fips_waivers) and the identity declaration below MUST agree on which profile booted;
# resolving `unset -> core_dev` separately at each site is one edit away from gating a different
# profile than the one installed. Empty means the lean core_dev baseline — spawn's documented
# contract (scripts/spawn-session.sh, req-boot-minimal-baseline), whose peer default writes the
# resolved id into .env.local — edit one, check the other.
BOOT_PROFILE_ID="${TAP_BOOT_PROFILE:-core_dev}"

# ---------------------------------------------------------------------------
# The installation's identity is DECLARED by the boot record (req-tap-bake-identity-declared, tap#1731).
# ---------------------------------------------------------------------------
# The record's required `identity` block says where the grid id and the secret key come from: "mint"
# (the initializer mints it once and keeps it in the installation volume), a named grid id or a
# secret-key pointer into the record's `secrets` section, or "environment" (development and CI).
# Nothing is inferred: not from the image type (a product image declares too) and not from what the
# environment happens to hold. A record without the block stops the start here. Read as plain JSON
# by the image's own interpreter, before any venv exists and before anything reads a setting; it
# prints `<initializer yes|no> <grid mode> <secret_key mode>`. After the Codespace derivation, which
# may name the profile (its TAP_BOOT_PROFILE line).
echo "==> Identity: reading what boot record ${BOOT_PROFILE_ID} declares..."
if ! _tap_identity="$(cd /app && TAP_BOOT_PROFILE="${BOOT_PROFILE_ID}" /usr/bin/python3 -s -m tap.installation_identity)"; then
    emit_abort identity "boot record ${BOOT_PROFILE_ID} declares no usable identity (see above); nothing was started"
    exit 1
fi
read -r TAP_IDENTITY_INITIALIZER TAP_IDENTITY_GRID TAP_IDENTITY_SECRET_KEY <<< "${_tap_identity}"
echo "==> Identity: grid_id ${TAP_IDENTITY_GRID}, secret_key ${TAP_IDENTITY_SECRET_KEY}, initializer ${TAP_IDENTITY_INITIALIZER}."

# A Codespace whose record takes its secret key from the environment gets it from the derivation,
# persisted in the workspace so a restart keeps every session (scripts/codespace-env).
if [[ -n "${TAP_CODESPACE_DERIVED}" && "${TAP_IDENTITY_SECRET_KEY}" == "environment" ]]; then
    if /app/scripts/codespace-env --output "$_cs_env" --force; then
        tap_source_env_file "$_cs_env"
    else
        emit_abort codespace-derive "Codespace derivation of the signing key failed; refusing to serve without SECRET_KEY"
        exit 1
    fi
fi

if [[ -z "${TAP_PRODUCT_IMAGE}" ]]; then
_tap_image_stamp="${UV_CACHE_DIR}/.tap-image-id"
_tap_image_id="$(tap_clear_if_other_image /opt/uv-cache-seed.manifest.json "${UV_CACHE_DIR}" /app/.venv)"

_tap_cache_state=0
tap_cache_is_empty "${UV_CACHE_DIR}" || _tap_cache_state=$?
if [[ "${_tap_cache_state}" -eq 2 ]]; then
  emit_abort cache-clear "could not list the uv cache (${UV_CACHE_DIR}), so whether it needs the image's wheel seed is unknown; check the volume's owner and mode, or remove it from the host (docker/podman volume rm <project>_uv_cache) and start again"
  exit 1
fi
if [[ "${_tap_cache_state}" -eq 0 ]]; then
  if [[ -d /opt/uv-cache-seed && -f /opt/uv-cache-seed.manifest.json ]]; then
    # Verifier is taken from the TREE when running under the dev bind mount is
    # impossible here: this script itself runs from /app (compose entrypoint), but
    # the verifier + manifest + seed are IMAGE artifacts — use the baked copy.
    echo "==> Verifying wheel-cache seed against its build-time manifest..."
    if python3 /usr/local/lib/tap/seed_manifest.py verify /opt/uv-cache-seed /opt/uv-cache-seed.manifest.json; then
      echo "==> Seeding uv cache from image (/opt/uv-cache-seed -> ${UV_CACHE_DIR})..."
      # `cp -r`, NOT `cp -a`: the seed is root-owned inside the image and this script runs
      # unprivileged (tap#754), so `-a`'s ownership preservation fails the chown, and under
      # BusyBox cp that is a non-zero exit — i.e. `set -e` would turn a successful seed into
      # a dead container. Ownership of the copy is ours by construction (we created it);
      # what has to survive is the BYTES, which the manifest verified above.
      cp -r /opt/uv-cache-seed/. "${UV_CACHE_DIR}/"
      printf '%s\n' "${_tap_image_id}" > "${_tap_image_stamp}"
    else
      emit_abort seed-verify "wheel-cache seed does not match its build-time manifest (see above) — image corruption or tamper; refusing to seed or serve"
      exit 1
    fi
  elif [[ -d /opt/uv-cache-seed ]]; then
    # Seed present but NO manifest: a LEGACY image (built before manifests) under a
    # newer tree — a designed, normal state (compose runs this script from the bind
    # mount; the image lags until the next publish/pull). NOT tamper: anyone able to
    # strip the manifest from an image could modify the seed too — image immutability
    # is that boundary. The invariant preserved is NEVER SEED UNVERIFIED BYTES: skip
    # the seed, warn loudly, and let uv take the slow path (every download re-verified
    # against uv.lock hashes). Converges back to the fast path once the image carries
    # a manifest. First proved the hard way: the original abort-on-absent semantics
    # bricked every lean-boot/dev boot of a legacy image (PR #86 gate red).
    echo "==> WARN: wheel-cache seed has NO manifest (legacy image predating seed verification)."
    echo "==>       Refusing to seed unverified bytes; uv will download/compile instead"
    echo "==>       (slow path, uv.lock hash-verified). Pull a newer image to restore the fast path."
  else
    echo "==> No wheel-cache seed in image — uv will download/compile (slow path, uv.lock hash-verified)."
  fi
fi
# After the seed, which wants an empty cache. Used by every uv call up to and including pre-boot:
# the sync, the secret-source install, the FIPS check (its `uv run` may sync) and pre-boot's
# plugin installs. After pre-boot the environment is final and a `uv run` builds nothing, and the
# long-running processes started that way must not keep their temp files in the cache.
if ! _tap_build_tmp="$(tap_build_tmp "${UV_CACHE_DIR}")"; then
  emit_abort build-tmp "could not create a build temp directory inside the uv cache (${UV_CACHE_DIR}); a wheel built in /tmp would be copied in with this container's label (Issue# 1626 - tap)"
  exit 1
fi
fi  # not a product image

# --all-packages installs every workspace member and its deps into the venv,
# so plugin-local third-party requirements (declared in
# plugins/<slug>/pyproject.toml under req-tap-plugin-arch-python-deps) land in
# the runtime env. Without this flag, members' deps stay in uv.lock but never
# get installed.
if [[ -z "${TAP_PRODUCT_IMAGE}" ]]; then
    echo "==> Syncing Python dependencies (uv sync --all-packages)..."
    # Exact on purpose: every installed distribution not in uv.lock (a plugin the profile no longer
    # declares, a removed plugin's dependencies, a hand install) is uninstalled here, ahead of the
    # FIPS self-check and pre-boot below, so the .pth startup hooks it installed do not run there. That covers
    # the files a distribution's install record lists; a file dropped into site-packages outside
    # any distribution is not uv's to remove, and the venv is reset whenever the image changes.
    # One gap remains: when uv's cached interpreter info is cold, uv itself starts the venv Python
    # to query it before uninstalling anything, and site runs the .pth hooks then (Issue# 1573 - tap). An --inexact sync let them run at the FIPS check,
    # ahead of pre-boot (Issue# 1551 - tap). The cost is that pre-boot reinstalls the declared
    # plugins on every boot; it does that from the uv cache, with no network (see
    # tap/preboot.py _build_isolation_args). A failure that was name resolution says so
    # (Issue# 1543 - tap), since the bare uv error reads as a packaging fault and a one-lookup
    # network check passes.
    _tap_sync_err="$(mktemp)"
    if TMPDIR="${_tap_build_tmp:-${TMPDIR:-/tmp}}" uv sync --all-packages 2>"${_tap_sync_err}"; then _tap_sync_rc=0; else _tap_sync_rc=$?; fi
    cat "${_tap_sync_err}" >&2
    if [[ "${_tap_sync_rc}" -ne 0 ]]; then
        if grep -qE 'dns error|failed to lookup address information' "${_tap_sync_err}"; then
            _tap_sync_why="name resolution failed; a slow resolver (often a VPN's) can answer single lookups and still fail uv's parallel ones — on macOS Podman, check the machine's gvproxy: v0.9.0 has a DNS regression fixed in v0.9.1 (restarting the machine while on the VPN works around it); lower uv's parallelism with UV_CONCURRENT_DOWNLOADS (and UV_CONCURRENT_BUILDS) in .env.local; booting once off the VPN or pinning hosts with --add-host also works, as a temporary workaround where your local network policy allows it (Issue# 1543 - tap)"
        else
            _tap_sync_why="uv sync --all-packages failed (see above)"
        fi
        rm -f "${_tap_sync_err}"
        emit_abort uv-sync "${_tap_sync_why}"
        exit 1
    fi
    rm -f "${_tap_sync_err}"
fi

# ---------------------------------------------------------------------------
# FIPS boot self-check (req-cicd-base-image-lifecycle-6, decision D15) — fail closed.
# ---------------------------------------------------------------------------
# The image DECLARES its FIPS posture (org.tap.fips label + TAP_FIPS_MODE env); this PROVES
# the declared mode is the mode actually enforced by executing crypto and observing a refusal
# — never by inspecting files, because the FIPS boundary is the OpenSSL config, not the
# modules directory (doc-fips-assessment-record.md L13). Runs AFTER uv sync so `cryptography`
# (the webauthn/passkey integration point, built --no-binary against the system OpenSSL) is
# present. `tap.fips` prints its own `TAP-ABORT: fips: …` on a mismatch; this covers a hard
# process death. A FIPS-declared image that fails to refuse MD5 is the L1 fail-open trap, and
# a new bare hashlib.md5()/SELECT md5() in a dependency is a boot-breaking regression under
# FIPS — both are caught here before any schema mutation.
echo "==> FIPS self-check (assert declared mode is actually enforced)..."
if ! TMPDIR="${_tap_build_tmp:-${TMPDIR:-/tmp}}" uv run python -m tap.fips; then
    emit_abort fips "FIPS self-check failed: declared mode not enforced (see above); refusing to serve"
    exit 1
fi

# ---------------------------------------------------------------------------
# Bootstrap-tier secret-source providers (req-tap-plugin-depres-bootstrap, Decision B).
# ---------------------------------------------------------------------------
# A plugin's git-install credential can be routed to an external store (e.g. AWS Secrets
# Manager) whose provider distribution must be importable BEFORE pre-boot resolves that
# credential. TAP_SECRET_SOURCE_DISTS is a space-separated list of `uv pip install` targets
# (local paths or requirements) installed into the venv here, ahead of pre-boot. It is
# UNSET in normal/dev boots, so no cloud SDK enters the default venv — this is the CI
# preinstall hook, not the general two-phase install engine (that stays deferred). Like
# pre-boot's own plugin installs, these persist across the subsequent `uv run` (its implicit
# sync is additive, not exact).
if [ -n "${TAP_SECRET_SOURCE_DISTS:-}" ]; then
    echo "==> Installing secret-source provider(s): ${TAP_SECRET_SOURCE_DISTS}"
    # shellcheck disable=SC2086  # intentional word-splitting on the space-separated list
    # --python names the venv DIRECTORY outright — both uv-pip env discovery and
    # the interpreter-path form mistarget the seeded venv's symlinked python on
    # the CI runner (see tap/preboot.py _VENV_DIR).
    TMPDIR="${_tap_build_tmp:-${TMPDIR:-/tmp}}" uv pip install --python /app/.venv ${TAP_SECRET_SOURCE_DISTS} || { emit_abort preboot "secret-source provider install failed"; exit 1; }
fi

# ---------------------------------------------------------------------------
# Initializer (req-tap-bake-initializer, tap#1328) — this installation's identity.
# ---------------------------------------------------------------------------
# Runs whenever the record declares anything other than "environment" (read above), in any image:
# the phase 1 AWS box runs the plain tap-web image from a checkout and declares `grid_id: mint`,
# so the image type no longer decides (tap#1731). The installation volume (TAP_INSTALLATION_DIR) is
# where it keeps what it mints: on the first start the database role passwords (always minted, never
# declared), the secret key, and the grid id ("mint"), or the declared grid id, adopted only by an
# empty installation or one whose volume and database already carry it. It re-keys the owning role
# away from the config's bootstrap password; every later start reads it all back. It runs after the
# environment exists (a development image's venv is made by the sync above) and before pre-boot, so
# before anything reads a setting, under a lock that makes a second container wait. The volume must
# be a real mount, or the identity would vanish with the container.
TAP_INITIALIZED=""
if [[ "${TAP_IDENTITY_INITIALIZER}" == "yes" ]]; then
    if [[ -z "${TAP_INSTALLATION_DIR:-}" ]]; then
        emit_abort initialize "boot record ${BOOT_PROFILE_ID} declares grid_id ${TAP_IDENTITY_GRID} and secret_key ${TAP_IDENTITY_SECRET_KEY}, which the initializer keeps in the installation volume, but TAP_INSTALLATION_DIR is not set; mount the volume and name it"
        exit 1
    fi
    # A mount, and not a memory-backed one: the owner's new password lives only here, so a tmpfs
    # would lose it with the container and strand the database (mountinfo's fstype follows " - ").
    if ! awk -v p="${TAP_INSTALLATION_DIR}" '$5 == p { for (i = 6; i <= NF; i++) if ($i == "-") { t = $(i + 1); break }
            if (t != "tmpfs" && t != "ramfs" && t != "devtmpfs") found = 1 } END { exit !found }' /proc/self/mountinfo; then
        emit_abort initialize "TAP_INSTALLATION_DIR (${TAP_INSTALLATION_DIR}) is not a mounted, durable volume; the installation's identity must outlive the container"
        exit 1
    fi
    echo "==> Initializer: this installation's identity..."
    if ! _tap_road="$(TAP_BOOT_PROFILE="${BOOT_PROFILE_ID}" /app/.venv/bin/python -m tap.initialize run)"; then
        emit_abort initialize "the initializer refused or failed (see above); nothing was served"
        exit 1
    fi
    if [[ -f /run/tap/installation.env ]]; then
        set -a
        # shellcheck disable=SC1091  # written by tap.initialize, values shell-quoted
        . /run/tap/installation.env
        set +a
        rm -f /run/tap/installation.env
        TAP_INITIALIZED=1
    fi
    echo "==> Initializer: ${_tap_road}."
fi

# ---------------------------------------------------------------------------
# Pre-boot stage (settings-free; runs BEFORE Django reads settings).
# ---------------------------------------------------------------------------
# tap/preboot.py reads the boot profile as plain JSON, uv-installs the profile's
# `install` plugins (idempotent — a reboot is a fast no-op, no re-pull), verifies
# each plugin's entry-point key == slug, runs the static coherence guard, and takes
# a verified pre-migrate DB snapshot (switch defaults true; dev disables it via
# TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE=false in .env.local). It prints the
# resolved package-mode AppConfig paths on stdout as TAP_PLUGINS, which settings.py
# consumes (splicing them into INSTALLED_APPS before tap_api). This runs before
# createcachetable/migrate so the snapshot precedes ALL schema changes and so
# TAP_PLUGINS is set for migrate + the server. A pre-boot failure is fatal and
# aborts here, before any schema mutation, leaving the DB untouched (req-boot-preboot).
# It is the Kubernetes initContainers shape: a run-to-completion stage before the
# main process. `manage.py boot` (population) still runs at spawn time.
# BOOT_PROFILE_ID was resolved once, at the top, before the identity declaration was read.

echo "==> Pre-boot: installing declared plugins + pre-migrate snapshot (profile: ${BOOT_PROFILE_ID})..."
if ! TAP_PLUGINS="$(TMPDIR="${_tap_build_tmp:-${TMPDIR:-/tmp}}" uv run python -m tap.preboot --profile "$BOOT_PROFILE_ID")"; then
    # tap.preboot already emits its own `TAP-ABORT: preboot: …` on a PrebootError;
    # this covers the case where the process died without one (e.g. uv itself failed).
    emit_abort preboot "pre-boot stage failed; aborting standup before migrate (DB untouched)"
    exit 1
fi
export TAP_PLUGINS
# Persist the resolved set so sibling execs (manage.py boot, import_plugin_grift, pytest)
# that do NOT inherit this shell's env read the SAME authoritative plugin set, instead of
# racing live entry-point discovery (importlib.metadata's mtime cache can disagree across
# processes → a registered type with no migrated table, the plugin-loading race 2026-08-11).
# /run/tap lives in the container's own writable layer — per-container, discarded with it,
# so the file is rewritten every boot and can never be stale. (It is NOT a tmpfs, as this
# comment claimed until tap#754 went looking: `/run` here is plain image-layer storage;
# only `/run/tap-gunicorn` and `/run/tap-secrets` are mounts.) The directory is created and
# made writable in the image because this script no longer runs as root and cannot create a
# path in the root-owned `/run` itself. Best-effort: the export above covers the server; a
# persist failure only degrades sibling execs back to the warned fallback.
# Same reason as UV_CACHE_DIR above: the image that prepares /run/tap may not be the image
# this entrypoint is running on. /run is root-owned, so this succeeds on the old image (root)
# and is a no-op on the new one (the Dockerfile already made it, owned nonroot:0).
mkdir -p /run/tap 2>/dev/null || true
printf '%s' "${TAP_PLUGINS}" > /run/tap/plugins \
    || echo "==> WARN: could not persist TAP_PLUGINS to /run/tap/plugins (sibling execs fall back to discovery)" >&2
echo "==> Pre-boot complete. TAP_PLUGINS=[${TAP_PLUGINS:-<none>}]"

# ---------------------------------------------------------------------------
# System FIPS-provider gate (req-fips-crypto-bom-system-gate) — global validation, fail-closed.
# ---------------------------------------------------------------------------
# tap.fips proves the OpenSSL-backed Python layer is enforced, but it is blind to a plugin (or dep)
# that carries its OWN crypto — a Go binary, a Rust crate on ring/aws-lc-rs, a libsodium/pynacl wheel,
# a JVM — which ignores OPENSSL_CONF and would silently run non-FIPS crypto. When TAP_FIPS_MODE=1 this
# scans the WHOLE assembled environment (core + every installed plugin) and refuses to serve if any
# crypto provider is non-validated, UNLESS the operator has excused it with a justified `fips_waivers`
# entry in the boot profile (a plugin cannot excuse itself — only the deployer, with a reason). No-op
# when FIPS is off. MUST run AFTER pre-boot: plugins are git/editable-installed by pre-boot, not by
# `uv sync`, so scanning before pre-boot would miss every plugin — the exact thing this gate exists to
# catch (a plugin leaking non-FIPS crypto). Still before migrate/serve, so a leak refuses to serve.
echo "==> System FIPS-provider gate (crypto-BOM: core + all plugins)..."
if ! uv run python -m tap.crypto_bom --gate --profile "$BOOT_PROFILE_ID"; then
    emit_abort crypto-bom "system FIPS-provider gate failed: a non-validated, un-waived crypto provider is present (see above); refusing to serve"
    exit 1
fi

# Provision the DatabaseCache table (settings.CACHES LOCATION="tap_cache").
# This is DB-schema provisioning, the same category as migrate — "fresh DB →
# schema current" — not instance state, so it lives here next to migrate rather
# than in `manage.py boot` (which converges instance state above the schema) or
# in spawn-session.sh (dev-env orchestration only). createcachetable is
# idempotent: it no-ops when the table already exists, so it is safe on every
# container start. Without it the first cache read (e.g. allauth login
# rate-limiting) fails with relation "tap_cache" does not exist.
#
# This MUST run BEFORE migrate: the `tap_health.E001` Tags.database system check
# (tap_health/checks.py) fires during migrate's check phase and hard-fails when
# the cache table is missing, so on a fresh DB `migrate` would abort before this
# step ever ran (chicken-and-egg → container restart loop). createcachetable
# itself has `requires_system_checks = []`, so it runs no checks and is safe
# against an as-yet-unmigrated DB; it creates the table via the schema editor
# independently of migration state.
# An initialized installation runs its schema steps under the installation lock, so a second start
# waits for the first's migrate instead of racing it (req-tap-bake-initializer: only one thing
# migrates). Elsewhere the prefix is empty and the steps run exactly as before.
TAP_LOCKED=()
if [ -n "${TAP_INITIALIZED}" ]; then
    TAP_LOCKED=(/app/.venv/bin/python -m tap.initialize locked --)
fi
# The schema preflight (req-boot-schema-floor), BEFORE the boot chooses a road: a database whose
# TAP-owned apps record migrations from before the compatibility floor (tap/compat_floor.py) and
# none of their 0001_baseline lineage is refused here, naming the floor and the reload command.
# It must run before migrate_from_models, which migrates any non-empty database normally
# (req-boot-schema-from-models-2), and before createcachetable, so a refused database is left as
# it was. Under the installation lock, so it reads a database no other start is migrating.
echo "==> Schema preflight (the compatibility floor)..."
# Only exit 3 is the floor's refusal (tap_boot.schema_floor.REFUSED_EXIT_CODE). Any other failure
# happened before a verdict, most often an import error while Django loads a plugin, so it is
# reported as that, not as an old database (req-boot-schema-floor-7).
schema_floor_rc=0
"${TAP_LOCKED[@]}" uv run python manage.py check_schema_floor || schema_floor_rc=$?
if [ "$schema_floor_rc" -eq 3 ]; then
    emit_abort migrate "the compatibility floor refused this database or a plugin's migrations (see above)"; exit 1
elif [ "$schema_floor_rc" -ne 0 ]; then
    emit_abort migrate "the schema preflight failed before reaching a verdict (exit $schema_floor_rc): Django or a plugin did not load, or the database was unreachable (see the error above)"; exit 1
fi
echo "==> Provisioning the DatabaseCache table (createcachetable)..."
"${TAP_LOCKED[@]}" uv run python manage.py createcachetable || { emit_abort migrate "createcachetable failed"; exit 1; }

# Schema from the models (req-boot-schema-from-models, tap#1258). When the boot variable
# install.schema_from_models resolves true (TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS or the profile
# field; the default, true, since the 0.6.0 compatibility break), an EMPTY database gets its tables
# straight from the models and every migration recorded as applied: seconds, against ~20
# minutes of replaying the migrations once aws_core is installed. A database that already
# holds a schema is migrated normally by the same command, so a restart, an upgrade or a
# later plain `migrate` still applies exactly the genuinely new migrations. Resolved from
# the same profile pre-boot used (BOOT_PROFILE_ID above).
if ! SCHEMA_FROM_MODELS="$(uv run python -m tap.preboot --profile "$BOOT_PROFILE_ID" --schema-from-models)"; then
    emit_abort migrate "could not resolve install.schema_from_models for profile ${BOOT_PROFILE_ID}"
    exit 1
fi
if [ "$SCHEMA_FROM_MODELS" = "true" ]; then
    MIGRATE_COMMAND="migrate_from_models"
    echo "==> Building the schema (from the models if the database is empty, else migrate)..."
else
    MIGRATE_COMMAND="migrate"
    echo "==> Running database migrations..."
fi
# The canonical fatal spot for a core->plugin-dep import leak (req-dev-validation-lean-boot):
# migrate runs django.setup(), which imports every INSTALLED_APPS module; a core module
# reaching a plugin-only dependency raises ModuleNotFoundError here. The sentinel turns that
# from a 300s readiness-timeout into a seconds-long fast-fail with the reason.
"${TAP_LOCKED[@]}" uv run python manage.py "$MIGRATE_COMMAND" --noinput || { emit_abort migrate "database migration failed (see traceback above)"; exit 1; }

# ---------------------------------------------------------------------------
# Persistent database connections (req-tap-serving-conn-max-age).
# ---------------------------------------------------------------------------
# The Steady Queue supervisor below starts HERE, before the Codespace boot
# further down, not after it. Every other standup runs `manage.py boot` from outside
# once the container is already serving (scripts/spawn-session.sh Step 6 follows Step 5's
# wait for gunicorn), so the job workers exist when a `fire-collector` step enqueues work.
# The Codespace branch below is the one place the entrypoint runs boot itself; with the
# workers still unstarted, the collector preflight waited its full 60 s for a worker that
# did not exist and the step was skipped (measured 2026-11-13 on a real Codespace: boot 123 s,
# of which 60 s was that wait). Nothing is lost by starting them early: the queue tables
# exist (migrate ran above), the plugin set is final (pre-boot ran above), and the scheduler's
# once-a-minute tick finds no Schedule on a fresh database until boot's own population seeds one.
#
# TAP_DB_CONN_MAX_AGE defaults to 0 in settings — closed at request end — because a
# positive lifetime is only safe when the number of processes that can HOLD a connection
# is BOUNDED and FIXED (the ceiling is holders x aliases; PostgreSQL's max_connections is
# the wall). The SERVING PROFILE is what makes that true, so the serving profile is what
# opts in, here, rather than the setting assuming it.
#
# Both process trees started below (the supervisor here, gunicorn after the boot block) are bounded: gunicorn runs a fixed count of SYNC
# workers (one request, therefore one connection per alias, at a time) and steady_queue
# forks one worker per declared Configuration.Worker. Neither grows with load. That is
# exactly what `runserver` did not give us: thread-per-request with no thread cap, which
# on 2026-09-15 pinned all 100 connections on the demo-dev stack and took out the web UI
# AND the collector pipeline (tap#460, tap#471).
#
# Set with :- so an operator can still override it (including back to 0) from compose.
export TAP_DB_CONN_MAX_AGE="${TAP_DB_CONN_MAX_AGE:-600}"
echo "==> Persistent DB connections: TAP_DB_CONN_MAX_AGE=${TAP_DB_CONN_MAX_AGE} (bounded holders: gunicorn sync workers + steady_queue)"

# Start the Steady Queue supervisor as a background process. It runs both
# the once-per-minute scheduler tick (declared as a @recurring task in
# tap_cares/task_backend.py) and the collector execution tasks. The
# supervisor forks one worker process per Configuration.Worker in
# settings.STEADY_QUEUE — one for the scheduler queue, one for the default
# queue — giving OS-level isolation between the clock and collector
# execution (req-tap-cares-task-backend-queue-isolation). Trap kills it on
# exit. Steady Queue does NOT auto-reload; restart the container if you
# edit task or scheduler code (req-tap-cares-task-backend-deployment-3).
#
# STAGED START (req-tap-aws-runtime-8, tap#1488). Two supervisors, one per stage:
#   stage 2: TAP_QUEUE_SUPERVISOR=preflight runs only the `preflight` worker, where collector
#            self-tests go, with no dispatcher and no recurring scheduler, so no scheduled or
#            default-queue job can run while a self-test still can.
#   stage 3: TAP_QUEUE_SUPERVISOR=full runs the scheduler and default workers, the dispatcher
#            and the recurring scheduler. It starts when the stage-3 flag appears.
# TAP_QUEUE_STAGE3_TRIGGER says who creates the flag, and there is no default:
#   entrypoint  development hosts and Codespaces: fired right here, before any boot, because a
#               boot's fire-collector steps wait on the default worker.
#   host        the single box: the host runs `manage.py queue_stage fire` after its health
#               gate passes, then polls `manage.py queue_stage confirm`.
STAGE3_FLAG="/run/tap-queue/stage3"
# The workflow queue's pool size is required (Q128a): a whole number of at least 1, no default.
case "${TAP_WORKFLOW_POOL:-}" in
    ''|0*|*[!0-9]*)
        emit_abort queue "TAP_WORKFLOW_POOL must be a whole number of at least 1 (the workflow queue's pool, Q128a); got '${TAP_WORKFLOW_POOL:-}'"
        exit 1
        ;;
esac
case "${TAP_QUEUE_STAGE3_TRIGGER:-}" in
    entrypoint|host) ;;
    *)
        emit_abort queue "TAP_QUEUE_STAGE3_TRIGGER must be 'entrypoint' or 'host' (got '${TAP_QUEUE_STAGE3_TRIGGER:-}')"
        exit 1
        ;;
esac
if [ ! -d "$(dirname "$STAGE3_FLAG")" ]; then
    emit_abort queue "$(dirname "$STAGE3_FLAG") is missing; the container needs its tmpfs mount for the staged queue start"
    exit 1
fi
rm -f "$STAGE3_FLAG"
# This launch's id, beside the flag on the same tmpfs: each boot record carries it, so a
# `boot --collections only` can tell this launch's first half from an earlier one's (Issue# 1593 - tap).
cat /proc/sys/kernel/random/uuid > "$(dirname "$STAGE3_FLAG")/launch"

echo "==> Starting Steady Queue stage 2 (preflight worker only)..."
TAP_QUEUE_SUPERVISOR=preflight uv run python manage.py steady_queue &
STEADY_QUEUE_PID=$!

# Stage 3 waits for the flag. The watcher polls once a second: that is how long a fired stage 3
# can sit before its supervisor starts, nothing more.
(
    until [ -e "$STAGE3_FLAG" ]; do sleep 1; done
    echo "==> Stage 3 fired: starting the scheduler, default worker and dispatcher..."
    exec env TAP_QUEUE_SUPERVISOR=full uv run python manage.py steady_queue
) &
STEADY_QUEUE_FULL_PID=$!

trap "kill ${STEADY_QUEUE_PID} ${STEADY_QUEUE_FULL_PID} 2>/dev/null || true" EXIT

if [ "$TAP_QUEUE_STAGE3_TRIGGER" = "entrypoint" ]; then
    : > "$STAGE3_FLAG"
fi

# ---------------------------------------------------------------------------
# Boot orchestration — CODESPACES ONLY (req-boot-*, spec-tap-boot-v0.md).
# ---------------------------------------------------------------------------
# The comment above pre-boot says "`manage.py boot` (population) still runs at spawn
# time", and for a developer stack that is true: scripts/spawn-session.sh runs it.
#
# A CODESPACE NEVER RUNS spawn-session.sh. The devcontainer brings compose up and that
# is the whole of it — so the boot orchestrator never ran, and the instance served in a
# half-provisioned state that looked healthy from every angle we had been checking.
#
# OBSERVED 2026-09-22 on codespace super-happiness-g7p5r666729r7j. THREE separate
# user-visible failures, all this one omission:
#
#   * `Forbidden (capability_denied)` after a fully successful GitHub device login —
#     the auth phase never applied, so no role groups existed at all (the `tap_admin`
#     group had to be CREATED by hand; adding a user to a group that does not exist
#     grants nothing).
#   * `ORM search execution failed: ... password authentication failed for user
#     "tap_search_ro"` — which is not a password problem. The Grid-infra phase
#     provisions that role, so the role did not EXIST. PostgreSQL reports a missing
#     role as an authentication failure to avoid user enumeration, and that wording
#     sent the first diagnosis looking for a credential that was never the issue.
#   * No population applied.
#
# RAN, on that instance, as the proof: `manage.py boot` emitted "provisioned search
# role tap_search_ro with SELECT on 17 tables", "last-admin invariant OK", and
# "boot complete" — and the failing page recovered.
#
# GATED ON CODESPACES, deliberately. A developer stack must keep getting its boot from
# spawn-session.sh: that script owns the admin bootstrap and the registry row, and
# running the orchestrator twice from two owners is how you get two sources of truth
# for the same population. This closes the gap only where no other owner exists.
#
# NOT fail-closed. A boot failure here leaves an instance that still serves and can
# still be signed into, which is a better place to debug from than a container that
# refuses to start — and the message names the step for anyone reading the log.
#
# NOT for an initialized installation: its Finish (below) runs boot under the installation lock,
# and a Codespace on the initializer's road would otherwise boot twice.
if [ "${CODESPACES:-}" = "true" ] && [ -z "${TAP_INITIALIZED}" ]; then
    echo "==> Codespace: running boot orchestration (no spawn-session.sh exists here)..."
    if uv run python manage.py boot; then
        echo "==> Codespace: boot complete."
    else
        echo "==> WARN: Codespace boot orchestration FAILED. The instance will still serve," >&2
        echo "          but expect capability_denied on login and a failing search until this" >&2
        echo "          is resolved — the search role and role groups are created by this step." >&2
    fi
fi

# An initialized installation runs its own boot, as a Codespace does: no spawn-session.sh exists
# here either. The initializer runs it under the installation lock, records Finish, and on the first
# activation only prints a one-time admin enrolment link (enroll_admin, 1 h, a passkey). A failed
# boot is fatal here, unlike a Codespace's: the installation is not served half-initialized, and the
# next start runs Finish again.
if [ -n "${TAP_INITIALIZED}" ]; then
    echo "==> Installation: Finish (boot, then the first admin link once), under the installation lock..."
    if ! /app/.venv/bin/python -m tap.initialize finish; then
        emit_abort initialize "Finish failed (see above); refusing to serve a half-initialized installation"
        exit 1
    fi
fi

# Note: tailwindcss is NOT rebuilt at container start. The committed
# tap_web/static/tap_web/css/tailwind.css is served as-is. Dev work that
# touches Tailwind utility classes is expected to invoke the
# /tailwind-rebuild skill (tap_web/skills/tailwind-rebuild/SKILL.md), which
# orchestrates an on-demand install + build inside this container and
# commits the regenerated file alongside the template change. See
# tap_web/specs/spec-web-tailwind-pipeline.md.

# ---------------------------------------------------------------------------
# The web server (req-tap-serving-server).
# ---------------------------------------------------------------------------
# gunicorn with SYNC workers over tap.wsgi.application — the same server, the same worker
# class and the same static pipeline (WhiteNoise, finders, no collectstatic) in
# development and production. The delta is `--reload` and the static cache age, both
# selected by TAP_SERVE_PROFILE; see the table in req-tap-serving-delta. The Django
# development server is not a deployment target, and `runserver_nocache` retired with it —
# WhiteNoise serves /static/ with max-age=0 in the development profile, which was that
# command's whole job.
#
# `exec` the venv console script DIRECTLY, so the gunicorn arbiter is PID 1 itself: its
# death ends the container instead of leaving an unreachable instance running
# (req-tap-serving-process-failure-2). gunicorn's arbiter halts on APP_LOAD_ERROR /
# WORKER_BOOT_ERROR rather than retrying forever, so an import error at app load still
# fails in seconds — and the common case (a core module reaching a plugin-only
# dependency) is already caught upstream by `migrate`, which runs django.setup() behind
# the TAP-ABORT sentinel.
#
# NOT `exec uv run gunicorn ...` — that form shipped and was wrong (tap#502). `exec`
# replaces this shell with **uv**, which then forks gunicorn as a CHILD, so PID 1 is
# `uv run`. PID 1 in a PID namespace inherits every orphaned process and is the only
# thing that can reap it; uv does not reap. Measured on a 24h session container: 266
# zombie `git` processes out of 278 total, all PPid 1, accumulating ~11/hour and
# monotonic — the endpoint is PID-table exhaustion. gunicorn's own arbiter reaps any
# child (SIGCHLD -> reap_workers() loops on waitpid(-1, WNOHANG)); it simply was not
# PID 1, so orphans never reached it. Signal forwarding was NOT the broken half — the
# same measurement showed `uv run` relaying SIGTERM and gunicorn shutting down
# gracefully in ~2s — so reaping, not shutdown, is what this form buys.
#
# What `uv run` was doing here, named before it is dropped, because "cheapest fix" is not a
# licence to lose behaviour silently. Two things, both measured off `/proc/<pid>/environ` of
# a live `uv run` child rather than assumed: it exported VIRTUAL_ENV=/app/.venv and it
# prepended /app/.venv/bin to PATH. Both are re-established below, so the ONLY difference
# between the two forms is which process is PID 1. Dependency resolution is NOT among the
# things lost: `uv sync --all-packages` already ran above, pre-boot's plugin installs land
# in this same venv, and uv's implicit sync is additive rather than exact (see the
# TAP_SECRET_SOURCE_DISTS note above), so the serving step has none left to do. The console
# script's own shebang (#!/app/.venv/bin/python) puts it in the venv interpreter unaided —
# the PATH entry is for anything the SERVED CODE shells out to by bare name, not for
# gunicorn itself. Nothing in core resolves a venv console script that way today (the one
# runtime bare-name call is `git`, a system binary — tap/git_invocation.py), but a plugin
# collector reaching for one would break in a way no test would show, and one exported
# variable is cheaper than that failure.
#
# `init: true` in compose (tini as PID 1) would also reap, and is deliberately NOT the
# fix: it is a compose-only declaration, so the published image would stay broken under
# plain `docker run` or Kubernetes. The defect was in the image; the fix belongs here.
#
# Known limit, unchanged by this swap: `exec` means the EXIT trap above can never fire,
# so the steady_queue supervisor is reaped by the container teardown rather than the trap
# (tap#229).
# No default is re-typed here: gunicorn logs its own worker class and one "Booting worker"
# line per worker, so the running numbers are observed rather than asserted twice.
echo "==> Starting gunicorn over tap.wsgi:application (TAP_SERVE_PROFILE=${TAP_SERVE_PROFILE:-<unset -> production>})..."
# The venv environment `uv run` used to hand its child (see above). Set immediately before
# the exec so nothing earlier in this script changes behaviour.
export VIRTUAL_ENV=/app/.venv
export PATH="/app/.venv/bin:${PATH}"
exec /app/.venv/bin/gunicorn --config /app/docker/gunicorn.conf.py tap.wsgi:application
