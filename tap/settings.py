"""
TAP Django Settings
=============================================================================
Single settings file using environment variables for configuration.
The DEVELOPMENT values live in docker-compose.yml, which is the development stack;
configuration that is unsafe when defaulted has NO default here and the artifact
refuses to start without it (req-tap-serving-fail-closed).

Key environment variables:
    DATABASE_URL    - PostgreSQL connection string (REQUIRED; no default)
    DEBUG           - Detailed error pages (default: false; development opts in)
    SECRET_KEY      - Django secret key, when the boot record declares identity.secret_key "environment"
    ALLOWED_HOSTS   - Comma-separated list of allowed hostnames
    TAP_GRID_ID     - UUIDv7 identifying this installation, when the record declares identity.grid_id "environment"
    TAP_SERVE_PROFILE - development | production (spec-tap-serving.md; default production)
    TAP_WEB_WORKERS - gunicorn sync-worker count (default 3)
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

# The settings-free serving-profile facts (worker count, dev-vs-prod column). Shared
# with the gunicorn master, which loads docker/gunicorn.conf.py before Django exists —
# so this module imports nothing from django.conf. See tap/serving.py.
# installation_identity: the boot record's declared grid id and secret key (tap#1731), settings-free.
from tap import installation_identity, serving
from tap.installation_secret import resolve_secret_key

# tap_auth owns the declaration of allauth's INSTALLED_APPS entries (the
# django-oscar pattern); settings spreads it below. Import-safe: a bare list
# constant, no Django access at module top.
from tap_auth.installed import AGENT_OAUTH_APP, ALLAUTH_APPS, SAML_APP, saml_providers_needing_xmlsec

# =============================================================================
# Paths
# =============================================================================
# BASE_DIR points to the project root (where manage.py lives)
BASE_DIR = Path(__file__).resolve().parent.parent


# =============================================================================
# Environment parsing
# =============================================================================
# One boolean parser, read by every flag below. A second one would be a second set of
# accepted spellings — and the whole point of this one is that it refuses the spellings
# it does not recognise instead of guessing (derive a fact once).
def _env_flag(name: str, default: bool) -> bool:
    """Read a boolean env var, rejecting anything that is not clearly one or the other.

    An unrecognised value RAISES rather than falling back. These flags govern transport
    security and gate enforcement, and the old shape — "anything I do not recognise is
    False" — meant `TAP_SESSION_COOKIE_SECURE=flase` silently served cookies over
    plaintext, and `TAP_DEPLOY_POSTURE_ENFORCED=flase` silently disabled the gate. A
    security flag that fails open on a typo is worse than one that is absent, because
    the configuration reads as set.
    """
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False
    raise ImproperlyConfigured(
        f"{name} must be one of true/false/1/0/yes/no/on/off (got {raw!r}). "
        "Refusing to guess: this flag governs security posture."
    )


# =============================================================================
# Security
# =============================================================================
# SECRET_KEY is used by Django for cryptographic signing:
#   - Session cookies (prevents tampering)
#   - CSRF tokens (prevents cross-site request forgery)
#   - Password reset tokens (prevents forging)
# If it changes, all active sessions are invalidated.
# If it leaks, an attacker could forge sessions and impersonate users.
# MUST be unique per installation and NEVER committed to version control.
#
# NO DEFAULT (req-tap-serving-fail-closed). It used to fall back to the literal below,
# which meant an artifact started with nothing configured came up signing sessions with a
# key published in a public repository — and passed every check that asks whether a secret
# key is CONFIGURED. A value that is present and wrong is worse than one that is missing,
# because nobody goes looking for the thing the configuration says is handled. So the
# artifact refuses to start and names what is missing.
#
# WHERE IT COMES FROM is the boot record's `identity.secret_key` (tap#1731,
# req-tap-bake-identity-declared): "mint" reads the key the initializer keeps in the installation
# volume, a `{"secret": "<scope>:<key>"}` pointer resolves it into memory from the secret store, and
# "environment" reads SECRET_KEY as before. The grid id below comes from the same declaration. Every
# process that loads settings does this, so one started beside the server (`docker exec`) signs with
# the installation's key, not with whatever the compose file's environment holds.
try:
    _TAP_IDENTITY = installation_identity.settings_identity(os.environ, resolve_secret_key=resolve_secret_key)
except installation_identity.IdentityError as _identity_error:
    raise ImproperlyConfigured(f"the installation's identity: {_identity_error}") from None
SECRET_KEY = _TAP_IDENTITY.secret_key
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "SECRET_KEY is not set. It signs session cookies, CSRF tokens and every "
        "signing.dumps in the product, so there is no safe default to fall back to. "
        "Generate one and pass it in the environment, e.g. "
        "`python -c 'from django.core.management.utils import get_random_secret_key as g; print(g())'`."
    )

# The DIGEST of the signing key the DEVELOPMENT compose stack declares — not the key.
# No longer a default, and no longer a value anything falls back to; it is named only so
# the deployment gates can REFUSE it (tap_boot/posture.py::check_deploy_posture,
# tap_grid/checks.py). Removing the default closed the inherit-it-silently path; this
# closes the copy-it-into-your-deployment path.
#
# A DIGEST, NOT THE VALUE, and it must stay that way: the gates only ever need to ANSWER
# whether the configured key is the shipped one, which a hash answers without this
# repository containing the credential. Storing the literal here put a credential-shaped
# string in a public repository that no secrets scanner can tell from one that matters —
# and the `# noqa` that silenced ruff did nothing to the scanner that was actually
# complaining. See tap/dev_credentials.py for the full reasoning before changing it back.
DEV_STACK_SIGNING_FINGERPRINT = "3ce936c9a815098c3274db4f301599b8322eff6e038bc0455e07ef2a83d7d7f7"

# DEFAULTS FALSE (req-tap-serving-fail-closed-2). Development opts IN; a deployment does
# not have to remember to opt out. Parsed by `_env_flag` rather than a second hand-rolled
# `in ("true", "1", "yes")`, so `DEBUG=flase` raises instead of quietly meaning False —
# which, for this variable, would have been the safe direction, but the parser that is
# right for one flag is right for all of them.
#
# DEBUG governs ERROR PRESENTATION ONLY (req-tap-serving-debug-scope). It does not select
# the serving profile (TAP_SERVE_PROFILE), the connection lifetime (TAP_DB_CONN_MAX_AGE),
# or static behaviour. It does still feed the two cookie-transport defaults and
# DEPLOY_POSTURE_ENFORCED below, each of which is independently overridable and named.
DEBUG = _env_flag("DEBUG", False)

# The hostnames this instance answers to. `.localhost` (note the leading dot) accepts
# `localhost` AND every subdomain of it, which is what carries the labeled multi-session
# URLs — `<label>.tap.localhost:<port>` (req-dev-multisession-browser-disambiguation).
# Django validates the Host header whether DEBUG is on or off; what DEBUG changes is only
# that an EMPTY list falls back to a permissive development default. So this list is the
# enforcement, and a deployment must name its own hostnames here: inheriting these means
# the deployment answers nothing (a loud 400), never that it answers everything.
ALLOWED_HOSTS = [
    h for h in (h.strip() for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1,.localhost").split(",")) if h
]

# Origins whose cross-origin POSTs Django trusts for CSRF. Django compares the request's
# Origin/Referer against this list SCHEME-AND-ALL, and its default is EMPTY — so the
# moment an instance is reached over a scheme or host that is not the one it thinks it is
# serving, every form post fails, login included.
#
# This is the setting a per-instance forwarded hostname needs, and it is a SEPARATE fact
# from ALLOWED_HOSTS (req-tap-serving-codespace-5). ALLOWED_HOSTS answers "is this
# Host header mine?" and takes bare hostnames; this answers "did this POST come from
# me?" and takes scheme-qualified origins. A GitHub Codespace makes the difference
# concrete: the browser reaches `https://<name>-8000.app.github.dev` while the container
# serves plain `http` behind the port forwarder, so the host matches and the ORIGIN does
# not. The symptom is a login page that renders perfectly and rejects every submission —
# which reads as a broken credential rather than as a missing setting, and is why this
# is named here rather than left to a deployment to discover.
#
# Empty by default, like Django's own: an origin list is an assertion about who fronts
# this instance, and inventing one would be guessing at the deployment's topology.
CSRF_TRUSTED_ORIGINS = [o for o in (o.strip() for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")) if o]


# =============================================================================
# Transport security posture
# =============================================================================
# Settings the deploy-posture gate has always CHECKED and that have never EXISTED.
# `tap_auth/boot.py` read them with `getattr(settings, ..., False)` — written
# defensively for settings that were expected to exist and never did — so a
# correctly-configured deployment failed the gate on two values no operator could
# set. The gate was unsatisfiable by construction, and nobody found out because
# almost nothing reached it (tap#272).
#
# Default-safe, opt-out-explicit: secure whenever DEBUG is off. A cookie marked
# secure is not sent over plaintext HTTP, so ON is correct for a deployment and
# OFF keeps `http://localhost` working in development. The env vars exist for the
# deployment that genuinely runs plaintext on a trusted network — a decision an
# operator states, never one they inherit.
SESSION_COOKIE_SECURE = _env_flag("TAP_SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = _env_flag("TAP_CSRF_COOKIE_SECURE", not DEBUG)

# Whether the deploy security posture gate ENFORCES (tap_boot/posture.py). Captured
# here, at settings-import time, from the environment the operator actually configured.
#
# It is NOT read as `not settings.DEBUG` at boot, and the reason is instructive:
# Django's test runner sets `settings.DEBUG = False` at RUNTIME, after settings are
# imported. A gate keyed on the live value therefore fires during the entire test
# suite — every boot test becomes a deployment boot and aborts on a posture no test
# environment has. That is `DEBUG` being overloaded a third time, which is precisely
# what `req-tap-serving-debug-scope` forbids, and it would have been discovered as
# "the gate is broken" rather than "the condition was wrong".
#
# So the enforcement decision is its own named setting, resolved once, overridable
# explicitly — by an operator who wants a dev-shaped box to enforce, and by a test
# that wants to exercise the gate.
# FORCE-ON ONLY. The environment variable can turn enforcement ON for a box that would
# not otherwise enforce (a developer proving the gate passes); it can NEVER turn it off.
#
# The first draft read `_env_flag(..., not DEBUG)`, which made the gate independently
# disableable: `DEBUG=false` plus `TAP_DEPLOY_POSTURE_ENFORCED=false` was a
# production-shaped boot with every posture check skipped — a fail-open bypass that did
# not exist before this change, since the old gate keyed on `DEBUG` alone. An escape
# hatch on the gate that refuses unsafe deployments is a hatch in the hull.
DEPLOY_POSTURE_ENFORCED = (not DEBUG) or _env_flag("TAP_DEPLOY_POSTURE_ENFORCED", False)

# A TLS-terminating proxy (a Codespace's port forwarder, an ALB, nginx) speaks
# plaintext to the container, so Django sees an insecure request: it would refuse
# to set a secure cookie and `request.is_secure()` would lie. This names the header
# to believe instead.
#
# UNSET by default, deliberately. Trusting a forwarded header means trusting
# whoever can set it — and if requests can reach the container without passing the
# proxy, any client can claim HTTPS by sending the header itself. Set this only
# where a proxy you control strips and re-sets it on every request
# (req-tap-serving-proxy). Format: "HEADER_NAME,value", e.g.
# "HTTP_X_FORWARDED_PROTO,https".
# The header and the peers allowed to send it are ONE declaration (tap.serving.trusted_proxy,
# tap#503), read here and by gunicorn: TAP_SECURE_PROXY_SSL_HEADER plus TAP_TRUSTED_PROXY_IPS.
# Django believes the header from any peer once this is set, so
# tap.proxy_trust.UntrustedForwardedHeaderMiddleware drops it from undeclared peers first.
#
# TAP_TRUSTED_PROXY_COUNT (required, no default; req-tap-serving-proxy-6) is how many proxies
# stand in front of TAP, each adding one X-Forwarded-For entry. tap.proxy_trust.client_ip reads
# the client address from that header only when the peer is a declared proxy, and is the one
# client address allauth's rate limits and any other per-address throttle key on
# (req-tap-serving-proxy-5, tap#706).
from tap.serving import TrustedProxyError, trusted_proxy, trusted_proxy_count  # noqa: E402

try:
    TAP_TRUSTED_PROXY = trusted_proxy()
    TAP_TRUSTED_PROXY_COUNT = trusted_proxy_count(TAP_TRUSTED_PROXY)
except TrustedProxyError as exc:
    raise ImproperlyConfigured(str(exc)) from None
SECURE_PROXY_SSL_HEADER: tuple[str, str] | None = (
    (TAP_TRUSTED_PROXY.header, TAP_TRUSTED_PROXY.value) if TAP_TRUSTED_PROXY else None
)

# =============================================================================
# Serving Profile
# =============================================================================
# WHICH SERVER is running, and therefore which column of the dev/prod delta applies
# (req-tap-serving-delta). Both columns run gunicorn with sync workers over
# tap.wsgi.application and WhiteNoise over the same finders; the delta is the reloader,
# the static cache age, and DEBUG.
#
# Deliberately NOT derived from DEBUG. DEBUG governs error presentation only
# (req-tap-serving-debug-scope): coupling serving behavior to it is precisely how
# `DEBUG=false` came to UNSTYLE the product rather than harden it, and rebuilding that
# coupling one layer up is the trap spec-tap-serving.md exists to close.
#
# The values are derived in tap/serving.py, which the gunicorn master also reads
# (docker/gunicorn.conf.py) — one function, two consumers, no second copy of the default.
TAP_SERVE_PROFILE = serving.serve_profile()

# Gunicorn sync-worker count, read from the same place gunicorn reads it, so this is the
# RUNNING worker count and not a guess about it (req-tap-serving-server-3). Exposed in
# settings because it is an input to the connection budget derivation
# (req-tap-serving-connection-budget), which lives above the process boundary.
TAP_WEB_WORKERS = serving.worker_count()

# =============================================================================
# TAP Grid Identity
# =============================================================================
# Every TAP installation has a globally unique Grid ID (UUIDv7).
# This value is stamped on every Entity as originating_grid_id,
# enabling future federation between TAP instances.
#
# One install = one Grid. This is an immutable identity for the lifetime
# of the installation, similar to how WordPress treats a single site.
#
# Generate one with: docker compose exec web uv run python manage.py generate_grid_id
# Declared by the boot record's `identity.grid_id` (tap#1731): "mint" (kept in the installation
# volume), a named UUIDv7, or "environment" (TAP_GRID_ID, development and CI). Read above, with the key.
TAP_GRID_ID = _TAP_IDENTITY.grid_id

# How `write_batch` writes (req-grid-service-batch-setbased rule 4): `auto` (the default) and
# `per_operation` buffer a batch's batchable writes and insert them in bulk; `per_row` writes each
# at its own operation, as the pipeline did before, and is the reference the differential test
# compares against; `set` is the set engine, which is not built and declines every batch. An
# unknown value is refused at the first write.
TAP_GRID_WRITE_ENGINE = os.environ.get("TAP_GRID_WRITE_ENGINE", "auto")

if "runserver" in sys.argv:
    if TAP_GRID_ID:
        print(f"\n  TAP Grid ID: {TAP_GRID_ID}\n")
    else:
        print(
            "\n"
            "WARNING: TAP_GRID_ID is not set.\n"
            "Run: docker compose exec web uv run python manage.py generate_grid_id\n"
            "Then add the generated value to your docker-compose.yml environment.\n"
        )

# User-facing product name. Override via the TAP_PRODUCT_NAME env var.
TAP_PRODUCT_NAME = os.environ.get("TAP_PRODUCT_NAME", "RAMPART")

# Hard cap on the nodes one contained cascade may retire (req-grid-service-delete-cascade-11).
# A cascade over the cap refuses with `cascade_closure_too_large` and, the walk being one
# transaction, writes nothing. A runaway cascade holds a transaction open across the whole
# subtree, so the bound applies unconditionally; an operator who genuinely needs more raises
# it deliberately.
TAP_CASCADE_MAX_CLOSURE = int(os.environ.get("TAP_CASCADE_MAX_CLOSURE", "5000"))

# Session label for multi-session dev disambiguation. When set, the UI prefixes
# the page title and nav with "[<label>]" so the developer can see at a glance
# which isolated stack a browser tab is pointing at. Empty for the primary stack.
# Set per-worktree in .env.local — see specs/spec-dev-multisession.md.
TAP_SESSION_LABEL = os.environ.get("TAP_SESSION_LABEL", "")


# Cookie names per stack (tap#773). Browsers scope cookies by host, not port, and every
# dev stack runs on `localhost`, so with Django's default names each stack overwrote the
# others' `sessionid` / `csrftoken` — a panel refreshing in one stack's tab could replace
# another stack's session between a passkey ceremony's options and verify calls. A
# labelled stack suffixes both names; an unlabelled one (production, CI) keeps Django's.
# JavaScript never reads the CSRF cookie by name: base.html carries the token in
# <meta name="csrf-token">.
def per_stack_cookie_names(label: str) -> tuple[str, str]:
    """(session, csrf) cookie names for a stack label; Django's defaults when unlabelled."""
    suffix = re.sub(r"[^A-Za-z0-9_-]", "_", label)
    if not suffix:
        return "sessionid", "csrftoken"
    if suffix != label:
        # Cleaning is lossy (`a/b` and `a b` both become `a_b`), and two stacks sharing a name is
        # the collision this function exists to prevent. spawn-session.sh only mints
        # ^[a-z][a-z0-9_-]*$ labels, so this is for a hand-set TAP_SESSION_LABEL: keep the
        # readable form and add a short digest of the original, so distinct labels stay distinct.
        suffix += "-" + hashlib.sha256(label.encode()).hexdigest()[:8]
    return f"sessionid_{suffix}", f"csrftoken_{suffix}"


