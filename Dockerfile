# TAP Development Dockerfile
#
# Base image: a curated-minimal Wolfi base (cgr.dev/chainguard/wolfi-base) carrying exactly
# TAP's runtime binaries, per req-cicd-base-image-lifecycle-3 (Wolfi is the standard base,
# decided 2026-07-09; spike measured OS-CVEs 311→0 vs the outgoing python:3.14-slim). Wolfi
# is glibc-based; it is chosen on Python-3.14 currency, in-image host-independent FIPS
# (req-cicd-base-image-lifecycle-5/-6), and a zero-CVE floor — NOT on shipping a runtime
# package manager (TAP's deps + plugins are Python-package installs synced by uv at runtime,
# not OS-package installs; assessment record docs/misc/doc-fips-assessment-record.md L11).
#
# FIPS: this image runs crypto through the free upstream OpenSSL FIPS provider at the version
# pinned in docker/build-openssl-fips.sh (whether that version is CMVP-validated is derived
# there, never claimed here — D17), self-built in the `ossl-builder` stage and activated in-image. The mode is
# selected by a single build flag `ARG TAP_FIPS` (DEFAULT 1 — FIPS is the published artifact;
# `TAP_FIPS=0` is an explicit, never-silent escape hatch, not a silent fallback). `cryptography`
# is built --no-binary against the SYSTEM OpenSSL in BOTH modes (its wheel bundles its own
# OpenSSL — D7/L9), so the dependency closure
# is identical and only provider activation differs. A fail-closed boot self-check (`tap.fips`,
# wired in docker/entrypoint.sh) proves the DECLARED mode is the mode actually enforced, by
# executing crypto and observing a refusal — it never inspects files, because the FIPS boundary
# is the OpenSSL config, not the modules directory (L13, D15).
# Full decision record + re-runnable verification suite: doc-fips-assessment-record.md.
#
# OpenSSL line: Wolfi's `openssl-4.0`, moved from the pinned 3.6 closure on 2026-11-25 (tap#1390,
# decision D21) after upstream OpenSSL ended 3.6 support. The two Wolfi-specific defects that held
# the image on 3.6 (L18) are both explained: the "unable to fetch drbg" failure was two OpenSSL
# cores in one process (a stale wheel cache; fixed by the image-identity wipe and the tap.fips
# two-cores guard), and the missing `hashlib.md5` was Wolfi's 4.0 build dropping the MD5/SHA1
# base-provider patch its 3.6 build carries (fixed by activating OpenSSL's `default` provider for
# explicit non-security opt-outs only; docker/activate-fips-system-wide.sh). See the base stage's
# package list for the one-line rule that keeps it to one core.

# TAP_FIPS is a global build ARG so it can select the final stage below. Default 1 (FIPS on).
ARG TAP_FIPS=1

# How FIPS is activated, independent of whether it is on at all (TAP_FIPS above). DEFAULT
# "system": edits Wolfi's own stock /etc/ssl/openssl.cnf in place, so FIPS is the actual OS-level
# default and the file's own RFC 9325 TLS hardening policy ([ssl_module] -> crypto_policy) is
# preserved rather than silently discarded. "legacy" is the original mechanism (a separate
# generated file + OPENSSL_CONF override) kept as an instant rollback with no code change if the
# system-wide approach surfaces a problem the legacy one did not have. See
# docker/activate-fips-system-wide.sh and doc-fips-assessment-record.md for the decision record.
ARG TAP_FIPS_ACTIVATION=system

# The Wolfi base, pinned tag@digest, written ONCE here (req-cicd-base-image-labels): every
# FROM below uses it, and the two OCI base-image labels in `base` are derived from it, so the
# pin and the labels cannot disagree. Renovate's dockerfile manager reads this ARG's default.
ARG WOLFI_BASE=cgr.dev/chainguard/wolfi-base:latest@sha256:cfff18f50a493b2187d38f35387a4ba2c906ecbc9fc80c3434fdb526837ed063

# Base images are pinned tag@digest (req-cicd-base-image-lifecycle-1): wolfi-base:latest
# rotates its digest DAILY, which invalidated every downstream layer (apk toolchain, the
# OpenSSL FIPS compile) on the first CI build of each day — and silently changed the FIPS
# build environment. Pinning makes bumps deliberate, reviewed commits (Renovate wiring is
# the deferred automation). Bump procedure: the WOLFI_BASE ARG above in ALL THREE Dockerfiles
# (this one, docker/postgres/Dockerfile and docker/nginx/Dockerfile, which must equal this one —
# req-tap-aws-tls-edge-5) and every COPY --from pin, in the same commit:
#   docker buildx imagetools inspect cgr.dev/chainguard/wolfi-base:latest   # new digest
#   docker buildx imagetools inspect ghcr.io/astral-sh/uv:<latest release>

# ============================================================================
# ossl-builder — compile the pinned OpenSSL FIPS provider (fips.so)
# ============================================================================
# Only built when the FIPS variant is selected (BuildKit prunes it for TAP_FIPS=0, since
# nothing COPYs from it in the fips-0 path). We run the pinned fips.so module against
# the base's MODERN libcrypto at runtime — OpenSSL guarantees a certified fips.so is
# binary-compatible with any LATER libcrypto, so OpenSSL 3.0's LTS-EOL is irrelevant (D4).
FROM ${WOLFI_BASE} AS ossl-builder
# Wolfi's apk repo flakes under load (observed 2026-08-16: HTTP 403s mid-install;
# 2026-08-20: fetch error on one package) — bounded retry with backoff, failing
# closed after 3 attempts. apk add is idempotent across retries.
RUN for i in 1 2 3; do \
      if apk add --no-cache build-base perl linux-headers curl gpg gpg-agent; then break; fi; \
      echo "apk add failed (attempt $i/3)" >&2; \
      if [ "$i" -eq 3 ]; then exit 1; fi; \
      sleep $((i*10)); \
    done
