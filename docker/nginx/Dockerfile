# TAP edge image (`tap-nginx`) — minimal Wolfi + open-source nginx + the self-built OpenSSL FIPS
# provider (version pinned, and its CMVP status derived, in docker/build-openssl-fips.sh — D17).
#
# The TLS edge for the single-box AWS deployment (specs/spec-tap-deploy-aws-core.md § "The TLS Edge
# (`tap-nginx`)", req-tap-aws-tls-edge): a buffering terminator in front of gunicorn, so a slow
# client holds an nginx connection rather than a sync worker. Ruled 2026-12-02 (D2): open-source
# nginx on the SAME digest-pinned Wolfi base, the SAME `ossl-builder` stage and the SAME activation
# script as `tap-web`, with nginx and nothing else — no Python, no TAP code
# (req-tap-aws-tls-edge-5; tap/tests/test_tap_nginx_image.py holds the three "same" facts to the
# root Dockerfile). nginx does no cryptography of its own: it links the system libssl/libcrypto, so
# it runs every handshake through the FIPS provider those libraries load, exactly as tap-web's
# CPython and libpq do.
#
# DEFERRED (Q85a, ruled 2026-12-04): req-tap-aws-tls-edge-5 also says the SBOM lists "the ACME
# client". This first image carries NO ACME client: Phase 1 supports exactly one mode,
# `tls-self-issued` behind the Terraform ALB, which needs none. The client is added, by name and
# with its own approval as a new dependency, when an ACME mode is built.
#
# Runtime contract (fixed by the deployment that runs it, tap-deploy-aws): TLS on 8443 (the host
# publishes 443:8443), the TLS directory a volume at /var/lib/tap-nginx/tls, a fresh P-384 key and
# self-issued certificate minted there at EVERY start (req-tap-aws-tls-8), and the ALB health path
# /.tap-nginx/alive answered by nginx itself on any Host (req-tap-aws-tls-9). docker/nginx/entrypoint.sh
# renders the configuration from required environment variables at start (its header lists them)
# and refuses to start on any missing or malformed one, on any TLS mode other than
# `tls-self-issued`, or on timeouts out of order. Hardening ruled in aws-box Q87/Q89a/Q89b
# (2026-12-04): gunicorn is reached by a pinned address (no resolver); only the declared hostname is
# served and any other Host is closed with 444; the client address comes from X-Forwarded-For only
# when the ALB's subnets send it, and every forwarded header gunicorn reads is set, never passed
# through; the commercial PQC/ECDSA/AES-GCM TLS profile; minimal error and maintenance pages; a
# method allowlist; JSON access logs without query strings.
#
# The whole container runs as uid/gid 101 (`USER` in the final stage): no process in it is root.
# The deployment must make the TLS directory writable by 101 and may run the container read-only
# with a tmpfs at /run/tap-nginx.
#
# No secret enters this image: the only key it ever holds is the one the entrypoint mints at start,
# into the volume.

ARG TAP_FIPS=1

# How FIPS is activated, independent of whether it is on at all (TAP_FIPS above). See the web
# Dockerfile's matching ARG and docker/activate-fips-system-wide.sh for the full rationale; all
# three images share the same script and the same decision record (§5.4).
ARG TAP_FIPS_ACTIVATION=system

# The Wolfi base, pinned tag@digest, written ONCE here (req-cicd-base-image-labels): every FROM
# below uses it, and the two OCI base-image labels in `base` are derived from it, so the pin and
# the labels cannot disagree. It must equal the root Dockerfile's pin (req-tap-aws-tls-edge-5,
# enforced by tap/tests/test_tap_nginx_image.py); bump all three Dockerfiles in one commit.
ARG WOLFI_BASE=cgr.dev/chainguard/wolfi-base:latest@sha256:0832f44406b8c9adac5783a829e2cae1daa7a7f32f56e61135f13151995385fc

# ============================================================================
# ossl-builder — compile the pinned OpenSSL FIPS provider (fips.so)
# ============================================================================
# The SAME stage as the web and db images: same base, same toolchain, same script, same pins, same
# two integrity gates (tap#221, tap#232). Build context for this image is the REPO ROOT
# (publish-images.yml), so the docker/ paths resolve.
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
COPY docker/openssl-release-keys.asc docker/build-openssl-fips.sh /opt/ossl/
RUN /opt/ossl/build-openssl-fips.sh