SESSION_COOKIE_NAME, CSRF_COOKIE_NAME = per_stack_cookie_names(TAP_SESSION_LABEL)

# =============================================================================
# tap-cares Runtime Secrets
# =============================================================================
# Root directory tap-cares scans for `*.secret.json` files at startup.
# Files live OFF the grid — values stay in memory once loaded, never on disk
# in the repo or in any TAP-managed node.
#
# Default points at the Compose bind mount declared in docker-compose.yml.
# If the directory is missing or empty the loader logs and returns; TAP starts
# normally and capabilities that need a missing secret fail at run time.
#
# See tap_cares/specs/spec-tap-cares-secrets.md.
# TAP-KNOWN-DUPE(secrets-root): the settings-free partner lookup is tap/secrets_root.py —
# pre-boot/stage-0/mid-settings-import callers cannot read Django settings, so the env read
# exists twice by design (req-tap-cares-secrets-root-resolution). Editing this line means
# putting eyes on the partner.
TAP_SECRETS_ROOT = os.environ.get("TAP_SECRETS_ROOT", "/run/tap-secrets")

# Plugin data volume root (tap_plugins/specs/spec-tap-plugin-data-directory.md,
# req-tap-plugin-datadir-root). NO default, on purpose: unset or empty means the operator enabled
# no plugin data volume, and set means "this is my volume" — from then on it must be usable or
# boot aborts. A default path would make "not configured" and "configured but broken" look the
# same. Every consumer reads this setting; nothing else reads the variable (guard-pinned by
# plugin-data-root-resolution). The repository's compose files set it to the named volume's mount.
# TAP-KNOWN-DUPE(plugin-data-root): the settings-free partner lookup is tap_plugins/data_root.py, for
# callers that run without settings (python -m tap.backup). Editing this line means putting eyes on it.
TAP_PLUGIN_DATA_ROOT = os.environ.get("TAP_PLUGIN_DATA_ROOT") or ""