# Fetching the OpenSSL source, proving it is the source upstream published, and compiling the
# FIPS provider are ALL in docker/build-openssl-fips.sh — the pinned version, both integrity
# gates, the confinement the signature check runs under, and the bump procedure. It is the most
# security-significant step in this build, which is exactly why it is a readable, reviewable
# script and not an `&&`-chained RUN. docker/postgres/Dockerfile runs the SAME script against the
# SAME pins, so the two images cannot drift into different trust stories for the same fips.so.
COPY docker/openssl-release-keys.asc docker/build-openssl-fips.sh /opt/ossl/
RUN /opt/ossl/build-openssl-fips.sh

# ============================================================================
# base — the common runtime (identical for both FIPS modes)
# ============================================================================
FROM ${WOLFI_BASE} AS base
ARG WOLFI_BASE

# What this image is built on, recorded in the image itself (OCI image-spec pre-defined
# annotations) so a consumer reads the base from the image, not from this Dockerfile.
# Derived from the one pin at the top by Dockerfile variable expansion: name is everything
# before the @, digest everything after it (req-cicd-base-image-labels).
LABEL org.opencontainers.image.base.name="${WOLFI_BASE%%@*}" \
      org.opencontainers.image.base.digest="${WOLFI_BASE##*@}"

# Prevents Python from writing .pyc bytecode files to disk (waste + stale-cache risk).
ENV PYTHONDONTWRITEBYTECODE=1
# Forces unbuffered stdout/stderr so logs appear immediately in `docker compose logs`.
ENV PYTHONUNBUFFERED=1
# UV hardlinks between layers cause issues in Docker; copy instead.
ENV UV_LINK_MODE=copy

WORKDIR /app

