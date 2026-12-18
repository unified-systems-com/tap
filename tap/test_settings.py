"""Test settings — inherits from tap.settings and overrides only what tests need.

Used by pytest via the `DJANGO_SETTINGS_MODULE = "tap.test_settings"` line in
`pyproject.toml`'s `[tool.pytest.ini_options]`. The container entrypoint and
management commands continue to default to `tap.settings`.

Per `tap_cares/specs/spec-tap-cares-task-backend.md`
`req-tap-cares-task-backend-test-settings`: tests use `ImmediateBackend` for
`TASKS["default"]["BACKEND"]` so synchronous-completion semantics are
preserved. Existing tests that rely on `run_collection` reaching a terminal
state before returning continue to work without modification.

Per `specs/spec-tap-logging.md` `req-tap-logging-config-location-3`:
`test_settings.py` may override individual logger entries. Here we flip
`propagate` to True on every configured logger so pytest's `caplog` fixture
(which attaches its handler to the root logger) can capture records that
production has configured as `propagate=False`.
"""

from __future__ import annotations

import copy
import os

from tap.db_aliases import SEARCH_READONLY
from tap.settings import *  # noqa: F401, F403
from tap.settings import DATABASES as _DATABASES
from tap.settings import LOGGING as _LOGGING

# Optional pre-migrated template DB (req: eliminate the per-worker xdist test-DB
# creation race + speed up setup). When TAP_TEST_DB_TEMPLATE names a fully-migrated
# template database, Django's PostgreSQL backend creates each worker's test DB with
# `CREATE DATABASE ... WITH TEMPLATE <template>` — an atomic clone of the complete
# schema — instead of migrating from zero per worker. This removes the class of
# flake where a freshly-created worker DB was missing a late-migration table (e.g.
# tap_capability) under concurrent creation, and makes setup a fast clone. The
# search_readonly alias is a TEST.MIRROR of default, so it inherits the cloned DB;
# only default needs the TEMPLATE. Opt-in: unset → unchanged migrate-from-zero.
_test_db_template = os.environ.get("TAP_TEST_DB_TEMPLATE")
if _test_db_template:
    _DATABASES["default"].setdefault("TEST", {})["TEMPLATE"] = _test_db_template

# The test database is built from the MODELS, not by replaying every migration
# (req-boot-schema-from-models-4, tap#1258): seconds instead of ~20 minutes once aws_core is
# installed. Django's own TEST.MIGRATE=False creates the tables with every app's migrations
# switched off for the creation only, and restores MIGRATION_MODULES afterwards, so the tests
# still see the real migration graph; the harness's create_test_db hook then records every migration
# as applied (tap.pytest_harness), so the database answers like a migrated one (the plugin
# contract's "every migration applied" check, the migration tests that step back and forth).
# A template clone (above) already carries both, and the clone's syncdb pass is a no-op.
# TAP_TEST_MIGRATIONS=1 replays the real migrations instead; the from-zero parity lane is what
# keeps the two schemas equal (tap.schema_parity).
_test_migrations = os.environ.get("TAP_TEST_MIGRATIONS", "").strip().lower() in {"1", "true", "yes", "on"}
if not _test_migrations:
    _DATABASES["default"].setdefault("TEST", {})["MIGRATE"] = False

# Package-mode plugins load under pytest via tap.settings itself: pytest runs Django
# directly (never the pre-boot stage), so TAP_PLUGINS is unset and settings falls back
# to entry-point discovery — loading exactly the package-mode plugins editable-installed
# in the venv (e.g. fedramp_20x_ksi under the samsite profile). No plugin-loading logic
# is needed here. See tap/settings.py TAP_PLUGINS_APPS.

# This process IS the test runner (req-tap-auth-actor-model). The only signal
# that gates creation of test-only built-ins such as the tap_test actor.
TAP_TEST_MODE = True

# THE TEST RUNNER IS NOT A DEPLOYMENT. Stated here rather than inherited, because what it
# would otherwise be inherited from is an accident: `DEPLOY_POSTURE_ENFORCED` resolves from
# `DEBUG` at settings-IMPORT time, and since tap#463 `DEBUG` defaults to false — so the
# suite's posture would be decided by whether the container that happens to run pytest sets
# `DEBUG=true` (docker-compose.yml does; a bare `uv run pytest` does not). Every `run_boot`
# test would then enter the real deploy gate and abort on the development stack's own
# credentials, and the failure would read as "boot is broken" rather than "the condition
# was wrong". The gate is exercised deliberately, by tap_boot/tests/test_deploy_posture.py
# turning it back on.
DEPLOY_POSTURE_ENFORCED = False