# File store root (specs/spec-tap-file-store.md, req-tap-files-root). NO default, for the same reason
# as the plugin data root: unset or empty means the file store is not enabled and every store
# operation raises FileStoreNotEnabled; set means the operator provided a volume, and boot's mount
# gate then requires it to be usable. Read here and in tap_files/root.py (guard: files-root-resolution).
# TAP-KNOWN-DUPE(files-root): the settings-free partner lookup is tap_files/root.py, for callers that
# run without settings (python -m tap.backup). Editing this line means putting eyes on the partner.
TAP_FILES_ROOT = os.environ.get("TAP_FILES_ROOT") or ""
# The store's backend. "local" (an OCFL 1.1 storage root on the local filesystem) is the only
# accepted value in this release (req-tap-files-interface-3).
TAP_FILES_BACKEND = os.environ.get("TAP_FILES_BACKEND") or "local"

# =============================================================================
# Application Definition
# =============================================================================

# Package-mode plugins (req-boot-install-section). The settings-free pre-boot stage
# (tap/preboot.py, run in docker/entrypoint.sh BEFORE Django starts) installs the boot
# profile's `install` plugins, verifies each entry-point key == slug (the conformance
# gate), and emits their AppConfig dotted paths as the space-separated TAP_PLUGINS env
# var. The runserver + steady_queue processes are children of the entrypoint, so they
# inherit that env and CONSUME it directly (no discovery). They are spliced into
# INSTALLED_APPS just before tap_api.
#
# But TAP_PLUGINS is process-env state: a `manage.py` command run via a SEPARATE
# `docker exec` (spawn's `manage.py boot`, a manual `import_plugin_grift`, pytest) does
# NOT inherit it. TAP_PLUGINS is authoritative — the entrypoint both exports it and
# persists it, and `resolved_plugin_app_configs()` reads env → persisted file → a warned
# last-resort discovery. This makes the migrate process and every sibling exec agree on
# INSTALLED_APPS by construction (the earlier env-or-live-discovery split raced: the
# importlib.metadata mtime cache let two processes see different sets — a registered type
# with no migrated table, the plugin-loading race 2026-08-11).
from tap.preboot import resolved_plugin_app_configs  # noqa: E402

TAP_PLUGINS_APPS = resolved_plugin_app_configs()

INSTALLED_APPS = [
    # Django built-in apps
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    # django-ninja as an installed app, for its packaged API docs page only (req-tap-serving-csp-5): with it
    # installed, /api/docs serves Swagger UI from /static/ninja/ and carries no inline script. Without it,
    # django-ninja falls back to a page that loads Swagger UI from a public CDN. No models, no migrations.
    "ninja",
    # django.contrib.sites — required by django-allauth (SITE_ID below). One
    # Site row per install; allauth resolves provider apps + callback URLs
    # against it.
    "django.contrib.sites",
    # NOTE: django-allauth is listed LATER, AFTER the tap apps (see the allauth
    # block below tap_viz). APP_DIRS template resolution is first-match-wins, so
    # the auth-owning apps (tap_auth, tap_web) must PRECEDE allauth for their
    # templates to override allauth's defaults. tap_auth owns the auth page
    # templates; tap_web owns the shared auth-UI styling.
    # TAP apps (added as we scaffold each one)
    # tap_boot is the bootloader and the cross-cutting management plane; it owns
    # all boot logic and sits FIRST so nothing below it imports the (deferred)
    # section-handler registry. It has no models/migrations, so leading the list
    # does not disturb the AUTH_USER_MODEL dependency root below
    # (spec-tap-boot-v0, req-boot-app-4).
    "tap_boot",
    # tap_health owns the health domain: the probe registry, the run_health()
    # service, `manage.py health`, and the boot-time provisioning system check.
    # No models/migrations; registers the core probes from its ready().
    "tap_health",
    # tap_auth owns AUTH_USER_MODEL and loads before tap_grid so the swapped
    # user model is a clean dependency root for every app's first migration
    # (req-tap-auth-app, req-tap-auth-user-model-6).
    "tap_auth",
    "tap_grid",
    # tap_files — the core file store (specs/spec-tap-file-store.md): whole files kept in an OCFL
    # storage root on its own volume. Imports no plugin; optional per instance (TAP_FILES_ROOT).
    "tap_files",
    "tap_plugins",
    # tap_cares — runtime plumbing for collectors/receivers/emitters/actions/schedules.
    # Loaded before plugins so collector_registry exists when plugin AppConfigs ready().
    "tap_cares.apps.TapCaresConfig",
    # tap_ai — the agent tool registry, its read tools and their adapters
    # (tap_ai/specs/spec-tap-ai-v0.md). Calls the service layer of the apps above; owns no
    # authentication (that is tap_auth) and no data (each owning app keeps its own).
    "tap_ai",
    # Administrivia plugin — migrated to package-mode 2026-07-01
    # (tap_plugin.administrivia); loads via TAP_PLUGINS_APPS from the profile
    # `install` section.
    # LOTR plugin — RETIRED 2026-07-21 as part of the full plugin eviction. Its
    # load-bearing role was already migrated to the neutral grid_fixtures plugin
    # (the core tap_grid/tap_api constraint/edge/validation suites use it); the
    # monorepo copy is deleted and its repo deprecated. Nothing here loads it.
    # Computing Core plugin — migrated to package-mode 2026-07-01
    # (tap_plugin.computing_core); loads via TAP_PLUGINS_APPS.
    # AWS Core plugin — migrated to package-mode 2026-07-01 (tap_plugin.aws_core);
    # Tier-0 boto3 dep travels with the plugin. Loads via TAP_PLUGINS_APPS.
    # GitHub Core plugin — migrated to package-mode 2026-07-01
    # (tap_plugin.github_core). Loads via TAP_PLUGINS_APPS from the profile
    # `install` section; its PyYAML Tier-0 dep rides with the plugin (removed
    # from [tool.uv.workspace] members). Models account/repo/workflow/run/job/
    # runner; collector lands REFERENCES_RESOURCE links against aws_core nodes.
    # Sigstore Core plugin — migrated to package-mode 2026-07-01
    # (tap_plugin.sigstore_core); Tier-0 sigstore dep travels with the plugin.
    # Library plugin (rekor_log_entry/sigstore_ca models + verify/decompose
    # helpers) consumed by samsite's compliance_collector. Loads via
    # TAP_PLUGINS_APPS from the profile `install` section.
    # ROSCALE plugin — migrated to package-mode 2026-07-01 (tap_plugin.roscale).
    # Install-only (registers the roscale-oscal-workbench panel types samsite's
    # compliance pages consume); loads via TAP_PLUGINS_APPS from the profile
    # `install` section.
    # Samsite plugin — migrated to package-mode 2026-07-01 (tap_plugin.samsite);
    # the demo integration surface (projection of the live AWS cross-deployment
    # of samaydlette.com). Loads via TAP_PLUGINS_APPS from the profile `install`
    # section; depends on sigstore_core/github_core/roscale/aws_core at import
    # time, installed before it (see the samsite record in tap-plugin-samsite,
    # tap_plugin/samsite/boot/samsite.boot.json — req-boot-bootstrap-samsite-rehome).
    # FedRAMP 20x KSI plugin — migrated to package-mode 2026-07-01 (first namespaced
    # plugin: tap_plugin.fedramp_20x_ksi). No longer build-baked here; it loads via
    # TAP_PLUGINS_APPS below after the pre-boot stage uv-installs it from the profile
    # `install` section. See docs/misc/doc-plugin-source-identity-deps-handoff.md.
    # Gryphon Playground plugin — migrated to package-mode 2026-07-02
    # (tap_plugin.gryphon_playground); the LAST build-baked plugin, closing the
    # initial plugin migration (BUILD_BAKED_PLUGIN_SLUGS now empty). pg_* playground
    # vocabulary + the Gridkin scenario corpus (a load-bearing test-fixture plugin,
    # like grid_fixtures). Loads via TAP_PLUGINS_APPS from a profile `install` section
    # (install-only — the corpus carries no GRIFT population seed).
    # Package-mode plugins installed by the pre-boot stage (TAP_PLUGINS). Spliced in
    # here — after build-baked plugins, before tap_api — so tap_api's ready() still
    # discovers their routers and their EntityTypes/edges register before the API/web
    # layers. Empty list when TAP_PLUGINS is unset. See TAP_PLUGINS_APPS above.
    *TAP_PLUGINS_APPS,
    # API layer — last so ready() discovers all plugin routers
    "tap_api",
    # Web interface
    "tap_web",
    # Visualization
    "tap_viz",
    # Authentication (django-allauth) — the login/social-login ENGINE behind the
    # /auth/ routes (req-tap-auth-app-3). tap_auth owns the routes, provider
    # config, security adapter, and policy (the Python) AND the declaration of
    # these app entries (tap_auth/installed.py — the django-oscar pattern); tap_web
    # owns ALL the auth PAGE TEMPLATES + styling (web rendering is tap_web's job —
    # tap_auth ships no templates, so there is no render path from the Internet
    # into the auth core); allauth is the engine. Spread here, AFTER the tap apps,
    # so tap_web wins template resolution (APP_DIRS first-match-wins) and overrides
    # allauth's defaults; allauth's own templates remain the fallback for any page
    # TAP does not override. Migrations are order-independent (the swappable
    # AUTH_USER_MODEL dep sequences tap_auth.User before allauth's user FKs), and
    # no tap app imports allauth at AppConfig-load time.
    *ALLAUTH_APPS,
    # History tracking (django-simple-history)
    "simple_history",
    # Steady Queue — production-equivalent task backend for django.tasks
    # and the once-per-minute scheduler tick (via @recurring). See
    # tap_cares/specs/spec-tap-cares-task-backend.md.
    "steady_queue",
]