# System-level runtime binaries — named, itemized attack-surface line-items
# (req-cicd-base-image-lifecycle-3), kept current by the auto-patch loop (-1).
#   Runtime:
#   - python-3.14/python-3.14-base/python-3.14-dev: the interpreter (Wolfi ships /usr/bin/python
#     -> python3 -> python3.14).
#   - git: uv shells out to it for git-source package-mode plugin installs (req-boot-install-section).
#     Wolfi's git porcelain in /usr/libexec/git-core are shell scripts needing sed/grep — both
#     present via busybox on wolfi-base (verified), so no extra apk (assessment record L3).
#   - bash: docker/entrypoint.sh is a bash script.
#   - postgresql-18-client/postgresql-18-dev: pg_isready/psql for Django + pg_dump/pg_restore for
#     the pre-boot pre-migrate snapshot (tap/preboot.py, req-boot-snapshot). Wolfi ships 18.x; a
#     newer pg_dump dumps the older PG16 server fine.
#   - libpq-18: the actual shared library (libpq.so.5) psycopg[c]'s compiled extension dynamically
#     links against. A SEPARATE Wolfi package from postgresql-18-client (which is just the CLI
#     tools) — named explicitly for exactly the reason below.
#   - curl: docker/install-tailwindcss.sh; also in-container debugging.
#   - tzdata: the IANA zoneinfo DB Debian slim shipped implicitly but Wolfi's minimal base
#     does not; without it Python's zoneinfo cannot resolve settings.TIME_ZONE and boot aborts.
#   - openssl-4.0: the CLI + libs. fipsinstall (build-time, fips-1 stage) needs it; also
#     debugging. NAMED explicitly, not the bare `openssl` alias — see below.
#   - krb5-libs, libldap-2.7: pulled in by libpq (GSSAPI and LDAP support), NAMED so they
#     resolve to builds on the same OpenSSL as everything else — see below.
#   Build toolchain for `cryptography` --no-binary (D7 — applies in BOTH FIPS modes, so it lives
#   here in base, not in the FIPS stage): the sdist compiles a Rust + C extension against the
#   system OpenSSL headers at `uv sync` time (dev installs at runtime, not image build).
#   - build-base: gcc/make/libc headers.
#   - rust: cargo + rustc for cryptography's Rust extension.
#   - openssl-4.0-dev: system OpenSSL headers cryptography links against.
#   - pkgconf: pkg-config, used by the build to locate OpenSSL.
#   - postgresql-18-dev also provides pg_config + libpq headers so psycopg's `[c]` extra builds
#     against the SYSTEM libpq (linking the system OpenSSL / FIPS provider) rather than the
#     `[binary]` wheel's private bundled libpq+OpenSSL, which fails SCRAM under FIPS (pyproject.toml).
#   SAML signature checking (tap_auth/specs/spec-tap-auth-saml-v0.md, req-tap-auth-saml-dependency):
#   `xmlsec` and `lxml` build --no-binary like `cryptography`, so their wheels' bundled OpenSSL
#   and libxml2 never load. In every image (owner ruling S1); imported only where a record names a
#   `saml` provider. These system packages land one image ahead of the Python bindings (tap#1985),
#   so a stack that syncs the bindings on the published image can build them (owner ruling Q220a).
#   - xmlsec, xmlsec-openssl: libxmlsec1 and its OpenSSL crypto backend. Both link
#     `so:libcrypto.so.4` (APKINDEX, 1.3.13-r1), the one OpenSSL line below; python-xmlsec links
#     the openssl backend directly, so no crypto library is loaded by name at run time.
#   - libxml2-16, libxslt: the ONE libxml2 lxml and xmlsec both link (python-xmlsec refuses a
#     mismatch at import). `libxml2-16` replaces the `libxml2` package an earlier dependency pulled
#     in; it is named so the soname package cannot drift apart from libxml2-dev.
#   - libxml2-dev, libxslt-dev, xmlsec-dev: the headers both sdists compile against.
#
# ONE OpenSSL line in the process: Wolfi's `openssl-4.0` (tap#1390, decision D21). Every package
# that loads libcrypto in a TAP process links `libcrypto.so.4`/`libssl.so.4`: CPython's
# `_hashlib`/`_ssl`, `cryptography` (built --no-binary against `openssl-4.0-dev`), and libpq with
# its two transitive crypto users, krb5 (`libk5crypto.so.3`) and LDAP (`libldap.so.2`). The FIPS
# provider stays the self-built 3.5.9 `fips.so`; OpenSSL supports a 3.x provider
# under a 4.0 libcrypto (its FIPS module support policy; upstream tests the pairing nightly).
#
# Why each name is explicit, and why the bare `openssl`/`openssl-dev` alias is NOT used: Wolfi
# moves its packages between OpenSSL lines one package at a time, and a package left to resolve
# on its own can land on the other line and load a SECOND OpenSSL core into the process (tap#931,
# L18). Each vector was found by a failure or by the tap.fips two-cores guard, never by a
# changelog: python-3.14 and libpq-18 (2026-10, tap#933), krb5-libs (2026-10, the guard), and
# libldap (2026-11-25, the guard: apk resolved `libldap-2.6`, every build of which still links
# `libcrypto.so.3`; `libldap-2.7` links `.so.4`). The bare `openssl` alias went back to 3.6.5 on
# 2026-11-23, so naming it would now pull the OTHER line. The guard, not any pin, is the actual
# protection for the class; these names keep the build from tripping it.
#
# These are exact revision pins so a rebuild is reproducible. Renovate tracks every name here
# (renovate.json5); a bump re-runs the cold-boot gate, which runs the two-cores guard. Before
# moving the line again, re-check each package's `so:libcrypto` dependency in the APKINDEX.
#
# `py3-pip-wheel` is pulled in by python-3.14-base and pinned here for a different reason: the
# registry build cache keeps this layer while the line is unchanged, so a fixed Wolfi revision
# never reached the image (v0.3.2 CVE gate: CVE-2026-114613 in 26.2.2-r0, fixed in -r1). The pin
# changes the line and so busts the cache. Renovate tracks it with the names above (tap#1643);
# TAP never runs pip, the package only arrives as python-3.14-base's dependency.
RUN for i in 1 2 3; do \
      if apk add --no-cache \
    python-3.14=3.14.11_git20261209-r0 \
    python-3.14-base=3.14.11_git20261209-r0 \
    py3-pip-wheel=26.3.1-r0 \
    git \
    bash \
    postgresql-18-client=18.7-r3 \
    libpq-18=18.7-r3 \
    krb5-libs=1.22.3-r0 \
    libldap-2.7=2.7.2-r2 \
    curl \
    tzdata \
    openssl-4.0=4.0.4-r4 \
    openssl-4.0-libcrypto=4.0.4-r4 \
    openssl-4.0-libssl=4.0.4-r4 \
    build-base \
    rust \
    openssl-4.0-dev=4.0.4-r4 \
    pkgconf \
    python-3.14-dev=3.14.11_git20261209-r0 \
    postgresql-18-dev=18.7-r3 \
    xmlsec=1.3.13-r1 \
    xmlsec-openssl=1.3.13-r1 \
    xmlsec-dev=1.3.13-r1 \
    libxml2-16=2.15.4-r6 \
    libxml2-dev=2.15.4-r6 \
    libxslt=1.1.45-r8 \
    libxslt-dev=1.1.45-r8 \
      ; then break; fi; \
      echo "apk add failed (attempt $i/3)" >&2; \
      if [ "$i" -eq 3 ]; then exit 1; fi; \
      sleep $((i*10)); \
    done

# Copy the UV binary from the official UV image (no package manager needed).
COPY --from=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /uvx /bin/

# Dependency installation runs at container START via docker/entrypoint.sh, NOT at image
# build: the compose bind mount `.:/app` overrides /app and /app/.venv + the uv cache are
# named volumes, so a build-time `uv sync` is hidden and can fossilize a corrupted uv state
# into the layer cache. We still carry the lock + pyproject so the image has them.
COPY pyproject.toml uv.lock* ./