# ============================================================================
# base — nginx runtime (identical for both FIPS modes)
# ============================================================================
FROM ${WOLFI_BASE} AS base
ARG WOLFI_BASE

# What this image is built on, recorded in the image itself (OCI image-spec pre-defined
# annotations) so a consumer reads the base from the image, not from this Dockerfile.
# Derived from the one pin at the top by Dockerfile variable expansion: name is everything
# before the @, digest everything after it (req-cicd-base-image-labels).
LABEL org.opencontainers.image.base.name="${WOLFI_BASE%%@*}" \
      org.opencontainers.image.base.digest="${WOLFI_BASE##*@}"

# nginx-mainline: the server. Wolfi's mainline build is the one the 2026-12-02 spec probe ran
# (1.31.10, linked against `libssl.so.4`/`libcrypto.so.4`: its APKINDEX entry depends on
# so:libssl.so.4 and so:libcrypto.so.4, so it cannot resolve onto the 3.x line).
# nginx-mainline-config: its configuration package, which nginx-mainline requires (`nginx-config`);
# named so its revision is pinned too. The stock nginx.conf it ships is never read: the entrypoint
# renders the configuration into /run/tap-nginx and starts nginx with -c.
#
# One OpenSSL line, `openssl-4.0`, named explicitly with both of its library packages: the bare
# `openssl` alias went back to 3.6 on 2026-11-23, and Wolfi splits the 4.0 libraries into
# `openssl-4.0-libcrypto` and `openssl-4.0-libssl`, which a pin on the CLI alone leaves to float
# (the root and postgres Dockerfiles left them unpinned until 2026-12-12, so tap-web and tap-db
# kept the base image's libcrypto, and with it a different stock openssl.cnf, beside a newer CLI;
# they now pin both too). The CLI is here for the build-time fipsinstall and
# for the entrypoint's key and certificate minting, which therefore runs through the FIPS provider.
# Same single-core rule and history as the web image (Dockerfile, base stage; tap#1390, D21). The
# `libssl3`/`libcrypto3` (.so.3) that remain belong to `apk-tools` and never share a process with
# nginx.
#
# No bash, no tzdata, no gosu: the entrypoint is POSIX sh (busybox, in the base), nginx logs in UTC,
# and nothing needs a privilege change: the container starts as its unprivileged user.
#
# Exact revision pins, read from the Wolfi APKINDEX (apk.cgr.dev/chainguard, x86_64 and aarch64),
# 2026-12-04. Pinning also changes the `apk add` line, so a later bump busts the registry build
# cache instead of being served a stale layer. Renovate tracks every name here (renovate.json5).
RUN for i in 1 2 3; do \
      if apk add --no-cache \
    nginx-mainline=1.31.11-r0 \
    nginx-mainline-config=1.31.11-r0 \
    openssl-4.0=4.0.5_git20261222-r0 \
    openssl-4.0-libcrypto=4.0.5_git20261222-r0 \
    openssl-4.0-libssl=4.0.5_git20261222-r0 \
      ; then break; fi; \
      echo "apk add failed (attempt $i/3)" >&2; \
      if [ "$i" -eq 3 ]; then exit 1; fi; \
      sleep $((i*10)); \
    done

# The one user everything runs as, uid/gid 101 written out so the deployment can give it the TLS
# directory by number (Wolfi's package creates no account). The listeners are unprivileged ports, so
# nginx needs no root at all.
#
# Writable paths, both owned by 101 and 0700: /run/tap-nginx (the rendered nginx.conf, the pid file
# and every nginx temp path under tmp/, where buffered request and response bodies spool; a tmpfs
# when the container is read-only) and the TLS directory, matching what the deployment mounts over it.
RUN addgroup -S -g 101 nginx \
 && adduser -S -D -H -u 101 -h /run/tap-nginx -s /sbin/nologin -G nginx nginx \
 && mkdir -p /run/tap-nginx /var/lib/tap-nginx/tls \
 && chown 101:101 /run/tap-nginx /var/lib/tap-nginx/tls \
 && chmod 0700 /run/tap-nginx /var/lib/tap-nginx/tls