# =============================================================================
# Logging
# =============================================================================
# Single LOGGING dict assembled from per-component contributions. See
# specs/spec-tap-logging.md (req-tap-logging-config-location). Override
# per-logger levels at runtime with TAP_LOG_LEVELS=name=LEVEL,name=LEVEL,...;
# override the root logger with TAP_LOG_LEVEL=LEVEL.
from tap.db_aliases import SEARCH_READONLY  # noqa: E402
from tap.logging import build_logging_config  # noqa: E402

LOGGING = build_logging_config(INSTALLED_APPS)

# Every log record is masked as it is made, whatever handler writes it (req-tap-cares-secrets-
# masker-7), and an uncaught exception's traceback is scrubbed like a log line (-2).
from tap.secret_masker import install_excepthooks, install_record_masking  # noqa: E402

install_record_masking()
install_excepthooks()

MIDDLEWARE = [
    # First: drop a forwarded scheme header that did not come from the declared proxy, before
    # anything reads request.is_secure() (req-tap-serving-proxy-1, tap#503).
    "tap.proxy_trust.UntrustedForwardedHeaderMiddleware",
    # Second: time the request and its SQL, and tell a signed-in caller in the Server-Timing header
    # (req-tap-serving-server-timing). Near the top so the time covers the rest of the stack and the view.
    "tap.server_timing.ServerTimingMiddleware",
    # Development-only: no-store on page responses so reloads pick up edits.
    # Outermost so it has the final say on Cache-Control; inert in the production
    # serving profile. Static is WhiteNoise's job below, not this one.
    "tap_web.middleware.DevNoStoreMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoise serves /static/ in BOTH serving profiles (req-tap-serving-static).
    # Directly after SecurityMiddleware, per WhiteNoise's own contract, and — the part
    # that matters here — BEFORE the login wall: static assets are served without ever
    # reaching authorization, rather than by an exempt-prefix list that has to stay
    # correct. Everything below this line is page-request machinery only.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # The Content-Security-Policy header and the per-request nonce (req-tap-serving-csp). After WhiteNoise, so
    # a static file is answered without it, and before every view and every middleware that can answer a
    # page request, so their responses carry it too (a response's header is set on the way out).
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    # The SAML routes' gate (spec-tap-auth-saml-v0): a request under /auth/saml/ off the canonical origin is
    # refused before allauth builds any URL from its Host; the ACS Response passes TAP's algorithm allow-list
    # before python3-saml; a metadata failure renders sign-in-unavailable. Inert on every other path.
    "tap_auth.saml_gate.SamlGateMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Explicit credentials (OAuth bearer, signed request) on a serving /api mount, resolved before
    # anything evaluates the lazy session user: a success replaces it and switches CSRF off for the
    # request; a failure is answered and audited here (tap_auth, contract #2 on tap#1766). It does
    # nothing on any other path or on a mount that is off.
    "tap_auth.middleware.CredentialMiddleware",
    # Bind a TAP CallerContext from request.user (after AuthenticationMiddleware
    # populates it) so the service boundary can authorize the request actor
    # (req-tap-auth-service-boundary). Must precede any view that reads the grid.
    "tap_auth.middleware.CallerContextMiddleware",
    # One currency check of the live dimension vocabulary per request, not one per row presented
    # (req-grid-dimension-reference-9).
    "tap_grid.middleware.DimensionVocabularyScopeMiddleware",
    # allauth account middleware — required by django-allauth (handles account
    # state / login-flow redirects). Must follow AuthenticationMiddleware.
    "allauth.account.middleware.AccountMiddleware",
    # Per-client throttle on the anonymous sign-in ceremony routes (req-tap-auth-passkey-webauthn-17).
    # After CsrfViewMiddleware, so a request CSRF refuses spends no budget.
    "tap_auth.throttle.CeremonyThrottleMiddleware",
    # Default-deny login wall (req-tap-auth-service-boundary, launch-ready
    # "auth enforced"). Subclasses Django's LoginRequiredMiddleware: every view
    # requires an authenticated session EXCEPT the path prefixes in
    # TAP_LOGIN_EXEMPT_PREFIXES (the login routes themselves, the API which
    # enforces its own session_auth → 401, Django admin which has its own login
    # while it is mounted,
    # and static assets). New pages are protected by construction; forgetting a
    # gate fails closed (redirect to login), not open.
    "tap_auth.middleware.TapLoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# The bound on what a view reads through request.body and non-file form data (req-tap-api-body-bound):
# 2,621,440 bytes, Django's own default, stated so it is a declaration and not a silent default. nginx's
# client_max_body_size (docker/nginx/entrypoint.sh) bounds the total body at the same value. A tighter
# per-route bound needs measured traffic and the owner's approval.
DATA_UPLOAD_MAX_MEMORY_SIZE = 2621440

# The upload gate goes FIRST, ahead of Django's own two handlers: CSRF parses a multipart body before
# the login wall runs, and the gate refuses a file part before either handler stores a byte of it,
# unless the route declares `tap.uploads.accepts_uploads` and the session is a signed-in user
# (req-tap-serving-upload-gate, tap#1649). Moving it off first place reopens the hole.
FILE_UPLOAD_HANDLERS = [
    "tap.uploads.UploadGateHandler",
    "django.core.files.uploadhandler.MemoryFileUploadHandler",
    "django.core.files.uploadhandler.TemporaryFileUploadHandler",
]

ROOT_URLCONF = "tap.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # {{ csp_nonce }}: the request's nonce, for a full page's inline script (req-tap-serving-csp-3).
                "django.template.context_processors.csp",
                "tap_web.context_processors.branding",
                "tap_web.navigation.breadcrumb",
            ],
        },
    },
]

# =============================================================================
# Content Security Policy (req-tap-serving-csp)
# =============================================================================
# Enforced, not report-only, on every response Django renders. Set here and not at nginx because the
# script nonce is made per request. The same value in both serving profiles: it is not derived from DEBUG.
#
#   script-src   our own files, and an inline script that carries this response's nonce. No 'unsafe-inline',
#                no 'unsafe-eval', no other host.
#   style-src    'unsafe-inline' is kept: core templates carry style="" attributes and htmx adds its
#                indicator style. Tightening styles is separate work.
#   img-src      data: and blob: for inline icons and graph image export.
#   frame-ancestors 'none'  nothing frames TAP; XFrameOptionsMiddleware already says DENY.
#
# Left out on purpose: form-action (a browser applies it to the redirect after a form post, which would
# stop the sign-in hop to an identity provider) and any reporting endpoint.
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE],
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    "img-src": [CSP.SELF, "data:", "blob:"],
    "font-src": [CSP.SELF],
    "connect-src": [CSP.SELF],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}

WSGI_APPLICATION = "tap.wsgi.application"

# =============================================================================
# Database
# =============================================================================
# Configured via the DATABASE_URL environment variable, which is REQUIRED and has no
# default (req-tap-serving-fail-closed). It used to fall back to
# `postgres://tap:tap@localhost:5432/tap` — a working credential pair shipped in the
# application, so an artifact started with no database configuration did not refuse; it
# tried a known username and a known password. The development stack declares its own in
# docker-compose.yml, where it is a dev-stack value rather than the product's fallback.
#
# dj_database_url.parse() turns the URL into Django's DATABASES dict format.
#
# CONN_MAX_AGE — persistent connections, and the precondition nobody wrote down.
#
# A positive lifetime keeps a connection open for reuse instead of closing it at request end.
# That is only safe when the number of processes/threads that can HOLD a connection is BOUNDED
# and FIXED, because the ceiling is (holders x aliases) and PostgreSQL's max_connections is the
# wall. CONN_MAX_AGE applies independently inside each holder; it does not pool, and it does not
# cap anything.
#
# Under gunicorn sync workers that number is the worker count, and a positive value is correct.
# Under the Django development server it is UNBOUNDED: `runserver` is thread-per-request with no
# thread cap, so every new request thread can pin one connection per alias for the full lifetime
# while threads churn and connections do not. The result is a ratchet that reaches the ceiling
# and never comes back down.
#
# 2026-09-15: this was hardcoded to 600 and the demo-dev stack reached 100/100 connections after
# 16 hours — all 100 held by its own web container across 8 processes. Every request failed with
# "FATAL: sorry, too many clients already", and so did steady_queue's heartbeat, which is itself
# a database write: the worker went stale, was pruned, and the collection job it had claimed sat
# RUNNING for 19 hours while the single-flight guard trusted it. One unbounded setting took out
# the web UI and the collector pipeline (tap#460, tap#471).
#
# Raising max_connections is not the remedy — it moves the wall. `--nothreading` is not the
# remedy — it serialises every request. The remedy is to stop holding, until the holders are
# bounded: default 0 (close at request end), raised deliberately by the serving profile once a
# real server owns the process model (spec-tap-serving.md, req-tap-serving-conn-max-age).
#
# Set by the SERVER being run, never derived from DEBUG: DEBUG governs error presentation only
# (req-tap-serving-debug-scope), and overloading it is how static serving became debug-dependent.
#
# The search_readonly alias below spreads DATABASES["default"], so it inherits this value —
# one lever, both aliases, no second copy to drift.
TAP_DB_CONN_MAX_AGE = int(os.environ.get("TAP_DB_CONN_MAX_AGE", "0"))

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
# An installation the initializer keeps (the record declares anything but "environment", tap#1731) has
# re-keyed its owning role away from the deploy config's bootstrap password, so the password comes from
# the installation volume; the rest of the URL is the config's. Every process, `docker exec` included.
if DATABASE_URL and _TAP_IDENTITY.owner_password:
    DATABASE_URL = installation_identity.with_database_password(DATABASE_URL, _TAP_IDENTITY.owner_password)