# ============================================================================
# deps-warm — pre-compiled wheel cache (the req-cicd-build-once-artifact warm path)
# ============================================================================
# Branches from base BEFORE any source COPY, so this layer is keyed on
# pyproject.toml + uv.lock alone (the uv workspace is intentionally empty — the
# lock holds only the core closure) and survives every source-only commit. The
# expensive FIPS-mandated source compiles (cryptography --no-binary, psycopg[c])
# happen here — once per lockfile change per publish, not once per developer
# boot. What ships is the resulting UV CACHE (built + downloaded wheels), NOT
# the venv: the runtime venv is always created by `uv sync` in the container
# (the long-proven path — a cp-seeded venv behaved differently under uv on the
# CodeBuild runner; see tap/preboot.py _VENV_DIR history), which then installs
# from this cache in seconds instead of compiling. Not the fossilization the
# compose comments warn about: --frozen rebuilds this stage from scratch in a
# clean layer whenever the lock changes.
FROM base AS deps-warm
RUN uv sync --frozen --all-packages
# Bridge for tap#1985 (owner ruling Q225a): pre-build the SAML bindings' wheels into this cache
# one image ahead of the lockfile that names them. They build --no-binary against the system
# libxml2/xmlsec above; from source they take ~135 s with no output, which the lean-boot gate
# reads as a hang, while a seeded `uv sync` takes ~1 s. Versions and sdist hashes are copied
# from tap#1985's uv.lock. tap#1985 removes this step: once the lock names them, the sync
# above builds the same wheels, so main never carries these pins twice.
# Run from /tmp with --no-config: the project's pyproject constraints are not hash-pinned. Its
# build-constraint-dependencies floor (wheel>=0.46.2, pyproject.toml) is restated so these builds
# see the same build-tool floor `uv sync` applies.
RUN cd /tmp && uv venv -q --no-config /tmp/saml-prebuild \
 && printf '%s\n' \
      'lxml==6.2.1 --hash=sha256:6cb01e7459e7a99d0e446ef323ec4e2c50549407d606756d1ed5f3e0dc82b8c6' \
      'xmlsec==1.3.18 --hash=sha256:84e29528b98b623ca3cf0495e46a6973513c0e7a525d23ae642277d6f29890cb' \
      > /tmp/saml-prebuild.txt \
 && printf '%s\n' 'wheel>=0.46.2' > /tmp/saml-build-constraints.txt \
 && uv pip install -q --no-config --python /tmp/saml-prebuild --require-hashes \
      --build-constraint /tmp/saml-build-constraints.txt \
      --no-binary lxml --no-binary xmlsec -r /tmp/saml-prebuild.txt \
 && rm -rf /tmp/saml-prebuild /tmp/saml-prebuild.txt /tmp/saml-build-constraints.txt
# Hash manifest of the freshly-built cache, generated INSIDE this attested build
# (req-cicd-supply-chain-provenance-2). Relative paths; written OUTSIDE the tree so
# it never lists itself. COPY'd after the sync RUN so lock-keyed layer caching of
# the expensive sync survives verifier-script edits.
COPY docker/seed_manifest.py /seed_manifest.py
RUN python3 /seed_manifest.py generate /root/.cache/uv /root/uv-cache-seed.manifest.json

# ============================================================================
# js-vendor — browser-library closure via npm (req-cicd-sbom-13, adopt-native:
# the ecosystem's registry + lockfile + integrity, merged at the lockfile seam).
# The four libs the UI loads (htmx/echarts/tabulator + cytoscape) arrive by
# `npm ci --ignore-scripts` against the committed package-lock.json — the bytes
# never live in git. Files are staged under the SAME app-relative static names
# the templates reference, so {% static %} lookups are unchanged; the lock rides
# along into the image as the SBOM's declared-closure source (the js analog of
# uv.lock). The toolchain is Wolfi's own node + npm packages, installed on the
# SAME digest-pinned wolfi-base as every other stage (req-cicd-base-image-sourcing):
# no second registry to pull from. This stage used to pull node:24-alpine
# anonymously from public.ecr.aws, whose per-IP data cap failed CI builds when
# many repos built at once. Package versions are pinned exactly and Renovate
# tracks both names (renovate.json5, the apk-pins group; tap#1643).
# The output is the lockfile's bytes, not the toolchain's: `npm ci` verifies every
# tarball against the lock's integrity hash, so a toolchain bump cannot change them.
# ============================================================================
FROM ${WOLFI_BASE} AS js-vendor
# Same bounded apk retry as the stages above (Wolfi's repo flakes under load).
RUN for i in 1 2 3; do \
      if apk add --no-cache nodejs-24=24.22.3-r2 npm=12.0.2-r0; then break; fi; \
      echo "apk add failed (attempt $i/3)" >&2; \
      if [ "$i" -eq 3 ]; then exit 1; fi; \
      sleep $((i*10)); \
    done
WORKDIR /vendor
COPY package.json package-lock.json ./
# npm runs UNPRIVILEGED (defense-in-depth on top of --ignore-scripts: a
# hostile tarball extraction lands as `node`, not root; also SonarCloud
# S6471). Wolfi ships no `node` account, so root creates one (uid/gid 1000,
# as on the official node images) and prepares the target dirs.
RUN addgroup -g 1000 node \
 && adduser -D -u 1000 -G node -h /home/node node \
 && mkdir -p /opt/tap-static-vendor/tap_web/js/lib /opt/tap-static-vendor/tap_web/css/lib /opt/tap-static-vendor/tap_viz/js/lib \
 && chown -R node:node /vendor /opt/tap-static-vendor
USER node
RUN npm ci --ignore-scripts --loglevel=error \
 && cp node_modules/htmx.org/dist/htmx.min.js       /opt/tap-static-vendor/tap_web/js/lib/ \
 && cp node_modules/tabulator-tables/dist/css/tabulator.min.css /opt/tap-static-vendor/tap_web/css/lib/ \
 && cp node_modules/echarts/dist/echarts.min.js     /opt/tap-static-vendor/tap_web/js/lib/ \
 && cp node_modules/tabulator-tables/dist/js/tabulator.min.js /opt/tap-static-vendor/tap_web/js/lib/ \
 && cp node_modules/cytoscape/dist/cytoscape.min.js /opt/tap-static-vendor/tap_viz/js/lib/ \
 && cp package-lock.json /opt/tap-static-vendor/package-lock.json

# ============================================================================
# app — source + entrypoint on top of base; carries the wheel-cache seed
# ============================================================================
FROM base AS app

# Copy the rest of the application code (frequently-changing layer, after deps).
COPY . .