# THE TEST RUNNER NEVER OPENS A REAL FILE STORE. docker-compose.yml sets TAP_FILES_ROOT for the
# web service, so without this every `run_boot` test would initialise and recover the container's
# own store, as whichever uid runs pytest, and fail wherever that uid cannot read the 0700/0440
# store a different uid created. Stored files are permanent, so no test writes to one it did not
# make: a test that needs a store points the setting at its own temporary root
# (specs/spec-tap-file-store.md, req-tap-files-root).
TAP_FILES_ROOT = ""

# The least-privilege search role (req-grid-search-readonly-role.sec) is provisioned at boot in
# dev/prod, where the search_readonly connection authenticates as it. The test runner does not
# run boot, so the suite keeps search_readonly on the app role — the whole corpus does not run
# as the restricted role (which would red every read if a grant were missing). The role's grants
# are validated authentically by tap_grid/tests/test_search_role.py via SET ROLE, so grant-
# completeness assurance does not depend on flipping the suite. USER/PASSWORD revert to the app
# role; the read-only session flag + resource GUCs (OPTIONS) and TEST.MIRROR are preserved.
DATABASES[SEARCH_READONLY] = {  # noqa: F405
    **DATABASES[SEARCH_READONLY],  # noqa: F405
    "USER": DATABASES["default"]["USER"],  # noqa: F405
    "PASSWORD": DATABASES["default"]["PASSWORD"],  # noqa: F405
}

from tap import serving  # noqa: E402

TASKS = {
    "default": {
        "BACKEND": "django.tasks.backends.immediate.ImmediateBackend",
        # The same queue table production serves (tap.serving.QUEUE_THREADS), so a task routed
        # to the preflight queue is valid here too.
        "QUEUES": list(serving.queue_threads(serving.workflow_pool())),
    },
}

# Cache: local-memory in tests (no DatabaseCache table to provision; tests need
# no cross-process / hot-swap survival). Production uses DatabaseCache — see
# tap.settings CACHES and the no-external-cache posture.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    },
}

LOGGING = copy.deepcopy(_LOGGING)
for _entry in LOGGING.get("loggers", {}).values():
    _entry["propagate"] = True
del _entry

# Passkey ceremony tests need a deterministic RP-ID + exact origin; the vendored
# virtual authenticator signs for this exact origin (req-tap-auth-passkey-webauthn-7).
TAP_PASSKEY_RP_ID = "localhost"
TAP_PASSKEY_ORIGIN = "http://localhost:8090"

# The agent authorization server (spec-tap-auth-agent-oauth-v0). The test runner INSTALLS
# allauth.idp.oidc always, so its tables exist in the test database (the DB is built from the models
# of the installed apps), but leaves the server OFF: TAP_AGENT_OAUTH stays the empty block, so
# tap_auth.agent_tokens.server_enabled() is false and tap_auth.root_urls mounts nothing. A test that
# needs the server on overrides TAP_AGENT_OAUTH (and, for routes, rebuilds the URLConf).
# The IDP_OIDC_* values here are test values, never a deployment
# default: a deployment states its lifetimes in its boot profile (owner ruling 2026-12-06, Q3a).
from tap.settings import INSTALLED_APPS as _INSTALLED_APPS  # noqa: E402
from tap_auth.installed import AGENT_OAUTH_APP  # noqa: E402

if AGENT_OAUTH_APP not in _INSTALLED_APPS:
    INSTALLED_APPS = [*_INSTALLED_APPS, AGENT_OAUTH_APP]

# allauth's SAML provider (spec-tap-auth-saml-v0) is installed for the test runner always, so its routes
# exist to test; a deployment installs it only when its record names a saml provider (tap/settings.py).
from tap_auth.installed import SAML_APP  # noqa: E402

if SAML_APP not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, SAML_APP]
IDP_OIDC_ADAPTER = "tap_auth.idp_adapter.TapOIDCAdapter"
IDP_OIDC_ACCESS_TOKEN_EXPIRES_IN = 3600
IDP_OIDC_REFRESH_TOKEN_EXPIRES_IN = 2592000
IDP_OIDC_ROTATE_REFRESH_TOKEN = True
IDP_OIDC_DCR_ENABLED = False
IDP_OIDC_CIMD_ENABLED = False
IDP_OIDC_INTROSPECTION_ENABLED = False
TAP_AGENT_OAUTH = {}

# Django admin (req-tap-auth-django-admin) is ON for the test runner, stated here rather than read
# from whichever boot profile the stack running pytest happens to boot: the tap_grid admin views and
# the login-wall tests reverse and request admin URLs, and their outcome must not depend on that
# profile. The shipped default is OFF; tap_auth/tests/test_django_admin.py builds the URLConf both
# ways and asserts each.
TAP_DJANGO_ADMIN_ENABLED = True