if not DATABASE_URL:
    raise ImproperlyConfigured(
        "DATABASE_URL is not set. There is no default database credential to fall back "
        "to — a shipped username and password are a working default for an attacker too. "
        "Set DATABASE_URL, e.g. postgres://<user>:<password>@<host>:5432/<database>."
    )

# The DIGEST of the dev-stack database password, named for the same reason
# DEV_STACK_SIGNING_FINGERPRINT is, and a digest for the same reason: the deployment gate
# refuses this credential (tap_boot/posture.py) and never needs to know it — only to
# recognise it. tap/dev_credentials.py carries the why.
DEV_STACK_DATABASE_FINGERPRINT = "729cd87c6329408e2bbfea0e2055404969539832af12773b558aca625ccc9041"

DATABASES = {
    "default": dj_database_url.parse(DATABASE_URL, conn_max_age=TAP_DB_CONN_MAX_AGE),
}

# Resource bounds for the read-only search connection (req-grid-traversal-exec-resource-bounds.sec).
# Conservative defaults, overridable per deployment. They bound a runaway Gryphon read on three
# axes the read path is exposed to: time (statement_timeout / lock_timeout), memory (work_mem — a
# per-operation throttle before spill), and disk (temp_file_limit — a hard per-session cap; a query
# whose sort/hash spill exceeds it is aborted by PostgreSQL). Set at connection time on the search
# connection; the raw Gryphon path defaults here too (req-grid-traversal-exec-scope.sec-5), so these
# ride every search read. When the least-privilege role lands, they move to ALTER ROLE … SET
# (req-grid-search-readonly-role.sec-6) — connection OPTIONS is the interim, role-independent home.
#
# `statement_timeout` is read from `tap/serving.py` rather than from the environment here:
# gunicorn's worker timeout is DERIVED from it (`req-tap-serving-budgets`), and the gunicorn
# master computes that before Django exists. One function, two readers — an operator who moves
# this bound moves the watchdog with it, instead of leaving two numbers free to disagree.
SEARCH_STATEMENT_TIMEOUT = serving.search_statement_timeout()
SEARCH_LOCK_TIMEOUT = os.environ.get("TAP_SEARCH_LOCK_TIMEOUT", "5s")
SEARCH_WORK_MEM = os.environ.get("TAP_SEARCH_WORK_MEM", "64MB")
SEARCH_TEMP_FILE_LIMIT = os.environ.get("TAP_SEARCH_TEMP_FILE_LIMIT", "1GB")

# Least-privilege read-only search role (req-grid-search-readonly-role.sec). The
# search_readonly connection authenticates as this role so a Gryphon read is constrained at
# the database level to SELECT on grid tables + spine (grant set derived from the registry;
# provisioned at boot by tap_grid.search_role via req-boot-search-role). tap/test_settings.py
# overrides the credentials back to the app role so the suite is unaffected; the role's grants
# are validated authentically by a dedicated SET ROLE test.
SEARCH_READONLY_ROLE = os.environ.get("TAP_SEARCH_READONLY_ROLE", "tap_search_ro")
# The dev-only default, named rather than inlined so the guard that refuses it compares
# against THIS value instead of a re-typed copy that could drift apart from it
# (tap_grid/checks.py, req-grid-search-readonly-role.sec). tap_boot PROVISIONS the Postgres
# role with whatever this resolves to, so leaving it at the default in a deployment creates a
# live database login whose password is a literal in a public repository.
# The dev default keeps its value from before the rename: it is a guarded dev credential, not the role name.
DEV_DEFAULT_SEARCH_READONLY_PASSWORD = "tap_gryphon_ro_dev"  # noqa: S105 - guarded below
SEARCH_READONLY_PASSWORD = _TAP_IDENTITY.search_password or os.environ.get(
    "TAP_SEARCH_READONLY_PASSWORD", DEV_DEFAULT_SEARCH_READONLY_PASSWORD
)
# GUCs pinned on the role at provision time (req-grid-search-readonly-role.sec-6). Same values
# as the connection OPTIONS below; the role is the durable home, OPTIONS the belt-and-suspenders.
SEARCH_ROLE_GUCS = {
    "statement_timeout": SEARCH_STATEMENT_TIMEOUT,
    "lock_timeout": SEARCH_LOCK_TIMEOUT,
    "work_mem": SEARCH_WORK_MEM,
    "temp_file_limit": SEARCH_TEMP_FILE_LIMIT,
}

# NB: `temp_file_limit` is a superuser-only (SUSET) parameter — a non-superuser role (the
# least-privilege search role) cannot set it via the connection `-c` options, so it is NOT
# listed here. It is pinned on the role instead via ALTER ROLE … SET (SEARCH_ROLE_GUCS,
# applied by the superuser at provision time and enforced at the role's login). The other
# three are USERSET (any role may set them at connect time), so they ride the connection.
_SEARCH_READONLY_OPTIONS = " ".join(
    [
        "-c default_transaction_read_only=on",
        f"-c statement_timeout={SEARCH_STATEMENT_TIMEOUT}",
        f"-c lock_timeout={SEARCH_LOCK_TIMEOUT}",
        f"-c work_mem={SEARCH_WORK_MEM}",
    ]
)

# search_readonly: same DB, authenticating as the least-privilege search role, with the
# read-only session parameter + resource bounds set at connection time. The role scopes reads
# to grid tables + spine at the database level (req-grid-search-readonly-role.sec); the session
# flag prevents writes (req-grid-search-readonly.sec); the GUCs cap resource consumption
# (req-grid-traversal-exec-resource-bounds.sec). TEST.MIRROR tells Django's test runner this
# alias shares the same physical DB as "default". tap/test_settings.py overrides USER/PASSWORD
# back to the app role for the suite (the role is validated by a dedicated SET ROLE test).
DATABASES[SEARCH_READONLY] = {
    **DATABASES["default"],
    "USER": SEARCH_READONLY_ROLE,
    "PASSWORD": SEARCH_READONLY_PASSWORD,
    "OPTIONS": {
        **DATABASES["default"].get("OPTIONS", {}),
        "options": _SEARCH_READONLY_OPTIONS,
    },
    "TEST": {"MIRROR": "default"},
}

# =============================================================================
# Authentication
# =============================================================================
# Canonical user model — owned by tap_auth (req-tap-auth-user-model). It lands in
# tap_auth's first migration with AUTH_USER_MODEL pointed here from the start;
# every FK uses settings.AUTH_USER_MODEL and runtime code uses get_user_model().
AUTH_USER_MODEL = "tap_auth.User"

# TAP_TEST_MODE — the single explicit "this process is the test runner" signal
# (req-tap-auth-actor-model). Default False here; tap/test_settings.py flips it
# True. Deliberately independent of DEBUG: DEBUG=True is the normal state of dev
# boxes / single-tenant deploys and must never imply test mode. Its v1 effect is
# to gate creation of test-only built-ins (e.g. the tap_test actor); enforcement
# behavior never depends on it.
TAP_TEST_MODE = False

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# -----------------------------------------------------------------------------
# Authentication backends + allauth (req-tap-auth-app, req-tap-auth-providers)
# -----------------------------------------------------------------------------
# TapModelBackend keeps local username/password (dev + recovery floor,
# req-tap-auth-local) and is what Django admin uses — but refuses password auth
# (everywhere, incl. admin) when TAP_LOCAL_PASSWORD_ENABLED is False, without
# deactivating users or killing sessions. allauth's backend adds the social/OIDC
# login path (unaffected by the toggle). Order: local first so it resolves
# without consulting allauth.
AUTHENTICATION_BACKENDS = [
    "tap_auth.auth_backends.TapModelBackend",
    "tap_auth.auth_backends.TapAllauthBackend",
    # Passkey (WebAuthn) sessions. Does not participate in password authenticate();
    # exists so auth.login can attribute a phishing-resistant session to it and so
    # the user reloads on later requests (req-tap-auth-passkey-webauthn-11).
    "tap_auth.auth_backends.PasskeyBackend",
]

# Single Site row per install (django.contrib.sites). allauth binds provider
# apps + derives callback URLs against it.
SITE_ID = 1

# Login wall (TapLoginRequiredMiddleware). LOGIN_URL is TAP's native passkey login
# page (req-tap-auth-passkey-rollout-2): a zero-provider instance must be able to log
# in without an IdP. Unauthenticated requests to non-exempt paths redirect here; after
# login users land on "/" (the landing page / their no-access notice if cap-less). The
# federated allauth login (account_login) is still mounted and reachable at its own URL
# for instances that DO configure a provider; full repointing of the secondary template
# links + logout redirect is Phase 3 (spec-tap-auth-passkey-v0 webauthn-6/slim-6).
#
# OVERRIDABLE, because the constant above is wrong for at least one real deployment.
# A Codespace boots `codespace_demo`, which declares exactly one provider (GitHub device
# flow), sets local_password_enabled=false, and cannot do passkeys AT ALL — a WebAuthn
# ceremony is pinned to a canonical origin, and a Codespace's hostname is generated per
# instance. Sending that visitor to `passkey_login` offers them the one method that
# provably cannot work, plus a "sign in at the canonical address instead" link pointing
# at localhost:8000. OBSERVED 2026-09-22 on a live Codespace with every other derived
# value correct.
#
# This is NOT Phase 3. Phase 3 is making the login wall genuinely profile-aware — asking
# the configured auth methods where to send someone, rather than being told. This is the
# narrow seam that lets the Codespaces derivation (scripts/codespace-env) answer the
# question for the one deployment where the answer is unambiguous, without changing the
# default for anyone else. The fallback below is the previous constant, so an install
# that sets nothing behaves exactly as it did.
# `or`, NOT `.get(key, default)`. A compose passthrough supplies an EMPTY string for an
# unset variable, and `.get` only falls back when the key is ABSENT — so the two-argument
# form resolves LOGIN_URL to "" on every ordinary install the moment a passthrough exists,
# and the login wall redirects to nowhere. Caught by testing the FALLBACK, not the feature.
# Same empty-value class as the ALLOWED_HOSTS=[""] fail-open this file already guards.
LOGIN_URL = os.environ.get("TAP_LOGIN_URL") or "passkey_login"
LOGIN_REDIRECT_URL = "/"
# Log out to TAP's own front door, not allauth's (req-tap-auth-passkey-rollout-5). Until
# 2026-08-08 this was "account_login", so every logout landed the user on the federated
# login page — which on a zero-provider instance is a bare username/password form. The
# front door and the back door disagreed; they now both point at the passkey page, which
# links onward to the password form when TAP_LOCAL_PASSWORD_ENABLED permits it.
# Follows LOGIN_URL deliberately. The comment above records that the front door and the
# back door disagreeing was a real 2026-08-08 defect; repointing only the front door
# would recreate it in a Codespace, where logout would land the visitor on a passkey
# page that cannot complete a ceremony on this hostname.
ACCOUNT_LOGOUT_REDIRECT_URL = os.environ.get("TAP_LOGIN_URL") or "passkey_login"