# Pre-compiled wheel cache. docker/entrypoint.sh copies it into the (named-
# volume) uv cache on first boot when that volume is empty; `uv sync` then
# creates the venv from cached wheels — no compile. Explicit entrypoint copy
# from /opt on purpose: avoids depending on Docker volume-init semantics.
# sbom-allow(req-cicd-sbom-2): the wheel-cache seed is available-bytes infra, deliberately EXCLUDED from the SBOM
COPY --from=deps-warm /root/.cache/uv /opt/uv-cache-seed
# The seed's build-time manifest + the stdlib verifier, baked at a bind-mount-proof
# path (the /app copy is shadowed by the dev bind mount, like entrypoint.sh).
# The entrypoint verifies seed-vs-manifest BEFORE seeding an empty cache volume;
# present-but-invalid aborts, absent degrades (req-cicd-supply-chain-provenance-2).
# sbom-allow(req-cicd-supply-chain-provenance-2): the seed's integrity manifest — verification data, not a component
COPY --from=deps-warm /root/uv-cache-seed.manifest.json /opt/uv-cache-seed.manifest.json
COPY docker/seed_manifest.py /usr/local/lib/tap/seed_manifest.py

# Vendored browser libs + their lockfile (js-vendor stage above). Outside /app on
# purpose: the dev bind mount shadows /app, and these files must come from the
# attested image, not the working tree (which no longer carries them).
# sbom-allow(req-cicd-sbom-13): declared by its OWN lockfile seam — package-lock.json rides in the tree and the scan catalogs it
COPY --from=js-vendor /opt/tap-static-vendor /opt/tap-static-vendor

# Note on tailwindcss: the image does NOT carry the binary. The /tailwind-rebuild skill
# installs it on demand into the tailwind_bin volume; the committed
# tap_web/static/tap_web/css/tailwind.css is served as-is. See spec-web-tailwind-pipeline.md.

# ============================================================================
# Runtime user — the serving stage does not run as root (tap#754)
# ============================================================================
# The stage that SERVES REQUESTS runs unprivileged. `USER nonroot` itself is one line
# (at the bottom of `final`, after the fips stages' root-only RUNs); what needs stating
# is the directory preparation here, because every writable path the container touches
# at runtime is a MOUNT, and a mount's ownership is not something the entrypoint can fix
# once it has dropped root.
#
# Two ownership facts do the work:
#
#  1. A fresh NAMED VOLUME inherits the ownership and mode of the image directory at its
#     mount path — including when that path is nested under a bind mount (verified on
#     Docker Desktop 2026-09-22 with /app/.venv under `.:/app`). So `/app/.venv`,
#     the uv cache and `/opt/tailwind` are created HERE, owned and group-writable, and
#     the volumes Docker creates for them come out writable by the runtime user. A path
#     NOT created here gets a root-owned mountpoint and a container that dies at `uv sync`.
#
#  2. Group 0 + `g+rwX`, not `nonroot:nonroot` alone, because the uid is not fixed in
#     development. The `.:/app` bind mount is host-owned, so on Linux (CI, Codespaces,
#     a Linux workstation) the container has to run as the HOST's uid or it cannot write
#     the tree it is serving from — `scripts/dc` passes that uid through as `TAP_UID`
#     (docker-compose.yml `user:`). That uid has no passwd entry, so HOME is declared
#     explicitly below rather than resolved from /etc/passwd. The published image's own
#     default stays `nonroot` (65532), which is what a plain `docker run` gets.
#
# `/var/lib/tap/plugin-data` is the plugin data volume's mount path (req-tap-plugin-datadir-root-3):
# created here for the same reason as fact 1, so the named volume comes out owned by the runtime
# user. Verified on Linux 2026-11-17: without this line a fresh volume there is root:root 0755 and
# the mount gate refuses it as unwritable. It lands BEFORE the compose files mount the volume
# (tap#1207): spawn and the lean-boot gate run the PUBLISHED image, so the compose half can only
# follow once an image carrying this path has been published.
#
# `/var/lib/tap/files` is the file store volume's mount path (specs/spec-tap-file-store.md,
# req-tap-files-root), prepared for the same reason and landing the same way: image first, compose
# after the image is published (tap#1208).
#
# `/run/tap` holds the persisted TAP_PLUGINS set. It is a directory in the image's
# writable layer — NOT a tmpfs, despite what the entrypoint comment used to say — so it
# is fresh per container either way, and it has to be prepared here because `/run` itself
# is root-owned and a non-root process cannot create a path in it.
RUN mkdir -p /app/.venv /home/nonroot/.cache/uv /opt/tailwind /run/tap /var/lib/tap/plugin-data /var/lib/tap/files \
 && chown -R nonroot:0 /app/.venv /home/nonroot /opt/tailwind /run/tap /var/lib/tap/plugin-data /var/lib/tap/files \
 && chmod -R g+rwX /app/.venv /home/nonroot /opt/tailwind /run/tap /var/lib/tap/plugin-data /var/lib/tap/files \
 && install -d -o nonroot -g 0 -m 0700 /var/lib/tap/installation
# /var/lib/tap/installation is the mount point of an installation's state volume (tap.initialize,
# req-tap-bake-installation-identity): a fresh named volume takes this directory's owner and mode,
# so the serving user can write the identity and nobody else in the container can read it.

# HOME is declared, not inherited: under the dev `user:` override the runtime uid has no
# /etc/passwd entry, so Docker would hand it HOME=/ and uv, git and anything else reaching
# for a home directory would write into the image root (or fail).
ENV HOME=/home/nonroot
# uv's cache, which used to sit at /root/.cache/uv — literally root's home — and is the
# mount target of the per-project `uv_cache` volume. Named explicitly rather than left to
# uv's $HOME-relative default so the compose mount target and the entrypoint's seed
# destination are the same string in both places.
ENV UV_CACHE_DIR=/home/nonroot/.cache/uv