# Minimal error and maintenance pages, served by nginx from an internal location: no server name,
# no version.
COPY docker/nginx/errors/ /usr/share/tap-nginx/errors/

COPY docker/nginx/entrypoint.sh /usr/local/bin/tap-nginx-entrypoint
VOLUME /var/lib/tap-nginx/tls
# 8443: TLS (the host publishes 443:8443). 8080: plain HTTP, which only redirects to HTTPS
# (req-tap-aws-tls-edge-4); the Phase 1 deployment does not publish it.
EXPOSE 8443 8080

# ============================================================================
# fips-0 — non-FIPS variant (explicit escape hatch, TAP_FIPS=0)
# ============================================================================
FROM base AS fips-0
ENV TAP_FIPS_MODE=0
LABEL org.tap.fips="false"

# TAP_FIPS_ACTIVATION is meaningless when FIPS is off; see the web Dockerfile's matching
# aliases for why these exist (keeps the final stage's selection a single-level ARG
# template).
FROM fips-0 AS fips-0-legacy
FROM fips-0 AS fips-0-system

# ============================================================================
# fips-1-base — shared prerequisite for both activation mechanisms below
# ============================================================================
FROM base AS fips-1-base

# Drop our pinned provider into the base's ossl-modules dir, then fipsinstall it in-image
# (self-tests + integrity MAC). nginx links the SYSTEM libssl/libcrypto, so it inherits the
# activated provider with no rebuild.
COPY --from=ossl-builder /usr/local/lib/ossl-modules/fips.so /usr/lib/ossl-modules/fips.so
# -pedantic is required from the 3.5 module on (D18; see the web Dockerfile's matching line).
RUN openssl fipsinstall -pedantic -out /etc/ssl/fipsmodule.cnf -module /usr/lib/ossl-modules/fips.so

# ============================================================================
# fips-1-legacy — the ORIGINAL activation mechanism (separate generated file +
# OPENSSL_CONF). Kept as TAP_FIPS_ACTIVATION=legacy; see the web Dockerfile's matching
# stage and docs/misc/doc-fips-assessment-record.md for why "system" is now the default.
# The rendered nginx configuration states the protocol floor and the TLS 1.2 cipher list
# itself, so this mechanism discarding Wolfi's [ssl_module] policy does not widen either.
# ============================================================================
FROM fips-1-base AS fips-1-legacy

# fips + base + default, fips=yes globally (`default` answers only explicit non-security
# opt-outs, D21). Order is load-bearing (openssl_conf
# before the .include, else it is swallowed into [fips_sect] and nothing activates — L1);
# re-.include ca.cnf which OPENSSL_CONF otherwise displaces (L14).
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
ENV TAP_FIPS_MODE=1
LABEL org.tap.fips="true"

# ============================================================================
# fips-1-system — the DEFAULT activation mechanism: edits Wolfi's own stock
# /etc/ssl/openssl.cnf in place. See docker/activate-fips-system-wide.sh.
# ============================================================================
FROM fips-1-base AS fips-1-system

COPY docker/activate-fips-system-wide.sh docker/prove-fips-governs.sh /opt/ossl/
RUN sh /opt/ossl/activate-fips-system-wide.sh

ENV TAP_FIPS_MODE=1
LABEL org.tap.fips="true"

# ============================================================================
# final — select the variant by TAP_FIPS and (when FIPS is on) TAP_FIPS_ACTIVATION, in
# ONE templated FROM (see the fips-0-legacy/fips-0-system aliases above for why).
# ============================================================================
FROM fips-${TAP_FIPS}-${TAP_FIPS_ACTIVATION} AS final
# Set here, last, because the FIPS stages above run fipsinstall and the activation as root.
USER 101:101
# STOPSIGNAL and ENTRYPOINT follow the USER switch in this same stage, so the stage that starts the
# container also names its non-root user (Codacy/Semgrep missing-user-entrypoint reads per stage).
# SIGQUIT is nginx's graceful shutdown (finish in-flight requests); SIGTERM is its fast one.
STOPSIGNAL SIGQUIT
ENTRYPOINT ["/usr/local/bin/tap-nginx-entrypoint"]
