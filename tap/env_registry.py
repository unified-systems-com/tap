"""The registry of environment variables TAP reads, each with one class (`req-tap-backup-env`).

A full backup captures the environment a restore needs to start the stack with the same settings, so
every variable TAP's code, its entrypoint or its compose files read is named here with one class:

- ``setting``: captured, by value.
- ``wiring``: captured, by value, and marked as host wiring that restore prepare shows and lets the
  operator change (paths, ports, images, ``DATABASE_URL`` with its password removed).
- ``secret``: captured only under the matching declaration, inside an encrypted archive.
- ``minted``: never captured; the initializer mints it again on a restore (the role passwords).
- ``runtime``: never captured; set by the platform, by TAP for its own processes, by development
  tooling, or as the backup tool's own inputs.

A variable that looks like TAP's and is not registered fails ``create`` before anything is written,
and a read of an unregistered name in ``tap/`` or a ``tap_*`` app fails the ``env-registry`` guard.
To register a variable, add it to ``REGISTRY`` below in its class's block. A name that appears as a
string literal but is not an environment variable (a Django setting read with ``getattr``, a guard's
needle fragment) goes in ``NOT_ENVIRONMENT`` with the reason.

Stdlib-only and settings-free: the backup tool imports it without ``django.setup()``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Final, Literal

VariableClass = Literal["setting", "wiring", "secret", "minted", "runtime"]

SETTING: Final = "setting"
WIRING: Final = "wiring"
SECRET: Final = "secret"
MINTED: Final = "minted"
RUNTIME: Final = "runtime"

CAPTURED_BY_VALUE: Final[frozenset[str]] = frozenset({SETTING, WIRING})

REGISTRY: Final[dict[str, VariableClass]] = {
    # --- setting: captured by value ------------------------------------------------------------
    "ALLOWED_HOSTS": SETTING,
    "CSRF_TRUSTED_ORIGINS": SETTING,
    "DEBUG": SETTING,
    "DJANGO_SUPERUSER_EMAIL": SETTING,
    "DJANGO_SUPERUSER_USERNAME": SETTING,
    "GUNICORN_CMD_ARGS": SETTING,
    "TAP_ADMIN_EMAIL": SETTING,
    "TAP_AUTH_INITIAL_ADMINS": SETTING,
    "TAP_AUTH_INITIAL_GRANTS": SETTING,
    "TAP_AUTH_INSTANCE_OWNER": SETTING,
    "TAP_AUTH_OWNER_ROLE": SETTING,
    "TAP_AUTH_PROVIDERS": SETTING,
    "TAP_BASE_URL": SETTING,
    "TAP_BOOT_PROFILE": SETTING,
    "TAP_CASCADE_MAX_CLOSURE": SETTING,
    "TAP_CODESPACE_DERIVE": SETTING,
    "TAP_CSRF_COOKIE_SECURE": SETTING,
    "TAP_DB_CONN_MAX_AGE": SETTING,
    "TAP_DEPLOY_POSTURE_ENFORCED": SETTING,
    "TAP_FILES_BACKEND": SETTING,
    "TAP_FIPS_MODE": SETTING,
    "TAP_FIPS_SYSTEM_GATE": SETTING,
    "TAP_FIRST_ADMIN_LINK": SETTING,
    # Under `grid_id: environment` this is the identity; under any other declaration it is unset.
    "TAP_GRID_ID": SETTING,
    "TAP_GRID_WRITE_ENGINE": SETTING,
    "TAP_HEALTH_SELF_URL": SETTING,
    "TAP_IMPORT_WORKERS_TOTAL": SETTING,
    "TAP_LOCAL_PASSWORD_ENABLED": SETTING,
    "TAP_LOG_LEVEL": SETTING,
    "TAP_LOG_LEVELS": SETTING,
    "TAP_LOGIN_URL": SETTING,
    "TAP_MIGRATE_SHALLOW_RELOAD": SETTING,
    # The edge container's settings (tap-nginx, docker-compose.saml-e2e.yml): read by nginx, not by web.
    "TAP_NGINX_CERT_VALIDITY_DAYS": SETTING,
    "TAP_NGINX_CLIENT_BODY_TIMEOUT": SETTING,
    "TAP_NGINX_CLIENT_HEADER_TIMEOUT": SETTING,
    "TAP_NGINX_CLIENT_MAX_BODY_SIZE": SETTING,
    "TAP_NGINX_HSTS_MAX_AGE": SETTING,
    "TAP_NGINX_KEEPALIVE_TIMEOUT": SETTING,
    "TAP_NGINX_MAX_HEADERS": SETTING,
    "TAP_NGINX_SEND_TIMEOUT": SETTING,
    "TAP_NGINX_SERVER_NAME": SETTING,
    "TAP_NGINX_TLS_MODE": SETTING,
    "TAP_NGINX_TRUSTED_PROXY_CIDRS": SETTING,
    "TAP_NGINX_UPSTREAM": SETTING,
    "TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT": SETTING,
    "TAP_NGINX_UPSTREAM_READ_TIMEOUT": SETTING,
    "TAP_PASSKEY_ORIGIN": SETTING,
    "TAP_PASSKEY_RP_ID": SETTING,
    "TAP_PASSKEY_RP_NAME": SETTING,
    "TAP_PLUGINS": SETTING,
    "TAP_PLUGINS_FILE": SETTING,
    "TAP_PRODUCT_NAME": SETTING,
    "TAP_REQUIRE_COLLECTOR_VERSION": SETTING,
    "TAP_REQUIRE_EVENT_TIME_DECLARATION": SETTING,
    "TAP_REQUIRE_MODEL_VERSION_RECORD": SETTING,
    "TAP_SEARCH_LOCK_TIMEOUT": SETTING,
    "TAP_SEARCH_READONLY_ROLE": SETTING,
    "TAP_SEARCH_STATEMENT_TIMEOUT": SETTING,
    "TAP_SEARCH_TEMP_FILE_LIMIT": SETTING,
    "TAP_SEARCH_WORK_MEM": SETTING,
    "TAP_SECRET_SOURCE_DISTS": SETTING,
    "TAP_SECURE_PROXY_SSL_HEADER": SETTING,
    "TAP_SERVE_PROFILE": SETTING,
    "TAP_SESSION_COOKIE_SECURE": SETTING,
    "TAP_SESSION_LABEL": SETTING,
    "TAP_TRUSTED_PROXY_COUNT": SETTING,
    "TAP_TRUSTED_PROXY_IPS": SETTING,
    "TAP_WEB_TIMEOUT": SETTING,
    "TAP_WEB_WORKERS": SETTING,
    "TAP_WORKFLOW_POOL": SETTING,
    # --- wiring: captured by value, changeable by restore prepare --------------------------------
    # Captured with its password removed (req-tap-backup-env-7): the password is minted or bootstrap.
    "DATABASE_URL": WIRING,
    "POSTGRES_BIND": WIRING,
    # The database image creates this database and owning role at initialisation.
    "POSTGRES_DB": WIRING,
    "POSTGRES_USER": WIRING,
    "POSTGRES_PORT": WIRING,
    "TAP_BIND": WIRING,
    "TAP_DB_IMAGE": WIRING,
    "TAP_DB_SHM_SIZE": WIRING,
    "TAP_FILES_ROOT": WIRING,
    "TAP_INSTALLATION_DIR": WIRING,
    "TAP_PLUGIN_DATA_ROOT": WIRING,
    "TAP_SECRETS_ROOT": WIRING,
    "TAP_SNAPSHOT_DIR": WIRING,
    "TAP_USER": WIRING,
    "TAP_WEB_IMAGE": WIRING,
    "TAP_WORKER_TMP_DIR": WIRING,
    "WEB_BIND": WIRING,
    "WEB_PORT": WIRING,
    # --- secret: only under its declaration, only encrypted ----------------------------------------
    "DJANGO_SUPERUSER_PASSWORD": SECRET,
    "SECRET_KEY": SECRET,
    # --- minted: never captured; the new host supplies or the initializer re-mints -----------------
    # The bootstrap password the database image initialises with: the new host brings its own.
    "POSTGRES_PASSWORD": MINTED,
    "TAP_SEARCH_READONLY_PASSWORD": MINTED,
    # --- runtime: never captured ------------------------------------------------------------------
    "DJANGO_SETTINGS_MODULE": RUNTIME,
    # Where pre-boot hands what it resolved on to the boot (req-boot-offline-recorded); a per-run file.
    "TAP_PREBOOT_RESOLVED_FILE": RUNTIME,
    # The backup tool's own input. Its passphrase is never an environment variable (owner ruling Q414):
    # it comes from a terminal prompt or standard input, so it is not registered here and a host that
    # sets the old TAP_BACKUP_PASSWORD is refused by name.
    "TAP_BACKUP_DIR": RUNTIME,
    # Set by scripts/tap-backup for the run it starts: the time it stopped the services, and the facts
    # only the host can read (the TAP commit, whether the tree is dirty, the image ids).
    "TAP_BACKUP_HOST_COMMIT": RUNTIME,
    "TAP_BACKUP_HOST_DIRTY": RUNTIME,
    "TAP_BACKUP_IMAGE_DB": RUNTIME,
    "TAP_BACKUP_IMAGE_WEB": RUNTIME,
    "TAP_BACKUP_OPERATOR": RUNTIME,
    "TAP_BACKUP_SERVICES_STOPPED_AT": RUNTIME,
    # Set by scripts/tap-backup on itself once it holds its per-project lock; never reaches the tool.
    "TAP_BACKUP_WRAPPER_LOCKED": RUNTIME,
    # Set by the entrypoint for the processes it starts (the initializer's hand-off and stage flags).
    "TAP_CODESPACE_DERIVED": RUNTIME,
    "TAP_IDENTITY_GRID": RUNTIME,
    "TAP_IDENTITY_INITIALIZER": RUNTIME,
    "TAP_IDENTITY_SECRET_KEY": RUNTIME,
    "TAP_INITIALIZED": RUNTIME,
    "TAP_INSTALLATION_ACTIVATION_ID": RUNTIME,
    "TAP_LOCKED": RUNTIME,
    "TAP_PRODUCT_IMAGE": RUNTIME,
    "TAP_QUEUE_STAGE3_TRIGGER": RUNTIME,
    "TAP_QUEUE_SUPERVISOR": RUNTIME,
    # Set by TAP for a git child process's credential helper.
    "TAP_GIT_PASSWORD": RUNTIME,
    "TAP_GIT_USERNAME": RUNTIME,
    # An image build argument (docker-compose.build.yml): the image's digest is what a restore checks.
    "TAP_FIPS": RUNTIME,
    # Development and test tooling.
    "TAP_DRIVE_USER": RUNTIME,
    "TAP_PYTEST_LOCK": RUNTIME,
    "TAP_PYTEST_LOCK_HELD": RUNTIME,
    "TAP_SHARD_RECORD": RUNTIME,
    "TAP_SPEC_READ_AUDIT": RUNTIME,
    "TAP_TEST_DB_TEMPLATE": RUNTIME,
    "TAP_TEST_MIGRATIONS": RUNTIME,
    "TAP_TEST_MODE": RUNTIME,
}

#: Boot-profile overrides, ``TAP_BOOT_<SECTION>__<KEY>`` (``tap.boot_settings.env_name``): settings.
BOOT_OVERRIDE: Final = re.compile(r"^TAP_BOOT_[A-Z0-9_]+__[A-Z0-9_]+$")

#: String literals that look like a variable name and are not one. Each says why.
NOT_ENVIRONMENT: Final[dict[str, str]] = {
    "TAP_AGENT_OAUTH": "Django setting, read with getattr(settings, ...)",
    "TAP_AI_BOUNDS": "Django setting, read with getattr(settings, ...)",
    "TAP_AUTH_ONLY_PROVIDER": "Django setting, read with getattr(settings, ...)",
    "TAP_DJANGO_ADMIN_ENABLED": "Django setting, read with getattr(settings, ...)",
    "TAP_IDP_JWT_ISSUERS": "Django setting, read with getattr(settings, ...)",
    "TAP_LOGIN_EXEMPT_PREFIXES": "Django setting, read with getattr(settings, ...)",
    "TAP_PASSKEYS_ENABLED": "Django setting, read with getattr(settings, ...)",
    "TAP_TRUSTED_PROXY": "Django setting, read with getattr(settings, ...)",
    "TAP_PLUGINS_ENTRY_POINT_GROUP": "a Python constant's name, exported in __all__",
    "TAP_FILES": "a guard's needle fragment, joined to _ROOT so the guard never matches itself",
    "TAP_PLUGIN_DATA": "a guard's needle fragment, joined to _ROOT so the guard never matches itself",
    "TAP_SECRETS": "a guard's needle fragment, joined to _ROOT so the guard never matches itself",
}

#: Names outside the ``TAP_`` prefix that TAP, Django or the database image read. ``create`` refuses
#: an unregistered variable among these and the prefixes below.
_LOOKALIKE_NAMES: Final = frozenset({"ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", "DATABASE_URL", "DEBUG", "SECRET_KEY"})
_LOOKALIKE_PREFIXES: Final = ("TAP_", "DJANGO_", "POSTGRES_")


def classify(name: str) -> VariableClass | None:
    """The registered class of ``name``, or None when it is not registered."""
    if name in REGISTRY:
        return REGISTRY[name]
    if BOOT_OVERRIDE.match(name):
        return SETTING
    return None


def looks_like_taps(name: str) -> bool:
    """Whether ``name`` is one TAP, Django or the database image could read, so it must be registered."""
    return name in _LOOKALIKE_NAMES or name.startswith(_LOOKALIKE_PREFIXES)


def unregistered(environ: Mapping[str, str] | Iterable[str]) -> list[str]:
    """Every name in ``environ`` that looks like TAP's and is not registered, sorted."""
    return sorted(name for name in environ if looks_like_taps(name) and classify(name) is None)