EXPOSE 8000

# The entrypoint runs uv sync, the FIPS self-check, pre-boot, migrate, then the server.
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
CMD ["/entrypoint.sh"]

# ============================================================================
# HEALTHCHECK — the container says whether it is fit to serve (req-tap-health-exposure-6)
# ============================================================================
# Declared HERE, in the image, not on the compose service: a compose-only health check is
# absent from the published artifact and therefore absent under `docker run` and under a plain
# `docker compose` from another file — the lesson of tap#502, where a property asserted in one
# place was untrue in the artifact that ships. Compose can still override this per deployment;
# it can no longer be the only place it exists.
#
# WHO ACTUALLY READS IT — stated narrowly on purpose, because "any orchestrator gets it"
# would be exactly the false declaration this epic exists to remove. Three different answers:
#   - READS IT, AND DOES NOTHING BUT REPORT: the Docker engine (`docker ps`, `docker inspect`)
#     and Compose, which also gates `depends_on: condition: service_healthy` on it. This is the
#     deployment this repo actually ships, and the one the numbers below are chosen for.
#     Podman and nerdctl read it the same way.
#   - DOES NOT READ IT AT ALL: **Kubernetes.** It ignores image health metadata and requires
#     `readinessProbe` / `livenessProbe` in the Pod spec. A future Kubernetes deployment
#     declares its own; this line will not cover it.
#   - READS IT AND *ACTS*: **Swarm** (`docker stack deploy` / `docker service`) treats a failed
#     image health check as task failure and REPLACES the replica. Under Swarm this check would
#     therefore do the precise thing tap_health/selection.py refuses to allow — turn a Postgres
#     or cache outage into a replica-replacement loop, because every probe in `readiness` checks
#     a dependency a restart does not fix. **A Swarm deployment MUST override or disable this
#     HEALTHCHECK, or move to a liveness-only set first.** The same warning applies to any
#     runtime that maps image health onto replacement. This is not a hypothetical caveat: it is
#     the one deployment shape in which the "informational" property below stops being true.
#     A warning is not a safeguard, and that is a decision, not an oversight: the options and
#     the done-test for choosing one are Issue# 545 - tap (an L — the question is unsettled).
#
# WHAT IT RUNS. `manage.py health --set readiness`, executed INSIDE the container by Docker.
# That is exactly the network-free projection req-tap-health-exposure-2 already built and the
# spawn gate already uses; it adds no endpoint, no route, and no listening socket.
#
# THE PROBE IS A FRESH PROCESS, NOT THE SERVER'S. Docker does not run it through
# docker/entrypoint.sh, so three things are worth stating rather than assuming:
#   - The venv interpreter is named ABSOLUTELY, because the probe inherits none of the
#     environment the entrypoint exports for the server (VIRTUAL_ENV / PATH).
#   - It runs as the SAME uid as the server: this image declares no `USER` in the runtime
#     stages and the entrypoint drops no privileges, so both are root. The probe is not more
#     privileged than the process it reports on.
#   - `TAP_PLUGINS` is not inherited either — but the entrypoint already PERSISTS the resolved
#     plugin set precisely so sibling execs that do not inherit its shell env read the same
#     authoritative set (see entrypoint.sh, the plugin-loading-race note). The probe is one of
#     those siblings. It costs one short-lived database connection per run, released when the
#     process exits.
#
# WHY `readiness` AND NOT `liveness`. Liveness answers one question: would RESTARTING fix it?
# Every probe registered today checks something a restart does not fix — Postgres, the cache
# table, migration state, secret material on disk — so calling them liveness would turn a
# database outage into a restart loop (tap_health/selection.py states this at length).
# `liveness` resolves to zero probes and reports `unknown`, never `healthy`; `readiness` is
# the only populated set.
#
# AND IT DOES SEE A WEDGED SERVER. "Dependency probe" is about restart-fixability, not about
# blindness to the web process: `readiness` includes http.web and http.api, which GET the
# LOOPBACK `TAP_HEALTH_SELF_URL` and read the auth responses (302 into the login wall, 401 on
# the API) as proof that the WSGI stack, the middleware chain and the auth layer all executed.
# A wedged or dead gunicorn fails those. That is why this catches the 2026-09-15 shape:
# connection exhaustion failed `db`, `http.web` AND `http.api` together. What it does NOT see
# is a fault that leaves all three answering correctly.
#
# WHERE ITS OUTPUT GOES. Docker records each run's stdout/stderr into the container's
# `State.Health.Log` (last few results, truncated), readable by `docker inspect`. The CLI is a
# TRUSTED surface and prints `report.full()` — per-probe `detail` and machine `code`, not the
# coarse scorecard — so this is a real sink, and named here rather than left to be discovered.
# It is NOT a new disclosure: reading `State.Health.Log` needs the Docker socket, which is
# root-equivalent on the host and already permits `docker exec` into this container. The
# projection boundary (req-tap-health-exposure-3) is unchanged — it governs the UNTRUSTED
# tier, and this check stands entirely inside the trusted one. What makes that reasoning
# load-bearing rather than obvious is what the probes PUT in `detail`: probe_db, probe_cache
# and probe_queue emit a raw `str(exc)`. Tracked as Issue# 546 - tap.
#
# WHAT THIS DOES NOT BUY. **Docker does not restart an unhealthy container.** The restart
# policy reacts to container EXIT, not to health status; `restart: unless-stopped` ignores
# health entirely. An unhealthy container reads `(unhealthy)` in `docker ps` and nothing else
# happens. What this buys is visibility and `depends_on: condition: service_healthy` at
# startup. Auto-recovery is a separate, unmade decision — and per the Swarm note above, the
# runtimes that WOULD act on this signal are the ones where a readiness-based check is the
# wrong thing to give them.
#
# THE NUMBERS, each with its reason (a number without a reason is the defect this epic exists
# to remove). Measured in-container, direct venv binary: the command takes 2-3s, of which
# `django.setup()` alone is 2.25s. The probes themselves are milliseconds, so a NARROWER
# selection set would save nothing — trimming probes trims the free part. The lever is
# frequency, not weight.
#
#   --interval=120s      The failure this epic opened on ran for NINETEEN HOURS. A 60s
#                        detection window buys nothing over a 120s one, and the cost is
#                        linear in frequency: ~2.5s of CPU per probe is ~2% of one core at
#                        120s and ~4% at 60s. 120s is the cheapest interval that still
#                        detects an outage far faster than a human does.
#   --timeout=30s        Two bounds meet here. (a) It must not outlive the worker watchdog it
#                        sits beside (gunicorn `timeout`, 60s — tap#504): a health check that
#                        can still be running after the arbiter has already SIGABRTed a worker
#                        is reporting on a process that no longer exists. (b) 30s is the
#                        statement bound (`TAP_SEARCH_STATEMENT_TIMEOUT`), the same ceiling
#                        every other database wait in this stack uses. Against a measured
#                        2-3s that is ~10x headroom for a loaded host. It also matters because
#                        `run_health()` has no runner-level time budget in v0 (the http.web /
#                        http.api probes carry their own 2s socket timeout; the `db` probe
#                        does not) — so this IS the bound on a hung probe, and Docker scoring
#                        a timed-out check as a failure is the correct reading.
#   --start-period=240s  Pre-boot, migrate and plugin seeding take roughly 180s. Failures
#                        inside the start period do not count toward `retries` and the
#                        container reads `starting`, so this is what keeps a NORMAL startup
#                        from ever flapping to `unhealthy`. 240s is 180s plus a 60s margin for
#                        a cold cache or a slow host. (No `--start-interval`: the first probe
#                        lands at t=120s, already inside a boot that cannot finish before
#                        ~180s, so probing more eagerly would only burn CPU during the most
#                        contended minutes of the container's life.)
#   --retries=3          Three consecutive failures before the flip. Be precise about what
#                        that costs in wall-clock: Docker waits `interval` AFTER a check
#                        finishes, not between starts, so the window is
#                        3 x (interval + check duration) plus the gap between the outage and
#                        the next scheduled check — about 6 minutes when checks fail fast, and
#                        up to ~7.5 minutes when every attempt burns the full 30s timeout. It
#                        is deliberately NOT "interval x retries". Three absorbs two transient
#                        blips (a restarting database, a momentary connection-pool exhaustion)
#                        while staying minutes, not hours, behind a real outage.
#
# TRAP — exit code 2 is RESERVED by Docker. Docker's health contract is 0 healthy, 1 unhealthy,
# 2 reserved and documented "do not use". `manage.py health` exits 2 on a USAGE error (no
# `--set`, or an unknown selection name; `EXIT_USAGE` in tap_health/management/commands/health.py),
# and argparse exits 2 on an unknown flag. A typo in the line below would therefore hand Docker
# a reserved code and present a CONFIGURATION error as a health failure. The remedy is a test,
# not a wrapper: tap/tests/test_container_healthcheck.py parses this instruction and feeds its
# argv to the health command's OWN parser, then checks the `--set` value against
# tap_health.selection.SELECTION_NAMES. That verifies the claim against its source (remedy 2)
# rather than detecting drift afterward; a 2->1 wrapper would only have MASKED the config error
# as an outage, which is the confusion the trap is about.
HEALTHCHECK --interval=120s --timeout=30s --start-period=240s --retries=3 \
  CMD ["/app/.venv/bin/python", "/app/manage.py", "health", "--set", "readiness"]