# Path prefixes the login wall does NOT gate. Each has its own enforcement:
#   /auth/    — the login routes themselves (gating them would loop)
#   /api/     — Django-Ninja session_auth returns 401 for anon (not an HTML
#               login redirect, which would corrupt API clients)
#   /static/, /favicon.ico — unauthenticated static assets
# Everything else requires an authenticated session. /admin/ is exempt only while Django admin is
# mounted (TAP_DJANGO_ADMIN_ENABLED below): it then has its own staff login + redirect. The login
# wall adds it from that setting (tap_auth.middleware), so the two cannot disagree.
TAP_LOGIN_EXEMPT_PREFIXES = [
    "/auth/",
    "/api/",
    "/static/",
    "/favicon.ico",
    # No /healthz: the unauthenticated health endpoint was parked
    # (req-tap-health-exposure-4). Health is introspected in-process via
    # `manage.py health`, so there is no unauthenticated surface to exempt.
]

# allauth security posture — pin the login-safety knobs explicitly rather than
# trusting defaults to stay favorable (req-tap-auth-external-identity).
#   LOGIN_ON_GET=False  → POST-only social login initiation (guards against
#                         login-CSRF / drive-by social login via a crafted link).
#   EMAIL_AUTHENTICATION=False → never auto-authenticate/auto-connect a social
#                         login to a local account by matching verified email;
#                         the TAP adapter owns same-email handling (deny → link
#                         disabled). Held at allauth's secure default, pinned.
# The concrete provider APPS list is built by the provider framework from the
# boot auth config + resolved secrets (req-tap-auth-providers); empty until then.
SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False

# Ask a plain-OAuth2 provider for the user's VERIFIED email addresses
# (req-tap-auth-github-oauth). An OIDC id_token carries `email_verified` inline, so
# openid_connect never needed this; GitHub does not — its `/user` `email` is a field the
# account holder types in, and the verified set comes from a separate `/user/emails`
# call. This flag is what makes allauth request the `user:email` scope and make that
# call, populating `SocialLogin.email_addresses` with GitHub's own verified flags.
# Off, TAP would be left with a self-asserted address; and since the email a login
# yields becomes `User.email`, which keys TAP_AUTH_INITIAL_GRANTS, that is an
# authorization input, not a profile nicety. allauth's openid_connect provider does
# not read this setting, so it changes nothing for openid_connect.
SOCIALACCOUNT_QUERY_EMAIL = True

# TAP-owned allauth adapters (req-tap-auth-external-identity). The social adapter
# is the login security chokepoint (verified-email / hd-domain / allowlist /
# linking-disabled, gated auto-provisioning, ExternalIdentity sync, initial-admin
# grant). The account adapter disables public local self-signup.
SOCIALACCOUNT_ADAPTER = "tap_auth.adapter.TapSocialAccountAdapter"
ACCOUNT_ADAPTER = "tap_auth.adapter.TapAccountAdapter"
# allauth's rate limits key on ACCOUNT_ADAPTER.get_client_ip, which TapAccountAdapter answers
# from tap.proxy_trust.client_ip (req-tap-serving-proxy-5). allauth's own X-Forwarded-For
# reading is held off: it believes the header from any peer, where TAP's believes it only from a
# declared proxy. Stated rather than inherited, so the two cannot both be on.
ALLAUTH_TRUSTED_PROXY_COUNT = 0
ALLAUTH_TRUSTED_CLIENT_IP_HEADER = None

# Human-facing user label (req-tap-auth-external-identity): allauth messages /
# UI show email, never the generated non-display username (ext-<provider>-<hash>).
ACCOUNT_USER_DISPLAY = "tap_auth.adapter.user_display"

# Declarative auth config comes from the boot profile's `auth` section
# (req-tap-auth-boot) — ONE declarative source feeds both the running server's
# settings (here) and the `manage.py boot` validation phase. A JSON env override
# wins for dev / pre-boot wiring. The profile id is TAP_BOOT_PROFILE (same env the
# bootloader reads). allauth's provider APPS are built from these at settings-build
# time so the resolved secret stays in memory, never a DB SocialApp row
# (req-tap-auth-providers-3).
_TAP_BOOT_PROFILE = os.environ.get("TAP_BOOT_PROFILE", "").strip()

from tap_auth.boot import (  # noqa: E402
    agent_oauth_for_settings,
    idp_jwt_for_settings,
    initial_admins_for_settings,
    initial_grants_for_settings,
    local_password_enabled_from_profile,
    lockdown_for_settings,
    providers_allowed_beside,
    providers_for_settings,
)
from tap_auth.providers import build_socialaccount_providers  # noqa: E402

# Public base URL (scheme + host[:port]). Required when external providers are
# configured (req-tap-auth-providers-7): provider callback URLs derive from it.
# allauth derives the runtime redirect_uri from the request; this is the
# canonical value provider self-tests and boot validation use.
TAP_BASE_URL = os.environ.get("TAP_BASE_URL", "")

# Loopback base URL the HTTP serving health probes request (req-tap-health-probes-7).
# Deliberately NOT TAP_BASE_URL: that is the instance's PUBLIC identity, used to derive
# provider callback URLs, and it may be a proxied//external hostname this process cannot
# reach. This is the address of the server as seen from inside its own container — a
# different fact, so it gets its own setting rather than overloading that one. Set it to
# "" to disable serving probes (they then report `unknown`, not `unhealthy`) for a
# process that is not meant to serve.
TAP_HEALTH_SELF_URL = os.environ.get("TAP_HEALTH_SELF_URL", "http://127.0.0.1:8000")

# Passkey (WebAuthn) RP config (req-tap-auth-passkey-webauthn-5/7). RP-ID is the
# pinned registrable domain a credential is scoped to; the expected origin is EXACT
# (scheme+host+port) — never a wildcard (a wildcard lets a co-resident service relay
# an assertion). Dev uses RP-ID `localhost` (a WebAuthn secure context over http) and
# origin `http://localhost:<host WEB_PORT>` — supplied by docker-compose from WEB_PORT.
# Changing RP-ID after credentials exist invalidates every registered passkey.
TAP_PASSKEY_RP_ID = os.environ.get("TAP_PASSKEY_RP_ID", "localhost")
TAP_PASSKEY_RP_NAME = os.environ.get("TAP_PASSKEY_RP_NAME", "TAP")
TAP_PASSKEY_ORIGIN = os.environ.get("TAP_PASSKEY_ORIGIN", "")

# The operator's landing decision from the boot profile's `web` section
# (req-boot-web-section, req-web-page-landing): the Page `/` redirects to, pinned by
# entity id with the slug as a verified assertion. Read settings-free like the auth
# section; fixed for the life of the process — no grid write can move the root.
# None = undeclared (the root renders the setup placeholder).
from tap_web.boot import landing_for_settings  # noqa: E402

TAP_WEB_LANDING = landing_for_settings(_TAP_BOOT_PROFILE)

# The agent tool bounds from the boot profile's `ai.bounds` block (req-boot-ai-section,
# req-tap-ai-bounds; owner ruling 2026-12-07): each on the boot-variable ladder, env
# TAP_BOOT_AI__BOUNDS__<NAME> over the profile, and absent when neither sets it, never a
# default. TAP_AI_BOUNDS holds only the bounds that are set (None when none is), and
# tap_ai.bounds.configured() validates it; the provenance of each bound sits beside it.
from tap_ai.boot import bounds_for_settings  # noqa: E402

_TAP_AI_BOUNDS_RESOLVED = bounds_for_settings(_TAP_BOOT_PROFILE)
TAP_AI_BOUNDS = _TAP_AI_BOUNDS_RESOLVED["bounds"] or None
TAP_AI_BOUNDS_SOURCE = _TAP_AI_BOUNDS_RESOLVED["source"]

# The account that owns this instance, for a provider declaring an "only the account
# that stood this up" policy (`github_oauth`'s `owner_only` — req-tap-auth-github-oauth).
# A mapping with optional `login` / `user_id` keys, DERIVED from the environment rather
# than authored in a boot profile, so a single-operator standup (the Codespaces trial,
# Issue# 99 of the git-serious product repo) declares the INTENT in the profile and the
# environment supplies the VALUE — no handle hardcoded in committed config.
# Empty is the default and stays empty until a standup populates it; a provider that
# declares `owner_only` against an empty owner DENIES every login (`policy_unresolvable`)
# rather than degrading to allow-anyone, and its offline self-test FAILs. The derivation
# itself (reading a Codespaces environment) is deliberately not wired here.
_env_owner = os.environ.get("TAP_AUTH_INSTANCE_OWNER")
TAP_AUTH_INSTANCE_OWNER = json.loads(_env_owner) if _env_owner else {}