# ============================================================================
# fips-0 — non-FIPS variant (explicit escape hatch, TAP_FIPS=0)
# ============================================================================
# Stock provider set; no fips.so, no OPENSSL_CONF override. `cryptography` is still built
# --no-binary (D7) so the closure matches the FIPS build exactly. The image declares its
# mode machine-legibly so CI, the boot record, /healthz, and an AI operator can read it
# without executing crypto (D14).
FROM app AS fips-0
ENV TAP_FIPS_MODE=0
LABEL org.tap.fips="false"

# TAP_FIPS_ACTIVATION is meaningless when FIPS is off; these are trivial aliases so the
# final stage below can select on both ARGs with ONE templated FROM (test_container_
# healthcheck.py's ancestry walker resolves exactly one level of ARG templating, so a
# second one -- e.g. a reunifying `fips-1` stage selected by TAP_FIPS_ACTIVATION -- is
# invisible to it; this keeps the whole selection a single-level template instead).
FROM fips-0 AS fips-0-legacy
FROM fips-0 AS fips-0-system

# ============================================================================
# fips-1-base — shared prerequisite for both activation mechanisms below
# ============================================================================
FROM app AS fips-1-base

# Drop our pinned provider into the base's ossl-modules dir.
COPY --from=ossl-builder /usr/local/lib/ossl-modules/fips.so /usr/lib/ossl-modules/fips.so