# The role the INSTANCE OWNER receives on first sign-in, keyed on (provider, uid) rather than
# on email — see TapSocialAdapter._apply_owner_grant for the full reasoning.
#
# EMPTY BY DEFAULT, and that is the safety property: an install that does not set this sees no
# behaviour change at all, so this can never retroactively hand anyone a role. It exists because
# TAP_AUTH_INSTANCE_OWNER above already identifies exactly one person well enough to ADMIT them
# (`owner_only`), and an instance that admits exactly one account and then grants it nothing
# serves that person a capability_denied page — which is what a Codespace did, 2026-09-22.
#
# `or ""` rather than a two-argument get: a compose passthrough supplies an empty string for an
# unset variable, and the distinction between "absent" and "set to empty" is not one any caller
# should have to think about for a value that means "off".
TAP_AUTH_OWNER_ROLE = (os.environ.get("TAP_AUTH_OWNER_ROLE") or "").strip()

_env_providers = os.environ.get("TAP_AUTH_PROVIDERS")
TAP_AUTH_PROVIDERS = json.loads(_env_providers) if _env_providers else providers_for_settings(_TAP_BOOT_PROFILE)
# One sign-in method (spec-tap-auth-saml-v0, req-tap-auth-saml-lockdown): under auth.only_provider, only that
# saml provider and those stating also_allowed: true build an allauth app; the others' routes answer 404.
_LOCKDOWN = lockdown_for_settings(_TAP_BOOT_PROFILE)
TAP_AUTH_ONLY_PROVIDER = _LOCKDOWN["only_provider"]
TAP_PASSKEYS_ENABLED = _LOCKDOWN["passkeys_enabled"]
TAP_AUTH_PROVIDERS = providers_allowed_beside(TAP_AUTH_PROVIDERS, TAP_AUTH_ONLY_PROVIDER)
SOCIALACCOUNT_PROVIDERS = build_socialaccount_providers(TAP_AUTH_PROVIDERS)
# Under only_provider the login wall still sends a signed-out person to TAP's login page (LOGIN_URL), which then
# shows that provider's one POST button (req-tap-auth-saml-lockdown, owner ruling Q183b). SOCIALACCOUNT_LOGIN_ON_GET
# stays False above in every case (Q183a): no sign-in is ever started by a GET.

# SAML (spec-tap-auth-saml-v0): allauth's saml provider app is installed only when the record names a
# `saml` provider, so its routes mount and xmlsec imports only there (S1). A record that names one on an
# image where xmlsec cannot be imported stops here, naming the provider (req-tap-auth-saml-dependency-4).
if saml_providers_needing_xmlsec(TAP_AUTH_PROVIDERS):
    INSTALLED_APPS.append(SAML_APP)

# Verified emails granted tap_admin on first login (req-tap-auth-boot). Add-only
# (a typo cannot revoke admin). From the boot profile's auth section; env override
# for dev. Operator-controlled — never a plugin. Retained for the last-admin
# invariant's readability and as documented sugar; the adapter grants via
# TAP_AUTH_INITIAL_GRANTS below (which folds these in).
_env_admins = os.environ.get("TAP_AUTH_INITIAL_ADMINS")
TAP_AUTH_INITIAL_ADMINS = json.loads(_env_admins) if _env_admins else initial_admins_for_settings(_TAP_BOOT_PROFILE)

# Effective email -> roles grant map applied on each login (req-tap-auth-boot,
# req-tap-auth-roles). Generalizes initial_admins to any human-assignable role
# (tap_admin, tap_viewer) and folds initial_admins in as {email: ["tap_admin"]}.
# Add-only/idempotent; the adapter refuses any non-human-assignable role even if
# one leaks past the schema. Env override (JSON object) for dev.
_env_grants = os.environ.get("TAP_AUTH_INITIAL_GRANTS")
TAP_AUTH_INITIAL_GRANTS = json.loads(_env_grants) if _env_grants else initial_grants_for_settings(_TAP_BOOT_PROFILE)

# Local Django password login (dev + recovery floor — req-tap-auth-local). From
# the boot profile's auth section (default True); env override for dev. When
# False, local password login is blocked everywhere incl. Django admin (enforced
# by the local-auth-disable backend in increment 5).
_env_local = os.environ.get("TAP_LOCAL_PASSWORD_ENABLED")
TAP_LOCAL_PASSWORD_ENABLED = (
    _env_local.strip().lower() in ("true", "1", "yes")
    if _env_local is not None
    else local_password_enabled_from_profile(_TAP_BOOT_PROFILE)
)

# Upstream identity providers whose signed JWTs a mount may accept per request as the `idp_jwt`
# credential kind (spec-tap-auth-agent-oauth-v0, req-tap-auth-idp-jwt): first case, Teleport MCP access.
# Empty unless the boot profile's auth.idp_jwt declares issuers; every field is stated there, none defaulted.
TAP_IDP_JWT_ISSUERS = idp_jwt_for_settings(_TAP_BOOT_PROFILE)

# Django admin at /admin/ (req-tap-auth-django-admin). Off unless the boot profile's
# web.django_admin_enabled, or TAP_BOOT_WEB__DJANGO_ADMIN_ENABLED, turns it on: the owner chose
# off as the undeclared value (Q150 a, 2026-12-15), an explicit exception to Q85c. Off, tap/urls.py
# mounts a 404 at /admin/ and the login wall does not exempt it. django.contrib.admin stays in
# INSTALLED_APPS either way: an app with no routes serves nothing, and keeping it keeps the schema
# (django_admin_log) and the four apps' admin.py registrations the same on every install.
# Recovery is manage.py on the host (createsuperuser, changepassword), never this surface.
from tap_web.boot import django_admin_enabled_for_settings  # noqa: E402

TAP_DJANGO_ADMIN_ENABLED = django_admin_enabled_for_settings(_TAP_BOOT_PROFILE)

# TAP as an OAuth authorization server for agents (spec-tap-auth-agent-oauth-v0;
# owner rulings 2026-12-06, Q2 and Q3a). On only when the boot profile's auth.agent_oauth
# enables it; then allauth.idp.oidc is installed and its lifetimes are the profile's stated
# values, never a default here. Refresh tokens rotate on every use; dynamic client
# registration and CIMD stay off (Q5b: CIMD is step 3).
TAP_AGENT_OAUTH = agent_oauth_for_settings(_TAP_BOOT_PROFILE)
if TAP_AGENT_OAUTH:
    INSTALLED_APPS.append(AGENT_OAUTH_APP)
    IDP_OIDC_ADAPTER = "tap_auth.idp_adapter.TapOIDCAdapter"
    IDP_OIDC_ACCESS_TOKEN_EXPIRES_IN = TAP_AGENT_OAUTH["access_token_lifetime_seconds"]
    IDP_OIDC_REFRESH_TOKEN_EXPIRES_IN = TAP_AGENT_OAUTH["refresh_token_lifetime_seconds"]
    IDP_OIDC_ROTATE_REFRESH_TOKEN = True
    IDP_OIDC_DCR_ENABLED = False
    IDP_OIDC_CIMD_ENABLED = False
    IDP_OIDC_INTROSPECTION_ENABLED = False

# Local account behavior (dev + recovery). Email optional/unverified locally;
# external IdP login is the customer path (req-tap-auth-local).
ACCOUNT_LOGIN_METHODS = {"username"}
ACCOUNT_EMAIL_VERIFICATION = "none"

# -----------------------------------------------------------------------------
# Sign-in ceremony throttle (req-tap-auth-passkey-webauthn-17; Q140c)
# -----------------------------------------------------------------------------
# tap_auth.throttle.CeremonyThrottleMiddleware answers 429 to one client (allauth's per-`ip` key)
# that calls a ceremony route more often than these rates, using allauth's limiter (state in the
# DatabaseCache below). The `ip` is TAP's one client address, tap.proxy_trust.client_ip, which
# allauth reads through TapAccountAdapter.get_client_ip, so clients behind the declared proxy are
# counted apart (req-tap-auth-passkey-webauthn-19, req-tap-serving-proxy-5; Q144b). Format is allauth's: "<count>/<period>/<key>". Each is stated here, never
# left to a library default (Q85c); the middleware refuses to start if one is missing.
#
# Sources. No published guidance gives a per-client REQUEST rate for these endpoints: NIST SP
# 800-63B-4 sec. 3.2.2 bounds consecutive FAILED attempts per account and authenticator (at most
# 100), and the OWASP Authentication and Passkey Security cheat sheets say to rate-limit without
# giving a number. So each rate is the one django-allauth ships for the matching ceremony of its
# own (docs.allauth.org, account/rate_limits.html; the 65.23.1 defaults), which keeps TAP's own
# sign-in doors at the rate its password door already runs at. Approved by the owner (Q144a).
#
# Passkey sign-in: options + verify share it, so 30 calls are 15 sign-ins a minute per client.
# allauth "login" default, 30/m/ip.
TAP_AUTH_THROTTLE_PASSKEY_LOGIN = "30/m/ip"
# Invitation enrollment: options + verify. allauth "signup" default, 20/m/ip.
TAP_AUTH_THROTTLE_PASSKEY_ENROLL = "20/m/ip"
# SAML sign-in start, once the saml provider mounts `saml_login`. allauth "login" default, 30/m/ip.
TAP_AUTH_THROTTLE_SAML_LOGIN = "30/m/ip"
# allauth merges this dict over its own defaults, which stay in force for its own views.
ACCOUNT_RATE_LIMITS = {
    "tap_passkey_login": TAP_AUTH_THROTTLE_PASSKEY_LOGIN,
    "tap_passkey_enroll": TAP_AUTH_THROTTLE_PASSKEY_ENROLL,
    "tap_saml_login": TAP_AUTH_THROTTLE_SAML_LOGIN,
}