# fipsinstall runs the module self-tests and writes the integrity MAC (pinning fips.so's
# exact bytes). It MUST run in the final image (D5); it also proves binary-compat, since the
# base's modern `openssl` loads + self-tests our pinned module (D4).
# -pedantic (D18) is REQUIRED from the 3.5 module on: it honours the per-check switches
# fipsinstall writes (security/EMS/DRBG/key-size and the rest), and without -pedantic they are
# all written as 0, so the 3.5 module would ALLOW SHA-1 signatures the 3.0 module refused.
# tap/tests/test_fips_pedantic.py pins the flag and proves the refusal in FIPS mode.
RUN openssl fipsinstall -pedantic -out /etc/ssl/fipsmodule.cnf -module /usr/lib/ossl-modules/fips.so

# ============================================================================
# fips-1-legacy — the ORIGINAL activation mechanism: a separate generated file + an
# OPENSSL_CONF override. Kept as TAP_FIPS_ACTIVATION=legacy, an instant rollback with no
# code change, in case the system-wide mechanism below surfaces a problem this one did not
# have. See docs/misc/doc-fips-assessment-record.md for why "system" is now the default:
# this mechanism silently discards Wolfi's own RFC 9325 TLS hardening policy (its own
# [openssl_init] never sets ssl_conf), because it REPLACES openssl.cnf instead of editing it.
# ============================================================================
FROM fips-1-base AS fips-1-legacy

# openssl.cnf activating `fips` + `base` + `default` with fips=yes globally (`default` answers
# only explicit non-security opt-outs, D21 -- see docker/activate-fips-system-wide.sh).
# ORDER IS LOAD-BEARING (L1): `openssl_conf` must be in the default (pre-section) block. The
# `.include` pulls in fipsmodule.cnf, which STARTS with [fips_sect] — so it must come AFTER
# `openssl_conf`, else openssl_conf is swallowed into [fips_sect] and NO providers activate
# (the config "parses" fine but silently falls back to the default provider — the fail-open
# trap). `.include /etc/ssl/ca.cnf` restores the stock openssl.cnf include that pointing
# OPENSSL_CONF at our file otherwise displaces (else `openssl req` breaks; TLS trust is
# unaffected — L14). `base` supplies encoders/decoders (no crypto primitives) and is required
# for OpenSSL key-file I/O; it is not a hole in the boundary (L15).
RUN printf '%s\n' \
  'config_diagnostics = 1' \
  'openssl_conf = openssl_init' \
  '' \
  '.include /etc/ssl/fipsmodule.cnf' \
  '.include /etc/ssl/ca.cnf' \
  '' \
  '[openssl_init]' \
  'providers = provider_sect' \
  'alg_section = algorithm_sect' \
  '' \
  '[provider_sect]' \
  'fips = fips_sect' \
  'base = base_sect' \
  'default = default_sect' \
  '' \
  '[base_sect]' \
  'activate = 1' \
  '' \
  '[default_sect]' \
  'activate = 1' \
  '' \
  '[algorithm_sect]' \
  'default_properties = fips=yes' \
  > /etc/ssl/openssl-fips.cnf
ENV OPENSSL_CONF=/etc/ssl/openssl-fips.cnf
# The same proof the system activation runs: fips=yes governs with `default` loaded (D21).
COPY docker/prove-fips-governs.sh /opt/ossl/prove-fips-governs.sh
RUN sh /opt/ossl/prove-fips-governs.sh

# Keep OpenSSL's legacy provider unloaded, else `cryptography` re-enables MD5/DES (D8).
ENV CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1

# Declare the mode machine-legibly (D14); the boot self-check asserts it is actually enforced.
ENV TAP_FIPS_MODE=1
LABEL org.tap.fips="true"

# ============================================================================
# fips-1-system — the DEFAULT activation mechanism: edits Wolfi's own stock
# /etc/ssl/openssl.cnf in place, so FIPS is the actual OS-level default (no OPENSSL_CONF
# needed). The TLS version floor, the stock AEAD cipher suites, and the ca.cnf include
# are kept; only the post-quantum/hybrid/MLDSA directives and the legacy-provider config
# are deleted -- see docker/activate-fips-system-wide.sh for exactly what and why
# (verified directly, including a real cipher-suite-list regression an earlier version
# of this script had and review caught: deleting the suite list too, not just the
# PQC/MLDSA directives, let TLS 1.2 fall back to legacy static-RSA/SHA-1 suites).
# ============================================================================
FROM fips-1-base AS fips-1-system

COPY docker/activate-fips-system-wide.sh docker/prove-fips-governs.sh /opt/ossl/
RUN sh /opt/ossl/activate-fips-system-wide.sh

ENV CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1
ENV TAP_FIPS_MODE=1
LABEL org.tap.fips="true"

# ============================================================================
# final — select the variant by TAP_FIPS and (when FIPS is on) TAP_FIPS_ACTIVATION, in
# ONE templated FROM (see the fips-0-legacy/fips-0-system aliases above for why).
# ============================================================================
FROM fips-${TAP_FIPS}-${TAP_FIPS_ACTIVATION} AS final

# The serving stage runs unprivileged (tap#754). Declared HERE and not in `app`, because
# the fips-1 stage in between runs `openssl fipsinstall`, which writes /etc/ssl — a
# root-only step that must complete BEFORE the drop. Directory preparation is in `app`.
# 65532 is Wolfi's `nonroot`; development overrides the uid (never back to 0) via the
# compose `user:` key so the container can write the host-owned `.:/app` bind mount.
# This is NOT the build-stage `USER node` in js-vendor, which is a separate control in a
# separate stage that never ships, and stays exactly as it is.
USER nonroot