# -----------------------------------------------------------------------------
# Sessions & cache — DB-backed, no external cache (hot-swap-survivable)
# -----------------------------------------------------------------------------
# Sessions live in Postgres so a web-container hot-swap loses no logins, and so
# the session-invalidation banhammer (req-tap-auth-sessions) operates on the
# real Django session store. Cache is the DB backend too (DatabaseCache) — the
# OIDC discovery-doc cache and allauth rate-limit state survive a swap with no
# Redis/Memcached dependency. createcachetable provisions the table (run in
# boot/migrate; tests override CACHES to locmem in tap/test_settings.py).
SESSION_ENGINE = "django.contrib.sessions.backends.db"
# MAX_ENTRIES is 100,000, stated rather than left at Django's default of 300 (ruled Q174,
# req-tap-serving-cache-capacity). allauth keeps its rate-limit counters in this cache and
# requires it to "have sufficient capacity to prevent rate-limit entries from being evicted
# before their timeout" (https://docs.allauth.org/en/latest/account/rate_limits.html): an
# evicted counter resets its limit early. DatabaseCache culls when a write finds more than
# MAX_ENTRIES rows: it deletes the expired rows, then, if still over, a third of the rest
# (1/CULL_FREQUENCY), unexpired included. CULL_FREQUENCY stays at Django's default (3): it
# only acts once live entries exceed MAX_ENTRIES, when any value evicts live counters, and
# 0 would clear the whole cache. Expired rows are also deleted daily by pg_cron
# (docker/postgres/session-cleanup.sql, req-tap-serving-session-cleanup).
CACHES: dict[str, dict[str, Any]] = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "tap_cache",
        "OPTIONS": {"MAX_ENTRIES": 100_000},
    },
}

# =============================================================================
# Internationalization
# =============================================================================
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# =============================================================================
# Static Files
# =============================================================================
STATIC_URL = "static/"

# NOTHING IS COLLECTED — in development or production (ruled 2026-09-16, tap#462).
#
# WhiteNoise serves assets from their original locations via Django's staticfiles
# FINDERS, which it supports in production explicitly. The documented cost of finders
# mode is losing the storage backends' caching and compression:
#
#   - The CACHING half was already forfeited by req-tap-serving-static-unhashed —
#     tap_viz's runtime imports ES modules by relative URL, and layout-loader.js
#     resolves a module URL FROM GRID DATA, which no build step can rewrite.
#   - The COMPRESSION half is worth 660K of JS+CSS across core and every installed
#     plugin, largest single asset 52K. Measured, not argued.
#
# So `collectstatic` would buy pre-compressed copies of 660K, in exchange for a boot
# step and a writable STATIC_ROOT (which forecloses a read-only root filesystem).
# STATIC_ROOT is therefore None — Django's own "not set" — rather than a path that is
# declared and never populated: a lie WhiteNoise would warn about on every start, and
# that `collectstatic` would appear to honour. It comes back the day there is a
# demand signal (a CDN, or assets that actually grow).
STATIC_ROOT = None

# Both knobs are set EXPLICITLY in both profiles because WhiteNoise's own defaults for
# them read settings.DEBUG (whitenoise/middleware.py), and serving must not branch on
# DEBUG (req-tap-serving-debug-scope).
#
# use_finders: serve from the source tree — see the STATIC_ROOT note above. True in
# production as well as development, which is the parity this spec is for.
WHITENOISE_USE_FINDERS = True

# autorefresh: re-stat the source tree per request instead of indexing it once at
# startup. Development only — it is what makes a CSS/JS edit in a mounted plugin
# worktree visible on the next refresh with no restart (req-tap-serving-static-2).
WHITENOISE_AUTOREFRESH = TAP_SERVE_PROFILE == serving.PROFILE_DEVELOPMENT

# max_age: 0 in development so the browser never runs a stale ES module — this is the
# job runserver_nocache used to do, absorbed (req-tap-serving-static-3). 60s in
# production: filenames are unhashed, so nothing may be cached long
# (req-tap-serving-static-unhashed-3).
WHITENOISE_MAX_AGE = 0 if WHITENOISE_AUTOREFRESH else 60
# No project-level static/ dir — each app ships its own static/ (collected by
# AppDirectoriesFinder). Declaring BASE_DIR/"static" here only produced a
# staticfiles.W004 "directory does not exist" check warning on every command.
#
# /opt/tap-static-vendor is the image-baked browser-library closure
# (req-cicd-sbom-13): htmx/echarts/tabulator/cytoscape arrive via the js-vendor
# Docker stage under their historical app-relative static names, so templates
# are unchanged. Guarded on existence: a legacy image (or bare host run)
# without the vendor tree still boots — the finder just doesn't see it —
# instead of tripping W004 everywhere.
_STATIC_VENDOR_DIR = Path("/opt/tap-static-vendor")
STATICFILES_DIRS: list[Path] = [_STATIC_VENDOR_DIR] if _STATIC_VENDOR_DIR.is_dir() else []

# =============================================================================
# Default Primary Key Type
# =============================================================================
# UUIDv7 is TAP's standard for entity IDs, but Django's auto-incrementing
# BigAutoField is fine for internal Django models (sessions, admin logs, etc.)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# =============================================================================
# Background Tasks (Django 6 built-in)
# =============================================================================
# Django 6 includes a built-in tasks framework (django.tasks) that replaces
# the need for Celery in most cases. It provides the API for defining and
# queuing tasks, while backends handle execution.
#
# Dev / prod default: Steady Queue
# (req-tap-cares-task-backend-steady-queue-1). Steady Queue is a Solid Queue
# port that implements the django.tasks TaskBackend interface and runs
# against the existing Postgres database with no extra infrastructure.
#
# Tests use ImmediateBackend (synchronous, same-thread) via tap/test_settings.py
# so post-task assertions don't need to wait for worker pickup
# (req-tap-cares-task-backend-test-settings-1).
TASKS = {
    "default": {
        "BACKEND": "steady_queue.backend.SteadyQueueBackend",
        # Every queue a worker serves, from the one queue table (tap.serving.QUEUE_THREADS).
        "QUEUES": list(serving.queue_threads(serving.workflow_pool())),
        "OPTIONS": {},
    },
}

# =============================================================================
# Steady Queue configuration
# =============================================================================
# Worker / queue split per req-tap-cares-task-backend-queue-isolation:
#   - scheduler queue, 1 thread: dedicated lane for the once-per-minute
#     scheduler tick. Isolated from collector workload so a backed-up
#     collector pool cannot starve the clock.
#   - default queue, 3 threads: collectors and any other background work.
#
# The supervisor forks one process per Worker config, giving OS-level
# isolation between the two queues. See
# tap_cares/specs/spec-tap-cares-task-backend.md for details, including the
# heuristic for when to revisit threads=3.
from datetime import timedelta  # noqa: E402

from steady_queue.configuration import Configuration  # noqa: E402

# The queue/thread shape is AUTHORED IN `tap/serving.py` (QUEUE_THREADS, QUEUE_DISPATCHERS)
# and spread here, rather than typed here and re-counted there. Each of these threads is an
# independent database-connection holder, so the same numbers are the input to the
# connection budget (req-tap-serving-connection-budget-3) — one fact, two readers. Raising
# `threads` for a queue therefore raises the derived ceiling with it instead of silently
# overdrawing a budget computed from the old value.
# The queue starts in stages (req-tap-aws-runtime-8): the entrypoint runs one supervisor per
# stage, each told which it is through TAP_QUEUE_SUPERVISOR. `preflight` runs only the preflight
# worker, with no dispatcher and no recurring scheduler, so no scheduled or default-queue work
# can run; `full` runs everything else. Unset (any process that is not a staged supervisor),
# the whole set is configured, as before staging.
_queue_supervisor = os.environ.get(serving.QUEUE_SUPERVISOR_ENV, "").strip()
if _queue_supervisor not in ("", serving.QUEUE_SUPERVISOR_PREFLIGHT, serving.QUEUE_SUPERVISOR_FULL):
    raise ImproperlyConfigured(
        f"{serving.QUEUE_SUPERVISOR_ENV} must be '{serving.QUEUE_SUPERVISOR_PREFLIGHT}' or "
        f"'{serving.QUEUE_SUPERVISOR_FULL}'; got {_queue_supervisor!r}"
    )
# The workflow queue's pool (Q128a): required, read here so a deployment without it does not start. The full
# supervisor serves it; the preflight supervisor does not.
_workflow_pool = serving.workflow_pool()
_all_queue_threads = serving.queue_threads(_workflow_pool)
_queue_workers = {
    queue: threads
    for queue, threads in _all_queue_threads.items()
    if _queue_supervisor == ""
    or (_queue_supervisor == serving.QUEUE_SUPERVISOR_PREFLIGHT) == (queue == serving.PREFLIGHT_QUEUE)
}
_preflight_only = _queue_supervisor == serving.QUEUE_SUPERVISOR_PREFLIGHT
STEADY_QUEUE = Configuration.Options(
    dispatchers=[]
    if _preflight_only
    else [
        Configuration.Dispatcher(
            polling_interval=timedelta(seconds=1),
            batch_size=500,
        )
        for _ in range(serving.QUEUE_DISPATCHERS)
    ],
    workers=[
        Configuration.Worker(
            queues=[queue],
            threads=threads,
            polling_interval=timedelta(seconds=0.1),
        )
        for queue, threads in _queue_workers.items()
    ],
    only_work=_preflight_only,
    skip_recurring=_preflight_only,
)
